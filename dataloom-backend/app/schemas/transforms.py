"""Request schemas for transformations: per-operation parameters, TransformationInput and the transform response."""

import math
import uuid
from enum import StrEnum
from typing import Any, Literal

import regex
from pydantic import BaseModel, Field, FiniteFloat, field_validator, model_validator

from app.schemas.enums import AggFunc, DropDup, FillStrategy, FilterCondition, OperationType

_VALUELESS_FILTER_CONDITIONS = {FilterCondition.IS_EMPTY, FilterCondition.IS_NOT_EMPTY}
_EMPTY_STRING_ALLOWED_CONDITIONS = {FilterCondition.EQ, FilterCondition.NEQ}
TEXT_MATCH_FILTER_CONDITIONS = {
    FilterCondition.CONTAINS,
    FilterCondition.NOT_CONTAINS,
    FilterCondition.STARTS_WITH,
    FilterCondition.ENDS_WITH,
}


class FilterParameters(BaseModel):
    """Parameters for a column filter operation."""

    column: str
    condition: FilterCondition
    value: str = ""
    numeric_text: Literal["display"] | None = None

    @model_validator(mode="after")
    def validate_value_for_condition(self):
        # Set by the server, never taken from the client: it is logged with the
        # step so a replay knows the step matched whole numbers as displayed.
        self.numeric_text = "display" if self.condition in TEXT_MATCH_FILTER_CONDITIONS else None
        if self.condition in _VALUELESS_FILTER_CONDITIONS:
            return self
        if "value" not in self.model_fields_set:
            raise ValueError(f"value is required for filter condition '{self.condition}'")
        if self.value == "" and self.condition not in _EMPTY_STRING_ALLOWED_CONDITIONS:
            raise ValueError(f"value must be non-empty for filter condition '{self.condition}'")
        return self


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
    target_min: float = Field(default=0.0, allow_inf_nan=False)
    target_max: float = Field(default=1.0, allow_inf_nan=False)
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
    # Recorded-step marker, not a user choice: steps logged before the
    # out-of-range bound fix carry no version and replay with the old
    # wrapping behaviour, so saved histories restore as recorded. New
    # requests always log the current version; a client-supplied older
    # version is rejected rather than honoured.
    version: Literal[2] = 2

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


class TextTransformCase(StrEnum):
    """Supported text transformation modes not covered by standardizeCase."""

    alphanumeric_only = "alphanumeric_only"
    capitalize = "capitalize"


class TextTransformParams(BaseModel):
    """Parameters for pattern cleaning and capitalize transformation on text columns."""

    column: str
    mode: TextTransformCase = TextTransformCase.alphanumeric_only
    output_column: str | None = None


class DateComponent(StrEnum):
    """Supported datetime component fields."""

    year = "year"
    month = "month"
    day = "day"
    day_of_week = "day_of_week"
    hour = "hour"
    quarter = "quarter"


class ExtractDatePartParams(BaseModel):
    """Parameters for extracting individual date or time components."""

    column: str
    component: DateComponent = DateComponent.year
    output_column: str | None = None


class RollingAggFunc(StrEnum):
    """Supported rolling and cumulative window aggregation functions."""

    mean = "mean"
    sum = "sum"
    min = "min"
    max = "max"
    std = "std"
    median = "median"
    cumsum = "cumsum"
    cummax = "cummax"
    cummin = "cummin"


class RollingWindowParams(BaseModel):
    """Parameters for computing rolling or cumulative window aggregations on a numeric column."""

    column: str
    func: RollingAggFunc = RollingAggFunc.mean
    window_size: int = Field(default=3, ge=1, le=1000)
    min_periods: int | None = Field(default=None, ge=1, le=1000)
    center: bool = False
    output_column: str | None = None

    @model_validator(mode="after")
    def validate_min_periods(self):
        cumulative_funcs = {RollingAggFunc.cumsum, RollingAggFunc.cummax, RollingAggFunc.cummin}
        if self.func not in cumulative_funcs and self.min_periods is not None and self.min_periods > self.window_size:
            raise ValueError(f"min_periods ({self.min_periods}) cannot exceed window_size ({self.window_size})")
        return self


class RankMethod(StrEnum):
    """Supported tie-breaking methods for numeric ranking."""

    average = "average"
    min = "min"
    max = "max"
    first = "first"
    dense = "dense"


class RankNaOption(StrEnum):
    """How missing values are handled when ranking."""

    keep = "keep"
    top = "top"
    bottom = "bottom"


class RankNumericParams(BaseModel):
    """Parameters for computing rank or percentile rank on a numeric column."""

    column: str
    method: RankMethod = RankMethod.average
    ascending: bool = True
    pct: bool = False
    na_option: RankNaOption = RankNaOption.keep
    output_column: str | None = None


class CoalesceColsParams(BaseModel):
    """Parameters for coalescing multiple columns into the first non-null value."""

    columns: list[str] = Field(min_length=2)
    output_column: str
    drop_source_columns: bool = False

    @field_validator("output_column")
    @classmethod
    def output_column_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("output_column must not be empty")
        return v.strip()


class RoundingMode(StrEnum):
    """Supported rounding modes for numeric columns."""

    round = "round"
    floor = "floor"
    ceil = "ceil"
    trunc = "trunc"


