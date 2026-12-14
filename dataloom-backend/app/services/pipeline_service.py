"""Pipeline service: save logged transformation sequences and replay them.

A pipeline step stores the exact ``action_type`` + ``action_details`` of a
``user_logs`` row, so both the compatibility check and the apply path replay
through the same ``TRANSFORMATION_REGISTRY`` the save path uses — pipelines
add no transformation logic of their own.
"""

import uuid
from collections.abc import Callable, Sequence

import pandas as pd
from fastapi import HTTPException
from sqlmodel import Session

from app import models
from app.schemas import PipelineCompatibilityResponse, PipelineStepInput
from app.services.project_service import commit_undoable_change
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_label,
    stamp_action_details,
)
from app.utils.logging import get_logger
from app.utils.security import safe_transformation_error_detail

logger = get_logger(__name__)

# One replayable step, as both a saved pipeline and an unsaved draft express it.
Step = tuple[str, dict]

# Called before step ``index`` of ``total`` runs, with the Operation's label.
# Whatever it raises propagates unchanged, never as a step failure, so a caller
# can use it to stop a replay between steps.
StepHook = Callable[[int, int, str], None]


def _step_rejection_reason(action_type: str) -> str | None:
    """Return why a step may not belong to a pipeline, or None if it is allowed.

    Reusability is a property of the operation, so the registry owns it: an
    operation bound to one project is marked ``reusable=False`` there. This is
    the single rule shared by the save path and the draft check, so a draft can
    never pass the check and then be rejected on save.
    """
    spec = TRANSFORMATION_REGISTRY.get(action_type)
    if spec is None:
        return f"Unknown action type: {action_type}"
    if not spec.reusable:
        return f"{action_type} steps cannot be included in a pipeline"
    return None


def pipeline_steps(pipeline: models.Pipeline) -> list[Step]:
    """The pipeline's steps in run order, as replayable pairs."""
    return [(step.action_type, step.action_details) for step in sorted(pipeline.steps, key=lambda s: s.step_order)]


def create_pipeline_from_steps(
    db: Session,
    owner_id: uuid.UUID,
    name: str,
    description: str | None,
    steps: list[PipelineStepInput],
) -> models.Pipeline:
    """Persist an ordered list of steps as a new pipeline.

    Steps come from the builder as ``action_type`` + ``action_details`` pairs —
    whether picked from the change log or authored from scratch — and are stored
    in the order given.

    Args:
        db: Database session.
        owner_id: The authenticated user who will own the pipeline.
        name: Pipeline name.
        description: Optional pipeline description.
        steps: The ordered steps to store.

    Returns:
        The persisted Pipeline with its steps.

    Raises:
        HTTPException: 400 if a step has an unknown action_type, or is an
            operation the registry marks as not reusable.
    """
    for step in steps:
        rejection = _step_rejection_reason(step.action_type)
        if rejection is not None:
            raise HTTPException(status_code=400, detail=rejection)

    pipeline = models.Pipeline(name=name, description=description, owner_id=owner_id)
    db.add(pipeline)
    db.flush()

    for order, step in enumerate(steps):
        db.add(
            models.PipelineStep(
                pipeline_id=pipeline.id,
                step_order=order,
                action_type=step.action_type,
                action_details=step.action_details,
            )
        )

    db.commit()
    db.refresh(pipeline)
    logger.info("Created pipeline %s with %d steps for user %s", pipeline.id, len(steps), owner_id)
    return pipeline


def _failure_reason(action_type: str, error: Exception) -> str:
    """Describe a step failure in terms safe to hand back to the client.

    Any exception means the step cannot run on this data, which is a step
    failure and not a server fault: the transform functions pass user input
    straight to pandas, so a bad pivot aggregation surfaces as ``ValueError``
    rather than ``TransformationError``. Unexpected types are logged so a real
    defect is still visible in the logs, and every message goes through the
    redactor before it leaves the process.
    """
    if isinstance(error, HTTPException):
        error = TransformationError(str(error.detail))
    elif not isinstance(error, TransformationError):
        logger.warning("Unexpected %s replaying %s step: %s", type(error).__name__, action_type, error)
    return safe_transformation_error_detail(error)


