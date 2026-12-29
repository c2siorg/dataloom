"""Authentication service: password hashing, JWT tokens, and user operations."""

import hashlib
import secrets
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bcrypt
import jwt
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session

from app import models
from app.config import get_settings
from app.services.file_service import delete_project_files, delete_project_snapshots
from app.services.working_copy_service import delete_working_versions
from app.utils.email import send_reset_email
from app.utils.logging import get_logger
from app.utils.project_locks import project_write_lock

logger = get_logger(__name__)

# bcrypt only considers the first 72 bytes of a password.
MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _hash_token(token: str) -> str:
    """SHA-256 hash a raw token for safe DB storage."""
    return hashlib.sha256(token.encode()).hexdigest()


def verify_password(password: str, password_hash: str) -> bool:
    """Check a plaintext password against a bcrypt hash."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > MAX_PASSWORD_BYTES:
        return False
    return bcrypt.checkpw(password_bytes, password_hash.encode("utf-8"))


def create_access_token(user_id: uuid.UUID) -> str:
    """Create a signed JWT for the given user, expiring after the configured period."""
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(hours=settings.jwt_expiry_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> uuid.UUID | None:
    """Decode and validate a JWT, returning the user id, or None if invalid/expired."""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        return uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def get_user_by_email(db: Session, email: str) -> models.User | None:
    """Fetch a user by email address."""
    return db.query(models.User).filter(models.User.email == email).first()


def get_user_by_id(db: Session, user_id: uuid.UUID) -> models.User | None:
    """Fetch a user by primary key."""
    return db.query(models.User).filter(models.User.id == user_id).first()


def create_user(db: Session, email: str, password: str) -> models.User:
    """Create and persist a new user with a hashed password.

    Raises:
        HTTPException: 409 if the email is already taken. Covers the signup
            TOCTOU race where two concurrent signups both pass the caller's
            existence check before either insert commits.
    """
    user = models.User(email=email, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("Signup race for email=%s: unique constraint hit, returning 409.", email)
        raise HTTPException(status_code=409, detail="An account with this email already exists") from None
    db.refresh(user)
    logger.info("Created user: id=%s", user.id)
    return user


def authenticate_user(db: Session, email: str, password: str) -> models.User | None:
    """Return the user if the email/password pair is valid, else None."""
    user = get_user_by_email(db, email)
    if user is None:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def create_reset_token(db: Session, user: models.User, frontend_url: str) -> None:
    """Generate a reset token, store its hash, and send the reset email."""
    # Invalidate existing unused tokens
    db.query(models.PasswordResetToken).filter(
        models.PasswordResetToken.user_id == user.id,
        models.PasswordResetToken.used == False,  # noqa: E712
    ).update({"used": True})

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    expires_at = datetime.now(UTC) + timedelta(hours=1)

    reset_token = models.PasswordResetToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=expires_at,
    )
    db.add(reset_token)
    db.commit()

    reset_url = f"{frontend_url}/reset-password?token={raw_token}"
    try:
        send_reset_email(user.email, reset_url)
        logger.info("Reset token created and email sent for user: %s", user.id)
    except Exception as e:
        logger.error("Failed to send reset email to %s: %s", user.email, e)
        # Do not re-raise — anti-enumeration requires consistent response


def validate_reset_token(db: Session, raw_token: str) -> models.PasswordResetToken:
    """Validate a reset token — raises ValueError if invalid/expired/used."""
    token_hash = _hash_token(raw_token)

    reset_token = (
        db.query(models.PasswordResetToken)
        .filter(
            models.PasswordResetToken.token_hash == token_hash,
            models.PasswordResetToken.used == False,  # noqa: E712
        )
        .first()
    )

    if not reset_token:
        raise ValueError("Invalid or expired reset token")

    if datetime.now(UTC) > reset_token.expires_at.replace(tzinfo=UTC):
        reset_token.used = True
        db.commit()
        raise ValueError("Reset token has expired")

    return reset_token


def reset_user_password(db: Session, reset_token: models.PasswordResetToken, new_password: str) -> None:
    """Atomically claim the reset token and update the user's password."""
    now = datetime.now(UTC)
    claimed = db.execute(
        update(models.PasswordResetToken)
        .where(
            models.PasswordResetToken.id == reset_token.id,
            models.PasswordResetToken.used.is_(False),
            models.PasswordResetToken.expires_at > now,
        )
        .values(used=True)
        .execution_options(synchronize_session=False)
    ).rowcount
    if not claimed:
        db.rollback()
        raise ValueError("Invalid or expired reset token")

    user = db.query(models.User).filter(models.User.id == reset_token.user_id).first()
    if not user:
        db.rollback()
        raise ValueError("User not found")

    user.password_hash = hash_password(new_password)
    db.commit()
    logger.info("Password reset successful for user: %s", user.id)


