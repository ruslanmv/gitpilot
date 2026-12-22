"""The connector's CI, review, comparison, coding and test tools, and GitLab.

Coding agents and test runs are real child processes; only the network is faked.
"""
from __future__ import annotations

import asyncio
import io
import json
import shutil
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path
from typing import Any

import httpx
import pytest

from gitpilot import gitlab_api
from gitpilot.connector import coding, hosts, logs, snapshot
from gitpilot.connector.changes import Edit, FileChange
from gitpilot.connector.policy import ConnectorError, Policy, RepoRef, parse_repo
from gitpilot.connector.server import build_server
from gitpilot.connector.service import LineComment
from gitpilot.connector.snapshot import Snapshot
from tests.test_connector import (  # noqa: F401 - github is a fixture
    BASE_SHA,
    FILES,
    FakeGitHub,
    _archive,
    _service,
    github,
)

REPO = "ruslanmv/gitpilot"


def _snap(files: dict[str, str] | None = None) -> Snapshot:
    return Snapshot(parse_repo(REPO), BASE_SHA, files or FILES, frozenset({"logo.png"}))


# --------------------------------------------------------------------------- #
# Addressing repositories
# --------------------------------------------------------------------------- #
class TestRepositories:
    def test_both_services_have_a_form(self) -> None:
        assert parse_repo("a/b") == RepoRef("github", "a", "b")
        nested = parse_repo("gitlab:group/sub/app")
        assert (nested.provider, nested.owner, nested.name) == ("gitlab", "group/sub", "app")
        assert str(nested) == "gitlab:group/sub/app"

    @pytest.mark.parametrize("text", ["a", "a/b/c", "gitlab:a", "a/..", "gitlab:a/../b", "gh:a/b"])
    def test_other_forms_are_refused(self, text: str) -> None:
        with pytest.raises(ConnectorError, match="not a repository"):
            parse_repo(text)

    def test_a_repository_can_have_its_own_development_branch(self) -> None:
        policy = Policy.from_env({"GITPILOT_MCP_REPOS": "a/b, gitlab:g/s/app@develop"})
        assert policy.base(None, policy.repo("a/b")) == "ultimate"
        assert policy.base(None, policy.repo("gitlab:g/s/app")) == "develop"
        with pytest.raises(ConnectorError, match="protected"):
            policy.base("main", policy.repo("gitlab:g/s/app"))

    def test_the_same_path_on_the_other_service_is_not_allowed(self) -> None:
        with pytest.raises(ConnectorError, match="allowed repositories"):
            Policy.from_env({"GITPILOT_MCP_REPOS": "gitlab:a/b"}).repo("a/b")


# --------------------------------------------------------------------------- #
# CI logs
# --------------------------------------------------------------------------- #
class TestLogs:
    async def test_failed_checks_explain_themselves(self, github: FakeGitHub) -> None:  # noqa: F811
        found = await _service().check_logs("ultimate", None, None, None)
        assert [log.name for log in found.logs] == ["tests", "scan"]
        assert found.logs[0].log == "E   assert 1 == 2\nFAILED tests/test_a.py::test_b"
        assert found.logs[1].log == "1 alert\na.py:3: failure: unsafe"
        assert ("DOWNLOAD", f"https://api.github.com/repos/{REPO}/actions/jobs/11/logs") in (
            github.calls
        )

    async def test_an_unknown_check_lists_the_real_ones(self, github) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="tests, lint, scan"):
            await _service().check_logs("ultimate", None, "build", None)

    async def test_a_missing_permission_is_named(self, github, monkeypatch) -> None:  # noqa: F811
        async def refuse(*_args: Any, **_kwargs: Any) -> bytes:
            raise hosts.HTTPException(403, "no")

        monkeypatch.setattr(hosts, "_download", refuse)
        with pytest.raises(ConnectorError, match="Actions: read"):
            await _service().check_logs("ultimate", None, "tests", None)
        # Together with others, one unreadable log does not hide the rest.
        found = await _service().check_logs("ultimate", None, None, None)
        assert "Actions: read" in found.logs[0].log
        assert "unsafe" in found.logs[1].log

    def test_a_long_log_is_reduced_to_its_failures(self) -> None:
        lines = [f"installing package number {i} of many" for i in range(5000)]
        lines[40] = "SyntaxError: first cause"
        lines[4000] = "FAILED tests/test_a.py::test_b"
        text = logs.excerpt("\n".join(lines))
        assert len(text) <= logs.MAX_EXCERPT + 200
        assert "first cause" in text
        assert "test_a.py::test_b" in text
        assert text.endswith("number 4999 of many")
        assert "lines left out" in text

    def test_many_failures_stay_within_the_limit(self) -> None:
        text = logs.excerpt("\n".join(f"ERROR number {i} " + "x" * 90 for i in range(5000)))
        assert len(text) <= logs.MAX_EXCERPT + 200
        assert "number 0 " in text

    def test_a_log_can_be_searched(self) -> None:
        log = "\n".join(["a"] * 50 + ["the needle"] + ["b"] * 50)
        assert "the needle" in logs.excerpt(log, "NEEDLE")
        assert "no line contains" in logs.excerpt(log, "absent")

    def test_credentials_in_a_log_are_hidden(self) -> None:
        assert "ghp_" not in logs.excerpt("token ghp_" + "a" * 36)


