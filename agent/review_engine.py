"""
agent/review_engine.py
----------------------
Component 3: DQR Review Engine

The core LangGraph agent. Given a .do file's content, metadata, and intent,
it reviews the file against:
  (a) its inferred intent
  (b) the RAG knowledge base
  (c) Stata best practices
  (d) programme data conventions

The graph has three nodes:
  1. review_node     — Claude reads the file and produces a list of issues (JSON)
  2. classify_node   — assigns severity and category to each issue, decides auto-fix vs comment
  3. validate_node   — sanity checks the issue list for completeness

State flows linearly: review → classify → validate → END
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, TypedDict

from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import StateGraph, END

from config import get_logger, settings, get_model
from tools.schemas import (
    DoFileMetadata,
    IntentAnalysis,
    DQRIssue,
    IssueSeverity,
    IssueCategory,
)
from rag.knowledge_base import get_knowledge_base

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# LangGraph state
# ---------------------------------------------------------------------------

class ReviewState(TypedDict):
    do_file_content: str
    metadata: DoFileMetadata
    intent: IntentAnalysis
    raw_issues: list[dict]       # raw LLM output before classification
    issues: list[DQRIssue]       # fully classified issues
    error: str | None


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

REVIEW_SYSTEM_PROMPT = """You are a senior Stata programmer and data quality reviewer
with deep expertise in a poverty graduation programme data.

You review Stata .do files the way a senior analyst colleague would:
- You READ the file as a human reviewer, not as Stata itself
- You understand the INTENT of each section and check whether the code achieves it correctly
- You catch logical errors, naming inconsistencies, missing checks, and poor practices
- You do NOT execute or simulate Stata code

Your job is to identify issues in four categories:
1. DUPLICATES — missing dedup checks, drops without prior reports, wrong key variables
2. INCOMPLETE_RECORD — merges that could produce unmatched records without detection
3. MISSING_DATA — variables that could be missing without being caught and handled
4. WRONG_ENTRY — variable name errors, wrong variable references, logical errors in calculations

Additionally flag:
- MERGE_LOGIC — wrong merge type, nogen without assert, no duplicates check before merge
- PATH — hardcoded absolute paths, global name typos (e.g. fy25c3 when file is FY25C2)
- LABEL — generated variables without label variable commands
- ASSERT_LOGIC — assert statements that will abort the do-file on normal data
- VARIABLE_REFERENCE — referencing a variable by wrong name (e.g. dep_score vs dep_score_en)
- STRUCTURAL — section ordering issues, missing output datasets, incomplete pipeline
- BEST_PRACTICE — ssc install without capture, no quietly on verbose loops, self-renames
- CONSUMPTION_AGGREGATE — errors in per-capita calculation, wrong annualisation factor
- SCORING — errors in index/score construction (CES-D, PPI, asset index)

For each issue, provide:
{
  "issue_id": "CATEGORY_NNN",
  "category": "one of the categories above in lowercase",
  "severity": 1-4 (1=trivial, 2=minor, 3=major, 4=critical),
  "line_number": integer or null,
  "line_numbers": [list of ints] for multi-line issues,
  "description": "clear explanation of what is wrong and why it matters",
  "original_code": "the exact problematic code snippet",
  "suggested_fix": "the corrected code (for auto-fixable issues) or null",
  "requires_author_action": true/false
}

Severity guide:
  1 = Trivial: style/cosmetic, safe to auto-fix (self-rename no-ops, ssc install without capture)
  2 = Minor: best practice violation, safe to auto-fix (missing label variable, missing quietly)
  3 = Major: logical error that does not abort but produces wrong results (wrong variable name in calculation)
  4 = Critical: will abort the do-file OR silently corrupts key analytical outputs

Respond ONLY with a valid JSON array of issue objects. No text outside the array.
"""


def _build_review_prompt(state: ReviewState) -> str:
    kb = get_knowledge_base()
    intent = state["intent"]
    metadata = state["metadata"]

    # Pull relevant knowledge for the specific issues this file is likely to have
    rag_queries = [
        f"{intent.pipeline_stage} DQR issues",
        "merge assert _merge duplicates",
        "consumption aggregate per capita",
        "depression CES-D score variable reference",
    ]
    rag_chunks: list[str] = []
    seen = set()
    for q in rag_queries:
        for chunk in kb.query(q, k=3):
            cid = chunk["content"][:80]
            if cid not in seen:
                seen.add(cid)
                rag_chunks.append(chunk["content"])

    rag_text = "\n\n".join(f"[KB] {c}" for c in rag_chunks[:8])

    # Number every line of the do file so the LLM can reference line numbers accurately
    lines = state["do_file_content"].split("\n")
    numbered = "\n".join(f"{i+1:4d}  {line}" for i, line in enumerate(lines))

    return f"""
## File Being Reviewed
- File: {metadata.filename}
- Cycle: {metadata.cycle_full}
- Country: {metadata.country}
- Pipeline stage: {metadata.pipeline_stage}
- Analyst initials: {metadata.analyst_initials}

