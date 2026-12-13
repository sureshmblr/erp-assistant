"""In-memory store of logged-in users.

The browser only holds a random session id in an HttpOnly cookie. The ERP session,
chat history and generated files live here on the server. Restarting the app logs
everyone out, which is acceptable for v1 (single process).
"""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from .adapters import ERPSession


@dataclass
class GeneratedFile:
    filename: str
    content: bytes
    media_type: str
    created: float = field(default_factory=time.time)


@dataclass
class AppSession:
    id: str
    erp: ERPSession
    is_admin: bool
    csrf_token: str
    last_seen: float = field(default_factory=time.time)
    conversations: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    files: dict[str, GeneratedFile] = field(default_factory=dict)

    def add_file(self, filename: str, content: bytes, media_type: str) -> str:
        # keep memory bounded: drop oldest beyond 30 files
        if len(self.files) >= 30:
            oldest = min(self.files, key=lambda k: self.files[k].created)
            self.files.pop(oldest, None)
        fid = secrets.token_urlsafe(12)
        self.files[fid] = GeneratedFile(filename, content, media_type)
        return fid


class SessionStore:
    def __init__(self, idle_minutes: int):
        self._sessions: dict[str, AppSession] = {}
        self._idle = idle_minutes * 60
        self._lock = asyncio.Lock()

    async def create(self, erp: ERPSession, is_admin: bool) -> AppSession:
        sid = secrets.token_urlsafe(32)
        s = AppSession(id=sid, erp=erp, is_admin=is_admin, csrf_token=secrets.token_urlsafe(24))
        async with self._lock:
            self._sessions[sid] = s
        return s

    def get(self, sid: str | None) -> AppSession | None:
        if not sid:
            return None
        s = self._sessions.get(sid)
        if s is None:
            return None
        if time.time() - s.last_seen > self._idle:
            self._sessions.pop(sid, None)
            return None
        s.last_seen = time.time()
        return s

    async def remove(self, sid: str) -> AppSession | None:
        async with self._lock:
            return self._sessions.pop(sid, None)

    def expired(self) -> list[AppSession]:
        now = time.time()
        gone = [s for s in self._sessions.values() if now - s.last_seen > self._idle]
        for s in gone:
            self._sessions.pop(s.id, None)
        return gone