# --------------------------------------------------------------------------- #
# Comments and comparison
# --------------------------------------------------------------------------- #
class TestComments:
    async def _comment(self, **kwargs: Any) -> Any:
        values = {"name": None, "lines": [], "reply_to": None, **kwargs}
        return await _service().comment(7, "Looks close", **values)

    async def test_each_kind_goes_to_its_own_place(self, github) -> None:  # noqa: F811
        await self._comment()
        await self._comment(reply_to="40")
        await self._comment(lines=[LineComment(path="a.py", line=2, body="Off by one")])
        assert [where for where, _ in github.posted] == [
            "/issues/7/comments", "/pulls/7/comments/40/replies", "/pulls/7/reviews",
        ]
        review = github.posted[2][1]
        assert review["event"] == "COMMENT"  # never an approval
        assert review["comments"] == [
            {"path": "a.py", "line": 2, "side": "RIGHT", "body": "Off by one"}
        ]

    @pytest.mark.parametrize("line", [LineComment(path="a.py", line=9, body="x"),
                                      LineComment(path="other.py", line=1, body="x")])
    async def test_a_line_outside_the_diff_posts_nothing(self, github, line) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="Nothing was posted"):
            await self._comment(lines=[line])
        assert github.posted == []

    async def test_comments_need_write_access_and_leak_nothing(self, github) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="read-only"):
            await _service(allow_write=False).comment(7, "x", name=None, lines=[], reply_to=None)
        with pytest.raises(ConnectorError, match="credential"):
            await self._comment(lines=[LineComment(path="a.py", line=2, body="ghp_" + "a" * 36)])
        assert github.posted == []

    def test_the_lines_of_a_patch(self) -> None:
        patch = "@@ -10,3 +20,3 @@ def f():\n a\n-b\n+B\n c\n\\ No newline at end of file"
        assert hosts.commentable_lines(patch) == {20: 10, 21: None, 22: 12}


async def test_branches_are_compared(github) -> None:  # noqa: F811
    result = await _service().compare("master", None, None, "docs/**")
    assert (result.head, result.ahead_by, result.truncated) == ("ultimate", 2, True)
    assert result.commits[0].title == "Add beta"
    assert "example.com" not in result.model_dump_json()  # no email addresses
    assert [f.path for f in result.files] == ["a.py", "docs/b.md"]
    assert result.patch == "--- added docs/b.md\n+b"


