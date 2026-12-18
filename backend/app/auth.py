"""Local Argon2 authentication and server-side opaque sessions."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    session_hash: str
    csrf_token: str


class AuthRepository:
    """Versioned authentication store; session identifiers are never stored raw."""

    def __init__(self, path: Path, *, idle_seconds: int = 1800, absolute_seconds: int = 43200) -> None:
        self.path = path
        self.idle_seconds = idle_seconds
        self.absolute_seconds = absolute_seconds

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def initialize(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=1").fetchone():
                db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE accounts(
                  id TEXT PRIMARY KEY, username TEXT NOT NULL, username_normalized TEXT NOT NULL UNIQUE,
                  password_hash TEXT NOT NULL, created_at TEXT NOT NULL, disabled_at TEXT);
                CREATE TABLE auth_sessions(
                  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                  csrf_token TEXT NOT NULL, created_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                  idle_expires_at TEXT NOT NULL, absolute_expires_at TEXT NOT NULL, revoked_at TEXT);
                CREATE INDEX auth_sessions_user ON auth_sessions(user_id, revoked_at, absolute_expires_at);
                CREATE TABLE login_attempts(
                  subject_hash TEXT PRIMARY KEY, failures INTEGER NOT NULL, window_started_at TEXT NOT NULL,
                  blocked_until TEXT);
                INSERT INTO schema_migrations(version, applied_at) VALUES(1, datetime('now'));
                COMMIT;
                """)
        try:
            self.path.chmod(0o600)
        except FileNotFoundError:
            pass

    @staticmethod
    def normalize_username(username: str) -> str:
        return username.strip().casefold()

    def create_account(self, user_id: str, username: str, normalized: str, password_hash: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO accounts(id,username,username_normalized,password_hash,created_at) VALUES(?,?,?,?,?)",
                       (user_id, username.strip(), normalized, password_hash, _stamp(datetime.now(UTC))))

    def account_count(self) -> int:
        with self.connect() as db:
            return int(db.execute("SELECT count(*) FROM accounts WHERE disabled_at IS NULL").fetchone()[0])

    def delete_account(self, user_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM accounts WHERE id=?", (user_id,))

    def account_by_username(self, normalized: str) -> sqlite3.Row | None:
        with self.connect() as db:
            return db.execute("SELECT id,username,username_normalized,password_hash FROM accounts WHERE username_normalized=? AND disabled_at IS NULL", (normalized,)).fetchone()

    def blocked(self, normalized: str, now: datetime | None = None) -> bool:
        current = now or datetime.now(UTC)
        with self.connect() as db:
            row = db.execute("SELECT blocked_until FROM login_attempts WHERE subject_hash=?", (_digest(normalized),)).fetchone()
            return bool(row and row[0] and _parse(row[0]) > current)

    def failed_login(self, normalized: str, *, maximum: int = 5, window_seconds: int = 60, lock_seconds: int = 60) -> None:
        current = datetime.now(UTC)
        key = _digest(normalized)
        with self.connect() as db:
            row = db.execute("SELECT failures,window_started_at FROM login_attempts WHERE subject_hash=?", (key,)).fetchone()
            if row is None or _parse(row["window_started_at"]) < current - timedelta(seconds=window_seconds):
                failures, started = 1, current
            else:
                failures, started = int(row["failures"]) + 1, _parse(row["window_started_at"])
            blocked_until = _stamp(current + timedelta(seconds=lock_seconds)) if failures >= maximum else None
            db.execute("INSERT INTO login_attempts(subject_hash,failures,window_started_at,blocked_until) VALUES(?,?,?,?) "
                       "ON CONFLICT(subject_hash) DO UPDATE SET failures=excluded.failures,window_started_at=excluded.window_started_at,blocked_until=excluded.blocked_until",
                       (key, failures, _stamp(started), blocked_until))

    def clear_login_failures(self, normalized: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM login_attempts WHERE subject_hash=?", (_digest(normalized),))

    def create_session(self, user_id: str, *, now: datetime | None = None) -> tuple[str, str]:
        current = now or datetime.now(UTC)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("INSERT INTO auth_sessions(token_hash,user_id,csrf_token,created_at,last_seen_at,idle_expires_at,absolute_expires_at) VALUES(?,?,?,?,?,?,?)",
                       (_digest(token), user_id, csrf, _stamp(current), _stamp(current), _stamp(current + timedelta(seconds=self.idle_seconds)), _stamp(current + timedelta(seconds=self.absolute_seconds))))
        return token, csrf

    def validate_session(self, token: str, *, touch: bool = True, now: datetime | None = None) -> Principal | None:
        current, token_hash = now or datetime.now(UTC), _digest(token)
        with self.connect() as db:
            row = db.execute("SELECT s.*,a.username FROM auth_sessions s JOIN accounts a ON a.id=s.user_id "
                             "WHERE s.token_hash=? AND s.revoked_at IS NULL AND a.disabled_at IS NULL", (token_hash,)).fetchone()
            if row is None:
                return None
            if _parse(row["idle_expires_at"]) <= current or _parse(row["absolute_expires_at"]) <= current:
                db.execute("UPDATE auth_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (_stamp(current), token_hash))
                return None
            if touch:
                idle_expiry = min(current + timedelta(seconds=self.idle_seconds), _parse(row["absolute_expires_at"]))
                db.execute("UPDATE auth_sessions SET last_seen_at=?,idle_expires_at=? WHERE token_hash=?", (_stamp(current), _stamp(idle_expiry), token_hash))
            return Principal(row["user_id"], row["username"], token_hash, row["csrf_token"])

    def revoke(self, token: str, *, now: datetime | None = None) -> None:
        with self.connect() as db:
            db.execute("UPDATE auth_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (_stamp(now or datetime.now(UTC)), _digest(token)))

    def revoke_all(self, user_id: str, *, now: datetime | None = None) -> None:
        with self.connect() as db:
            db.execute("UPDATE auth_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (_stamp(now or datetime.now(UTC)), user_id))


class AuthService:
    def __init__(self, repository: AuthRepository) -> None:
        self.repository = repository
        self.hasher = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1, hash_len=32, salt_len=16)
        self.dummy_hash = self.hasher.hash(secrets.token_urlsafe(24))

    def hash_password(self, password: str) -> str:
        return self.hasher.hash(password)

    def verify_password(self, encoded: str, password: str) -> bool:
        try:
            return self.hasher.verify(encoded, password)
        except (VerifyMismatchError, InvalidHashError):
            return False
