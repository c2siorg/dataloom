"""Pydantic request/response schemas for all API endpoints."""

import datetime
import math
import re
import uuid
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, JsonValue, field_validator, model_validator

# --- Enums ---


class FilterCondition(StrEnum):
    """Supported filter comparison operators."""

    EQ = "="
    NEQ = "!="
    GT = ">"
    LT = "<"
    GTE = ">="
    LTE = "<="
    CONTAINS = "contains"


class OperationType(StrEnum):
    """All supported transformation operation types."""

    filter = "filter"
    groupby = "groupby"
    sort = "sort"
    addRow = "addRow"
    delRow = "delRow"
    addCol = "addCol"
    delCol = "delCol"
    fillEmpty = "fillEmpty"
    dropDuplicate = "dropDuplicate"
    advQueryFilter = "advQueryFilter"
    pivotTables = "pivotTables"
    changeCellValue = "changeCellValue"
    renameCol = "renameCol"
    castDataType = "castDataType"
    trimWhitespace = "trimWhitespace"
    dropNa = "dropNa"
    melt = "melt"
    sample = "sample"
    stringReplace = "stringReplace"
    addFile = "addFile"
    addFormulaCol = "addFormulaCol"
    standardizeDates = "standardizeDates"
    standardizeCase = "standardizeCase"
    mergeDataset = "mergeDataset"
    handleOutliers = "handleOutliers"
    scaleNumeric = "scaleNumeric"
    clipNumeric = "clipNumeric"
    encodeCategorical = "encodeCategorical"
    mathTransform = "mathTransform"
    binNumeric = "binNumeric"


class DropDup(StrEnum):
    """Options for which duplicate rows to keep."""

    first = "first"
    last = "last"


class FillStrategy(StrEnum):
    """Supported strategies for filling empty cells."""

    custom = "custom"
    mean = "mean"
    median = "median"
    mode = "mode"
    ffill = "ffill"
    bfill = "bfill"


class AggFunc(StrEnum):
    """Supported aggregation functions for pivot tables."""

    sum = "sum"
    mean = "mean"
    median = "median"
    min = "min"
    max = "max"
    count = "count"


class ChartType(StrEnum):
    """Supported chart types. The frontend maps each to a renderer."""

    histogram = "histogram"
    bar = "bar"
    line = "line"
    area = "area"
    scatter = "scatter"
    pie = "pie"


class ReportSection(StrEnum):
    """The parts a Report can carry. The user chooses which ones to include.

    ``overview`` is always rendered; listing it is allowed so the request can
    name every section it wants explicitly.
    """

    overview = "overview"
    profiles = "profiles"
    quality = "quality"
    provenance = "provenance"


# --- Basic transformation parameter schemas ---


class FilterParameters(BaseModel):
    """Parameters for a column filter operation."""

    column: str
    condition: FilterCondition
    value: str


class SortCriterion(BaseModel):
    """A single sort criterion (column + direction)."""

    column: str
    ascending: bool


class SortParameters(BaseModel):
    """Parameters for a column sort operation.

    Supports both single-column (backward compatible) and multi-column sorting.
    For multi-column sorting, use 'criteria' with a list of SortCriterion objects.
    """

    column: str | None = None
    ascending: bool = True
    criteria: list[SortCriterion] | None = None


class AddOrDeleteRow(BaseModel):
    """Parameters for adding or deleting a row by index."""

    index: int


class AddColumn(BaseModel):
    """Parameters for adding a column.

    Attributes:
        index: Zero-based column index where column will be inserted.
        name: Column name (required, non-blank).
    """

    index: int
    name: str

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Column name cannot be empty or whitespace")
        return v


class DeleteColumn(BaseModel):
    """Parameters for deleting a column.

    Attributes:
        index: Zero-based column index to delete.
    """

    index: int


class ChangeCellValue(BaseModel):
    """Parameters for updating a single cell value."""

    col_index: int
    row_index: int
    fill_value: Any


class FillEmptyParams(BaseModel):
    """Parameters for filling empty cells."""

    index: int | None
    fill_value: Any | None = None
    strategy: FillStrategy = FillStrategy.custom


class RenameColumnParams(BaseModel):
    """Parameters for renaming a column."""

    col_index: int
    new_name: str


