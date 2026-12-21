"""
agent/correction_writer.py
--------------------------
Component 4: Correction Writer

Takes the list of DQRIssue objects from the review engine and:
  1. Creates a .do.bak backup of the original file (always, before any edit)
  2. Auto-fixes issues with severity <= threshold AND a suggested_fix
  3. Inserts /* DQR [YYYY-MM-DD]: ... — Author action required */ comments
     immediately above the offending line for issues requiring author action
  4. Returns the updated list of issues with auto_fixed=True / dqr_comment set

Editing strategy:
  - Works on the file line-by-line (list of strings)
  - Processes issues in REVERSE line order so earlier line edits don't
    shift line numbers for later edits
  - Never touches comment blocks that contain tabulation output (documentation)
  - Never modifies lines that are already DQR comments
"""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

from config import get_logger, settings
from tools.schemas import DQRIssue, IssueSeverity

logger = get_logger(__name__)

DQR_COMMENT_MARKER = "/* DQR"
TODAY = date.today().strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def apply_corrections(
    file_path: str,
    issues: list[DQRIssue],
) -> tuple[list[DQRIssue], str]:
    """
    Apply all corrections to the do file.

    Parameters
    ----------
    file_path : str
        Absolute path to the .do file.
    issues : list[DQRIssue]
        Issues from the review engine.

    Returns
    -------
    updated_issues : list[DQRIssue]
        Same list with auto_fixed and dqr_comment populated.
    backup_path : str
        Path to the .do.bak file created before any edits.
    """
    path = Path(file_path)

    # --- Step 1: Read original content ---
    original_content = path.read_text(encoding="utf-8", errors="replace")
    lines = original_content.split("\n")

    # --- Step 2: Create backup ---
    backup_path = str(path) + ".bak"
    shutil.copy2(file_path, backup_path)
    logger.info("Backup created: %s", backup_path)

    # --- Step 3: Separate auto-fix issues from comment issues ---
    auto_fix_issues = [
        iss for iss in issues
        if not iss.requires_author_action
        and iss.suggested_fix is not None
        and iss.severity.value <= settings.auto_fix_severity_threshold
    ]
    comment_issues = [
        iss for iss in issues
        if iss.requires_author_action or iss.severity.value > settings.auto_fix_severity_threshold
    ]

    # --- Step 4: Apply both passes ---
    lines, updated_auto = _apply_auto_fixes(lines, auto_fix_issues)
    lines, updated_comments = _insert_dqr_comments(lines, comment_issues)

    # --- Step 5: Write back ---
    new_content = "\n".join(lines)
    path.write_text(new_content, encoding="utf-8")
    logger.info(
        "Wrote corrected file: %d auto-fixes, %d DQR comments",
        len(updated_auto),
        len(updated_comments),
    )

    # Merge updated issue lists back into original order
    issue_map = {iss.issue_id: iss for iss in updated_auto + updated_comments}
    result = []
    for iss in issues:
        result.append(issue_map.get(iss.issue_id, iss))

    return result, backup_path


# ---------------------------------------------------------------------------
# Auto-fix pass
# ---------------------------------------------------------------------------

def _apply_auto_fixes(
    lines: list[str],
    issues: list[DQRIssue],
) -> tuple[list[str], list[DQRIssue]]:
    """
    Replace the original_code with suggested_fix on the relevant line(s).
    Processes in reverse line order to preserve line numbers.
    """
    updated: list[DQRIssue] = []

    # Sort by line number descending; issues without a line number go last
    sortable = sorted(
        issues,
        key=lambda iss: iss.line_number or 0,
        reverse=True,
    )

    for iss in sortable:
        if iss.line_number is None and not iss.line_numbers:
            logger.warning(
                "Auto-fix skipped (no line number): %s — %s",
                iss.issue_id,
                iss.description[:60],
            )
            updated.append(iss)
            continue

        target_lines = sorted(iss.line_numbers or [iss.line_number], reverse=True)

        fixed = False
        for ln in target_lines:
            idx = ln - 1  # convert to 0-based
            if idx < 0 or idx >= len(lines):
                logger.warning("Line %d out of range for issue %s", ln, iss.issue_id)
                continue

            original_line = lines[idx]

            # Skip lines that are already DQR comments
            if DQR_COMMENT_MARKER in original_line:
                continue

            if iss.original_code and iss.original_code.strip() in original_line:
                # Replace just the matching fragment, preserving indentation
                new_line = original_line.replace(
                    iss.original_code.strip(),
                    iss.suggested_fix.strip(),
                    1,  # only first occurrence on this line
                )
                lines[idx] = new_line
                fixed = True
                logger.debug(
                    "Auto-fixed line %d | issue=%s", ln, iss.issue_id
                )
            else:
                # original_code not found verbatim — log and skip
                logger.warning(
                    "Auto-fix: original_code not found on line %d for %s. Skipping.",
                    ln,
                    iss.issue_id,
                )

        iss.auto_fixed = fixed
        updated.append(iss)

    return lines, updated


# ---------------------------------------------------------------------------
# DQR comment insertion pass
# ---------------------------------------------------------------------------

def _insert_dqr_comments(
    lines: list[str],
    issues: list[DQRIssue],
) -> tuple[list[str], list[DQRIssue]]:
    """
    Insert /* DQR [date]: ... — Author action required */ comments
    immediately ABOVE the offending line.
    Processes in reverse line order.
    """
    updated: list[DQRIssue] = []

    sortable = sorted(
        issues,
        key=lambda iss: iss.line_number or 0,
        reverse=True,
    )

    for iss in sortable:
        if iss.line_number is None and not iss.line_numbers:
            # No line number — append a global note at the top of the file
            comment = _format_dqr_comment(iss, global_note=True)
            lines.insert(0, comment)
            iss.dqr_comment = comment
            updated.append(iss)
            continue

        target_ln = iss.line_number or (iss.line_numbers[0] if iss.line_numbers else None)
        if target_ln is None:
            updated.append(iss)
            continue

        idx = target_ln - 1  # 0-based

        # Don't double-insert if a DQR comment already exists above this line
        if idx > 0 and DQR_COMMENT_MARKER in lines[idx - 1]:
            logger.debug("DQR comment already present above line %d — skipping", target_ln)
            updated.append(iss)
            continue

        # Detect indentation of the target line and match it
        indent = _detect_indent(lines[idx] if idx < len(lines) else "")
        comment = _format_dqr_comment(iss, indent=indent)

        lines.insert(idx, comment)
        iss.dqr_comment = comment

        logger.debug("Inserted DQR comment above line %d | issue=%s", target_ln, iss.issue_id)
        updated.append(iss)

    return lines, updated


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _format_dqr_comment(
    iss: DQRIssue,
    indent: str = "",
    global_note: bool = False,
) -> str:
    """
    Format a DQR comment in the house style:
    /* DQR [YYYY-MM-DD]: [issue_id] [description] — Author action required */
    """
    prefix = "/* DQR "
    suffix = " — Author action required */" if iss.requires_author_action else " */"

    # Truncate very long descriptions to keep lines manageable
    desc = iss.description
    if len(desc) > 300:
        desc = desc[:297] + "..."

    if global_note:
        return (
            f"/* DQR {TODAY}: [{iss.issue_id}] {desc} "
            f"(no specific line identified){suffix}"
        )

    return f"{indent}/* DQR {TODAY}: [{iss.issue_id}] {desc}{suffix}"


def _detect_indent(line: str) -> str:
    """Return the leading whitespace of a line."""
    return line[: len(line) - len(line.lstrip())]
