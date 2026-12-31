"""Only local Git objects and a deterministic adapter. No browser, provider or push."""

import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from gitpilot.repair.scoped import Candidate, Permit, Ports, Result, binding, digest, scoped_app

PATCH = """diff --git a/hello.py b/hello.py
--- a/hello.py
+++ b/hello.py
@@ -1 +1 @@
-greeting = "wrong"
+greeting = "Hello, stdio World!"
"""


def _git(directory, *args):
    return subprocess.check_output(["git", *args], cwd=directory, text=True).strip()


@pytest.fixture
def local(tmp_path):
    """Make an approved revision with a newer, unrelated branch tip."""
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "ultimate")
    _git(repo, "config", "user.name", "Ruslan Magana Vsevolodovna")
    _git(repo, "config", "user.email", "51296249+ruslanmv@users.noreply.github.com")
    for value in ("wrong", "moved"):
        (repo / "hello.py").write_text(f'greeting = "{value}"\n')
        _git(repo, "add", "hello.py")
        _git(repo, "commit", "-q", "-m", value)
    base = _git(repo, "rev-parse", "HEAD~1")
    body = {
        "client_id": "selfrepair", "workspace_id": "maintenance-fixture",
        "task_id": "lr-" + digest("incident")[7:] + "-0", "mode": "dry_run",
        "repo_url": "https://github.com/example/hello", "branch": "ultimate",
        "base_commit": base, "allowed_paths": ["hello.py"], "forbidden_paths": [".env"],
        "issues": [{"id": "fix"}], "coder": {"provider": "ollabridge", "model": "code-coder"},
        "sandbox": {"provider": "matrixlab", "profile": "isolated-hello", "required": True},
        "auto_merge": False, "human_approval": True,
    }
    permit = Permit(binding(body), digest("revision"), repo, base, 1, "fixture-only", digest("test"))
    return SimpleNamespace(repo=repo, body=body, permit=permit, db=tmp_path / "attempts.db",
                           propose=Mock(return_value=Candidate(PATCH, "fixture-only", False, False)),
                           receipt=Mock(return_value=Result(permit, digest(PATCH), digest("run"), True, 1)))


def _post(local):
    ports = Ports(lambda request, ref: local.permit, local.propose, local.receipt)
    with TestClient(scoped_app(local.db, ports)) as client:
        return client.post("/repair", json=local.body).json()


def test_old_object_and_restarted_ledger(local):
    """Only the old file reaches the model, with the original checkout untouched."""
    result = _post(local)
    assert result["status"] == "ok" and result["patch_ref"] == digest(PATCH)
    assert result["model"] == "fixture-only" and result["sandbox_result"]["run_ref"] == digest("run")
    assert result["case_revision"] == local.permit.case_revision
    assert local.propose.call_args.args[1] == 'greeting = "wrong"\n'
    assert _post(local)["status"] == "blocked"
    local.propose.assert_called_once()
    assert _git(local.repo, "status", "--porcelain") == ""
    assert _git(local.repo, "show", "HEAD:hello.py") == 'greeting = "moved"'
    assert PATCH.encode() not in local.db.read_bytes()


@pytest.mark.parametrize("change", [
    {"allowed_paths": []}, {"allowed_paths": ["*.py"]}, {"allowed_paths": ["../hello.py"]},
    {"forbidden_paths": ["hello.py"]}, {"base_commit": ""}, {"base_commit": "0" * 40},
    {"mode": "apply"}, {"mode": "draft_pr"}, {"auto_merge": True}, {"coder": {}},
])
def test_bad_request_even_with_matching_hash(local, change):
    """Structural checks are independent of request authentication."""
    local.body.update(change)
    local.permit = replace(local.permit, body_ref=binding(local.body))
    assert _post(local)["status"] == "blocked"
    local.propose.assert_not_called()


@pytest.mark.parametrize("change", [
    {"remaining": 0}, {"remaining": True}, {"test_ref": ""}, {"case_revision": ""},
    {"body_ref": digest("another")}, {"base_commit": "a" * 40},
])
def test_invalid_grant(local, change):
    """Fail closed before invoking a model."""
    local.permit = replace(local.permit, **change)
    assert _post(local)["status"] == "blocked"
    local.propose.assert_not_called()


@pytest.mark.parametrize("change", [
    {"stubbed": True}, {"demo": True}, {"model": "other"}, {"patch": ""},
    {"patch": PATCH.replace("a/hello.py", "a/other.py")},
    {"patch": PATCH + PATCH.replace("hello.py", "other.py")},
    {"patch": PATCH.replace("wrong", "moved")},
])
def test_bad_patch(local, change):
    """Do not pass unrelated edits, changed models or fallbacks to validation."""
    local.propose.return_value = replace(local.propose.return_value, **change)
    assert _post(local)["status"] == "blocked"
    local.receipt.assert_not_called()


@pytest.mark.parametrize("change", [
    {"passed": False}, {"tests": 0}, {"run_ref": ""}, {"patch_ref": digest("other")},
])
def test_invalid_validation(local, change):
    """A positive model response alone cannot authorize release of a preview."""
    local.receipt.return_value = replace(local.receipt.return_value, **change)
    assert _post(local) == {"status": "blocked", "mode": "dry_run"}
    assert _post(local)["status"] == "blocked"
    local.propose.assert_called_once()


def test_revoked_after_inference(local):
    """A late revocation discards the proposed patch."""
    def revoke(*args):
        local.permit = None
        return local.propose.return_value

    local.propose.side_effect = revoke
    assert _post(local)["status"] == "blocked"
    local.receipt.assert_not_called()
