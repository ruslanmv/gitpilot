"""What GitHub and GitLab do differently.

Everything the two have in common goes through :mod:`gitpilot.scm`. This module
holds the rest: archives, CI jobs and their logs, review threads, and creating a
commit with several files. Each function takes a :class:`RepoRef` and picks the
service itself, so callers never ask which one they are talking to.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from gitpilot import github_api, gitlab_api, scm

from .policy import ConnectorError, RepoRef

MAX_LOG_BYTES = 5_000_000
_SHA = re.compile(r"[0-9a-fA-F]{40}")
_HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class CheckRun:
    id: str
    name: str
    status: str  # queued, in_progress or completed
    conclusion: str | None
    url: str
    summary: str
    #: Whether the service keeps a log that ``check_log`` can read.
    has_log: bool


@dataclass(frozen=True)
class LineNote:
    path: str
    line: int
    body: str


@asynccontextmanager
async def session(repo: RepoRef) -> AsyncIterator[None]:
    """Use the server's credential for this host, and explain its failures."""
    label = "GitLab" if repo.provider == "gitlab" else "GitHub"
    try:
        with scm.execution_context(repo.provider, None):
            yield
    except HTTPException as exc:
        raise ConnectorError(f"{label}: {exc.detail} (HTTP {exc.status_code})") from exc
    except httpx.HTTPError as exc:
        raise ConnectorError(f"{label} could not be reached ({type(exc).__name__})") from exc


def _github(repo: RepoRef) -> str:
    return f"/repos/{repo.path}"


def _gitlab(repo: RepoRef) -> str:
    return f"/projects/{gitlab_api.project_ref(repo.owner, repo.name)}"


def web_url(repo: RepoRef) -> str:
    return scm.web_url(repo.path, repo.provider)


def blob_url(repo: RepoRef, sha: str, path: str, line: int | None = None) -> str:
    middle = "/-/blob/" if repo.provider == "gitlab" else "/blob/"
    return f"{web_url(repo)}{middle}{sha}/{quote(path)}{f'#L{line}' if line else ''}"


