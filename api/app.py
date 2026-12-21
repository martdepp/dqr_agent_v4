"""
api/app.py
----------
FastAPI application.

Routes:
  POST /review              — manually trigger a DQR review
  GET  /jobs/{job_id}       — poll job status and result
  GET  /jobs                — list recent jobs
  POST /kb/add              — add a document to the RAG knowledge base
  GET  /health              — health check

Background execution:
  Jobs run in a ThreadPoolExecutor (not asyncio) because the LangGraph
  pipeline is synchronous. The executor is bounded to 2 workers so
  concurrent LLM calls don't overwhelm the API rate limits.

Static files:
  The Bloomberg-style terminal UI is served from /static.
  GET / serves static/index.html.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from config import get_logger, settings
from tools.schemas import (
    ReviewRequest,
    ReviewResponse,
    JobStatusResponse,
    JobStatus,
)
from api.job_store import get_job_store
from agent.pipeline import run_dqr_job
from tools.file_watcher import DoFileWatcher
from rag.knowledge_base import get_knowledge_base
from rag.startup_indexer import start_background_indexing
from multi_agent.schemas import (
    StartMultiAgentRequest,
    StartMultiAgentResponse,
    MultiJobStatusResponse,
    MultiJobStatus,
)
from multi_agent.job_store import get_multi_job_store
from multi_agent.admin_agent import run_admin_job

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Thread pool for background DQR jobs
# ---------------------------------------------------------------------------
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dqr_worker")

# ---------------------------------------------------------------------------
# File watcher (started on app startup)
# ---------------------------------------------------------------------------
_watcher: DoFileWatcher | None = None


def _on_file_event(file_path: str) -> None:
    """Called by the file watcher when a .do file is created/modified."""
    store = get_job_store()
    job_id = store.create_job(file_path)
    _submit_job(job_id, file_path)


def _submit_job(job_id: str, file_path: str) -> None:
    """Submit a DQR job to the thread pool."""
    store = get_job_store()
    store.set_running(job_id)

    def _run():
        try:
            result = run_dqr_job(file_path, job_id=job_id)
            if result.error:
                store.set_failed(job_id, result.error)
            else:
                store.set_complete(job_id, result)
        except Exception as exc:
            logger.exception("Background job %s raised: %s", job_id, exc)
            store.set_failed(job_id, str(exc))

    _executor.submit(_run)
    logger.info("Job %s submitted to executor for: %s", job_id, file_path)


# ---------------------------------------------------------------------------
# App lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _watcher

    # Initialise knowledge base (seeds ChromaDB if first run)
    logger.info("Initialising knowledge base...")
    get_knowledge_base()

    # Launch background indexer — scans GRAD + template folders
    start_background_indexing()

    # Start file watcher
    try:
        _watcher = DoFileWatcher(
            watch_path=settings.watch_path,
            on_file_event=_on_file_event,
        )
        _watcher.start()
        logger.info("File watcher started on: %s", settings.watch_path)
    except FileNotFoundError as exc:
        logger.warning("File watcher not started: %s", exc)

    yield

    # Shutdown
    if _watcher:
        _watcher.stop()
    _executor.shutdown(wait=False)
    logger.info("Application shutdown complete")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Autonomous Stata DQR Agent",
    description="Monitors synced shared drive for Stata .do files and runs automated DQR review.",
    version="1.0.0",
    lifespan=lifespan,
)

# Serve static files (terminal UI)
static_dir = Path(__file__).parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
async def serve_ui():
    index = static_dir / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return JSONResponse({"message": "DQR Agent running. See /docs for API."})


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
        "watch_path": settings.watch_path,
        "model": settings.llm_model,
    }


@app.post("/review", response_model=ReviewResponse)
async def trigger_review(request: ReviewRequest):
    """Manually trigger a DQR review for a specific .do file."""
    file_path = request.file_path

    if not Path(file_path).exists():
        raise HTTPException(status_code=404, detail=f"File not found: {file_path}")
    if not file_path.endswith(".do"):
        raise HTTPException(status_code=400, detail="Only .do files can be reviewed")

    store = get_job_store()
    job_id = store.create_job(file_path)
    _submit_job(job_id, file_path)

    return ReviewResponse(
        job_id=job_id,
        status=JobStatus.PENDING,
        message=f"DQR review started for {Path(file_path).name}",
    )


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job(job_id: str):
    """Poll the status and result of a DQR job."""
    store = get_job_store()
    entry = store.get(job_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    return JobStatusResponse(
        job_id=entry.job_id,
        status=entry.status,
        file_path=entry.file_path,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
        result=entry.result,
        error=entry.error,
    )


@app.get("/jobs", response_model=list[JobStatusResponse])
async def list_jobs(limit: int = 20):
    """List the most recent DQR jobs."""
    store = get_job_store()
    entries = store.list_recent(n=limit)
    return [
        JobStatusResponse(
            job_id=e.job_id,
            status=e.status,
            file_path=e.file_path,
            created_at=e.created_at,
            updated_at=e.updated_at,
            result=e.result,
            error=e.error,
        )
        for e in entries
    ]


@app.post("/kb/add")
async def add_to_knowledge_base(content: str, source: str = "user"):
    """Add a document string to the RAG knowledge base."""
    kb = get_knowledge_base()
    doc_id = kb.add_document(content, metadata={"source": source})
    return {"status": "added", "doc_id": doc_id}


# ---------------------------------------------------------------------------
# Multi-agent routes
# ---------------------------------------------------------------------------

@app.post("/multi/start", response_model=StartMultiAgentResponse)
async def start_multi_agent(request: StartMultiAgentRequest):
    """Start a full multi-agent DQR run for a Raw/ folder."""
    from pathlib import Path
    import uuid

    raw_path = request.raw_folder_path.strip().strip('"\' ')
    if not Path(raw_path).exists():
        raise HTTPException(status_code=404, detail=f"Folder not found: {raw_path}")

    job_id = str(uuid.uuid4())
    store = get_multi_job_store()

    # Create placeholder job
    from multi_agent.schemas import MultiAgentJob
    job = MultiAgentJob(job_id=job_id, status=MultiJobStatus.RUNNING)
    store.create(job)

    def _run():
        result = run_admin_job(raw_path, job_id=job_id)
        store.update(result)

    _executor.submit(_run)
    logger.info("Multi-agent job %s submitted for: %s", job_id, raw_path)

    return StartMultiAgentResponse(
        job_id=job_id,
        status=MultiJobStatus.RUNNING,
        message=f"Multi-agent DQR started for {Path(raw_path).name}",
    )


@app.get("/multi/jobs/{job_id}", response_model=MultiJobStatusResponse)
async def get_multi_job(job_id: str):
    """Get status and result of a multi-agent job."""
    store = get_multi_job_store()
    job = store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    return MultiJobStatusResponse(
        job_id=job.job_id,
        status=job.status,
        activity_name=job.activity.activity_name if job.activity else None,
        country=job.activity.country if job.activity else None,
        cycle_full=job.activity.cycle_full if job.activity else None,
        template_name=job.activity.template_name if job.activity else None,
        total_iterations=job.total_iterations,
        final_verdict=job.final_verdict.value if job.final_verdict else None,
        email_sent=job.email_sent,
        error=job.error,
        started_at=job.started_at,
        completed_at=job.completed_at,
        iterations=job.iterations,
    )


@app.get("/multi/jobs", response_model=list[MultiJobStatusResponse])
async def list_multi_jobs(limit: int = 20):
    """List recent multi-agent jobs."""
    store = get_multi_job_store()
    jobs = store.list_recent(n=limit)
    return [
        MultiJobStatusResponse(
            job_id=j.job_id,
            status=j.status,
            activity_name=j.activity.activity_name if j.activity else None,
            country=j.activity.country if j.activity else None,
            cycle_full=j.activity.cycle_full if j.activity else None,
            template_name=j.activity.template_name if j.activity else None,
            total_iterations=j.total_iterations,
            final_verdict=j.final_verdict.value if j.final_verdict else None,
            email_sent=j.email_sent,
            error=j.error,
            started_at=j.started_at,
            completed_at=j.completed_at,
            iterations=j.iterations,
        )
        for j in jobs
    ]
