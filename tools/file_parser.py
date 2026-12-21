"""
tools/file_parser.py
--------------------
Parses a .do file path into structured DoFileMetadata.

Handles the programme filename convention:
    FY[YY]C[N] [Programme] [Activity] [Type] [Initials].do
    e.g. FY25C2 GRAD Baseline Household DQR IA.do

Also extracts country, pipeline_stage, and sub_activity from the folder path,
using the expected folder structure:
    .../GRAD/[Country]/[FY Cycle]/Cycle Report Data/[Pipeline Stage]/[Sub Activity]/
"""

import os
import re
from pathlib import Path

from tools.schemas import DoFileMetadata
from config.logging_config import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants derived from programme knowledge
# ---------------------------------------------------------------------------

KNOWN_PROGRAMMES = ["GRAD", "PILOT", "SCALE"]

KNOWN_FILE_TYPES = ["DQR", "Stats", "Merge", "Clean", "Analysis", "Report"]

# Maps folder name fragments → canonical pipeline stage name
PIPELINE_STAGE_MAP = {
    "targeting": "Targeting (PPI)",
    "bo_registration": "BO Registration",
    "bo registration": "BO Registration",
    "bsg_registration": "BSG Registration",
    "bsg registration": "BSG Registration",
    "sb_application": "SB Application",
    "pr_application": "PR Application",
    "spot_check": "Spot Checks",
    "spot check": "Spot Checks",
    "entry_exit": "Entry/Exit Surveys",
    "entry/exit": "Entry/Exit Surveys",
    "household entry": "Household Entry Survey",
    "household exit": "Household Exit Survey",
    "eoc": "EOC Stats",
    "c&e": "C&E Survey",
    "cost effectiveness": "C&E Survey",
    "bsg": "BSG Data",
    "training": "Training",
    "participants": "Participants",
    "cons_exp": "Consumption Expenditure",
}

KNOWN_COUNTRIES = ["CountryB", "CountryA"]

# Country A site names — used to infer country when not explicit in path
COUNTRY_A_SITES = {"riverside", "hillcrest", "lakeview", "eastgate"}

# Country B site names
COUNTRY_B_SITES = {"northport", "highfield", "capital"}


# ---------------------------------------------------------------------------
# Public function
# ---------------------------------------------------------------------------

def parse_do_file_path(file_path: str) -> DoFileMetadata:
    """
    Given an absolute path to a .do file, return a fully populated DoFileMetadata.
    All fields are best-effort; None is set when inference fails.
    """
    path = Path(file_path)
    filename = path.stem          # without .do
    folder_path = str(path.parent)
    parts = path.parts            # all path segments

    meta = DoFileMetadata(
        raw_path=file_path,
        filename=path.name,
        folder_path=folder_path,
    )

    # --- Parse filename ---
    _parse_filename(filename, meta)

    # --- Infer from folder path ---
    _infer_from_folder(parts, folder_path, meta)

    logger.info(
        "Parsed metadata | cycle=%s | activity=%s | type=%s | country=%s | stage=%s",
        meta.cycle_full,
        meta.activity,
        meta.file_type,
        meta.country,
        meta.pipeline_stage,
    )
    return meta


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_filename(filename: str, meta: DoFileMetadata) -> None:
    """
    Parse: FY25C2 GRAD Baseline Household DQR IA
    Group 1: cycle token  (FY25C2)
    Group 2: programme    (GRAD)
    Group 3: activity     (Baseline Household)
    Group 4: file type    (DQR)
    Group 5: initials     (IA)   — optional
    """

    # Replace underscores with spaces for normalised matching
    name_clean = filename.replace("_", " ").strip()

    # Cycle: FY\d{2}C\d+
    cycle_match = re.search(r"(FY\d{2})(C\d+)", name_clean, re.IGNORECASE)
    if cycle_match:
        meta.fiscal_year = cycle_match.group(1).upper()
        meta.cycle = cycle_match.group(2).upper()
        meta.cycle_full = meta.fiscal_year + meta.cycle
        # strip the cycle token from name for further parsing
        name_clean = name_clean[cycle_match.end():].strip()

    # Programme: first word that matches known programmes (case-insensitive)
    prog_match = re.search(
        r"\b(" + "|".join(re.escape(p) for p in KNOWN_PROGRAMMES) + r")\b",
        name_clean,
        re.IGNORECASE,
    )
    if prog_match:
        meta.programme = prog_match.group(1).upper()
        name_clean = name_clean[prog_match.end():].strip()

    # File type: last recognised keyword before optional initials
    type_match = re.search(
        r"\b(" + "|".join(re.escape(t) for t in KNOWN_FILE_TYPES) + r")\b",
        name_clean,
        re.IGNORECASE,
    )
    if type_match:
        meta.file_type = type_match.group(1).capitalize()
        # Everything before the type keyword is the activity
        activity_raw = name_clean[: type_match.start()].strip()
        # Everything after is (possibly) initials
        after_type = name_clean[type_match.end():].strip()
        if activity_raw:
            meta.activity = activity_raw.title()
        if after_type and re.fullmatch(r"[A-Z]{1,4}", after_type):
            meta.analyst_initials = after_type
    else:
        # No known file type found — treat remainder as activity
        meta.activity = name_clean.strip().title() if name_clean.strip() else None


def _infer_from_folder(parts: tuple, folder_path: str, meta: DoFileMetadata) -> None:
    """
    Walk the path segments to infer country, pipeline stage, sub-activity.
    The expected path structure is:
        .../GRAD/[Country]/[FY Cycle]/Cycle Report Data/[Pipeline Stage]/[Sub Activity]/Do/
    """
    folder_lower = folder_path.lower()
    parts_lower = [p.lower() for p in parts]

    # --- Country ---
    for country in KNOWN_COUNTRIES:
        if country.lower() in folder_lower:
            meta.country = country
            break

    if meta.country is None:
        # Fallback: infer from settlement names
        for seg in parts_lower:
            if any(s in seg for s in COUNTRY_A_SITES):
                meta.country = "CountryA"
                break
            if any(s in seg for s in COUNTRY_B_SITES):
                meta.country = "CountryB"
                break

    # --- Pipeline stage ---
    # Walk folder segments and map to known stages
    for seg in parts_lower:
        seg_clean = seg.replace("_", " ").replace("-", " ")
        for key, stage in PIPELINE_STAGE_MAP.items():
            if key in seg_clean:
                meta.pipeline_stage = stage
                # Don't break — a more specific later match can override
    
    # --- Sub-activity from the immediate parent folder of "Do/" ---
    # Typical structure: .../[Sub Activity]/Do/filename.do
    try:
        do_idx = parts_lower.index("do")
        if do_idx >= 2:
            meta.sub_activity = parts[do_idx - 1]  # folder directly above Do/
    except ValueError:
        pass
