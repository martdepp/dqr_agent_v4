"""
tools/schemas.py
----------------
All Pydantic data models shared across the system.
These are the "contracts" between every component.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"


class IssueSeverity(int, Enum):
    """
    1 = Trivial (auto-fix, no comment needed)
    2 = Minor   (auto-fix + brief inline comment)
    3 = Major   (inline DQR comment, author action required)
    4 = Critical (inline DQR comment + flagged in notification summary)
    """
    TRIVIAL = 1
    MINOR = 2
    MAJOR = 3
    CRITICAL = 4


class IssueCategory(str, Enum):
    DUPLICATE = "duplicate"
    INCOMPLETE_RECORD = "incomplete_record"
    MISSING_DATA = "missing_data"
    WRONG_ENTRY = "wrong_entry"
    MERGE_LOGIC = "merge_logic"
    PATH = "path"
    LABEL = "label"
    ASSERT_LOGIC = "assert_logic"
    VARIABLE_REFERENCE = "variable_reference"
    STRUCTURAL = "structural"
    BEST_PRACTICE = "best_practice"
    CONSUMPTION_AGGREGATE = "consumption_aggregate"
    SCORING = "scoring"


# ---------------------------------------------------------------------------
# File metadata (parsed from filename + folder path)
# ---------------------------------------------------------------------------

class DoFileMetadata(BaseModel):
    """Structured metadata extracted from filename and folder path."""
    raw_path: str = Field(..., description="Absolute path to the .do file")
    filename: str
    folder_path: str

    # Parsed from filename convention: FY[YY]C[N] [Programme] [Activity] [Type] [Initials]
    fiscal_year: str | None = None       # e.g. "FY25"
    cycle: str | None = None             # e.g. "C2"
    cycle_full: str | None = None        # e.g. "FY25C2"
    programme: str | None = None         # e.g. "GRAD"
    activity: str | None = None          # e.g. "Baseline Household"
    file_type: str | None = None         # e.g. "DQR", "Stats", "Merge"
    analyst_initials: str | None = None  # e.g. "IA"

    # Inferred from folder path
    country: str | None = None           # "CountryA" or "CountryB"
    pipeline_stage: str | None = None    # e.g. "Entry_Exit", "Targeting"
    sub_activity: str | None = None      # e.g. "Household Entry"

    detected_at: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# A single DQR issue
# ---------------------------------------------------------------------------

class DQRIssue(BaseModel):
    """One issue found by the review engine."""
    issue_id: str                          # e.g. "MERGE_001"
    category: IssueCategory
    severity: IssueSeverity
    line_number: int | None = None
    line_numbers: list[int] = Field(default_factory=list)  # for multi-line issues
    description: str                       # human-readable explanation
    original_code: str | None = None       # the exact code that is problematic
    suggested_fix: str | None = None       # the corrected code (for auto-fixes)
    auto_fixed: bool = False               # True if the agent already applied the fix
    dqr_comment: str | None = None         # text inserted as /* DQR ... */ if not auto-fixed
    requires_author_action: bool = False


# ---------------------------------------------------------------------------
# Intent analysis result
# ---------------------------------------------------------------------------

class IntentAnalysis(BaseModel):
    """What the Intent Analyser determined about the do file."""
    pipeline_stage: str
    activity_description: str
    data_inputs: list[str] = Field(default_factory=list)    # dataset paths read
    data_outputs: list[str] = Field(default_factory=list)   # dataset paths written
    key_operations: list[str] = Field(default_factory=list) # e.g. ["dedup", "reshape", "merge", "winsorise"]
    expected_dqr_checks: list[str] = Field(default_factory=list)  # what a correct file should do
    survey_sections: list[str] = Field(default_factory=list)  # e.g. ["savings", "assets", "food_beverage"]
    analyst_notes: str | None = None       # anything unusual the LLM flagged about intent


# ---------------------------------------------------------------------------
# Full DQR result for one file
# ---------------------------------------------------------------------------

class DQRResult(BaseModel):
    """Complete result of reviewing one .do file."""
    job_id: str
    metadata: DoFileMetadata
    intent: IntentAnalysis | None = None

    issues: list[DQRIssue] = Field(default_factory=list)

    auto_fixed_count: int = 0
    author_action_count: int = 0

    backup_path: str | None = None         # path to .do.bak created before edits
    output_written: bool = False           # True if the modified .do file was saved

    started_at: datetime | None = None
    completed_at: datetime | None = None

    error: str | None = None              # set if the job failed

    @property
    def critical_issues(self) -> list[DQRIssue]:
        return [i for i in self.issues if i.severity == IssueSeverity.CRITICAL]

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None


# ---------------------------------------------------------------------------
# Job store entry (thread-safe state tracked by the API)
# ---------------------------------------------------------------------------

class JobEntry(BaseModel):
    job_id: str
    status: JobStatus = JobStatus.PENDING
    file_path: str
    result: DQRResult | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    error: str | None = None

    class Config:
        use_enum_values = False


# ---------------------------------------------------------------------------
# API request / response schemas
# ---------------------------------------------------------------------------

class ReviewRequest(BaseModel):
    """POST /review — manually trigger a review of a specific file."""
    file_path: str = Field(..., description="Absolute path to the .do file to review")


class ReviewResponse(BaseModel):
    job_id: str
    status: JobStatus
    message: str


class JobStatusResponse(BaseModel):
    job_id: str
    status: JobStatus
    file_path: str
    created_at: datetime
    updated_at: datetime
    result: DQRResult | None = None
    error: str | None = None


class NotificationPayload(BaseModel):
    """Structured data sent to the notification system."""
    job_id: str
    file_path: str
    filename: str
    cycle: str | None
    activity: str | None
    auto_fixed_count: int
    author_action_count: int
    critical_issues: list[dict[str, Any]] = Field(default_factory=list)
    duration_seconds: float | None
    status: str
