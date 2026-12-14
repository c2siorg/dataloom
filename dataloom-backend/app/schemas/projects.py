"""Project, file, checkpoint, change-log and dataset-comparison schemas."""

import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class ProjectResponse(BaseModel):
    """Response for project CRUD operations."""

    filename: str
    file_path: str
    project_id: uuid.UUID
    page: int
    total_rows: int
    total_pages: int
    page_size: int
    columns: list[str]
    row_count: int
    rows: list[list]
    dtypes: dict[str, str] = {}


class UndoStateResponse(BaseModel):
    """Whether Undo and Redo have anything to act on, so the UI can disable them."""

    can_undo: bool
    can_redo: bool


class UploadLimitsResponse(BaseModel):
    """Upload limits the server enforces, so the client can check a file before sending it."""

    max_upload_size_bytes: int
    max_dataset_cells: int
    max_uncompressed_upload_bytes: int


class DtypeClash(BaseModel):
    """A matched column whose simplified dtype differs between the two files."""

    column: str
    existing_dtype: str
    incoming_dtype: str


class AppendPreviewResponse(BaseModel):
    """How an incoming file would align with the project's current data."""

    matched_columns: list[str]
    new_columns: list[str]
    missing_columns: list[str]
    dtype_clashes: list[DtypeClash]
    current_row_count: int
    incoming_row_count: int


class ProjectFileResponse(BaseModel):
    """An entry in a project's file inventory."""

    id: uuid.UUID
    original_filename: str
    uploaded_at: datetime.datetime | None = None


class CheckpointResponse(BaseModel):
    """Response for checkpoint queries."""

    id: uuid.UUID
    message: str
    created_at: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


class ComparisonDtypeChange(BaseModel):
    """A column whose dtype differs between two dataset versions."""

    name: str
    before: str
    after: str


class ComparisonSummary(BaseModel):
    """Aggregate counts for a dataset comparison."""

    checkpoint_rows: int
    current_rows: int
    checkpoint_columns: int
    current_columns: int
    added_rows: int
    removed_rows: int
    changed_cells: int
    affected_rows: int
    affected_columns: int


class ComparisonColumns(BaseModel):
    """Column-level differences."""

    added: list[str]
    removed: list[str]
    dtype_changed: list[ComparisonDtypeChange]


class ComparisonRowChange(BaseModel):
    """One added or removed row."""

    type: str
    row: JsonValue
    checkpoint_index: int | None
    current_index: int | None


class ComparisonCellChange(BaseModel):
    """One changed cell."""

    row: JsonValue
    column: str
    checkpoint_value: JsonValue
    current_value: JsonValue


class DatasetComparisonResponse(BaseModel):
    """Read-only diff between a checkpoint and the current working dataset."""

    summary: ComparisonSummary
    columns: ComparisonColumns
    rows: list[ComparisonRowChange]
    cells: list[ComparisonCellChange]
    total_rows: int
    total_cells: int
    row_page: int
    cell_page: int
    page_size: int
    total_row_pages: int
    total_cell_pages: int
    matching_strategy: str


class LogResponse(BaseModel):
    """Response for change log entries."""

    id: int
    action_type: str
    action_details: dict
    timestamp: datetime.datetime
    applied: bool


class LastResponse(BaseModel):
    """Response for recently modified projects.

    The dataset fields describe the working copy on disk. They are ``None``
    when the endpoint does not compute them or the file cannot be read.
    """

    project_id: uuid.UUID
    name: str
    description: str | None
    last_modified: datetime.datetime
    upload_date: datetime.datetime | None = None
    file_size_bytes: int | None = None
    row_count: int | None = None
    column_count: int | None = None

    model_config = ConfigDict(from_attributes=True)


class RenameProjectRequest(BaseModel):
    """Request body for renaming a project."""

    name: str = Field(..., min_length=1, max_length=255)


class RenameProjectResponse(BaseModel):
    """Response for renaming a project."""

    project_id: str
    filename: str
    file_path: str

    model_config = ConfigDict(from_attributes=True)


class UpdateProjectRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def at_least_one_field(self):
        if self.name is None and self.description is None:
            raise ValueError("At least one of name or description must be provided")
        return self


class UpdateProjectResponse(BaseModel):
    """Response for updating project name and/or description."""

    project_id: str
    filename: str
    description: str | None
    file_path: str

    model_config = ConfigDict(from_attributes=True)


class ProjectMetaResponse(BaseModel):
    """Metadata response for a single project."""

    project_id: uuid.UUID
    name: str
    description: str | None
    last_modified: datetime.datetime

    model_config = ConfigDict(from_attributes=True)
