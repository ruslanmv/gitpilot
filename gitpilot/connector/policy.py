"""What the connector may touch: configuration and the rules it enforces.

The rules in ``CLAUDE.md`` ("agents never touch ``master``") are instructions a
model can ignore. Here they are code: a client that asks for a change to a
protected branch is refused, whatever its prompt says.

Everything fails closed. Writes are off until switched on, and always need an
explicit repository allowlist. So does every request that arrives over HTTP,
because there the caller borrows the *server's* GitHub or GitLab credential.
Running code (a coding agent, the tests) is switched on separately again.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from gitpilot.glob_match import glob_to_regex

READ_SCOPE = "gitpilot:read"
WRITE_SCOPE = "gitpilot:write"

DEFAULT_REPO = "ruslanmv/gitpilot"
DEFAULT_BASE_BRANCH = "ultimate"
#: Never a base or a target, even when the configuration forgets to say so.
ALWAYS_PROTECTED = frozenset({"master", "main"})
#: Every branch the connector creates (and the only ones it may add to).
BRANCH_PREFIX = "connector/"

MAX_CHANGED_FILES = 25
MAX_CHANGE_BYTES = 1_000_000

#: Paths no client may change. Workflow files run with repository secrets, so a
#: change there is a way to steal them; the rest are credentials or git itself.
FORBIDDEN_PATHS = (
    ".github/workflows/**",
    ".github/actions/**",
    ".git/**",
    "**/.git/**",
    "**/.env",
    "**/.env.local",
    "**/.env.production",
    "**/.pypirc",
    "**/.npmrc",
    "**/.netrc",
    "**/*.pem",
    "**/*.key",
    "**/*.p12",
    "**/id_rsa",
    "**/id_ed25519",
    "**/secrets/**",
    "**/credentials.json",
)

GITLAB_PREFIX = "gitlab:"

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_GITLAB_REPO = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
# Credentials with a recognisable shape. A backstop, not a secret scanner.
_SECRET = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}|glpat-[A-Za-z0-9_-]{20}"
    r"|sk-(?:ant-|proj-)[A-Za-z0-9_-]{24,}|AKIA[0-9A-Z]{16}|hf_[A-Za-z0-9]{34}"
    r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
)


class ConnectorError(Exception):
    """A refusal or failure whose message is safe, and useful, to show the model."""


@dataclass(frozen=True)
class RepoRef:
    """A repository and the service that hosts it."""

    provider: Literal["github", "gitlab"]
    #: On GitLab this can be nested groups: ``group/subgroup``.
    owner: str
    name: str

    @property
    def path(self) -> str:
        return f"{self.owner}/{self.name}"

    def __str__(self) -> str:
        """The form tools accept and return: ``gitlab:group/name`` or ``owner/name``."""
        return f"{GITLAB_PREFIX}{self.path}" if self.provider == "gitlab" else self.path


def parse_repo(text: str) -> RepoRef:
    gitlab = text.lower().startswith(GITLAB_PREFIX)
    path = text[len(GITLAB_PREFIX) :] if gitlab else text
    pattern = _GITLAB_REPO if gitlab else _REPO
    if not pattern.fullmatch(path) or any(set(part) == {"."} for part in path.split("/")):
        raise ConnectorError(f"{text!r} is not a repository; use owner/name or gitlab:group/name")
    owner, _, name = path.rpartition("/")
    return RepoRef("gitlab" if gitlab else "github", owner, name)


def _flag(env: Mapping[str, str], name: str) -> bool:
    return env.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _csv(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in env.get(name, "").split(",") if part.strip())


@dataclass(frozen=True)
class Policy:
    """The limits every tool call is checked against."""

    repos: frozenset[str] = frozenset()
    allow_write: bool = False
    base_branch: str = DEFAULT_BASE_BRANCH
    protected_branches: frozenset[str] = ALWAYS_PROTECTED
    #: Over HTTP an empty allowlist means "nothing", not "everything".
    require_allowlist: bool = False
    default_repo: str = field(default=DEFAULT_REPO)
    #: Development branches of repositories that do not use ``base_branch``.
    bases: Mapping[str, str] = field(default_factory=dict)
    #: Who may write code for ``generate_change``; empty means nobody.
    coders: tuple[str, ...] = ()
    run_tests: bool = False
    test_command: str = ""
    test_timeout: int = 600

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, require_allowlist: bool = False
    ) -> Policy:
        source = os.environ if env is None else env
        repos: list[str] = []
        bases: dict[str, str] = {}
        for entry in _csv(source, "GITPILOT_MCP_REPOS"):
            name, _, base = entry.partition("@")
            try:
                repos.append(str(parse_repo(name)))
                if base:
                    bases[repos[-1].lower()] = check_ref(base)
            except ConnectorError as exc:
                raise ConnectorError(f"GITPILOT_MCP_REPOS: {exc}") from exc
        timeout = source.get("GITPILOT_MCP_TEST_TIMEOUT", "").strip() or "600"
        if not timeout.isdigit() or not 1 <= int(timeout) <= 3600:
            raise ConnectorError("GITPILOT_MCP_TEST_TIMEOUT must be 1 to 3600 seconds")
        return cls(
            repos=frozenset(r.lower() for r in repos),
            allow_write=_flag(source, "GITPILOT_MCP_SERVER_ALLOW_MUTATION"),
            base_branch=source.get("GITPILOT_MCP_BASE_BRANCH", "").strip() or DEFAULT_BASE_BRANCH,
            protected_branches=ALWAYS_PROTECTED
            | {b.lower() for b in _csv(source, "GITPILOT_MCP_PROTECTED_BRANCHES")},
            require_allowlist=require_allowlist,
            default_repo=repos[0] if repos else DEFAULT_REPO,
            bases=bases,
            coders=tuple(
                c.lower().replace("-", "_") for c in _csv(source, "GITPILOT_MCP_CODERS")
            ),
            run_tests=_flag(source, "GITPILOT_MCP_ALLOW_RUN_TESTS"),
            test_command=source.get("GITPILOT_MCP_TEST_COMMAND", "").strip(),
            test_timeout=int(timeout),
        )

    @property
    def uses_write_scope(self) -> bool:
        """Whether any tool that needs more than read access is offered."""
        return self.allow_write or bool(self.coders) or self.run_tests

    def repo(self, name: str | None, *, write: bool = False, listed: bool = False) -> RepoRef:
        """Resolve and authorise a repository (the default one if omitted).

        ``listed`` demands an explicit allowlist, as writing always does.
        """
        repo = parse_repo((name or "").strip() or self.default_repo)
        if self.repos and str(repo).lower() not in self.repos:
            raise ConnectorError(f"{repo} is not in this connector's allowed repositories")
        if not self.repos and (write or listed or self.require_allowlist):
            raise ConnectorError(
                "No repository is allowed yet: the operator must set GITPILOT_MCP_REPOS"
            )
        if write and not self.allow_write:
            raise ConnectorError(
                "This connector is read-only: the operator must set "
                "GITPILOT_MCP_SERVER_ALLOW_MUTATION=true to allow changes"
            )
        return repo

    def development_branch(self, repo: RepoRef) -> str:
        return self.bases.get(str(repo).lower(), self.base_branch)

    def base(self, branch: str | None, repo: RepoRef | None = None) -> str:
        """The branch a pull request targets; never a protected one."""
        development = self.development_branch(repo) if repo else self.base_branch
        name = (branch or "").strip() or development
        name = name.removeprefix("refs/heads/")
        if name.lower() in self.protected_branches:
            raise ConnectorError(
                f"{name} is protected: changes go to the development branch "
                f"({development}), and only a person releases to production"
            )
        check_ref(name)
        return name

    @staticmethod
    def working_branch(branch: str) -> str:
        """An existing branch this connector may push to."""
        check_ref(branch)
        if not branch.startswith(BRANCH_PREFIX):
            raise ConnectorError(f"Only branches starting with {BRANCH_PREFIX} can be updated")
        return branch


def check_ref(ref: str) -> str:
    """Refuse a ref that could change the meaning of an API path."""
    if not _BRANCH.fullmatch(ref) or ".." in ref or "//" in ref or ref.endswith(("/", ".lock")):
        raise ConnectorError(f"{ref!r} is not a valid branch or commit")
    return ref


def check_path(path: str) -> str:
    """Normalised repository path that a change may write, or an error."""
    parts = path.split("/")
    if (
        not path
        or len(path) > 400
        or "\\" in path
        or any(ord(c) < 32 for c in path)
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise ConnectorError(f"{path!r} is not a valid repository path")
    lowered = path.lower()
    for pattern in FORBIDDEN_PATHS:
        # ``**/x`` must also cover ``x`` at the root.
        candidates = (pattern, pattern.removeprefix("**/"))
        if any(glob_to_regex(p).match(lowered) for p in candidates):
            raise ConnectorError(f"{path} cannot be changed through the connector ({pattern})")
    return path


def redact(text: str) -> str:
    """Hide credentials in text that came from outside, such as a CI log."""
    return _SECRET.sub("[credential removed]", text)


def check_content(path: str, text: str) -> None:
    """Refuse content that carries something shaped like a live credential."""
    if _SECRET.search(text):
        raise ConnectorError(f"{path} contains what looks like a credential; remove it first")
