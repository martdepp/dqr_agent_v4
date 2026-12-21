"""
rag/startup_indexer.py
----------------------
Startup Indexer

Runs once in a background thread when the app starts.
Walks the GRAD folder and template folder, indexing:
  - All .do files found (full content, chunked)
  - All CSV files found (headers + first row only)

Skips files already in the KB (idempotent — safe to run on every startup).
Logs a summary when complete.
"""

from __future__ import annotations

import threading
from pathlib import Path

from config import get_logger, settings
from rag.knowledge_base import get_knowledge_base

logger = get_logger(__name__)

# Folders to skip when walking — avoid indexing temp/output files
SKIP_FOLDERS = {
    "venv", "__pycache__", ".git", "chroma_db",
    "node_modules", ".box", "~archive", "archive",
}


def start_background_indexing() -> None:
    """
    Launch the startup scan in a daemon thread.
    Returns immediately — does not block app startup.
    """
    thread = threading.Thread(
        target=_run_full_scan,
        name="startup_indexer",
        daemon=True,
    )
    thread.start()
    logger.info("Startup indexer launched in background")


def _run_full_scan() -> None:
    """Full scan of GRAD folder + template folder."""
    kb = get_knowledge_base()
    do_count = csv_count = skip_count = 0

    roots_to_scan = []
    if settings.watch_path and Path(settings.watch_path).exists():
        roots_to_scan.append(("grad", settings.watch_path))
    if settings.template_folder_path and Path(settings.template_folder_path).exists():
        roots_to_scan.append(("templates", settings.template_folder_path))

    if not roots_to_scan:
        logger.warning("Startup indexer: no valid paths to scan")
        return

    logger.info("Startup indexer: scanning %d root(s)", len(roots_to_scan))

    for label, root in roots_to_scan:
        for path in _walk(root):
            suffix = path.suffix.lower()
            try:
                if suffix == ".do":
                    result = kb.add_do_file(str(path), metadata={"scan_root": label})
                    if result:
                        do_count += 1
                    else:
                        skip_count += 1
                elif suffix == ".csv":
                    result = kb.add_csv_headers(str(path), metadata={"scan_root": label})
                    if result:
                        csv_count += 1
                    else:
                        skip_count += 1
            except Exception as exc:
                logger.debug("Indexer skipped %s: %s", path.name, exc)

    logger.info(
        "Startup indexer complete: %d do files + %d CSV headers indexed, %d already present",
        do_count, csv_count, skip_count,
    )


def _walk(root: str):
    """
    Recursively yield .do and .csv files under root,
    skipping excluded folder names.
    """
    for path in Path(root).rglob("*"):
        if not path.is_file():
            continue
        # Skip if any parent folder is in the skip list
        if any(part.lower() in SKIP_FOLDERS for part in path.parts):
            continue
        if path.suffix.lower() in (".do", ".csv"):
            yield path


def index_single_file(file_path: str) -> None:
    """
    Index a single file (called by file watcher on new file events).
    Runs in the calling thread — keep it fast (headers only for CSV).
    """
    kb = get_knowledge_base()
    path = Path(file_path)
    suffix = path.suffix.lower()
    try:
        if suffix == ".do":
            result = kb.add_do_file(file_path, metadata={"source": "live_watch"})
            if result:
                logger.info("Live-indexed do file: %s", path.name)
        elif suffix == ".csv":
            result = kb.add_csv_headers(file_path, metadata={"source": "live_watch"})
            if result:
                logger.info("Live-indexed CSV headers: %s", path.name)
    except Exception as exc:
        logger.debug("Live indexing failed for %s: %s", path.name, exc)
