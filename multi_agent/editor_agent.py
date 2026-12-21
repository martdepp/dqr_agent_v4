"""
multi_agent/editor_agent.py
---------------------------
Editor Agent

Given:
  - An ActivityContext (paths, CSV files, activity metadata)
  - A template .do file
  - Optionally: feedback from a previous Reviewer iteration

The Editor:
  1. Reads the template .do file
  2. Reads all CSV headers from the Raw/ folder to understand actual variable names
  3. Asks Claude to produce a complete, runnable .do file by:
       - Adapting the template to the actual file paths and variable names
       - Adding cleaning logic for variables not in the template
       - Using Raw/, Dta/, Reports/, SF Updates/ correctly
  4. Saves the .do file to the Do/ folder
  5. On subsequent iterations: rewrites only the flagged sections based on
     Reviewer feedback

The Editor does NOT run Stata — it produces a .do file that a human or
the Reviewer will assess.
"""

from __future__ import annotations

import csv
import os
from datetime import date
from pathlib import Path

from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage

from config import get_logger, settings, get_model
from multi_agent.schemas import ActivityContext, IterationRecord, ReviewVerdict

logger = get_logger(__name__)

TODAY = date.today().strftime("%Y-%m-%d")
MAX_CSV_ROWS_FOR_PREVIEW = 3
MAX_CSV_COLS = 80  # cap columns shown to LLM to avoid token overflow


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

EDITOR_SYSTEM_PROMPT = """You are a senior Stata programmer and data analyst specialising in 
poverty graduation programme data for a poverty graduation programme.

You write complete, production-quality Stata .do files that:
- Follow the exact folder structure: Raw/ Dta/ Reports/ SF Updates/ (Clean TW Dataset/ if applicable)
- Use globals set from c(username) for all paths — never hardcode absolute paths
- Import CSVs with: import delimited using "$path/filename.csv", varnames(2) clear
- Always run: duplicates report [key] before any duplicates drop
- Always assert _merge==3 after merges before dropping _merge
- Label every variable created with gen/egen
- Use capture ssc install [pkg] for package installation
- Add /* DQR [date]: */ comments to explain non-obvious cleaning decisions

When adapting a template:
- Keep the template's overall structure and logic intact
- Replace placeholder paths with real globals built from c(username)
- Replace placeholder variable names with the actual variable names from the CSV headers
- Add cleaning sections for variables present in the data but not covered by the template
- Never remove existing checks from the template — only add to them

When acting on reviewer feedback:
- Rewrite ONLY the flagged sections
- Preserve all other sections exactly
- Add a /* DQR [date]: REVISED — [brief reason] */ comment above each revised section

Respond ONLY with the complete Stata .do file content. No explanation, no markdown fences.
Start directly with the Stata code (first line should be * or clear or set).
"""


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------

