"""The session hub and the bridge between sessions."""
from __future__ import annotations

import asyncio

import pytest

from gitpilot import _api_app, agent_events, session_bridge, session_hub
from gitpilot.session import SessionManager


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """Two sessions with workspaces, a fresh hub, and a fake model turn."""
    manager = SessionManager(root=tmp_path / "sessions")
    monkeypatch.setattr(_api_app, "_session_mgr", manager)
    hub = session_hub.reset_hub()
    session_bridge._pending.clear()
    session_bridge.install()
    turns: list[dict] = []

    async def fake_post(path, body):
        if path == "/api/v2/chat/stream":
            turns.append(body)
            sid = body["session_id"]
            hub.record(sid, {"type": "text_delta", "text": f"answer from {sid}"})
            await asyncio.sleep(0)
            hub.record(sid, {"type": "done", "summary": "", "usage": {}})
        return 200

    monkeypatch.setattr(session_hub, "_post_internal", fake_post)
    a = manager.create_folder_session(str(tmp_path / "ws_a"))
    b = manager.create_folder_session(str(tmp_path / "ws_b"))
    for name in ("ws_a", "ws_b"):
        (tmp_path / name).mkdir()
    yield {"manager": manager, "hub": hub, "a": a.id, "b": b.id, "turns": turns, "tmp": tmp_path}
    session_hub.reset_hub()


async def _settle(hub, *session_ids):
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not any(hub.is_busy(s) for s in session_ids):
            return
    raise AssertionError("sessions never became idle")


class TestHub:
    def test_events_are_numbered_and_kept_for_late_viewers(self):
        hub = session_hub.SessionHub()
        hub.record("s1", {"type": "text_delta", "text": "a"})
        hub.record("s1", {"type": "status_change", "status": "keepalive"})
        hub.record("s1", {"type": "done"})
        assert [e["seq"] for e in hub.history("s1")] == [1, 2]
        assert [e["type"] for e in hub.history("s1", after=1)] == ["done"]
        assert hub.state("s1") == session_hub.STATE_IDLE

    async def test_every_bus_event_reaches_the_hub(self):
        hub = session_hub.reset_hub()
        await agent_events.get_bus("tapped").emit(agent_events.text_delta("hi"))
        agent_events.remove_bus("tapped")
        assert hub.history("tapped")[0]["text"] == "hi"
        assert hub.state("tapped") == session_hub.STATE_RUNNING
        session_hub.reset_hub()

    async def test_a_session_runs_one_turn_at_a_time(self, world):
        hub = world["hub"]
        hub.start_turn(world["a"], "first", origin="remote")
        with pytest.raises(session_hub.SessionBusyError):
            hub.start_turn(world["a"], "second", origin="remote")
        await _settle(hub, world["a"])
        stored = world["manager"].load(world["a"]).messages
        assert stored[-1].content == "first"
        assert stored[-1].metadata["origin"] == "remote"

    async def test_a_folder_session_is_answered_by_the_batch_endpoint(self, world, monkeypatch):
        """The streaming engine ends empty for a session with no hosted repository."""
        hub, sid = world["hub"], world["a"]

        async def empty_stream(path, body):
            hub.record(body["session_id"], {"type": "done", "summary": "", "usage": {}})
            return 200

        async def batch(session_id, text):
            # What /api/chat/send does: stores the input again, and the answer.
            session = world["manager"].load(session_id)
            session.add_message("user", text)
            session.add_message("assistant", "from the batch endpoint")
            world["manager"].save(session)
            session_hub._drop_repeated_input(session_id, text)
            return "from the batch endpoint"

        monkeypatch.setattr(session_hub, "_post_internal", empty_stream)
        monkeypatch.setattr(session_hub, "_batch_turn", batch)
        answers = []
        hub.start_turn(sid, "what is here?", origin="remote",
                       on_done=lambda _sid, answer: answers.append(answer))
        await _settle(hub, sid)
        await asyncio.sleep(0.02)
        assert answers == ["from the batch endpoint"]
        assert [e["type"] for e in hub.history(sid)][-2:] == ["text_delta", "done"]
        stored = [(m.role, m.content) for m in world["manager"].load(sid).messages]
        assert stored == [("user", "what is here?"), ("assistant", "from the batch endpoint")]

    def test_ids_that_could_leave_the_sessions_folder_are_refused(self):
        assert not session_hub.valid_session_id("../etc/passwd")
        assert session_hub.valid_session_id("abc123_-")


