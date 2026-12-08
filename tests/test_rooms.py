import pytest

from photo_hunt import rooms as rooms_module
from photo_hunt.auth import LOGIN_MAX_ATTEMPTS, SESSION_TTL_S, AdminAuth, TooManyAttemptsError
from photo_hunt.game import GameError
from photo_hunt.rooms import CODE_ALPHABET, CODE_LENGTH, MAX_ROOMS, RoomRegistry


def test_create_get_remove():
    reg = RoomRegistry()
    room = reg.create("  Вечер   пятницы ")
    assert room.title == "Вечер пятницы"
    assert len(room.code) == CODE_LENGTH and set(room.code) <= set(CODE_ALPHABET)
    assert reg.get(room.code.lower()) is room
    assert reg.remove(room.code) is room
    assert reg.get(room.code) is None


def test_empty_title_and_limit():
    reg = RoomRegistry()
    with pytest.raises(GameError):
        reg.create("   ")
    for i in range(MAX_ROOMS):
        reg.create(f"r{i}")
    with pytest.raises(GameError):
        reg.create("лишняя")


def test_code_collision_retries(monkeypatch):
    reg = RoomRegistry()
    first = reg.create("a")
    picks = iter(list(first.code) + ["B"] * CODE_LENGTH)
    monkeypatch.setattr(rooms_module.secrets, "choice", lambda _: next(picks))
    second = reg.create("b")
    assert second.code == "B" * CODE_LENGTH


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_auth_session_expires():
    clock = FakeClock()
    auth = AdminAuth("password1", now=clock)
    assert auth.login("wrong", "ip") is None
    session = auth.login("password1", "ip")
    assert auth.is_valid(session)
    clock.now += SESSION_TTL_S + 1
    assert not auth.is_valid(session)
    assert not auth.is_valid(None)


def test_auth_logout_and_rate_limit():
    clock = FakeClock()
    auth = AdminAuth("password1", now=clock)
    session = auth.login("password1", "ip")
    auth.logout(session)
    assert not auth.is_valid(session)
    for _ in range(LOGIN_MAX_ATTEMPTS):
        auth.login("wrong", "ip")
    with pytest.raises(TooManyAttemptsError):
        auth.login("password1", "ip")
    # Другой адрес не блокируется, а через пять минут блокировка снимается.
    assert auth.login("password1", "other") is not None
    clock.now += 301
    assert auth.login("password1", "ip") is not None