# --------------------------------------------------------------------------- #
# GitLab
# --------------------------------------------------------------------------- #
class FakeGitLab:
    """Answers at the HTTP boundary of gitlab_api."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.branches = {"develop": "d" * 40}

    async def response(self, path: str, *, method: str = "GET", json: Any = None,
                       params: Any = None, token: Any = None) -> httpx.Response:
        self.calls.append((method, path, json))
        tail = path.removeprefix("/projects/team%2Fweb%2Fapp")
        assert tail != path, path
        return httpx.Response(200, json=self._answer(method, tail, json, params or {}))

    def _answer(self, method: str, tail: str, body: Any, params: Any) -> Any:
        mr = {"iid": 3, "title": "T", "state": "opened", "description": "Body",
              "source_branch": "connector/t", "target_branch": "develop",
              "web_url": "https://gitlab.com/team/web/app/-/merge_requests/3",
              "diff_refs": {"base_sha": "1", "start_sha": "2", "head_sha": "3"}}
        if tail == "/repository/commits/develop":
            return {"id": "d" * 40, "last_pipeline": {"id": 5}}
        if tail.startswith("/repository/branches/"):
            name = tail.rsplit("/", 1)[1].replace("%2F", "/")
            if name not in self.branches:
                raise gitlab_api.HTTPException(404, "not found")
            return {"commit": {"id": self.branches[name]}}
        if (method, tail) == ("POST", "/repository/commits"):
            self.branches[body["branch"]] = "e" * 40
            return {"id": "e" * 40}
        if (method, tail) == ("POST", "/merge_requests"):
            self.requests.append(body)
            return {**mr, "title": body["title"], "source_branch": body["source_branch"]}
        if tail == "/merge_requests":
            return []
        if tail == "/merge_requests/3":
            return mr
        if tail == "/merge_requests/3/diffs":
            return [{"new_path": "a.py", "old_path": "a.py", "diff": "@@ -1,1 +1,2 @@\n x\n+y\n"}]
        if tail == "/merge_requests/3/discussions" and method == "GET":
            return [{"id": "f" * 40, "notes": [
                {"id": 1, "body": "Why?", "author": {"username": "bo"},
                 "position": {"new_path": "a.py", "new_line": 2}},
                {"id": 2, "body": "assigned to bo", "system": True},
            ]}]
        if method == "POST" and "/merge_requests/3/" in tail:
            return {"id": 9, "body": body["body"]}
        if tail == "/pipelines/5/jobs":
            return [
                {"id": 21, "name": "test", "status": "failed", "web_url": "u"},
                {"id": 22, "name": "flaky", "status": "failed", "allow_failure": True},
                {"id": 23, "name": "deploy", "status": "created"},
            ]
        raise AssertionError(f"unexpected GitLab call {method} {tail} {params}")


@pytest.fixture
def gitlab(monkeypatch: pytest.MonkeyPatch) -> FakeGitLab:
    fake = FakeGitLab()

    async def download(url: str, token: str, limit: int, *, tail: bool = False) -> bytes:
        assert token == "gitlab-test"
        fake.calls.append(("DOWNLOAD", url, None))
        return b"section_start:1:x\r\x1b[0KTypeError: no" if "/trace" in url else _archive(FILES)

    monkeypatch.setattr(gitlab_api, "gitlab_response", fake.response)
    monkeypatch.setattr(hosts, "_download", download)
    monkeypatch.setenv("GITPILOT_GITLAB_TOKEN", "gitlab-test")
    monkeypatch.setenv("GITPILOT_GITHUB_TOKEN", "github-test")
    monkeypatch.delenv("GITLAB_BASE_URL", raising=False)
    return fake


class TestGitLab:
    NAME = "gitlab:team/web/app"

    def _service(self) -> Any:
        return _service(repos=frozenset({self.NAME}), default_repo=self.NAME,
                        bases={self.NAME: "develop"})

    async def test_files_are_read_and_linked(self, gitlab: FakeGitLab) -> None:
        service = self._service()
        found = (await service.search("beta path:gitpilot/**")).results[0]
        assert found.id == f"file:{self.NAME}@{'d' * 40}:gitpilot/app.py"
        assert found.url.startswith("https://gitlab.com/team/web/app/-/blob/")
        assert (await service.fetch(found.id)).text == FILES["gitpilot/app.py"]

    async def test_a_change_becomes_a_draft_merge_request(self, gitlab: FakeGitLab) -> None:
        result = await self._service().propose_change(
            title="Fix it", description="Why", repo=None, base=None, branch=None,
            changes=[
                FileChange(path="CLAUDE.md", edits=[Edit(old_text="ultimate", new_text="dev")]),
                FileChange(path="new.txt", content="x"),
                FileChange(path="win.txt", delete=True),
            ],
        )
        body = next(b for m, p, b in gitlab.calls if m == "POST" and p.endswith("/commits"))
        assert body["start_sha"] == "d" * 40
        assert body["branch"] == result.branch
        assert result.branch.startswith("connector/fix-it-")
        assert [(a["action"], a["file_path"]) for a in body["actions"]] == [
            ("update", "CLAUDE.md"), ("create", "new.txt"), ("delete", "win.txt"),
        ]
        assert gitlab.requests[0]["title"] == "Draft: Fix it"
        assert gitlab.requests[0]["target_branch"] == "develop"

    async def test_pipeline_jobs_are_checks_with_logs(self, gitlab: FakeGitLab) -> None:
        checks = await self._service().checks("develop", None)
        assert checks.state == "failure"
        assert [c.conclusion for c in checks.checks] == ["failure", "neutral", None]
        found = await self._service().check_logs("develop", None, None, None)
        assert [(log.name, log.log) for log in found.logs] == [("test", "TypeError: no")]

    async def test_threads_can_be_read_and_answered(self, gitlab: FakeGitLab) -> None:
        service = self._service()
        text = (await service.fetch(f"pull:{self.NAME}#3")).text
        assert f"bo on a.py:2 (reply_to={'f' * 40})\nWhy?" in text
        assert "assigned" not in text
        await service.comment(3, "Fixed", name=None, lines=[], reply_to="f" * 40)
        assert gitlab.calls[-1][1].endswith(f"/discussions/{'f' * 40}/notes")
        with pytest.raises(ConnectorError, match="shown by fetch"):
            await service.comment(3, "x", name=None, lines=[], reply_to="../../../1")

    async def test_line_comments_carry_their_position(self, gitlab: FakeGitLab) -> None:
        lines = [LineComment(path="a.py", line=1, body="n1"),
                 LineComment(path="a.py", line=2, body="n2")]
        await self._service().comment(3, "Summary", name=None, lines=lines, reply_to=None)
        posts = [b for m, p, b in gitlab.calls if m == "POST"]
        assert [p.get("position", {}).get("old_line") for p in posts] == [1, None, None]
        assert posts[1]["position"]["new_line"] == 2
        assert posts[2] == {"body": "Summary"}


# --------------------------------------------------------------------------- #
# Writing code
# --------------------------------------------------------------------------- #
BLOCK = """\
Sure!
FILE: gitpilot/app.py
<<<<<<< SEARCH
def alpha():
    return 1
