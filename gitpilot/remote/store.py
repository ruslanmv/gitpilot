"""Pairings and device tokens for remote control.

Stored through the web-session store's connection (SQLite locally, Postgres
when ``DATABASE_URL`` is set), in two tables of their own. Secrets are kept as
SHA-256 only: the device code a computer polls with, and the device token it
is given once.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

T_PAIRINGS = "gitpilot_remote_pairings"
T_DEVICES = "gitpilot_remote_devices"

#: A pairing code is good for this long.
PAIRING_TTL = 600
#: Pairings waiting for approval at once, across everyone.
MAX_PENDING = 500
#: Paired computers per owner.
MAX_DEVICES = 20
DEVICE_PREFIX = "gpd_"
#: No 0/O/1/I: the code is read off one screen and typed on another.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class PairingLimitError(RuntimeError):
    """Too many pairings are pending, or the owner has too many computers."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_code(code: str) -> str:
    """``abcd efgh`` and ``ABCD-EFGH`` are the same code."""
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def format_code(code: str) -> str:
    code = normalize_code(code)
    return f"{code[:4]}-{code[4:]}" if len(code) == 8 else code


@dataclass
class Device:
    """One paired computer."""

    id: str
    owner_key: str
    name: str
    created_at: float
    last_seen: float

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
        }