def update_user_email(db: Session, user: models.User, new_email: str) -> models.User:
    """Update a user's email address."""
    existing_user = get_user_by_email(db, new_email)
    if existing_user and existing_user.id != user.id:
        raise ValueError("An account with this email already exists")

    user.email = new_email
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ValueError("An account with this email already exists") from None
    db.refresh(user)

    logger.info("Updated email for user: %s", user.id)
    return user


def change_user_password(
    db: Session,
    user: models.User,
    current_password: str,
    new_password: str,
) -> None:
    """Change a user's password after validating the current password."""
    if not verify_password(current_password, user.password_hash):
        raise ValueError("Current password is incorrect")

    user.password_hash = hash_password(new_password)
    db.add(user)
    db.commit()

    logger.info("Password changed for user: %s", user.id)


def delete_user_account(db: Session, user: models.User, password: str) -> None:
    """Delete a user account along with all owned projects, logs, undo steps, checkpoints, jobs, and files.

    The database deletion (checkpoints, logs, undo steps, jobs, projects, user) happens in a single
    transaction so a failure partway through leaves no orphaned records. File
    cleanup happens after the transaction commits, since filesystem operations
    cannot be rolled back alongside the DB transaction.

    Args:
        db: Database session.
        user: The user to delete.
        password: The user's current password, required for confirmation.

    Raises:
        ValueError: If the provided password is incorrect.
    """
    if not verify_password(password, user.password_hash):
        raise ValueError("Incorrect password")

    project_ids = sorted(project.project_id for project in user.projects)
    with ExitStack() as locks:
        for project_id in project_ids:
            locks.enter_context(project_write_lock(project_id))
        _delete_user_account_and_files(db, user, project_ids)


def _delete_user_account_and_files(db: Session, user: models.User, project_ids: list[uuid.UUID]) -> None:
    file_paths = [project.file_path for project in user.projects]
    inventory_paths = [
        row[0]
        for row in db.query(models.ProjectFile.file_path).filter(models.ProjectFile.project_id.in_(project_ids)).all()
    ]

    try:
        pipeline_ids = [
            row[0] for row in db.query(models.Pipeline.id).filter(models.Pipeline.owner_id == user.id).all()
        ]
        if pipeline_ids:
            db.query(models.PipelineStep).filter(models.PipelineStep.pipeline_id.in_(pipeline_ids)).delete(
                synchronize_session=False
            )
            db.query(models.Pipeline).filter(models.Pipeline.id.in_(pipeline_ids)).delete(synchronize_session=False)
        db.query(models.PasswordResetToken).filter(models.PasswordResetToken.user_id == user.id).delete(
            synchronize_session=False
        )
        # Checkpoints go before the log. A checkpoint's position points at a log
        # row, and the foreign key rejects deleting that row while the
        # checkpoint still references it.
        db.query(models.Checkpoint).filter(models.Checkpoint.project_id.in_(project_ids)).delete(
            synchronize_session=False
        )
        db.query(models.ProjectChangeLog).filter(models.ProjectChangeLog.project_id.in_(project_ids)).delete(
            synchronize_session=False
        )
        db.query(models.UndoStep).filter(models.UndoStep.project_id.in_(project_ids)).delete(synchronize_session=False)
        db.query(models.ProjectFile).filter(models.ProjectFile.project_id.in_(project_ids)).delete(
            synchronize_session=False
        )
        # Explicit rather than left to the FK cascade, which SQLite does not enforce.
        db.query(models.Job).filter(models.Job.owner_id == user.id).delete(synchronize_session=False)
        db.query(models.Project).filter(models.Project.project_id.in_(project_ids)).delete(synchronize_session=False)
        # The loaded collection still holds the rows just bulk-deleted; deleting
        # the user would try to null their owner_id and match nothing. Unloaded,
        # passive_deletes leaves the collection alone.
        db.expire(user, ["projects"])
        db.delete(user)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Failed to delete user account database records: id=%s", user.id)
        raise

    for file_path in file_paths:
        try:
            delete_project_files(file_path)
        except OSError:
            logger.exception("Failed to delete project files during account deletion: file_path=%s", file_path)
    for inventory_path in inventory_paths:
        try:
            Path(inventory_path).unlink()
        except FileNotFoundError:
            logger.warning("Inventory file already missing during account deletion: %s", inventory_path)
        except OSError:
            logger.exception("Failed to delete inventory file during account deletion: path=%s", inventory_path)
    for project_id in project_ids:
        delete_project_snapshots(project_id)
        delete_working_versions(project_id)

    logger.info("Deleted user account: id=%s, projects_deleted=%d", user.id, len(project_ids))