=======
def alpha():
    return 2
>>>>>>> REPLACE
FILE: docs/new.md
<<<<<<< SEARCH
=======
# New
>>>>>>> REPLACE
"""


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answers of the built-in model, in order; an empty list means it is down."""
    answers: list[str] = []

    def chat(self: Any, name: str, messages: list[dict[str, Any]], **_: Any) -> str:
        if not answers:
            self.fallbacks.append("m: ConnectError")
            return "--- /dev/null\n+++ b/tests/test_health.py\n"
        return answers.pop(0)

    monkeypatch.setattr(coding.OpenAICompatibleClient, "chat", chat)
    return answers


def _coding(**overrides: Any) -> Any:
    return _service(**{"coders": ("ollabridge",), "run_tests": True, **overrides})


async def _generate(service: Any, **kwargs: Any) -> Any:
    values = {"files": ["gitpilot/app.py"], "coder": None, "model": "m", "name": None,
              "ref": None, **kwargs}
    return await service.generate_change("Return 2", **values)


class TestBuiltInModel:
    async def test_a_generated_change_can_be_proposed(self, github, model) -> None:  # noqa: F811
        model.append(BLOCK)
        service = _coding()
        job = await _generate(service)
        assert job.status == "finished"
        assert job.generated.changed_paths == ["gitpilot/app.py", "docs/new.md"]
        assert "-    return 1\n+    return 2\n" in job.generated.patch
        assert github.pulls == []  # writing commits nothing
        result = await service.propose_change(
            title="T", description="D", changes=None, job_id=job.job_id, repo=None, base=None,
            branch=None,
        )
        assert result.changed_paths == job.generated.changed_paths
        assert github.pulls[0]["draft"] is True

    async def test_a_misquoted_line_gets_one_correction(self, github, model) -> None:  # noqa: F811
        model += [BLOCK.replace("def alpha():\n    return 1", "def gamma():"), BLOCK]
        assert (await _generate(_coding())).status == "finished"
        model += ["I cannot do that", "Still no"]
        with pytest.raises(ConnectorError, match="did not produce a change that applies"):
            await _generate(_coding())

    async def test_an_unreachable_model_is_not_replaced_by_a_sample(
        self, github, model  # noqa: F811
    ) -> None:
        with pytest.raises(ConnectorError, match="OllaBridge did not answer"):
            await _generate(_coding())

    async def test_a_model_cannot_write_a_forbidden_file(self, github, model) -> None:  # noqa: F811
        model.append(BLOCK.replace("docs/new.md", ".github/workflows/x.yml"))
        with pytest.raises(ConnectorError, match="cannot be changed"):
            await _generate(_coding())

    async def test_only_enabled_coders_run(self, github, model) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="not enabled here; enabled: ollabridge"):
            await _generate(_coding(), coder="claude-code")
        with pytest.raises(ConnectorError, match="GITPILOT_MCP_REPOS"):
            await _generate(_coding(repos=frozenset()))

    async def test_a_change_to_a_file_that_moved_on_is_refused(
        self, github, model, monkeypatch  # noqa: F811
    ) -> None:
        model.append(BLOCK)
        service = _coding()
        job = await _generate(service)
        github.branches["ultimate"] = "9" * 40

        async def newer(*_args: Any, **_kwargs: Any) -> bytes:
            return _archive({**FILES, "gitpilot/app.py": "# rewritten\n"})

        monkeypatch.setattr(hosts, "_download", newer)
        with pytest.raises(ConnectorError, match=r"app\.py changed since"):
            await service.propose_change(
                title="T", description="D", changes=None, job_id=job.job_id, repo=None,
                base=None, branch=None,
            )
        assert github.pulls == []


