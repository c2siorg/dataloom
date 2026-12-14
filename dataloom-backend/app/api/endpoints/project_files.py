"""Add-file (append) API endpoints.

Lets users grow a project by appending more files: a stateless alignment
preview, the append itself, the project's file inventory, and re-appending an
inventory file whose rows were reverted away.

Each append stores the incoming file immutably and logs an ``addFile``
operation referencing it, so save/revert/undo replay stays correct: every
project state remains reconstructible from the original upload plus the log
chain. The stored files form the inventory (``project_files``) and are never
modified or deleted by data operations.
"""

import shutil
import tempfile
import uuid
from contextlib import suppress
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from app import database, models, schemas
from app.api.dependencies import get_project_or_404, load_project_df, read_project_df
from app.services.append_service import analyze_append, append_dataframes
from app.services.file_service import store_added_file
from app.services.job_service import ensure_no_active_exclusive_job
from app.services.project_service import (
    commit_undoable_change,
    create_project_file,
    get_project_file,
    get_project_files,
)
from app.utils import df_cache
from app.utils.dataset_limits import DatasetTooLarge, read_uploaded_table
from app.utils.logging import get_logger
from app.utils.pandas_helpers import dataframe_to_response, paginate_dataframe, read_table_safe
from app.utils.project_locks import project_write_lock
from app.utils.security import validate_upload_file

logger = get_logger(__name__)

router = APIRouter()


def _read_upload_df(file: UploadFile):
    """Parse an uploaded file into a DataFrame without storing it.

    Writes to a temp file so the format registry can dispatch on the
    extension, then cleans up. Parse failures surface as a clean 400 — a
    malformed upload is a client error, not a server fault.
    """
    suffix = Path(file.filename or "").suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = Path(tmp.name)
    try:
        return read_uploaded_table(tmp_path, use_cache=False)
    except DatasetTooLarge:
        raise
    except HTTPException as e:
        raise HTTPException(status_code=400, detail=f"Could not parse the uploaded {suffix} file.") from e
    finally:
        with suppress(FileNotFoundError):
            tmp_path.unlink()


def _append_and_log_locked(
    db: Session,
    project: models.Project,
    stored_path: str,
    original_filename: str,
    project_file_id: uuid.UUID,
    page: int,
    page_size: int,
) -> dict:
    """Append and commit while the caller holds the project write lock."""
    df = read_project_df(project)
    new_df = read_table_safe(Path(stored_path))
    combined = append_dataframes(df, new_df)

    details = {
        "add_file_params": {
            "file_path": stored_path,
            "project_file_id": str(project_file_id),
            "original_filename": original_filename,
            "rows_added": len(new_df),
        }
    }
    # Writes, logs, and puts the working copy back if logging fails, so it
    # never holds rows that the log chain cannot reproduce.
    commit_undoable_change(db, project, combined, [(schemas.OperationType.addFile, details)])

    response_df, pagination = paginate_dataframe(combined, page, page_size)
    resp = dataframe_to_response(response_df)
    return {
        "filename": project.name,
        "file_path": project.file_path,
        "project_id": project.project_id,
        **resp,
        **pagination,
    }


def _cleanup_stored_file(stored_path: Path) -> None:
    """Invalidate cached DataFrame state and remove an unreferenced stored upload."""
    df_cache.invalidate(stored_path)
    with suppress(FileNotFoundError):
        stored_path.unlink()


def _commit_new_file_append(
    db: Session,
    project: models.Project,
    stored_path: Path,
    original_filename: str,
    page: int,
    page_size: int,
) -> dict:
    """Stage the inventory record and commit the append atomically under the write lock.

    Re-checks for an active exclusive job once the write lock is held so a job
    queued while the upload was streaming or parsing cannot race with the
    append. Delete a failed upload only if its inventory row did not commit.
    """
    project_id = project.project_id
    file_id = None
    try:
        with project_write_lock(project_id):
            if db.scalar(select(models.Project.project_id).where(models.Project.project_id == project_id)) is None:
                raise HTTPException(status_code=404, detail="Project not found")
            ensure_no_active_exclusive_job(db, project_id)
            project_file = create_project_file(
                db,
                project.project_id,
                str(stored_path),
                original_filename,
                commit=False,
            )
            file_id = project_file.id
            return _append_and_log_locked(
                db,
                project,
                str(stored_path),
                original_filename,
                project_file.id,
                page,
                page_size,
            )
    except Exception:
        db.rollback()
        # The response can fail after commit. Keep files referenced by history.
        if file_id is None or get_project_file(db, file_id, project_id) is None:
            _cleanup_stored_file(stored_path)
        raise


