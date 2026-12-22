"""The MCP connector: policy, operations, HTTP transport with auth, and stdio.

GitHub is replaced by an in-memory repository at the ``github_request`` boundary,
so everything above it (including the MCP SDK and the auth middleware) is real.
"""
from __future__ import annotations

import io
import json
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from gitpilot import github_api, github_issues, github_pulls, github_search
from gitpilot.connector import hosts
from gitpilot.connector import http as connector_http
from gitpilot.connector.auth import AuthConfig, ConnectorTokenVerifier
from gitpilot.connector.changes import Edit, FileChange, apply_edits
from gitpilot.connector.policy import ConnectorError, Policy, check_content, check_path
from gitpilot.connector.service import ConnectorService

BASE_SHA = "a" * 40
FILES = {
    "CLAUDE.md": "# Rules\nBranch from ultimate.\n",
    "gitpilot/app.py": "def alpha():\n    return 1\n\n\ndef beta():\n    return 1\n",
    "scripts/run.sh": "#!/bin/sh\necho hi\n",
    "win.txt": "one\r\ntwo\r\n",
}
LOG = "2026-01-01T00:00:00.0000000Z \x1b[31mE   assert 1 == 2\x1b[0m\nFAILED tests/test_a.py::test_b\n"
PUBLIC_URL = "https://pilot.example.com/mcp"
ISSUER = "https://id.example.com/"


