"""A repair run works on exactly the commit it was given (ECO-024 G4).

Before, the checkout was the branch head, so a patch could be made against
newer code than the reviewer approved; the pin was only enforced later when
SelfRepair applied the patch.
"""

from __future__ import annotations

import subprocess

import pytest

from gitpilot.repair.schema import RepairRequest
from gitpilot.repair.workspace import WorkspaceError, clone


def _git(cwd, *args):
    proc = subprocess.run(  # noqa: S603 - fixed git argv on a test repository
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True  # noqa: S607
    )
    return proc.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A bare repository whose main has two commits: old, then new."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.email", "t@example.test")
    _git(work, "config", "user.name", "t")
    (work / "app.py").write_text("VERSION = 1\n")
    _git(work, "add", "app.py")
    _git(work, "commit", "-q", "-m", "old")
    old = _git(work, "rev-parse", "HEAD")
    (work / "app.py").write_text("VERSION = 2\n")
    _git(work, "commit", "-q", "-am", "new")
    new = _git(work, "rev-parse", "HEAD")
    bare = tmp_path / "repo.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    _git(bare, "config", "uploadpack.allowReachableSHA1InWant", "true")
    return f"file://{bare}", old, new


def test_the_checkout_is_the_pinned_commit_not_the_branch_head(repo, tmp_path):
    url, old, new = repo
    ws = clone(url, branch="main", commit=old, dest=str(tmp_path / "ws"))
    assert _git(ws.path, "rev-parse", "HEAD") == old != new
    assert (tmp_path / "ws" / "app.py").read_text() == "VERSION = 1\n"


def test_without_a_pin_the_branch_head_is_used_as_before(repo, tmp_path):
    url, _old, new = repo
    ws = clone(url, branch="main", dest=str(tmp_path / "ws"))
    assert _git(ws.path, "rev-parse", "HEAD") == new


def test_an_unknown_commit_fails_instead_of_falling_back(repo, tmp_path):
    url, _old, _new = repo
    with pytest.raises(WorkspaceError, match="pinned commit"):
        clone(url, branch="main", commit="0" * 40, dest=str(tmp_path / "ws"))
    assert not (tmp_path / "ws").exists()  # no checkout is left behind


def test_base_commit_must_be_a_full_sha():
    base = {"client_id": "c", "workspace_id": "w", "task_id": "t",
            "repo_url": "https://example.test/r.git"}
    assert RepairRequest.from_json({**base, "base_commit": "A" * 40}).base_commit == "a" * 40
    assert RepairRequest.from_json(base).base_commit == ""
    with pytest.raises(ValueError, match="full commit SHA"):
        RepairRequest.from_json({**base, "base_commit": "abc123"})
