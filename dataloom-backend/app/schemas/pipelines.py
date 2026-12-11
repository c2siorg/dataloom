"""Saved pipeline and background job schemas."""

import datetime
import uuid
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PipelineStepInput(BaseModel):
    """One step of a pipeline being saved: an operation plus its parameters.

    Steps come from either a change-log entry the user picked or one built from
    scratch in the step builder; both resolve to the same ``action_type`` +
    ``action_details`` pair a ``user_logs`` row stores.
    """

    action_type: str
    action_details: dict


class PipelineCreateRequest(BaseModel):
    """Request to save an ordered list of steps as a reusable pipeline."""

    name: str
    description: str | None = None
    project_id: uuid.UUID
    steps: list[PipelineStepInput]

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Pipeline name must not be empty")
        return v.strip()

    @field_validator("steps")
    @classmethod
    def steps_must_not_be_empty(cls, v: list[PipelineStepInput]) -> list[PipelineStepInput]:
        if not v:
            raise ValueError("At least one step is required")
        return v


class PipelineApplyRequest(BaseModel):
    """Request to apply (or compatibility-check) a pipeline on a project."""

    project_id: uuid.UUID


class PipelineCheckStepsRequest(PipelineApplyRequest):
    """Request to dry-run an unsaved list of steps against a project."""

    steps: list[PipelineStepInput]


class PipelinePreviewStepRequest(PipelineCheckStepsRequest):
    """Request to preview dataset state after applying the first N draft steps."""

    step_index: int = Field(ge=0, description="Zero-based index of the step to preview up to")


class PipelineStepResponse(PipelineStepInput):
    """One step of a stored pipeline: the stored pair plus its position."""

    step_order: int

    model_config = ConfigDict(from_attributes=True)


class PipelineResponse(BaseModel):
    """A stored pipeline with its ordered steps."""

    id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime.datetime
    steps: list[PipelineStepResponse]

    model_config = ConfigDict(from_attributes=True)


class PipelineCompatibilityResponse(BaseModel):
    """Result of dry-running a pipeline against a project."""

    compatible: bool
    failing_step: int | None = None
    action_type: str | None = None
    reason: str | None = None


class PipelineExportJson(BaseModel):
    """Portable JSON representation of a saved pipeline."""

    version: int = 1
    name: str
    description: str | None = None
    steps: list[PipelineStepResponse]


class PipelineImportRequest(BaseModel):
    """Request to import a pipeline from an exported JSON definition."""

    version: int = Field(default=1, ge=1, le=1)
    name: str
    description: str | None = None
    steps: list[PipelineStepInput]

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Pipeline name must not be empty")
        return v.strip()

    @field_validator("steps")
    @classmethod
    def steps_must_not_be_empty(cls, v: list[PipelineStepInput]) -> list[PipelineStepInput]:
        if not v:
            raise ValueError("At least one step is required")
        return v


class JobKind(StrEnum):
    """The kinds of slow work that run as a Job. Each has one JOB_REGISTRY entry."""

    pipelineRun = "pipelineRun"
    revert = "revert"


class PipelineRunJobParams(BaseModel):
    """Parameters of a pipeline Run executed as a Job."""

    pipeline_id: uuid.UUID


class RevertJobParams(BaseModel):
    """Parameters of a revert executed as a Job. No checkpoint means the original upload."""

    checkpoint_id: uuid.UUID | None = None


class PipelineRunJobRequest(PipelineRunJobParams):
    kind: Literal[JobKind.pipelineRun]


class RevertJobRequest(RevertJobParams):
    kind: Literal[JobKind.revert]


# The body of POST /projects/{id}/jobs: the kind picks the parameter model, so a
# client names work to do, never a function to call.
JobCreateRequest = Annotated[PipelineRunJobRequest | RevertJobRequest, Field(discriminator="kind")]


class JobProgress(BaseModel):
    """How far a job has got. ``total`` is None while the amount of work is unknown."""

    current: int
    total: int | None
    message: str


class JobResponse(BaseModel):
    """A job's state as the client sees it."""

    id: uuid.UUID
    project_id: uuid.UUID
    kind: str
    is_exclusive: bool
    status: str
    params: dict[str, Any]
    progress: JobProgress
    result: dict[str, Any] | None
    error: str | None
    cancel_requested: bool
    created_at: datetime.datetime
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None
