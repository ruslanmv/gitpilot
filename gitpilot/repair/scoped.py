"""Opt-in SelfRepair dry runs. No network, repository writer or default provider."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import FastAPI, Request

from .policy import validate_changed_files
from .schema import RepairMode, RepairRequest

_REF = r"sha256:[a-f0-9]{64}"
_PROFILE = {"provider": "matrixlab", "profile": "isolated-hello", "required": True}


def digest(text: str) -> str:
    """Identify exact patch or evidence bytes."""
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def binding(body: dict[str, Any]) -> str:
    """Bind the entire previously reviewed request, including the case and deny list."""
    return digest(json.dumps(body, sort_keys=True, allow_nan=False, separators=(",", ":")))


@dataclass(frozen=True)
class Permit:
    """Operator state. The repository is a local mirror selected by the operator."""

    body_ref: str
    case_revision: str
    repository: Path
    base_commit: str
    remaining: int
    model: str
    test_ref: str


@dataclass(frozen=True)
class Candidate:
    """A trusted adapter reports the observed identity and fallback state."""

    patch: str
    model: str
    stubbed: bool
    demo: bool


@dataclass(frozen=True)
class Result:
    """Return a test receipt bound to this exact attempt, never a model opinion."""

    permit: Permit
    patch_ref: str
    run_ref: str
    passed: bool
    tests: int


@dataclass(frozen=True)
class Ports:
    """All capabilities are supplied out of band by the embedding application."""

    authorize: Callable[[Request, str], Permit | None]
    propose: Callable[[RepairRequest, str], Candidate]
    validate: Callable[[Permit, str], Result]


def _require(condition: object) -> None:
    if not condition:
        raise ValueError("unapproved preview")


def _git(directory: Path, *args: str, data: bytes = b"") -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=directory, input=data,
        capture_output=True, check=True, timeout=5,
        env={"GIT_ALLOW_PROTOCOL": "", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    ).stdout


def _context(permit: Permit, path: str) -> str:
    # Read the approved Git object even if the working tree or branch has moved.
    repo, rev = permit.repository, permit.base_commit
    _require(_git(repo, "rev-parse", "--verify", rev + "^{commit}").decode().strip() == rev)
    record = _git(repo, "ls-tree", rev, "--", path)
    _require(record.startswith(b"100644 blob ") and record.endswith(b"\t" + path.encode() + b"\n"))
    obj = rev + ":" + path
    _require(0 < int(_git(repo, "cat-file", "-s", obj)) <= 65536)
    return _git(repo, "cat-file", "blob", obj).decode()


def _check_patch(patch: str, path: str, source: str) -> None:
    # Only ordinary content edits of one existing text file in this profile.
    _require(0 < len(patch.encode()) <= 65536 and "\0" not in patch and "\r" not in patch)
    header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
    _require(patch.startswith(header + "@@ ") and patch.endswith("\n"))
    for line in patch[len(header):].splitlines():
        _require(line.startswith((" ", "-", "+", "@@ ")))
        _require(not line.startswith(("--- ", "+++ ")))
    with TemporaryDirectory() as folder:
        root = Path(folder)
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(source.encode())
        stats = _git(root, "apply", "--numstat", "-z", "-", data=patch.encode())
        _require(re.fullmatch(rb"\d+\t\d+\t" + re.escape(path.encode()) + b"\0", stats))
        _git(root, "apply", "--check", "-", data=patch.encode())


def _preview(request: Request, body: dict[str, Any], db: Path, ports: Ports) -> dict[str, Any]:
    ref = binding(body)
    permit = ports.authorize(request, ref)
    _require(permit and permit.body_ref == ref)
    if permit is None:
        raise ValueError("missing permit")
    _require(type(permit.remaining) is int and permit.remaining == 1)
    _require(re.fullmatch(_REF, permit.case_revision) and re.fullmatch(_REF, permit.test_ref))
    _require(re.fullmatch(r"[a-z0-9A-Z._/-]{1,120}", permit.model))
    req = RepairRequest.model_validate(body)
    _require(body["mode"] == RepairMode.dry_run and body["auto_merge"] is False)
    _require(body["sandbox"] == _PROFILE and body["sandbox"]["required"] is True)
    _require(req.branch == "ultimate" and req.client_id == "selfrepair")
    _require(re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+", req.repo_url))
    _require(re.fullmatch(r"lr-[0-9a-f]{64}-0", req.task_id) and len(req.issues) == 1)
    _require(body["base_commit"] == permit.base_commit == req.base_commit)
    _require(re.fullmatch("[a-f0-9]{40}", req.base_commit))
    _require(body["coder"] == {"provider": "ollabridge", "model": "code-coder"})
    _require(body["forbidden_paths"] and len(req.allowed_paths) == 1)
    path = req.allowed_paths[0]
    _require(re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*[\w-]+\.py", path))
    _require(validate_changed_files([path], req).allowed)
    source = _context(permit, path)
    with closing(sqlite3.connect(db)) as ledger:
        with ledger:
            ledger.execute("CREATE TABLE IF NOT EXISTS attempts "
                           "(id TEXT PRIMARY KEY, ref TEXT, patch TEXT, run TEXT)")
            ledger.execute("INSERT INTO attempts(id,ref) VALUES (?,?)", (req.task_id, ref))
        # Even a timeout spends this one attempt. Reconciliation is an operator action.
        _require(ports.authorize(request, ref) == permit)
        candidate = ports.propose(req.model_copy(deep=True), source)
        _require(candidate.stubbed is False and candidate.demo is False)
        _require(candidate.model == permit.model)
        patch = candidate.patch
        _check_patch(patch, path, source)
        _require(ports.authorize(request, ref) == permit)
        result = ports.validate(permit, patch)
        _require(result.permit == permit and result.patch_ref == digest(patch))
        _require(result.passed is True and type(result.tests) is int and result.tests > 0)
        _require(re.fullmatch(_REF, result.run_ref) and ports.authorize(request, ref) == permit)
        with ledger:
            ledger.execute("UPDATE attempts SET patch=?,run=? WHERE id=?",
                           (result.patch_ref, result.run_ref, req.task_id))
    return {
        "status": "ok", "mode": "dry_run", "demo": False, "stubbed": False,
        "task_id": req.task_id, "scope": "allowed", "base_commit": permit.base_commit,
        "case_revision": permit.case_revision, "model": candidate.model,
        "patch_preview": patch, "patch_ref": result.patch_ref,
        "changed_files": [{"path": path, "change_type": "modified"}],
        "sandbox_result": {"status": "passed", "test_ref": permit.test_ref,
                           "run_ref": result.run_ref, "tests": result.tests},
    }


def scoped_app(ledger: Path, ports: Ports) -> FastAPI:
    """Construct an isolated application. Existing /repair routes remain untouched."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.post("/repair")
    def preview(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        """Return a validated preview or a non-sensitive denial."""
        try:
            return _preview(request, body, ledger, ports)
        except Exception:
            return {"status": "blocked", "mode": "dry_run"}

    return app
