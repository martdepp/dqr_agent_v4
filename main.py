"""
main.py
-------
Entry point. Run with:

    python main.py

or with uvicorn directly:

    uvicorn main:app --host 0.0.0.0 --port 8000 --reload

The file watcher and job executor start automatically on app startup
via FastAPI lifespan events.
"""

import os
import sys
from setup_wizard import needs_setup, run_wizard

# ── First-run setup wizard ───────────────────────────────────────────────
# Runs interactively if .env is missing or incomplete.
# Skipped entirely on every subsequent launch.
if needs_setup():
    run_wizard()

import uvicorn
from config import settings, get_logger

# Set OpenAI base URL in environment before any OpenAI client is created
if settings.openai_api_base:
    os.environ["OPENAI_API_BASE"] = settings.openai_api_base
    os.environ["OPENAI_BASE_URL"] = settings.openai_api_base  # newer openai SDK key

from api.app import app

logger = get_logger(__name__)

if __name__ == "__main__":
    logger.info(
        "Starting DQR Agent | host=%s | port=%d | watch=%s",
        settings.api_host,
        settings.api_port,
        settings.watch_path,
    )
    uvicorn.run(
        "api.app:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=False,        # set True for development
        log_level=settings.log_level.lower(),
    )