def _preview_append(file: UploadFile, project: models.Project) -> dict:
    """Parse an upload and describe how it would align with the working copy.

    Blocking throughout: it parses the upload, waits on the project read lock,
    reads the working copy, and compares the two frames. Callers on the event
    loop must offload it.
    """
    new_df = _read_upload_df(file)
    df = load_project_df(project)
    return analyze_append(df, new_df)


@router.post("/{project_id}/files/preview", response_model=schemas.AppendPreviewResponse)
async def preview_add_file(
    file: UploadFile = File(...),
    project: models.Project = Depends(get_project_or_404),
):
    """Preview how an uploaded file would align with the project's data.

    Stateless: the file is parsed, compared, and discarded. Nothing is stored
    until the client confirms via ``POST /{project_id}/files``.
    """
    await validate_upload_file(file)
    return await run_in_threadpool(_preview_append, file, project)


@router.post("/{project_id}/files", response_model=schemas.ProjectResponse)
async def add_file(
    file: UploadFile = File(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: Session = Depends(database.get_db),
    project: models.Project = Depends(get_project_or_404),
):
    """Append an uploaded file's rows to the project.

    Stores the file in the project's inventory, appends its rows onto the
    working copy (columns unioned, gaps left empty), and logs a replayable
    ``addFile`` operation. Answers 409 while a job is rewriting the project.
    """
    logger.info("Add file request: project=%s, file=%s", project.project_id, file.filename)
    await run_in_threadpool(ensure_no_active_exclusive_job, db, project.project_id)
    await validate_upload_file(file)

    filename = file.filename
    if not filename:
        raise HTTPException(status_code=400, detail="Missing filename")

    try:
        stored_path = await run_in_threadpool(store_added_file, file)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # Validate the stored file parses, within the size limits, before recording anything.
    try:
        await run_in_threadpool(read_uploaded_table, stored_path)
    except HTTPException as e:
        _cleanup_stored_file(stored_path)
        ext = Path(filename).suffix.lower()
        if e.status_code >= 500:
            raise HTTPException(status_code=400, detail=f"Could not parse the uploaded {ext} file.") from e
        raise
    except Exception:
        _cleanup_stored_file(stored_path)
        raise

    # _commit_new_file_append blocks on the project write lock, stages
    # ProjectFile, and commits atomically with the working-copy update.
    return await run_in_threadpool(_commit_new_file_append, db, project, stored_path, filename, page, page_size)


@router.get("/{project_id}/files", response_model=list[schemas.ProjectFileResponse])
def list_project_files(
    db: Session = Depends(database.get_db),
    project: models.Project = Depends(get_project_or_404),
):
    """List the project's file inventory (files added after the initial upload)."""
    return get_project_files(db, project.project_id)


@router.post("/{project_id}/files/{file_id}/append", response_model=schemas.ProjectResponse)
def reappend_project_file(
    file_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: Session = Depends(database.get_db),
    project: models.Project = Depends(get_project_or_404),
):
    """Append an inventory file's rows to the project again.

    For restoring a file whose rows were removed by revert/undo — the stored
    file is immutable, so the append is identical to the original one. Answers
    409 while a job is rewriting the project.
    """
    ensure_no_active_exclusive_job(db, project.project_id)
    with project_write_lock(project.project_id):
        ensure_no_active_exclusive_job(db, project.project_id)
        project_file = get_project_file(db, file_id, project.project_id)
        if project_file is None:
            raise HTTPException(status_code=404, detail="Project file not found")
        if not Path(project_file.file_path).exists():
            raise HTTPException(status_code=404, detail="Stored file is missing from disk")

        return _append_and_log_locked(
            db,
            project,
            project_file.file_path,
            project_file.original_filename,
            project_file.id,
            page,
            page_size,
        )
