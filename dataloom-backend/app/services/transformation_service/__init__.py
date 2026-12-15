"""Pure transformation functions for dataset operations.

Each function takes a DataFrame and parameters, returns a new DataFrame.
No side effects -- saving to disk is handled by the caller. The functions live
in topic modules; this package re-exports them so callers import from one place,
and the registry resolves names against it (see ``registry.resolve_transformation``).
"""

from app.services.transformation_service.cleaning import (
    cast_data_type,
    coalesce_cols,
    concat_columns,
    extract_date_part,
    fill_empty,
    map_values,
    split_column,
    standardize_case,
    standardize_dates,
    string_replace,
    text_transform,
    trim_whitespace,
)
from app.services.transformation_service.combine import (
    apply_add_file,
    apply_merge_dataset,
)
from app.services.transformation_service.common import (
    SUPPORTED_AGG_FUNCTIONS,
    TransformationError,
    get_column_type,
)
from app.services.transformation_service.formula import (
    add_formula_column,
)
from app.services.transformation_service.numeric import (
    bin_numeric,
    clip_numeric,
    encode_categorical,
    handle_outliers,
    math_transform,
    rank_numeric,
    rolling_window,
    round_numeric,
    scale_numeric,
)
from app.services.transformation_service.registry import (
    FILTER_NA_NEQ_LOG_KEY,
    TRANSFORMATION_REGISTRY,
    TransformationSpec,
    apply_logged_transformation,
    operation_label,
    operation_summary,
    resolve_transformation,
    stamp_action_details,
)
from app.services.transformation_service.reshape import (
    group_by,
    melt_dataframe,
    pivot_table,
)
from app.services.transformation_service.rows_columns import (
    add_column,
    add_row,
    advanced_query,
    apply_filter,
    apply_sort,
    change_cell_value,
    delete_column,
    delete_row,
    drop_duplicates,
    drop_na,
    rename_column,
    sample_rows,
)

__all__ = [
    "FILTER_NA_NEQ_LOG_KEY",
    "SUPPORTED_AGG_FUNCTIONS",
    "TRANSFORMATION_REGISTRY",
    "TransformationError",
    "TransformationSpec",
    "add_column",
    "add_formula_column",
    "add_row",
    "advanced_query",
    "apply_add_file",
    "apply_filter",
    "apply_logged_transformation",
    "apply_merge_dataset",
    "apply_sort",
    "bin_numeric",
    "cast_data_type",
    "change_cell_value",
    "clip_numeric",
    "concat_columns",
    "coalesce_cols",
    "delete_column",
    "delete_row",
    "drop_duplicates",
    "drop_na",
    "encode_categorical",
    "extract_date_part",
    "fill_empty",
    "get_column_type",
    "group_by",
    "handle_outliers",
    "map_values",
    "math_transform",
    "melt_dataframe",
    "operation_label",
    "operation_summary",
    "pivot_table",
    "rank_numeric",
    "rename_column",
    "resolve_transformation",
    "rolling_window",
    "round_numeric",
    "sample_rows",
    "scale_numeric",
    "split_column",
    "stamp_action_details",
    "standardize_case",
    "standardize_dates",
    "string_replace",
    "text_transform",
    "trim_whitespace",
]
