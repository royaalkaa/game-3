import asyncio
import contextlib
import io
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import openai
import segno
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field, field_validator
from starlette.websockets import WebSocketDisconnect

from photo_hunt.auth import COOKIE_NAME, SESSION_TTL_S, AdminAuth, TooManyAttemptsError
from photo_hunt.config import Settings, VisionMode
from photo_hunt.game import Game, GameError, Phase, Player, Submission
from photo_hunt.rooms import (
    CODE_LENGTH,
    MAX_ROUNDS,
    AdvanceMode,
    PlanRound,
    Room,
    RoomRegistry,
    Wallpaper,
    advance_for,
    clean_title,
)
from photo_hunt.songs import (
    BadImageError,
    BadMusicError,
    SongIn,
    SongLibrary,
    SongNotFoundError,
)
from photo_hunt.vision import (
    FakeChecker,
    ManualChecker,
    OpenAIChecker,
    PhotoChecker,
    decide,
    detect_image_type,
)

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
SCREEN_PUSH_INTERVAL_S = 0.25
WS_AUTH_TIMEOUT_S = 10.0
MAX_IMAGE_BYTES = 5_000_000
# Код в адресе проверяем до поиска комнаты: в путь не попадёт ничего постороннего.
CODE_RE = re.compile(rf"^[A-Za-z0-9]{{{CODE_LENGTH}}}$")
# Предмет и его фото видны только после остановки песни, иначе игроки начнут искать заранее.
ITEM_VISIBLE = (Phase.HUNT, Phase.RESULTS, Phase.FINISHED)


class JoinIn(BaseModel):
    name: str = Field(max_length=100)


class LoginIn(BaseModel):
    password: str = Field(max_length=200)


class RoundIn(BaseModel):
    song_id: str = Field(min_length=1, max_length=16)
    mode: AdvanceMode = AdvanceMode.HALF
    advance: int | None = Field(default=None, ge=1, le=1000)
    item: str | None = Field(default=None, max_length=60)


class PlanIn(BaseModel):
    rounds: list[RoundIn] = Field(min_length=1, max_length=MAX_ROUNDS)


PURGE_INTERVAL_S = 60
# Дальше года комнату не держим: фото игроков не должны жить вечно.
EXPIRES_MAX_S = 366 * 24 * 3600


