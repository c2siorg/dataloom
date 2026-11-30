"""DataLoom FastAPI application entry point.

Configures middleware, exception handlers, and mounts all API routers.
"""

import math
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.endpoints import (
    auth,
    jobs,
    merges,
    pipelines,
    profiling,
    project_files,
    projects,
    quality,
    reports,
    transformations,
    user_logs,
    visualizations,
)
from app.config import get_settings
from app.database import verify_database_connection
from app.exceptions import AppException, app_exception_handler
from app.jobs.runner import runner
from app.services import job_service
from app.services.transformation_service import TransformationError
from app.utils.logging import get_logger, request_id_var, setup_logging
from app.utils.upload_limits import UploadSizeLimitMiddleware

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app):
    """Application startup/shutdown lifecycle."""
    verify_database_connection()
    from alembic.config import Config

    from alembic import command

    settings = get_settings()

    if not settings.database_url.startswith("sqlite"):
        try:
            alembic_cfg = Config("alembic.ini")
            command.upgrade(alembic_cfg, "head")
        except Exception as e:
            logger.error("Alembic migration failed: %s", e)
            raise

    setup_logging(settings.debug)
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)

    # Jobs never outlive this process, so any still marked active were cut off
    # by the last one; report them before accepting new work.
    job_service.recover_interrupted_jobs(runner.session_factory)
    job_service.purge_expired_jobs(runner.session_factory, settings.job_retention_days)
    runner.start(settings.job_workers)

    logger.info("DataLoom backend starting (debug=%s)", settings.debug)
    yield
    logger.info("DataLoom backend shutting down")
    runner.shutdown()


app = FastAPI(lifespan=lifespan)

# Registration order decides whether the upload limiter's 413 survives. The
# last middleware registered runs outermost, so add_request_id (a
# BaseHTTPMiddleware, registered below) wraps everything added here. Placed
# outermost itself, the limiter's exception would be wrapped in an
# ExceptionGroup by BaseHTTPMiddleware's anyio task group, and FastAPI would
# answer 400 "There was an error parsing the body". Registered above
# CORSMiddleware it is the innermost user middleware: the 413 survives and
# carries CORS headers.
app.add_middleware(UploadSizeLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    """Attach a correlation ID (request_id) to every request.

    Reads the ``X-Request-ID`` header from the client when present so that
    downstream consumers can correlate their own tracing IDs; otherwise
    generates a new UUID hex string.  The ID is set on a ``ContextVar`` that
    propagates to all log entries emitted during the request lifecycle.
    """
    rid = (request.headers.get("X-Request-ID") or "").strip() or uuid.uuid4().hex
    request_id_var.set(rid)

    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - start) * 1000, 2)

    response.headers["X-Request-ID"] = rid

    logger.info(
        "request complete",
        extra={
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
        },
    )
    return response


@app.exception_handler(TransformationError)
async def transformation_error_handler(request: Request, exc: TransformationError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(job_service.ActiveJobConflict)
async def active_job_conflict_handler(request: Request, exc: job_service.ActiveJobConflict):
    # detail stays a string for clients that render it; the id rides alongside.
    return JSONResponse(status_code=409, content={"detail": exc.message, "active_job_id": str(exc.job_id)})


app.add_exception_handler(AppException, app_exception_handler)


def _json_safe(value):
    """Return a JSON-serializable copy of a validation-error input value.

    Pydantic lets NaN/Inf floats through validation and its error payloads echo
    the raw ``input`` back; Starlette's JSON encoder (``allow_nan=False``) then
    crashes rendering the 422 itself, surfacing as an unhandled 500 (issue #738).
    Replace non-finite values with their string reprs and stringify any
    non-serializable context (e.g. the ValueError pydantic embeds in ``ctx``) so
    the client still gets a proper 422 describing the offending field.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)


@app.exception_handler(RequestValidationError)
async def json_safe_validation_handler(request: Request, exc: RequestValidationError):
    """Serve 422s whose payloads are always JSON-serializable (see _json_safe)."""
    errors = exc.errors()
    for err in errors:
        if "input" in err:
            err["input"] = _json_safe(err["input"])
        if "ctx" in err:
            err["ctx"] = _json_safe(err["ctx"])
    return JSONResponse(status_code=422, content={"detail": errors})


app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(projects.router, prefix="/projects", tags=["projects"])
app.include_router(transformations.router, prefix="/projects", tags=["transformations"])
app.include_router(profiling.router, prefix="/projects", tags=["profiling"])
app.include_router(quality.router, prefix="/projects", tags=["quality"])
app.include_router(merges.router, prefix="/projects", tags=["merges"])
app.include_router(project_files.router, prefix="/projects", tags=["project_files"])
app.include_router(visualizations.router, prefix="/projects", tags=["visualizations"])
app.include_router(user_logs.router, prefix="/logs", tags=["user_logs"])
app.include_router(reports.router, prefix="/projects", tags=["reports"])
app.include_router(pipelines.router, prefix="/pipelines", tags=["pipelines"])
app.include_router(jobs.router, tags=["jobs"])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=4200)
