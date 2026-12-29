"""The relay: between a paired computer and its owner's other devices.

Runs on the backend people sign in to. A computer talks to the *host channel*
with its device token; a signed-in browser talks to the *viewer* endpoints and
only ever sees computers paired to the same owner. What the computers send is
held in memory, bounded, and never written to disk: a restart of the relay
empties it and the computers fill it again.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .client import DEVICE_HEADER, MAX_TEXT, RemoteControlClient, get_client
from .store import (
    PAIRING_TTL,
    Device,
    PairingLimitError,
    format_code,
    get_remote_store,
)

#: A computer is shown as online if it was heard from this recently.
ONLINE_WINDOW = 45.0
MAX_SESSIONS = 100
MAX_EVENTS_PER_SESSION = 1500
MAX_EVENT_BYTES = 100_000
MAX_PUSH_EVENTS = 500
MAX_COMMANDS = 100
MAX_WAIT = 25.0
COMMAND_TYPES = {"open", "message", "approve", "stop"}


@dataclass
class _Channel:
    seq: int = 0
    events: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=MAX_EVENTS_PER_SESSION)
    )


@dataclass
class _Host:
    """What one computer last told the relay, and what is waiting for it."""

    last_seen: float = 0.0
    sessions: list[dict[str, Any]] = field(default_factory=list)
    channels: dict[str, _Channel] = field(default_factory=dict)
    commands: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=MAX_COMMANDS))
    has_command: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def online(self) -> bool:
        return time.time() - self.last_seen < ONLINE_WINDOW


_hosts: dict[str, _Host] = {}


def _host(device_id: str) -> _Host:
    host = _hosts.get(device_id)
    if host is None:
        host = _hosts[device_id] = _Host()
    return host


def reset_relay() -> None:
    """Forget everything computers have sent (tests)."""
    _hosts.clear()


def _trim(value: Any, limit: int = 200) -> Any:
    return value[:limit] if isinstance(value, str) else value


def _store_push(host: _Host, sessions: Any, events: Any) -> None:
    host.last_seen = time.time()
    if isinstance(sessions, list):
        host.sessions = [
            {
                key: _trim(row.get(key))
                for key in ("id", "name", "repo", "branch", "updated_at", "message_count", "state")
            }
            for row in sessions[:MAX_SESSIONS]
            if isinstance(row, dict) and row.get("id")
        ]
    stored = False
    for event in (events if isinstance(events, list) else [])[:MAX_PUSH_EVENTS]:
        if not isinstance(event, dict):
            continue
        session_id = str(event.get("session_id") or "")[:64]
        if not session_id:
            continue
        kept = event
        if len(json.dumps(event, default=str)) > MAX_EVENT_BYTES:
            kept = {
                "type": "remote_notice",
                "level": "info",
                "text": "An event was too large to relay.",
            }
        if session_id not in host.channels and len(host.channels) >= MAX_SESSIONS:
            continue
        channel = host.channels.setdefault(session_id, _Channel())
        channel.seq += 1
        # The computer's own sequence number restarts with it; the relay's does not.
        channel.events.append({**kept, "session_id": session_id, "seq": channel.seq})
        stored = True
    if stored or isinstance(sessions, list):
        changed, host.changed = host.changed, asyncio.Event()
        changed.set()


class PairStart(BaseModel):
    device_name: str = Field(default="computer", max_length=80)


class PairPoll(BaseModel):
    device_code: str = Field(max_length=200)


class PairDecision(BaseModel):
    user_code: str = Field(max_length=32)
    approve: bool = True


class HostPush(BaseModel):
    sessions: list[dict[str, Any]] | None = None
    events: list[dict[str, Any]] = Field(default_factory=list)


class HostPoll(BaseModel):
    wait: float = 20.0


class Command(BaseModel):
    type: str
    session_id: str = Field(max_length=64)
    text: str = Field(default="", max_length=MAX_TEXT)
    request_id: str = Field(default="", max_length=200)
    approved: bool = False


class LocalEnable(BaseModel):
    name: str = Field(default="", max_length=80)
    mode: str = ""


def build_remote_router() -> Any:
    """``/api/remote/*``: pairing, the host channel, the viewer, local control."""

    from ..auth.deployment import multi_user, public_base_url
    from ..auth.web_session import current_session

    router = APIRouter(prefix="/api/remote", tags=["remote-control"])

    # -- who is asking ---------------------------------------------------------

    def _owner() -> tuple[str, str]:
        """A stable key for the signed-in person, and a label to show them."""
        session = current_session()
        if session is not None:
            if session.account_id:
                label = "your account"
                try:
                    from ..auth.accounts import get_account_store

                    account = get_account_store().get_by_id(session.account_id)
                    label = getattr(account, "email", "") or label
                except Exception:  # noqa: BLE001 - the label is cosmetic
                    label = "your account"
                return f"acct:{session.account_id}", label
            for provider in sorted(session.credentials):
                profile = session.credentials[provider].profile or {}
                identity = profile.get("id") or profile.get("login") or profile.get("username")
                if identity:
                    label = str(profile.get("login") or profile.get("username") or identity)
                    return f"{provider}:{identity}", f"{label} ({provider})"
        if not multi_user():
            # A relay on a personal server has one owner: whoever runs it.
            return "local", "this server"
        raise HTTPException(status_code=401, detail="Sign in to use remote control.")

    def _device(token: str | None) -> Device:
        device = get_remote_store().resolve_device(token or "")
        if device is None:
            raise HTTPException(status_code=401, detail="Unknown or removed device.")
        return device

    def _owned(device_id: str) -> Device:
        owner_key, _ = _owner()
        device = get_remote_store().get_device(owner_key, device_id)
        if device is None:
            raise HTTPException(status_code=404, detail="No such computer.")
        return device

    # -- pairing ---------------------------------------------------------------

    @router.post("/pair/start")
    async def pair_start(req: PairStart, request: Request) -> dict[str, Any]:
        """A computer asks to be paired. Public: the code is worthless until approved."""
        try:
            device_code, user_code = get_remote_store().start_pairing(req.device_name)
        except PairingLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        # Where people open the web app. On a split deployment (a static site in
        # front of this backend) that is not this server's own address.
        base = (
            (os.getenv("GITPILOT_REMOTE_PAIR_URL") or "").strip().rstrip("/")
            or public_base_url()
            or str(request.base_url).rstrip("/")
        )
        code = format_code(user_code)
        return {
            "device_code": device_code,
            "user_code": code,
            "verification_url": f"{base}/?pair={code}",
            "expires_in": PAIRING_TTL,
            "interval": 3,
        }

    @router.post("/pair/poll")
    async def pair_poll(req: PairPoll, response: Response) -> dict[str, Any]:
        status, granted = get_remote_store().poll(req.device_code)
        if status == "pending":
            response.status_code = 202
            return {"status": "pending"}
        if status == "approved" and granted:
            return granted
        raise HTTPException(
            status_code=400,
            detail="The pairing was refused."
            if status == "denied"
            else "The pairing code expired.",
        )

    @router.get("/pair/lookup")
    async def pair_lookup(user_code: str) -> dict[str, Any]:
        """What a code would pair, shown to the owner before they approve."""
        _owner()
        found = get_remote_store().lookup(user_code)
        if found is None:
            raise HTTPException(status_code=404, detail="That code is not waiting for approval.")
        return found

    @router.post("/pair/approve")
    async def pair_approve(req: PairDecision) -> dict[str, Any]:
        owner_key, label = _owner()
        try:
            done = get_remote_store().decide(req.user_code, owner_key, label, approve=req.approve)
        except PairingLimitError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not done:
            raise HTTPException(status_code=404, detail="That code is not waiting for approval.")
        return {"status": "approved" if req.approve else "denied"}

    # -- the owner's computers ---------------------------------------------------

    @router.get("/hosts")
    async def hosts() -> dict[str, Any]:
        owner_key, _ = _owner()
        result = []
        for device in get_remote_store().list_devices(owner_key):
            host = _hosts.get(device.id)
            result.append(
                {
                    **device.public(),
                    "online": bool(host and host.online()),
                    "sessions": host.sessions if host and host.online() else [],
                }
            )
        return {"hosts": result}

    @router.delete("/hosts/{device_id}")
    async def remove_host(device_id: str) -> dict[str, Any]:
        owner_key, _ = _owner()
        if not get_remote_store().revoke(owner_key, device_id):
            raise HTTPException(status_code=404, detail="No such computer.")
        _hosts.pop(device_id, None)
        return {"removed": True}

    @router.get("/hosts/{device_id}/events")
    async def host_events(
        device_id: str, session_id: str, after: int = 0, wait: float = 20.0
    ) -> dict[str, Any]:
        """Events of one session on one computer after *after* (long-poll)."""
        device = _owned(device_id)
        host = _host(device.id)

        def _read() -> list[dict[str, Any]]:
            channel = host.channels.get(session_id)
            if channel is None:
                return []
            # A cursor ahead of the relay means the relay restarted: start over.
            floor = after if after <= channel.seq else 0
            return [event for event in channel.events if event["seq"] > floor]

        found = _read()
        if not found and wait > 0:
            try:
                await asyncio.wait_for(host.changed.wait(), timeout=min(wait, MAX_WAIT))
            except TimeoutError:
                pass
            found = _read()
        channel = host.channels.get(session_id)
        return {
            "events": found,
            "next": found[-1]["seq"] if found else min(after, channel.seq if channel else 0),
            "online": host.online(),
        }

    @router.post("/hosts/{device_id}/commands")
    async def send_command(device_id: str, req: Command) -> dict[str, Any]:
        """Queue something for the computer to do: open, message, approve, stop."""
        device = _owned(device_id)
        if req.type not in COMMAND_TYPES:
            raise HTTPException(status_code=400, detail="Unknown command.")
        host = _host(device.id)
        if not host.online():
            raise HTTPException(status_code=409, detail="That computer is offline.")
        if len(host.commands) >= MAX_COMMANDS:
            raise HTTPException(status_code=429, detail="Too many commands are waiting.")
        command = {"id": uuid.uuid4().hex[:12], **req.model_dump()}
        host.commands.append(command)
        host.has_command.set()
        return {"command_id": command["id"]}

    # -- the host channel (device token) -------------------------------------------

    @router.post("/host/push")
    async def host_push(
        req: HostPush, x_gitpilot_device: str | None = Header(default=None, alias=DEVICE_HEADER)
    ) -> dict[str, Any]:
        device = _device(x_gitpilot_device)
        _store_push(_host(device.id), req.sessions, req.events)
        return {"ok": True}

    @router.post("/host/poll")
    async def host_poll(
        req: HostPoll, x_gitpilot_device: str | None = Header(default=None, alias=DEVICE_HEADER)
    ) -> dict[str, Any]:
        device = _device(x_gitpilot_device)
        host = _host(device.id)
        host.last_seen = time.time()
        if not host.commands:
            host.has_command.clear()
            try:
                await asyncio.wait_for(
                    host.has_command.wait(), timeout=max(0.0, min(req.wait, MAX_WAIT))
                )
            except TimeoutError:
                pass
        commands = list(host.commands)
        host.commands.clear()
        host.has_command.clear()
        host.last_seen = time.time()
        return {"commands": commands}

    # -- this computer (never on a shared server) -----------------------------------

    def _local(request: Request) -> RemoteControlClient:
        """The local client, for a request that really comes from this computer's UI."""
        if multi_user():
            raise HTTPException(status_code=404, detail="Not available on a shared server.")
        origin = request.headers.get("origin") or ""
        if origin:
            # Switching remote control on must not be something a web page
            # elsewhere can do to a server on localhost.
            host = origin.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
            own = (request.headers.get("host") or "").split(":", 1)[0].lower()
            if host not in {own, "localhost", "127.0.0.1", "[::1]"}:
                raise HTTPException(status_code=403, detail="Not allowed from this origin.")
        return get_client()

    @router.get("/local/status")
    async def local_status() -> dict[str, Any]:
        if multi_user():
            return {"available": False, "state": "off"}
        return get_client().status()

    @router.post("/local/enable")
    async def local_enable(req: LocalEnable, request: Request) -> dict[str, Any]:
        return await _local(request).enable(name=req.name, mode=req.mode)

    @router.post("/local/disable")
    async def local_disable(request: Request) -> dict[str, Any]:
        return await _local(request).disable()

    @router.post("/local/unpair")
    async def local_unpair(request: Request) -> dict[str, Any]:
        return await _local(request).unpair()

    return router