def _archive(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, text in {**files, "logo.png": "\0PNG"}.items():
            info = tarfile.TarInfo(f"ruslanmv-gitpilot-abc/{path}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


class FakeGitHub:
    def __init__(self) -> None:
        self.branches = {"ultimate": BASE_SHA, "master": "b" * 40}
        self.pulls: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []
        self.trees: list[dict[str, Any]] = []
        self.commits = 0
        self.posted: list[tuple[str, Any]] = []

    async def request(
        self, path: str, *, method: str = "GET", json: Any = None, params: Any = None,
        token: Any = None,
    ) -> Any:
        self.calls.append((method, path))
        tail = path.removeprefix("/repos/ruslanmv/gitpilot")
        if tail.startswith("/git/ref/heads/"):
            name = tail.removeprefix("/git/ref/heads/")
            if name not in self.branches:
                raise HTTPException(404, "Not Found")
            return {"object": {"sha": self.branches[name]}}
        if method == "GET" and tail.startswith("/git/commits/"):
            return {"tree": {"sha": "basetree"}}
        if method == "GET" and tail.startswith("/git/trees/"):
            tree = [{"path": p, "mode": "100644"} for p in FILES]
            tree.append({"path": "link", "mode": "120000"})
            tree[2]["mode"] = "100755"
            return {"tree": tree}
        if method == "POST" and tail == "/git/trees":
            self.trees.append(json)
            return {"sha": f"tree{len(self.trees)}"}
        if method == "POST" and tail == "/git/commits":
            self.commits += 1
            return {"sha": f"{self.commits:040x}"}
        if method == "POST" and tail == "/git/refs":
            self.branches[json["ref"].removeprefix("refs/heads/")] = json["sha"]
            return {}
        if method == "PATCH" and tail.startswith("/git/refs/heads/"):
            assert json["force"] is False
            self.branches[tail.removeprefix("/git/refs/heads/")] = json["sha"]
            return {}
        if method == "POST" and tail == "/pulls":
            pull = {
                "number": 100 + len(self.pulls),
                "html_url": "https://github.com/ruslanmv/gitpilot/pull/100",
                "base": {"ref": json["base"]},
                **{k: json[k] for k in ("head", "draft", "title")},
            }
            self.pulls.append(pull)
            return pull
        if method == "GET" and tail == "/pulls":
            head = (params or {}).get("head", "").partition(":")[2]
            return [p for p in self.pulls if not head or p["head"] == head]
        if method == "POST" and tail == "/issues":
            return {"number": 8, "html_url": "https://github.com/ruslanmv/gitpilot/issues/8"}
        if method == "GET" and tail == "/issues/7":
            return {"number": 7, "title": "alpha breaks", "state": "open", "body": "It breaks",
                    "pull_request": {}, "html_url": "https://github.com/ruslanmv/gitpilot/pull/7"}
        if method == "GET" and tail == "/issues/7/comments":
            return [{"user": {"login": "ana"}, "body": "Me too"}]
        if tail == "/pulls/7/files":
            return [{"status": "modified", "filename": "a.py",
                     "patch": "@@ -1,2 +1,2 @@\n same\n-broken\n+fixed"}]
        if path == "/search/issues":
            return {"total_count": 0, "items": [
                {"number": 7, "title": "alpha breaks",
                 "html_url": "https://github.com/ruslanmv/gitpilot/issues/7"},
                {"number": 9, "title": "elsewhere",
                 "html_url": "https://github.com/other/private/issues/9"},
            ]}
        if tail.endswith("/check-runs"):
            return {"check_runs": [
                {"id": 11, "name": "tests", "status": "completed", "conclusion": "failure",
                 "app": {"slug": "github-actions"}},
                {"id": 12, "name": "lint", "status": "in_progress"},
                {"id": 13, "name": "scan", "status": "completed", "conclusion": "failure",
                 "output": {"summary": "1 alert"}, "app": {"slug": "scanner"}},
            ]}
        if tail == "/check-runs/13/annotations":
            return [{"path": "a.py", "start_line": 3, "annotation_level": "failure",
                     "message": "unsafe"}]
        if method == "GET" and tail == "/pulls/7":
            return {"number": 7, "title": "alpha breaks", "state": "open", "body": "It breaks",
                    "head": {"ref": "connector/x"},
                    "html_url": "https://github.com/ruslanmv/gitpilot/pull/7"}
        if tail == "/pulls/7/comments":
            return [{"id": 50, "in_reply_to_id": 40, "path": "a.py", "line": 2, "body": "Why?",
                     "user": {"login": "bo"}}]
        if method == "GET" and tail == "/pulls/7/reviews":
            return [{"user": {"login": "bo"}, "state": "CHANGES_REQUESTED", "body": "Not yet"}]
        if method == "POST" and tail in {
            "/pulls/7/reviews", "/issues/7/comments", "/pulls/7/comments/40/replies"
        }:
            self.posted.append((tail, json))
            return {"html_url": f"https://github.com/ruslanmv/gitpilot/pull/7#{len(self.posted)}"}
        if tail == "/compare/master...ultimate":
            return {
                "ahead_by": 2,
                "commits": [{"sha": "c" * 40, "commit": {
                    "message": "Add beta\n\nLong text",
                    "author": {"name": "Ana", "email": "ana@example.com", "date": "2026-01-01"},
                }}],
                "files": [
                    {"filename": "a.py", "status": "modified", "additions": 1, "patch": "+a"},
                    {"filename": "docs/b.md", "status": "added", "additions": 2, "patch": "+b"},
                ],
            }
        raise AssertionError(f"unexpected GitHub call {method} {path}")


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    for module in (github_api, github_pulls, github_issues, github_search):
        monkeypatch.setattr(module, "github_request", fake.request)

    async def download(url: str, token: str, limit: int, *, tail: bool = False) -> bytes:
        fake.calls.append(("DOWNLOAD", url))
        return LOG.encode() if url.endswith("/logs") else _archive(FILES)

    monkeypatch.setenv("GITPILOT_GITHUB_TOKEN", "test")
    monkeypatch.setattr(hosts, "_download", download)
    return fake


def _service(**overrides: Any) -> ConnectorService:
    values: dict[str, Any] = {"repos": frozenset({"ruslanmv/gitpilot"}), "allow_write": True}
    return ConnectorService(Policy(**{**values, **overrides}))


async def _propose(service: ConnectorService, *changes: FileChange, **kwargs: Any) -> Any:
    args = {"repo": None, "base": None, "branch": None, **kwargs}
    return await service.propose_change(
        title="Fix alpha", description="Why", changes=list(changes), **args
    )


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
class TestPolicy:
    @pytest.mark.parametrize("branch", ["master", "main", "Master", "refs/heads/master"])
    def test_production_branches_are_refused(self, branch: str) -> None:
        with pytest.raises(ConnectorError, match="protected"):
            Policy().base(branch)

    def test_configuration_cannot_unprotect_master(self) -> None:
        policy = Policy.from_env({"GITPILOT_MCP_PROTECTED_BRANCHES": "release"})
        assert {"master", "main", "release"} <= policy.protected_branches
        with pytest.raises(ConnectorError):
            Policy.from_env({"GITPILOT_MCP_BASE_BRANCH": "master"}).base(None)

    def test_writing_needs_both_the_switch_and_an_allowlist(self) -> None:
        with pytest.raises(ConnectorError, match="GITPILOT_MCP_REPOS"):
            Policy(allow_write=True).repo("a/b", write=True)
        with pytest.raises(ConnectorError, match="read-only"):
            Policy(repos=frozenset({"a/b"})).repo("a/b", write=True)

    def test_repositories_outside_the_allowlist_are_refused(self) -> None:
        with pytest.raises(ConnectorError, match="allowed repositories"):
            Policy(repos=frozenset({"a/b"})).repo("a/other")

    @pytest.mark.parametrize("path", [
        "../x", "/etc/passwd", "a//b", "a\\b", "", "a/./b", ".github/workflows/ci.yml",
        ".GitHub/Workflows/ci.yml", ".env", "deploy/.env", "secrets/a", "x/id_rsa", "k.pem",
        ".git/config", "sub/.git/hooks/pre-commit",
    ])
    def test_unsafe_paths_are_refused(self, path: str) -> None:
        with pytest.raises(ConnectorError):
            check_path(path)

    @pytest.mark.parametrize("path", [
        "gitpilot/sandbox_tokens.py", ".env.template", ".github/dependabot.yml", "docs/a b.md",
    ])
    def test_ordinary_paths_are_accepted(self, path: str) -> None:
        assert check_path(path) == path

    def test_credentials_are_refused(self) -> None:
        with pytest.raises(ConnectorError, match="credential"):
            check_content("a.py", "TOKEN = 'ghp_" + "a" * 36 + "'")


# --------------------------------------------------------------------------- #
# Operations
# --------------------------------------------------------------------------- #
class TestReading:
    async def test_search_finds_code_and_only_this_repositorys_issues(self, github) -> None:
        results = (await _service().search("ALPHA")).results
        assert results[0].title == "gitpilot/app.py:1"
        assert results[0].text == "def alpha():"
        assert [r.id for r in results if r.id.startswith("issue:")] == [
            "issue:ruslanmv/gitpilot#7"
        ]

    async def test_a_search_result_can_be_fetched(self, github) -> None:
        service = _service()
        found = (await service.search("beta path:gitpilot/**")).results
        document = await service.fetch(found[0].id)
        assert document.text == FILES["gitpilot/app.py"]
        assert BASE_SHA in document.url

    async def test_a_pull_request_comes_with_its_comments_and_diff(self, github) -> None:
        document = await _service().fetch("issue:ruslanmv/gitpilot#7")
        assert document.metadata == {"kind": "pull_request", "state": "open"}
        assert all(part in document.text for part in (
            "It breaks", "ana\nMe too", "+fixed", "bo on a.py:2 (reply_to=40)\nWhy?", "Not yet",
        ))
        document = await _service().fetch("pull:ruslanmv/gitpilot#7")
        assert document.metadata["branch"] == "connector/x"

    async def test_github_errors_are_explained(self, github) -> None:
        github.branches.clear()
        with pytest.raises(ConnectorError, match="does not exist"):
            await _propose(_service(), FileChange(path="a", content="x"))

    async def test_fetch_obeys_the_allowlist(self, github) -> None:
        with pytest.raises(ConnectorError, match="allowed repositories"):
            await _service().fetch("file:other/private@main:a.py")

    async def test_binary_files_are_listed_but_not_read(self, github) -> None:
        service = _service()
        assert "logo.png" in (await service.list_files(None, None, "*")).paths
        with pytest.raises(ConnectorError, match="binary"):
            await service.read_file("logo.png", None, None, 1, 10)

    async def test_read_file_returns_a_range(self, github) -> None:
        part = await _service().read_file("gitpilot/app.py", None, None, 5, 1)
        assert (part.text, part.end_line, part.total_lines) == ("def beta():", 5, 6)

    async def test_a_failed_check_wins_over_a_pending_one(self, github) -> None:
        assert (await _service().checks("ultimate", None)).state == "failure"


class TestProposing:
    async def test_an_issue_is_opened_unless_it_leaks_a_credential(self, github) -> None:
        assert (await _service().create_issue("T", "B", None)).number == 8
        with pytest.raises(ConnectorError, match="credential"):
            await _service().create_issue("T", "ghp_" + "a" * 36, None)

    async def test_it_opens_a_draft_against_the_development_branch(self, github) -> None:
        edit = Edit(old_text="alpha():\n    return 1", new_text="alpha():\n    return 2")
        result = await _propose(_service(), FileChange(path="gitpilot/app.py", edits=[edit]))
        assert result.branch.startswith("connector/fix-alpha-")
        assert github.pulls[0]["draft"] is True
        assert github.pulls[0]["base"]["ref"] == "ultimate"
        assert github.branches["ultimate"] == BASE_SHA
        assert github.trees[0]["tree"][0]["content"].startswith("def alpha():\n    return 2\n")

    async def test_a_retry_returns_the_first_pull_request(self, github) -> None:
        change = FileChange(path="new.txt", content="x")
        first = await _propose(_service(), change)
        again = await _propose(_service(), change)
        assert again.already_existed
        assert again.pull_request == first.pull_request
        assert (len(github.pulls), github.commits) == (1, 1)

    async def test_a_follow_up_commit_goes_to_the_same_branch(self, github) -> None:
        service = _service()
        first = await _propose(service, FileChange(path="new.txt", content="x"))
        second = await _propose(
            service, FileChange(path="new2.txt", content="y"), branch=first.branch
        )
        assert second.pull_request == first.pull_request
        assert github.branches[first.branch] == second.commit != first.commit

    @pytest.mark.parametrize("branch", ["ultimate", "master", "connector/../master"])
    async def test_other_branches_cannot_be_pushed_to(self, github, branch: str) -> None:
        with pytest.raises(ConnectorError):
            await _propose(_service(), FileChange(path="a", content="x"), branch=branch)
        assert all(method == "GET" for method, _ in github.calls)

    async def test_executables_stay_executable_and_links_are_refused(self, github) -> None:
        await _propose(_service(), FileChange(path="scripts/run.sh", content="#!/bin/sh\n"))
        assert github.trees[0]["tree"][0]["mode"] == "100755"
        with pytest.raises(ConnectorError, match="link"):
            await _propose(_service(), FileChange(path="link", content="/etc/passwd"))

    @pytest.mark.parametrize("change", [
        {"path": "a"}, {"path": "a", "content": "x", "delete": True}, {"path": "a", "edits": []},
    ])
    async def test_each_file_needs_exactly_one_action(self, github, change: dict) -> None:
        with pytest.raises(ConnectorError, match="give one of"):
            await _propose(_service(), FileChange(**change))

    def test_an_ambiguous_edit_is_refused(self) -> None:
        with pytest.raises(ConnectorError, match="occurs 2 times"):
            apply_edits("a", FILES["gitpilot/app.py"], [Edit(old_text="return 1", new_text="")])

    def test_crlf_files_keep_their_line_endings(self) -> None:
        edit = Edit(old_text="one\ntwo", new_text="one\n1.5\ntwo")
        assert apply_edits("w", FILES["win.txt"], [edit]) == "one\r\n1.5\r\ntwo\r\n"


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
ENV = {
    "GITPILOT_MCP_SERVER_TOKEN": "read-token",
    "GITPILOT_MCP_SERVER_MUTATION_TOKEN": "write-token",
    "GITPILOT_MCP_SERVER_ALLOW_MUTATION": "true",
    "GITPILOT_MCP_REPOS": "ruslanmv/gitpilot",
}
OAUTH_ENV = {
    **ENV,
    "GITPILOT_MCP_PUBLIC_URL": PUBLIC_URL,
    "GITPILOT_MCP_OAUTH_ISSUER": ISSUER,
    "GITPILOT_MCP_OAUTH_JWKS_URL": "https://id.example.com/jwks",
    "GITPILOT_MCP_OAUTH_ALLOWED_USERS": "user-1,dev@example.com",
}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = SimpleNamespace(
    get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=KEY.public_key())
)


def _app(env: dict[str, str], jwks: Any = None) -> FastAPI:
    app = FastAPI()
    connector_http.mount(app, env, jwks=jwks)

    @app.get("/{path:path}")
    async def web_ui(path: str) -> str:
        return "web ui"

    return app


def _rpc(client: TestClient, method: str, params: dict, token: str | None = "read-token") -> Any:
    headers = {"accept": "application/json, text/event-stream"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", headers=headers, json=body)


def _token(**claims: Any) -> str:
    payload = {
        "iss": ISSUER, "aud": PUBLIC_URL, "sub": "user-1", "exp": int(time.time()) + 300,
        "scope": "openid gitpilot:read", **claims,
    }
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, KEY, "RS256")


WRITING = {"propose_change", "create_issue", "comment_on_pull_request"}
PROPOSE = {
    "name": "propose_change",
    "arguments": {
        "title": "T", "description": "D", "changes": [{"path": "n.txt", "content": "x"}],
    },
}


class TestHTTP:
    @pytest.fixture
    def client(self, github: FakeGitHub):
        with TestClient(_app(ENV), base_url="http://localhost") as client:
            yield client

    def test_it_speaks_mcp(self, client: TestClient) -> None:
        reply = _rpc(client, "initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        })
        assert reply.status_code == 200, reply.text
        assert reply.json()["result"]["serverInfo"]["name"] == "gitpilot"

    def test_tools_are_described_for_every_client(self, client: TestClient) -> None:
        tools = _rpc(client, "tools/list", {}).json()["result"]["tools"]
        by_name = {t["name"]: t for t in tools}
        assert {"search", "fetch", "propose_change"} <= by_name.keys()
        for name, tool in by_name.items():
            assert name.replace("_", "").isalnum()
            assert tool["outputSchema"]
            hints = tool["annotations"]
            assert {"readOnlyHint", "destructiveHint", "openWorldHint"} <= hints.keys()
            assert hints["readOnlyHint"] is (name not in WRITING)
        # The shape ChatGPT's deep research requires.
        assert list(by_name["search"]["inputSchema"]["properties"]) == ["query"]
        assert list(by_name["fetch"]["inputSchema"]["properties"]) == ["id"]

    def test_search_answers_as_structured_content_and_as_json_text(self, client) -> None:
        result = _rpc(
            client, "tools/call", {"name": "search", "arguments": {"query": "alpha"}}
        ).json()["result"]
        assert result["structuredContent"]["results"][0]["url"].startswith("https://github.com/")
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]

    @pytest.mark.parametrize("token", [None, "wrong", ""])
    def test_callers_without_a_valid_token_are_refused(self, client, token) -> None:
        assert _rpc(client, "tools/list", {}, token).status_code == 401

    def test_the_read_token_cannot_write(self, client, github) -> None:
        result = _rpc(client, "tools/call", PROPOSE).json()["result"]
        assert result["isError"] is True
        assert "gitpilot:write" in result["content"][0]["text"]
        assert github.pulls == []

    def test_the_write_token_can(self, client, github) -> None:
        result = _rpc(client, "tools/call", PROPOSE, "write-token").json()["result"]
        assert not result.get("isError"), result
        assert len(github.pulls) == 1

    def test_unknown_hosts_and_large_bodies_are_refused(self, client) -> None:
        headers = {"authorization": "Bearer read-token", "accept": "application/json"}
        reply = client.post("/mcp", headers={**headers, "host": "evil.example"}, json={})
        assert reply.status_code == 421
        reply = client.post("/mcp", headers=headers, content=b" " * 4_000_001)
        assert reply.status_code == 413

    def test_the_application_can_start_twice(self, github) -> None:
        app = _app(ENV)
        for _ in range(2):
            with TestClient(app, base_url="http://localhost") as client:
                assert _rpc(client, "tools/list", {}).status_code == 200

    def test_write_tools_are_absent_when_writing_is_off(self, github) -> None:
        env = {**ENV, "GITPILOT_MCP_SERVER_ALLOW_MUTATION": "false"}
        with TestClient(_app(env), base_url="http://localhost") as client:
            tools = _rpc(client, "tools/list", {}, "write-token").json()["result"]["tools"]
        assert not (WRITING | {"generate_change", "run_tests", "get_job"}) & {t["name"] for t in tools}

    @pytest.mark.parametrize("missing", ["GITPILOT_MCP_REPOS", "GITPILOT_MCP_SERVER_TOKEN"])
    def test_it_does_not_start_half_configured(self, missing: str) -> None:
        env = {k: v for k, v in ENV.items() if k != missing}
        env.pop("GITPILOT_MCP_SERVER_MUTATION_TOKEN")
        with pytest.raises(ConnectorError):
            connector_http.mount(FastAPI(), env)


class TestOAuth:
    @pytest.fixture
    def client(self, github: FakeGitHub):
        app = _app(OAUTH_ENV, JWKS)
        with TestClient(app, base_url="https://pilot.example.com") as client:
            yield client

    def test_clients_can_discover_how_to_sign_in(self, client: TestClient) -> None:
        challenge = _rpc(client, "tools/list", {}, None).headers["www-authenticate"]
        url = challenge.split('resource_metadata="')[1].split('"')[0]
        metadata = client.get(url).json()
        assert metadata["resource"] == PUBLIC_URL
        assert metadata["authorization_servers"] == [ISSUER]
        assert metadata["scopes_supported"] == ["gitpilot:read", "gitpilot:write"]

    def test_an_allowed_user_signs_in(self, client: TestClient) -> None:
        reply = _rpc(client, "tools/list", {}, _token())
        assert reply.status_code == 200
        assert reply.json()["result"]["tools"][0]["_meta"]["securitySchemes"]

    def test_a_verified_email_identifies_a_user(self, client: TestClient) -> None:
        claims = {"sub": "x", "email": "dev@example.com"}
        assert _rpc(client, "tools/list", {}, _token(**claims)).status_code == 401
        token = _token(**claims, email_verified=True)
        assert _rpc(client, "tools/list", {}, token).status_code == 200

    @pytest.mark.parametrize("claims", [
        {"sub": "stranger"}, {"aud": "https://other.example.com"},
        {"iss": "https://evil.example.com/"}, {"exp": int(time.time()) - 300}, {"exp": None},
    ])
    def test_other_tokens_are_refused(self, client: TestClient, claims: dict) -> None:
        assert _rpc(client, "tools/list", {}, _token(**claims)).status_code == 401

    def test_a_token_without_our_scope_is_refused(self, client: TestClient) -> None:
        assert _rpc(client, "tools/list", {}, _token(scope="openid")).status_code == 403

    def test_a_read_scope_cannot_write(self, client, github) -> None:
        assert _rpc(client, "tools/call", PROPOSE, _token()).json()["result"]["isError"]
        both = _token(scope="gitpilot:read gitpilot:write")
        assert not _rpc(client, "tools/call", PROPOSE, both).json()["result"].get("isError")

    async def test_a_token_signed_with_a_shared_secret_is_refused(self) -> None:
        verifier = ConnectorTokenVerifier(AuthConfig.from_env(OAUTH_ENV), JWKS)
        forged = jwt.encode({"sub": "user-1"}, "k" * 32, "HS256")
        assert await verifier.verify_token(forged) is None

    @pytest.mark.parametrize("name", [
        "GITPILOT_MCP_PUBLIC_URL", "GITPILOT_MCP_OAUTH_JWKS_URL",
        "GITPILOT_MCP_OAUTH_ALLOWED_USERS",
    ])
    def test_incomplete_oauth_settings_are_refused(self, name: str) -> None:
        with pytest.raises(ConnectorError, match=name):
            AuthConfig.from_env({**OAUTH_ENV, name: ""})


# --------------------------------------------------------------------------- #
# stdio and packaging
# --------------------------------------------------------------------------- #
async def test_the_cli_serves_a_real_client_over_stdio(tmp_path: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gitpilot", "mcp"],
        env={"GITPILOT_CONFIG_DIR": str(tmp_path), "PYTHONUTF8": "1"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        hello = await session.initialize()
        tools = (await session.list_tools()).tools
        refused = await session.call_tool("read_file", {"path": "x", "repo": "not-a-repo"})
    assert hello.serverInfo.name == "gitpilot"
    assert "search" in {t.name for t in tools}
    assert "propose_change" not in {t.name for t in tools}
    assert refused.isError


def test_the_plugin_manifests_agree() -> None:
    root = Path(__file__).parents[1]
    plugin = root / "plugins" / "gitpilot"

    def load(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    claude = load(plugin / ".claude-plugin" / "plugin.json")
    codex = load(plugin / ".codex-plugin" / "plugin.json")
    assert (claude["name"], claude["version"]) == (codex["name"], codex["version"])
    entry = load(root / ".claude-plugin" / "marketplace.json")["plugins"][0]
    assert entry["name"] == claude["name"]
    assert (root / entry["source"]).resolve() == plugin
    agents = load(root / ".agents" / "plugins" / "marketplace.json")["plugins"][0]
    assert (root / agents["source"]["path"]).resolve() == plugin
    assert load(plugin / ".mcp.json")["mcpServers"]["gitpilot"]["args"] == ["mcp"]
    for skill in (plugin / "skills").iterdir():
        text = (skill / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith(f"---\nname: {skill.name}\ndescription: ")
