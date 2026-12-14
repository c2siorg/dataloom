"""Reshaping transforms: pivot, melt and group-by."""

import pandas as pd

from app.schemas import MeltParams
from app.services.transformation_service.common import SUPPORTED_AGG_FUNCTIONS, TransformationError


def pivot_table(
    df: pd.DataFrame,
    index: str,
    value: str,
    column: str | None = None,
    aggfunc: str = "sum",
) -> pd.DataFrame:
    """Create a pivot table from the DataFrame.

    Args:
        df: Source DataFrame.
        index: Comma-separated column names for the pivot index.
        value: Column to aggregate.
        column: Optional column to pivot on.
        aggfunc: Aggregation function name.

    Returns:
        Pivoted DataFrame with string column names and reset index.
    """
    if not index or not index.strip():
        raise TransformationError("At least one index column is required for pivot table")

    index_cols = list(dict.fromkeys(c.strip() for c in index.split(",") if c.strip()))
    if not index_cols:
        raise TransformationError("At least one index column is required for pivot table")

    col = column.strip() if isinstance(column, str) and column.strip() else None

    val = value.strip() if isinstance(value, str) else value

    # Validate all required columns exist
    all_cols = index_cols + ([col] if col else []) + [val]
    missing = [c for c in all_cols if c not in df.columns]
    if missing:
        raise TransformationError(f"Columns {missing} not found in dataset")

    if val in index_cols:
        raise TransformationError(f"Value column '{val}' cannot also be an index column")

    if col and col in index_cols:
        raise TransformationError(f"Pivot column '{col}' cannot also be an index column")

    if col and col == val:
        raise TransformationError(f"Pivot column '{col}' cannot also be the value column")

    aggfunc_str = aggfunc.value if hasattr(aggfunc, "value") else str(aggfunc)
    if aggfunc_str not in SUPPORTED_AGG_FUNCTIONS:
        raise TransformationError(
            f"Unsupported aggregation function: '{aggfunc_str}'. Supported: {sorted(SUPPORTED_AGG_FUNCTIONS)}"
        )

    if aggfunc_str == "sum" and not pd.api.types.is_numeric_dtype(df[val]):
        # pandas silently concatenates strings for sum, so pivoting a text
        # column used to return joined values ("goodbad") instead of an
        # error. Reject sum explicitly so the user gets a clear 400 instead.
        # Numeric dtypes cannot hold strings, so the per-value scan below
        # only runs on object/string columns.
        non_null = df[val].dropna()
        if len(non_null) and non_null.map(lambda v: isinstance(v, str)).any():
            raise TransformationError(
                f"Cannot sum text column '{val}': 'sum' concatenates text "
                "instead of adding numbers. Cast the column to a numeric type first."
            )

    try:
        if col:
            result = pd.pivot_table(df, index=index_cols, values=val, columns=col, aggfunc=aggfunc_str)
        else:
            result = pd.pivot_table(df, index=index_cols, values=val, aggfunc=aggfunc_str)
        result.columns = [str(c) for c in result.columns]
        # Pivot column values are stringified for the result, so values that
        # differ only by type (1 and "1", e.g. from a JSON upload whose
        # records disagree on a key's type) would silently produce two
        # columns with the same name — and every later column-by-name
        # operation then acts on both at once, so deleting one of them
        # deletes both. Reject the pivot instead of producing an ambiguous
        # dataset. (A pivoted value equal to an index column name is already
        # rejected below, when reset_index cannot insert it twice.)
        duplicates = sorted({c for c in result.columns if list(result.columns).count(c) > 1})
        if duplicates:
            raise TransformationError(
                f"Pivot produces duplicate column names {duplicates}: pivot column values "
                "that differ only by type collapse to the same column name"
            )
        result.columns.name = None
        return result.reset_index()
    except (TypeError, ValueError) as exc:
        raise TransformationError(f"Cannot aggregate column '{val}' with '{aggfunc_str}': {exc}") from exc


