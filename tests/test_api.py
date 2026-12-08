import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photo_hunt.app import create_app
from photo_hunt.config import Settings, VisionMode
from photo_hunt.rooms import CODE_ALPHABET
from photo_hunt.vision import CheckResult

HOST = "host-secret-123"
JPEG = bytes.fromhex("ffd8ff") + b"0" * 10
# Адрес HTTPS: cookie ведущего выдаётся с флагом Secure и по HTTP не уходит.
BASE = "https://testserver"


class ScriptedChecker:
    """Отвечает по предмету: удобно проверять разные исходы."""

    def __init__(self, result: CheckResult | None) -> None:
        self.result = result

    async def check(self, photo: bytes, item: str) -> CheckResult | None:
        return self.result


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# Два раунда: в первом проходят двое, второй финальный.
ROUNDS = [{"song_id": "a", "mode": "fixed", "advance": 2}, {"song_id": "a"}]


def login(client: TestClient) -> None:
    assert client.post("/api/admin/login", json={"password": HOST}).status_code == 204


@pytest.fixture
def setup(tmp_path: Path):
    music = tmp_path / "music"
    music.mkdir()
    (music / "song.mp3").write_bytes(b"ID3fake")
    songs = tmp_path / "songs.json"
    songs.write_text(
        json.dumps(
            [
                {
                    "id": "a",
                    "title": "A",
                    "item": "кружка",
                    "lyric": "л",
                    "file": "song.mp3",
                    "stop_at": 3,
                },
                {"id": "b", "title": "B", "item": "очки", "file": "../secret.txt"},
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    settings = Settings(
        host_token=HOST,
        vision_mode=VisionMode.FAKE,
        songs_file=songs,
        music_dir=music,
        public_url="https://game.test",
    )
    checker = ScriptedChecker(CheckResult(match=True, confidence=0.95, reason="ок"))
    clock = Clock()
    app = create_app(settings, checker=checker, clock=clock)
    with TestClient(app, base_url=BASE) as client:
        yield client, checker, clock, app


@pytest.fixture
def room(setup):
    """Ведущий вошёл и создал комнату. Возвращает клиента и код комнаты."""
    client, *_ = setup
    login(client)
    created = client.post("/api/admin/rooms", json={"title": "Корпоратив", "rounds": ROUNDS})
    assert created.status_code == 201
    return client, created.json()["code"]


def join(client, code, name):
    return client.post(f"/api/rooms/{code}/join", json={"name": name}).json()["token"]


def upload(client, code, token, data=JPEG):
    return client.post(
        f"/api/rooms/{code}/photo",
        files={"photo": ("p.jpg", data, "image/jpeg")},
        headers={"X-Player-Token": token},
    )


def start_hunt(client, code):
    assert client.post(f"/api/admin/rooms/{code}/next").status_code == 200
    assert client.post(f"/api/admin/rooms/{code}/hunt", json={}).status_code == 200


def test_pages(setup):
    client, *_ = setup
    assert "Фотоохота" in client.get("/").text
    assert client.get("/static/common.js").headers["cache-control"] == "no-cache"
    assert client.get("/play/ABCDEF").status_code == 200
    assert client.get("/screen/ABCDEF").status_code == 200
    assert "Комнаты" in client.get("/admin").text
    assert "Песни" in client.get("/songs").text
    old = client.get("/host", follow_redirects=False)
    assert old.status_code == 307 and old.headers["location"] == "/admin"


def test_login_sets_http_only_cookie_and_logout_drops_it(setup):
    client, *_ = setup
    assert client.get("/api/admin/me").status_code == 401
    r = client.post("/api/admin/login", json={"password": HOST})
    cookie = r.headers["set-cookie"]
    assert "ph_admin=" in cookie and "HttpOnly" in cookie and "Secure" in cookie
    assert "samesite=lax" in cookie.lower()
    assert client.get("/api/admin/me").json() == {"ok": True}
    assert client.post("/api/admin/logout").status_code == 204
    assert client.get("/api/admin/me").status_code == 401


def test_wrong_password_and_rate_limit(setup):
    client, *_ = setup
    for _ in range(10):
        assert client.post("/api/admin/login", json={"password": "nope"}).status_code == 401
    r = client.post("/api/admin/login", json={"password": HOST})
    assert r.status_code == 429


def test_admin_endpoints_require_login(setup):
    client, *_ = setup
    assert client.get("/api/admin/rooms").status_code == 401
    assert client.post("/api/admin/rooms", json={"title": "x", "rounds": ROUNDS}).status_code == 401
    assert client.get("/api/admin/songs").status_code == 401
    assert client.post("/api/admin/rooms/ABCDEF/finish").status_code == 401
    # Старый заголовок с паролем больше не пускает.
    assert client.get("/api/admin/rooms", headers={"X-Host-Token": HOST}).status_code == 401


def test_rooms_lifecycle(room):
    client, code = room
    assert len(code) == 6 and set(code) <= set(CODE_ALPHABET)
    rooms = client.get("/api/admin/rooms").json()
    assert rooms[0]["code"] == code and rooms[0]["title"] == "Корпоратив"
    assert rooms[0]["join_url"] == f"https://game.test/play/{code}"
    assert client.get(f"/api/rooms/{code}").json() == {
        "code": code,
        "title": "Корпоратив",
        "wallpaper": "music",
        "background_url": None,
    }
    # Код из адреса принимается в любом регистре.
    assert client.get(f"/api/rooms/{code.lower()}").status_code == 200
    blank = client.post("/api/admin/rooms", json={"title": "   ", "rounds": ROUNDS})
    assert blank.status_code == 409

    assert client.delete(f"/api/admin/rooms/{code}").status_code == 204
    assert client.get(f"/api/rooms/{code}").status_code == 404
    assert client.post(f"/api/rooms/{code}/join", json={"name": "a"}).status_code == 404
    assert client.get("/api/admin/rooms").json() == []


def test_unknown_or_malformed_room(setup):
    client, *_ = setup
    assert client.get("/api/rooms/ZZZZZZ").status_code == 404
    assert client.get("/api/rooms/..%2F..").status_code == 404
    assert client.get("/api/rooms/ZZZZZZ/qr.svg").status_code == 404


def test_qr_points_to_room(room):
    client, code = room
    qr = client.get(f"/api/rooms/{code}/qr.svg")
    assert qr.headers["content-type"] == "image/svg+xml"
    assert qr.content.startswith(b"<svg")


def test_rooms_are_isolated(room):
    client, code = room
    other = client.post("/api/admin/rooms", json={"title": "Вторая", "rounds": ROUNDS})
    other = other.json()["code"]
    t = join(client, code, "a")
    join(client, code, "b")
    start_hunt(client, code)
    # Токен из одной комнаты в другой не действует.
    assert upload(client, other, t).status_code == 401
    assert client.get(f"/api/admin/rooms/{other}/state").json()["players_total"] == 0
    assert client.get(f"/api/admin/rooms/{code}/state").json()["phase"] == "hunt"


def test_songs_hide_file_and_block_path_escape(room):
    client, _ = room
    songs = client.get("/api/admin/songs").json()
    assert songs[0]["has_music"] is True and "file" not in songs[0]
    assert client.get("/api/admin/music/a").content == b"ID3fake"
    assert client.get("/api/admin/music/b").status_code == 404
    assert client.get("/api/admin/music/zzz").status_code == 404


def test_song_editor_over_http(room, tmp_path: Path):
    client, _ = room
    created = client.post(
        "/api/admin/songs", json={"title": "Новая", "item": "очки", "stop_at": 10}
    )
    assert created.status_code == 201
    sid = created.json()["id"]
    assert client.post("/api/admin/songs", json={"title": "", "item": "x"}).status_code == 422

    updated = client.put(
        f"/api/admin/songs/{sid}", json={"title": "Новая", "item": "шапка", "stop_at": 12.3}
    ).json()
    assert updated["item"] == "шапка" and updated["has_music"] is False

    music = client.put(
        f"/api/admin/songs/{sid}/music", files={"music": ("x.mp3", b"ID3data", "audio/mpeg")}
    )
    assert music.json()["has_music"] is True
    assert client.get(f"/api/admin/music/{sid}").content == b"ID3data"
    bad = client.put(
        f"/api/admin/songs/{sid}/music", files={"music": ("x.mp3", b"<html>", "audio/mpeg")}
    )
    assert bad.status_code == 400
    missing = client.put("/api/admin/songs/zzz/music", files={"music": ("x", b"ID3", "audio/mpeg")})
    assert missing.status_code == 404

    saved = json.loads((tmp_path / "songs.json").read_text(encoding="utf-8"))
    assert [s["title"] for s in saved] == ["A", "B", "Новая"]

    assert client.delete(f"/api/admin/songs/{sid}").status_code == 204
    assert client.delete(f"/api/admin/songs/{sid}").status_code == 404
    assert [s["id"] for s in client.get("/api/admin/songs").json()] == ["a", "b"]


def test_music_size_limit(tmp_path: Path):
    settings = Settings(
        host_token=HOST,
        vision_mode=VisionMode.FAKE,
        songs_file=tmp_path / "songs.json",
        music_dir=tmp_path / "music",
        max_music_bytes=10,
        public_url="https://game.test",
    )
    app = create_app(settings, checker=ScriptedChecker(None))
    with TestClient(app, base_url=BASE) as client:
        login(client)
        sid = client.post("/api/admin/songs", json={"title": "A", "item": "x"}).json()["id"]
        r = client.put(f"/api/admin/songs/{sid}/music", files={"music": ("x", b"ID3" + b"0" * 20)})
        assert r.status_code == 413


def test_healthz(room):
    client, code = room
    join(client, code, "a")
    assert client.get("/healthz").json() == {"ok": True, "rooms": 1, "players": 1}


def test_full_round_over_http(room, setup):
    client, code = room
    _, _, clock, _ = setup
    tokens = [join(client, code, f"p{i}") for i in range(3)]
    music = client.post(f"/api/admin/rooms/{code}/next")
    assert music.json() == {"round_no": 1, "advance": 2}
    assert upload(client, code, tokens[0]).status_code == 409  # музыка ещё играет
    assert client.post(f"/api/admin/rooms/{code}/hunt", json={"duration_s": 30}).status_code == 200
    for i, t in enumerate(tokens):
        clock.now = float(i)
        assert upload(client, code, t).status_code == 202
    state = client.get(f"/api/admin/rooms/{code}/state").json()
    assert state["counts"]["accepted"] == 3
    assert [s["name"] for s in state["submissions"]] == ["p0", "p1", "p2"]
    assert client.post(f"/api/admin/rooms/{code}/finish").json() == {"survivors": 2}
    state = client.get(f"/api/admin/rooms/{code}/state").json()
    assert state["phase"] == "results"
    assert [s["name"] for s in state["survivors"]] == ["p0", "p1"]
    photo = client.get(f"/api/admin/rooms/{code}/photo/{state['survivors'][0]['submission_id']}")
    assert photo.content == JPEG


def test_photo_validation(room):
    client, code = room
    t = join(client, code, "a")
    join(client, code, "b")
    start_hunt(client, code)
    assert upload(client, code, "bad-token").status_code == 401
    assert upload(client, code, t, b"<svg/>").status_code == 400
    assert upload(client, code, t, JPEG + b"0" * 3_000_000).status_code == 413


def test_low_confidence_goes_to_host_and_host_decides(room, setup):
    client, code = room
    setup[1].result = CheckResult(match=True, confidence=0.3, reason="?")
    t = join(client, code, "a")
    join(client, code, "b")
    start_hunt(client, code)
    upload(client, code, t)
    sub = client.get(f"/api/admin/rooms/{code}/state").json()["submissions"][0]
    assert sub["verdict"] == "review"
    client.post(f"/api/admin/rooms/{code}/decide/{sub['id']}", json={"accept": True})
    assert client.get(f"/api/admin/rooms/{code}/state").json()["counts"]["accepted"] == 1


def test_unavailable_check_then_accept_all(room, setup):
    client, code = room
    setup[1].result = None
    t = join(client, code, "a")
    join(client, code, "b")
    start_hunt(client, code)
    upload(client, code, t)
    assert client.post(f"/api/admin/rooms/{code}/accept-review").json() == {"accepted": 1}


def test_game_error_is_readable(room):
    client, code = room
    r = client.post(f"/api/admin/rooms/{code}/next")
    assert r.status_code == 409
    assert r.json()["detail"] == "Нужно хотя бы два игрока"


def test_player_websocket_gets_state_reset_and_close(room):
    client, code = room
    t = join(client, code, "Аня")
    with client.websocket_connect(f"/ws/rooms/{code}/player") as ws:
        ws.send_json({"token": t})
        state = ws.receive_json()
        assert state["me"]["name"] == "Аня" and state["phase"] == "lobby"
        assert state["room"]["title"] == "Корпоратив"
        client.post(f"/api/admin/rooms/{code}/reset")
        assert ws.receive_json() == {"type": "reset"}

    t = join(client, code, "Боря")
    with client.websocket_connect(f"/ws/rooms/{code}/player") as ws:
        ws.send_json({"token": t})
        ws.receive_json()
        client.delete(f"/api/admin/rooms/{code}")
        assert ws.receive_json() == {"type": "closed"}


def test_player_websocket_rejects_bad_token_and_unknown_room(room):
    client, code = room
    with client.websocket_connect(f"/ws/rooms/{code}/player") as ws:
        ws.send_json({"token": "nope"})
        assert ws.receive_json() == {"type": "auth_failed"}
    with client.websocket_connect("/ws/rooms/ZZZZZZ/player") as ws:
        assert ws.receive_json() == {"type": "closed"}


def test_screen_websocket_uses_cookie(room):
    client, code = room
    # TestClient подключает сокет по ws://, и Secure-cookie сам не отправляет.
    # Браузер ходит по wss:// и отправляет её, поэтому здесь cookie передаётся явно.
    cookie = {"cookie": f"ph_admin={client.cookies['ph_admin']}"}
    with client.websocket_connect(f"/ws/rooms/{code}/screen", headers=cookie) as ws:
        state = ws.receive_json()
        assert state["join_url"] == f"https://game.test/play/{code}"
        assert state["room"]["title"] == "Корпоратив"
    with client.websocket_connect(f"/ws/rooms/{code}/screen") as ws:
        assert ws.receive_json() == {"type": "auth_failed"}


def test_item_hidden_from_players_during_music(room):
    client, code = room
    t = join(client, code, "a")
    join(client, code, "b")
    client.post(f"/api/admin/rooms/{code}/next")
    with client.websocket_connect(f"/ws/rooms/{code}/player") as ws:
        ws.send_json({"token": t})
        assert ws.receive_json()["item"] is None


def test_settings_fail_fast():
    with pytest.raises(ValueError):
        Settings(host_token=HOST, vision_mode=VisionMode.OPENAI, openai_api_key=None)
    with pytest.raises(ValueError):
        Settings(host_token="short", vision_mode=VisionMode.FAKE)


def test_player_messages_relay_between_screens(room):
    client, code = room
    cookie = {"cookie": f"ph_admin={client.cookies['ph_admin']}"}
    url = f"/ws/rooms/{code}/screen"
    with client.websocket_connect(url, headers=cookie) as hall:
        hall.receive_json()
        with client.websocket_connect(url, headers=cookie) as pult:
            pult.receive_json()
            hall.receive_json()  # экран получил состояние после подключения пульта
            # Мусор и чужие поля отбрасываются, до экрана доходит только команда.
            pult.send_text("not json")
            pult.send_json({"type": "player_cmd", "action": "explode"})
            pult.send_json({"type": "player_cmd", "action": "seek", "t": 99999, "x": 1})
            assert hall.receive_json() == {"type": "player_cmd", "action": "seek", "t": 3600.0}
            hall.send_json(
                {"type": "player_status", "t": 12.5, "duration": 200, "paused": 0, "volume": 2}
            )
            assert pult.receive_json() == {
                "type": "player_status",
                "t": 12.5,
                "duration": 200.0,
                "volume": 1.0,
                "paused": False,
                "ready": True,
                "blocked": False,
            }


def test_player_message_validation():
    from photo_hunt.app import player_message

    assert player_message('{"type":"player_cmd","action":"pause"}') == {
        "type": "player_cmd",
        "action": "pause",
    }
    assert player_message('{"type":"player_cmd","action":"volume","volume":"loud"}') is None
    assert player_message('{"type":"player_status","t":true,"volume":1}') is None
    assert player_message("[1,2]") is None
    assert player_message("x" * 600) is None


def test_hall_online_flag(room):
    client, code = room
    cookie = {"cookie": f"ph_admin={client.cookies['ph_admin']}"}
    with client.websocket_connect(f"/ws/rooms/{code}/screen", headers=cookie) as pult:
        assert pult.receive_json()["hall_online"] is False
        with client.websocket_connect(f"/ws/rooms/{code}/screen?role=hall", headers=cookie) as hall:
            hall.receive_json()
            assert pult.receive_json()["hall_online"] is True
        assert pult.receive_json()["hall_online"] is False


def test_room_expiry_and_edit(room):
    client, code = room
    from datetime import UTC, datetime, timedelta

    soon = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    edited = client.patch(
        f"/api/admin/rooms/{code}",
        json={"title": "  Новый   год ", "wallpaper": "ocean", "expires_at": soon},
    )
    assert edited.status_code == 200, edited.text
    listed = client.get("/api/admin/rooms").json()[0]
    assert listed["title"] == "Новый год"
    assert listed["wallpaper"] == "ocean"
    assert listed["expires_at"].endswith("Z")

    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert (
        client.patch(
            f"/api/admin/rooms/{code}", json={"title": "x", "expires_at": past}
        ).status_code
        == 422
    )
    far = (datetime.now(UTC) + timedelta(days=400)).isoformat()
    assert (
        client.post(
            "/api/admin/rooms", json={"title": "x", "rounds": ROUNDS, "expires_at": far}
        ).status_code
        == 422
    )

    # Срок вышел: комнаты больше нет ни в списке, ни по ссылке.
    app_room = client.app.state.rooms.get(code)
    app_room.expires_at = 1.0
    assert client.get(f"/api/rooms/{code}").status_code == 404
    assert client.get("/api/admin/rooms").json() == []
