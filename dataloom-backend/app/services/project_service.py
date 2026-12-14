"""Database operations for projects, logs, and checkpoints."""

import shutil
import tempfile
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from app import models
from app.config import get_settings
from app.services import replay_service, report_service, transformation_service
from app.services.file_service import (
    get_original_path,
    restore_original,
    restore_snapshot,
    snapshot_exists,
    take_checkpoint_snapshot,
    take_snapshot,
    unlink_snapshots,
)
from app.utils.logging import get_logger
from app.utils.pandas_helpers import (
    dataframe_to_response,
    paginate_dataframe,
    read_table_safe,
    save_table_safe,
)

logger = get_logger(__name__)


def create_project(
    db: Session,
    name: str,
    file_path: str,
    description: str,
    owner_id: uuid.UUID,
) -> models.Project:
    """Create a new project record in the database.

    Args:
        db: Database session.
        name: Project name.
        file_path: Path to the working copy CSV.
        description: Project description.
        owner_id: User that owns the project.

    Returns:
        The created Project model instance.
    """
    project = models.Project(owner_id=owner_id, name=name, file_path=file_path, description=description)
    db.add(project)
    db.commit()
    db.refresh(project)
    logger.info("Created project: id=%s, name=%s", project.project_id, name)
    return project


def create_project_file(
    db: Session,
    project_id: uuid.UUID,
    file_path: str,
    original_filename: str,
    *,
    commit: bool = True,
) -> models.ProjectFile:
    """Record an added file in a project's inventory.

    Args:
        db: Database session.
        project_id: The project the file was added to.
        file_path: Path to the stored immutable file.
        original_filename: The filename as uploaded by the user.
        commit: Whether to commit immediately; callers inside a larger
            unit of work pass ``False`` to flush instead.

    Returns:
        The created ProjectFile model instance.
    """
    project_file = models.ProjectFile(
        project_id=project_id,
        file_path=file_path,
        original_filename=original_filename,
    )
    db.add(project_file)
    if commit:
        db.commit()
        db.refresh(project_file)
    else:
        db.flush()
    logger.info("Added project file: id=%s, project_id=%s, name=%s", project_file.id, project_id, original_filename)
    return project_file


def get_project_files(db: Session, project_id: uuid.UUID) -> list[models.ProjectFile]:
    """Fetch a project's file inventory ordered by upload time ascending.

    Args:
        db: Database session.
        project_id: The project to query.

    Returns:
        List of ProjectFile model instances.
    """
    return (
        db.query(models.ProjectFile)
        .filter(models.ProjectFile.project_id == project_id)
        .order_by(models.ProjectFile.uploaded_at)
        .all()
    )


def get_project_file(db: Session, file_id: uuid.UUID, project_id: uuid.UUID) -> models.ProjectFile | None:
    """Fetch a single inventory file scoped to a project.

    Args:
        db: Database session.
        file_id: The inventory file primary key.
        project_id: The project the file must belong to.

    Returns:
        The ProjectFile model instance, or None if not found in this project.
    """
    return (
        db.query(models.ProjectFile)
        .filter(
            models.ProjectFile.id == file_id,
            models.ProjectFile.project_id == project_id,
        )
        .first()
    )


def get_recent_projects(db: Session, owner_id: uuid.UUID, limit: int = 3) -> list[models.Project]:
    """Fetch a user's most recently modified projects.

    Args:
        db: Database session.
        owner_id: Restrict results to projects owned by this user.
        limit: Maximum number of projects to return.

    Returns:
        List of Project model instances ordered by last_modified desc.
    """
    return (
        db.query(models.Project)
        .filter(models.Project.owner_id == owner_id)
        .order_by(models.Project.last_modified.desc())
        .limit(limit)
        .all()
    )


