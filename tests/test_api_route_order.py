"""The SPA catch-all must not shadow API routes.

Starlette matches routes in registration order, and ``/{full_path:path}``
matches every GET. While it sat mid-module, every GET registered after it —
``/api/v2/agent/runs`` among them — answered with the catch-all's JSON 404
instead of reaching its own handler. Calling the handler function directly
would never have caught that, so these tests go through the real router.
"""
from __future__ import annotations

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from gitpilot import _api_app as api_app
from gitpilot.agent import journal as journal_mod
from gitpilot.agent.journal import RunJournal, SeedContext


def _journal(root, *, session, run_id, task):
    journal = RunJournal(run_id=run_id, session_id=session, root=root)
    journal.run_started(SeedContext(
        task=task, session_id=session, transcript_index=0,
        topology_id="tool_augmented_react", model="gpt-4o-mini", dialect="native",
    ))
    journal.state_change("running", iteration=1)
    return journal


def test_agent_runs_reaches_its_handler(tmp_path, monkeypatch):
    monkeypatch.setattr(journal_mod, "SESSIONS_ROOT", tmp_path)
    _journal(tmp_path, session="s1", run_id="run_dead", task="fix the parser")
    _journal(tmp_path, session="s1", run_id="run_done", task="done already").finish(
        "completed", summary="ok",
    )

    resp = TestClient(api_app.app).get("/api/v2/agent/runs", params={"session_id": "s1"})

    assert resp.status_code == 200, resp.text
    runs = resp.json()["runs"]
    assert [r["run_id"] for r in runs] == ["run_dead"]
    assert runs[0]["task"] == "fix the parser"
    assert runs[0]["resumable"] is True


def test_agent_runs_for_unknown_session_is_empty_not_404(tmp_path, monkeypatch):
    monkeypatch.setattr(journal_mod, "SESSIONS_ROOT", tmp_path)

    resp = TestClient(api_app.app).get("/api/v2/agent/runs", params={"session_id": "nobody"})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"runs": []}


def test_unknown_api_path_is_still_a_json_404():
    resp = TestClient(api_app.app).get("/api/no/such/route")

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "Not Found"}


def test_catch_all_is_the_last_get_route():
    """No GET can be registered behind the catch-all, where it would be dead."""
    gets = [
        r for r in api_app.app.router.routes
        if isinstance(r, APIRoute) and "GET" in r.methods
    ]
    assert gets[-1].endpoint is api_app.catch_all_spa_routes
    assert [r.path for r in gets].count("/{full_path:path}") == 1
