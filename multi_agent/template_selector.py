"""
multi_agent/template_selector.py
---------------------------------
Finds the most recent matching template .do file for a given activity.

Expected template folder layout (example):
  DQR Templates/
    Household Survey/          <- .do files at root
    Registrations/             <- .do files at root (drafts/ excluded)
    Training/do/               <- .do files inside a do/ subfolder

Matching strategy:
  1. Normalise activity name (expand abbreviations, lowercase)
  2. Score every non-excluded subfolder by keyword overlap
  3. Within winning subfolder, search root then Do/do/ subfolders
  4. Pick the most recently modified .do file (excludes drafts/)
"""

from __future__ import annotations

import os
from pathlib import Path

from config import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Folders to always skip when searching for templates
# ---------------------------------------------------------------------------
EXCLUDED_SUBFOLDERS = {
    "drafts", "draft", "working", "dta", "raw", "reports",
    "sf report", "sf reports", "sf updates", "pcm", "gps",
    "back checks", "backchecks", "do",
}

# ---------------------------------------------------------------------------
# Abbreviation / synonym expansion
# Expand activity name fragments before matching
# ---------------------------------------------------------------------------
EXPANSIONS: list[tuple[str, str]] = [
    ("bo",              "business owner"),
    ("bsg",             "business savings group"),
    ("bg",              "business group"),
    ("sb",              "small business"),
    # pr alone not expanded — too ambiguous with BSG Progress
    # ("pr",              "progress review"),
    ("bps",             "business progress"),
    ("ppi",             "targeting"),
    ("hh",              "household"),
    ("bo registration", "business owner registration"),
    ("bsg registration","business savings group registration"),
    ("baseline hh",     "baseline household"),
    ("endline hh",      "endline household"),
    ("household entry", "baseline endline household survey"),
    ("household exit",  "baseline endline household survey"),
    ("entry survey",    "baseline endline household survey"),
    ("exit survey",     "baseline endline household survey"),
    ("measuring income","measuring income"),
    ("c&e",             "measuring income"),
    ("cost effectiveness", "measuring income"),
    ("eoc",             "measuring income"),
    ("mentoring",       "mentoring logs"),
    ("stalling",        "stalling observations"),
    ("spot check",      "stalling observations"),
]