# -- downloads --------------------------------------------------------------- #
async def _download(url: str, token: str, limit: int, *, tail: bool = False) -> bytes:
    """Read a file. Past ``limit`` keep only its end (``tail``) or refuse it."""
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "gitpilot"}
    data = bytearray()
    # httpx drops Authorization when a redirect leaves the API's own host.
    async with (
        httpx.AsyncClient(follow_redirects=True, timeout=60.0) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if response.status_code >= 400:
            raise HTTPException(response.status_code, "the download was refused")
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > limit:
                if not tail:
                    raise ConnectorError("This repository is too large for the connector to read")
                del data[:-limit]
    return bytes(data)


async def download_archive(repo: RepoRef, sha: str, limit: int) -> bytes:
    if repo.provider == "gitlab":
        base = f"{gitlab_api.gitlab_api_url()}{_gitlab(repo)}/repository/archive.tar.gz"
        return await _download(f"{base}?sha={sha}", gitlab_api._gitlab_token(), limit)
    url = f"{github_api.GITHUB_API_BASE}{_github(repo)}/tarball/{sha}"
    return await _download(url, github_api._github_token(), limit)


# -- branches and commits ----------------------------------------------------- #
async def resolve(repo: RepoRef, ref: str) -> str:
    """The commit a branch, tag or commit id points at."""
    if _SHA.fullmatch(ref):
        return ref.lower()
    if repo.provider == "gitlab":
        commit = await gitlab_api.gitlab_request(
            f"{_gitlab(repo)}/repository/commits/{quote(ref, safe='')}"
        )
        return str(commit["id"])
    return await github_api._resolve_ref_to_commit_sha(repo.owner, repo.name, ref, None)


async def branch_head(repo: RepoRef, branch: str) -> str | None:
    try:
        if repo.provider == "gitlab":
            data = await gitlab_api.gitlab_request(
                f"{_gitlab(repo)}/repository/branches/{quote(branch, safe='')}"
            )
            return str(data["commit"]["id"])
        data = await github_api.github_request(f"{_github(repo)}/git/ref/heads/{branch}")
        return str(data["object"]["sha"])
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


async def commit(
    repo: RepoRef,
    *,
    parent: str,
    branch: str,
    create: bool,
    message: str,
    files: Mapping[str, str | None],
    existing: frozenset[str],
) -> str:
    """Put one commit on ``branch``; ``None`` as a file's text deletes it."""
    if repo.provider == "gitlab":
        actions = [
            {"action": "delete", "file_path": path}
            if text is None
            else {
                "action": "update" if path in existing else "create",
                "file_path": path,
                "content": text,
            }
            for path, text in files.items()
        ]
        body: dict[str, Any] = {"branch": branch, "commit_message": message, "actions": actions}
        if create:
            body["start_sha"] = parent
        made = await gitlab_api.gitlab_request(
            f"{_gitlab(repo)}/repository/commits", method="POST", json=body
        )
        return str(made["id"])
    head = await _github_commit(repo, parent, message, files)
    if create:
        await github_api.github_request(
            f"{_github(repo)}/git/refs",
            method="POST",
            json={"ref": f"refs/heads/{branch}", "sha": head},
        )
    else:
        await github_api.github_request(
            f"{_github(repo)}/git/refs/heads/{branch}",
            method="PATCH",
            json={"sha": head, "force": False},
        )
    return head


async def _github_commit(
    repo: RepoRef, parent: str, message: str, files: Mapping[str, str | None]
) -> str:
    root = _github(repo)
    base_tree = await github_api._commit_sha_to_tree_sha(repo.owner, repo.name, parent, None)
    listing = await github_api.github_request(
        f"{root}/git/trees/{base_tree}", params={"recursive": 1}
    )
    modes = {item["path"]: item["mode"] for item in listing.get("tree") or []}
    entries = []
    for path, text in files.items():
        mode = modes.get(path, "100644")
        if mode not in {"100644", "100755"}:
            raise ConnectorError(f"{path} is a link, folder or submodule, not a file")
        entry: dict[str, Any] = {"path": path, "mode": mode, "type": "blob"}
        entries.append({**entry, "sha": None} if text is None else {**entry, "content": text})
    tree = await github_api.github_request(
        f"{root}/git/trees", method="POST", json={"base_tree": base_tree, "tree": entries}
    )
    if tree["sha"] == base_tree:
        raise ConnectorError("These changes leave the repository as it is")
    made = await github_api.github_request(
        f"{root}/git/commits",
        method="POST",
        json={"message": message, "tree": tree["sha"], "parents": [parent]},
    )
    return str(made["sha"])


# -- CI ------------------------------------------------------------------------ #
_GITLAB_DONE = {"success": "success", "failed": "failure", "canceled": "cancelled",
                "skipped": "skipped", "manual": "neutral"}


async def check_runs(repo: RepoRef, ref: str) -> list[CheckRun]:
    if repo.provider == "gitlab":
        head = await gitlab_api.gitlab_request(
            f"{_gitlab(repo)}/repository/commits/{quote(ref, safe='')}"
        )
        pipeline = (head or {}).get("last_pipeline")
        if not pipeline:
            return []
        jobs = await gitlab_api._paginate(f"{_gitlab(repo)}/pipelines/{pipeline['id']}/jobs")
        return [_gitlab_check(job) for job in jobs]
    data = await github_api.github_request(
        f"{_github(repo)}/commits/{ref}/check-runs", params={"per_page": 100}
    )
    return [
        CheckRun(
            id=str(run.get("id", "")),
            name=run["name"],
            status=run["status"],
            conclusion=run.get("conclusion"),
            url=run.get("html_url") or "",
            summary=(run.get("output") or {}).get("summary") or "",
            has_log=(run.get("app") or {}).get("slug") == "github-actions",
        )
        for run in (data or {}).get("check_runs") or []
    ]


def _gitlab_check(job: dict[str, Any]) -> CheckRun:
    state = str(job.get("status"))
    conclusion = _GITLAB_DONE.get(state)
    if conclusion == "failure" and job.get("allow_failure"):
        conclusion = "neutral"
    status = "in_progress" if state == "running" else "queued"
    return CheckRun(
        id=str(job["id"]),
        name=job["name"],
        status="completed" if conclusion else status,
        conclusion=conclusion,
        url=job.get("web_url") or "",
        summary=job.get("failure_reason") or "",
        has_log=True,
    )


async def check_log(repo: RepoRef, check: CheckRun) -> str:
    """The end of a check's log, or its annotations when it keeps no log."""
    if repo.provider == "gitlab":
        url = f"{gitlab_api.gitlab_api_url()}{_gitlab(repo)}/jobs/{check.id}/trace"
        raw = await _download(url, gitlab_api._gitlab_token(), MAX_LOG_BYTES, tail=True)
        return raw.decode("utf-8", "replace")
    if check.has_log:
        # For GitHub Actions the check run's id is also the job's id.
        url = f"{github_api.GITHUB_API_BASE}{_github(repo)}/actions/jobs/{check.id}/logs"
        try:
            raw = await _download(url, github_api._github_token(), MAX_LOG_BYTES, tail=True)
        except HTTPException as exc:
            if exc.status_code == 403:
                raise ConnectorError(
                    "GitHub refused the log: the token needs the 'Actions: read' permission"
                ) from exc
            raise
        return raw.decode("utf-8", "replace")
    notes = await github_api.github_request(
        f"{_github(repo)}/check-runs/{check.id}/annotations", params={"per_page": 50}
    )
    lines = [
        f"{n.get('path')}:{n.get('start_line')}: {n.get('annotation_level')}: {n.get('message')}"
        for n in notes or []
    ]
    return "\n".join([check.summary, *lines]).strip()


# -- conversation --------------------------------------------------------------- #
def _note(author: str, where: str, thread: str, body: str) -> str:
    place = f" on {where}" if where else ""
    reply = f" (reply_to={thread})" if thread else ""
    return f"--- comment by {author}{place}{reply}\n{body}"


async def conversation(repo: RepoRef, number: int, *, pull: bool) -> list[str]:
    """Comments of an issue or pull request, with the id that a reply needs."""
    if repo.provider == "gitlab" and pull:
        threads = await gitlab_api._paginate(
            f"{_gitlab(repo)}/merge_requests/{number}/discussions", max_pages=3
        )
        notes = []
        for thread in threads:
            for note in thread.get("notes") or []:
                if note.get("system"):
                    continue
                at = note.get("position") or {}
                where = f"{at.get('new_path')}:{at.get('new_line')}" if at else ""
                author = (note.get("author") or {}).get("username", "unknown")
                notes.append(_note(author, where, str(thread["id"]), note.get("body") or ""))
        return notes

    def login(item: dict[str, Any]) -> str:
        return str((item.get("user") or {}).get("login", "unknown"))

    comments = await scm.list_issue_comments(
        repo.owner, repo.name, number, provider=repo.provider
    )
    notes = [_note(login(c), "", "", c.get("body") or "") for c in comments]
    if not pull:
        return notes
    reviews = await scm.list_pr_reviews(repo.owner, repo.name, number, provider=repo.provider)
    notes += [
        _note(login(r), f"the whole change, {r.get('state')}", "", r["body"])
        for r in reviews
        if r.get("body")
    ]
    lines = await github_api.github_request(
        f"{_github(repo)}/pulls/{number}/comments", params={"per_page": 100}
    )
    return notes + [
        _note(
            login(c),
            f"{c.get('path')}:{c.get('line') or c.get('original_line')}",
            str(c.get("in_reply_to_id") or c["id"]),
            c.get("body") or "",
        )
        for c in lines or []
    ]


def commentable_lines(patch: str) -> dict[int, int | None]:
    """New-file lines shown in a patch, each with its old line if unchanged."""
    lines: dict[int, int | None] = {}
    old = new = 0
    for text in patch.splitlines():
        if header := _HUNK.match(text):
            old, new = int(header[1]), int(header[2])
        elif text.startswith("+"):
            lines[new] = None
            new += 1
        elif text.startswith("-"):
            old += 1
        elif not text.startswith("\\"):
            lines[new] = old
            old, new = old + 1, new + 1
    return lines


async def comment(repo: RepoRef, number: int, body: str) -> str:
    made = await scm.add_pr_comment(repo.owner, repo.name, number, body, provider=repo.provider)
    anchor = f"#note_{made.get('id')}"
    return str(made.get("html_url") or f"{web_url(repo)}/-/merge_requests/{number}{anchor}")


async def reply(repo: RepoRef, number: int, thread: str, body: str) -> str:
    if repo.provider == "gitlab":
        if not re.fullmatch(r"[0-9a-f]{40}", thread):
            raise ConnectorError("reply_to must be an id shown by fetch")
        root = f"{_gitlab(repo)}/merge_requests/{number}"
        made = await gitlab_api.gitlab_request(
            f"{root}/discussions/{thread}/notes", method="POST", json={"body": body}
        )
        return f"{web_url(repo)}/-/merge_requests/{number}#note_{made.get('id')}"
    if not thread.isdigit():
        raise ConnectorError("reply_to must be an id shown by fetch")
    made = await github_api.github_request(
        f"{_github(repo)}/pulls/{number}/comments/{thread}/replies",
        method="POST",
        json={"body": body},
    )
    return str(made["html_url"])


async def review(repo: RepoRef, number: int, body: str, notes: list[LineNote]) -> str:
    """Comment on lines of a change. It never approves or blocks the change."""
    files = await scm.list_pr_files(repo.owner, repo.name, number, provider=repo.provider)
    by_path = {f["filename"]: f for f in files}
    places: list[int | None] = []
    # Checked first: both services refuse such a comment, and without saying which.
    for note in notes:
        lines = commentable_lines((by_path.get(note.path) or {}).get("patch") or "")
        if note.line not in lines:
            raise ConnectorError(
                f"{note.path}:{note.line} is not a line this change shows, so it cannot carry a "
                "comment. Nothing was posted; put that finding in the body instead"
            )
        places.append(lines[note.line])
    if repo.provider == "github":
        made = await github_api.github_request(
            f"{_github(repo)}/pulls/{number}/reviews",
            method="POST",
            json={
                "event": "COMMENT",
                "body": body,
                "comments": [
                    {"path": n.path, "line": n.line, "side": "RIGHT", "body": n.body}
                    for n in notes
                ],
            },
        )
        return str(made["html_url"])
    root = f"{_gitlab(repo)}/merge_requests/{number}"
    refs = (await gitlab_api.gitlab_request(root))["diff_refs"]
    for note, old_line in zip(notes, places, strict=True):
        position = {
            "position_type": "text",
            **{key: refs[key] for key in ("base_sha", "start_sha", "head_sha")},
            "new_path": note.path,
            "old_path": by_path[note.path].get("previous_filename") or note.path,
            "new_line": note.line,
        }
        if old_line is not None:
            position["old_line"] = old_line
        await gitlab_api.gitlab_request(
            f"{root}/discussions", method="POST", json={"body": note.body, "position": position}
        )
    return await comment(repo, number, body)