class TestJobs:
    async def test_slow_work_is_collected_later(self, github, monkeypatch) -> None:  # noqa: F811
        gate = asyncio.Event()

        async def slow(*_args: Any, **_kwargs: Any) -> coding.Written:
            await gate.wait()
            return coding.Written([FileChange(path="n.txt", content="x")], "done")

        monkeypatch.setattr(coding, "write_code", slow)
        service = _coding()
        service._wait = {"seconds": 0.01}
        first = await _generate(service)
        assert (first.status, first.generated) == ("running", None)
        with pytest.raises(ConnectorError, match="still running"):
            await service.propose_change(
                title="T", description="D", changes=None, job_id=first.job_id, repo=None,
                base=None, branch=None,
            )
        await _generate(service)
        with pytest.raises(ConnectorError, match="already running"):
            await _generate(service)
        gate.set()
        await asyncio.sleep(0.05)
        assert (await service.job(first.job_id)).generated.notes == "done"
        with pytest.raises(ConnectorError, match="Unknown job"):
            await service.job("guess")


# --------------------------------------------------------------------------- #
# Coding agents and tests, as real processes
# --------------------------------------------------------------------------- #
@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Install a script as GitPilot's custom agent; the task is its argument."""

    def install(code: str) -> None:
        script = tmp_path / "agent.py"
        script.write_text(textwrap.dedent(code), encoding="utf-8")
        python = Path(sys.executable).as_posix()
        command = f'"{python}" "{script.as_posix()}" {{prompt}}'
        monkeypatch.setenv("GITPILOT_AGENT_CMD", command)

    return install


