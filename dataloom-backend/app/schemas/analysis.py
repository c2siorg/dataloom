"""Profiling, quality assessment and visualization schemas.

Profiling is descriptive only (dataset/column/correlation). All ``*_percentage``
fields are 0–100. Type-specific column fields are optional: a numeric column
fills the numeric block and leaves the categorical/datetime blocks null, etc.

Visualizations use one ChartSpec shape for every chart type: the backend computes
aggregated data, the frontend maps ``chart_type`` to a renderer. Adding a chart type
needs only a new builder + renderer case, no protocol change.
"""

from enum import StrEnum

from pydantic import BaseModel, Field

from app.schemas.enums import ChartType


class DatasetSummaryResponse(BaseModel):
    """Top-level overview of a dataset."""

    row_count: int
    column_count: int
    total_missing_cells: int
    missing_cell_percentage: float
    duplicate_row_count: int
    memory_usage_bytes: int
    dtype_counts: dict[str, int]
    numeric_columns: list[str]
    categorical_columns: list[str]
    boolean_columns: list[str]
    datetime_columns: list[str]


class TopValue(BaseModel):
    """A single value/count/percentage entry in a categorical column profile."""

    value: str
    count: int
    percentage: float


class ColumnProfileResponse(BaseModel):
    """Type-aware profile of a single column."""

    column: str
    dtype: str
    row_count: int
    null_count: int
    null_percentage: float
    unique_count: int
    unique_percentage: float
    distribution: str

    # Numeric block
    mean: float | None = None
    median: float | None = None
    min: float | None = None
    max: float | None = None
    std: float | None = None
    q1: float | None = None
    q3: float | None = None
    skew: float | None = None
    zero_count: int | None = None
    negative_count: int | None = None

    # Categorical block
    top_values: list[TopValue] | None = None
    cardinality: int | None = None
    dominant_value_percentage: float | None = None
    rare_value_count: int | None = None

    # Boolean block
    true_count: int | None = None
    false_count: int | None = None
    true_percentage: float | None = None

    # Datetime block
    min_date: str | None = None
    max_date: str | None = None
    range_days: int | None = None
    inferred_granularity: str | None = None


class ColumnProfilesResponse(BaseModel):
    """Type-aware profiles for every column, from a single read of the dataset."""

    profiles: list[ColumnProfileResponse]


class CorrelationResponse(BaseModel):
    """Pairwise Pearson correlation over numeric columns."""

    columns: list[str]
    matrix: list[list[float | None]]


class OperationSuggestion(BaseModel):
    """A rule-based exploration suggestion derived from a column profile.

    Mirrors ``QualityRemediation`` (``column``, ``suggestion``, ``operation``)
    and adds ``signal`` naming the profile condition that triggered it, so the
    frontend can wire both through the same transform flow.
    """

    column: str | None
    suggestion: str
    operation: str | None
    signal: str


class OperationSuggestionsResponse(BaseModel):
    """Rule-based operation suggestions derived from the dataset's column profiles."""

    suggestions: list[OperationSuggestion]


class IssueSeverity(StrEnum):
    """Severity levels for detected quality issues."""

    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class OutlierMethod(StrEnum):
    """Supported outlier detection methods."""

    iqr = "iqr"
    zscore = "zscore"


class PatternRule(BaseModel):
    """A user-defined validity rule: values in ``column`` must fully match ``pattern``."""

    column: str
    pattern: str = Field(min_length=1, max_length=500)
    severity: IssueSeverity = IssueSeverity.medium


class QualityAssessRequest(BaseModel):
    """Configuration for a quality assessment run. All fields have safe defaults."""

    outlier_method: OutlierMethod = OutlierMethod.iqr
    outlier_sensitivity: float | None = Field(default=None, gt=0, le=100)
    pattern_rules: list[PatternRule] = Field(default_factory=list, max_length=50)


class QualityIssue(BaseModel):
    """A single detected quality issue."""

    issue_type: str
    severity: IssueSeverity
    column: str | None
    count: int
    detail: str
    sample_rows: list[int]


class QualityRemediation(BaseModel):
    """A suggested fix for a detected issue.

    ``operation`` names the existing OperationType that applies the fix, or None
    where a human has to judge or edit values.
    """

    issue_type: str
    column: str | None
    suggestion: str
    operation: str | None


class QualityAssessmentResponse(BaseModel):
    """A full quality assessment report. Computed on demand, never persisted."""

    overall_score: float
    issue_count: int
    issues: list[QualityIssue]
    remediations: list[QualityRemediation]
    column_scores: dict[str, float]
    outlier_method: OutlierMethod
    outlier_sensitivity: float


class ChartPoint(BaseModel):
    """A single (x, y) datum. x is a label, number, or ISO date; y is numeric."""

    x: str | float | None
    y: float | None


class ChartSeries(BaseModel):
    """A named set of points, optionally tinted with a color."""

    name: str
    data: list[ChartPoint]
    color: str | None = None


class ChartMeta(BaseModel):
    """Honesty flags about how the data was reduced for rendering."""

    sampled: bool | None = None
    truncated: bool | None = None
    total_rows: int | None = None
    bins: int | None = None


class ChartSpec(BaseModel):
    """Self-describing chart payload rendered as-is by the frontend."""

    chart_type: ChartType
    title: str
    x_label: str
    y_label: str
    series: list[ChartSeries]
    meta: ChartMeta | None = None


class ChartSuggestionsResponse(BaseModel):
    """Auto-suggested charts based on the dataset's column shapes."""

    suggestions: list[ChartSpec]