def create_initial_do_file(activity: ActivityContext) -> str:
    """
    Build the first version of the .do file using a two-pass approach.

    Pass 1: Faithfully adapt the template structure to the actual data —
            correct paths, globals, variable names, cycle references.
    Pass 2: Scan CSV headers for variables not covered by Pass 1 output
            and add cleaning blocks for them.

    Returns the path to the saved .do file.
    """
    template_content = Path(activity.template_path).read_text(
        encoding="utf-8", errors="replace"
    )
    csv_preview = _build_csv_preview(activity)
    folder_globals = _build_folder_globals(activity)

    # ── Pass 1: Template adaptation ───────────────────────────────────────
    pass1_prompt = f"""
## Task — Pass 1: Template Adaptation
Adapt this template .do file to the specific data and cycle below.
Keep the template structure EXACTLY intact — same section order, same checks,
same logic. Only change: paths/globals, variable names, cycle references, filenames.

## Activity Context
- Activity: {activity.activity_name}
- Country: {activity.country}
- Cycle: {activity.cycle_full}
- Pipeline stage: {activity.pipeline_stage}

## Folder Globals to use
{folder_globals}

## CSV Files in Raw/ folder
{chr(10).join(activity.csv_files)}

## CSV Headers and Sample Data
{csv_preview}

## Template .do File
```stata
{template_content}
```

Produce the complete Pass 1 adapted .do file now. No extra sections yet — faithful adaptation only.
"""
    pass1_content = _call_llm(pass1_prompt)
    logger.info("Editor Pass 1 complete (%d lines)", pass1_content.count("\n"))

    # ── Pass 2: Gap filling ───────────────────────────────────────────────
    uncovered = _find_uncovered_variables(activity, pass1_content)

    if uncovered:
        logger.info("Editor Pass 2: adding cleaning blocks for %d uncovered variables", len(uncovered))
        pass2_prompt = f"""
## Task — Pass 2: Gap Filling
The .do file below was adapted from a template.
The following variables exist in the raw data but are NOT yet cleaned or validated in the do file:

Uncovered variables: {', '.join(uncovered[:50])}

Add cleaning blocks for these variables:
- A tabulation or summary check
- A label variable command
- Handling of missing/sentinel values (99, 999, -9, 0 where inappropriate)
- A value label if the variable is categorical
- Insert these blocks in the appropriate section of the existing do file

## Existing .do File (Pass 1 output)
```stata
{pass1_content}
```

Return the complete updated .do file with the new cleaning blocks added.
All original sections must remain unchanged.
"""
        final_content = _call_llm(pass2_prompt)
        logger.info("Editor Pass 2 complete (%d lines)", final_content.count("\n"))
    else:
        logger.info("Editor Pass 2: no uncovered variables — Pass 1 output is final")
        final_content = pass1_content

    return _save_do_file(final_content, activity, iteration=1)


def _find_uncovered_variables(activity: ActivityContext, do_content: str) -> list[str]:
    """
    Return a list of CSV column names that are NOT mentioned anywhere
    in the current do file content. These are candidates for Pass 2.
    """
    import csv as csv_mod
    do_lower = do_content.lower()
    uncovered = []

    for csv_path in activity.csv_files[:3]:  # check first 3 CSVs
        try:
            with open(csv_path, encoding="utf-8", errors="replace", newline="") as f:
                reader = csv_mod.reader(f)
                headers = next(reader, [])
            for col in headers:
                col_clean = col.strip().lower()
                # Skip metadata columns and already-covered ones
                if col_clean and len(col_clean) > 2 and col_clean not in do_lower:
                    uncovered.append(col.strip())
        except Exception:
            continue

    # Deduplicate preserving order, cap at 60
    seen = set()
    result = []
    for v in uncovered:
        if v.lower() not in seen:
            seen.add(v.lower())
            result.append(v)
        if len(result) >= 60:
            break
    return result


def revise_do_file(
    activity: ActivityContext,
    current_do_path: str,
    iteration_record: IterationRecord,
    iteration_number: int,
) -> str:
    """
    Revise the .do file based on Reviewer feedback.
    Returns the path to the revised .do file.
    """
    current_content = Path(current_do_path).read_text(encoding="utf-8", errors="replace")

    # Format the critical issues as a clear instruction list
    issues_text = _format_issues_for_editor(iteration_record)

    prompt = f"""
## Task
Revise the Stata .do file below to fix the issues identified by the DQR Reviewer.
This is revision {iteration_number} of maximum 3.

## Activity Context
- Activity: {activity.activity_name}
- Country: {activity.country}  
- Cycle: {activity.cycle_full}

## Issues to Fix (from DQR Reviewer)
{issues_text}

## Current .do File
```stata
{current_content}
```

Rules:
- Fix ALL listed issues
- Do not break anything else
- Add /* DQR {TODAY}: REVISED — [reason] */ above each changed section
- Return the complete revised .do file

Produce the complete revised .do file now.
"""
    do_content = _call_llm(prompt)
    return _save_do_file(do_content, activity, iteration=iteration_number)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _call_llm(prompt: str) -> str:
    llm = ChatOpenAI(
        model=get_model(settings),
        openai_api_key=settings.openai_api_key,
        base_url=settings.openai_api_base or None,
        temperature=0,
        max_tokens=8192,
    )
    response = llm.invoke([
        SystemMessage(content=EDITOR_SYSTEM_PROMPT),
        HumanMessage(content=prompt),
    ])
    content = response.content.strip()

    # Strip any accidental markdown fences
    if content.startswith("```"):
        lines = content.split("\n")
        content = "\n".join(
            l for l in lines
            if not l.strip().startswith("```")
        ).strip()
    return content


