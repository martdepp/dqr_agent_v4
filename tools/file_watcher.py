"""
tools/file_watcher.py
---------------------
Component 1: File Watcher

Monitors the synced shared drive path for .do file creation or modification.
Uses watchdog with a debounce mechanism so rapid successive saves
(common with cloud-drive sync) only trigger one review job.

Ignored patterns:
  - .stswp   (Stata swap files)
  - ~*.do    (temp/lock files)
  - any file not ending in .do

When a valid .do file event fires, the watcher calls the injected
`on_file_event` callback with the absolute path. The API layer
turns that into a queued job.
"""

import os
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler, FileSystemEvent
from watchdog.observers import Observer

from config import get_logger, settings
from rag.startup_indexer import index_single_file

logger = get_logger(__name__)

# Patterns to ignore
IGNORE_SUFFIXES = {".stswp", ".tmp", ".bak"}
IGNORE_PREFIXES = {"~", "."}


def _is_valid_do_file(path: str) -> bool:
    """Return True only for real, non-temp .do files."""
    p = Path(path)
    if p.suffix.lower() != ".do":
        return False
    name = p.name
    if any(name.startswith(pfx) for pfx in IGNORE_PREFIXES):
        return False
    if any(name.endswith(sfx) for sfx in IGNORE_SUFFIXES):
        return False
    return True


class _DebouncedHandler(FileSystemEventHandler):
    """
    Watchdog event handler with per-file debounce.

    When a file event arrives, we set a timer. If another event for the
    same file arrives before the timer fires, we reset it. This prevents
    cloud-drive sync (which can trigger 3–5 events per save) from queuing
    multiple jobs for a single analyst action.
    """

    def __init__(self, on_file_event, debounce_seconds: float):
        super().__init__()
        self._on_file_event = on_file_event
        self._debounce = debounce_seconds
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def _schedule(self, path: str) -> None:
        with self._lock:
            existing = self._timers.get(path)
            if existing:
                existing.cancel()
            t = threading.Timer(self._debounce, self._fire, args=[path])
            self._timers[path] = t
            t.start()

    def _fire(self, path: str) -> None:
        with self._lock:
            self._timers.pop(path, None)
        logger.info("File event fired: %s", path)
        # Index the file into the knowledge base first
        try:
            index_single_file(path)
        except Exception as exc:
            logger.debug("Live indexing error for %s: %s", path, exc)
        # Then trigger the main DQR callback
        try:
            self._on_file_event(path)
        except Exception as exc:
            logger.exception("on_file_event callback raised: %s", exc)

    # watchdog hooks
    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory and _is_valid_do_file(event.src_path):
            logger.debug("Created: %s", event.src_path)
            self._schedule(event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory and _is_valid_do_file(event.src_path):
            logger.debug("Modified: %s", event.src_path)
            self._schedule(event.src_path)


class DoFileWatcher:
    """
    Public interface for the file watcher.

    Usage:
        watcher = DoFileWatcher(watch_path="/path/to/shared-drive/programme-data",
                                on_file_event=my_callback)
        watcher.start()
        ...
        watcher.stop()
    """

    def __init__(self, watch_path: str, on_file_event):
        self._watch_path = watch_path
        self._handler = _DebouncedHandler(
            on_file_event=on_file_event,
            debounce_seconds=settings.file_watcher_debounce,
        )
        self._observer = Observer()
        self._observer.schedule(self._handler, self._watch_path, recursive=True)

    def start(self) -> None:
        if not os.path.isdir(self._watch_path):
            raise FileNotFoundError(
                f"Watch path does not exist or is not a directory: {self._watch_path}"
            )
        logger.info("Starting file watcher on: %s", self._watch_path)
        self._observer.start()

    def stop(self) -> None:
        logger.info("Stopping file watcher")
        self._observer.stop()
        self._observer.join()
