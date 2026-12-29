"""The computer's side of remote control: an outbound-only client.

Runs inside the local GitPilot server. It never listens: it pushes what the
sessions are doing to the relay and long-polls the relay for commands from the
owner's other devices. Commands are carried out through the same code paths a
person at this computer uses, so approvals and permission modes still apply.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import platform
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..session_hub import SessionBusyError, get_hub, valid_session_id

logger = logging.getLogger(__name__)

#: Where a computer pairs when nothing else is configured: the hosted backend
#: behind https://gitpilot.ruslanmv.com.
DEFAULT_SERVER = "https://ruslanmv-gitpilot.hf.space"
DEVICE_HEADER = "X-GitPilot-Device"
POLL_WAIT = 20
PUSH_IDLE = 10.0
MAX_BATCH = 200
MAX_BUFFER = 3000
SNAPSHOT_MESSAGES = 60
MAX_TEXT = 16_000

STATE_OFF = "off"
STATE_PAIRING = "pairing"
STATE_CONNECTING = "connecting"
STATE_ONLINE = "online"
STATE_ERROR = "error"


def default_server() -> str:
    return (os.getenv("GITPILOT_REMOTE_SERVER") or DEFAULT_SERVER).strip().rstrip("/")


def default_name() -> str:
    return (os.getenv("GITPILOT_REMOTE_NAME") or platform.node() or "computer")[:80]


def config_path() -> Path:
    from ..auth.crypto import auth_dir

    return auth_dir() / "remote_control.json"


def load_config() -> dict[str, Any]:
    """The saved pairing: server, device id and token, name, whether it is on."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config: dict[str, Any]) -> None:
    path = config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:  # pragma: no cover - Windows
        pass
    tmp.replace(path)


