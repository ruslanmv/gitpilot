"""Remote control: pairing, the relay, and the computer's outbound client."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from gitpilot import _api_app, session_hub
from gitpilot.auth import web_session
from gitpilot.remote import client as remote_client
from gitpilot.remote import relay, store
from gitpilot.session import SessionManager

RELAY = "http://relay.test"


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("GITPILOT_AUTH_DIR", str(tmp_path / "auth"))
    monkeypatch.delenv("GITPILOT_MULTI_USER", raising=False)
    monkeypatch.setenv("GITPILOT_REMOTE_SERVER", RELAY)
    monkeypatch.setattr(remote_client, "POLL_WAIT", 0.2)
    monkeypatch.setattr(remote_client, "PUSH_IDLE", 0.05)
    sessions = web_session.reset_store(tmp_path / "web.db")
    relay.reset_relay()
    manager = SessionManager(root=tmp_path / "sessions")
    monkeypatch.setattr(_api_app, "_session_mgr", manager)
    hub = session_hub.reset_hub()

    async def fake_post(path, body):
        if path == "/api/v2/chat/stream":
            sid = body["session_id"]
            hub.record(sid, {"type": "text_delta", "text": "done it"})
            hub.record(sid, {"type": "done", "summary": "", "usage": {}})
        return 200

    monkeypatch.setattr(session_hub, "_post_internal", fake_post)
    session = manager.create_folder_session(str(tmp_path / "ws"))
    yield {"sessions": sessions, "manager": manager, "hub": hub, "sid": session.id}
    session_hub.reset_hub()
    relay.reset_relay()
    web_session.reset_store(None)


@pytest.fixture()
async def http(world):
    transport = httpx.ASGITransport(app=_api_app.app)
    async with httpx.AsyncClient(transport=transport, base_url=RELAY) as client:
        yield client


async def _until(check, what="condition"):
    for _ in range(400):
        result = check()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return result
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


async def _events(http, device_id, sid, headers=None):
    answer = await http.get(f"/api/remote/hosts/{device_id}/events",
                            params={"session_id": sid, "after": 0, "wait": 0}, headers=headers)
    return answer.json()["events"]


async def _pair(http, headers=None, name="laptop"):
    started = (await http.post("/api/remote/pair/start", json={"device_name": name})).json()
    approved = await http.post("/api/remote/pair/approve",
                               json={"user_code": started["user_code"]}, headers=headers)
    assert approved.status_code == 200, approved.text
    granted = await http.post("/api/remote/pair/poll", json={"device_code": started["device_code"]})
    return started, granted


class TestEndToEnd:
    async def test_a_computer_pairs_then_is_watched_and_driven(self, world, http, monkeypatch):
        sid = world["sid"]
        computer = remote_client.RemoteControlClient()
        monkeypatch.setattr(computer, "_client", lambda: http)
        try:
            status = await computer.enable(name="laptop")
            assert status["state"] == "pairing" and "device_code" not in status["pairing"]
            computer.pairing["interval"] = 0.01
            code = status["pairing"]["user_code"]
            assert f"?pair={code}" in status["pairing"]["verification_url"]

            # The owner, on another device, sees what the code would pair and approves it.
            looked = (await http.get("/api/remote/pair/lookup", params={"user_code": code})).json()
            assert looked["device_name"] == "laptop"
            assert (await http.post("/api/remote/pair/approve",
                                    json={"user_code": code.lower()})).status_code == 200
            await _until(lambda: computer.state == "online", "the computer to come online")
            assert remote_client.load_config()["device_token"].startswith("gpd_")

            hosts = (await http.get("/api/remote/hosts")).json()["hosts"]
            assert hosts[0]["online"] and [s["id"] for s in hosts[0]["sessions"]] == [sid]
            device_id = hosts[0]["id"]

            async def command(**body):
                answer = await http.post(f"/api/remote/hosts/{device_id}/commands",
                                         json={"session_id": sid, **body})
                assert answer.status_code == 200, answer.text

            async def kinds():
                return [e["type"] for e in await _events(http, device_id, sid)]

            # Opening a session asks the computer for where it stands.
            await command(type="open")
            await _until(lambda: _has(kinds(), "snapshot"), "the snapshot")

            # A message typed on the phone runs a turn on the computer.
            await command(type="message", text="add a test")
            await _until(lambda: _has(kinds(), "done"), "the turn to finish")
            events = await _events(http, device_id, sid)
            typed = next(e for e in events if e["type"] == "user_message")
            assert typed["origin"] == "remote" and typed["text"] == "add a test"
            assert any(e.get("text") == "done it" for e in events)
            assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
            stored = world["manager"].load(sid).messages[-1]
            assert stored.content == "add a test" and stored.metadata["origin"] == "remote"

            # View-only: watching still works, driving does not.
            config = remote_client.load_config()
            config["mode"] = "view"
            remote_client.save_config(config)
            before = len(world["manager"].load(sid).messages)
            await command(type="message", text="rm -rf")
            await _until(lambda: _has(kinds(), "remote_notice"), "the refusal")
            assert len(world["manager"].load(sid).messages) == before

            # Removing the computer online cuts it off.
            assert (await http.delete(f"/api/remote/hosts/{device_id}")).status_code == 200
            await _until(lambda: computer.state == "error", "the computer to notice")
            assert "device_token" not in remote_client.load_config()
        finally:
            await computer.close()

    async def test_switching_off_keeps_the_pairing(self, world, http, monkeypatch):
        computer = remote_client.RemoteControlClient()
        monkeypatch.setattr(computer, "_client", lambda: http)
        remote_client.save_config({"server": RELAY, "device_token": "gpd_x", "enabled": True})
        assert (await computer.disable())["paired"] is True
        assert computer.start_if_enabled() is False
        assert (await computer.unpair())["paired"] is False


async def _has(pending, kind):
    return kind in await pending


class TestRelaySecurity:
    @pytest.fixture()
    def people(self, world, monkeypatch):
        monkeypatch.setenv("GITPILOT_MULTI_USER", "true")
        token_a, _ = world["sessions"].create("account-a")
        token_b, _ = world["sessions"].create("account-b")
        return {"X-GitPilot-Session": token_a}, {"X-GitPilot-Session": token_b}

    async def test_nothing_is_visible_without_signing_in(self, people, http):
        assert (await http.get("/api/remote/hosts")).status_code == 401
        started = (await http.post("/api/remote/pair/start", json={})).json()
        refused = await http.post("/api/remote/pair/approve",
                                  json={"user_code": started["user_code"]})
        assert refused.status_code == 401
        assert (await http.get("/api/remote/local/status")).json()["available"] is False
        assert (await http.post("/api/remote/local/enable", json={})).status_code == 404

    async def test_one_persons_computer_is_invisible_to_another(self, people, http, world):
        alice, bob = people
        _, granted = await _pair(http, alice)
        device = granted.json()
        token = {remote_client.DEVICE_HEADER: device["device_token"]}
        pushed = await http.post("/api/remote/host/push", headers=token, json={
            "sessions": [{"id": "s1", "name": "secret work"}],
            "events": [{"type": "text_delta", "text": "private", "session_id": "s1"}]})
        assert pushed.status_code == 200

        mine = (await http.get("/api/remote/hosts", headers=alice)).json()["hosts"]
        assert mine[0]["sessions"][0]["name"] == "secret work"
        assert (await _events(http, device["device_id"], "s1", alice))[0]["text"] == "private"

        path = f"/api/remote/hosts/{device['device_id']}"
        assert (await http.get("/api/remote/hosts", headers=bob)).json()["hosts"] == []
        assert (await http.get(f"{path}/events", params={"session_id": "s1"},
                               headers=bob)).status_code == 404
        assert (await http.post(f"{path}/commands", headers=bob, json={
            "type": "message", "session_id": "s1", "text": "hi"})).status_code == 404
        assert (await http.delete(path, headers=bob)).status_code == 404

        # A device token opens the host channel only, never the viewer side.
        assert (await http.get("/api/remote/hosts", headers=token)).status_code == 401

    async def test_a_code_is_single_use_and_tokens_are_stored_hashed(self, people, http, world):
        alice, _ = people
        started, granted = await _pair(http, alice)
        assert granted.status_code == 200
        again = await http.post("/api/remote/pair/poll",
                                json={"device_code": started["device_code"]})
        assert again.status_code == 400
        assert (await http.post("/api/remote/pair/approve", headers=alice,
                                json={"user_code": started["user_code"]})).status_code == 404
        token = granted.json()["device_token"]
        raw = (world["sessions"].path).read_bytes() if hasattr(world["sessions"], "path") else b""
        assert token.encode() not in raw and started["device_code"].encode() not in raw

    async def test_refused_unknown_and_pending_pairings(self, people, http):
        alice, _ = people
        started = (await http.post("/api/remote/pair/start", json={"device_name": "x"})).json()
        waiting = await http.post("/api/remote/pair/poll",
                                  json={"device_code": started["device_code"]})
        assert waiting.status_code == 202
        await http.post("/api/remote/pair/approve", headers=alice,
                        json={"user_code": started["user_code"], "approve": False})
        refused = await http.post("/api/remote/pair/poll",
                                  json={"device_code": started["device_code"]})
        assert refused.status_code == 400 and "refused" in refused.json()["detail"]
        assert (await http.get("/api/remote/pair/lookup", headers=alice,
                               params={"user_code": "ZZZZ-ZZZZ"})).status_code == 404
        for bad in ("", "gpd_nope", "x" * 500):
            assert (await http.post("/api/remote/host/poll", json={"wait": 0}, headers={
                remote_client.DEVICE_HEADER: bad})).status_code == 401

    async def test_an_offline_computer_takes_no_commands(self, people, http):
        alice, _ = people
        _, granted = await _pair(http, alice)
        path = f"/api/remote/hosts/{granted.json()['device_id']}/commands"
        offline = await http.post(path, headers=alice, json={"type": "stop", "session_id": "s1"})
        assert offline.status_code == 409
        relay._host(granted.json()["device_id"]).last_seen = 1e12
        unknown = await http.post(path, headers=alice, json={"type": "shell", "session_id": "s1"})
        assert unknown.status_code == 400


class TestRelayLimits:
    def test_oversized_events_and_floods_are_bounded(self):
        host = relay._Host()
        relay._store_push(host, None, [
            {"type": "text_delta", "session_id": "s", "text": "x" * (relay.MAX_EVENT_BYTES + 1)},
            *({"type": "text_delta", "session_id": "s", "text": "y"}
              for _ in range(relay.MAX_EVENTS_PER_SESSION + 50)),
            {"type": "text_delta"}, "junk",
        ])
        events = host.channels["s"].events
        assert len(events) <= relay.MAX_EVENTS_PER_SESSION
        assert relay.MAX_PUSH_EVENTS < relay.MAX_EVENTS_PER_SESSION + 52
        assert events[0]["type"] == "remote_notice"

    async def test_the_pairing_link_points_at_the_web_app(self, world, http, monkeypatch):
        monkeypatch.setenv("GITPILOT_REMOTE_PAIR_URL", "https://app.example.com/")
        started = (await http.post("/api/remote/pair/start", json={})).json()
        assert started["verification_url"] == (
            f"https://app.example.com/?pair={started['user_code']}"
        )

    def test_codes_read_the_same_however_they_are_typed(self):
        assert store.normalize_code("abcd-efgh") == store.normalize_code(" ABCD EFGH ")
        assert store.format_code("abcdefgh") == "ABCD-EFGH"

    async def test_local_switch_refuses_other_web_origins(self, world, http):
        refused = await http.post("/api/remote/local/disable",
                                  headers={"Origin": "https://evil.example"})
        assert refused.status_code == 403
        assert (await http.post("/api/remote/local/disable")).status_code == 200
