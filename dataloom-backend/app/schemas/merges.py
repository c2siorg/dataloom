"""Dataset merge schemas."""

import uuid
from enum import StrEnum

from pydantic import BaseModel, Field, JsonValue, model_validator


class JoinType(StrEnum):
    """Supported SQL-standard relational join methods."""

    inner = "inner"
    left = "left"
    right = "right"
    outer = "outer"
    cross = "cross"

    # Uppercase aliases for backward-compatible member access
    INNER = "inner"
    LEFT = "left"
    RIGHT = "right"
    OUTER = "outer"
    CROSS = "cross"


class MergeAnalyzeRequest(BaseModel):
    """Request model for pre-merge alignment analysis against a target project."""

    target_project_id: uuid.UUID
    left_on: list[str] | str | None = None
    right_on: list[str] | str | None = None
    how: JoinType = JoinType.inner
    suffixes: tuple[str, str] = ("_left", "_right")

    @model_validator(mode="after")
    def _check_suffixes(self) -> "MergeAnalyzeRequest":
        validate_merge_suffixes(self.suffixes)
        return self


class MergeColumnInfo(BaseModel):
    """Information on a column projected in a merge result."""

    name: str
    dtype: str


class MergeAnalysisResponse(BaseModel):
    """Diagnostic metrics and match rates returned by pre-merge analysis."""

    relationship: str
    left_row_count: int
    right_row_count: int
    matched_left_rows: int
    unmatched_left_rows: int
    match_rate_left: float
    matched_right_rows: int
    unmatched_right_rows: int
    match_rate_right: float
    estimated_output_rows: int
    has_duplicate_left_keys: bool
    has_duplicate_right_keys: bool
    warning: str | None = None
    column_conflicts: list[str]
    resulting_columns: list[MergeColumnInfo]
    sample_unmatched_left_keys: list[JsonValue]
    sample_unmatched_right_keys: list[JsonValue]


MAX_MERGE_ROWS_LIMIT = 1_000_000


def validate_merge_suffixes(value: tuple[str, str]) -> tuple[str, str]:
    """Reject suffixes that would produce duplicate or unnamed merge columns."""
    left, right = value
    if not left or not right:
        raise ValueError("Merge suffixes must be non-empty strings.")
    if left == right:
        raise ValueError("Merge suffixes must be different: identical suffixes would create duplicate column names.")
    return value


class MergeExecuteRequest(BaseModel):
    """Request payload to execute a relational dataset merge."""

    target_project_id: uuid.UUID
    left_on: list[str] | str | None = None
    right_on: list[str] | str | None = None
    how: JoinType = JoinType.inner
    suffixes: tuple[str, str] = ("_left", "_right")
    max_rows_limit: int = Field(
        default=MAX_MERGE_ROWS_LIMIT,
        ge=1,
        le=MAX_MERGE_ROWS_LIMIT,
        description="Cartesian safety ceiling",
    )

    @model_validator(mode="after")
    def _check_suffixes(self) -> "MergeExecuteRequest":
        validate_merge_suffixes(self.suffixes)
        return self
