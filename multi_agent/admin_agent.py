"""
multi_agent/admin_agent.py
--------------------------
Admin Agent — orchestrator at the centre of the star.

Responsibilities:
  1. Receive a Raw/ folder path (from the UI start button)
  2. Identify activity context from the folder path
  3. Find the right template .do file
  4. Trigger Editor → Reviewer loop (max 3 iterations)
  5. Compile report and send via Gmail

This is the single entry point called by the API.
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from config import get_logger, settings
from tools.file_parser import (
    PIPELINE_STAGE_MAP,
    KNOWN_COUNTRIES,
    COUNTRY_A_SITES,
    COUNTRY_B_SITES,
)
from multi_agent.schemas import (
    ActivityContext,
    MultiAgentJob,
    MultiJobStatus,
    ReviewVerdict,
    IterationRecord,
)
from multi_agent.template_selector import find_template
from multi_agent.editor_agent import create_initial_do_file, revise_do_file
from multi_agent.reviewer_wrapper import run_review_iteration
from multi_agent.report_builder import build_report, build_plain_text_report
from multi_agent.gmail_sender import send_report_email, build_email_subject

logger = get_logger(__name__)

MAX_ITERATIONS = 3


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run_admin_job(raw_folder_path: str, job_id: str | None = None) -> MultiAgentJob:
    """
    Full multi-agent pipeline. Called by the API in a background thread.

    Parameters
    ----------
    raw_folder_path : str
        Absolute path to a Raw/ folder containing CSV data to process.
    job_id : str, optional
        Pre-assigned job ID, or a new UUID is generated.

    Returns
    -------
    MultiAgentJob
        Fully populated job result.
    """
    job_id = job_id or str(uuid.uuid4())
    started_at = datetime.utcnow()
    logger.info("=== ADMIN JOB START | job_id=%s | path=%s ===", job_id, raw_folder_path)

    job = MultiAgentJob(
        job_id=job_id,
        status=MultiJobStatus.RUNNING,
        started_at=started_at,
    )

    try:
        # ------------------------------------------------------------------
        # Step 1: Identify activity context
        # ------------------------------------------------------------------
        activity = _identify_activity(raw_folder_path)
        job.activity = activity
        logger.info(
            "Activity identified: %s | %s | %s | %d CSVs",
            activity.activity_name,
            activity.country,
            activity.cycle_full,
            len(activity.csv_files),
        )

        if not activity.csv_files:
            raise ValueError(f"No CSV files found in Raw/ folder: {raw_folder_path}")

        # ------------------------------------------------------------------
        # Step 2: Find template
        # ------------------------------------------------------------------
        template_path = find_template(
            activity_name=activity.activity_name,
            template_root=settings.template_folder_path,
        )
        if not template_path:
            raise ValueError(
                f"No template found for activity '{activity.activity_name}' "
                f"in {settings.template_folder_path}"
            )
        activity.template_path = template_path
        activity.template_name = Path(template_path).name
        logger.info("Template selected: %s", activity.template_name)

        # ------------------------------------------------------------------
        # Step 3: Editor builds initial .do file
        # ------------------------------------------------------------------
        logger.info("Editor: building initial .do file from template")
        current_do_path = create_initial_do_file(activity)
        logger.info("Editor: initial .do file saved to %s", current_do_path)

        # ------------------------------------------------------------------
        # Step 4: Editor → Reviewer loop (max 3 iterations)
        # ------------------------------------------------------------------
        for iteration_num in range(1, MAX_ITERATIONS + 1):
            logger.info("--- Iteration %d/%d ---", iteration_num, MAX_ITERATIONS)

            # Reviewer runs
            iteration_record = run_review_iteration(
                do_file_path=current_do_path,
                iteration_number=iteration_num,
                max_iterations=MAX_ITERATIONS,
            )
            job.iterations.append(iteration_record)

            if iteration_record.verdict == ReviewVerdict.PASS_:
                logger.info("Reviewer: PASS on iteration %d — stopping early", iteration_num)
                break

            if iteration_record.verdict == ReviewVerdict.MAX_ITERATIONS:
                logger.info("Reviewer: MAX_ITERATIONS reached — stopping")
                break

            # NEEDS_REVISION — Editor rewrites
            logger.info(
                "Editor: revising .do file based on %d critical issues",
                iteration_record.critical_issues_count,
            )
            revised_path = revise_do_file(
                activity=activity,
                current_do_path=current_do_path,
                iteration_record=iteration_record,
                iteration_number=iteration_num + 1,
            )
            iteration_record.editor_actions_taken.append(
                f"Rewrote {iteration_record.critical_issues_count} critical issue(s) "
                f"→ saved as {Path(revised_path).name}"
            )
            current_do_path = revised_path

        # ------------------------------------------------------------------
        # Step 5: Finalise job state
        # ------------------------------------------------------------------
        last_iter = job.iterations[-1] if job.iterations else None
        job.final_verdict = last_iter.verdict if last_iter else None
        job.final_do_file_path = current_do_path
        job.completed_at = datetime.utcnow()
        job.status = MultiJobStatus.COMPLETE

        # ------------------------------------------------------------------
        # Step 6: Build report
        # ------------------------------------------------------------------
        logger.info("Admin: building completion report")
        html_report = build_report(job)
        plain_report = build_plain_text_report(job)
        job.report_text = plain_report

        # ------------------------------------------------------------------
        # Step 7: Send email
        # ------------------------------------------------------------------
        subject = build_email_subject(
            job_id=job_id,
            activity_name=activity.activity_name,
            verdict=job.final_verdict.value if job.final_verdict else "UNKNOWN",
        )
        sent = send_report_email(
            subject=subject,
            html_body=html_report,
            plain_body=plain_report,
        )
        job.email_sent = sent
        if not sent:
            job.email_error = "Email send failed — check logs for details"

        logger.info(
            "=== ADMIN JOB COMPLETE | job_id=%s | verdict=%s | iterations=%d | email=%s ===",
            job_id,
            job.final_verdict.value if job.final_verdict else "?",
            job.total_iterations,
            "sent" if sent else "FAILED",
        )

    except Exception as exc:
        logger.exception("Admin job failed | job_id=%s | error=%s", job_id, exc)
        job.status = MultiJobStatus.FAILED
        job.error = str(exc)
        job.completed_at = datetime.utcnow()

    return job


# ---------------------------------------------------------------------------
# Activity identification
# ---------------------------------------------------------------------------

def _identify_activity(raw_folder_path: str) -> ActivityContext:
    """
    Parse the Raw/ folder path into a structured ActivityContext.

    Expected path pattern (from shared-drive structure):
    .../[Country]/[FY Cycle]/Cycle Report Data/[Activity]/Raw/
    or
    .../[Country]/[FY Cycle]/[Activity]/Raw/
    """
    path = Path(raw_folder_path)
    parts = path.parts
    parts_lower = [p.lower() for p in parts]
    folder_str = str(path).lower()

    # --- Activity name: folder directly above Raw/ ---
    activity_name = "Unknown Activity"
    try:
        raw_idx = next(i for i, p in enumerate(parts_lower) if p == "raw")
        if raw_idx >= 1:
            activity_name = parts[raw_idx - 1]
    except StopIteration:
        # Raw/ not in path — use the deepest folder
        activity_name = parts[-1] if parts else "Unknown"

    # --- Country ---
    country = None
    for c in KNOWN_COUNTRIES:
        if c.lower() in folder_str:
            country = c
            break
    if not country:
        for seg in parts_lower:
            if any(s in seg for s in COUNTRY_A_SITES):
                country = "CountryA"
                break
            if any(s in seg for s in COUNTRY_B_SITES):
                country = "CountryB"
                break

    # --- Cycle: FY\d{2}C\d+ ---
    fiscal_year, cycle, cycle_full = None, None, None
    cycle_match = re.search(r"(FY\d{2})(C\d+)", str(path), re.IGNORECASE)
    if cycle_match:
        fiscal_year = cycle_match.group(1).upper()
        cycle = cycle_match.group(2).upper()
        cycle_full = fiscal_year + cycle

    # --- Pipeline stage ---
    pipeline_stage = None
    for key, stage in PIPELINE_STAGE_MAP.items():
        if key in folder_str:
            pipeline_stage = stage

    # --- Sibling folders ---
    activity_root = path.parent  # parent of Raw/
    def sib(name: str) -> str | None:
        p = activity_root / name
        return str(p) if p.exists() else str(p)  # return path even if doesn't exist yet

    # --- CSV files in Raw/ ---
    csv_files = sorted(
        str(f) for f in path.glob("*.csv")
    ) + sorted(
        str(f) for f in path.glob("*.CSV")
    )

    return ActivityContext(
        raw_folder_path=raw_folder_path,
        activity_name=activity_name,
        country=country,
        fiscal_year=fiscal_year,
        cycle=cycle,
        cycle_full=cycle_full,
        pipeline_stage=pipeline_stage,
        csv_files=list(dict.fromkeys(csv_files)),  # deduplicate, preserve order
        do_folder=sib("Do"),
        dta_folder=sib("Dta"),
        reports_folder=sib("Reports"),
        sf_updates_folder=sib("SF Updates"),
        clean_tw_folder=sib("Clean TW Dataset"),
    )
