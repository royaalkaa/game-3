"""Комнаты: у каждой своя игра, свой код для QR и свои подключения."""

import math
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from fastapi import WebSocket

from photo_hunt.game import Game, GameError

# Без 0/O и 1/I: код читают с экрана и вводят руками.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6
TITLE_MAX_LEN = 60
MAX_ROUNDS = 20
# Больше одновременно открытых комнат у одного ведущего не бывает, а каждая держит фото в памяти.
MAX_ROOMS = 50
_CODE_ATTEMPTS = 10


class Wallpaper(StrEnum):
    """Готовые обои, как в игре «Давай познакомимся». Своё фото ведущего их перекрывает."""

    MUSIC = "music"
    SUNSET = "sunset"
    PEACH = "peach"
    OCEAN = "ocean"
    PASTEL = "pastel"


class AdvanceMode(StrEnum):
    HALF = "half"
    FIXED = "fixed"


@dataclass
class PlanRound:
    song_id: str
    mode: AdvanceMode = AdvanceMode.HALF
    advance: int | None = None
    # Свой предмет на этот раунд вместо предмета песни.
    item: str | None = None


def advance_for(step: PlanRound, alive: int, final: bool) -> int:
    """Сколько проходят дальше. В финале остаётся один, иначе половина или число ведущего.

    Число подрезается под живых игроков: хотя бы один должен выбыть и хотя бы один пройти.
    """
    if final:
        wanted = 1
    elif step.mode == AdvanceMode.HALF:
        wanted = math.ceil(alive / 2)
    else:
        wanted = step.advance or 1
    return max(1, min(wanted, alive - 1))


@dataclass
class Room:
    code: str
    title: str
    created_at: float
    plan: list[PlanRound] = field(default_factory=list)
    # Номер следующего раунда плана. Раунд, где никто не успел, переигрывается и номер не растёт.
    plan_pos: int = 0
    current_song_id: str | None = None
    # Время на фото текущего раунда берётся у его песни.
    current_hunt_seconds: float = 90
    # Предмет раунда вписан вручную: фото предмета у песни к нему не подходит.
    current_item_custom: bool = False
    wallpaper: Wallpaper = Wallpaper.MUSIC
    # Тумблер на пульте: проверяет ли фото модель. Выключен: каждое фото решает ведущий.
    ai_check: bool = True
    # Своё фото на фон. Живёт в памяти вместе с комнатой.
    # Версия меняет адрес картинки, чтобы браузер не взял старую из кэша.
    background: bytes | None = None
    background_type: str = ""
    background_version: int = 0
    game: Game = field(default_factory=Game)
    players_ws: dict[str, set[WebSocket]] = field(default_factory=dict)
    screens: set[WebSocket] = field(default_factory=set)
    # Сколько открыто экранов для зала (пульт подключается к тому же каналу, но это не экран).
    hall_count: int = 0
    screen_push_pending: bool = False
    # Время Unix, после которого комната удаляется вместе с игроками и фото. None — без срока.
    expires_at: float | None = None

    def expired(self, now: float) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def next_step(self) -> tuple[PlanRound, bool]:
        """Следующий раунд плана и признак финала."""
        if not self.plan:
            raise GameError("В комнате нет раундов, добавь песни в план")
        pos = min(self.plan_pos, len(self.plan) - 1)
        return self.plan[pos], pos == len(self.plan) - 1

    def reset(self) -> None:
        self.game.reset()
        self.plan_pos = 0
        self.current_song_id = None
        self.current_item_custom = False

    def look(self) -> dict[str, object]:
        """Что нужно любой странице комнаты, чтобы нарисовать её фон."""
        url = None
        if self.background is not None:
            url = f"/api/rooms/{self.code}/background?v={self.background_version}"
        return {
            "code": self.code,
            "title": self.title,
            "wallpaper": self.wallpaper,
            "background_url": url,
        }

    def summary(self) -> dict[str, object]:
        return {
            **self.look(),
            "phase": self.game.phase,
            "round_no": self.game.round_no,
            "rounds_total": len(self.plan),
            "players": len(self.game.players),
            "alive": len(self.game.alive_players()),
            "expires_at": _iso(self.expires_at),
        }


def _iso(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")


def clean_title(title: str) -> str:
    clean = " ".join(title.split())[:TITLE_MAX_LEN]
    if not clean:
        raise GameError("Введи название комнаты")
    return clean


def normalize_code(raw: str) -> str:
    return raw.strip().upper()


class RoomRegistry:
    def __init__(self) -> None:
        self._rooms: dict[str, Room] = {}

    def __len__(self) -> int:
        return len(self._rooms)

    def all(self) -> list[Room]:
        return sorted(self._rooms.values(), key=lambda r: r.created_at, reverse=True)

    def create(self, title: str, plan: list[PlanRound] | None = None) -> Room:
        clean = clean_title(title)
        if len(self._rooms) >= MAX_ROOMS:
            raise GameError(f"Открыто уже {MAX_ROOMS} комнат, удали ненужные")
        for _ in range(_CODE_ATTEMPTS):
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in self._rooms:
                room = Room(
                    code=code,
                    title=clean,
                    created_at=time.time(),
                    plan=list(plan or []),
                )
                self._rooms[code] = room
                return room
        raise GameError("Не удалось подобрать код, попробуй ещё раз")

    def get(self, raw_code: str) -> Room | None:
        return self._rooms.get(normalize_code(raw_code))

    def remove(self, code: str) -> Room | None:
        return self._rooms.pop(normalize_code(code), None)

    def take_expired(self, now: float) -> list[Room]:
        """Убирает из реестра комнаты, у которых вышел срок, и отдаёт их, чтобы закрыть."""
        gone = [room for room in self._rooms.values() if room.expired(now)]
        for room in gone:
            del self._rooms[room.code]
        return gone