class DataType(StrEnum):
    """Supported target types for data type casting."""

    string = "string"
    integer = "integer"
    float = "float"
    boolean = "boolean"
    datetime = "datetime"


class CastDataTypeParams(BaseModel):
    """Parameters for casting a column to a different data type."""

    column: str
    target_type: DataType


class DateOutputFormat(StrEnum):
    """Supported output formats for date standardization."""

    iso = "iso"
    dmy = "dmy"
    mdy = "mdy"


class StandardizeDatesParams(BaseModel):
    """Parameters for standardizing the date format of a column."""

    column: str
    output_format: DateOutputFormat


class OutlierTransformMethod(StrEnum):
    """Statistical method for identifying outlier values in transformations."""

    iqr = "iqr"
    zscore = "zscore"
    percentile = "percentile"


class OutlierAction(StrEnum):
    """Action to take on detected outlier values."""

    clip = "clip"
    drop = "drop"
    set_null = "set_null"
    flag = "flag"


class OutlierParams(BaseModel):
    """Parameters for statistical outlier detection and remediation."""

    column: str
    method: OutlierTransformMethod = OutlierTransformMethod.iqr
    action: OutlierAction = OutlierAction.clip
    sensitivity: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    lower_percentile: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    upper_percentile: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    flag_column: str | None = None

    @model_validator(mode="after")
    def validate_percentiles(self):
        eff_lower = 0.01 if self.lower_percentile is None else self.lower_percentile
        eff_upper = 0.99 if self.upper_percentile is None else self.upper_percentile
        if eff_lower >= eff_upper:
            raise ValueError(
                f"lower_percentile ({eff_lower}) must be strictly less than upper_percentile ({eff_upper})"
            )
        return self


class ScalingMethod(StrEnum):
    """Supported mathematical methods for scaling numeric features."""

    minmax = "minmax"
    standard = "standard"
    robust = "robust"
    maxabs = "maxabs"


class ScaleNumericParams(BaseModel):
    """Parameters for scaling and normalizing numeric columns."""

    column: str
    method: ScalingMethod = ScalingMethod.minmax
    target_min: float = 0.0
    target_max: float = 1.0
    output_column: str | None = None

    @model_validator(mode="after")
    def validate_target_range(self):
        if self.method == ScalingMethod.minmax and self.target_min >= self.target_max:
            raise ValueError("target_min must be strictly less than target_max for minmax scaling")
        return self


class ClipNumericParams(BaseModel):
    """Parameters for clamping numeric column values within a range.

    Accepts lower, upper, or both boundaries. Single-point clamping (lower == upper)
    is supported.
    """

    column: str
    lower: float | None = None
    upper: float | None = None
    output_column: str | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.lower is not None and (math.isnan(self.lower) or math.isinf(self.lower)):
            raise ValueError("Lower bound must not be NaN or Inf.")
        if self.upper is not None and (math.isnan(self.upper) or math.isinf(self.upper)):
            raise ValueError("Upper bound must not be NaN or Inf.")
        if self.lower is None and self.upper is None:
            raise ValueError("At least one of 'lower' or 'upper' boundary must be provided.")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError(f"Lower bound ({self.lower}) cannot be greater than upper bound ({self.upper}).")
        return self


class EncodingMethod(StrEnum):
    """Supported algorithms for encoding categorical variables."""

    one_hot = "one_hot"
    label = "label"
    frequency = "frequency"


class EncodeCategoricalParams(BaseModel):
    """Parameters for encoding categorical variables into numeric representations."""

    column: str
    method: EncodingMethod = EncodingMethod.one_hot
    prefix: str | None = None
    drop_first: bool = False
    max_categories: int = Field(default=50, gt=0, le=500)
    output_column: str | None = None

    @model_validator(mode="after")
    def validate_params(self):
        if self.method == EncodingMethod.one_hot and self.output_column is not None:
            raise ValueError("output_column cannot be specified for 'one_hot' encoding (use 'prefix' instead)")
        return self
        return self


class MathFunction(StrEnum):
    """Supported mathematical transformation functions."""

    log = "log"
    log10 = "log10"
    log1p = "log1p"
    exp = "exp"
    sqrt = "sqrt"
    abs = "abs"


class MathTransformParams(BaseModel):
    """Parameters for applying a mathematical function to a numeric column."""

    column: str
    func: MathFunction = MathFunction.log
    output_column: str | None = None


