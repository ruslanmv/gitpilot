"""A real repair run gives the model the files it may change, and never passes the
offline stub off as the model's work (found running ECO-024 variant B against a
model served by OllaBridge Cloud)."""

from __future__ import annotations

import subprocess

import httpx
import pytest

from gitpilot.inference.openai_compatible_client import OpenAICompatibleClient
from gitpilot.repair.schema import RepairRequest
from gitpilot.repair.service import RepairService

SOURCE = "def days(a, b):\n    return b - a\n"
PATCH = (
    "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n"
    " def days(a, b):\n-    return b - a\n+    return b - a + 1\n"
)


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)  # noqa: S603, S607


@pytest.fixture
def repo_url(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.email", "t@example.test")
    _git(work, "config", "user.name", "t")
    (work / "app.py").write_text(SOURCE)
    (work / ".env").write_text("TOKEN=not-for-the-model\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    bare = tmp_path / "repo.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    return f"file://{bare}"


class RecordingCoder:
    """The built-in coder's interface, recording prompts."""

    def __init__(self, fallbacks=()):
        self.prompts: dict[str, str] = {}
        self.fallbacks = list(fallbacks)

    def fast(self, user, system=None, **_):  # noqa: ARG002
        self.prompts["fast"] = user
        return "change the return value"

    def code(self, user, system=None, **_):  # noqa: ARG002
        self.prompts["code"] = user
        return PATCH

    def review(self, user, system=None, **_):  # noqa: ARG002
        return "low risk"


def _request(url, allowed=("app.py", ".env")):
    return RepairRequest(
        client_id="c", workspace_id="w", task_id="t1", repo_url=url, branch="main",
        allowed_paths=list(allowed), issues=[],
    )


def test_the_model_sees_the_current_text_of_the_files_it_may_change(repo_url):
    coder = RecordingCoder()
    resp = RepairService(coder=coder, demo_mode=False).run(_request(repo_url))
    assert resp.status == "ok", resp.warnings
    assert resp.stubbed is False
    for role in ("fast", "code"):
        assert "--- app.py (current content) ---\n" + SOURCE in coder.prompts[role]
        # forbidden paths never reach the model
        assert "not-for-the-model" not in coder.prompts[role]
    assert "@@ -start,count +start,count @@" in coder.prompts["code"]


def test_glob_scopes_are_not_expanded_into_the_prompt(repo_url):
    coder = RecordingCoder()
    RepairService(coder=coder, demo_mode=False).run(_request(repo_url, allowed=("*.py",)))
    assert "current content" not in coder.prompts["code"]


def test_stub_output_after_a_failed_model_call_is_flagged(repo_url):
    coder = RecordingCoder(fallbacks=["code-coder: HTTPStatusError (HTTP 404)"])
    resp = RepairService(coder=coder, demo_mode=False).run(_request(repo_url))
    assert resp.stubbed is True
    assert any("not a repair" in w and "HTTP 404" in w for w in resp.warnings)
    assert resp.to_json()["stubbed"] is True                          # what SelfRepair reads


def test_a_base_url_with_v1_is_not_doubled(monkeypatch):
    seen = []

    def fake_post(url, **_kw):
        seen.append(url)
        body = {"choices": [{"message": {"content": "ok"}}]}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    client = OpenAICompatibleClient(
        base_url="https://cloud.example/v1", api_key="k", demo_mode=False
    )
    assert client.chat("m", [{"role": "user", "content": "hi"}]) == "ok"
    assert seen == ["https://cloud.example/v1/chat/completions"]
    assert client.fallbacks == []


def test_a_failed_call_is_recorded_not_hidden(monkeypatch):
    def fake_post(url, **_kw):
        return httpx.Response(404, json={"detail": "no"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    client = OpenAICompatibleClient(base_url="https://cloud.example", api_key="k", demo_mode=False)
    client.chat("code-coder", [{"role": "user", "content": "hi"}])
    assert client.fallbacks == ["code-coder: HTTPStatusError (HTTP 404)"]


def test_demo_mode_still_answers_from_the_stub_without_a_fallback():
    client = OpenAICompatibleClient(base_url="", demo_mode=True)
    assert client.chat("code-coder", [{"role": "user", "content": "hi"}])
    assert client.fallbacks == []


def test_a_diff_keeps_its_final_newline_and_gets_its_hunk_counts_fixed():
    from gitpilot.repair.service import _ensure_diff

    # the model's diff from a real run: the header claims 3 old / 4 new lines, the hunk has 3 / 6
    raw = (
        "```diff\n--- a/dates.py\n+++ b/dates.py\n@@ -5,3 +5,4 @@\n"
        "     if end < start:\n         raise ValueError(\"end is before start\")\n"
        "-    return (end - start).days\n+    # count both ends\n+    #\n+    #\n"
        "+    return (end - start).days + 1\n```\n"
    )
    fixed = _ensure_diff(raw)
    assert "@@ -5,3 +5,6 @@" in fixed
    assert fixed.endswith("+    return (end - start).days + 1\n")
    assert _ensure_diff("") == ""


def test_recounting_stops_at_the_next_file_of_a_multi_file_diff(tmp_path):
    from gitpilot.repair.service import _ensure_diff

    work = tmp_path / "w"
    work.mkdir()
    _git(work, "init", "-q")
    (work / "a.py").write_text("x = 1\n")
    (work / "b.py").write_text("y = 1\n")
    _git(work, "add", "-A")
    _git(work, "-c", "user.email=t@e.t", "-c", "user.name=t", "commit", "-q", "-m", "i")
    (work / "a.py").write_text("x = 2\n")
    (work / "b.py").write_text("y = 2\n")
    diff = subprocess.run(  # noqa: S603
        ["git", "diff"], cwd=work, check=True, capture_output=True, text=True  # noqa: S607
    ).stdout
    _git(work, "checkout", "-q", "--", ".")
    (tmp_path / "p.diff").write_text(_ensure_diff(diff))
    _git(work, "apply", "--check", str(tmp_path / "p.diff"))   # still a valid patch


def test_a_reviewer_only_failure_still_flags_the_response(repo_url):
    class ReviewerFails(RecordingCoder):
        def review(self, user, system=None, **_):  # noqa: ARG002
            self.fallbacks.append("code-reviewer: HTTPStatusError (HTTP 503)")
            return "Risk: low"

    resp = RepairService(coder=ReviewerFails(), demo_mode=False).run(_request(repo_url))
    assert resp.stubbed is True
    assert any("HTTP 503" in w for w in resp.warnings)


def test_a_symlink_to_a_forbidden_file_is_not_shown_to_the_model(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / ".env").write_text("TOKEN=not-for-the-model\n")
    (work / "app.py").symlink_to(".env")
    _git(work, "add", "-A")
    _git(work, "-c", "user.email=t@e.t", "-c", "user.name=t", "commit", "-q", "-m", "i")
    bare = tmp_path / "repo.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    coder = RecordingCoder()
    RepairService(coder=coder, demo_mode=False).run(_request(f"file://{bare}", allowed=("app.py",)))
    assert "not-for-the-model" not in coder.prompts["code"]
