"""
multi_agent/job_store.py
------------------------
Thread-safe in-memory store for MultiAgentJob objects.
Mirrors the pattern of api/job_store.py.
"""

from __future__ import annotations

import threading
from datetime import datetime

from multi_agent.schemas import MultiAgentJob, MultiJobStatus
from config import get_logger

logger = get_logger(__name__)


class MultiAgentJobStore:
    def __init__(self):
        self._store: dict[str, MultiAgentJob] = {}
        self._lock = threading.Lock()

    def create(self, job: MultiAgentJob) -> None:
        with self._lock:
            self._store[job.job_id] = job

    def update(self, job: MultiAgentJob) -> None:
        with self._lock:
            self._store[job.job_id] = job

    def get(self, job_id: str) -> MultiAgentJob | None:
        with self._lock:
            return self._store.get(job_id)

    def list_recent(self, n: int = 20) -> list[MultiAgentJob]:
        with self._lock:
            jobs = sorted(
                self._store.values(),
                key=lambda j: j.started_at,
                reverse=True,
            )
            return jobs[:n]


_store = MultiAgentJobStore()


def get_multi_job_store() -> MultiAgentJobStore:
    return _store