## Confirmed Intent
- Stage: {intent.pipeline_stage}
- Description: {intent.activity_description}
- Key operations: {', '.join(intent.key_operations)}
- Expected DQR checks: {', '.join(intent.expected_dqr_checks)}
- Survey sections: {', '.join(intent.survey_sections)}

## Relevant Programme Knowledge
{rag_text}

## Do File (line-numbered)
```
{numbered}
```

Review this file thoroughly and return a JSON array of all issues found.
Pay special attention to:
1. The global name on line 22 vs the cycle in the filename
2. All assert statements — will they fire on real data with discrepancies?
3. All merge statements — is _merge checked before nogen?
4. All variables created with gen/egen — are they labelled?
5. The depression score variable name used in the cutoff condition
6. Any rename that renames a variable to itself
7. ssc install commands that run every time
8. Hardcoded hh_id values in replace statements
"""


# ---------------------------------------------------------------------------
# Graph nodes
# ---------------------------------------------------------------------------

def review_node(state: ReviewState) -> dict:
    """Ask Claude to read the do file and return raw issues as JSON."""
    llm = ChatOpenAI(
        model=get_model(settings),
        openai_api_key=settings.openai_api_key,
        base_url=settings.openai_api_base or None,
        temperature=0,
        max_tokens=8192,
    )

    prompt = _build_review_prompt(state)

    logger.info("Running review node for: %s", state["metadata"].filename)
    try:
        response = llm.invoke([
            SystemMessage(content=REVIEW_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ])
        raw = response.content.strip()

        # Strip markdown fences
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip().rstrip("```").strip()

        issues_raw = json.loads(raw)
        logger.info("Review node produced %d raw issues", len(issues_raw))
        return {"raw_issues": issues_raw, "error": None}

    except Exception as exc:
        logger.exception("review_node failed: %s", exc)
        return {"raw_issues": [], "error": str(exc)}


def classify_node(state: ReviewState) -> dict:
    """
    Convert raw issue dicts → DQRIssue objects.
    Assigns canonical severity and category enums.
    Validates that auto-fixable issues have a suggested_fix.
    """
    issues: list[DQRIssue] = []

    for i, raw in enumerate(state.get("raw_issues", [])):
        try:
            # Normalise category
            raw_cat = raw.get("category", "best_practice").lower().replace(" ", "_")
            try:
                category = IssueCategory(raw_cat)
            except ValueError:
                category = IssueCategory.BEST_PRACTICE

            # Normalise severity
            sev_raw = int(raw.get("severity", 2))
            sev_raw = max(1, min(4, sev_raw))
            severity = IssueSeverity(sev_raw)

            # Auto-fixable = severity <= threshold AND has a suggested fix
            has_fix = bool(raw.get("suggested_fix"))
            auto_fixable = (
                sev_raw <= settings.auto_fix_severity_threshold and has_fix
            )

            issue = DQRIssue(
                issue_id=raw.get("issue_id", f"ISSUE_{i:03d}"),
                category=category,
                severity=severity,
                line_number=raw.get("line_number"),
                line_numbers=raw.get("line_numbers", []),
                description=raw.get("description", ""),
                original_code=raw.get("original_code"),
                suggested_fix=raw.get("suggested_fix") if has_fix else None,
                auto_fixed=False,  # will be set True by CorrectionWriter
                requires_author_action=not auto_fixable,
                dqr_comment=None,  # will be set by CorrectionWriter
            )
            issues.append(issue)

        except Exception as exc:
            logger.warning("Failed to classify issue %d: %s | raw=%s", i, exc, raw)

    logger.info(
        "classify_node: %d issues | %d need author action",
        len(issues),
        sum(1 for iss in issues if iss.requires_author_action),
    )
    return {"issues": issues}


def validate_node(state: ReviewState) -> dict:
    """
    Final sanity check. Adds any mandatory checks that the LLM missed.
    These are rule-based, not LLM-generated.
    """
    content = state["do_file_content"]
    issues = list(state.get("issues", []))
    existing_ids = {iss.issue_id for iss in issues}

    # --- Rule: depression score variable reference ---
    if "dep_score_en" in content and "depressed_en" in content:
        # Check if dep_score (without _en) appears in a replace/gen near depressed_en
        dep_pattern = re.compile(
            r'(gen|replace)\s+depressed_en\s*=.*dep_score(?!_en)', re.IGNORECASE
        )
        for m in dep_pattern.finditer(content):
            line_no = content[:m.start()].count("\n") + 1
            if "VARIABLE_REFERENCE_DEP" not in existing_ids:
                issues.append(DQRIssue(
                    issue_id="VARIABLE_REFERENCE_DEP",
                    category=IssueCategory.VARIABLE_REFERENCE,
                    severity=IssueSeverity.CRITICAL,
                    line_number=line_no,
                    description=(
                        "depressed_en is classified using 'dep_score' but the variable "
                        "created earlier is 'dep_score_en'. This reference to the wrong "
                        "variable name will silently produce all-missing results for the "
                        "depressed_en indicator."
                    ),
                    original_code=m.group(0),
                    suggested_fix=m.group(0).replace("dep_score", "dep_score_en"),
                    requires_author_action=True,
                ))

    # --- Rule: global name vs filename cycle mismatch ---
    meta = state["metadata"]
    if meta.cycle_full:
        cycle_lower = meta.cycle_full.lower().replace("fy", "fy").replace("c", "c")
        global_pattern = re.compile(r'global\s+(fy\d{2}c\d+)', re.IGNORECASE)
        for m in global_pattern.finditer(content):
            defined_global = m.group(1).lower()
            if defined_global != cycle_lower and "PATH_GLOBAL_MISMATCH" not in existing_ids:
                line_no = content[:m.start()].count("\n") + 1
                issues.append(DQRIssue(
                    issue_id="PATH_GLOBAL_MISMATCH",
                    category=IssueCategory.PATH,
                    severity=IssueSeverity.MINOR,
                    line_number=line_no,
                    description=(
                        f"Global '{m.group(1)}' does not match the file's cycle "
                        f"'{meta.cycle_full}'. This is likely a copy-paste error from a "
                        f"previous cycle's do file. All file references using this global "
                        f"will point to the wrong folder."
                    ),
                    original_code=m.group(0),
                    suggested_fix=m.group(0).replace(m.group(1), meta.cycle_full.lower().replace("fy", "fy")),
                    requires_author_action=False,
                ))
                break  # flag once

    # --- Rule: ssc install without capture ---
    ssc_pattern = re.compile(r'^(\s*)ssc\s+install\s+\w+', re.MULTILINE | re.IGNORECASE)
    for m in ssc_pattern.finditer(content):
        # Check if preceded by 'capture'
        preceding = content[max(0, m.start()-20):m.start()]
        if "capture" not in preceding.lower():
            line_no = content[:m.start()].count("\n") + 1
            rid = f"BEST_PRACTICE_SSC_{line_no}"
            if rid not in existing_ids:
                existing_ids.add(rid)
                issues.append(DQRIssue(
                    issue_id=rid,
                    category=IssueCategory.BEST_PRACTICE,
                    severity=IssueSeverity.TRIVIAL,
                    line_number=line_no,
                    description=(
                        "ssc install runs every time the do-file is executed. "
                        "Wrap in 'capture' so it only installs if the package is missing."
                    ),
                    original_code=m.group(0).strip(),
                    suggested_fix=f"capture {m.group(0).strip()}",
                    requires_author_action=False,
                ))

    # --- Rule: nogen without prior assert or list of _merge ---
    nogen_pattern = re.compile(r'merge\b[^,\n]+,\s*[^,\n]*nogen', re.IGNORECASE)
    for m in nogen_pattern.finditer(content):
        # Look 5 lines ahead for assert _merge or list if _merge
        pos = m.end()
        next_chunk = content[pos:pos+300]
        has_check = bool(re.search(r'(assert\s+_merge|li\w*\s+.*_m)', next_chunk, re.IGNORECASE))
        if not has_check:
            line_no = content[:m.start()].count("\n") + 1
            rid = f"MERGE_LOGIC_NOGEN_{line_no}"
            if rid not in existing_ids:
                existing_ids.add(rid)
                issues.append(DQRIssue(
                    issue_id=rid,
                    category=IssueCategory.MERGE_LOGIC,
                    severity=IssueSeverity.MAJOR,
                    line_number=line_no,
                    description=(
                        "merge uses nogen without a preceding assert _merge==3 or list of "
                        "unmatched records. Unmatched households will be silently dropped "
                        "or added without any warning. Remove nogen and add: "
                        "assert _merge==3 (or li hh_id if _merge!=3), then drop _merge."
                    ),
                    original_code=m.group(0),
                    requires_author_action=True,
                ))

    logger.info("validate_node: total issues after rules = %d", len(issues))
    return {"issues": issues}


# ---------------------------------------------------------------------------
# Build the LangGraph
# ---------------------------------------------------------------------------

def build_review_graph() -> Any:
    graph = StateGraph(ReviewState)
    graph.add_node("review", review_node)
    graph.add_node("classify", classify_node)
    graph.add_node("validate", validate_node)

    graph.set_entry_point("review")
    graph.add_edge("review", "classify")
    graph.add_edge("classify", "validate")
    graph.add_edge("validate", END)

    return graph.compile()


# Compiled graph singleton
_graph = None


def get_review_graph():
    global _graph
    if _graph is None:
        _graph = build_review_graph()
    return _graph


def run_review(
    do_file_content: str,
    metadata: DoFileMetadata,
    intent: IntentAnalysis,
) -> list[DQRIssue]:
    """
    Entry point: run the full LangGraph review pipeline.
    Returns the list of classified DQRIssue objects.
    """
    graph = get_review_graph()
    initial_state: ReviewState = {
        "do_file_content": do_file_content,
        "metadata": metadata,
        "intent": intent,
        "raw_issues": [],
        "issues": [],
        "error": None,
    }
    final_state = graph.invoke(initial_state)
    return final_state.get("issues", [])
