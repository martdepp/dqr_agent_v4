"""
multi_agent/reviewer_wrapper.py
--------------------------------
Reviewer Agent wrapper for the multi-agent system.

Wraps the existing agent/pipeline.run_dqr_job() and translates its
DQRResult into the structured IterationRecord + ReviewVerdict
that the orchestrator understands.

Verdict logic:
  PASS           → 0 critical issues remaining
  NEEDS_REVISION → 1+ critical issues remaining AND iteration < 3
  MAX_ITERATIONS → iteration == 3 (stop regardless)
"""

from __future__ import annotations

from datetime import datetime

from agent.pipeline import run_dqr_job
from rag.knowledge_base import get_knowledge_base
from tools.schemas import IssueSeverity
from multi_agent.schemas import IterationRecord, ReviewVerdict
from config import get_logger

logger = get_logger(__name__)


def run_review_iteration(
    do_file_path: str,
    iteration_number: int,
    max_iterations: int = 3,
) -> IterationRecord:
    """
    Run one review iteration on a .do file.

    Parameters
    ----------
    do_file_path : str
        Path to the .do file to review.
    iteration_number : int
        Current iteration (1, 2, or 3).
    max_iterations : int
        Maximum allowed iterations (default 3).

    Returns
    -------
    IterationRecord
        Fully populated record including verdict.
    """
    logger.info(
        "Reviewer: iteration %d/%d for %s",
        iteration_number, max_iterations, do_file_path
    )

    started_at = datetime.utcnow()
    result = run_dqr_job(do_file_path)

    # Count by severity
    critical_issues = [
        i for i in result.issues
        if i.severity == IssueSeverity.CRITICAL and not i.auto_fixed
    ]
    major_issues = [
        i for i in result.issues
        if i.severity == IssueSeverity.MAJOR and not i.auto_fixed
    ]

    critical_count = len(critical_issues)

    # Determine verdict
    if critical_count == 0:
        verdict = ReviewVerdict.PASS_
    elif iteration_number >= max_iterations:
        verdict = ReviewVerdict.MAX_ITERATIONS
    else:
        verdict = ReviewVerdict.NEEDS_REVISION

    # Serialise critical issue details for report and editor
    critical_details = [
        {
            "issue_id": iss.issue_id,
            "category": iss.category.value,
            "severity": iss.severity.value,
            "line_number": iss.line_number,
            "description": iss.description,
            "original_code": iss.original_code,
            "suggested_fix": iss.suggested_fix,
        }
        for iss in critical_issues
    ]

    record = IterationRecord(
        iteration=iteration_number,
        do_file_path=do_file_path,
        critical_issues_count=critical_count,
        major_issues_count=len(major_issues),
        auto_fixed_count=result.auto_fixed_count,
        verdict=verdict,
        critical_issue_details=critical_details,
        started_at=started_at,
        completed_at=datetime.utcnow(),
    )

    # If this is a PASS with 0 critical issues, add as a good example
    if verdict == ReviewVerdict.PASS_ and critical_count == 0:
        try:
            kb = get_knowledge_base()
            activity = result.metadata.activity or "Unknown"
            cycle = result.metadata.cycle_full or "Unknown"
            kb.add_good_example(do_file_path, activity=activity, cycle=cycle)
        except Exception as exc:
            logger.debug("Could not add good example to KB: %s", exc)

    logger.info(
        "Reviewer iteration %d complete: verdict=%s critical=%d major=%d auto_fixed=%d",
        iteration_number, verdict.value, critical_count,
        len(major_issues), result.auto_fixed_count,
    )
    return record