class TestAgents:
    async def _run(self) -> Any:
        return await _generate(_coding(coders=("agent",)), model=None)

    async def test_its_edits_become_the_change(self, github, agent, monkeypatch) -> None:  # noqa: F811
        monkeypatch.setenv("SOME_API_KEY", "hidden")
        agent("""
            import json, os, pathlib, sys
            assert sys.stdin.read() == ""
            assert "GITPILOT_GITHUB_TOKEN" not in os.environ and "SOME_API_KEY" not in os.environ
            assert "Return 2" in sys.argv[1]
            app = pathlib.Path("gitpilot/app.py")
            app.write_bytes(app.read_bytes().replace(b"return 1", b"return 2", 1))
            pathlib.Path("win.txt").unlink()
            pathlib.Path("__pycache__").mkdir()
            pathlib.Path("__pycache__/x.pyc").write_bytes(b"\\0")
            print(json.dumps({"type": "result", "result": "Changed alpha"}))
        """)
        made = (await self._run()).generated
        assert made.changed_paths == ["gitpilot/app.py", "win.txt"]
        assert made.notes == "Changed alpha"
        assert "deleted file mode" in made.patch

    @pytest.mark.parametrize(("code", "message"), [
        ("print('not signed in'); raise SystemExit(3)", r"exit code 3\): not signed in"),
        ("print('nothing to do')", "changed nothing. It said: nothing to do"),
        ("import os; os.makedirs('.github/workflows'); open('.github/workflows/a.yml','w')",
         "cannot be changed"),
        ("open('image.bin','wb').write(b'\\xff\\xfe')", "binary file"),
    ])
    async def test_its_failures_are_reported(
        self, github, agent, code: str, message: str  # noqa: F811
    ) -> None:
        agent(code)
        with pytest.raises(ConnectorError, match=message):
            await self._run()

    def test_the_task_never_reaches_a_command_line(self) -> None:
        for name in ("claude_code", "codex"):
            spec = coding.coder_spec(name)
            assert spec is not None
            argv, stdin = coding.agent_command(spec, "do & this", "some-model")
            assert stdin == "do & this"
            assert "do & this" not in argv
            assert argv[-2:] == ["--model", "some-model"]
        spec = coding.coder_spec("claude_code")
        assert spec is not None
        assert {"--restricted", "--strict-mcp-config"} <= set(coding.agent_command(spec, "x", None)[0])

    async def test_a_timeout_stops_the_whole_tree(self, tmp_path: Path) -> None:
        code = "import subprocess,sys; subprocess.run([sys.executable,'-c','import time;time.sleep(60)'])"
        started = asyncio.get_running_loop().time()
        result, _ = await coding.run_process(
            [sys.executable, "-c", code], cwd=tmp_path, env=coding.child_env(), timeout=1
        )
        assert result is None
        assert asyncio.get_running_loop().time() - started < 20


class TestRunningTests:
    COMMAND = f"{Path(sys.executable).as_posix()} -m pytest -q -p no:cacheprovider"
    TEST = FileChange(
        path="tests/test_x.py",
        content="from gitpilot.app import alpha\n\ndef test_a():\n    assert alpha() == 2\n",
    )
    FIX = FileChange(
        path="gitpilot/app.py",
        edits=[Edit(old_text="alpha():\n    return 1", new_text="alpha():\n    return 2")],
    )

    async def _run(self, *changes: FileChange, **kwargs: Any) -> Any:
        values = {"job_id": None, "tests": [], "name": None, "ref": None, **kwargs}
        service = _coding(test_command=self.COMMAND, test_timeout=60)
        return (await service.run_tests(changes=list(changes), **values)).tests

    @pytest.mark.skipif(" " in sys.executable, reason="the command is split on spaces")
    async def test_a_change_is_tested_before_it_is_proposed(
        self, github, monkeypatch  # noqa: F811
    ) -> None:
        # The copy is what gets tested, even when our own code is on PYTHONPATH.
        monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[1]))
        broken = await self._run(self.TEST)
        assert (broken.passed, broken.tests_failed, broken.exit_code) == (False, 1, 1)
        assert "assert 1 == 2" in broken.output
        fixed = await self._run(self.TEST, self.FIX, tests=["tests/test_x.py::test_a"])
        assert (fixed.passed, fixed.tests_passed) == (True, 1)
        assert fixed.command.endswith("tests/test_x.py::test_a")
        assert github.pulls == []

    @pytest.mark.parametrize("test", ["--pdb", "a;b", "a b", "../x", "$(id)", "/etc"])
    async def test_a_test_name_cannot_carry_a_command(self, github, test: str) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="not a test path"):
            await self._run(tests=[test])

    async def test_over_http_the_host_never_runs_code(self, github, monkeypatch) -> None:  # noqa: F811
        async def unhealthy(self: Any) -> dict[str, Any]:
            return {"ok": False, "error": "no runner"}

        async def never(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("ran on the host")

        monkeypatch.setattr(coding.MatrixLabSandbox, "health", unhealthy)
        monkeypatch.setattr(coding, "run_process", never)
        service = _coding(require_allowlist=True, test_command="pytest")
        with pytest.raises(ConnectorError, match="MatrixLab sandbox is not available: no runner"):
            await service.run_tests(changes=None, job_id=None, tests=[], name=None, ref=None)

    async def test_it_is_off_by_default(self, github) -> None:  # noqa: F811
        with pytest.raises(ConnectorError, match="GITPILOT_MCP_ALLOW_RUN_TESTS"):
            await _service().run_tests(changes=None, job_id=None, tests=[], name=None, ref=None)


def test_an_archive_cannot_write_outside_its_folder(tmp_path: Path) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        info = tarfile.TarInfo("root/../../evil.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ConnectorError, match="unsafe path"):
        snapshot.unpack(out.getvalue(), tmp_path / "in")
    assert not (tmp_path / "evil.txt").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_patch_applies_with_git(tmp_path: Path) -> None:
    before = {"a.txt": "one\ntwo", "gone.txt": "x\n", "keep.txt": "k\n"}
    after = {"a.txt": "one\n2\n", "gone.txt": None, "new.txt": "n\n", "empty.txt": ""}
    for path, text in before.items():
        (tmp_path / path).write_bytes(text.encode())
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "-"],
        input=coding.patch(before, after).encode(), cwd=tmp_path, check=True,
    )
    assert {p.name: p.read_bytes().decode() for p in tmp_path.iterdir()} == {
        "a.txt": "one\n2\n", "new.txt": "n\n", "keep.txt": "k\n", "empty.txt": "",
    }