class RoundNumericParams(BaseModel):
    """Parameters for rounding, flooring, ceiling, or truncating a numeric column."""

    column: str
    mode: RoundingMode = RoundingMode.round
    decimals: int = Field(default=0, ge=-6, le=12)
    output_column: str | None = None


MappingValue = str | int | FiniteFloat | bool | None


class MapValuesParams(BaseModel):
    """Parameters for mapping discrete column values via a lookup dictionary."""

    column: str
    mapping: dict[str, MappingValue] = Field(min_length=1)
    default_value: MappingValue = None
    preserve_unmapped: bool = True
    output_column: str | None = None


class RegexAction(StrEnum):
    """Supported regular-expression actions for text columns."""

    replace = "replace"
    extract = "extract"
    match = "match"


def validate_regex_replacement(compiled: regex.Pattern, replacement: str) -> None:
    """Validate a regex replacement template independently of any matching input.

    ``compiled.sub(replacement, "")`` in the ``regex`` library skips template
    parsing whenever no match occurs, so invalid escapes or group references
    would otherwise pass validation on non-matching inputs.
    """
    try:
        items = regex._main._compile_replacement_helper(compiled, replacement)
    except (regex.error, IndexError) as err:
        raise ValueError(f"Invalid regex replacement '{replacement}': {err}") from err
    for item in items:
        if isinstance(item, int) and (item < 0 or item > compiled.groups):
            raise ValueError(
                f"Invalid regex replacement '{replacement}': invalid group reference {item}"
            )


class RegexTransformParams(BaseModel):
    """Parameters for regex-based replace, extract, or match on a text column."""

    column: str
    action: RegexAction = RegexAction.replace
    pattern: str = Field(min_length=1, max_length=500)
    replacement: str = Field(default="", max_length=500)
    case_sensitive: bool = True
    output_column: str | None = None

    @field_validator("pattern")
    @classmethod
    def validate_regex_pattern(cls, v: str) -> str:
        try:
            regex.compile(v)
        except regex.error as err:
            raise ValueError(f"Invalid regular expression: {err}") from err
        return v

    @model_validator(mode="after")
    def validate_replacement_template(self):
        if self.action == RegexAction.replace:
            flags = 0 if self.case_sensitive else regex.IGNORECASE
            validate_regex_replacement(regex.compile(self.pattern, flags=flags), self.replacement)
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


class SplitColumnParams(BaseModel):
    """Parameters for splitting a text column on a literal delimiter."""

    column: str
    delimiter: str = Field(min_length=1, max_length=100)
    new_columns: list[str] = Field(min_length=2, max_length=20)
    drop_source: bool = False

    @field_validator("column")
    @classmethod
    def column_must_not_be_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("column must not be empty")
        return v

    @field_validator("new_columns")
    @classmethod
    def validate_new_columns(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in v:
            name = raw.strip() if isinstance(raw, str) else ""
            if not name:
                raise ValueError("Output column names must not be empty or whitespace")
            if len(name) > 255:
                raise ValueError("Output column names must be at most 255 characters")
            if name in seen:
                raise ValueError(f"Duplicate output column name '{name}' in new_columns")
            seen.add(name)
            cleaned.append(name)
        return cleaned

    @model_validator(mode="after")
    def validate_no_source_clash(self):
        source_stripped = self.column.strip()
        for name in self.new_columns:
            if name == source_stripped:
                raise ValueError(f"Output column '{name}' clashes with source column '{self.column}'")
        return self


class ConcatColumnsParams(BaseModel):
    """Parameters for concatenating two or more columns into a new column."""

    columns: list[str] = Field(min_length=2, max_length=50)
    separator: str = Field(default="", max_length=100)
    new_column: str = Field(min_length=1, max_length=255)
    skip_nulls: bool = True
    drop_sources: bool = False

    @field_validator("columns")
    @classmethod
    def validate_columns(cls, v: list[str]) -> list[str]:
        seen: set[str] = set()
        for col in v:
            if not isinstance(col, str) or not col.strip():
                raise ValueError("Source column names must not be empty or whitespace")
            stripped = col.strip()
            if stripped in seen:
                raise ValueError(f"Duplicate column '{col}' in columns")
            seen.add(stripped)
        return v

    @field_validator("new_column")
    @classmethod
    def validate_new_column(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("new_column must not be empty or whitespace")
        return v.strip()

    @model_validator(mode="after")
    def validate_no_source_clash(self):
        source_stripped = {c.strip() for c in self.columns}
        if self.new_column in source_stripped:
            raise ValueError(f"Output column '{self.new_column}' clashes with a source column")
        return self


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


class MeltParams(BaseModel):
    """Parameters for the Melt (Unpivot) transformation."""

    id_vars: list[str]
    value_vars: list[str] | None = None
    var_name: str = "variable"
    value_name: str = "value"

    @field_validator("var_name", "value_name")
    @classmethod
    def _validate_non_blank_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("var_name and value_name cannot be empty or whitespace-only")
        return stripped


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
    text_transform_params: TextTransformParams | None = None
    split_col_params: SplitColumnParams | None = None
    concat_cols_params: ConcatColumnsParams | None = None
    extract_date_part_params: ExtractDatePartParams | None = None
    rolling_window_params: RollingWindowParams | None = None
    rank_numeric_params: RankNumericParams | None = None
    coalesce_cols_params: CoalesceColsParams | None = None
    round_numeric_params: RoundNumericParams | None = None
    map_values_params: MapValuesParams | None = None
    regex_transform_params: RegexTransformParams | None = None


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
