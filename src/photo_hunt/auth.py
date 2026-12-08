"""Вход ведущего: пароль из окружения, сессия в cookie, список сессий в памяти процесса."""

import secrets
import time
from collections import defaultdict, deque

SESSION_TTL_S = 12 * 60 * 60
LOGIN_WINDOW_S = 300
LOGIN_MAX_ATTEMPTS = 10
COOKIE_NAME = "ph_admin"


class TooManyAttemptsError(Exception):
    pass


class AdminAuth:
    def __init__(self, password: str, now=time.monotonic) -> None:
        self._password = password.encode()
        self._now = now
        self._sessions: dict[str, float] = {}
        self._attempts: defaultdict[str, deque[float]] = defaultdict(deque)

    def login(self, supplied: str, client_key: str) -> str | None:
        """Новая сессия или None при неверном пароле. Перебор ограничен по адресу клиента."""
        now = self._now()
        attempts = self._attempts[client_key]
        while attempts and now - attempts[0] > LOGIN_WINDOW_S:
            attempts.popleft()
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            raise TooManyAttemptsError
        attempts.append(now)
        if not secrets.compare_digest(supplied.encode(), self._password):
            return None
        attempts.clear()
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = now + SESSION_TTL_S
        return session_id

    def is_valid(self, session_id: str | None) -> bool:
        if not session_id:
            return False
        expires = self._sessions.get(session_id)
        if expires is None:
            return False
        if expires < self._now():
            del self._sessions[session_id]
            return False
        return True

    def logout(self, session_id: str | None) -> None:
        if session_id:
            self._sessions.pop(session_id, None)
