"""The Operation registry: how each logged operation is labelled, summarised and replayed."""

import sys
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from app.schemas import OperationType
from app.schemas.transforms import TEXT_MATCH_FILTER_CONDITIONS
from app.services.transformation_service.common import TransformationError
from app.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class TransformationSpec:
    """Describes how to validate, dispatch, and persist one transformation.

    Attributes:
        func: Name of the pure transformation function in this package, resolved at
            dispatch time as ``func(df, *args)``. Stored as a name (not a direct
            reference) so the function stays a patchable module-level seam.
        label: Human-readable name of the Operation, for surfaces that show a
            Transformation to a reader rather than executing it (currently the
            provenance section of a Report). Sentence case, no trailing period.
        params_field: Key of this transformation's parameters on the serialized
            ``TransformationInput`` dict (and on a log entry's ``action_details``).
            ``None`` means the transformation takes no parameter object.
        missing_error: Client-facing 400 detail raised by the execution path when
            ``params_field`` is absent. ``None`` skips the presence check (the
            parameters are optional, e.g. dropNa).
        build_args: Maps the full serialized details dict to the positional args
            passed to ``func`` after ``df``.
        replay_tolerant: When ``True``, a replay whose parameters are missing/
            incomplete is skipped (returns ``df`` unchanged) instead of raising.
        reusable: When ``False``, the operation is bound to the project it was
            logged against and may not be replayed on another one — so it cannot
            belong to a saved pipeline.
        new_input_guard: When ``True``, ``func`` accepts a
            ``validate_new_input`` keyword guarding input that was accepted
            before the guard existed. Fresh dispatch keeps the default
            (guard on); replaying a recorded step passes ``False`` so saved
            histories restore exactly as recorded.
    """

    func: str
    label: str
    params_field: str | None
    missing_error: str | None
    build_args: Callable[[dict], tuple]
    replay_tolerant: bool = False
    reusable: bool = True
    new_input_guard: bool = False


def _col_params(details: dict, field: str) -> dict:
    """Resolve column params, falling back to the legacy ``col_params`` log key."""
    return details.get(field) or details.get("col_params")


def resolve_transformation(name: str) -> Callable[..., pd.DataFrame]:
    """Resolve a registry function name to the callable the package currently exports.

    Looked up dynamically so tests (and any future wrapping) can patch the
    function on ``app.services.transformation_service`` and have both the
    execution and replay paths honor it.
    """
    return getattr(sys.modules[__package__], name)


def _merge_build_args(details: dict) -> tuple:
    """Resolve mergeDataset replay args across flat legacy logs and ``merge_params`` logs."""
    merged = {**details, **(details.get("merge_params") or {})}
    return (
        merged.get("file_path"),
        merged.get("left_on"),
        merged.get("right_on"),
        merged.get("how", "inner"),
        merged.get("suffixes", ("_left", "_right")),
        merged.get("max_rows_limit"),
    )


