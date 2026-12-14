"""Sign-in against MinIO itself.

The app stores no credentials of its own: an operator signs in with the MinIO
administrator account they already have, and those credentials live in a
server-side session for the length of that session only. Nothing is written to
disk, and restarting the container signs everyone out.
"""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass, field

from .store import Store, StoreError

COOKIE = "bidas_admin"
IDLE_TIMEOUT = int(os.environ.get("ADMIN_IDLE_TIMEOUT", 8 * 3600))


@dataclass
class Session:
    endpoint: str
    access_key: str
    secret_key: str
    secure: bool
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    seen: float = field(default_factory=time.time)
    flash: str | None = None

    def store(self) -> Store:
        return Store(self.endpoint, self.access_key, self.secret_key, self.secure)


class Sessions:
    """In-memory only, on purpose -- see the module docstring."""

    def __init__(self) -> None:
        self._live: dict[str, Session] = {}

    def login(self, endpoint: str, access_key: str, secret_key: str, secure: bool) -> str:
        session = Session(endpoint, access_key, secret_key, secure)
        info = session.store().check_admin()  # raises StoreError if refused
        if not info:
            raise StoreError("이 계정으로는 관리자 정보를 읽을 수 없습니다.")
        sid = secrets.token_urlsafe(32)
        self._live[sid] = session
        return sid

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        session = self._live.get(sid)
        if session is None:
            return None
        if time.time() - session.seen > IDLE_TIMEOUT:
            self._live.pop(sid, None)
            return None
        session.seen = time.time()
        return session

    def logout(self, sid: str | None) -> None:
        if sid:
            self._live.pop(sid, None)