def delete_project(db: Session, project: models.Project) -> None:
    """Delete a project record from the database.

    Checkpoints are deleted before the log, because a checkpoint's position
    points at a log row and the foreign key would otherwise reject the log
    delete. Snapshot files are the caller's to remove, after this commits.

    Args:
        db: Database session.
        project: The Project model instance to delete.
    """
    project_id = project.project_id
    project_name = project.name

    try:
        deleted_checkpoints = (
            db.query(models.Checkpoint)
            .filter(models.Checkpoint.project_id == project_id)
            .delete(synchronize_session=False)
        )
        deleted_logs = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == project_id)
            .delete(synchronize_session=False)
        )
        deleted_steps = (
            db.query(models.UndoStep).filter(models.UndoStep.project_id == project_id).delete(synchronize_session=False)
        )
        deleted_files = (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == project_id)
            .delete(synchronize_session=False)
        )
        # Explicit rather than left to the FK cascade, which SQLite does not enforce.
        deleted_jobs = (
            db.query(models.Job).filter(models.Job.project_id == project_id).delete(synchronize_session=False)
        )
        deleted_projects = (
            db.query(models.Project).filter(models.Project.project_id == project_id).delete(synchronize_session=False)
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Failed to delete project database records: id=%s, name=%s", project_id, project_name)
        raise

    if deleted_projects == 0:
        logger.warning("Project delete matched no project row: id=%s, name=%s", project_id, project_name)

    logger.info(
        "Deleted project: id=%s, name=%s, projects=%d, logs=%d, undo_steps=%d, checkpoints=%d, files=%d, jobs=%d",
        project_id,
        project_name,
        deleted_projects,
        deleted_logs,
        deleted_steps,
        deleted_checkpoints,
        deleted_files,
        deleted_jobs,
    )


def _add_log_rows(
    db: Session,
    project_id: uuid.UUID,
    entries: Sequence[tuple[str, dict]],
    undo_step_id: int | None = None,
) -> None:
    """Stage change-log rows for ``entries``, in order, without committing."""
    for operation_type, details in entries:
        db.add(
            models.ProjectChangeLog(
                project_id=project_id,
                action_type=operation_type,
                action_details=details,
                undo_step_id=undo_step_id,
            )
        )


def _touch_project(db: Session, project_id: uuid.UUID) -> None:
    """Stage a ``last_modified`` bump for the project, without committing."""
    project = db.query(models.Project).filter(models.Project.project_id == project_id).first()
    if project:
        project.last_modified = datetime.now(UTC)
        db.add(project)


def log_transformations(db: Session, project_id: uuid.UUID, entries: Sequence[tuple[str, dict]]) -> None:
    """Record transformation actions in the change log, in one commit.

    A pipeline run logs a whole sequence at once, so the project is touched once
    and the rows land together rather than one commit per step. The rows belong
    to no undo step; logged write paths go through :func:`commit_undoable_change`.

    Args:
        db: Database session.
        project_id: The project that was transformed.
        entries: The ``(operation_type, details)`` pairs to record, in order.
    """
    _add_log_rows(db, project_id, entries)
    _touch_project(db, project_id)
    db.commit()
    logger.debug(
        "Logged transformations: project_id=%s, types=%s",
        project_id,
        [operation_type for operation_type, _ in entries],
    )


def log_transformation(db: Session, project_id: uuid.UUID, operation_type: str, details: dict) -> None:
    """Record a single transformation action in the change log.

    Args:
        db: Database session.
        project_id: The project that was transformed.
        operation_type: The type of operation performed.
        details: Full transformation parameters as a dict.
    """
    log_transformations(db, project_id, [(operation_type, details)])


def commit_undoable_change(
    db: Session,
    project: models.Project,
    result_df: pd.DataFrame,
    entries: Sequence[tuple[str, dict]],
) -> None:
    """Write a transformed working copy and log it as one undo step.

    Every logged write path (a transform, a pipeline Run, a file append) comes
    through here, so one user action is one undo step however many change-log
    rows it produces. The working copy is snapshotted before it is written:
    undo restores that snapshot instead of replaying the change log, and the
    same snapshot compensates the write if logging fails, restoring the exact
    bytes rather than re-serializing a DataFrame.

    A new step discards the redo stack, and pre-change snapshots past
    ``undo_snapshot_limit`` are evicted. Their files are deleted only after the
    commit that stops referencing them succeeds, so a crash can orphan a file
    but never delete one still in use.

    Must run under the project's write lock.

    Args:
        db: Database session.
        project: The project being changed.
        result_df: The new data for the working copy.
        entries: The ``(action_type, action_details)`` pairs to log, in order.

    Raises:
        Exception: Re-raises whatever the write or the commit failed with,
            after putting the working copy back and rolling back.
    """
    project_id = project.project_id
    working_path = project.file_path
    before_path = take_snapshot(project_id, working_path)
    try:
        save_table_safe(result_df, working_path)
        stale_paths = discard_redo_stack(db, project_id)
        step = models.UndoStep(
            project_id=project_id,
            status=models.UNDO_STEP_DONE,
            entries=[{"action_type": action_type, "action_details": details} for action_type, details in entries],
            before_path=before_path,
        )
        db.add(step)
        db.flush()
        _add_log_rows(db, project_id, entries, undo_step_id=step.id)
        _touch_project(db, project_id)
        stale_paths += enforce_undo_retention(db, project_id)
        db.commit()
    except Exception:
        restored = restore_after_failure(before_path, working_path, project_id)
        db.rollback()
        if restored:
            unlink_snapshots([before_path])
        raise
    unlink_snapshots(stale_paths)


def restore_after_failure(snapshot_path: str, working_path: str, project_id: uuid.UUID) -> bool:
    """Put the working copy back from a snapshot after a failed change.

    Called while another exception is propagating, so a failure here is logged
    rather than raised, and the snapshot is left on disk: it is then the only
    copy of the data the working copy should hold.

    Args:
        snapshot_path: The snapshot holding the pre-change bytes.
        working_path: The project's working copy.
        project_id: The project, for the log line.

    Returns:
        True if the working copy was restored.
    """
    try:
        restore_snapshot(snapshot_path, working_path)
    except Exception:
        logger.exception("Failed to restore working copy from its snapshot: project_id=%s", project_id)
        return False
    return True


def discard_redo_stack(db: Session, project_id: uuid.UUID) -> list[str]:
    """Stage deletion of the project's undone steps; return their snapshot files.

    Undone steps have no change-log rows (undo deleted them), so nothing
    references them.
    """
    steps = (
        db.query(models.UndoStep)
        .filter(
            models.UndoStep.project_id == project_id,
            models.UndoStep.status == models.UNDO_STEP_UNDONE,
        )
        .all()
    )
    for step in steps:
        db.delete(step)
    return _snapshot_paths(steps)


def _snapshot_paths(steps: Sequence[models.UndoStep]) -> list[str]:
    return [path for step in steps for path in (step.before_path, step.after_path) if path]


def enforce_undo_retention(db: Session, project_id: uuid.UUID) -> list[str]:
    """Evict pre-change snapshots past ``undo_snapshot_limit``, oldest first.

    Only done steps count: an undone step on the redo stack needs its snapshot
    to redo safely. An evicted step stays undoable; undo falls back to replaying
    the change log for it. Does not commit.

    Args:
        db: Database session.
        project_id: The project to trim.

    Returns:
        The evicted snapshot files, to delete once the caller has committed.
    """
    limit = get_settings().undo_snapshot_limit
    steps = (
        db.query(models.UndoStep)
        .filter(
            models.UndoStep.project_id == project_id,
            models.UndoStep.status == models.UNDO_STEP_DONE,
            models.UndoStep.before_path.is_not(None),
        )
        .order_by(models.UndoStep.id.desc())
        .all()
    )
    evicted = []
    for step in steps[limit:]:
        evicted.append(step.before_path)
        step.before_path = None
    return evicted


def discard_undo_history(db: Session, project_id: uuid.UUID) -> list[str]:
    """Stage deletion of every undo step for a project; return their snapshot files.

    Save and Revert end the unsaved stretch that undo and redo cover. Change-log
    rows are unlinked explicitly rather than through the FK's ``SET NULL``, which
    SQLite does not enforce. Does not commit; the caller's commit covers it.

    Args:
        db: Database session.
        project_id: The project whose undo history to clear.

    Returns:
        The snapshot files to delete once the caller has committed.
    """
    steps = db.query(models.UndoStep).filter(models.UndoStep.project_id == project_id).all()
    if not steps:
        return []
    db.query(models.ProjectChangeLog).filter(
        models.ProjectChangeLog.project_id == project_id,
        models.ProjectChangeLog.undo_step_id.is_not(None),
    ).update({"undo_step_id": None}, synchronize_session=False)
    for step in steps:
        db.delete(step)
    db.flush()
    return _snapshot_paths(steps)


def get_undo_state(db: Session, project_id: uuid.UUID) -> dict[str, bool]:
    """Report whether Undo and Redo currently have anything to act on.

    Args:
        db: Database session.
        project_id: The project to query.

    Returns:
        ``{"can_undo", "can_redo"}``: an unsaved change-log row exists, and an
        undone step exists.
    """
    can_undo = (
        db.query(models.ProjectChangeLog.change_log_id)
        .filter(
            models.ProjectChangeLog.project_id == project_id,
            models.ProjectChangeLog.applied.is_(False),
        )
        .first()
        is not None
    )
    can_redo = get_redo_step(db, project_id) is not None
    return {"can_undo": can_undo, "can_redo": can_redo}


def get_redo_step(db: Session, project_id: uuid.UUID) -> models.UndoStep | None:
    """Return the step Redo would restore: the most recently undone one."""
    return (
        db.query(models.UndoStep)
        .filter(
            models.UndoStep.project_id == project_id,
            models.UndoStep.status == models.UNDO_STEP_UNDONE,
        )
        .order_by(models.UndoStep.undone_seq.desc())
        .first()
    )


def mark_step_undone(db: Session, step: models.UndoStep, after_path: str) -> None:
    """Stage moving a step onto the top of the redo stack, without committing.

    Deletes the step's change-log rows (undone work is not applied work) and
    records the snapshot redo will restore.
    """
    # "fetch" also drops the deleted rows from the session, so the caller's
    # handle on the row it just undid cannot be flushed back.
    db.query(models.ProjectChangeLog).filter(models.ProjectChangeLog.undo_step_id == step.id).delete(
        synchronize_session="fetch"
    )
    top = (
        db.query(sa.func.max(models.UndoStep.undone_seq)).filter(models.UndoStep.project_id == step.project_id).scalar()
    )
    step.status = models.UNDO_STEP_UNDONE
    step.after_path = after_path
    step.undone_seq = (top or 0) + 1
    _touch_project(db, step.project_id)


def mark_step_redone(db: Session, step: models.UndoStep) -> None:
    """Stage re-applying a step, without committing.

    Re-inserts its change-log rows in their original order, as unsaved rows.
    """
    entries = [(entry["action_type"], entry["action_details"]) for entry in step.entries]
    _add_log_rows(db, step.project_id, entries, undo_step_id=step.id)
    step.status = models.UNDO_STEP_DONE
    step.after_path = None
    step.undone_seq = None
    _touch_project(db, step.project_id)


def create_checkpoint(
    db: Session,
    project_id: uuid.UUID,
    message: str,
    working_path: str | None = None,
) -> models.Checkpoint:
    """Create a save checkpoint that points at the current end of the log.

    The checkpoint records *where* in the change log the user's data is, it
    does not claim the rows: restoring it replays the log up to
    ``log_position``, so a checkpoint that only says how far the log has been
    replayed cannot be invalidated by a later save, revert or delete.

    With ``working_path``, the checkpoint also keeps a byte copy of the working
    copy (see :func:`load_checkpoint_state`). A save does not rewrite the
    working copy, so the copy is exactly the data being saved. Copies beyond
    ``checkpoint_snapshot_limit`` are dropped, oldest first, and their
    checkpoints go back to restoring by replay. The caller holds the project's
    write lock.

    Args:
        db: Database session.
        project_id: The project to checkpoint.
        message: Commit message describing the save point.
        working_path: The project's working copy, to keep a copy of. ``None``
            records the position only.

    Returns:
        The created Checkpoint model instance.
    """
    limit = get_settings().checkpoint_snapshot_limit
    snapshot_path = None
    if working_path and limit > 0:
        try:
            snapshot_path = take_checkpoint_snapshot(project_id, working_path)
        except OSError:
            # The save still succeeds; this checkpoint restores by replay, as
            # checkpoints did before they kept a copy.
            logger.exception("Failed to copy the working copy for a checkpoint: project_id=%s", project_id)

    try:
        checkpoint = models.Checkpoint(project_id=project_id, message=message, snapshot_path=snapshot_path)
        db.add(checkpoint)
        db.flush()  # Assigns ID before the position is resolved

        # Mark all unapplied logs as applied: what was unsaved is now saved work.
        logs = (
            db.query(models.ProjectChangeLog)
            .filter(
                models.ProjectChangeLog.project_id == project_id,
                models.ProjectChangeLog.applied == False,  # noqa: E712
            )
            .all()
        )

        for log in logs:
            log.applied = True

        # The save covers every row the log holds, so it points at the last one.
        # NULL means the log was still empty and the checkpoint holds the original
        # file. Rows deleted by undo leave gaps, which is harmless: replaying up to
        # a gap replays exactly the rows that survive below it.
        checkpoint.log_position = (
            db.query(sa.func.max(models.ProjectChangeLog.change_log_id))
            .filter(models.ProjectChangeLog.project_id == project_id)
            .scalar()
        )

        evicted_snapshots = _evict_checkpoint_snapshots(db, project_id, keep=checkpoint, limit=limit)

        project = db.query(models.Project).filter(models.Project.project_id == project_id).first()

        if project:
            project.last_modified = datetime.now(UTC)

        db.commit()
    except Exception:
        db.rollback()
        if snapshot_path is not None:
            unlink_snapshots([snapshot_path])
        raise

    # Only after the commit that stopped referencing them.
    unlink_snapshots(evicted_snapshots)
    logger.info(
        "Checkpoint created: id=%s, project_id=%s, log_position=%s, logs_applied=%d, snapshot=%s",
        checkpoint.id,
        project_id,
        checkpoint.log_position,
        len(logs),
        snapshot_path is not None,
    )
    return checkpoint


def _evict_checkpoint_snapshots(
    db: Session,
    project_id: uuid.UUID,
    keep: models.Checkpoint,
    limit: int,
) -> list[str]:
    """Drop checkpoint snapshots beyond ``limit``, newest kept, ``keep`` always kept.

    Clears ``snapshot_path`` on the evicted checkpoints, which then restore by
    replay, and returns their files for the caller to delete after the commit.
    Does not commit.
    """
    with_snapshots = (
        db.query(models.Checkpoint)
        .filter(
            models.Checkpoint.project_id == project_id,
            models.Checkpoint.snapshot_path.is_not(None),
            models.Checkpoint.id != keep.id,
        )
        .all()
    )
    # created_at has one-second resolution, so the log position breaks ties.
    with_snapshots.sort(
        key=lambda cp: (cp.created_at or datetime.min, cp.log_position or 0),
        reverse=True,
    )
    room = max(limit - (1 if keep.snapshot_path else 0), 0)
    evicted = []
    for checkpoint in with_snapshots[room:]:
        evicted.append(checkpoint.snapshot_path)
        checkpoint.snapshot_path = None
    return evicted


def _revert_target(db: Session, project_id: uuid.UUID, checkpoint_id: uuid.UUID | None) -> models.Checkpoint | None:
    """The checkpoint a revert lands on, or None for the original upload.

    Raises:
        HTTPException: 404 if the checkpoint does not belong to the project.
    """
    if checkpoint_id is None:
        return None

    checkpoint = (
        db.query(models.Checkpoint)
        .filter(
            models.Checkpoint.id == checkpoint_id,
            models.Checkpoint.project_id == project_id,
        )
        .first()
    )
    if not checkpoint:
        raise HTTPException(status_code=404, detail="Checkpoint not found")
    return checkpoint


def usable_checkpoint_snapshot(checkpoint: models.Checkpoint | None) -> str | None:
    """The checkpoint's snapshot file, if it has one that is still on disk."""
    if checkpoint is None or not snapshot_exists(checkpoint.snapshot_path):
        return None
    return checkpoint.snapshot_path


def load_checkpoint_state(
    db: Session,
    project: models.Project,
    checkpoint: models.Checkpoint | None,
    on_step: Callable[[int, int, str], None] | None = None,
) -> pd.DataFrame:
    """Return the data a checkpoint saved, or the original upload for ``None``.

    A checkpoint with a snapshot file is read from that file: it holds the bytes
    the user saved, so it cannot differ from them. Without one (saved before
    checkpoints kept a copy, or evicted by ``checkpoint_snapshot_limit``), the
    data is rebuilt by replaying the change log onto the original upload up to
    the checkpoint's position.

    Args:
        db: Database session.
        project: The checkpoint's project.
        checkpoint: The checkpoint, or None for the original upload.
        on_step: Optional progress hook, as in
            :func:`replay_service.replay_log_rows`. Reading a snapshot reports
            one step. Whatever it raises propagates.
    """
    snapshot_path = usable_checkpoint_snapshot(checkpoint)
    if snapshot_path is not None:
        if on_step is not None:
            on_step(0, 1, "Restore checkpoint")
        return read_table_safe(snapshot_path)

    return replay_service.restore_checkpoint_state(
        db,
        project.project_id,
        get_original_path(project.file_path),
        checkpoint.log_position if checkpoint is not None else None,
        on_step=on_step,
    )


def revert_project(
    db: Session,
    project: models.Project,
    checkpoint_id: uuid.UUID | None,
    *,
    on_step: Callable[[int, int, str], None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> pd.DataFrame:
    """Put a project's working copy back to a checkpoint, or to the original upload.

    A checkpoint that kept a snapshot file is restored from it byte for byte.
    One without (see :func:`load_checkpoint_state`) is rebuilt from the original
    file by replaying the change log up to the position the checkpoint points
    at; a revert row in the log replays as the state it restored, so the result
    is the data that was there even when later checkpoints were saved, deleted
    or rewound. Without a checkpoint, the original upload is restored.

    Unapplied logs are cleared and the revert is appended to the log as a row of
    its own, so a later save cannot re-apply stale transformations on top of the
    reverted data. The caller holds the project's write lock.

    The replay runs in memory and the project is written once, at the end, so
    anything ``on_step`` or ``before_commit`` raises leaves the project exactly
    as it was.

    Args:
        db: Database session.
        project: The project to revert.
        checkpoint_id: The checkpoint to revert to, or None for the original.
        on_step: Optional hook called before replaying log ``index`` of
            ``total``, with the Operation's label. Whatever it raises propagates.
        before_commit: Optional hook called after the replay and before the
            first write.

    Returns:
        The reverted DataFrame.

    Raises:
        HTTPException: 404 if the checkpoint does not belong to the project, or
            whatever reading the original file raises.
    """
    project_id = project.project_id
    checkpoint = _revert_target(db, project_id, checkpoint_id)
    target_position = checkpoint.log_position if checkpoint is not None else None
    snapshot_path = usable_checkpoint_snapshot(checkpoint)
    df = load_checkpoint_state(db, project, checkpoint, on_step=on_step)
    # Data restored from a snapshot can differ from what a replay of the log
    # produces; record what was restored, so a later replay that has lost the
    # snapshot can tell (see replay_service).
    restored_digest = replay_service.state_digest(df) if snapshot_path is not None else None

    if before_commit is not None:
        before_commit()

    working_path = Path(project.file_path)
    # Same format: swap the snapshot's bytes in. Otherwise (the working copy's
    # format changed since the save) write the frame read from it.
    restore_bytes = snapshot_path is not None and Path(snapshot_path).suffix == working_path.suffix
    with tempfile.NamedTemporaryFile(
        dir=working_path.parent,
        prefix=".revert-backup-",
        suffix=working_path.suffix,
        delete=False,
    ) as backup_file:
        backup_path = Path(backup_file.name)

    try:
        shutil.copy2(working_path, backup_path)
        if restore_bytes:
            restore_snapshot(snapshot_path, project.file_path)
        else:
            save_table_safe(df, project.file_path)

        # Records the revert as the log row that makes the rewrite reproducible,
        # clears the unapplied rows it just discarded and commits.
        log_revert(db, project_id, checkpoint_id, target_position, restored_digest=restored_digest)
    except Exception:
        db.rollback()
        try:
            restore_original(str(backup_path), str(working_path))
        except Exception:
            logger.exception(
                "Failed to restore working file after revert transaction failed: project_id=%s",
                project_id,
            )
            raise
        raise
    finally:
        backup_path.unlink(missing_ok=True)

    return df


def get_checkpoints(db: Session, project_id: uuid.UUID) -> list[models.Checkpoint]:
    """Fetch all a project's checkpoints, newest first.

    ``log_position`` breaks the tie for two checkpoints saved inside the same
    clock tick, and NULL positions (checkpoints taken before the log started)
    sort last inside their tick rather than first.
    """
    return (
        db.query(models.Checkpoint)
        .filter(models.Checkpoint.project_id == project_id)
        .order_by(models.Checkpoint.created_at.desc(), models.Checkpoint.log_position.desc().nullslast())
        .all()
    )


def get_last_pending_change_log(db: Session, project_id: uuid.UUID) -> models.ProjectChangeLog | None:
    """Get the most recent unsaved change log entry for a project — the one Undo reverses.

    Saved entries are skipped: they belong to a checkpoint, and undoing one
    would change what reverting to that checkpoint restores. Ordered by
    ``change_log_id`` because every row of a pipeline Run shares one timestamp.

    Args:
        db: Database session.
        project_id: The project to query.

    Returns:
        The newest entry with ``applied == False``, or None if there is none.
    """
    return (
        db.query(models.ProjectChangeLog)
        .filter(
            models.ProjectChangeLog.project_id == project_id,
            models.ProjectChangeLog.applied.is_(False),
        )
        .order_by(models.ProjectChangeLog.change_log_id.desc())
        .first()
    )


def log_revert(
    db: Session,
    project_id: uuid.UUID,
    checkpoint_id: uuid.UUID | None,
    log_position: int | None,
    *,
    restored_digest: str | None = None,
) -> None:
    """Record a revert in the change log, committing the bookkeeping.

    The revert row is applied work: it is a durable record of where the user
    rewound to, and undo covers unsaved work only. Its own ``log_position`` is
    filled in by the database, so a later checkpoint replays past it and lands
    on the state this revert restored.

    Only the unapplied rows the revert replaced are dropped, together with the
    undo and redo stacks they belonged to: they are gone from the working copy
    the revert just wrote, so replaying them again would resurrect them.

    Args:
        db: Database session.
        project_id: The project that was reverted.
        checkpoint_id: The checkpoint the user went back to, or None for the
            original file.
        log_position: The log position that checkpoint points at, or None.
        restored_digest: :func:`replay_service.state_digest` of the data the
            revert wrote, when it came from the checkpoint's snapshot.
    """
    stale_snapshots = discard_undo_history(db, project_id)
    db.query(models.ProjectChangeLog).filter(
        models.ProjectChangeLog.project_id == project_id,
        models.ProjectChangeLog.applied.is_(False),
    ).delete(synchronize_session=False)
    db.add(
        models.ProjectChangeLog(
            project_id=project_id,
            action_type=replay_service.REVERT_ACTION_TYPE,
            action_details=replay_service.revert_action_details(checkpoint_id, log_position, restored_digest),
            applied=True,
        )
    )
    _touch_project(db, project_id)
    db.commit()
    unlink_snapshots(stale_snapshots)
    logger.info(
        "Revert logged: project_id=%s, checkpoint_id=%s, log_position=%s",
        project_id,
        checkpoint_id,
        log_position,
    )


def delete_checkpoint(db: Session, checkpoint_id: uuid.UUID, project_id: uuid.UUID) -> str | None:
    """Delete a checkpoint.

    Only the pointer goes. The change log is shared, untouched history, so the
    rows the checkpoint covered stay in place and every later checkpoint still
    resolves its own position. Does not commit.

    Args:
        db: Database session.
        checkpoint_id: The checkpoint to delete.
        project_id: The project the checkpoint belongs to.

    Returns:
        The checkpoint's snapshot file, if it had one, for the caller to delete
        once the delete has committed.

    Raises:
        HTTPException: If the checkpoint is not found.
    """

    checkpoint = (
        db.query(models.Checkpoint)
        .filter(
            models.Checkpoint.id == checkpoint_id,
            models.Checkpoint.project_id == project_id,
        )
        .first()
    )

    if not checkpoint:
        raise HTTPException(status_code=404, detail="Checkpoint not found")

    snapshot_path = checkpoint.snapshot_path
    db.delete(checkpoint)
    db.flush()
    logger.info("Deleted checkpoint: id=%s, project_id=%s", checkpoint_id, project_id)
    return snapshot_path


def _normalize_project_name(name: str) -> str:
    """Trim whitespace from a project name and ensure it is not empty.

    Args:
        name: The project name to normalize.

    Returns:
        The normalized project name.

    Raises:
        ValueError: If the project name is empty or whitespace-only.
    """
    trimmed_name = name.strip()
    if not trimmed_name:
        raise ValueError("Project name cannot be empty")
    return trimmed_name


def rename_project(db: Session, project: models.Project, new_name: str) -> models.Project:
    """Rename a project.

    Args:
        db: Database session.
        project: The project to rename.
        new_name: The new project name (must be non-empty after trimming).

    Returns:
        The updated Project model instance.

    Raises:
        ValueError: If new_name is empty or whitespace-only.
    """
    trimmed_name = _normalize_project_name(new_name)

    project.name = trimmed_name
    db.add(project)
    db.commit()
    db.refresh(project)
    logger.info("Renamed project: id=%s, new_name=%s", project.project_id, trimmed_name)
    return project


def search_projects(db: Session, owner_id: uuid.UUID, query: str, limit: int = 20) -> list[models.Project]:
    """Search a user's projects by name or description, case-insensitive.

    Args:
        db: Database session.
        owner_id: Restrict results to projects owned by this user.
        query: Search string to match against name/description.
        limit: Maximum number of results to return.

    Returns:
        List of matching Project model instances ordered by last_modified desc.
    """
    pattern = f"%{query}%"
    return (
        db.query(models.Project)
        .filter(
            models.Project.owner_id == owner_id,
            sa.or_(
                models.Project.name.ilike(pattern),
                models.Project.description.ilike(pattern),
            ),
        )
        .order_by(models.Project.last_modified.desc())
        .limit(limit)
        .all()
    )


def update_project(
    db: Session,
    project: models.Project,
    name: str | None,
    description: str | None,
) -> models.Project:
    """Update a project's name and/or description.

    Args:
        db: Database session.
        project: The project to update.
        name: The new project name. If provided, it is trimmed and must not be empty.
        description: The new project description. If provided, it is trimmed before being saved.

    Returns:
        The updated Project model instance.

    Raises:
        ValueError: If ``name`` is provided but is empty after trimming.
    """
    if name is not None:
        trimmed = _normalize_project_name(name)
        project.name = trimmed

    if description is not None:
        project.description = description.strip()

    db.add(project)
    db.commit()
    db.refresh(project)

    logger.info("Updated project: id=%s", project.project_id)
    return project


def get_projects(
    db: Session,
    owner_id: uuid.UUID,
    limit: int = 50,
    offset: int = 0,
) -> list[models.Project]:
    """Fetch a user's projects with pagination.

    Args:
        db: Database session.
        owner_id: Restrict results to projects owned by this user.
        limit: Maximum number of projects to return.
        offset: Number of projects to skip.

    Returns:
        List of Project model instances ordered by last_modified desc.
    """
    return (
        db.query(models.Project)
        .filter(models.Project.owner_id == owner_id)
        .order_by(models.Project.last_modified.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


def _timestamp(value: datetime | None) -> str:
    """Format a stored time for the Report, in the document's one date style."""
    return value.strftime(report_service.TIMESTAMP_FORMAT) if value else "—"


def _transformation(log: models.ProjectChangeLog) -> dict:
    return {
        "label": transformation_service.operation_label(log.action_type),
        "summary": transformation_service.operation_summary(log.action_type, log.action_details or {}),
        "timestamp": _timestamp(log.timestamp),
    }


def collect_provenance(db: Session, project_id: uuid.UUID) -> dict:
    """Gather a project's source files and applied work, grouped by checkpoint.

    A checkpoint owns the log rows up to its position, so a row belongs to the
    last checkpoint whose position reaches it, and a row past every position is
    unsaved — matching what the History panel shows. The result is plain dicts
    of display-ready strings, so the report builder stays free of the DB.

    Args:
        db: Database session.
        project_id: The project primary key.

    Returns:
        ``{files, checkpoints, unsaved}``.
    """
    files = (
        db.query(models.ProjectFile)
        .filter(models.ProjectFile.project_id == project_id)
        .order_by(models.ProjectFile.uploaded_at)
        .all()
    )
    logs = (
        db.query(models.ProjectChangeLog)
        .filter(
            models.ProjectChangeLog.project_id == project_id,
            models.ProjectChangeLog.applied.is_(True),
        )
        .order_by(models.ProjectChangeLog.change_log_id)
        .all()
    )
    checkpoints = (
        db.query(models.Checkpoint)
        .filter(models.Checkpoint.project_id == project_id)
        .order_by(models.Checkpoint.created_at)
        .all()
    )

    # Oldest first, so the first position that reaches a row is the checkpoint
    # that row was saved under. A NULL position means the checkpoint took the
    # original file before any row existed: position 0, below every row id, so
    # it covers nothing. Two saves with no rows between them share a position,
    # and only the first covers anything; created_at orders them, and when two
    # land in the same clock tick the id settles it. Either way a row lands in
    # exactly one group, so nothing is lost or double-counted.
    boundaries = sorted(
        (
            checkpoint.log_position if checkpoint.log_position is not None else 0,
            checkpoint.created_at,
            checkpoint.id,
        )
        for checkpoint in checkpoints
    )

    by_checkpoint: dict = {}
    unsaved: list[dict] = []
    for log in logs:
        owner = _checkpoint_covering(log.change_log_id, boundaries)
        if owner is None:
            unsaved.append(_transformation(log))
        else:
            by_checkpoint.setdefault(owner, []).append(_transformation(log))

    return {
        "files": [{"filename": f.original_filename, "uploaded_at": _timestamp(f.uploaded_at)} for f in files],
        "checkpoints": [
            {
                "message": checkpoint.message,
                "created_at": _timestamp(checkpoint.created_at),
                "transformations": by_checkpoint.get(checkpoint.id, []),
            }
            for checkpoint in checkpoints
        ],
        "unsaved": unsaved,
    }


def _checkpoint_covering(change_log_id: int, boundaries: list[tuple[int, object, uuid.UUID]]) -> uuid.UUID | None:
    """Return the first checkpoint in ``boundaries`` whose position reaches ``change_log_id``.

    ``boundaries`` is ordered oldest first, so the first checkpoint that reaches
    a row is the one the row was saved under; a row past every position has no
    such checkpoint and stays unsaved.
    """
    for position, _created_at, checkpoint_id in boundaries:
        if change_log_id <= position:
            return checkpoint_id
    return None


def reset_project(
    project_id: uuid.UUID,
    page: int,
    page_size: int,
    db: Session,
    project: models.Project,
) -> dict:
    """Reset a project to its original uploaded state and discard all history."""

    original_path = get_original_path(project.file_path)
    working_path = Path(project.file_path)

    # Collect snapshot paths before deleting the undo/redo rows.
    undo_steps = db.query(models.UndoStep).filter(models.UndoStep.project_id == project_id).all()
    stale_snapshots = _snapshot_paths(undo_steps) + [
        row[0]
        for row in db.query(models.Checkpoint.snapshot_path).filter(
            models.Checkpoint.project_id == project_id,
            models.Checkpoint.snapshot_path.is_not(None),
        )
    ]

    # Back up the current working file so it can be restored if the
    # database transaction fails.
    with tempfile.NamedTemporaryFile(
        dir=working_path.parent,
        prefix=".reset-backup-",
        suffix=working_path.suffix,
        delete=False,
    ) as backup_file:
        backup_path = Path(backup_file.name)

    try:
        shutil.copy2(working_path, backup_path)

        # Restore the original dataset. This operation is atomic.
        restore_original(original_path, str(working_path))

        try:
            # Checkpoints go before the log, because a checkpoint's position
            # points at a log row and the foreign key would otherwise reject the
            # log delete.
            db.query(models.Checkpoint).filter(models.Checkpoint.project_id == project_id).delete(
                synchronize_session="fetch"
            )

            db.query(models.ProjectChangeLog).filter(models.ProjectChangeLog.project_id == project_id).delete(
                synchronize_session="fetch"
            )

            db.query(models.UndoStep).filter(models.UndoStep.project_id == project_id).delete(
                synchronize_session="fetch"
            )

            db.commit()

        except SQLAlchemyError:
            db.rollback()

            # The database reset failed, so restore the previous dataset.
            try:
                restore_original(str(backup_path), str(working_path))
            except Exception:
                logger.exception(
                    "Failed to restore working file after reset transaction failed: project_id=%s",
                    project_id,
                )
                raise

            raise

    finally:
        backup_path.unlink(missing_ok=True)

    # Only remove snapshots after the history deletion has committed.
    unlink_snapshots(stale_snapshots)

    df = read_table_safe(str(working_path))
    response_df, pagination = paginate_dataframe(df, page, page_size)
    resp = dataframe_to_response(response_df)

    logger.info("Project reset: id=%s", project_id)

    return {
        "filename": project.name,
        "file_path": project.file_path,
        "project_id": project.project_id,
        **resp,
        **pagination,
    }