TRANSFORMATION_REGISTRY: dict[OperationType, TransformationSpec] = {
    OperationType.filter: TransformationSpec(
        func="apply_filter",
        label="Filter",
        params_field="parameters",
        missing_error="Filter parameters required",
        build_args=lambda d: (
            d["parameters"]["column"],
            d["parameters"]["condition"],
            d["parameters"].get("value", ""),
            d["parameters"].get("numeric_text"),
        ),
        new_input_guard=True,
    ),
    OperationType.sort: TransformationSpec(
        func="apply_sort",
        label="Sort",
        params_field="sort_params",
        missing_error="Sort parameters required",
        build_args=lambda d: (
            d["sort_params"].get("column"),
            d["sort_params"].get("ascending", True),
            d["sort_params"].get("criteria"),
        ),
    ),
    OperationType.addRow: TransformationSpec(
        func="add_row",
        label="Add row",
        params_field="row_params",
        missing_error="Row parameters required",
        build_args=lambda d: (d["row_params"]["index"],),
    ),
    OperationType.delRow: TransformationSpec(
        func="delete_row",
        label="Delete row",
        params_field="row_params",
        missing_error="Row parameters required",
        build_args=lambda d: (d["row_params"]["index"],),
    ),
    OperationType.addCol: TransformationSpec(
        func="add_column",
        label="Add column",
        params_field="add_col_params",
        missing_error="Column parameters required",
        build_args=lambda d: (
            _col_params(d, "add_col_params")["index"],
            _col_params(d, "add_col_params")["name"],
        ),
    ),
    OperationType.delCol: TransformationSpec(
        func="delete_column",
        label="Delete column",
        params_field="del_col_params",
        missing_error="Column index required",
        build_args=lambda d: (_col_params(d, "del_col_params")["index"],),
    ),
    OperationType.changeCellValue: TransformationSpec(
        func="change_cell_value",
        label="Edit cell",
        params_field="change_cell_value",
        missing_error="Cell value parameters required",
        build_args=lambda d: (
            d["change_cell_value"]["row_index"],
            d["change_cell_value"]["col_index"],
            d["change_cell_value"]["fill_value"],
        ),
    ),
    OperationType.fillEmpty: TransformationSpec(
        func="fill_empty",
        label="Fill empty values",
        params_field="fill_empty_params",
        missing_error="Fill parameters required",
        build_args=lambda d: (
            d["fill_empty_params"].get("fill_value"),
            d["fill_empty_params"].get("index"),
            d["fill_empty_params"].get("strategy", "custom"),
        ),
    ),
    OperationType.renameCol: TransformationSpec(
        func="rename_column",
        label="Rename column",
        params_field="rename_col_params",
        missing_error="Rename column parameters required",
        build_args=lambda d: (d["rename_col_params"]["col_index"], d["rename_col_params"]["new_name"]),
    ),
    OperationType.castDataType: TransformationSpec(
        func="cast_data_type",
        label="Cast data type",
        params_field="cast_data_type_params",
        missing_error="Cast data type parameters required",
        build_args=lambda d: (d["cast_data_type_params"]["column"], d["cast_data_type_params"]["target_type"]),
    ),
    OperationType.trimWhitespace: TransformationSpec(
        func="trim_whitespace",
        label="Trim whitespace",
        params_field="trim_whitespace_params",
        missing_error="Trim whitespace parameters required",
        build_args=lambda d: (d["trim_whitespace_params"]["column"],),
    ),
    OperationType.sample: TransformationSpec(
        func="sample_rows",
        label="Sample rows",
        params_field="sample_params",
        missing_error="Sample parameters required",
        build_args=lambda d: (d["sample_params"]["sample_size"], d["sample_params"].get("random_seed")),
    ),
    OperationType.stringReplace: TransformationSpec(
        func="string_replace",
        label="Replace text",
        params_field="string_replace_params",
        missing_error="String replace parameters required",
        build_args=lambda d: (
            d["string_replace_params"]["column"],
            d["string_replace_params"]["find_value"],
            d["string_replace_params"]["replace_value"],
        ),
        replay_tolerant=True,
    ),
    OperationType.dropDuplicate: TransformationSpec(
        func="drop_duplicates",
        label="Drop duplicates",
        params_field="drop_duplicate",
        missing_error="Drop duplicate parameters required",
        build_args=lambda d: (d["drop_duplicate"]["columns"], d["drop_duplicate"]["keep"]),
    ),
    OperationType.advQueryFilter: TransformationSpec(
        func="advanced_query",
        label="Advanced query filter",
        params_field="adv_query",
        missing_error="Query parameter required",
        build_args=lambda d: (d["adv_query"]["query"],),
    ),
    OperationType.pivotTables: TransformationSpec(
        func="pivot_table",
        label="Pivot table",
        params_field="pivot_query",
        missing_error="Pivot parameters required",
        build_args=lambda d: (
            d["pivot_query"]["index"],
            d["pivot_query"]["value"],
            d["pivot_query"]["column"],
            d["pivot_query"]["aggfun"],
        ),
    ),
    OperationType.dropNa: TransformationSpec(
        func="drop_na",
        label="Drop missing values",
        params_field="drop_na_params",
        missing_error=None,
        build_args=lambda d: ((d.get("drop_na_params") or {}).get("columns"),),
    ),
    OperationType.melt: TransformationSpec(
        func="melt_dataframe",
        label="Melt",
        params_field="melt_params",
        missing_error="Melt parameters required",
        new_input_guard=True,
        build_args=lambda d: (d["melt_params"],),
    ),
    OperationType.groupby: TransformationSpec(
        func="group_by",
        label="Group by",
        params_field="groupby_params",
        missing_error="GroupBy parameters required",
        build_args=lambda d: (
            d["groupby_params"]["columns"],
            d["groupby_params"]["agg_column"],
            d["groupby_params"]["agg_function"],
        ),
    ),
    # addFile is executed by the /projects/{id}/files endpoint, never by
    # /transform: TransformationInput has no add_file_params field, so a
    # /transform request with this operation always 400s at the params check.
    # The registry entry exists so save/revert/undo replay the append through
    # the same dispatch seam as every other logged operation.
    OperationType.addFile: TransformationSpec(
        func="apply_add_file",
        label="Append file",
        params_field="add_file_params",
        missing_error="Add file operations must use the /files endpoint",
        build_args=lambda d: (d["add_file_params"]["file_path"],),
        # The stored file belongs to one project, so an append cannot be replayed
        # onto another: this is what keeps addFile out of pipelines.
        reusable=False,
    ),
    OperationType.addFormulaCol: TransformationSpec(
        func="add_formula_column",
        label="Add formula column",
        params_field="formula_col_params",
        missing_error="Formula column parameters required",
        build_args=lambda d: (d["formula_col_params"]["column_name"], d["formula_col_params"]["expression"]),
        new_input_guard=True,
    ),
    OperationType.standardizeDates: TransformationSpec(
        func="standardize_dates",
        label="Standardize dates",
        params_field="standardize_dates_params",
        missing_error="Standardize dates parameters required",
        build_args=lambda d: (
            d["standardize_dates_params"]["column"],
            d["standardize_dates_params"]["output_format"],
        ),
    ),
    OperationType.standardizeCase: TransformationSpec(
        func="standardize_case",
        label="Standardize text case",
        params_field="standardize_case_params",
        missing_error="Standardize case parameters required",
        build_args=lambda d: (
            d["standardize_case_params"]["column"],
            d["standardize_case_params"]["case_type"],
        ),
    ),
    OperationType.mergeDataset: TransformationSpec(
        func="apply_merge_dataset",
        label="Merge dataset",
        params_field="merge_params",
        missing_error="Merge dataset operations must use the /merge endpoint",
        build_args=_merge_build_args,
        reusable=False,
    ),
    OperationType.handleOutliers: TransformationSpec(
        func="handle_outliers",
        label="Handle outliers",
        params_field="outlier_params",
        missing_error="Outlier parameters required",
        build_args=lambda d: (
            d["outlier_params"]["column"],
            d["outlier_params"].get("method", "iqr"),
            d["outlier_params"].get("action", "clip"),
            d["outlier_params"].get("sensitivity"),
            d["outlier_params"].get("lower_percentile"),
            d["outlier_params"].get("upper_percentile"),
            d["outlier_params"].get("flag_column"),
        ),
        reusable=True,
        new_input_guard=True,
    ),
    OperationType.scaleNumeric: TransformationSpec(
        func="scale_numeric",
        label="Scale numeric features",
        params_field="scale_numeric_params",
        missing_error="Scale numeric parameters required",
        build_args=lambda d: (
            d["scale_numeric_params"]["column"],
            d["scale_numeric_params"].get("method", "minmax"),
            d["scale_numeric_params"].get("target_min", 0.0),
            d["scale_numeric_params"].get("target_max", 1.0),
            d["scale_numeric_params"].get("output_column"),
        ),
        reusable=True,
        new_input_guard=True,
    ),
    OperationType.clipNumeric: TransformationSpec(
        func="clip_numeric",
        label="Clamp numeric values to boundaries",
        params_field="clip_numeric_params",
        missing_error="Clip numeric parameters required",
        build_args=lambda d: (
            d["clip_numeric_params"]["column"],
            d["clip_numeric_params"].get("lower"),
            d["clip_numeric_params"].get("upper"),
            d["clip_numeric_params"].get("output_column"),
            # Steps recorded before the version marker existed are version 1.
            d["clip_numeric_params"].get("version", 1),
        ),
        reusable=True,
        # Legacy (version 1) behaviour applies only to history replay;
        # pipeline runs on new data get the current behaviour.
        new_input_guard=True,
    ),
    OperationType.encodeCategorical: TransformationSpec(
        func="encode_categorical",
        label="Encode categorical variables",
        params_field="encode_categorical_params",
        missing_error="Encode categorical parameters required",
        build_args=lambda d: (
            d["encode_categorical_params"]["column"],
            d["encode_categorical_params"].get("method", "one_hot"),
            d["encode_categorical_params"].get("prefix"),
            d["encode_categorical_params"].get("drop_first", False),
            d["encode_categorical_params"].get("max_categories", 50),
            d["encode_categorical_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.mathTransform: TransformationSpec(
        func="math_transform",
        label="Apply mathematical function",
        params_field="math_transform_params",
        missing_error="Math transform parameters required",
        build_args=lambda d: (
            d["math_transform_params"]["column"],
            d["math_transform_params"].get("func", "log"),
            d["math_transform_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.binNumeric: TransformationSpec(
        func="bin_numeric",
        label="Bin numeric values into intervals",
        params_field="bin_numeric_params",
        missing_error="Bin numeric parameters required",
        build_args=lambda d: (
            d["bin_numeric_params"]["column"],
            d["bin_numeric_params"].get("method", "equal_width"),
            d["bin_numeric_params"].get("bins", 5),
            d["bin_numeric_params"].get("custom_edges"),
            d["bin_numeric_params"].get("labels"),
            d["bin_numeric_params"].get("include_lowest", True),
            d["bin_numeric_params"].get("right", True),
            d["bin_numeric_params"].get("output_column"),
        ),
        reusable=True,
        new_input_guard=True,
    ),
    OperationType.textTransform: TransformationSpec(
        func="text_transform",
        label="Transform text casing and patterns",
        params_field="text_transform_params",
        missing_error="Text transform parameters required",
        build_args=lambda d: (
            d["text_transform_params"]["column"],
            d["text_transform_params"].get("mode", "alphanumeric_only"),
            d["text_transform_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.splitCol: TransformationSpec(
        func="split_column",
        label="Split column",
        params_field="split_col_params",
        missing_error="Split column parameters required",
        build_args=lambda d: (
            d["split_col_params"]["column"],
            d["split_col_params"]["delimiter"],
            d["split_col_params"]["new_columns"],
            d["split_col_params"].get("drop_source", False),
        ),
        reusable=True,
    ),
    OperationType.concatCols: TransformationSpec(
        func="concat_columns",
        label="Concatenate columns",
        params_field="concat_cols_params",
        missing_error="Concatenate columns parameters required",
        build_args=lambda d: (
            d["concat_cols_params"]["columns"],
            d["concat_cols_params"].get("separator", ""),
            d["concat_cols_params"]["new_column"],
            d["concat_cols_params"].get("skip_nulls", True),
            d["concat_cols_params"].get("drop_sources", False),
        ),
        reusable=True,
    ),
    OperationType.extractDatePart: TransformationSpec(
        func="extract_date_part",
        label="Extract datetime component",
        params_field="extract_date_part_params",
        missing_error="Extract date part parameters required",
        build_args=lambda d: (
            d["extract_date_part_params"]["column"],
            d["extract_date_part_params"].get("component", "year"),
            d["extract_date_part_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.rollingWindow: TransformationSpec(
        func="rolling_window",
        label="Compute rolling window aggregation",
        params_field="rolling_window_params",
        missing_error="Rolling window parameters required",
        build_args=lambda d: (
            d["rolling_window_params"]["column"],
            d["rolling_window_params"].get("func", "mean"),
            d["rolling_window_params"].get("window_size", 3),
            d["rolling_window_params"].get("min_periods"),
            d["rolling_window_params"].get("center", False),
            d["rolling_window_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.rankNumeric: TransformationSpec(
        func="rank_numeric",
        label="Rank numeric values",
        params_field="rank_numeric_params",
        missing_error="Rank numeric parameters required",
        build_args=lambda d: (
            d["rank_numeric_params"]["column"],
            d["rank_numeric_params"].get("method", "average"),
            d["rank_numeric_params"].get("ascending", True),
            d["rank_numeric_params"].get("pct", False),
            d["rank_numeric_params"].get("na_option", "keep"),
            d["rank_numeric_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.coalesceCols: TransformationSpec(
        func="coalesce_cols",
        label="Coalesce columns",
        params_field="coalesce_cols_params",
        missing_error="Coalesce columns parameters required",
        build_args=lambda d: (
            d["coalesce_cols_params"]["columns"],
            d["coalesce_cols_params"]["output_column"],
            d["coalesce_cols_params"].get("drop_source_columns", False),
        ),
        reusable=True,
    ),
    OperationType.roundNumeric: TransformationSpec(
        func="round_numeric",
        label="Round numeric values",
        params_field="round_numeric_params",
        missing_error="Round numeric parameters required",
        build_args=lambda d: (
            d["round_numeric_params"]["column"],
            d["round_numeric_params"].get("mode", "round"),
            d["round_numeric_params"].get("decimals", 0),
            d["round_numeric_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.mapValues: TransformationSpec(
        func="map_values",
        label="Map column values",
        params_field="map_values_params",
        missing_error="Map values parameters required",
        build_args=lambda d: (
            d["map_values_params"]["column"],
            d["map_values_params"]["mapping"],
            d["map_values_params"].get("default_value"),
            d["map_values_params"].get("preserve_unmapped", True),
            d["map_values_params"].get("output_column"),
        ),
        reusable=True,
    ),
    OperationType.regexTransform: TransformationSpec(
        func="regex_transform",
        label="Apply regex transform",
        params_field="regex_transform_params",
        missing_error="Regex transform parameters required",
        build_args=lambda d: (
            d["regex_transform_params"]["column"],
            d["regex_transform_params"].get("action", "replace"),
            d["regex_transform_params"].get("pattern", ""),
            d["regex_transform_params"].get("replacement", ""),
            d["regex_transform_params"].get("case_sensitive", True),
            d["regex_transform_params"].get("output_column"),
        ),
        reusable=True,
    ),
}

# Fail loudly at import if a new OperationType is added without a registry entry,
# keeping the enum and the registry from drifting apart.
_missing = set(OperationType) - set(TRANSFORMATION_REGISTRY)

if _missing:
    raise RuntimeError(f"OperationType members missing a TRANSFORMATION_REGISTRY entry: {sorted(_missing)}")


def operation_label(action_type: str) -> str:
    """Return the human-readable name of an Operation.

    Falls back to the raw ``action_type`` for an operation the registry does not
    know, so a log entry written by an older or newer version still reads as
    something rather than blowing up a Report.
    """
    spec = TRANSFORMATION_REGISTRY.get(action_type)
    return spec.label if spec else str(action_type)


# Set by the server for replay, not something the user chose.
_INTERNAL_PARAMS = frozenset({"numeric_text", "version"})


def _summary_value(value: object) -> str:
    """Render one parameter value for a reader, not for a debugger."""
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def operation_summary(action_type: str, action_details: dict, max_length: int = 90) -> str:
    """Summarize one Transformation's parameters as a single line.

    Reads the operation's own ``params_field`` off the serialized details, so the
    summary shows what the user chose without a bespoke formatter per Operation.
    Returns "" when the operation took no parameters.
    """
    spec = TRANSFORMATION_REGISTRY.get(action_type)
    if spec is None or spec.params_field is None:
        return ""

    params = action_details.get(spec.params_field) or action_details.get("col_params")
    if not isinstance(params, dict) or not params:
        return ""

    parts = [
        f"{key}: {_summary_value(value)}"
        for key, value in params.items()
        if key not in _INTERNAL_PARAMS and value not in (None, "", [], {})
    ]
    summary = ", ".join(parts)
    return summary if len(summary) <= max_length else summary[: max_length - 1] + "…"


def stamp_new_input(action_type: str, action_details: dict) -> dict:
    """Return a step's details as a fresh run logs them.

    A text-match filter saved without ``numeric_text`` runs with today's
    matching, so it has to be logged that way or a later replay of the log
    restores different rows. A clip step saved without ``version`` likewise
    runs with the current out-of-range bound handling, so it is logged as
    version 2 rather than replaying later as a legacy version 1 step.
    """
    if action_type == OperationType.clipNumeric:
        params = action_details.get("clip_numeric_params")
        if not isinstance(params, dict):
            return action_details
        return {**action_details, "clip_numeric_params": {**params, "version": 2}}
    if action_type != OperationType.filter:
        return action_details
    params = action_details.get("parameters")
    if not isinstance(params, dict) or params.get("condition") not in TEXT_MATCH_FILTER_CONDITIONS:
        return action_details
    return {**action_details, "parameters": {**params, "numeric_text": "display"}}


def apply_logged_transformation(
    df: pd.DataFrame, action_type: str, action_details: dict, *, replay: bool = False
) -> pd.DataFrame:
    """Apply a logged transformation from its serialized form.

    Each action_details dict contains the serialized parameters from the
    original TransformationInput, so dispatch resolves through the same
    TRANSFORMATION_REGISTRY the execution path uses.

    Args:
        df: Source DataFrame.
        action_type: The operation type string.
        action_details: Dict of the full transformation parameters.
        replay: ``True`` when rebuilding a project's own recorded history
            (checkpoint restore, revert): steps recorded before a
            ``new_input_guard`` existed must reproduce their saved result, so
            the guard is switched off. Applying recorded steps to new data
            (a pipeline run) leaves it ``False`` and the guard applies.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the transformation cannot be applied.
    """
    spec = TRANSFORMATION_REGISTRY.get(action_type)
    if spec is None:
        logger.warning("Unknown action type in log replay: %s", action_type)
        raise TransformationError(f"Unknown action type in log replay: {action_type}")

    try:
        args = spec.build_args(action_details)
    except (KeyError, TypeError):
        if spec.replay_tolerant:
            logger.warning("Missing params for %s replay: %s", action_type, action_details)
            return df
        raise

    kwargs = {"validate_new_input": False} if replay and spec.new_input_guard else {}
    return resolve_transformation(spec.func)(df, *args, **kwargs)