class RemoteStore:
    """Database access for pairings and devices."""

    def __init__(self, base: Any = None) -> None:
        if base is None:
            from ..auth.web_session import get_store

            base = get_store()
        self._s = base
        with self._s._lock, self._s._conn() as conn:
            conn.execute(
                f"""CREATE TABLE IF NOT EXISTS {T_PAIRINGS} (
                    device_hash TEXT PRIMARY KEY,
                    user_code   TEXT NOT NULL UNIQUE,
                    device_name TEXT NOT NULL,
                    status      TEXT NOT NULL,
                    owner_key   TEXT,
                    owner_label TEXT,
                    created_at  DOUBLE PRECISION NOT NULL
                )"""
            )
            conn.execute(
                f"""CREATE TABLE IF NOT EXISTS {T_DEVICES} (
                    id          TEXT PRIMARY KEY,
                    token_hash  TEXT NOT NULL UNIQUE,
                    owner_key   TEXT NOT NULL,
                    name        TEXT NOT NULL,
                    created_at  DOUBLE PRECISION NOT NULL,
                    last_seen   DOUBLE PRECISION NOT NULL
                )"""
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS {T_DEVICES}_owner ON {T_DEVICES} (owner_key)")

    # -- pairing -----------------------------------------------------------

    def start_pairing(self, device_name: str) -> tuple[str, str]:
        """Open a pairing. Returns ``(device_code, user_code)``; both are shown once."""
        s = self._s
        now = time.time()
        with s._lock, s._conn() as conn:
            s._x(conn, f"DELETE FROM {T_PAIRINGS} WHERE created_at < ?", (now - PAIRING_TTL,))
            pending = s._x(conn, f"SELECT COUNT(*) FROM {T_PAIRINGS}").fetchone()[0]
            if pending >= MAX_PENDING:
                raise PairingLimitError("too many pairings are waiting; try again in a few minutes")
            device_code = secrets.token_urlsafe(32)
            for _ in range(5):
                user_code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
                taken = s._x(
                    conn, f"SELECT 1 FROM {T_PAIRINGS} WHERE user_code = ?", (user_code,)
                ).fetchone()
                if not taken:
                    break
            else:  # pragma: no cover - 32**8 codes, 500 pending
                raise PairingLimitError("could not allocate a pairing code")
            s._x(
                conn,
                f"INSERT INTO {T_PAIRINGS}"
                " (device_hash, user_code, device_name, status, created_at)"
                " VALUES (?, ?, ?, 'pending', ?)",
                (_hash(device_code), user_code, (device_name or "computer")[:80], now),
            )
        return device_code, user_code

    def lookup(self, user_code: str) -> dict[str, Any] | None:
        """The pending pairing behind *user_code*, for the approval screen."""
        s = self._s
        with s._lock, s._conn() as conn:
            row = s._x(
                conn,
                f"SELECT device_name, created_at FROM {T_PAIRINGS}"
                " WHERE user_code = ? AND status = 'pending' AND created_at >= ?",
                (normalize_code(user_code), time.time() - PAIRING_TTL),
            ).fetchone()
        if row is None:
            return None
        return {"device_name": row[0], "expires_in": int(row[1] + PAIRING_TTL - time.time())}

    def decide(self, user_code: str, owner_key: str, owner_label: str, *, approve: bool) -> bool:
        """Approve or refuse a pending pairing. False if the code is unknown or expired."""
        s = self._s
        with s._lock, s._conn() as conn:
            if approve:
                count = s._x(
                    conn, f"SELECT COUNT(*) FROM {T_DEVICES} WHERE owner_key = ?", (owner_key,)
                ).fetchone()[0]
                if count >= MAX_DEVICES:
                    raise PairingLimitError(
                        f"this account already has {MAX_DEVICES} computers; remove one first"
                    )
            cursor = s._x(
                conn,
                f"UPDATE {T_PAIRINGS} SET status = ?, owner_key = ?, owner_label = ?"
                " WHERE user_code = ? AND status = 'pending' AND created_at >= ?",
                (
                    "approved" if approve else "denied",
                    owner_key,
                    owner_label[:120],
                    normalize_code(user_code),
                    time.time() - PAIRING_TTL,
                ),
            )
            return bool(cursor.rowcount)

    def poll(self, device_code: str) -> tuple[str, dict[str, Any] | None]:
        """What became of a pairing: ``pending``, ``denied``, ``expired`` or ``approved``.

        ``approved`` is answered exactly once, with the device token; the
        pairing is consumed in the same transaction that creates the device.
        """
        s = self._s
        digest = _hash(device_code or "")
        with s._lock, s._conn() as conn, s._atomic(conn):
            row = s._x(
                conn,
                f"SELECT status, device_name, owner_key, owner_label, created_at FROM {T_PAIRINGS}"
                " WHERE device_hash = ?",
                (digest,),
            ).fetchone()
            if row is None or row[4] < time.time() - PAIRING_TTL:
                s._x(conn, f"DELETE FROM {T_PAIRINGS} WHERE device_hash = ?", (digest,))
                return "expired", None
            status, name, owner_key, owner_label = row[0], row[1], row[2], row[3]
            if status == "pending":
                return "pending", None
            s._x(conn, f"DELETE FROM {T_PAIRINGS} WHERE device_hash = ?", (digest,))
            if status != "approved" or not owner_key:
                return "denied", None
            token = DEVICE_PREFIX + secrets.token_urlsafe(32)
            device_id = "dev_" + secrets.token_hex(8)
            now = time.time()
            s._x(
                conn,
                f"INSERT INTO {T_DEVICES} (id, token_hash, owner_key, name, created_at, last_seen)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (device_id, _hash(token), owner_key, name, now, now),
            )
        return "approved", {
            "device_id": device_id,
            "device_token": token,
            "device_name": name,
            "owner": owner_label or "",
        }

    # -- devices -----------------------------------------------------------

    def resolve_device(self, token: str) -> Device | None:
        """The device a token belongs to, or ``None``. Updates ``last_seen``."""
        if not token or not token.startswith(DEVICE_PREFIX) or len(token) > 200:
            return None
        s = self._s
        now = time.time()
        with s._lock, s._conn() as conn:
            row = s._x(
                conn,
                f"SELECT id, owner_key, name, created_at, last_seen FROM {T_DEVICES}"
                " WHERE token_hash = ?",
                (_hash(token),),
            ).fetchone()
            if row is None:
                return None
            if now - row[4] > 60:
                s._x(conn, f"UPDATE {T_DEVICES} SET last_seen = ? WHERE id = ?", (now, row[0]))
        return Device(id=row[0], owner_key=row[1], name=row[2], created_at=row[3], last_seen=now)

    def list_devices(self, owner_key: str) -> list[Device]:
        s = self._s
        with s._lock, s._conn() as conn:
            rows = s._x(
                conn,
                f"SELECT id, owner_key, name, created_at, last_seen FROM {T_DEVICES}"
                " WHERE owner_key = ? ORDER BY created_at",
                (owner_key,),
            ).fetchall()
        return [
            Device(id=r[0], owner_key=r[1], name=r[2], created_at=r[3], last_seen=r[4])
            for r in rows
        ]

    def get_device(self, owner_key: str, device_id: str) -> Device | None:
        return next((d for d in self.list_devices(owner_key) if d.id == device_id), None)

    def revoke(self, owner_key: str, device_id: str) -> bool:
        """Remove a computer; its token stops working at once."""
        s = self._s
        with s._lock, s._conn() as conn:
            cursor = s._x(
                conn,
                f"DELETE FROM {T_DEVICES} WHERE id = ? AND owner_key = ?",
                (device_id, owner_key),
            )
            return bool(cursor.rowcount)


_store: RemoteStore | None = None
_store_base: Any = None
_store_lock = threading.Lock()


def get_remote_store() -> RemoteStore:
    """The remote-control store over the current web-session store."""
    global _store, _store_base
    from ..auth.web_session import get_store

    base = get_store()
    with _store_lock:
        if _store is None or _store_base is not base:
            _store, _store_base = RemoteStore(base), base
        return _store
