"""Local dashboard token and in-memory sessions."""

from collections import deque
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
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


def _replace_private(path, payload):
    fd, staging = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(staging, path)
    finally:
        Path(staging).unlink(missing_ok=True)


def create_token(state):
    token = secrets.token_urlsafe(32)
    _replace_private(_token_file(state), digest(token))
    return token


def issue_login_ticket(state):
    path = _token_file(state)
    with _ticket_lock(path) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        session = Sessions(state)
        generation = session._token_hash()
        if generation is None:
            create_token(state)
            generation = session._token_hash()
        ticket = secrets.token_urlsafe(32)
        _replace_private(path.with_name("open-ticket.json"), json.dumps({
            "digest": digest(ticket), "expires": time.time() + 60, "generation": generation.decode("ascii"),
        }))
        return ticket


def _ticket_lock(path):
    fd = os.open(path.with_name("open-ticket.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("Unsafe dashboard login lock")
    return os.fdopen(fd, "r+b")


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
            return self._new_session(now, generation)

    def _new_session(self, now, generation):
        self.sessions = {k: s for k, s in self.sessions.items() if s[1] > now and s[2] == generation}
        if len(self.sessions) >= 1024:
            return 429, None
        key = secrets.token_urlsafe(32)
        self.sessions[digest(key)] = (secrets.token_urlsafe(32), now + TTL, generation)
        return 200, key

    def open_ticket(self, ticket):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
            return 401, None
        path = self.path.with_name("open-ticket.json")
        with _ticket_lock(self.path) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = time.time()
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 512:
                    return 401, None
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                return 401, None
            with self.lock:
                generation = self._token_hash()
                if (generation is None or record["generation"] != generation.decode("ascii")
                        or record["expires"] <= now or not hmac.compare_digest(record["digest"], digest(ticket))):
                    return 401, None
                path.unlink()
                return self._new_session(now, generation)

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
