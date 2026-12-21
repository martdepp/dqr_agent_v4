"""
agent/pipeline.py
-----------------
Pipeline Orchestrator

Ties all five components together into a single run_dqr_job() function.
Called by the async job runner in the API layer.

Pipeline order:
  1. Parse file metadata        (file_parser)
  2. Read file content
  3. Analyse intent             (intent_analyser)
  4. Run DQR review graph       (review_engine)
  5. Apply corrections          (correction_writer)
  6. Build DQRResult
  7. Send notifications         (notifier)
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from config import get_logger
from tools.schemas import DQRResult, JobStatus
from tools.file_parser import parse_do_file_path
from agent.intent_analyser import analyse_intent
from agent.review_engine import run_review
from agent.correction_writer import apply_corrections
from agent.notifier import notify

logger = get_logger(__name__)


def run_dqr_job(file_path: str, job_id: str | None = None) -> DQRResult:
    """
    Run the full DQR pipeline for one .do file.

    Parameters
    ----------
    file_path : str
        Absolute path to the .do file.
    job_id : str, optional
        If provided, use this job ID; otherwise generate a new UUID.

    Returns
    -------
    DQRResult
        Fully populated result object.
    """
    job_id = job_id or str(uuid.uuid4())
    started_at = datetime.utcnow()
    logger.info("=== DQR JOB START | job_id=%s | file=%s ===", job_id, file_path)

    # Minimal result scaffold in case we fail early
    path = Path(file_path)
    metadata = None
    result = None

    try:
        # ------------------------------------------------------------------
        # Step 1: Parse metadata from filename + folder path
        # ------------------------------------------------------------------
        metadata = parse_do_file_path(file_path)

        # ------------------------------------------------------------------
        # Step 2: Read file content
        # ------------------------------------------------------------------
        do_file_content = path.read_text(encoding="utf-8", errors="replace")
        logger.info("Read %d lines from %s", do_file_content.count("\n") + 1, path.name)

        # ------------------------------------------------------------------
        # Step 3: Analyse intent
        # ------------------------------------------------------------------
        intent = analyse_intent(do_file_content, metadata)

        # ------------------------------------------------------------------
        # Step 4: Run DQR review (LangGraph)
        # ------------------------------------------------------------------
        issues = run_review(do_file_content, metadata, intent)
        logger.info("Review complete: %d issues found", len(issues))

        # ------------------------------------------------------------------
        # Step 5: Apply corrections (auto-fix + DQR comments)
        # ------------------------------------------------------------------
        updated_issues, backup_path = apply_corrections(file_path, issues)

        auto_fixed_count = sum(1 for i in updated_issues if i.auto_fixed)
        author_action_count = sum(1 for i in updated_issues if i.requires_author_action and not i.auto_fixed)

        # ------------------------------------------------------------------
        # Step 6: Build final result
        # ------------------------------------------------------------------
        result = DQRResult(
            job_id=job_id,
            metadata=metadata,
            intent=intent,
            issues=updated_issues,
            auto_fixed_count=auto_fixed_count,
            author_action_count=author_action_count,
            backup_path=backup_path,
            output_written=True,
            started_at=started_at,
            completed_at=datetime.utcnow(),
        )

        # ------------------------------------------------------------------
        # Step 7: Notify
        # ------------------------------------------------------------------
        notify(result)

        logger.info(
            "=== DQR JOB COMPLETE | job_id=%s | fixed=%d | comments=%d | %.1fs ===",
            job_id,
            auto_fixed_count,
            author_action_count,
            result.duration_seconds or 0,
        )
        return result

    except Exception as exc:
        logger.exception("DQR job failed | job_id=%s | error=%s", job_id, exc)

        # Build a failed result so the API can report it
        if metadata is None:
            # Couldn't even parse metadata — build minimal metadata
            from tools.schemas import DoFileMetadata
            metadata = DoFileMetadata(
                raw_path=file_path,
                filename=path.name,
                folder_path=str(path.parent),
            )

        failed_result = DQRResult(
            job_id=job_id,
            metadata=metadata,
            issues=[],
            started_at=started_at,
            completed_at=datetime.utcnow(),
            error=str(exc),
        )
        return failed_result