def pair_blocking(
    server: str,
    name: str,
    announce: Callable[[str, str, int], None],
    *,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Pair this computer from a terminal; returns the saved configuration.

    ``announce(verification_url, user_code, expires_in)`` is called once the
    relay has issued a code; the call then waits for the owner to approve it.
    """
    server = server.rstrip("/")
    with httpx.Client(timeout=30) as http:
        started = http.post(f"{server}/api/remote/pair/start", json={"device_name": name})
        started.raise_for_status()
        info = started.json()
        announce(info["verification_url"], info["user_code"], int(info.get("expires_in", 600)))
        deadline = time.time() + min(timeout, float(info.get("expires_in", 600)))
        while time.time() < deadline:
            time.sleep(float(info.get("interval", 3)))
            answer = http.post(
                f"{server}/api/remote/pair/poll", json={"device_code": info["device_code"]}
            )
            if answer.status_code == 202:
                continue
            if answer.status_code != 200:
                raise RuntimeError(_detail(answer) or "the pairing was refused or expired")
            granted = answer.json()
            config = {
                "server": server,
                "enabled": True,
                "device_id": granted["device_id"],
                "device_token": granted["device_token"],
                "device_name": granted["device_name"],
                "owner": granted.get("owner", ""),
                "mode": load_config().get("mode", "control"),
            }
            save_config(config)
            return config
    raise RuntimeError("the pairing code expired before it was approved")


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json().get("detail") or "")
    except ValueError:
        return ""


class RemoteControlClient:
    """Connects this computer to a relay and keeps it connected."""

    def __init__(self) -> None:
        self.state = STATE_OFF
        self.error = ""
        self.pairing: dict[str, Any] = {}
        self._tasks: list[asyncio.Task[Any]] = []
        self._outbox: deque[dict[str, Any]] = deque(maxlen=MAX_BUFFER)
        self._wake = asyncio.Event()
        self._http: httpx.AsyncClient | None = None

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        config = load_config()
        return {
            "available": True,
            "state": self.state,
            "enabled": bool(config.get("enabled")),
            "paired": bool(config.get("device_token")),
            "server": config.get("server") or default_server(),
            "device_name": config.get("device_name") or default_name(),
            "owner": config.get("owner") or "",
            "mode": config.get("mode") or "control",
            "error": self.error,
            "pairing": {k: v for k, v in self.pairing.items() if k != "device_code"},
        }

    # -- lifecycle -----------------------------------------------------------

    async def enable(self, *, name: str = "", mode: str = "") -> dict[str, Any]:
        """Switch remote control on; starts pairing when this computer has no token."""
        config = load_config()
        config["enabled"] = True
        config.setdefault("server", default_server())
        if name:
            config["device_name"] = name[:80]
        if mode in ("control", "view"):
            config["mode"] = mode
        save_config(config)
        await self._stop_tasks()
        self.error = ""
        if config.get("device_token"):
            self._spawn(self._run())
        else:
            await self._start_pairing(config)
        return self.status()

    async def disable(self) -> dict[str, Any]:
        """Switch remote control off; the pairing is kept for next time."""
        config = load_config()
        config["enabled"] = False
        save_config(config)
        await self._stop_tasks()
        self.state, self.pairing, self.error = STATE_OFF, {}, ""
        return self.status()

    async def unpair(self) -> dict[str, Any]:
        """Forget the device token. The owner should also remove the computer online."""
        await self._stop_tasks()
        config = load_config()
        for key in ("device_token", "device_id", "owner"):
            config.pop(key, None)
        config["enabled"] = False
        save_config(config)
        self.state, self.pairing, self.error = STATE_OFF, {}, ""
        return self.status()

    def start_if_enabled(self) -> bool:
        config = load_config()
        if config.get("enabled") and config.get("device_token") and not self._tasks:
            self._spawn(self._run())
            return True
        return False

    async def close(self) -> None:
        await self._stop_tasks()

    def _spawn(self, coro: Any) -> None:
        self._tasks.append(asyncio.get_running_loop().create_task(coro))

    async def _stop_tasks(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(POLL_WAIT + 15, connect=15))
        return self._http

    # -- pairing -------------------------------------------------------------

    async def _start_pairing(self, config: dict[str, Any]) -> None:
        server = config["server"]
        self.state = STATE_PAIRING
        try:
            response = await self._client().post(
                f"{server}/api/remote/pair/start",
                json={"device_name": config.get("device_name") or default_name()},
            )
            response.raise_for_status()
            self.pairing = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            self.state, self.error = STATE_ERROR, f"could not reach {server}: {exc}"
            return
        self._spawn(self._await_approval(server))

    async def _await_approval(self, server: str) -> None:
        info = self.pairing
        deadline = time.time() + float(info.get("expires_in", 600))
        while time.time() < deadline:
            await asyncio.sleep(float(info.get("interval", 3)))
            try:
                answer = await self._client().post(
                    f"{server}/api/remote/pair/poll", json={"device_code": info["device_code"]}
                )
            except httpx.HTTPError:
                continue
            if answer.status_code == 202:
                continue
            if answer.status_code != 200:
                self.state, self.pairing = STATE_ERROR, {}
                self.error = _detail(answer) or "the pairing was refused or expired"
                return
            granted = answer.json()
            config = load_config()
            config.update(
                {
                    "device_id": granted["device_id"],
                    "device_token": granted["device_token"],
                    "device_name": granted["device_name"],
                    "owner": granted.get("owner", ""),
                    "enabled": True,
                }
            )
            save_config(config)
            self.pairing = {}
            self._spawn(self._run())
            return
        self.state, self.pairing, self.error = STATE_ERROR, {}, "the pairing code expired"

    # -- connected -------------------------------------------------------------

    async def _run(self) -> None:
        self.state = STATE_CONNECTING
        hub = get_hub()
        sub_id, queue = hub.subscribe()
        pump = asyncio.get_running_loop().create_task(self._pump(queue))
        try:
            await asyncio.gather(self._push_loop(), self._poll_loop())
        except _Unpaired:
            config = load_config()
            for key in ("device_token", "device_id"):
                config.pop(key, None)
            config["enabled"] = False
            save_config(config)
            self.state = STATE_ERROR
            self.error = "this computer was removed from the account; pair it again"
        finally:
            pump.cancel()
            hub.unsubscribe(sub_id)

    async def _pump(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        while True:
            event = await queue.get()
            self._outbox.append(event)
            self._wake.set()

    def _queue(self, session_id: str, event: dict[str, Any]) -> None:
        self._outbox.append({**event, "session_id": session_id, "ts": time.time()})
        self._wake.set()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        config = load_config()
        response = await self._client().post(
            f"{config['server']}{path}",
            json=body,
            headers={DEVICE_HEADER: str(config.get("device_token") or "")},
        )
        if response.status_code == 401:
            raise _Unpaired()
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}

    async def _push_loop(self) -> None:
        backoff = 1.0
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=PUSH_IDLE)
            except TimeoutError:
                pass
            self._wake.clear()
            batch = [self._outbox.popleft() for _ in range(min(len(self._outbox), MAX_BATCH))]
            try:
                await self._post(
                    "/api/remote/host/push",
                    {
                        "sessions": await asyncio.to_thread(_session_rows),
                        "events": batch,
                    },
                )
                self.state, self.error, backoff = STATE_ONLINE, "", 1.0
                if self._outbox:
                    self._wake.set()
            except _Unpaired:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                self._outbox.extendleft(reversed(batch))
                self.state, self.error = STATE_CONNECTING, f"relay unreachable: {exc}"
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                self._wake.set()

    async def _poll_loop(self) -> None:
        backoff = 1.0
        while True:
            try:
                data = await self._post("/api/remote/host/poll", {"wait": POLL_WAIT})
                backoff = 1.0
            except _Unpaired:
                raise
            except (httpx.HTTPError, ValueError):
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            for command in data.get("commands") or []:
                try:
                    await self._handle(command)
                except Exception as exc:  # noqa: BLE001 - one bad command must not end the loop
                    logger.exception("remote control: command failed")
                    session_id = str(command.get("session_id") or "")
                    if valid_session_id(session_id):
                        self._notice(session_id, f"That could not be done: {exc}", "error")

    def _notice(self, session_id: str, text: str, level: str = "info") -> None:
        self._queue(session_id, {"type": "remote_notice", "text": text, "level": level})

    async def _handle(self, command: dict[str, Any]) -> None:
        kind = str(command.get("type") or "")
        session_id = str(command.get("session_id") or "")
        if not valid_session_id(session_id):
            return
        if kind == "open":
            self._queue(session_id, await asyncio.to_thread(_snapshot, session_id))
            return
        if (load_config().get("mode") or "control") != "control":
            self._notice(session_id, "This computer only allows watching.", "error")
            return
        hub = get_hub()
        if kind == "message":
            text = str(command.get("text") or "").strip()[:MAX_TEXT]
            if not text:
                return
            try:
                hub.start_turn(session_id, text, origin="remote")
            except SessionBusyError:
                self._notice(
                    session_id, "The session is busy; send it again when it finishes.", "error"
                )
        elif kind == "approve":
            from ..session_hub import _post_internal

            status = await _post_internal(
                "/api/v2/approval/respond",
                {
                    "session_id": session_id,
                    "request_id": str(command.get("request_id") or ""),
                    "approved": bool(command.get("approved")),
                    "scope": "once",
                },
            )
            if status != 200:
                self._notice(session_id, "That approval is no longer waiting.", "error")
        elif kind == "stop":
            stopped = await hub.cancel(session_id)
            self._notice(session_id, "Stopped." if stopped else "Nothing was running.")


class _Unpaired(Exception):
    """The relay no longer knows this computer's token."""


def _session_rows() -> list[dict[str, Any]]:
    from .. import _api_app

    hub = get_hub()
    rows = []
    for row in _api_app._session_mgr.list_sessions(limit=50):
        session_id = str(row.get("id") or "")
        if not valid_session_id(session_id):
            continue
        rows.append(
            {
                "id": session_id,
                "name": str(row.get("name") or row.get("repo") or session_id)[:120],
                "repo": row.get("repo"),
                "branch": row.get("branch"),
                "updated_at": row.get("updated_at"),
                "message_count": row.get("message_count"),
                "state": hub.state(session_id),
            }
        )
    return rows


def _snapshot(session_id: str) -> dict[str, Any]:
    """Where a session stands, for a viewer that just opened it."""
    from .. import _api_app

    messages: list[dict[str, Any]] = []
    try:
        session = _api_app._session_mgr.load(session_id)
        for message in list(session.messages)[-SNAPSHOT_MESSAGES:]:
            meta = message.metadata or {}
            messages.append(
                {
                    "role": message.role,
                    "content": str(message.content or "")[:MAX_TEXT],
                    "timestamp": message.timestamp,
                    "origin": meta.get("origin"),
                    "bridge": meta.get("bridge"),
                }
            )
    except FileNotFoundError:
        pass
    approvals: list[dict[str, Any]] = []
    try:
        from ..agent.approvals import get_registry

        for pending in get_registry().pending_for(session_id):
            approvals.append(
                {
                    "request_id": pending.request_id,
                    "tool": pending.tool,
                    "arguments": pending.arguments,
                    "risk_level": str(getattr(pending, "risk", "")),
                }
            )
    except Exception:  # noqa: BLE001 - the approval registry is optional context
        logger.debug("remote control: could not list pending approvals", exc_info=True)
    hub = get_hub()
    return {
        "type": "snapshot",
        "messages": messages,
        "approvals": approvals,
        "state": hub.state(session_id),
        "live_seq": hub.last_seq(session_id),
    }


_client: RemoteControlClient | None = None


def get_client() -> RemoteControlClient:
    global _client
    if _client is None:
        _client = RemoteControlClient()
    return _client


def autostart() -> bool:
    """Reconnect at server start when this computer was left paired and on."""
    from ..auth.deployment import multi_user

    if multi_user():
        return False
    return get_client().start_if_enabled()


async def shutdown() -> None:
    if _client is not None:
        await _client.close()
