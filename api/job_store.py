"""
api/job_store.py
----------------
Thread-safe in-memory job store.

The file watcher and API run in different threads. This store is the
shared state between them — protected by a threading.Lock so there are
no race conditions on reads/writes.

Jobs are stored by UUID. The API polls this store for status.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime

from tools.schemas import JobEntry, JobStatus, DQRResult
from config import get_logger

logger = get_logger(__name__)


class JobStore:
    def __init__(self):
        self._store: dict[str, JobEntry] = {}
        self._lock = threading.Lock()

    def create_job(self, file_path: str) -> str:
        """Create a new PENDING job and return its ID."""
        job_id = str(uuid.uuid4())
        entry = JobEntry(
            job_id=job_id,
            status=JobStatus.PENDING,
            file_path=file_path,
        )
        with self._lock:
            self._store[job_id] = entry
        logger.info("Job created: %s for %s", job_id, file_path)
        return job_id

    def set_running(self, job_id: str) -> None:
        with self._lock:
            if job_id in self._store:
                self._store[job_id].status = JobStatus.RUNNING
                self._store[job_id].updated_at = datetime.utcnow()

    def set_complete(self, job_id: str, result: DQRResult) -> None:
        with self._lock:
            if job_id in self._store:
                self._store[job_id].status = JobStatus.COMPLETE
                self._store[job_id].result = result
                self._store[job_id].updated_at = datetime.utcnow()

    def set_failed(self, job_id: str, error: str) -> None:
        with self._lock:
            if job_id in self._store:
                self._store[job_id].status = JobStatus.FAILED
                self._store[job_id].error = error
                self._store[job_id].updated_at = datetime.utcnow()

    def get(self, job_id: str) -> JobEntry | None:
        with self._lock:
            return self._store.get(job_id)

    def list_all(self) -> list[JobEntry]:
        with self._lock:
            return list(self._store.values())

    def list_recent(self, n: int = 20) -> list[JobEntry]:
        with self._lock:
            jobs = sorted(
                self._store.values(),
                key=lambda j: j.created_at,
                reverse=True,
            )
            return jobs[:n]


# Singleton
_job_store = JobStore()


def get_job_store() -> JobStore:
    return _job_store
