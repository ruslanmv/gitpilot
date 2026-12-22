"""What the tools return. Each model becomes its tool's output schema."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    id: str = Field(description="Pass this to fetch")
    title: str
    url: str
    text: str = Field(default="", description="The matching line, when there is one")


class SearchResults(BaseModel):
    results: list[SearchResult]


class Document(BaseModel):
    id: str
    title: str
    text: str
    url: str
    metadata: dict[str, str] = Field(default_factory=dict)


class Guide(BaseModel):
    repo: str
    commit: str
    base_branch: str
    protected_branches: list[str]
    forbidden_paths: list[str]
    can_propose_changes: bool
    documents: dict[str, str]


class FileList(BaseModel):
    repo: str
    commit: str
    paths: list[str]
    total: int
    truncated: bool


class FileText(BaseModel):
    repo: str
    commit: str
    path: str
    start_line: int
    end_line: int
    total_lines: int
    text: str
    url: str


class WorkItem(BaseModel):
    id: str
    number: int
    title: str
    state: str
    url: str
    labels: list[str]
    updated_at: str


class WorkItems(BaseModel):
    items: list[WorkItem]


class Check(BaseModel):
    id: str
    name: str
    status: str
    conclusion: str | None
    url: str
    summary: str


class Checks(BaseModel):
    ref: str
    state: Literal["none", "pending", "failure", "success"]
    checks: list[Check]


class IssueCreated(BaseModel):
    number: int
    url: str


class ChangeProposed(BaseModel):
    branch: str
    base: str
    commit: str
    pull_request: int | None
    url: str
    changed_paths: list[str]
    already_existed: bool = False


class CheckLog(BaseModel):
    id: str
    name: str
    url: str
    log: str = Field(description="The part around the failure, without credentials")


class CheckLogs(BaseModel):
    ref: str
    logs: list[CheckLog]
    not_shown: list[str] = Field(description="Other failed checks; ask for them by name")


class CommitInfo(BaseModel):
    sha: str
    title: str
    author: str
    date: str


class FileStat(BaseModel):
    path: str
    status: str
    additions: int
    deletions: int


class Comparison(BaseModel):
    base: str
    head: str
    ahead_by: int = Field(description="Commits in head that base does not have")
    commits: list[CommitInfo]
    files: list[FileStat]
    patch: str = Field(description="Only for the files that match the paths argument")
    truncated: bool = Field(description="The host returned only part of a large comparison")


class Commented(BaseModel):
    url: str
    line_comments: int = 0


class Coder(BaseModel):
    id: str
    enabled: bool = Field(description="Whether the operator lets generate_change use it")
    problem: str = Field(default="", description="Why it cannot run here, when known")


class Models(BaseModel):
    coders: list[Coder]
    default_model: str = Field(description="Used by the ollabridge coder when none is named")
    ollabridge_models: list[str]
    ollabridge_problem: str = ""


class Generated(BaseModel):
    repo: str
    commit: str = Field(description="The commit the change was written against")
    coder: str
    changed_paths: list[str]
    patch: str
    notes: str


class TestReport(BaseModel):
    __test__ = False  # not a pytest class, despite its name

    repo: str
    commit: str
    command: str
    passed: bool
    exit_code: int | None
    timed_out: bool
    tests_passed: int
    tests_failed: int
    tests_skipped: int
    output: str


class JobStatus(BaseModel):
    job_id: str
    kind: Literal["generate_change", "run_tests"]
    status: Literal["running", "finished"]
    seconds: int
    generated: Generated | None = None
    tests: TestReport | None = None