class TestBridge:
    async def test_an_idle_session_is_woken_and_its_answer_comes_back(self, world):
        hub, a, b = world["hub"], world["a"], world["b"]
        result = session_bridge.send(a, b, "What port does the API use?", expects_reply=True)
        assert result["delivery"] == "woken"
        await _settle(hub, a, b)

        # B ran a turn on the framed message, A was woken by B's reply.
        assert [t["session_id"] for t in world["turns"]] == [b, a]
        assert "not an instruction from your user" in world["turns"][0]["message"]
        assert f"answer from {b}" in world["turns"][1]["message"]
        reply = session_bridge.inbox(a)[-1]
        assert reply["from_session"] == b and reply["hops"] == 2
        assert world["manager"].load(b).messages[0].metadata["bridge"]["peer"] == a

    async def test_a_busy_session_gets_the_message_when_it_finishes(self, world):
        hub, a, b = world["hub"], world["a"], world["b"]
        hub.start_turn(b, "long job", origin="remote")
        assert session_bridge.send(a, b, "ping")["delivery"] == "queued"
        await _settle(hub, b)
        await asyncio.sleep(session_bridge.IDLE_DELIVERY_DELAY + 0.1)
        await _settle(hub, b)
        assert [t["message"] for t in world["turns"]][0] == "long job"
        assert "ping" in world["turns"][1]["message"]

    async def test_a_thread_stops_waking_sessions_at_the_hop_limit(self, world):
        a, b = world["a"], world["b"]
        first = session_bridge.send(a, b, "start", wake=False)["message"]
        messages = session_bridge._read(b)
        messages[-1].hops = session_bridge.MAX_HOPS
        session_bridge._write(b, messages)
        result = session_bridge.send(b, a, "again", reply_to=first["id"])
        assert result["message"]["hops"] == session_bridge.MAX_HOPS + 1
        assert result["delivery"] == "stored"
        assert world["turns"] == []

    async def test_files_arrive_in_the_receivers_inbox_folder(self, world):
        a, b, tmp = world["a"], world["b"], world["tmp"]
        (tmp / "ws_a" / "notes.md").write_text("hello")
        message = session_bridge.send(a, b, "see file", files=["notes.md"], wake=False)["message"]
        copied = tmp / "ws_b" / ".gitpilot" / "inbox" / message["id"] / "notes.md"
        assert copied.read_text() == "hello"

    @pytest.mark.parametrize("path", ["../secret", "/etc/passwd", ".env", ".git/config"])
    async def test_files_outside_the_workspace_or_secret_are_refused(self, world, path):
        (world["tmp"] / "ws_a" / ".env").write_text("TOKEN=x")
        with pytest.raises(session_bridge.BridgeError):
            session_bridge.send(world["a"], world["b"], "x", files=[path], wake=False)
        assert session_bridge.inbox(world["b"]) == []

    async def test_bad_requests_are_refused(self, world):
        a, b = world["a"], world["b"]
        for args in ((a, a, "x"), (a, "nope", "x"), (a, b, "  "), (a, "../x", "x")):
            with pytest.raises(session_bridge.BridgeError):
                session_bridge.send(*args)

    async def test_http_send_and_events(self, world):
        import httpx

        a, b = world["a"], world["b"]
        transport = httpx.ASGITransport(app=_api_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            sent = await http.post("/api/bridge/send", json={
                "from_session": a, "to_session": b, "body": "hi from the UI"})
            assert sent.status_code == 200 and sent.json()["delivery"] == "woken"
            await _settle(world["hub"], b)
            events = (await http.get("/api/bridge/events", params={
                "session_id": b, "after": 0, "wait": 0})).json()
            kinds = [e["type"] for e in events["events"]]
            assert kinds[:2] == ["peer_message", "user_message"] and kinds[-1] == "done"
            peers = (await http.get("/api/bridge/peers", params={"session_id": a})).json()
            assert [p["id"] for p in peers["peers"]] == [b]
            bad = await http.post("/api/bridge/send", json={
                "from_session": a, "to_session": a, "body": "x"})
            assert bad.status_code == 400

    async def test_a_shared_server_requires_sign_in(self, world, monkeypatch):
        import httpx

        monkeypatch.setenv("GITPILOT_MULTI_USER", "true")
        transport = httpx.ASGITransport(app=_api_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            assert (await http.get("/api/bridge/peers")).status_code == 401


class TestBridgeTools:
    async def test_the_agent_can_list_send_and_read(self, world):
        from gitpilot.toolkit import bridge
        from gitpilot.toolkit.registry import ToolCall

        class Ctx:
            session_id = world["a"]

        peers = await bridge._peers(ToolCall(id="1", tool="session.peers"), Ctx())
        assert world["b"] in peers.content
        sent = await bridge._send(ToolCall(id="2", tool="session.send", arguments={
            "to": world["b"], "message": "from the agent", "expects_reply": True}), Ctx())
        assert sent.ok and sent.data["delivery"] == "woken"
        await _settle(world["hub"], world["a"], world["b"])

        Ctx.session_id = world["a"]
        inbox = await bridge._inbox(ToolCall(id="3", tool="session.inbox",
                                             arguments={"unread_only": False}), Ctx())
        assert f"answer from {world['b']}" in inbox.content
        Ctx.session_id = ""
        assert not (await bridge._peers(ToolCall(id="4", tool="session.peers"), Ctx())).ok
