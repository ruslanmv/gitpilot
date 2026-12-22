"""A repository at one exact commit, held in memory.

GitHub's code search only indexes the default branch. GitPilot develops on
``ultimate`` while the default is ``master``, so searching there would answer
from released code. Instead the connector downloads the archive of the commit it
was asked about and searches that: every result is from the same commit, and
search does not spend GitHub's small code-search quota.

For reading, the archive is a stream that never touches the disk. ``unpack``
writes it to a temporary folder, for the tools that run something in it.
"""
from __future__ import annotations

import asyncio
import io
import tarfile
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import hosts
from .policy import ConnectorError, RepoRef

MAX_ARCHIVE_BYTES = 80_000_000
MAX_TEXT_BYTES = 80_000_000
MAX_FILE_BYTES = 1_000_000
MAX_CACHED = 3


@dataclass(frozen=True)
class Snapshot:
    repo: RepoRef
    sha: str
    files: dict[str, str] = field(repr=False)
    #: Binary or oversized files: listed, but without text.
    opaque: frozenset[str] = frozenset()

    @property
    def paths(self) -> list[str]:
        return sorted([*self.files, *self.opaque])

    def url(self, path: str, line: int | None = None) -> str:
        return hosts.blob_url(self.repo, self.sha, path, line)

    def text(self, path: str) -> str:
        if path in self.files:
            return self.files[path]
        if path in self.opaque:
            raise ConnectorError(f"{path} is binary or larger than {MAX_FILE_BYTES} bytes")
        raise ConnectorError(f"{path} does not exist at {self.sha[:12]}; try list_files")


def _members(data: bytes) -> Iterator[tuple[tarfile.TarFile, tarfile.TarInfo, str]]:
    """Regular files of an archive, without its single ``owner-repo-sha/`` folder."""
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for member in archive:
            _, _, path = member.name.partition("/")
            if not member.isfile() or not path:
                continue
            total += member.size
            if total > MAX_TEXT_BYTES:
                raise ConnectorError("This repository is too large for the connector to read")
            yield archive, member, path


def parse_archive(data: bytes) -> tuple[dict[str, str], frozenset[str]]:
    """Text files and opaque paths of a ``tar.gz`` archive."""
    files: dict[str, str] = {}
    opaque: set[str] = set()
    for archive, member, path in _members(data):
        handle = archive.extractfile(member) if member.size <= MAX_FILE_BYTES else None
        raw = handle.read() if handle else b"\0"
        try:
            if b"\0" in raw:
                raise ValueError("binary")
            files[path] = raw.decode("utf-8")
        except ValueError:  # includes UnicodeDecodeError
            opaque.add(path)
    return files, frozenset(opaque)


def unpack(data: bytes, folder: Path) -> None:
    """Write an archive's regular files under ``folder``. Links are left out."""
    root = folder.resolve()
    for archive, member, path in _members(data):
        target = (root / path).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ConnectorError(f"The archive holds an unsafe path: {path!r}")
        handle = archive.extractfile(member)
        if handle is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(handle.read())
        target.chmod(0o755 if member.mode & 0o100 else 0o644)


async def download(repo: RepoRef, sha: str) -> bytes:
    return await hosts.download_archive(repo, sha, MAX_ARCHIVE_BYTES)


class SnapshotStore:
    """A small LRU of snapshots. A commit never changes, so entries never expire."""

    def __init__(self, capacity: int = MAX_CACHED) -> None:
        self._capacity = capacity
        self._items: OrderedDict[tuple[str, str], Snapshot] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, repo: RepoRef, sha: str) -> Snapshot:
        key = (str(repo).lower(), sha)
        # One lock for all: concurrent first calls share a single download.
        async with self._lock:
            if key not in self._items:
                data = await download(repo, sha)
                files, opaque = await asyncio.to_thread(parse_archive, data)
                self._items[key] = Snapshot(repo, sha, files, opaque)
                while len(self._items) > self._capacity:
                    self._items.popitem(last=False)
            self._items.move_to_end(key)
            return self._items[key]