# ---------------------------------------------------------------------------
# Direct activity → folder mapping (highest priority, checked first)
# ---------------------------------------------------------------------------
DIRECT_MAP: list[tuple[str, str]] = [
    # (fragment in normalised activity name, exact subfolder name)
    ("baseline",            "Baseline & Endline Household Survey"),
    ("endline",             "Baseline & Endline Household Survey"),
    ("household survey",    "Baseline & Endline Household Survey"),
    ("household entry",     "Baseline & Endline Household Survey"),
    ("household exit",      "Baseline & Endline Household Survey"),
    ("targeting",           "Targeting"),
    ("ppi",                 "Targeting"),
    ("business owner",      "BO_BG_BSG Registrations"),
    ("bo registration",     "BO_BG_BSG Registrations"),
    ("bsg registration",    "BO_BG_BSG Registrations"),
    ("bg registration",     "BO_BG_BSG Registrations"),
    ("bo_bg_bsg",           "BO_BG_BSG Registrations"),
    ("registration",        "BO_BG_BSG Registrations"),
    ("bsg progress",                    "BSG Progress Surveys"),
    ("business savings group progress", "BSG Progress Surveys"),
    ("bsg survey",          "BSG Progress Surveys"),
    ("business progress",   "Business Progress Surveys"),
    ("business exit",       "Business Progress Surveys"),
    ("post sb",             "Business Progress Surveys"),
    ("bps",                 "Business Progress Surveys"),
    ("sb application",      "SB_PR Applications"),
    ("pr application",      "SB_PR Applications"),
    ("sb_pr",               "SB_PR Applications"),
    ("small business",      "SB_PR Applications"),
    ("progress review",     "SB_PR Applications"),
    ("measuring income",    "Measuring income"),
    ("income",              "Measuring income"),
    ("c&e",                 "Measuring income"),
    ("cost effectiveness",  "Measuring income"),
    ("training",            "Training"),
    ("mentoring",           "Mentoring Logs"),
    ("stalling",            "Stalling Observations"),
    ("spot check",          "Stalling Observations"),
]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def find_template(activity_name: str, template_root: str) -> str | None:
    """
    Find the most recently modified .do template for the given activity.

    Parameters
    ----------
    activity_name : str
        Activity name inferred from the folder path, e.g. "BO Registration"
    template_root : str
        Root path of the DQR Do-File Templates folder.

    Returns
    -------
    str | None
        Absolute path to the best matching .do file, or None.
    """
    root = Path(template_root)
    if not root.exists():
        logger.error("Template root does not exist: %s", template_root)
        return None

    normalised = _normalise(activity_name)
    logger.info("Finding template for activity: '%s' (normalised: '%s')", activity_name, normalised)

    # Step 1: direct map lookup
    subfolder = _direct_map_lookup(normalised, root)

    # Step 2: fuzzy keyword scoring fallback
    if subfolder is None:
        subfolder = _fuzzy_match(normalised, root)

    if subfolder is None:
        logger.warning(
            "No template subfolder matched for '%s'. Available: %s",
            activity_name,
            [d.name for d in root.iterdir() if d.is_dir()],
        )
        return None

    # Step 3: find .do files in subfolder (root + Do/do/ subfolders, skip excluded)
    do_files = _find_do_files(subfolder)

    if not do_files:
        logger.warning("No .do files found in %s", subfolder)
        return None

    # Step 4: pick most recently modified
    do_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    selected = do_files[0]
    logger.info(
        "Template selected: %s (from %d candidate(s) in '%s')",
        selected.name, len(do_files), subfolder.name,
    )
    return str(selected)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _normalise(name: str) -> str:
    """Lowercase, strip punctuation, expand known abbreviations."""
    s = name.lower().replace("_", " ").replace("/", " ").replace("-", " ").strip()
    # Apply expansions in order
    for abbrev, expansion in EXPANSIONS:
        if abbrev in s:
            s = s.replace(abbrev, expansion)
    return s


def _direct_map_lookup(normalised: str, root: Path) -> Path | None:
    """Check direct mapping table first — O(n) but unambiguous."""
    for fragment, folder_name in DIRECT_MAP:
        if fragment in normalised:
            candidate = root / folder_name
            if candidate.exists() and candidate.is_dir():
                logger.debug("Direct map: '%s' → '%s'", fragment, folder_name)
                return candidate
    return None


def _fuzzy_match(normalised: str, root: Path) -> Path | None:
    """Score subfolders by word overlap with normalised activity name."""
    activity_words = set(normalised.split())
    best_score = 0
    best_dir: Path | None = None

    for d in root.iterdir():
        if not d.is_dir():
            continue
        if d.name.lower() in EXCLUDED_SUBFOLDERS:
            continue
        dir_normalised = _normalise(d.name)
        dir_words = set(dir_normalised.split())
        score = len(activity_words & dir_words)
        if score > best_score:
            best_score = score
            best_dir = d

    if best_dir and best_score > 0:
        logger.debug(
            "Fuzzy match: '%s' → '%s' (score=%d)",
            normalised, best_dir.name, best_score,
        )
        return best_dir
    return None


def _find_do_files(subfolder: Path) -> list[Path]:
    """
    Collect .do files from:
      - subfolder root (excluding files inside excluded subdirs)
      - subfolder/Do/ or subfolder/do/ (one level deep only)
    Never descend into excluded folders (drafts, working, etc.)
    """
    results: list[Path] = []

    # Root-level .do files
    for f in subfolder.glob("*.do"):
        results.append(f)

    # One level of subdirectories — only non-excluded ones named Do/do
    for d in subfolder.iterdir():
        if not d.is_dir():
            continue
        d_lower = d.name.lower()
        # Only look inside Do/do subfolders, never excluded folders
        if d_lower in ("do",) and d_lower not in EXCLUDED_SUBFOLDERS:
            for f in d.glob("*.do"):
                results.append(f)

    # Filter out anything inside an excluded subfolder
    results = [
        f for f in results
        if not any(
            part.lower() in EXCLUDED_SUBFOLDERS
            for part in f.relative_to(subfolder).parts[:-1]
        )
    ]

    return results