class RoomInfoIn(BaseModel):
    title: str = Field(max_length=200)
    wallpaper: Wallpaper = Wallpaper.MUSIC
    # Конец выбранного дня по времени ведущего: пояс знает браузер, а не сервер.
    expires_at: AwareDatetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _future_within_year(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        left = value.timestamp() - time.time()
        if left <= 0:
            raise ValueError("Дата окончания должна быть в будущем")
        if left > EXPIRES_MAX_S:
            raise ValueError("Не дальше чем через год")
        return value

    def expires_ts(self) -> float | None:
        return None if self.expires_at is None else self.expires_at.timestamp()


class RoomIn(PlanIn, RoomInfoIn):
    ai_check: bool = True


class WallpaperIn(BaseModel):
    wallpaper: Wallpaper


class AiIn(BaseModel):
    enabled: bool


class HuntIn(BaseModel):
    # Пусто: время из настроек комнаты.
    duration_s: float | None = Field(default=None, gt=0, le=600)


class DecideIn(BaseModel):
    accept: bool


async def _send(ws: WebSocket, data: dict[str, Any]) -> bool:
    try:
        await ws.send_json(data)
    except (WebSocketDisconnect, RuntimeError, OSError):
        return False
    return True


def _seconds_left(game: Game, now: float) -> float | None:
    if game.phase != Phase.HUNT or game.round is None or game.round.deadline is None:
        return None
    return max(0.0, round(game.round.deadline - now, 1))


def item_image_url(room: Room, library: SongLibrary) -> str | None:
    if room.game.phase not in ITEM_VISIBLE or room.current_song_id is None:
        return None
    song = next((s for s in library.songs if s.id == room.current_song_id), None)
    # Свой предмет раунда: фото предмета у песни показывало бы другое.
    if song is None or song.image is None or room.current_item_custom:
        return None
    # Номер раунда в адресе: у каждого раунда своя картинка, кэш старую не подставит.
    return f"/api/rooms/{room.code}/item-image?r={room.game.round_no}"


def player_view(room: Room, player: Player, now: float, library: SongLibrary) -> dict[str, Any]:
    game = room.game
    rnd = game.round
    show_item = game.phase in ITEM_VISIBLE
    sub = rnd.submissions.get(player.id) if rnd else None
    winner = None
    if game.phase == Phase.FINISHED and game.last_survivors:
        winner = game.players[game.last_survivors[0]].name
    return {
        "type": "state",
        "room": room.look(),
        "phase": game.phase,
        "round_no": game.round_no,
        "rounds_total": len(room.plan),
        "alive_count": len(game.alive_players()),
        "advance": rnd.advance if rnd else None,
        "item": rnd.item if rnd and show_item else None,
        "lyric": rnd.lyric if rnd and show_item else None,
        "item_image": item_image_url(room, library),
        "seconds_left": _seconds_left(game, now),
        "winner": winner,
        "podium": [{"place": place, "name": p.name} for place, p, _ in game.podium()],
        "me": {
            "name": player.name,
            "alive": player.alive,
            "verdict": sub.verdict if sub else None,
            "reason": sub.reason if sub else "",
            "place": game.place_of(player.id),
            "final_place": next((pl for pl, p, _ in game.podium() if p.id == player.id), None),
        },
    }


def plan_view(room: Room, library: SongLibrary) -> list[dict[str, Any]]:
    by_id = {s.id: s for s in library.songs}
    rows = []
    for i, step in enumerate(room.plan):
        song = by_id.get(step.song_id)
        rows.append(
            {
                "no": i + 1,
                "song_id": step.song_id,
                "title": song.title if song else "Песня удалена",
                "item": step.item or (song.item if song else ""),
                "custom_item": step.item,
                "hunt_seconds": song.hunt_seconds if song else None,
                "has_music": bool(song and song.file),
                "has_image": bool(song and song.image and not step.item),
                "mode": step.mode,
                "advance": step.advance,
                "final": i == len(room.plan) - 1,
            }
        )
    return rows


def screen_view(
    room: Room, now: float, join_url: str, library: SongLibrary, ai_available: bool = False
) -> dict[str, Any]:
    game = room.game
    rnd = game.round
    subs: list[Submission] = sorted(
        rnd.submissions.values() if rnd else [], key=lambda s: s.received_at
    )
    started = rnd.started_at if rnd and rnd.started_at is not None else now
    song = None
    if room.current_song_id is not None:
        current = next((s for s in library.songs if s.id == room.current_song_id), None)
        if current is not None:
            song = {"id": current.id, "stop_at": current.stop_at, "has_music": bool(current.file)}
    next_song_id = None
    if room.plan and room.plan_pos < len(room.plan) and game.phase != Phase.FINISHED:
        next_song_id = room.plan[room.plan_pos].song_id
    return {
        "type": "state",
        "room": room.look(),
        "phase": game.phase,
        "round_no": game.round_no,
        "plan": plan_view(room, library),
        "plan_pos": room.plan_pos,
        "ai_check": room.ai_check,
        "hall_online": room.hall_count > 0,
        "ai_available": ai_available,
        "song": song,
        "next_song_id": next_song_id,
        "players_total": len(game.players),
        "alive_count": len(game.alive_players()),
        "item": rnd.item if rnd else None,
        "lyric": rnd.lyric if rnd else None,
        "item_image": item_image_url(room, library),
        "advance": rnd.advance if rnd else None,
        "seconds_left": _seconds_left(game, now),
        "counts": game.counts(),
        "join_url": join_url,
        "submissions": [
            {
                "id": s.id,
                "name": game.players[s.player_id].name,
                "verdict": s.verdict,
                "reason": s.reason,
                "confidence": s.confidence,
                "t": round(s.received_at - started, 1),
            }
            for s in subs
        ],
        "survivors": [
            {
                "name": game.players[pid].name,
                "submission_id": rnd.submissions[pid].id
                if rnd and pid in rnd.submissions
                else None,
            }
            for pid in game.last_survivors
        ],
        "podium": [
            {"place": place, "name": player.name, "submission_id": sub.id if sub else None}
            for place, player, sub in game.podium()
        ],
    }


def build_checker(settings: Settings) -> PhotoChecker:
    if settings.vision_mode == VisionMode.FAKE:
        return FakeChecker(settings.fake_delay_s)
    if settings.vision_mode == VisionMode.MANUAL:
        return ManualChecker()
    assert settings.openai_api_key is not None  # noqa: S101 - гарантирует валидатор Settings
    client = openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value())
    return OpenAIChecker(
        client,
        model=settings.openai_model,
        concurrency=settings.vision_concurrency,
        timeout_s=settings.vision_timeout_s,
        reasoning_effort=settings.openai_reasoning_effort,
    )


