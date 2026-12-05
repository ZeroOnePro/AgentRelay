"""Local dashboard token and in-memory sessions."""

from collections import deque
from datetime import datetime, timezone
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import stat
import tempfile
import threading
import time

COOKIE = "harness_dashboard_session"
TTL = 12 * 3600


def _token_file(state):
    folder = Path(state) / "dashboard"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise ValueError("Unsafe dashboard token directory")
    return folder / "token.sha256"


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_token(state):
    path = _token_file(state)
    token = secrets.token_urlsafe(32)
    fd, staging = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(digest(token))
            out.flush()
            os.fsync(out.fileno())
        os.replace(staging, path)
    finally:
        Path(staging).unlink(missing_ok=True)
    return token


def revoke_token(state):
    _token_file(state).unlink(missing_ok=True)


class Sessions:
    def __init__(self, state):
        self.path = _token_file(state)
        self.lock = threading.Lock()
        self.failures = deque(maxlen=5)
        self.sessions = {}

    def _token_hash(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size != 64:
                return None
            value = handle.read(65)
        return value if len(value) == 64 else None

    def login(self, token):
        now = time.time()
        with self.lock:
            while self.failures and self.failures[0] <= now - 60:
                self.failures.popleft()
            if len(self.failures) >= 5:
                return 429, None
            generation = self._token_hash()
            supplied = digest(token).encode("ascii")
            if not hmac.compare_digest(generation or (b"0" * 64), supplied) or generation is None:
                self.failures.append(now)
                return 401, None
            self.sessions = {k: s for k, s in self.sessions.items() if s[1] > now and s[2] == generation}
            if len(self.sessions) >= 1024:
                return 429, None
            key = secrets.token_urlsafe(32)
            self.sessions[digest(key)] = (secrets.token_urlsafe(32), now + TTL, generation)
            return 200, key

    def get(self, key):
        if not key or len(key) > 128:
            return None
        token = digest(key)
        with self.lock:
            entry = self.sessions.get(token)
            if entry is None:
                return None
            csrf, expires_at, generation = entry
            if expires_at <= time.time() or generation != self._token_hash():
                self.sessions.pop(token, None)
                return None
            return {"csrf_token": csrf, "expires_at": datetime.fromtimestamp(expires_at, timezone.utc).isoformat()}

    def logout(self, key):
        with self.lock:
            self.sessions.pop(digest(key), None)
