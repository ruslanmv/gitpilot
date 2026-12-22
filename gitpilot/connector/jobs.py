"""Work that outlives one tool call.

MCP clients give up on a call after about a minute, while a coding agent or a
test run can take many. Such a call waits briefly and then answers with a job
id, which ``get_job`` asks about. Jobs live in this process's memory: they are
lost on a restart, and a server with several replicas needs sticky routing.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from .policy import ConnectorError

logger = logging.getLogger(__name__)

WAIT_SECONDS = 40.0
MAX_RUNNING = 2
MAX_KEPT = 20


@dataclass
class Job:
    kind: str
    task: asyncio.Task[Any]
    #: Unguessable: knowing it is what lets a caller read the result.
    id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    started: float = field(default_factory=time.monotonic)

    @property
    def seconds(self) -> int:
        return int(time.monotonic() - self.started)

    def result(self) -> Any:
        """The outcome, or the error that ended it. Only for finished jobs."""
        if self.task.cancelled():
            raise ConnectorError("The job was stopped")
        error = self.task.exception()
        if error is None:
            return self.task.result()
        if isinstance(error, ConnectorError):
            raise ConnectorError(str(error))
        logger.error("connector: %s failed", self.kind, exc_info=error)
        raise ConnectorError(f"The job failed ({type(error).__name__}); see the server's log")


class JobStore:
    def __init__(self) -> None:
        self._jobs: OrderedDict[str, Job] = OrderedDict()

    def start(self, kind: str, work: Coroutine[Any, Any, Any]) -> Job:
        running = sum(not job.task.done() for job in self._jobs.values())
        if running >= MAX_RUNNING:
            work.close()
            raise ConnectorError(f"{running} jobs are already running; wait for one to finish")
        job = Job(kind, asyncio.create_task(work))
        self._jobs[job.id] = job
        for old in [i for i, j in self._jobs.items() if j.task.done()]:
            if len(self._jobs) <= MAX_KEPT:
                break
            del self._jobs[old]
        return job

    def get(self, job_id: str) -> Job:
        if job_id not in self._jobs:
            raise ConnectorError("Unknown job: it expired or the server restarted. Start it again")
        return self._jobs[job_id]

    @staticmethod
    async def wait(job: Job, seconds: float = WAIT_SECONDS) -> bool:
        """Wait a while; True once it has finished. Giving up does not stop it."""
        await asyncio.wait({job.task}, timeout=seconds)
        return job.task.done()