def _save_do_file(content: str, activity: ActivityContext, iteration: int) -> str:
    """Save .do file to the Do/ folder, versioned by iteration."""
    do_folder = Path(activity.do_folder) if activity.do_folder else (
        Path(activity.raw_folder_path).parent / "Do"
    )
    do_folder.mkdir(parents=True, exist_ok=True)

    cycle = activity.cycle_full or "FY00C0"
    programme = "GRAD"
    act_clean = activity.activity_name.replace(" ", "_").replace("/", "-")
    filename = f"{cycle}_{programme}_{act_clean}_DQR_v{iteration}.do"
    filepath = do_folder / filename

    filepath.write_text(content, encoding="utf-8")
    logger.info("Editor saved .do file: %s", filepath)
    return str(filepath)


def _build_csv_preview(activity: ActivityContext) -> str:
    """
    Read headers + first few rows of each CSV in Raw/.
    Caps output to avoid token overflow.
    """
    parts: list[str] = []
    for csv_path in activity.csv_files[:5]:  # max 5 CSVs
        try:
            p = Path(csv_path)
            with open(p, encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f)
                rows = []
                for i, row in enumerate(reader):
                    if i > MAX_CSV_ROWS_FOR_PREVIEW:
                        break
                    rows.append(row[:MAX_CSV_COLS])

            if rows:
                headers = rows[0]
                parts.append(
                    f"### {p.name}\n"
                    f"Columns ({len(headers)}): {', '.join(headers[:60])}"
                    + (f" ... (+{len(headers)-60} more)" if len(headers) > 60 else "")
                )
                if len(rows) > 1:
                    parts.append(f"Row 1 sample: {', '.join(str(v) for v in rows[1][:20])}")
        except Exception as exc:
            parts.append(f"### {Path(csv_path).name}\n(Could not read: {exc})")

    return "\n\n".join(parts) if parts else "No CSVs could be read."


def _build_folder_globals(activity: ActivityContext) -> str:
    """Format the folder paths as Stata globals for the LLM."""
    # Derive base path (parent of Raw/)
    raw_parent = str(Path(activity.raw_folder_path).parent)

    lines = [
        f"* Base: {raw_parent}",
        f"* Use c(username) to build root, then:",
        f'global raw      "$root/Raw"',
        f'global dta      "$root/Dta"',
        f'global reports  "$root/Reports"',
        f'global sfupdate "$root/SF Updates"',
    ]
    if activity.clean_tw_folder:
        lines.append(f'global cleantw  "$root/Clean TW Dataset"')
    lines.append(f'global do_files "$root/Do"')
    return "\n".join(lines)


def _format_issues_for_editor(record: IterationRecord) -> str:
    """Format reviewer issues as clear numbered instructions."""
    if not record.critical_issue_details:
        return "No specific issues listed — general quality improvement needed."

    lines = []
    for i, issue in enumerate(record.critical_issue_details, 1):
        line_ref = f"line {issue.get('line_number')}" if issue.get("line_number") else "no specific line"
        lines.append(
            f"{i}. [{issue.get('issue_id', '?')}] ({line_ref}) — {issue.get('description', '')}"
        )
        if issue.get("original_code"):
            lines.append(f"   Problematic code: {issue['original_code'][:120]}")
        if issue.get("suggested_fix"):
            lines.append(f"   Suggested fix: {issue['suggested_fix'][:120]}")
    return "\n".join(lines)