# --------------------------------------------------------------------------- #
# What is offered
# --------------------------------------------------------------------------- #
async def test_models_report_what_can_run(github, monkeypatch) -> None:  # noqa: F811
    async def served() -> tuple[list[str], str]:
        return ["small:1b"], ""

    monkeypatch.setattr(coding, "gateway_models", served)
    monkeypatch.setattr(coding.shutil, "which", lambda *_args, **_kwargs: None)
    models = await _coding().models()
    by_id = {c.id: c for c in models.coders}
    assert (by_id["ollabridge"].enabled, by_id["ollabridge"].problem) == (True, "")
    assert "not installed" in by_id["claude_code"].problem
    assert models.ollabridge_models == ["small:1b"]


@pytest.mark.parametrize(("env", "expected"), [
    ({}, set()),
    ({"GITPILOT_MCP_CODERS": "ollabridge"}, {"generate_change", "get_job"}),
    ({"GITPILOT_MCP_ALLOW_RUN_TESTS": "true"}, {"run_tests", "get_job"}),
    ({"GITPILOT_MCP_SERVER_ALLOW_MUTATION": "true"},
     {"create_issue", "propose_change", "comment_on_pull_request"}),
])
async def test_each_group_of_tools_has_its_own_switch(env: dict[str, str], expected: set) -> None:
    policy = Policy.from_env({"GITPILOT_MCP_REPOS": REPO, **env})
    tools = {t.name for t in await build_server(coding_service(policy)).list_tools()}
    assert expected == tools & {"generate_change", "run_tests", "get_job", "create_issue",
                                "propose_change", "comment_on_pull_request"}
    assert {"get_check_logs", "compare_branches", "list_models"} <= tools


def coding_service(policy: Policy) -> Any:
    from gitpilot.connector.service import ConnectorService

    return ConnectorService(policy)


def test_every_tool_is_documented() -> None:
    root = Path(__file__).parents[1]
    docs = (root / "docs" / "CONNECTOR.md").read_text(encoding="utf-8")
    env = {"GITPILOT_MCP_REPOS": REPO, "GITPILOT_MCP_CODERS": "ollabridge",
           "GITPILOT_MCP_ALLOW_RUN_TESTS": "true", "GITPILOT_MCP_SERVER_ALLOW_MUTATION": "true"}
    tools = asyncio.run(build_server(coding_service(Policy.from_env(env))).list_tools())
    assert [t.name for t in tools if f"`{t.name}`" not in docs] == []
    known = {t.name for t in tools}
    for skill in (root / "plugins" / "gitpilot" / "skills").glob("*/SKILL.md"):
        text = skill.read_text(encoding="utf-8")
        used = {w for w in json.loads(json.dumps(text)).split("`")[1::2] if w.count("_")}
        unknown = {w for w in used if w.islower() and w.isidentifier()} - known
        assert not unknown - {"job_id", "reply_to", "line_comments"}, f"{skill}: {unknown}"
