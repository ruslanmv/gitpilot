"""A per-session event hub: history, late subscribers, and turns started by code.

The event bus (:mod:`gitpilot.agent_events`) belongs to one HTTP request. It
has no history, it is deleted when the request ends, and the run it carries is
cancelled when the browser that started it goes away. Two features need more
than that:

* the **session bridge** (:mod:`gitpilot.session_bridge`) starts a turn in a
  session because *another session* wrote to it, with no browser involved;
* **remote control** (:mod:`gitpilot.remote`) shows a session to a second
  device, which joins late and must catch up.

The hub is the piece they share. It taps every bus, stamps each event with a
per-session sequence number, keeps a bounded history, fans events out to
subscribers that may join at any time, and owns the runs it starts.

Everything here is process-local, like the buses it observes: GitPilot runs one
worker, and a restart loses live state (transcripts are on disk).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: The longest a turn started by code may run, in seconds. Past it the turn is
#: abandoned, so a hung run cannot keep a session busy forever.
TURN_TIMEOUT = 3600.0

#: Events kept per session for a subscriber that joins late.
HISTORY_LIMIT = 1500
#: A subscriber this far behind is dropped rather than allowed to grow.
QUEUE_LIMIT = 4000
#: Keepalives carry no information for a late viewer.
_SKIP_STATUS = {"keepalive"}
_TERMINAL = {"done", "error"}
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

STATE_IDLE = "idle"
STATE_RUNNING = "running"
STATE_WAITING = "awaiting_approval"


class SessionBusyError(RuntimeError):
    """A turn was asked for while the session is already running one."""


def valid_session_id(session_id: str) -> bool:
    """True for an id that is safe to use as a file name and a dictionary key."""
    return bool(_SESSION_ID_RE.match(session_id or ""))


@dataclass
class _Channel:
    seq: int = 0
    state: str = STATE_IDLE
    updated_at: float = 0.0
    history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=HISTORY_LIMIT))


class SessionHub:
    """History and fan-out for every session's events, and an owner for runs."""

    def __init__(self) -> None:
        self._channels: dict[str, _Channel] = {}
        self._subscribers: dict[int, tuple[str | None, asyncio.Queue[dict[str, Any]]]] = {}
        self._next_sub = 0
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._idle_listeners: list[Callable[[str], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    # -- recording ---------------------------------------------------------

    def _channel(self, session_id: str) -> _Channel:
        channel = self._channels.get(session_id)
        if channel is None:
            channel = self._channels[session_id] = _Channel()
        return channel

    def record(self, session_id: str, event: dict[str, Any]) -> dict[str, Any] | None:
        """Stamp *event* with the session's next sequence number and publish it.

        Returns the stamped copy, or ``None`` for an event that is not kept
        (keepalives, events without a session).
        """
        if not session_id or not isinstance(event, dict):
            return None
        kind = str(event.get("type") or "")
        if kind == "status_change" and event.get("status") in _SKIP_STATUS:
            return None
        channel = self._channel(session_id)
        channel.seq += 1
        channel.updated_at = time.time()
        stamped = {**event, "seq": channel.seq, "session_id": session_id}
        channel.history.append(stamped)

        was_idle = channel.state == STATE_IDLE
        if kind in _TERMINAL:
            channel.state = STATE_IDLE
        elif kind == "approval_needed" or (
            kind == "status_change" and event.get("status") == "approval_needed"
        ):
            channel.state = STATE_WAITING
        elif kind not in {"peer_message", "user_message", "session_state"}:
            channel.state = STATE_RUNNING

        for sub_id, (only, queue) in list(self._subscribers.items()):
            if only is not None and only != session_id:
                continue
            try:
                queue.put_nowait(stamped)
            except asyncio.QueueFull:
                logger.warning("session hub: subscriber %s fell behind and was dropped", sub_id)
                self._subscribers.pop(sub_id, None)

        if kind in _TERMINAL and not was_idle and session_id not in self._tasks:
            # A turn the hub is driving reports idle itself, once it has let go
            # of the session (see _drive); telling listeners now would have them
            # find it still busy.
            self._notify_idle(session_id)
        return stamped

    def _tap(self, session_id: str, event: Any) -> None:
        """The bus observer installed by :func:`get_hub`."""
        to_dict = getattr(event, "to_dict", None)
        if callable(to_dict):
            self.record(session_id, to_dict())

    # -- reading -----------------------------------------------------------

    def state(self, session_id: str) -> str:
        """``idle``, ``running`` or ``awaiting_approval``."""
        channel = self._channels.get(session_id)
        return channel.state if channel else STATE_IDLE

    def is_busy(self, session_id: str) -> bool:
        """True while the session has a run in progress, whoever started it."""
        task = self._tasks.get(session_id)
        return self.state(session_id) != STATE_IDLE or (task is not None and not task.done())

    def last_seq(self, session_id: str) -> int:
        channel = self._channels.get(session_id)
        return channel.seq if channel else 0

    def history(self, session_id: str, after: int = 0) -> list[dict[str, Any]]:
        """Recorded events of *session_id* with a sequence number above *after*."""
        channel = self._channels.get(session_id)
        if channel is None:
            return []
        return [event for event in channel.history if event["seq"] > after]

    def activity(self) -> dict[str, dict[str, Any]]:
        """State, last sequence number and last activity time of every known session."""
        return {
            session_id: {"state": c.state, "seq": c.seq, "updated_at": c.updated_at}
            for session_id, c in self._channels.items()
        }

    def subscribe(self, session_id: str | None = None) -> tuple[int, asyncio.Queue[dict[str, Any]]]:
        """Receive events as they are recorded; ``None`` subscribes to every session."""
        self._next_sub += 1
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_LIMIT)
        self._subscribers[self._next_sub] = (session_id, queue)
        return self._next_sub, queue

    def unsubscribe(self, sub_id: int) -> None:
        self._subscribers.pop(sub_id, None)

    def on_idle(self, listener: Callable[[str], None]) -> None:
        """Call ``listener(session_id)`` each time a session's run ends."""
        if listener not in self._idle_listeners:
            self._idle_listeners.append(listener)

    def _notify_idle(self, session_id: str) -> None:
        for listener in list(self._idle_listeners):
            try:
                listener(session_id)
            except Exception:  # noqa: BLE001 - one listener must not starve the others
                logger.exception("session hub: idle listener failed")

    # -- turns started by code -------------------------------------------------

    def start_turn(
        self,
        session_id: str,
        text: str,
        *,
        origin: str,
        metadata: dict[str, Any] | None = None,
        on_done: Callable[[str, str], None] | None = None,
        persist_user_message: bool = True,
    ) -> asyncio.Task[Any]:
        """Run one turn in *session_id* with *text* as the input, owned by the hub.

        The turn goes through the same endpoint the browser uses, called in
        process, so engine selection, tokens, approvals and persistence of the
        answer are the ones a person typing would get. *origin* (``bridge`` or
        ``remote``) is stored with the input so the transcript shows where it
        came from. ``on_done(session_id, answer)`` runs when the turn ends.

        Raises :class:`SessionBusyError` if the session is already running.
        """
        if not valid_session_id(session_id):
            raise ValueError("invalid session id")
        if self.is_busy(session_id):
            raise SessionBusyError(session_id)
        self._loop = asyncio.get_running_loop()
        # Marked busy before the first await, so two callers cannot both start.
        self._channel(session_id).state = STATE_RUNNING
        task = self._loop.create_task(
            self._drive(session_id, text, origin, metadata or {}, on_done, persist_user_message)
        )
        self._tasks[session_id] = task
        return task

    async def _drive(
        self,
        session_id: str,
        text: str,
        origin: str,
        metadata: dict[str, Any],
        on_done: Callable[[str, str], None] | None,
        persist_user_message: bool,
    ) -> None:
        answer = ""
        try:
            permission_mode = "normal"
            if persist_user_message:
                permission_mode = await asyncio.to_thread(
                    _append_message, session_id, "user", text, {"origin": origin, **metadata}
                )
            else:
                permission_mode = await asyncio.to_thread(_permission_mode, session_id)
            self.record(
                session_id,
                {
                    "type": "user_message",
                    "text": text,
                    "origin": origin,
                    "ts": time.time(),
                    **{k: v for k, v in metadata.items() if k == "bridge"},
                },
            )
            before = self.last_seq(session_id)
            await _post_internal(
                "/api/v2/chat/stream",
                {
                    "message": text,
                    "session_id": session_id,
                    "permission_mode": permission_mode,
                },
            )
            produced = self.history(session_id, before)
            answer = _answer_from(produced)
            if not answer and all(e.get("type") == "done" for e in produced):
                # The streaming engine has nothing to run for a session without
                # a hosted repository (a local folder): it ends the stream empty
                # and expects the caller to use the batch endpoint, as the UI
                # and the editor extension do.
                answer = await _batch_turn(session_id, text)
                if answer:
                    self.record(session_id, {"type": "text_delta", "text": answer})
                    self.record(session_id, {"type": "done", "summary": "", "usage": {}})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to whoever is watching
            logger.exception("session hub: turn in %s failed", session_id)
            self.record(session_id, {"type": "error", "error": str(exc), "recoverable": True})
        finally:
            self._tasks.pop(session_id, None)
            channel = self._channel(session_id)
            if channel.state != STATE_IDLE:
                # The stream ended without a terminal event (cancelled, or the
                # engine closed quietly): say so, so nobody waits for one.
                self.record(session_id, {"type": "done", "summary": "", "usage": {}})
        if on_done is not None:
            try:
                on_done(session_id, answer)
            except Exception:  # noqa: BLE001
                logger.exception("session hub: on_done callback failed")
        self._notify_idle(session_id)

    async def cancel(self, session_id: str) -> bool:
        """Stop the run in *session_id*. True if there was one to stop."""
        stopped = False
        try:
            status = await _post_internal("/api/v2/agent/cancel", {"session_id": session_id})
            stopped = status == 200
        except Exception:  # noqa: BLE001
            logger.debug("session hub: cancel endpoint failed", exc_info=True)
        task = self._tasks.get(session_id)
        if task is not None and not task.done():
            task.cancel()
            stopped = True
        return stopped


def _manager() -> Any:
    from . import _api_app

    return _api_app._session_mgr


def _append_message(session_id: str, role: str, content: str, metadata: dict[str, Any]) -> str:
    """Append to the stored transcript; returns the session's permission mode."""
    manager = _manager()
    session = manager.load(session_id)
    session.add_message(role, content, **metadata)
    manager.save(session)
    return str(getattr(session, "permission_mode", "") or "normal")


def _permission_mode(session_id: str) -> str:
    return str(getattr(_manager().load(session_id), "permission_mode", "") or "normal")


async def _post_internal(path: str, body: dict[str, Any]) -> int:
    """POST to this application in process and wait for the whole response."""
    import httpx

    from . import _api_app

    transport = httpx.ASGITransport(app=_api_app.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gitpilot.internal", timeout=TURN_TIMEOUT
    ) as client:
        response = await client.post(path, json=body)
        return response.status_code


async def _batch_turn(session_id: str, text: str) -> str:
    """One turn through ``/api/chat/send``; returns the answer, or "" if it failed."""
    import httpx

    from . import _api_app

    transport = httpx.ASGITransport(app=_api_app.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gitpilot.internal", timeout=TURN_TIMEOUT
    ) as client:
        response = await client.post(
            "/api/chat/send", json={"session_id": session_id, "message": text}
        )
    if response.status_code != 200:
        return ""
    await asyncio.to_thread(_drop_repeated_input, session_id, text)
    try:
        return str(response.json().get("answer") or "")
    except ValueError:
        return ""


def _drop_repeated_input(session_id: str, text: str) -> None:
    """The batch endpoint stores the input itself; keep only the hub's copy,
    which says where the input came from."""
    from . import _api_app

    manager = _api_app._session_mgr
    try:
        session = manager.load(session_id)
    except FileNotFoundError:
        return
    messages = session.messages
    for index in range(len(messages) - 1, 0, -1):
        current, previous = messages[index], messages[index - 1]
        if (
            current.role == "user"
            and current.content == text
            and not current.metadata
            and previous.role == "user"
            and previous.content == text
        ):
            del messages[index]
            manager.save(session)
            return


def _answer_from(events: list[dict[str, Any]]) -> str:
    """The assistant's text for one turn, rebuilt from its events."""
    parts: list[str] = []
    summary = ""
    for event in events:
        kind = event.get("type")
        if kind == "text_delta":
            parts.append(str(event.get("text") or ""))
        elif kind == "done":
            summary = str(event.get("summary") or "")
        elif kind == "error" and not parts:
            summary = f"The run failed: {event.get('error') or 'unknown error'}"
    return "".join(parts).strip() or summary.strip()


_hub: SessionHub | None = None


def get_hub() -> SessionHub:
    """The process-wide hub, tapped into the event bus on first use."""
    global _hub
    if _hub is None:
        from . import agent_events

        _hub = SessionHub()
        agent_events.add_tap(_hub._tap)
    return _hub


def reset_hub() -> SessionHub:
    """Replace the hub (tests)."""
    global _hub
    if _hub is not None:
        from . import agent_events

        agent_events.remove_tap(_hub._tap)
    _hub = None
    return get_hub()