def _replay(
    df: pd.DataFrame, steps: Sequence[Step], on_step: StepHook | None = None
) -> tuple[pd.DataFrame, PipelineCompatibilityResponse | None]:
    """Replay steps in order, stopping at the first one that fails.

    The single replay path behind both the compatibility check and the apply, so
    the two can never disagree about what a pipeline accepts.

    ``on_step`` runs before each step and outside the per-step ``try``: the
    ``except Exception`` below turns anything a step raises into a step failure,
    and a hook that stops the replay must not be reported as one.

    Returns:
        The DataFrame as far as it got, plus the failure for the first bad step
        (None when every step ran).
    """
    total = len(steps)
    for number, (action_type, action_details) in enumerate(steps):
        if on_step is not None:
            on_step(number, total, operation_label(action_type))
        reason = _step_rejection_reason(action_type)
        if reason is None:
            try:
                df = apply_logged_transformation(df, action_type, action_details)
                continue
            except Exception as e:
                reason = _failure_reason(action_type, e)
        return df, PipelineCompatibilityResponse(
            compatible=False,
            failing_step=number,
            action_type=action_type,
            reason=reason,
        )
    return df, None


def check_steps_compatibility(df: pd.DataFrame, steps: Sequence[Step]) -> PipelineCompatibilityResponse:
    """Dry-run steps against a DataFrame and report the first failing one."""
    _, failure = _replay(df, steps)
    return failure or PipelineCompatibilityResponse(compatible=True)


def preview_steps_up_to(df: pd.DataFrame, steps: Sequence[Step], step_index: int) -> pd.DataFrame:
    """Apply steps ``0..step_index`` in memory without modifying the persisted dataset."""
    if not steps:
        raise HTTPException(status_code=400, detail="At least one step is required to preview")
    if step_index < 0 or step_index >= len(steps):
        raise HTTPException(
            status_code=400,
            detail=f"step_index {step_index} is out of range for {len(steps)} step(s)",
        )
    try:
        return apply_pipeline(df, steps[: step_index + 1])
    except TransformationError as e:
        raise HTTPException(status_code=400, detail=safe_transformation_error_detail(str(e))) from e


def apply_pipeline(df: pd.DataFrame, steps: Sequence[Step], on_step: StepHook | None = None) -> pd.DataFrame:
    """Replay every step on the DataFrame.

    Args:
        df: The target project's current data.
        steps: The steps to replay, in run order.
        on_step: Optional hook called before each step (see ``StepHook``).

    Returns:
        The transformed DataFrame.

    Raises:
        TransformationError: If a step fails, with the step context prepended.
    """
    result_df, failure = _replay(df, steps, on_step)
    if failure is not None:
        raise TransformationError(
            f"Pipeline step {failure.failing_step} ({failure.action_type}) failed: {failure.reason}"
        )
    return result_df


def apply_pipeline_to_project(
    db: Session,
    project: models.Project,
    pipeline: models.Pipeline,
    df: pd.DataFrame,
    *,
    on_step: StepHook | None = None,
    before_commit: Callable[[], None] | None = None,
    steps: list[dict] | None = None,
) -> pd.DataFrame:
    """Replay a pipeline onto a project's working copy and log every step.

    Logging each step as a change-log row is what keeps save and checkpoint
    replay working on a pipeline run exactly as on a manual transform. The
    rows are logged as one undo step, so a single Undo reverses the whole Run.
    The caller supplies the loaded DataFrame so the file is read through the
    endpoint layer's redacting reader.

    The replay runs in memory and the project is written once, at the end, so
    anything ``on_step`` or ``before_commit`` raises leaves the project exactly
    as it was.

    Args:
        db: Database session.
        project: The target project.
        pipeline: The pipeline to replay.
        df: The project's current data.
        on_step: Optional hook called before each step (see ``StepHook``).
        before_commit: Optional hook called after the replay and before the
            first write.

    Returns:
        The transformed DataFrame.

    Raises:
        TransformationError: If a step fails; nothing is written.
    """
    steps = steps if steps is not None else pipeline_steps(pipeline)
    result_df = apply_pipeline(df, steps, on_step)
    if before_commit is not None:
        before_commit()
    logged_steps = [(action_type, stamp_action_details(action_type, details)) for action_type, details in steps]
    commit_undoable_change(db, project, result_df, logged_steps)
    return result_df
