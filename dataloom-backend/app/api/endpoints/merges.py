"""Relational dataset merging API endpoints.

Enables horizontal joining of a project's dataset with another project in the
workspace or with an uploaded file: pre-join alignment analysis (match rates,
cardinality, Cartesian warnings, unmatched key samples), interactive preview,
and transactional merge commit with full undo/redo integration.
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app import database, models, schemas
from app.api.dependencies import (
    fetch_owned_project,
    get_current_user,
    get_project_or_404,
    load_project_df,
    read_project_df,
)
from app.services.file_service import store_added_file
from app.services.job_service import ensure_no_active_exclusive_job
from app.services.merge_service import MergeError, analyze_merge, merge_dataframes
from app.services.project_service import commit_undoable_change, create_project_file
from app.utils.dataset_limits import DatasetTooLarge, read_uploaded_table
from app.utils.logging import get_logger
from app.utils.pandas_helpers import (
    dataframe_to_response,
    paginate_dataframe,
    save_table_safe,
)
from app.utils.project_locks import project_read_lock, project_write_lock
from app.utils.security import resolve_upload_path, sanitize_filename, validate_upload_file

logger = get_logger(__name__)

router = APIRouter()


def _format_project_response(project: models.Project, df, page: int, page_size: int) -> dict:
    """Format a DataFrame and pagination parameters into a ProjectResponse payload."""
    response_df, pagination = paginate_dataframe(df, page, page_size)
    resp = dataframe_to_response(response_df)
    return {
        "filename": project.name,
        "file_path": str(project.file_path),
        "project_id": project.project_id,
        **resp,
        **pagination,
    }


@contextmanager
def _project_merge_locks(left_id: uuid.UUID, right_id: uuid.UUID) -> Iterator[None]:
    """Acquire left write lock and (when distinct) right read lock in UUID order.

    Ordering locks by project ID prevents ABBA deadlocks on concurrent opposite-direction
    merges, while acquiring only the write lock on self-merges prevents self-deadlock on the
    non-reentrant per-project RW lock.
    """
    if left_id == right_id:
        with project_write_lock(left_id):
            yield
        return

    locks = sorted(
        [(left_id, project_write_lock), (right_id, project_read_lock)],
        key=lambda item: item[0],
    )
    with ExitStack() as stack:
        for pid, lock_fn in locks:
            stack.enter_context(lock_fn(pid))
        yield


def _persist_merge_commit(
    db: Session,
    project: models.Project,
    merged_df,
    stored_path: Path,
    original_filename: str,
    merge_params: dict,
    extra_details: dict,
) -> None:
    """Stage ProjectFile and commit merge atomically, removing stored_path on any failure."""
    try:
        project_file = create_project_file(
            db,
            project.project_id,
            str(stored_path),
            original_filename,
            commit=False,
        )
        action_details = {
            "merge_params": merge_params,
            **extra_details,
            "project_file_id": str(project_file.id),
            "file_path": str(stored_path),
            "result_rows": len(merged_df),
        }
        commit_undoable_change(
            db,
            project,
            merged_df,
            [(schemas.OperationType.mergeDataset, action_details)],
        )
    except Exception:
        db.rollback()
        with suppress(FileNotFoundError):
            stored_path.unlink()
        raise


def _read_upload_df(file: UploadFile):
    """Parse an uploaded file into a temporary DataFrame without storing it."""
    file.file.seek(0)
    suffix = Path(file.filename or "data.csv").suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = Path(tmp.name)
    try:
        return read_uploaded_table(tmp_path, use_cache=False)
    except DatasetTooLarge:
        raise
    except HTTPException as e:
        raise HTTPException(status_code=400, detail=f"Could not parse uploaded {suffix} file: {e.detail}") from e
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not parse uploaded {suffix} file: {e}") from e
    finally:
        with suppress(FileNotFoundError):
            tmp_path.unlink()


@router.post(
    "/{project_id}/merge/analyze",
    response_model=schemas.MergeAnalysisResponse,
    summary="Analyze alignment for a join with another project",
)
def analyze_project_merge(
    project_id: uuid.UUID,
    request: schemas.MergeAnalyzeRequest,
    project: models.Project = Depends(get_project_or_404),
    db: Session = Depends(database.get_db),
    user: models.User = Depends(get_current_user),
):
    """Stateless diagnostic analysis comparing current project with another project on join keys."""
    # Ensure target project exists and belongs to the same user
    target_project = fetch_owned_project(db, request.target_project_id, user)

    left_df = load_project_df(project)
    right_df = load_project_df(target_project)

    try:
        return analyze_merge(
            left_df,
            right_df,
            left_on=request.left_on,
            right_on=request.right_on,
            how=request.how,
            suffixes=request.suffixes,
        )
    except MergeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _parse_form_keys(key_str: str | None) -> list[str] | None:
    """Parse comma-delimited form input into a clean list of key column names."""
    if not key_str:
        return None
    keys = [k.strip() for k in key_str.split(",") if k.strip()]
    return keys if keys else None


def _validate_form_suffixes(suffix_left: str, suffix_right: str) -> tuple[str, str]:
    """Validate suffix form fields the same way MergeExecuteRequest does.

    Form endpoints cannot reuse the pydantic validator directly, so a bad pair
    becomes a 400 instead of a pandas failure deeper in the merge (HTTP 500).
    """
    try:
        return schemas.validate_merge_suffixes((suffix_left, suffix_right))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post(
    "/{project_id}/merge/analyze-file",
    response_model=schemas.MergeAnalysisResponse,
    summary="Analyze alignment for a join with an uploaded file",
)
async def analyze_file_merge(
    project_id: uuid.UUID,
    file: UploadFile = File(...),
    left_on: str = Form(""),
    right_on: str = Form(""),
    how: schemas.JoinType = Form(schemas.JoinType.inner),
    suffix_left: str = Form("_left"),
    suffix_right: str = Form("_right"),
    project: models.Project = Depends(get_project_or_404),
):
    """Stateless diagnostic analysis comparing current project with an uploaded file on join keys."""
    await validate_upload_file(file)
    right_df = await run_in_threadpool(_read_upload_df, file)
    left_df = await run_in_threadpool(load_project_df, project)

    left_keys = _parse_form_keys(left_on)
    right_keys = _parse_form_keys(right_on)
    suffixes = _validate_form_suffixes(suffix_left, suffix_right)

    try:
        return await run_in_threadpool(
            analyze_merge,
            left_df,
            right_df,
            left_on=left_keys,
            right_on=right_keys,
            how=how,
            suffixes=suffixes,
        )
    except MergeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post(
    "/{project_id}/merge",
    response_model=schemas.ProjectResponse,
    summary="Execute or preview a merge with another project",
)
def execute_project_merge(
    project_id: uuid.UUID,
    request: schemas.MergeExecuteRequest,
    preview: bool = Query(True, description="Preview merge without committing"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    project: models.Project = Depends(get_project_or_404),
    db: Session = Depends(database.get_db),
    user: models.User = Depends(get_current_user),
):
    """Execute a relational join between two projects.

    When ``preview=True``, returns paginated result without modifying the project.
    When ``preview=False``, rejects if an exclusive job is active, acquires deterministic
    project locks, commits an undoable change, logs the ``mergeDataset`` action in
    user_logs, and updates the working file.
    """
    target_project = fetch_owned_project(db, request.target_project_id, user)

    if preview:
        left_df = load_project_df(project)
        right_df = load_project_df(target_project)
        try:
            merged_df = merge_dataframes(
                left_df,
                right_df,
                left_on=request.left_on,
                right_on=request.right_on,
                how=request.how,
                suffixes=request.suffixes,
                max_rows_limit=request.max_rows_limit,
            )
        except MergeError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        return _format_project_response(project, merged_df, page=page, page_size=page_size)

    ensure_no_active_exclusive_job(db, project.project_id)
    # Commit execution under deterministic project locks
    with _project_merge_locks(project.project_id, target_project.project_id):
        left_df = read_project_df(project)
        is_self_merge = target_project.project_id == project.project_id
        right_df = left_df.copy() if is_self_merge else read_project_df(target_project)
        try:
            merged_df = merge_dataframes(
                left_df,
                right_df,
                left_on=request.left_on,
                right_on=request.right_on,
                how=request.how,
                suffixes=request.suffixes,
                max_rows_limit=request.max_rows_limit,
            )
        except MergeError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # Snapshot right_df to an immutable file in upload_dir so future mutations to target_project
        # cannot alter replay during undo/redo or pipeline execution.
        clean_target_name = sanitize_filename(f"{target_project.name}_merged.csv")
        snapshot_filename = f"{uuid.uuid4().hex}_{clean_target_name}"
        snapshot_path = resolve_upload_path(snapshot_filename)
        try:
            save_table_safe(right_df, snapshot_path)
        except Exception:
            with suppress(FileNotFoundError):
                snapshot_path.unlink()
            raise

        how_str = request.how.value if hasattr(request.how, "value") else str(request.how)
        merge_params = {
            "target": target_project.name,
            "how": how_str,
            "left_on": request.left_on,
            "right_on": request.right_on,
            "suffixes": list(request.suffixes),
        }
        extra_details = {
            "target_project_id": str(request.target_project_id),
            "target_project_name": target_project.name,
            "max_rows_limit": request.max_rows_limit,
        }
        _persist_merge_commit(
            db,
            project,
            merged_df,
            snapshot_path,
            f"{target_project.name}.csv",
            merge_params,
            extra_details,
        )

        return _format_project_response(project, merged_df, page=page, page_size=page_size)


def _commit_file_merge(
    db: Session,
    project: models.Project,
    file: UploadFile,
    right_df,
    left_keys: list[str] | None,
    right_keys: list[str] | None,
    how: schemas.JoinType,
    suffixes: tuple[str, str],
    page: int,
    page_size: int,
) -> dict:
    """Commit file merge under write lock, creating inventory and log entries only after merge validation."""
    with project_write_lock(project.project_id):
        left_df = read_project_df(project)
        try:
            merged_df = merge_dataframes(
                left_df,
                right_df,
                left_on=left_keys,
                right_on=right_keys,
                how=how,
                suffixes=suffixes,
            )
        except MergeError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # Only after merge succeeds do we store the uploaded file and create DB records
        file.file.seek(0)
        try:
            stored_path = store_added_file(file)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        how_str = how.value if hasattr(how, "value") else str(how)
        original_filename = file.filename or "merged_file.csv"
        merge_params = {
            "file": original_filename,
            "how": how_str,
            "left_on": left_keys,
            "right_on": right_keys,
            "suffixes": list(suffixes),
        }
        extra_details = {
            "filename": file.filename,
        }
        _persist_merge_commit(
            db,
            project,
            merged_df,
            stored_path,
            original_filename,
            merge_params,
            extra_details,
        )

        return _format_project_response(project, merged_df, page=page, page_size=page_size)


@router.post(
    "/{project_id}/merge/file",
    response_model=schemas.ProjectResponse,
    summary="Merge an uploaded file directly into the project",
)
async def execute_file_merge(
    project_id: uuid.UUID,
    file: UploadFile = File(...),
    left_on: str = Form(""),
    right_on: str = Form(""),
    how: schemas.JoinType = Form(schemas.JoinType.inner),
    suffix_left: str = Form("_left"),
    suffix_right: str = Form("_right"),
    preview: bool = Query(True, description="Preview merge without committing"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    project: models.Project = Depends(get_project_or_404),
    db: Session = Depends(database.get_db),
):
    """Merge an uploaded file directly into the current project.

    When ``preview=True``, returns the joined dataset without saving the file or modifying state.
    When ``preview=False``, rejects if an exclusive job is active, acquires project write lock,
    validates the merge, saves the file in inventory, updates the dataset, and logs an undoable change.
    """
    if not preview:
        await run_in_threadpool(ensure_no_active_exclusive_job, db, project.project_id)
    await validate_upload_file(file)
    right_df = await run_in_threadpool(_read_upload_df, file)
    left_keys = _parse_form_keys(left_on)
    right_keys = _parse_form_keys(right_on)
    suffixes = _validate_form_suffixes(suffix_left, suffix_right)

    if preview:
        left_df = await run_in_threadpool(load_project_df, project)
        try:
            merged_df = await run_in_threadpool(
                merge_dataframes,
                left_df,
                right_df,
                left_on=left_keys,
                right_on=right_keys,
                how=how,
                suffixes=suffixes,
            )
        except MergeError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        return _format_project_response(project, merged_df, page=page, page_size=page_size)

    return await run_in_threadpool(
        _commit_file_merge,
        db,
        project,
        file,
        right_df,
        left_keys,
        right_keys,
        how,
        suffixes,
        page,
        page_size,
    )
