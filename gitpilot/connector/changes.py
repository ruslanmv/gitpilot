"""A change to a repository: what a client sends and what a coder produces."""
from __future__ import annotations

from pydantic import BaseModel, Field

from .policy import (
    MAX_CHANGE_BYTES,
    MAX_CHANGED_FILES,
    ConnectorError,
    check_content,
    check_path,
)
from .snapshot import Snapshot


class Edit(BaseModel):
    old_text: str = Field(min_length=1, description="Exact text that occurs once in the file")
    new_text: str


class FileChange(BaseModel):
    """One file: give exactly one of ``content``, ``edits`` or ``delete``."""

    path: str
    content: str | None = Field(default=None, description="Whole new text of the file")
    edits: list[Edit] | None = Field(
        default=None, description="Exact replacements, applied in order; best for large files"
    )
    delete: bool = False


def apply_edits(path: str, text: str, edits: list[Edit]) -> str:
    """Apply exact, single-occurrence replacements, keeping CRLF line endings."""
    crlf = "\r\n" in text and text.count("\r\n") == text.count("\n")
    if crlf:
        text = text.replace("\r\n", "\n")
    for number, edit in enumerate(edits, 1):
        old = edit.old_text.replace("\r\n", "\n") if crlf else edit.old_text
        new = edit.new_text.replace("\r\n", "\n") if crlf else edit.new_text
        found = text.count(old)
        if found != 1:
            raise ConnectorError(
                f"{path}: old_text of edit {number} occurs {found} times; it must occur once"
            )
        text = text.replace(old, new)
    return text.replace("\n", "\r\n") if crlf else text


def new_text(snap: Snapshot, change: FileChange) -> str | None:
    """The file's text after a change, or None when it is deleted."""
    path = change.path
    if change.delete:
        if path not in snap.files and path not in snap.opaque:
            raise ConnectorError(f"{path} does not exist, so it cannot be deleted")
        return None
    if change.edits:
        text = apply_edits(path, snap.text(path), change.edits)
    else:
        if path in snap.opaque:
            snap.text(path)  # raises: never replace a file the client could not read
        text = change.content or ""
    # Judge what the client wrote, not what the file already contained.
    written = "\n".join(e.new_text for e in change.edits) if change.edits else text
    check_content(path, written)
    return text


def check_changes(changes: list[FileChange]) -> None:
    """Refuse a set of changes the policy does not allow."""
    if not 1 <= len(changes) <= MAX_CHANGED_FILES:
        raise ConnectorError(f"Change between 1 and {MAX_CHANGED_FILES} files at a time")
    paths = [check_path(c.path) for c in changes]
    if len(set(paths)) != len(paths):
        raise ConnectorError("Each path may appear once")
    for change in changes:
        given = [change.content is not None, bool(change.edits), change.delete]
        if sum(given) != 1:
            raise ConnectorError(f"{change.path}: give one of content, edits or delete")


def after_changes(snap: Snapshot, changes: list[FileChange]) -> dict[str, str | None]:
    """Every changed file's new text, within the size limit."""
    after = {change.path: new_text(snap, change) for change in changes}
    if sum(len(text.encode()) for text in after.values() if text) > MAX_CHANGE_BYTES:
        raise ConnectorError(f"The change is larger than {MAX_CHANGE_BYTES} bytes; split it")
    return after