def melt_dataframe(df: pd.DataFrame, params: MeltParams | dict, *, validate_new_input: bool = True) -> pd.DataFrame:
    """Unpivot a DataFrame from wide to long format.

    Args:
        df: Source DataFrame.
        params: MeltParams object or dictionary with id_vars, value_vars, var_name, value_name.
        validate_new_input: Apply the new-input checks (non-blank
            ``var_name``/``value_name``, non-empty ``value_vars`` list).
            Replay of an already-recorded step passes ``False`` so a history
            saved before the checks existed still restores as recorded.

    Returns:
        Melted DataFrame.

    Raises:
        TransformationError: If columns are missing or overlap, or if
            value_vars is an explicitly empty list.
    """
    if isinstance(params, dict):
        id_vars = params.get("id_vars", [])
        value_vars = params.get("value_vars")
        var_name = params.get("var_name", "variable")
        value_name = params.get("value_name", "value")
    else:
        id_vars = params.id_vars
        value_vars = params.value_vars
        var_name = params.var_name
        value_name = params.value_name

    if validate_new_input:
        var_name = var_name.strip() if isinstance(var_name, str) else ""
        value_name = value_name.strip() if isinstance(value_name, str) else ""
        if not var_name or not value_name:
            raise TransformationError("var_name and value_name cannot be empty or whitespace-only")
        # An explicitly empty value_vars list is not "melt nothing": pandas
        # returns 0 rows when id_vars are given (the dataset is wiped) and
        # melts every column when id_vars are empty. Null means "all non-id
        # columns", so an empty list here is almost certainly a mistake.
        if value_vars is not None and len(value_vars) == 0:
            raise TransformationError("value_vars must not be empty: leave it unset to melt all non-id columns")

    # Validate id_vars
    missing_id = [c for c in id_vars if c not in df.columns]
    if missing_id:
        raise TransformationError(f"ID variables {missing_id} not found in dataset")

    # Validate value_vars
    if value_vars:
        missing_val = [c for c in value_vars if c not in df.columns]
        if missing_val:
            raise TransformationError(f"Value variables {missing_val} not found in dataset")

        # Check for overlap
        overlap = set(id_vars).intersection(set(value_vars))
        if overlap:
            raise TransformationError(f"Columns cannot be both in id_vars and value_vars: {list(overlap)}")

    # Conflict: var_name/value_name must not match any id_vars (would duplicate columns in output)
    for name in [var_name, value_name]:
        if name in id_vars:
            raise TransformationError(
                f"Target column name '{name}' conflicts with an id_var column. "
                "Rename it with var_name/value_name parameters."
            )

    # Conflict: var_name and value_name are the same
    if var_name == value_name:
        raise TransformationError(f"var_name and value_name must be different (both set to '{var_name}').")

    try:
        return df.melt(id_vars=id_vars, value_vars=value_vars, var_name=var_name, value_name=value_name)
    except Exception as e:
        raise TransformationError(f"Melt operation failed: {str(e)}") from e


def group_by(df: pd.DataFrame, columns: list[str], agg_column: str, agg_function: str) -> pd.DataFrame:
    """Group DataFrame by columns and apply aggregation.

    Args:
        df: Source DataFrame.
        columns: List of column names to group by.
        agg_column: Column to aggregate.
        agg_function: One of sum, mean, count, min, max, median.

    Returns:
        Aggregated DataFrame with flat structure.

    Raises:
        TransformationError: If columns not found or invalid function.
    """
    if not columns:
        raise TransformationError("At least one group-by column is required")

    all_cols = columns + [agg_column]
    missing = [c for c in all_cols if c not in df.columns]
    if missing:
        raise TransformationError(f"Columns {missing} not found in dataset")

    # The aggregated column replaces itself in the result, so the group labels would be lost
    if agg_column in columns:
        raise TransformationError(
            f"Column '{agg_column}' is a group-by column and cannot also be the aggregation column"
        )

    agg_function_str = agg_function.value if hasattr(agg_function, "value") else str(agg_function)
    if agg_function_str not in SUPPORTED_AGG_FUNCTIONS:
        raise TransformationError(
            f"Unsupported aggregation function: '{agg_function_str}'. Supported: {sorted(SUPPORTED_AGG_FUNCTIONS)}"
        )

    if agg_function_str == "sum":
        # pandas silently concatenates strings for sum, so summing a text
        # column used to return joined values ("AliceBob") instead of an
        # error. Mean and median already fail loudly on text via pandas;
        # reject sum explicitly so the user gets a clear 400 instead.
        # Object-dtype columns holding numbers (e.g. from a mixed-type
        # upload) still sum normally, so only actual string values trip this.
        non_null = df[agg_column].dropna()
        if len(non_null) and non_null.map(lambda v: isinstance(v, str)).any():
            raise TransformationError(
                f"Cannot sum text column '{agg_column}': 'sum' concatenates text "
                "instead of adding numbers. Cast the column to a numeric type first."
            )

    try:
        result = df.groupby(columns, as_index=False)[agg_column].agg(agg_function_str)
    except (TypeError, ValueError) as exc:
        raise TransformationError(f"Cannot aggregate column '{agg_column}' with '{agg_function_str}': {exc}") from exc

    result.columns = [str(c) for c in result.columns]
    # Round only the aggregated values. Rounding every float column also
    # rewrites the group keys themselves (keys 1.231 and 1.234 both become
    # 1.23), so two distinct groups end up labelled with the same key.
    if pd.api.types.is_float_dtype(result[agg_column]):
        result[agg_column] = result[agg_column].round(2)
    return result
