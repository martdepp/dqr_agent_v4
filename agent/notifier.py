"""
agent/notifier.py
-----------------
Component 5: Notification System

Generates a human-readable summary when a DQR job completes.

Currently supports:
  - Console log output (always on)
  - Writing a .dqr_summary.txt file next to the reviewed .do file
  - Extensible: add Slack/email/Teams by implementing _send_* methods

Summary contains:
  - File reviewed, cycle, activity, country, analyst
  - N issues auto-fixed (list)
  - M issues require author action (list with line numbers)
  - Critical issues highlighted
  - Duration
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from config import get_logger
from tools.schemas import DQRResult, IssueSeverity, NotificationPayload

logger = get_logger(__name__)

SEPARATOR = "=" * 72


def notify(result: DQRResult) -> None:
    """
    Send all configured notifications for a completed DQR job.
    Called by the pipeline orchestrator when a job finishes.
    """
    payload = _build_payload(result)
    summary_text = _format_summary(result, payload)

    # Always log to console
    _log_summary(summary_text)

    # Write summary file next to the .do file
    _write_summary_file(result, summary_text)


# ---------------------------------------------------------------------------
# Payload builder
# ---------------------------------------------------------------------------

def _build_payload(result: DQRResult) -> NotificationPayload:
    critical = [
        {
            "issue_id": iss.issue_id,
            "category": iss.category.value,
            "line_number": iss.line_number,
            "description": iss.description,
        }
        for iss in result.critical_issues
    ]
    return NotificationPayload(
        job_id=result.job_id,
        file_path=result.metadata.raw_path,
        filename=result.metadata.filename,
        cycle=result.metadata.cycle_full,
        activity=result.metadata.activity,
        auto_fixed_count=result.auto_fixed_count,
        author_action_count=result.author_action_count,
        critical_issues=critical,
        duration_seconds=result.duration_seconds,
        status="complete" if not result.error else "failed",
    )


# ---------------------------------------------------------------------------
# Summary formatter
# ---------------------------------------------------------------------------

def _format_summary(result: DQRResult, payload: NotificationPayload) -> str:
    meta = result.metadata
    lines: list[str] = []

    lines.append(SEPARATOR)
    lines.append("  DQR AGENT REVIEW COMPLETE")
    lines.append(SEPARATOR)
    lines.append(f"  File     : {meta.filename}")
    lines.append(f"  Cycle    : {meta.cycle_full or 'Unknown'}")
    lines.append(f"  Activity : {meta.activity or 'Unknown'}")
    lines.append(f"  Country  : {meta.country or 'Unknown'}")
    lines.append(f"  Analyst  : {meta.analyst_initials or 'Unknown'}")
    lines.append(f"  Reviewed : {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")
    if result.duration_seconds:
        lines.append(f"  Duration : {result.duration_seconds:.1f}s")
    lines.append(f"  Backup   : {result.backup_path or 'None'}")
    lines.append("")

    # Counts
    total = len(result.issues)
    lines.append(f"  ISSUES FOUND      : {total}")
    lines.append(f"  Auto-fixed        : {result.auto_fixed_count}  (applied directly to file)")
    lines.append(f"  Author action req : {result.author_action_count}  (DQR comments inserted)")
    lines.append(f"  Critical          : {len(result.critical_issues)}")
    lines.append("")

    # Critical issues block
    if result.critical_issues:
        lines.append(SEPARATOR)
        lines.append("  ⚠  CRITICAL ISSUES — REVIEW BEFORE USING ANY OUTPUT DATA")
        lines.append(SEPARATOR)
        for iss in result.critical_issues:
            ln = f"line {iss.line_number}" if iss.line_number else "no specific line"
            lines.append(f"  [{iss.issue_id}] ({ln})")
            lines.append(f"    {iss.description}")
            lines.append("")

    # Auto-fixed issues
    auto_fixed = [i for i in result.issues if i.auto_fixed]
    if auto_fixed:
        lines.append(SEPARATOR)
        lines.append("  AUTO-FIXED ISSUES (no action needed)")
        lines.append(SEPARATOR)
        for iss in auto_fixed:
            ln = f"line {iss.line_number}" if iss.line_number else "n/a"
            lines.append(f"  [{iss.issue_id}] ({iss.category.value}, {ln}): {iss.description[:80]}")
        lines.append("")

    # Author action required
    author_issues = [i for i in result.issues if i.requires_author_action and not i.auto_fixed]
    if author_issues:
        lines.append(SEPARATOR)
        lines.append("  AUTHOR ACTION REQUIRED (DQR comments inserted in file)")
        lines.append(SEPARATOR)
        for iss in sorted(author_issues, key=lambda x: x.line_number or 9999):
            ln = f"line {iss.line_number}" if iss.line_number else "n/a"
            sev_label = {1: "TRIVIAL", 2: "MINOR", 3: "MAJOR", 4: "CRITICAL"}.get(
                iss.severity.value, "?"
            )
            lines.append(f"  [{iss.issue_id}] {sev_label} ({iss.category.value}, {ln})")
            lines.append(f"    {iss.description[:120]}")
            if iss.original_code:
                snippet = iss.original_code.strip()[:80]
                lines.append(f"    Code: {snippet}")
            lines.append("")

    if result.error:
        lines.append(SEPARATOR)
        lines.append(f"  ERROR DURING PROCESSING: {result.error}")
        lines.append("")

    lines.append(SEPARATOR)
    lines.append("  Review complete. Check the .do file for inserted DQR comments.")
    lines.append(SEPARATOR)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Output channels
# ---------------------------------------------------------------------------

def _log_summary(summary: str) -> None:
    logger.info("\n%s", summary)


def _write_summary_file(result: DQRResult, summary: str) -> None:
    """
    Write summary as a .dqr_summary.txt file in the same folder as the .do file.
    E.g. FY25C2_GRAD_Baseline_Household_DQR.do →
         FY25C2_GRAD_Baseline_Household_DQR.dqr_summary.txt
    """
    try:
        do_path = Path(result.metadata.raw_path)
        summary_path = do_path.with_suffix(".dqr_summary.txt")
        summary_path.write_text(summary, encoding="utf-8")
        logger.info("Summary written: %s", summary_path)
    except Exception as exc:
        logger.warning("Could not write summary file: %s", exc)
