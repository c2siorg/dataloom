"""Publish immutable working copies in the same transaction as project history."""

import os
import shutil
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import object_session
from sqlmodel import Session, select

from app.models import Project
from app.services.file_service import unlink_snapshots
from app.utils.logging import get_logger
from app.utils.security import resolve_upload_path

logger = get_logger(__name__)


def committed_working_path(project: Project) -> str:
    """Resolve the committed file while the caller holds the project lock.

    The supplied project may have been fetched before acquiring the lock.
    Read the path from the database instead of the session's identity map.
    """
    db = object_session(project)
    if db is None:
        return project.working_copy_path or project.file_path

    paths = db.execute(
        select(Project.file_path, Project.working_copy_path).where(Project.project_id == project.project_id)
    ).one_or_none()
    if paths is None:
        raise HTTPException(status_code=404, detail="Project not found")
    legacy_path, working_path = paths
    return working_path or legacy_path


def _versions_dir(project_id: uuid.UUID) -> Path:
    return resolve_upload_path(f"working-versions/{project_id}")


def _sync_version(path: Path, *, preserve_mode_from: str | None = None) -> None:
    with path.open("r+b") as file:
        if preserve_mode_from is not None and Path(preserve_mode_from).exists():
            shutil.copymode(preserve_mode_from, path)
        os.fsync(file.fileno())
    # The version and both newly created directory entries must be durable
    # before the database can point to them. Windows cannot fsync directories.
    if os.name == "posix":
        for directory in path.parents[:3]:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def _prune_versions(project_id: uuid.UUID, keep: Path | None) -> None:
    try:
        paths = [str(path) for path in _versions_dir(project_id).iterdir() if path != keep and path.is_file()]
        unlink_snapshots(paths)
        if keep is None:
            _versions_dir(project_id).rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("Failed to clean working copies: project_id=%s", project_id)


def delete_working_versions(project_id: uuid.UUID) -> None:
    """Remove working versions after the transaction deleting a project commits."""
    _prune_versions(project_id, keep=None)


@contextmanager
def publish_working_copy(db: Session, project: Project, *, new_snapshots: Sequence[str] = ()) -> Iterator[Path]:
    """Stage a working copy and publish it with the caller's history changes.

    Callers hold the write lock. They write the yielded file and stage database
    changes without committing. A process interruption before the commit
    leaves the old version selected. The next successful write removes any
    interrupted versions under the same lock.
    """
    project_id = project.project_id
    directory = _versions_dir(project_id)
    candidate = directory / f"{uuid.uuid4().hex}{Path(project.file_path).suffix}"
    current = committed_working_path(project)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        yield candidate
        _sync_version(candidate, preserve_mode_from=current)
        for snapshot in new_snapshots:
            _sync_version(Path(snapshot))
        project.working_copy_path = str(candidate)
        db.commit()
    except Exception:
        # A connection can fail after the server commits. Remove staged files
        # only once a fresh read confirms the new copy is not the selected one.
        try:
            db.rollback()
            if committed_working_path(project) != str(candidate):
                discard = [str(candidate)] if candidate.exists() else []
                unlink_snapshots([*discard, *new_snapshots])
        except Exception:
            logger.exception("Could not clean interrupted working copy: project_id=%s", project_id)
        raise
    _prune_versions(project_id, keep=candidate)