class BinningMethod(StrEnum):
    """Supported strategies for binning numeric data."""

    equal_width = "equal_width"
    equal_frequency = "equal_frequency"
    custom = "custom"


class BinNumericParams(BaseModel):
    """Parameters for binning and discretizing a numeric column."""

    column: str
    method: BinningMethod = BinningMethod.equal_width
    bins: int = Field(default=5, ge=2, le=100)
    custom_edges: list[float] | None = None
    labels: list[str] | None = None
    include_lowest: bool = True
    right: bool = True
    output_column: str | None = None

    @model_validator(mode="after")
    def validate_binning_params(self):
        if self.method == BinningMethod.custom:
            if not self.custom_edges or len(self.custom_edges) < 2:
                raise ValueError("custom_edges must contain at least 2 boundary values when method is 'custom'")
            if not all(math.isfinite(edge) for edge in self.custom_edges):
                raise ValueError("custom_edges must be finite numbers (no NaN or infinity)")
            for i in range(len(self.custom_edges) - 1):
                if self.custom_edges[i] >= self.custom_edges[i + 1]:
                    raise ValueError("custom_edges must be strictly monotonically increasing")
            if self.labels is not None and len(self.labels) != len(self.custom_edges) - 1:
                raise ValueError(
                    f"Number of labels ({len(self.labels)}) must equal "
                    f"number of intervals ({len(self.custom_edges) - 1})"
                )
        else:
            if self.custom_edges is not None:
                raise ValueError("custom_edges can only be specified when method is 'custom'")
            if self.labels is not None and len(self.labels) != self.bins:
                raise ValueError(f"Number of labels ({len(self.labels)}) must equal bins ({self.bins})")
        return self


class TrimWhitespaceParams(BaseModel):
    """Parameters for trimming whitespace from columns."""

    column: str


class CaseType(StrEnum):
    """Supported text casing formats for case standardization."""

    lower = "lower"
    upper = "upper"
    title = "title"
    sentence = "sentence"


class StandardizeCaseParams(BaseModel):
    """Parameters for standardizing text casing in one or all string columns."""

    column: str
    case_type: CaseType


class DropNaParams(BaseModel):
    """Parameters for dropping rows with missing/NaN values."""

    columns: list[str] | None = None

    @field_validator("columns")
    @classmethod
    def columns_must_not_be_empty(cls, v):
        if v is not None and len(v) == 0:
            raise ValueError("columns list must not be empty; omit the field to drop rows with any NaN")
        return v


class FormulaColumnParams(BaseModel):
    """Parameters for adding a computed column from a formula expression."""

    column_name: str = Field(min_length=1, max_length=255)
    expression: str = Field(min_length=1, max_length=500)

    @field_validator("column_name", "expression")
    @classmethod
    def must_not_be_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be empty")
        return v.strip()


class StringReplaceParams(BaseModel):
    """Parameters for find-and-replace on a string column."""

    column: str
    find_value: str
    replace_value: str

    @field_validator("find_value")
    @classmethod
    def find_value_must_not_be_empty(cls, v: str) -> str:
        if not v:
            raise ValueError("find_value must not be empty")
        return v


# --- Complex transformation parameter schemas ---


class DropDuplicates(BaseModel):
    """Parameters for dropping duplicate rows."""

    columns: str
    keep: DropDup | bool

    @field_validator("keep")
    @classmethod
    def keep_bool_must_be_false(cls, v):
        # pandas.drop_duplicates only accepts "first", "last", or False.
        # False means "drop all duplicates"; True is not a valid option, so
        # reject it here instead of letting pandas raise a 500 downstream.
        if v is True:
            raise ValueError('keep must be "first", "last", or false')
        return v


class AdvQuery(BaseModel):
    """Parameters for an advanced pandas query filter."""

    query: str


class GroupByParams(BaseModel):
    """Parameters for groupby aggregation."""

    columns: list[str]
    agg_column: str
    agg_function: AggFunc


class Pivot(BaseModel):
    """Parameters for creating a pivot table."""

    index: str
    column: str | None = None
    value: str
    aggfun: AggFunc


class RevertRequest(BaseModel):
    """Request body for reverting to a checkpoint."""

    checkpoint_id: uuid.UUID


# --- User log schemas ---


class UserLogsAction(BaseModel):
    """A user action to log."""

    projectId: uuid.UUID
    actionType: OperationType


