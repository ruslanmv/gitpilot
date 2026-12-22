"""The useful part of a CI log.

A job's log is often megabytes long, mostly installation output. A model needs
the lines around the failure, so those are kept and the rest is counted.
"""
from __future__ import annotations

import re

from .policy import redact

MAX_EXCERPT = 16_000
BEFORE = 4
AFTER = 12
TAIL = 30

_NOISE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?|\r"  # colours, timestamps
    r"|section_(?:start|end):\d+:\S+"  # GitLab's folding marks
)
_TROUBLE = re.compile(
    r"##\[error\]|\bFAILED\b|^E  |\bTraceback\b|\b\w*(?:Error|Exception)\b|\berror\b[:\[ ]"
    r"|\bERROR\b|\bFATAL\b|\bfatal:|npm ERR!|\bpanic:|^FAIL\b"
)


def excerpt(log: str, contains: str | None = None, limit: int = MAX_EXCERPT) -> str:
    """Lines around each failure (or each line with ``contains``), and the end."""
    lines = [_NOISE.sub("", line)[:1000] for line in redact(log).split("\n")]
    if not contains and sum(len(line) + 1 for line in lines) <= limit:
        return "\n".join(lines).strip()
    if contains:
        wanted = contains.lower()
        hits = [i for i, line in enumerate(lines) if wanted in line.lower()]
        if not hits:
            return f"(no line contains {contains!r}; the log has {len(lines)} lines)"
        keep: set[int] = set()
    else:
        hits = [i for i, line in enumerate(lines) if _TROUBLE.search(line)]
        keep = set(range(max(0, len(lines) - TAIL), len(lines)))
    size = sum(len(lines[i]) + 1 for i in keep)
    # From both ends inwards: the first error is often the cause, while the
    # last ones are the runner's own summary.
    order = [hit for pair in zip(hits, reversed(hits), strict=True) for hit in pair]
    for hit in order:
        window = set(range(max(0, hit - BEFORE), min(len(lines), hit + AFTER + 1))) - keep
        cost = sum(len(lines[i]) + 1 for i in window)
        if size + cost > limit:
            break
        keep |= window
        size += cost
    out: list[str] = []
    last = -1
    for index in sorted(keep):
        if index > last + 1:
            out.append(f"[... {index - last - 1} lines left out ...]")
        out.append(lines[index])
        last = index
    if last < len(lines) - 1:
        out.append(f"[... {len(lines) - 1 - last} lines left out ...]")
    return "\n".join(out)
