"""Centralized configuration module for the DataLoom backend.

Reads settings from environment variables and .env file using Pydantic BaseSettings.
Provides a cached get_settings() function for efficient access throughout the application.
"""

from functools import lru_cache

from pydantic import NonNegativeInt, PositiveInt
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file.

    Attributes:
        database_url: PostgreSQL connection string.
        upload_dir: Directory for storing uploaded CSV files.
        max_upload_size_bytes: Maximum allowed upload file size in bytes.
        allowed_extensions: List of permitted file extensions for upload.
        cors_origins: List of allowed CORS origin URLs.
        debug: Enable debug mode for verbose logging.
        jwt_secret: Secret key used to sign JWT auth tokens.
        jwt_algorithm: Algorithm used to sign JWT auth tokens.
        jwt_expiry_hours: Lifetime of an issued auth token in hours.
        cookie_secure: Whether the auth cookie is restricted to HTTPS.
        smtp_host: SMTP server hostname used for sending emails.
        smtp_port: Port used to connect to the SMTP server.
        smtp_username: Username/email used for SMTP authentication.
        smtp_password: Password or app-specific password for SMTP authentication.
        smtp_from_email: Default sender email address for outgoing emails.
        df_cache_enabled: Whether parsed DataFrames are cached in-process.
        df_cache_max_bytes: Maximum total resident size of cached DataFrames.
        df_cache_max_entries: Maximum number of cached DataFrames.
        max_dataset_cells: Maximum cells (rows x columns) an uploaded file may
            parse to. Unset means one cell per byte of ``max_upload_size_bytes``.
            Sparse JSON and ragged CSV can exceed this after missing cells are filled.
        max_uncompressed_upload_bytes: Maximum size a compressed upload (Parquet,
            XLSX) may decompress to. Unset means 20x ``max_upload_size_bytes``.
        undo_snapshot_limit: Maximum number of pre-change snapshots kept per
            project for undo. Older steps fall back to replaying the change log;
            0 turns snapshots off entirely (redo still works).
        job_workers: Number of threads that execute background jobs.
        job_max_active_per_user: Maximum queued plus running jobs per user.
        job_retention_days: Days a finished job is kept before it is purged.
    """

    database_url: str
    upload_dir: str = "uploads"
    max_upload_size_bytes: int = 10_485_760  # 10 MB
    max_dataset_cells: PositiveInt | None = None
    max_uncompressed_upload_bytes: PositiveInt | None = None
    allowed_extensions: list[str] = [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"]
    # http://localhost:3201 covers Vite's own fallback when 3200 is already
    # bound (e.g. a second `npm run dev`); the frontend also pins strictPort
    # so a third conflicting instance fails loudly instead of drifting past
    # this list.
    cors_origins: list[str] = ["http://localhost:3200", "http://localhost:3201"]
    debug: bool = False
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expiry_hours: int = 24
    cookie_secure: bool = True
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    frontend_url: str = "http://localhost:3200"
    rate_limit_enabled: bool = True
    rate_limit_max_requests: int = 20
    rate_limit_window_seconds: int = 300
    df_cache_enabled: bool = True
    df_cache_max_bytes: int = 268435456
    df_cache_max_entries: int = 16
    undo_snapshot_limit: NonNegativeInt = 20
    job_workers: int = 2
    job_max_active_per_user: int = 4
    job_retention_days: int = 7

    model_config = {
        "env_file": ".env",
    }


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance.

    Uses lru_cache so the .env file is only read once per process lifetime.

    Returns:
        The application Settings object.
    """
    return Settings()