def create_app(
    settings: Settings | None = None,
    checker: PhotoChecker | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    settings = settings or Settings()  # type: ignore[call-arg]
    checker = checker or build_checker(settings)
    # ИИ есть, если сервер запущен с моделью (или тестовой заглушкой). Иначе фото решает ведущий.
    ai_available = not isinstance(checker, ManualChecker)
    library = SongLibrary.load(settings.songs_file, settings.music_dir)
    rooms = RoomRegistry()
    auth = AdminAuth(settings.host_token.get_secret_value())
    background: set[asyncio.Task[None]] = set()
    cookie_secure = settings.public_url.startswith("https://")

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> Any:
        # Просроченные комнаты закрываются сами, даже если список никто не открывает.
        async def purge_loop() -> None:
            while True:
                await asyncio.sleep(PURGE_INTERVAL_S)
                with contextlib.suppress(Exception):
                    await purge_expired()

        task = asyncio.create_task(purge_loop())
        yield
        task.cancel()

    app = FastAPI(
        title="Photo Hunt", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.rooms = rooms
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def revalidate_static(request: Request, call_next: Any) -> Response:
        # Без этого браузер берёт старые скрипты из кэша после обновления сервера.
        # no-cache не мешает кэшу: файл сверяется по ETag и приходит заново, только если изменился.
        # Страницы тоже: в них прописаны версии скриптов, старая страница потянула бы старые.
        response: Response = await call_next(request)
        path = request.url.path
        if path.startswith("/static/") or not path.startswith(("/api/", "/ws/")):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    def join_url(room: Room) -> str:
        return f"{settings.public_url.rstrip('/')}/play/{room.code}"

    # --- рассылка ---

    async def push_player(room: Room, player_id: str) -> None:
        player = room.game.players.get(player_id)
        sockets = room.players_ws.get(player_id)
        if player is None or not sockets:
            return
        data = player_view(room, player, clock(), library)
        for ws in list(sockets):
            if not await _send(ws, data):
                sockets.discard(ws)

    async def push_all_players(room: Room) -> None:
        await asyncio.gather(*(push_player(room, pid) for pid in list(room.players_ws)))

    async def push_screens_now(room: Room) -> None:
        data = screen_view(room, clock(), join_url(room), library, ai_available)
        for ws in list(room.screens):
            if not await _send(ws, data):
                room.screens.discard(ws)

    async def _delayed_screen_push(room: Room) -> None:
        # Экран ведущего обновляем не чаще раза в 250 мс: при залпе фото это сотни событий.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), timeout=SCREEN_PUSH_INTERVAL_S)
        room.screen_push_pending = False
        await push_screens_now(room)

    def schedule_screens(room: Room) -> None:
        if room.screen_push_pending:
            return
        room.screen_push_pending = True
        spawn(_delayed_screen_push(room))

    def spawn(coro: Any) -> None:
        task = asyncio.create_task(coro)
        background.add(task)
        task.add_done_callback(background.discard)

    async def broadcast_all(room: Room) -> None:
        await push_all_players(room)
        await push_screens_now(room)

    async def kick_players(room: Room, message: dict[str, Any]) -> None:
        sockets = [ws for group in room.players_ws.values() for ws in group]
        room.players_ws.clear()
        for ws in sockets:
            await _send(ws, message)

    async def verify(room: Room, submission_id: str, photo: bytes, item: str, pid: str) -> None:
        # Тумблер комнаты выключен: фото сразу уходит ведущему, модель не вызываем.
        result = await checker.check(photo, item) if room.ai_check and ai_available else None
        decision = decide(result, settings.confidence_threshold)
        if room.game.apply_check(
            submission_id, decision.verdict, decision.reason, decision.confidence
        ):
            log.info(
                "photo_checked",
                extra={
                    "room": room.code,
                    "submission_id": submission_id,
                    "verdict": decision.verdict.value,
                },
            )
            await push_player(room, pid)
            schedule_screens(room)

    # --- доступ ---

    def find_room(code: str) -> Room:
        room = rooms.get(code) if CODE_RE.match(code) else None
        if room is None or room.expired(time.time()):
            raise HTTPException(status_code=404, detail="Комната не найдена или закрыта")
        return room

    def to_plan(body: PlanIn) -> list[PlanRound]:
        for r in body.rounds:
            library.get(r.song_id)  # песня должна существовать, иначе 404
            if r.mode == AdvanceMode.FIXED and r.advance is None:
                raise GameError("Укажи, сколько игроков проходят дальше")
        return [
            PlanRound(r.song_id, r.mode, r.advance, (r.item or "").strip() or None)
            for r in body.rounds
        ]

    def require_admin(ph_admin: Annotated[str | None, Cookie()] = None) -> None:
        if not auth.is_valid(ph_admin):
            raise HTTPException(status_code=401, detail="Нужен вход ведущего")

    def require_player(room: Room, token: str | None) -> Player:
        player = room.game.player_by_token(token) if token else None
        if player is None:
            raise HTTPException(status_code=401, detail="Зайди в игру заново")
        return player

    admin = [Depends(require_admin)]

    @app.exception_handler(GameError)
    async def _game_error(_: Request, exc: GameError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(SongNotFoundError)
    async def _song_missing(_: Request, __: SongNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Песня не найдена"})

    @app.exception_handler(BadImageError)
    async def _bad_image(_: Request, exc: BadImageError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(BadMusicError)
    async def _bad_music(_: Request, exc: BadMusicError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    # --- страницы ---

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        players = sum(len(r.game.players) for r in rooms.all())
        return {"ok": True, "rooms": len(rooms), "players": players}

    @app.get("/", include_in_schema=False)
    async def home_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "home.html")

    @app.get("/play/{code}", include_in_schema=False)
    async def play_page(code: str) -> FileResponse:
        return FileResponse(STATIC_DIR / "play.html")

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "admin.html")

    @app.get("/screen/{code}", include_in_schema=False)
    async def screen_page(code: str) -> FileResponse:
        return FileResponse(STATIC_DIR / "screen.html")

    @app.get("/host/{code}", include_in_schema=False)
    async def host_page(code: str) -> FileResponse:
        return FileResponse(STATIC_DIR / "host.html")

    @app.get("/songs", include_in_schema=False)
    async def songs_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "songs.html")

    @app.get("/host", include_in_schema=False)
    async def old_host_page() -> RedirectResponse:
        # Старый общий адрес ведущего: теперь пульт и экран у каждой комнаты свои.
        return RedirectResponse("/admin")

    # --- вход ведущего ---

    @app.post("/api/admin/login", status_code=204)
    async def admin_login(body: LoginIn, request: Request, response: Response) -> None:
        client_key = request.client.host if request.client else "unknown"
        try:
            session_id = auth.login(body.password, client_key)
        except TooManyAttemptsError:
            raise HTTPException(
                status_code=429, detail="Слишком много попыток, подожди 5 минут"
            ) from None
        if session_id is None:
            raise HTTPException(status_code=401, detail="Неверный пароль")
        response.set_cookie(
            COOKIE_NAME,
            session_id,
            httponly=True,
            secure=cookie_secure,
            samesite="lax",
            max_age=SESSION_TTL_S,
        )

    @app.post("/api/admin/logout", status_code=204)
    async def admin_logout(
        response: Response, ph_admin: Annotated[str | None, Cookie()] = None
    ) -> None:
        auth.logout(ph_admin)
        response.delete_cookie(COOKIE_NAME)

    @app.get("/api/admin/me", dependencies=admin)
    async def admin_me() -> dict[str, bool]:
        return {"ok": True}

    # --- комнаты ---

    async def close_room(room: Room) -> None:
        await kick_players(room, {"type": "closed"})
        for ws in list(room.screens):
            await _send(ws, {"type": "closed"})
        room.screens.clear()
        log.info("room_closed", extra={"room": room.code})

    async def purge_expired() -> None:
        for room in rooms.take_expired(time.time()):
            await close_room(room)

    @app.get("/api/admin/rooms", dependencies=admin)
    async def admin_rooms() -> list[dict[str, Any]]:
        await purge_expired()
        return [{**r.summary(), "join_url": join_url(r)} for r in rooms.all()]

    @app.post("/api/admin/rooms", status_code=201, dependencies=admin)
    async def admin_create_room(body: RoomIn) -> dict[str, Any]:
        room = rooms.create(body.title, to_plan(body))
        room.wallpaper = body.wallpaper
        room.ai_check = body.ai_check
        room.expires_at = body.expires_ts()
        log.info("room_created", extra={"room": room.code})
        return {**room.summary(), "join_url": join_url(room)}

    @app.patch("/api/admin/rooms/{code}", dependencies=admin)
    async def admin_edit_room(code: str, body: RoomInfoIn) -> dict[str, Any]:
        """Правка из списка комнат: название, обои и срок. Своё фото меняется отдельно."""
        room = find_room(code)
        room.title = clean_title(body.title)
        room.wallpaper = body.wallpaper
        room.expires_at = body.expires_ts()
        await broadcast_all(room)
        return {**room.summary(), "join_url": join_url(room)}

    @app.delete("/api/admin/rooms/{code}", status_code=204, dependencies=admin)
    async def admin_close_room(code: str) -> None:
        room = find_room(code)
        rooms.remove(room.code)
        await close_room(room)

    @app.get("/api/rooms/{code}")
    async def room_info(code: str) -> dict[str, Any]:
        room = find_room(code)
        return room.look()

    @app.get("/api/rooms/{code}/qr.svg")
    async def room_qr(code: str) -> Response:
        room = find_room(code)
        buf = io.BytesIO()
        segno.make(join_url(room), error="m").save(
            buf, kind="svg", scale=10, border=2, xmldecl=False
        )
        return Response(
            buf.getvalue(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/api/rooms/{code}/item-image")
    async def item_image(code: str) -> Response:
        room = find_room(code)
        path = None
        if (
            room.game.phase in ITEM_VISIBLE
            and room.current_song_id is not None
            and not room.current_item_custom
        ):
            with contextlib.suppress(SongNotFoundError):
                path = library.image_path(room.current_song_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Фото предмета нет")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/rooms/{code}/background")
    async def room_background(code: str) -> Response:
        room = find_room(code)
        if room.background is None:
            raise HTTPException(status_code=404, detail="Фона нет")
        return Response(
            room.background,
            media_type=room.background_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.put("/api/admin/rooms/{code}/background", dependencies=admin)
    async def set_background(code: str, photo: UploadFile) -> dict[str, Any]:
        room = find_room(code)
        data = await photo.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Картинка больше 5 МБ")
        media_type = detect_image_type(data)
        if media_type is None:
            raise HTTPException(status_code=400, detail="Нужна картинка JPEG, PNG или WEBP")
        room.background, room.background_type = data, media_type
        room.background_version += 1
        await broadcast_all(room)
        return room.look()

    @app.delete("/api/admin/rooms/{code}/background", dependencies=admin)
    async def clear_background(code: str) -> dict[str, Any]:
        room = find_room(code)
        room.background, room.background_type = None, ""
        await broadcast_all(room)
        return room.look()

    @app.put("/api/admin/rooms/{code}/ai", dependencies=admin)
    async def set_ai(code: str, body: AiIn) -> dict[str, bool]:
        room = find_room(code)
        room.ai_check = body.enabled
        await push_screens_now(room)
        return {"ai_check": room.ai_check, "ai_available": ai_available}

    @app.put("/api/admin/rooms/{code}/wallpaper", dependencies=admin)
    async def set_wallpaper(code: str, body: WallpaperIn) -> dict[str, Any]:
        room = find_room(code)
        room.wallpaper = body.wallpaper
        await broadcast_all(room)
        return room.look()

    # --- игрок ---

    @app.post("/api/rooms/{code}/join")
    async def join(code: str, body: JoinIn) -> dict[str, Any]:
        room = find_room(code)
        player = room.game.join(body.name)
        schedule_screens(room)
        return {"token": player.token, "alive": player.alive}

    @app.post("/api/rooms/{code}/photo", status_code=202)
    async def photo(
        code: str, photo: UploadFile, x_player_token: str | None = Header(default=None)
    ) -> dict[str, str]:
        room = find_room(code)
        player = require_player(room, x_player_token)
        data = await photo.read(settings.max_photo_bytes + 1)
        if len(data) > settings.max_photo_bytes:
            raise HTTPException(status_code=413, detail="Фото слишком большое")
        if detect_image_type(data) is None:
            raise HTTPException(status_code=400, detail="Это не фото")
        game = room.game
        sub = game.submit(player, data, clock())
        assert game.round is not None  # noqa: S101 - submit проверил, что раунд идёт
        spawn(verify(room, sub.id, data, game.round.item, player.id))
        await push_player(room, player.id)
        schedule_screens(room)
        return {"submission_id": sub.id}

    @app.websocket("/ws/rooms/{code}/player")
    async def ws_player(ws: WebSocket, code: str) -> None:
        await ws.accept()
        room = rooms.get(code) if CODE_RE.match(code) else None
        if room is None or room.expired(time.time()):
            await _send(ws, {"type": "closed"})
            with contextlib.suppress(RuntimeError):
                await ws.close(code=4404)
            return
        player = await _auth_socket(ws, room.game.player_by_token)
        if player is None:
            return
        room.players_ws.setdefault(player.id, set()).add(ws)
        await push_player(room, player.id)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            room.players_ws.get(player.id, set()).discard(ws)

    # --- экран ведущего ---

    @app.get("/api/admin/rooms/{code}/state", dependencies=admin)
    async def screen_state(code: str) -> dict[str, Any]:
        room = find_room(code)
        return screen_view(room, clock(), join_url(room), library, ai_available)

    @app.put("/api/admin/rooms/{code}/plan", dependencies=admin)
    async def update_plan(code: str, body: PlanIn) -> dict[str, Any]:
        room = find_room(code)
        if room.game.phase != Phase.LOBBY:
            raise GameError("План меняется только до начала игры")
        room.plan = to_plan(body)
        await push_screens_now(room)
        return room.summary()

    @app.post("/api/admin/rooms/{code}/next", dependencies=admin)
    async def next_round(code: str) -> dict[str, int]:
        """Следующий раунд по плану: песня, предмет и сколько проходят дальше."""
        room = find_room(code)
        if room.game.phase not in (Phase.LOBBY, Phase.RESULTS):
            raise GameError("Раунд уже идёт")
        step, final = room.next_step()
        song = library.get(step.song_id)
        alive = len(room.game.alive_players())
        item = step.item or song.item
        rnd = room.game.start_music(item, song.lyric, advance_for(step, alive, final))
        room.current_song_id = song.id
        room.current_hunt_seconds = song.hunt_seconds
        room.current_item_custom = item != song.item
        log.info("round_started", extra={"room": room.code, "round_no": rnd.no})
        await broadcast_all(room)
        return {"round_no": rnd.no, "advance": rnd.advance}

    @app.post("/api/admin/rooms/{code}/hunt", dependencies=admin)
    async def start_hunt(code: str, body: HuntIn) -> None:
        room = find_room(code)
        room.game.start_hunt(clock(), body.duration_s or room.current_hunt_seconds)
        await broadcast_all(room)

    @app.post("/api/admin/rooms/{code}/decide/{submission_id}", dependencies=admin)
    async def host_decide(code: str, submission_id: str, body: DecideIn) -> None:
        room = find_room(code)
        sub = room.game.host_decide(submission_id, body.accept)
        await push_player(room, sub.player_id)
        await push_screens_now(room)

    @app.post("/api/admin/rooms/{code}/accept-review", dependencies=admin)
    async def accept_review(code: str) -> dict[str, int]:
        room = find_room(code)
        count = room.game.accept_all_review()
        await broadcast_all(room)
        return {"accepted": count}

    @app.post("/api/admin/rooms/{code}/finish", dependencies=admin)
    async def finish_round(code: str) -> dict[str, int]:
        room = find_room(code)
        survivors = room.game.finish_round()
        if survivors:
            # Раунд, где никто не успел, переигрывается тем же шагом плана.
            room.plan_pos += 1
        log.info(
            "round_finished",
            extra={"room": room.code, "round_no": room.game.round_no, "left": len(survivors)},
        )
        await broadcast_all(room)
        return {"survivors": len(survivors)}

    @app.post("/api/admin/rooms/{code}/reset", dependencies=admin)
    async def reset_room(code: str) -> None:
        room = find_room(code)
        room.reset()
        await kick_players(room, {"type": "reset"})
        await push_screens_now(room)

    @app.get("/api/admin/rooms/{code}/photo/{submission_id}", dependencies=admin)
    async def room_photo(code: str, submission_id: str) -> Response:
        room = find_room(code)
        sub = room.game.find_submission(submission_id)
        if sub is None:
            raise HTTPException(status_code=404, detail="Фото не найдено")
        media_type = detect_image_type(sub.photo) or "application/octet-stream"
        return Response(sub.photo, media_type=media_type, headers={"Cache-Control": "no-store"})

    @app.websocket("/ws/rooms/{code}/screen")
    async def ws_screen(ws: WebSocket, code: str, role: str = "host") -> None:
        # Браузер сам отправляет cookie при подключении к своему же сайту.
        await ws.accept()
        if not auth.is_valid(ws.cookies.get(COOKIE_NAME)):
            await _send(ws, {"type": "auth_failed"})
            with contextlib.suppress(RuntimeError):
                await ws.close(code=4401)
            return
        room = rooms.get(code) if CODE_RE.match(code) else None
        if room is None or room.expired(time.time()):
            await _send(ws, {"type": "closed"})
            with contextlib.suppress(RuntimeError):
                await ws.close(code=4404)
            return
        hall = role == "hall"
        room.screens.add(ws)
        if hall:
            room.hall_count += 1
        await push_screens_now(room)
        try:
            while True:
                relay = player_message(await ws.receive_text())
                if relay is None:
                    continue
                # Пульт и экран зала подключены сюда оба: команды плеера с пульта уходят
                # на экран, а положение песни с экрана на пульт.
                for other in list(room.screens):
                    if other is not ws and not await _send(other, relay):
                        room.screens.discard(other)
        except WebSocketDisconnect:
            pass
        finally:
            room.screens.discard(ws)
            if hall:
                room.hall_count -= 1
                # Пульт сразу узнаёт, что экран зала закрыли.
                await push_screens_now(room)

    # --- песни, общие для всех комнат ---

    @app.get("/api/admin/songs", dependencies=admin)
    async def list_songs() -> list[dict[str, Any]]:
        return [s.public() for s in library.songs]

    @app.post("/api/admin/songs", status_code=201, dependencies=admin)
    async def add_song(body: SongIn) -> dict[str, Any]:
        return library.add(body).public()

    @app.put("/api/admin/songs/{song_id}", dependencies=admin)
    async def update_song(song_id: str, body: SongIn) -> dict[str, Any]:
        return library.update(song_id, body).public()

    @app.put("/api/admin/songs/{song_id}/music", dependencies=admin)
    async def upload_music(song_id: str, music: UploadFile) -> dict[str, Any]:
        library.get(song_id)
        data = await music.read(settings.max_music_bytes + 1)
        if len(data) > settings.max_music_bytes:
            raise HTTPException(status_code=413, detail="Файл песни слишком большой")
        return library.set_music(song_id, data).public()

    @app.delete("/api/admin/songs/{song_id}", status_code=204, dependencies=admin)
    async def delete_song(song_id: str) -> None:
        library.delete(song_id)

    @app.put("/api/admin/songs/{song_id}/image", dependencies=admin)
    async def upload_song_image(song_id: str, image: UploadFile) -> dict[str, Any]:
        library.get(song_id)
        data = await image.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Картинка больше 5 МБ")
        return library.set_image(song_id, data).public()

    @app.get("/api/admin/songs/{song_id}/image", dependencies=admin)
    async def song_image(song_id: str) -> Response:
        path = library.image_path(song_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Нет фото предмета")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/admin/music/{song_id}", dependencies=admin)
    async def song_music(song_id: str) -> Response:
        # Имя файла берётся только из songs.json, а не из запроса.
        path = library.music_path(song_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Нет файла песни")
        return FileResponse(path)

    return app


PLAYER_ACTIONS = frozenset({"play", "pause", "seek", "volume"})


def _bounded(value: Any, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return min(max(float(value), low), high)


def player_message(raw: str) -> dict[str, Any] | None:
    """Сообщение плеера между пультом и экраном зала. Всё постороннее отбрасывается."""
    if len(raw) > 500:
        return None
    try:
        msg = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(msg, dict):
        return None
    if msg.get("type") == "player_cmd" and msg.get("action") in PLAYER_ACTIONS:
        out: dict[str, Any] = {"type": "player_cmd", "action": msg["action"]}
        if msg["action"] == "seek":
            t = _bounded(msg.get("t"), 0, 3600)
            if t is None:
                return None
            out["t"] = t
        if msg["action"] == "volume":
            v = _bounded(msg.get("volume"), 0, 1)
            if v is None:
                return None
            out["volume"] = v
        return out
    if msg.get("type") == "player_status":
        t = _bounded(msg.get("t"), 0, 3600)
        duration = _bounded(msg.get("duration"), 0, 3600)
        volume = _bounded(msg.get("volume"), 0, 1)
        if t is None or volume is None:
            return None
        return {
            "type": "player_status",
            "t": t,
            "duration": duration,
            "volume": volume,
            "paused": bool(msg.get("paused")),
            # Песня ещё грузится или браузер экрана не дал включить звук.
            "ready": bool(msg.get("ready", True)),
            "blocked": bool(msg.get("blocked")),
        }
    return None


async def _auth_socket(ws: WebSocket, resolve: Callable[[str], Any]) -> Any:
    """Токен приходит первым сообщением, а не в адресе: адреса попадают в логи прокси."""
    try:
        msg = await asyncio.wait_for(ws.receive_json(), timeout=WS_AUTH_TIMEOUT_S)
    except (TimeoutError, WebSocketDisconnect, ValueError):
        with contextlib.suppress(RuntimeError):
            await ws.close(code=4401)
        return None
    token = msg.get("token") if isinstance(msg, dict) else None
    result = resolve(token) if isinstance(token, str) else None
    if result is None:
        with contextlib.suppress(RuntimeError):
            await ws.send_json({"type": "auth_failed"})
            await ws.close(code=4401)
    return result