class UserLogsInput(BaseModel):
    """Input wrapper for user log actions."""

    user_actions: UserLogsAction | None = None


# --- Melt transformation parameter schema ---


class MeltParams(BaseModel):
    """Parameters for the Melt (Unpivot) transformation."""

    id_vars: list[str]
    value_vars: list[str] | None = None
    var_name: str = "variable"
    value_name: str = "value"


# --- Transformation input/output schemas ---
class SampleParams(BaseModel):
    """Parameters for sampling rows from a dataset."""

    sample_size: int = Field(gt=0, description="Number of rows to sample; must be positive")
    random_seed: int | None = Field(default=None, ge=0, le=4294967295, description="Optional seed for reproducibility")


class TransformationInput(BaseModel):
    """Unified input for all transformation operations."""

    groupby_params: GroupByParams | None = None
    operation_type: OperationType
    parameters: FilterParameters | None = None
    sort_params: SortParameters | None = None
    row_params: AddOrDeleteRow | None = None
    add_col_params: AddColumn | None = None
    del_col_params: DeleteColumn | None = None
    fill_empty_params: FillEmptyParams | None = None
    drop_duplicate: DropDuplicates | None = None
    adv_query: AdvQuery | None = None
    pivot_query: Pivot | None = None
    change_cell_value: ChangeCellValue | None = None
    rename_col_params: RenameColumnParams | None = None
    cast_data_type_params: CastDataTypeParams | None = None
    trim_whitespace_params: TrimWhitespaceParams | None = None
    drop_na_params: DropNaParams | None = None
    melt_params: MeltParams | None = None
    sample_params: SampleParams | None = None
    string_replace_params: StringReplaceParams | None = None
    formula_col_params: FormulaColumnParams | None = None
    standardize_dates_params: StandardizeDatesParams | None = None
    standardize_case_params: StandardizeCaseParams | None = None
    outlier_params: OutlierParams | None = None
    scale_numeric_params: ScaleNumericParams | None = None
    clip_numeric_params: ClipNumericParams | None = None
    encode_categorical_params: EncodeCategoricalParams | None = None
    math_transform_params: MathTransformParams | None = None
    bin_numeric_params: BinNumericParams | None = None


class BasicQueryResponse(BaseModel):
    """Response for transformation operations."""

    project_id: uuid.UUID
    operation_type: str
    row_count: int
    columns: list[str]
    rows: list[list]
    dtypes: dict[str, str] = Field(default_factory=dict)
    total_rows: int | None = None
    total_pages: int | None = None
    page: int | None = None
    page_size: int | None = None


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


# --- Add-file (append) schemas ---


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


# --- Profiling response schemas ---
#
# Descriptive profiling only (dataset/column/correlation). All ``*_percentage``
# fields are 0–100. Type-specific column fields are optional: a numeric column
# fills the numeric block and leaves the categorical/datetime blocks null, etc.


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


# --- Quality assessment schemas ---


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


# --- Visualization response schemas ---
#
# One ChartSpec shape for every chart type: the backend computes aggregated data,
# the frontend maps ``chart_type`` to a renderer. Adding a chart type needs only a
# new builder + renderer case, no protocol change.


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


# --- Other response schemas ---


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
    checkpoint_id: uuid.UUID | None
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


# --- Auth schemas ---


class SignupRequest(BaseModel):
    """Request body for user signup."""

    email: EmailStr
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))
        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")
        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class SigninRequest(BaseModel):
    """Request body for user signin."""

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class UserResponse(BaseModel):
    """Public representation of a user; never exposes the password hash."""

    id: uuid.UUID
    email: str
    created_at: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


class ForgotPasswordRequest(BaseModel):
    """Request body for password reset email."""

    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class ResetPasswordRequest(BaseModel):
    """Request body for resetting password with token."""

    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))
        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")
        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class UpdateEmailRequest(BaseModel):
    """Request body for updating the authenticated user's email."""

    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class ChangePasswordRequest(BaseModel):
    """Request body for changing the authenticated user's password."""

    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))

        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")

        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class DeleteAccountRequest(BaseModel):
    """Request body for deleting the authenticated user's account."""

    password: str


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


# --- Pipeline schemas ---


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


# --- Background job schemas ---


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


# --- Merge Schemas ---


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
