"""
multi_agent/schemas.py
----------------------
Pydantic schemas for the multi-agent system.
Extends (does not replace) tools/schemas.py.

Three new agents:
  AdminAgent    — orchestrator, report builder, emailer
  EditorAgent   — do file constructor + iterative fixer
  ReviewerAgent — wrapper around existing pipeline.run_dqr_job
"""

from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class MultiJobStatus(str, Enum):
    PENDING   = "pending"
    RUNNING   = "running"
    COMPLETE  = "complete"
    FAILED    = "failed"


class ReviewVerdict(str, Enum):
    PASS_          = "PASS"          # 0 critical issues — stop early
    NEEDS_REVISION = "NEEDS_REVISION"  # critical issues remain
    MAX_ITERATIONS = "MAX_ITERATIONS"  # hit 3 iterations


# ---------------------------------------------------------------------------
# Activity identification
# ---------------------------------------------------------------------------

class ActivityContext(BaseModel):
    """Everything the Admin knows about a Raw/ folder drop."""
    raw_folder_path: str           # e.g. .../BO Registration/Raw
    activity_name: str             # e.g. "BO Registration"
    country: str | None = None     # CountryA / CountryB
    fiscal_year: str | None = None # FY25
    cycle: str | None = None       # C2
    cycle_full: str | None = None  # FY25C2
    pipeline_stage: str | None = None
    csv_files: list[str] = Field(default_factory=list)  # CSVs found in Raw/

    # Resolved paths to sibling folders
    do_folder: str | None = None
    dta_folder: str | None = None
    reports_folder: str | None = None
    sf_updates_folder: str | None = None
    clean_tw_folder: str | None = None

    # Template selected by Admin
    template_path: str | None = None
    template_name: str | None = None


# ---------------------------------------------------------------------------
# Per-iteration record
# ---------------------------------------------------------------------------

class IterationRecord(BaseModel):
    iteration: int                          # 1, 2, or 3
    do_file_path: str                       # path of the .do file reviewed
    critical_issues_count: int
    major_issues_count: int
    auto_fixed_count: int
    verdict: ReviewVerdict
    critical_issue_details: list[dict[str, Any]] = Field(default_factory=list)
    editor_actions_taken: list[str] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: datetime | None = None


# ---------------------------------------------------------------------------
# Full multi-agent job
# ---------------------------------------------------------------------------

class MultiAgentJob(BaseModel):
    """Complete state of one end-to-end multi-agent DQR job."""
    job_id: str
    status: MultiJobStatus = MultiJobStatus.PENDING

    activity: ActivityContext | None = None
    iterations: list[IterationRecord] = Field(default_factory=list)

    final_verdict: ReviewVerdict | None = None
    final_do_file_path: str | None = None
    report_text: str | None = None
    email_sent: bool = False
    email_error: str | None = None

    error: str | None = None
    started_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: datetime | None = None

    @property
    def total_iterations(self) -> int:
        return len(self.iterations)

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None


# ---------------------------------------------------------------------------
# API schemas
# ---------------------------------------------------------------------------

class StartMultiAgentRequest(BaseModel):
    """POST /multi/start — trigger a full multi-agent DQR run."""
    raw_folder_path: str = Field(
        ...,
        description="Full path to the Raw/ folder containing the CSV data to process"
    )


class StartMultiAgentResponse(BaseModel):
    job_id: str
    status: MultiJobStatus
    message: str


class MultiJobStatusResponse(BaseModel):
    job_id: str
    status: MultiJobStatus
    activity_name: str | None
    country: str | None
    cycle_full: str | None
    template_name: str | None
    total_iterations: int
    final_verdict: str | None
    email_sent: bool
    error: str | None
    started_at: datetime
    completed_at: datetime | None
    iterations: list[IterationRecord]
