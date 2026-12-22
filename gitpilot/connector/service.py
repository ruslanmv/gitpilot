"""The connector's operations, independent of MCP and of any transport."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from gitpilot import scm
from gitpilot.commit_attribution import with_attribution
from gitpilot.glob_match import glob_match
from gitpilot.test_detection import parse_test_counts

from . import coding, hosts, logs
from .changes import FileChange, after_changes, check_changes
from .jobs import Job, JobStore
from .policy import (
    BRANCH_PREFIX,
    FORBIDDEN_PATHS,
    ConnectorError,
    Policy,
    RepoRef,
    check_content,
    check_ref,
    redact,
)
from .results import (
    ChangeProposed,
    Check,
    CheckLog,
    CheckLogs,
    Checks,
    Coder,
    Commented,
    CommitInfo,
    Comparison,
    Document,
    FileList,
    FileStat,
    FileText,
    Generated,
    Guide,
    IssueCreated,
    JobStatus,
    Models,
    SearchResult,
    SearchResults,
    TestReport,
    WorkItem,
    WorkItems,
)
from .snapshot import Snapshot, SnapshotStore

MAX_TEXT = 60_000
MAX_RESULTS = 20
MAX_LISTED = 1000
MAX_LOGS = 3
GUIDE_FILES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md")
FAILED = frozenset({"failure", "timed_out", "cancelled", "action_required"})


class LineComment(BaseModel):
    path: str
    line: int = Field(ge=1, description="Line in the new version, within the shown diff")
    body: str = Field(min_length=1)


class _GeneratedChange(BaseModel):
    """A finished generate_change job: its report, and what propose_change needs."""

    report: Generated
    changes: list[FileChange]


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[truncated: {len(text) - limit} more characters; use read_file]"


def _search_files(snap: Snapshot, terms: list[str], path_glob: str | None) -> list[SearchResult]:
    """Files containing every term, best first: whole phrase, then name, then count."""
    phrase = " ".join(terms)
    paths = glob_match(snap.paths, path_glob) if path_glob else snap.paths
    ranked: list[tuple[tuple[int, int, int], str, int, str]] = []
    for path in paths:
        text = snap.files.get(path, "")
        name, lowered = path.lower(), text.lower()
        if not all(term in lowered or term in name for term in terms):
            continue
        needle = phrase if phrase in lowered else next((t for t in terms if t in lowered), "")
        at = lowered.find(needle) if needle else -1
        # lower() can change lengths in rare scripts; the line is only a hint.
        line = lowered.count("\n", 0, at) + 1 if at >= 0 else 0
        lines = text.split("\n")
        excerpt = lines[line - 1].strip()[:240] if 0 < line <= len(lines) else ""
        score = (
            int(bool(needle) and needle == phrase),
            sum(term in name for term in terms),
            min(sum(lowered.count(term) for term in terms), 1000),
        )
        ranked.append((score, path, line, excerpt))
    ranked.sort(key=lambda item: ([-part for part in item[0]], item[1]))
    return [
        SearchResult(
            id=f"file:{snap.repo}@{snap.sha}:{path}",
            title=f"{path}:{line}" if line else path,
            url=snap.url(path, line or None),
            text=excerpt,
        )
        for _, path, line, excerpt in ranked[:MAX_RESULTS]
    ]


class ConnectorService:
    def __init__(
        self,
        policy: Policy,
        store: SnapshotStore | None = None,
        *,
        wait_seconds: float | None = None,
    ) -> None:
        self.policy = policy
        self._store = store or SnapshotStore()
        self._jobs = JobStore()
        self._wait = {} if wait_seconds is None else {"seconds": wait_seconds}

    async def _snapshot(self, repo: RepoRef, ref: str | None) -> Snapshot:
        wanted = check_ref((ref or "").strip() or self.policy.development_branch(repo))
        async with hosts.session(repo):
            return await self._store.get(repo, await hosts.resolve(repo, wanted))

    # -- reading ----------------------------------------------------------- #
    async def search(self, query: str) -> SearchResults:
        repo: str | None = None
        path_glob: str | None = None
        terms: list[str] = []
        for word in query.split():
            if word.startswith("repo:"):
                repo = word[5:]
            elif word.startswith("path:"):
                path_glob = word[5:]
            else:
                terms.append(word.lower())
        if not terms:
            raise ConnectorError("Give at least one word to search for")
        snap = await self._snapshot(self.policy.repo(repo), None)
        results = await asyncio.to_thread(_search_files, snap, terms, path_glob)
        if not path_glob:
            results += await self._search_issues(snap.repo, " ".join(terms))
        return SearchResults(results=results)

    @staticmethod
    async def _search_issues(repo: RepoRef, text: str) -> list[SearchResult]:
        # Quotes and qualifiers (``repo:``) would widen the search beyond this repository.
        safe = re.sub(r"[^\w\s.-]", " ", text).strip()
        if not safe:
            return []
        try:
            async with hosts.session(repo):
                found = await scm.search_issues(
                    safe, owner=repo.owner, repo=repo.name, per_page=5, provider=repo.provider
                )
        except ConnectorError:
            return []  # code results still stand
        prefix = f"{hosts.web_url(repo)}/".lower()
        return [
            SearchResult(
                id=f"{'pull' if '/pull/' in item['html_url'] else 'issue'}:{repo}#{item['number']}",
                title=f"#{item['number']} {item.get('title', '')}",
                url=item["html_url"],
            )
            for item in found.get("items") or []
            if str(item.get("html_url", "")).lower().startswith(prefix)
        ]

    async def fetch(self, item_id: str) -> Document:
        if match := re.fullmatch(r"file:([^@]+)@([^:]+):(.+)", item_id):
            repo, ref, path = match.groups()
            snap = await self._snapshot(self.policy.repo(repo), ref)
            return Document(
                id=item_id,
                title=path,
                text=_clip(snap.text(path)),
                url=snap.url(path),
                metadata={"repo": repo, "commit": snap.sha},
            )
        if match := re.fullmatch(r"(issue|pull):([^#]+)#(\d{1,9})", item_id):
            return await self._fetch_item(
                item_id, self.policy.repo(match[2]), int(match[3]), pull=match[1] == "pull"
            )
        raise ConnectorError(
            "Unknown id: use one from search, file:owner/name@ref:path, issue:owner/name#number "
            "or pull:owner/name#number"
        )

    @staticmethod
    async def _fetch_item(item_id: str, repo: RepoRef, number: int, *, pull: bool) -> Document:
        where = {"provider": repo.provider}
        async with hosts.session(repo):
            if pull:
                item = await scm.get_pull_request(repo.owner, repo.name, number, **where)
            else:
                item = await scm.get_issue(repo.owner, repo.name, number, **where)
                pull = "pull_request" in item  # GitHub numbers both in one series
            notes = await hosts.conversation(repo, number, pull=pull)
            files = (
                await scm.list_pr_files(repo.owner, repo.name, number, **where) if pull else []
            )
        diffs = [
            f"--- {f.get('status')} {f.get('filename')}\n{f.get('patch') or '(no text diff)'}"
            for f in files
        ]
        metadata = {"kind": "pull_request" if pull else "issue", "state": str(item.get("state"))}
        if head := (item.get("head") or {}).get("ref"):
            metadata["branch"] = str(head)
        return Document(
            id=item_id,
            title=f"#{number} {item.get('title', '')}",
            text=_clip("\n\n".join([item.get("body") or "(no description)", *notes, *diffs])),
            url=item["html_url"],
            metadata=metadata,
        )

    async def guide(self, name: str | None) -> Guide:
        repo = self.policy.repo(name)
        snap = await self._snapshot(repo, None)
        return Guide(
            repo=str(repo),
            commit=snap.sha,
            base_branch=self.policy.development_branch(repo),
            protected_branches=sorted(self.policy.protected_branches),
            forbidden_paths=list(FORBIDDEN_PATHS),
            can_propose_changes=self.policy.allow_write,
            documents={n: _clip(snap.files[n], 20_000) for n in GUIDE_FILES if n in snap.files},
        )

    async def list_files(self, repo: str | None, ref: str | None, pattern: str) -> FileList:
        snap = await self._snapshot(self.policy.repo(repo), ref)
        paths = glob_match(snap.paths, pattern)
        return FileList(
            repo=str(snap.repo),
            commit=snap.sha,
            paths=paths[:MAX_LISTED],
            total=len(paths),
            truncated=len(paths) > MAX_LISTED,
        )

    async def read_file(
        self, path: str, repo: str | None, ref: str | None, start: int, count: int
    ) -> FileText:
        snap = await self._snapshot(self.policy.repo(repo), ref)
        lines = snap.text(path).splitlines()
        start = max(1, start)
        chosen = lines[start - 1 : start - 1 + max(1, min(count, 2000))]
        kept: list[str] = []
        size = 0
        for line in chosen:
            size += len(line) + 1
            if kept and size > MAX_TEXT:
                break
            kept.append(line[:MAX_TEXT])
        return FileText(
            repo=str(snap.repo),
            commit=snap.sha,
            path=path,
            start_line=start,
            end_line=start + len(kept) - 1,
            total_lines=len(lines),
            text="\n".join(kept),
            url=snap.url(path, start),
        )

    async def list_work(
        self, name: str | None, kind: Literal["issues", "pull_requests"], state: str
    ) -> WorkItems:
        repo = self.policy.repo(name)
        list_items = scm.list_issues if kind == "issues" else scm.list_pull_requests
        async with hosts.session(repo):
            items = await list_items(
                repo.owner, repo.name, state=state, per_page=50, provider=repo.provider
            )
        prefix = "issue" if kind == "issues" else "pull"
        return WorkItems(
            items=[
                WorkItem(
                    id=f"{prefix}:{repo}#{i['number']}",
                    number=i["number"],
                    title=i.get("title") or "",
                    state=i.get("state") or "",
                    url=i["html_url"],
                    labels=[label["name"] for label in i.get("labels") or []],
                    updated_at=i.get("updated_at") or "",
                )
                for i in items
            ]
        )

    # -- CI ---------------------------------------------------------------- #
    async def checks(self, ref: str, name: str | None) -> Checks:
        repo = self.policy.repo(name)
        async with hosts.session(repo):
            runs = await hosts.check_runs(repo, check_ref(ref))
        state: Literal["none", "pending", "failure", "success"]
        if not runs:
            state = "none"
        elif any(r.conclusion in FAILED for r in runs):
            state = "failure"
        elif any(r.status != "completed" for r in runs):
            state = "pending"
        else:
            state = "success"
        return Checks(
            ref=ref,
            state=state,
            checks=[
                Check(
                    id=r.id,
                    name=r.name,
                    status=r.status,
                    conclusion=r.conclusion,
                    url=r.url,
                    summary=_clip(redact(r.summary), 2000),
                )
                for r in runs
            ],
        )

    async def check_logs(
        self, ref: str, name: str | None, check: str | None, contains: str | None
    ) -> CheckLogs:
        repo = self.policy.repo(name)
        async with hosts.session(repo):
            runs = await hosts.check_runs(repo, check_ref(ref))
            if check:
                wanted = [r for r in runs if check in {r.id, r.name}]
                if not wanted:
                    names = ", ".join(r.name for r in runs) or "none"
                    raise ConnectorError(f"No check is called {check!r}; there are: {names}")
            else:
                wanted = [r for r in runs if r.conclusion in FAILED]
                if not wanted:
                    raise ConnectorError(f"No check of {ref} has failed; name one to read its log")
            found = [await self._check_log(repo, run, contains) for run in wanted[:MAX_LOGS]]
        if len(found) == 1 and isinstance(found[0], ConnectorError):
            raise found[0]
        shown = [
            CheckLog(
                id=run.id,
                name=run.name,
                url=run.url,
                log=f"(the log could not be read: {log})" if isinstance(log, Exception) else log,
            )
            for run, log in zip(wanted, found, strict=False)
        ]
        return CheckLogs(ref=ref, logs=shown, not_shown=[r.name for r in wanted[MAX_LOGS:]])

    @staticmethod
    async def _check_log(
        repo: RepoRef, run: hosts.CheckRun, contains: str | None
    ) -> str | ConnectorError:
        try:
            async with hosts.session(repo):
                text = await hosts.check_log(repo, run)
        except ConnectorError as exc:
            return exc  # one unreadable log must not hide the others
        return await asyncio.to_thread(logs.excerpt, text, contains) or "(empty)"

    async def compare(
        self, base: str, head: str | None, name: str | None, paths: str | None
    ) -> Comparison:
        repo = self.policy.repo(name)
        base = check_ref(base)
        head = check_ref((head or "").strip() or self.policy.development_branch(repo))
        async with hosts.session(repo):
            data = await scm.compare_refs(
                repo.owner, repo.name, base, head, provider=repo.provider
            )
        files: list[dict[str, Any]] = data["files"]
        chosen = set(glob_match([f["filename"] for f in files], paths)) if paths else set()
        patches = [
            f"--- {f.get('status')} {f['filename']}\n{f.get('patch') or '(no text diff)'}"
            for f in files
            if f["filename"] in chosen
        ]
        return Comparison(
            base=base,
            head=head,
            ahead_by=data["ahead_by"],
            commits=[
                CommitInfo(
                    sha=c["sha"],
                    title=c["message"].split("\n", 1)[0],
                    author=c["author"].get("name") or "",
                    date=c["author"].get("date") or "",
                )
                for c in data["commits"]
            ],
            files=[
                FileStat(
                    path=f["filename"],
                    status=f.get("status") or "",
                    additions=f.get("additions") or 0,
                    deletions=f.get("deletions") or 0,
                )
                for f in files
            ],
            patch=_clip("\n\n".join(patches)),
            truncated=data["ahead_by"] > len(data["commits"]) or len(files) >= 300,
        )

    # -- writing ----------------------------------------------------------- #
    async def create_issue(self, title: str, body: str, name: str | None) -> IssueCreated:
        repo = self.policy.repo(name, write=True)
        check_content("The issue", f"{title}\n{body}")
        async with hosts.session(repo):
            issue = await scm.create_issue(
                repo.owner, repo.name, title, body=body, provider=repo.provider
            )
        return IssueCreated(number=issue["number"], url=issue["html_url"])

    async def comment(
        self,
        number: int,
        body: str,
        *,
        name: str | None,
        lines: list[LineComment],
        reply_to: str | None,
    ) -> Commented:
        repo = self.policy.repo(name, write=True)
        if not body.strip():
            raise ConnectorError("Give the comment a body")
        if lines and reply_to:
            raise ConnectorError("Reply to a thread or comment on lines, not both at once")
        check_content("The comment", "\n".join([body, *(c.body for c in lines)]))
        async with hosts.session(repo):
            if reply_to:
                url = await hosts.reply(repo, number, reply_to, body)
            elif lines:
                notes = [hosts.LineNote(c.path, c.line, c.body) for c in lines]
                url = await hosts.review(repo, number, body, notes)
            else:
                # On GitHub this route also accepts an issue's number.
                await scm.get_pull_request(
                    repo.owner, repo.name, number, provider=repo.provider
                )
                url = await hosts.comment(repo, number, body)
        return Commented(url=url, line_comments=len(lines))

    async def propose_change(
        self,
        *,
        title: str,
        description: str,
        changes: list[FileChange] | None,
        job_id: str | None = None,
        repo: str | None,
        base: str | None,
        branch: str | None,
    ) -> ChangeProposed:
        """Commit ``changes`` to a connector branch, as a draft pull request."""
        where = self.policy.repo(repo, write=True)
        target = self.policy.base(base, where)
        if not title.strip():
            raise ConnectorError("Give the change a title")
        check_content("The description", f"{title}\n{description}")
        wanted, basis = await self._requested(where, changes, job_id)
        if branch:
            self.policy.working_branch(branch)
        async with hosts.session(where):
            if branch:
                return await self._add_commit(
                    where, base=target, branch=branch, title=title, changes=wanted, basis=basis
                )
            return await self._open_pull(
                where,
                base=target,
                title=title,
                description=description,
                changes=wanted,
                basis=basis,
            )

    async def _requested(
        self, repo: RepoRef, changes: list[FileChange] | None, job_id: str | None
    ) -> tuple[list[FileChange], Snapshot | None]:
        """The changes a call means: its own, or those of a generate_change job.

        A job's changes come with the version of the project they were written for.
        """
        if bool(changes) == bool(job_id):
            raise ConnectorError("Give either changes or the job_id of a generate_change job")
        if not job_id:
            check_changes(changes or [])
            return changes or [], None
        job = self._jobs.get(job_id)
        if job.kind != "generate_change":
            raise ConnectorError("That job did not generate a change")
        if not job.task.done():
            raise ConnectorError("That job is still running; ask get_job first")
        made: _GeneratedChange = job.result()
        if made.report.repo != str(repo):
            raise ConnectorError(f"That change was written for {made.report.repo}")
        async with hosts.session(repo):
            return made.changes, await self._store.get(repo, made.report.commit)

    async def _open_pull(
        self,
        repo: RepoRef,
        *,
        base: str,
        title: str,
        description: str,
        changes: list[FileChange],
        basis: Snapshot | None,
    ) -> ChangeProposed:
        # The name comes from the request, so a client that retries after a
        # timeout finds its first attempt instead of opening a second one.
        digest = hashlib.sha256(
            json.dumps([base, title, [c.model_dump() for c in changes]]).encode()
        ).hexdigest()[:10]
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "change"
        branch = f"{BRANCH_PREFIX}{slug}-{digest}"

        head = await hosts.branch_head(repo, branch)
        existed = head is not None
        if head is None:
            parent = await hosts.branch_head(repo, base)
            if parent is None:
                raise ConnectorError(f"Branch {base} does not exist in {repo}")
            head = await self._commit(
                repo, parent, branch, title=title, changes=changes, basis=basis, create=True
            )
        pull = await self._find_pull(repo, branch)
        if pull is None:
            existed = False
            pull = await scm.create_pull_request(
                repo.owner,
                repo.name,
                title=title,
                head=branch,
                base=base,
                body=description,
                draft=True,
                provider=repo.provider,
            )
        return ChangeProposed(
            branch=branch,
            base=base,
            commit=head,
            pull_request=pull["number"],
            url=pull["html_url"],
            changed_paths=[c.path for c in changes],
            already_existed=existed,
        )

    async def _add_commit(
        self,
        repo: RepoRef,
        *,
        base: str,
        branch: str,
        title: str,
        changes: list[FileChange],
        basis: Snapshot | None,
    ) -> ChangeProposed:
        parent = await hosts.branch_head(repo, branch)
        if parent is None:
            raise ConnectorError(f"Branch {branch} does not exist in {repo}")
        commit = await self._commit(
            repo, parent, branch, title=title, changes=changes, basis=basis, create=False
        )
        pull = await self._find_pull(repo, branch)
        return ChangeProposed(
            branch=branch,
            base=(pull or {}).get("base", {}).get("ref") or base,
            commit=commit,
            pull_request=pull["number"] if pull else None,
            url=pull["html_url"]
            if pull
            else scm.branch_url(repo.path, branch, provider=repo.provider),
            changed_paths=[c.path for c in changes],
        )

    @staticmethod
    async def _find_pull(repo: RepoRef, branch: str) -> dict[str, Any] | None:
        pulls = await scm.list_pull_requests(
            repo.owner, repo.name, head=f"{repo.owner}:{branch}", provider=repo.provider
        )
        return pulls[0] if pulls else None

    async def _commit(
        self,
        repo: RepoRef,
        parent: str,
        branch: str,
        *,
        title: str,
        changes: list[FileChange],
        basis: Snapshot | None,
        create: bool,
    ) -> str:
        snap = await self._store.get(repo, parent)
        if basis is not None:
            # Whole files from a coder would undo what others changed meanwhile.
            moved = [
                c.path for c in changes if snap.files.get(c.path) != basis.files.get(c.path)
            ]
            if moved:
                raise ConnectorError(
                    f"{', '.join(moved)} changed since this was generated; generate it again"
                )
        after = await asyncio.to_thread(after_changes, snap, changes)
        if all(text is not None and text == snap.files.get(path) for path, text in after.items()):
            raise ConnectorError("These changes leave the repository as it is")
        return await hosts.commit(
            repo,
            parent=parent,
            branch=branch,
            create=create,
            message=with_attribution(title),
            files=after,
            existing=frozenset(snap.files),
        )

    # -- coders and tests ---------------------------------------------------- #
    async def models(self) -> Models:
        names = [coding.BUILT_IN, "claude_code", "codex"]
        names += [c for c in self.policy.coders if c not in names]
        served, problem = await coding.gateway_models()
        coders = [
            Coder(id=n, enabled=n in self.policy.coders, problem=coding.coder_problem(n))
            for n in names
        ]
        coders[0].problem = problem
        return Models(
            coders=coders,
            default_model=coding.default_model(),
            ollabridge_models=served[:200],
            ollabridge_problem=problem,
        )

    async def generate_change(
        self,
        task: str,
        *,
        files: list[str],
        coder: str | None,
        model: str | None,
        name: str | None,
        ref: str | None,
    ) -> JobStatus:
        repo = self.policy.repo(name, listed=True)
        chosen = (coder or "").strip().lower().replace("-", "_") or (*self.policy.coders, "")[0]
        if chosen not in self.policy.coders:
            allowed = ", ".join(self.policy.coders) or "none"
            raise ConnectorError(f"The coder {chosen!r} is not enabled here; enabled: {allowed}")
        if not task.strip():
            raise ConnectorError("Describe the change")
        snap = await self._snapshot(repo, ref)
        return await self._report(
            self._jobs.start(
                "generate_change", self._generate(snap, task, files, chosen, model)
            )
        )

    @staticmethod
    async def _generate(
        snap: Snapshot, task: str, files: list[str], coder: str, model: str | None
    ) -> _GeneratedChange:
        async with hosts.session(snap.repo):
            written = await coding.write_code(snap, task, files=files, coder=coder, model=model)
        check_changes(written.changes)
        after = after_changes(snap, written.changes)
        return _GeneratedChange(
            report=Generated(
                repo=str(snap.repo),
                commit=snap.sha,
                coder=coder,
                changed_paths=[c.path for c in written.changes],
                patch=_clip(await asyncio.to_thread(coding.patch, snap.files, after)),
                notes=redact(written.notes),
            ),
            changes=written.changes,
        )

    async def run_tests(
        self,
        *,
        changes: list[FileChange] | None,
        job_id: str | None,
        tests: list[str],
        name: str | None,
        ref: str | None,
    ) -> JobStatus:
        if not self.policy.run_tests:
            raise ConnectorError("Running tests is off: see GITPILOT_MCP_ALLOW_RUN_TESTS")
        repo = self.policy.repo(name, listed=True)
        wanted: list[FileChange] = []
        basis: Snapshot | None = None
        if changes or job_id:
            wanted, basis = await self._requested(repo, changes, job_id)
        snap = basis or await self._snapshot(repo, ref)
        after = after_changes(snap, wanted)
        return await self._report(
            self._jobs.start("run_tests", self._test(snap, after, tests))
        )

    async def _test(
        self, snap: Snapshot, after: dict[str, str | None], tests: list[str]
    ) -> TestReport:
        async with hosts.session(snap.repo):
            code, output, command = await coding.run_tests(
                snap,
                after,
                tests,
                command=self.policy.test_command,
                timeout=self.policy.test_timeout,
                # Over HTTP the code comes from someone else: never on this host.
                isolated=self.policy.require_allowlist,
            )
        passed, failed, skipped = parse_test_counts(output)
        return TestReport(
            repo=str(snap.repo),
            commit=snap.sha,
            command=command,
            passed=code == 0,
            exit_code=code,
            timed_out=code is None,
            tests_passed=passed,
            tests_failed=failed,
            tests_skipped=skipped,
            output=await asyncio.to_thread(logs.excerpt, output),
        )

    async def job(self, job_id: str) -> JobStatus:
        return await self._report(self._jobs.get(job_id))

    async def _report(self, job: Job) -> JobStatus:
        done = await self._jobs.wait(job, **self._wait)
        status = JobStatus(
            job_id=job.id,
            kind=job.kind,  # type: ignore[arg-type]
            status="finished" if done else "running",
            seconds=job.seconds,
        )
        if done:
            result = job.result()
            if isinstance(result, _GeneratedChange):
                status.generated = result.report
            else:
                status.tests = result
        return status
