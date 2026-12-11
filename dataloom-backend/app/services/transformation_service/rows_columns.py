"""Row and column edits: filter, sort, add/delete, cell edits, rename, dedupe, drop-missing, sampling and queries."""

import math
import re

import pandas as pd
from fastapi import HTTPException

from app.services.transformation_service.common import (
    TransformationError,
    _parse_bool,
    _resolve_column,
    get_column_type,
)
from app.utils.logging import get_logger
from app.utils.security import QUERY_PARSE_ERROR_DETAIL, prepare_query_expression

logger = get_logger(__name__)


def _match_text(col: pd.Series, *, as_displayed: bool) -> pd.Series:
    """Text form of a column for the text-match filter conditions.

    A whole-number column with a missing value is stored as float, so a plain
    ``astype(str)`` turns 15 into "15.0". With ``as_displayed`` the trailing
    ".0" is dropped so the text matches what the table shows.
    """
    text = col.astype(str)
    if as_displayed and pd.api.types.is_float_dtype(col):
        text = text.str.replace(r"\.0$", "", regex=True)
    return text


def apply_filter(
    df: pd.DataFrame,
    column: str,
    condition: str,
    value: str = "",
    numeric_text: str | None = "display",
    *,
    validate_new_input: bool = True,
) -> pd.DataFrame:
    """Filter DataFrame rows by a column condition.

    Automatically casts value to float for numeric columns.
    Column names are matched exactly, or by their stripped form when that is unambiguous.

    Args:
        df: Source DataFrame.
        column: Column name to filter on.
        condition: One of '=', '!=', '>', '<', '>=', '<=', 'contains',
            'not_contains', 'starts_with', 'ends_with', 'is_empty', 'is_not_empty'.
        value: The comparison value (as string, cast if needed; unused for
            'is_empty' and 'is_not_empty').
        numeric_text: How the text-match conditions ('contains',
            'not_contains', 'starts_with', 'ends_with') read a float column.
            "display" matches a whole number as it is shown (15, not "15.0").
            A step logged before this existed has no value here.
        validate_new_input: ``False`` when replaying a project's own recorded
            history. A recorded step without ``numeric_text`` then keeps the
            old "15.0" text form, so saved histories restore as recorded.

    Returns:
        Filtered DataFrame.

    Raises:
        TransformationError: If column not found or condition unsupported.
    """
    column = _resolve_column(df, column)

    # Cast value to numeric or boolean if the column is (for comparison operators)
    col_type = get_column_type(df, column)
    if col_type == "numeric" and condition in ("=", "!=", ">", "<", ">=", "<="):
        try:
            value = float(value)
        except ValueError:
            raise TransformationError(f"Invalid numeric value: {value}") from None
        if math.isnan(value):
            # NaN never equals anything, not even itself, so "=" would
            # silently return no rows (even when the column holds NaN) and
            # "!=" would silently return every row including the NaN ones.
            raise TransformationError(
                "Invalid numeric value: 'nan' never matches any row "
                "(NaN is never equal to itself). Use dropNa to remove missing values."
            )
    elif col_type == "boolean" and condition in ("=", "!=", ">", "<", ">=", "<="):
        parsed = _parse_bool(value)
        if parsed is None:
            raise TransformationError(
                f"Invalid boolean value: {value}. Expected one of: true/false, 1/0, yes/no, t/f, y/n, on/off."
            )
        value = parsed
    elif pd.api.types.is_datetime64_any_dtype(df[column].dtype) and condition in ("=", "!=", ">", "<", ">=", "<="):
        # Numeric and boolean columns validate their filter value above; a
        # datetime column got no equivalent check, so an unparseable value
        # reached pandas and raised a raw TypeError (HTTP 500). Validate
        # parseability here (the original string is kept, so pandas still
        # does the actual comparison) and reject anything unparseable.
        try:
            pd.to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            raise TransformationError(f"Invalid datetime value: {value}") from None
    elif pd.api.types.is_timedelta64_dtype(df[column].dtype) and condition in ("=", "!=", ">", "<", ">=", "<="):
        # Same hole as the datetime branch above, for durations: without a
        # parseability check, an unparseable value silently returns no rows
        # for "=" (and every row, NaT ones included, for "!="), because a
        # timedelta never equals a string. Validate here and reject it.
        try:
            pd.to_timedelta(value)
        except (ValueError, TypeError, OverflowError):
            raise TransformationError(f"Invalid timedelta value: {value}") from None

    as_displayed = validate_new_input or numeric_text == "display"

    def text(col: pd.Series) -> pd.Series:
        return _match_text(col, as_displayed=as_displayed)

    def contains_mask(col: pd.Series, val: str) -> pd.Series:
        mask = text(col).str.contains(val, na=False, case=False, regex=False)
        if pd.api.types.is_numeric_dtype(col.dtype) and "." in str(val):
            mask |= col.map(lambda item: False if pd.isna(item) else str(item) == str(val))
        return mask

    ops = {
        "=": lambda col, val: (
            df[col.notna() & (col.astype(str).str.lower() == val.lower())]
            if pd.api.types.is_string_dtype(col) or pd.api.types.is_object_dtype(col)
            else df[col == val]
        ),
        "!=": lambda col, val: (
            df[col.isna() | (col.astype(str).str.lower() != val.lower())]
            if pd.api.types.is_string_dtype(col) or pd.api.types.is_object_dtype(col)
            else df[col != val]
        ),
        ">": lambda col, val: df[col > val],
        "<": lambda col, val: df[col < val],
        ">=": lambda col, val: df[col >= val],
        "<=": lambda col, val: df[col <= val],
        "contains": lambda col, val: df[col.notna() & contains_mask(col, val)],
        "not_contains": lambda col, val: df[col.isna() | ~contains_mask(col, val)],
        "starts_with": lambda col, val: df[col.notna() & text(col).str.lower().str.startswith(val.lower(), na=False)],
        "ends_with": lambda col, val: df[col.notna() & text(col).str.lower().str.endswith(val.lower(), na=False)],
        "is_empty": lambda col, _val: df[col.isna()],
        "is_not_empty": lambda col, _val: df[col.notna()],
    }

    condition_str = condition.value if hasattr(condition, "value") else str(condition)

    if condition_str not in ops:
        raise TransformationError(f"Unsupported filter condition: {condition_str}")

    try:
        return ops[condition_str](df[column], value)
    except (TypeError, ValueError) as exc:
        # Ordering comparisons on values that cannot be compared (e.g. a
        # mixed-type object column, or a tz-aware column against a naive
        # value) must surface as a client error, not a 500.
        raise TransformationError(
            f"Cannot apply filter condition '{condition_str}' to column '{column}': {exc}"
        ) from exc


def apply_sort(
    df: pd.DataFrame,
    column: str | None = None,
    ascending: bool = True,
    criteria: list[dict] | None = None,
) -> pd.DataFrame:
    """Sort a DataFrame by one or more columns.

    Supports both single-column (backward compatible) and multi-column sorting.

    Args:
        df: Source DataFrame.
        column: Single column name (backward compatible).
        ascending: Sort direction for single-column sort.
        criteria: List of dicts with 'column' and 'ascending' keys for multi-column sort.

    Returns:
        Sorted DataFrame.
    """
    if criteria is not None:
        if len(criteria) == 0:
            raise TransformationError("At least one sort criterion is required")

        columns = []
        ascending_list = []

        for criterion in criteria:
            col_name = criterion.get("column")
            if not col_name:
                raise TransformationError("Column name is required for each sort criterion")
            if col_name not in df.columns:
                raise TransformationError(f"Column '{col_name}' not found")
            columns.append(col_name)
            ascending_list.append(criterion.get("ascending", True))

        try:
            return df.sort_values(by=columns, ascending=ascending_list)
        except TypeError as e:
            # A column can hold mixed Python types (e.g. a JSON upload whose
            # records disagree on a key's type); pandas then cannot compare
            # its values, which is a client error, not a server fault.
            raise TransformationError(
                f"Cannot sort by columns {columns}: values have mixed types that cannot be compared"
            ) from e

    # Single-column mode (backward compatible)
    if column is None:
        raise TransformationError("Column name is required for sorting")
    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")
    try:
        return df.sort_values(by=column, ascending=ascending)
    except TypeError as e:
        # See the criteria path above: mixed-type values cannot be compared.
        raise TransformationError(
            f"Cannot sort by column '{column}': values have mixed types that cannot be compared"
        ) from e


def add_row(df: pd.DataFrame, index: int) -> pd.DataFrame:
    """Insert a blank row at the specified index.

    Args:
        df: Source DataFrame.
        index: Row position for insertion.

    Returns:
        DataFrame with new row inserted.
    """
    if index < 0 or index > len(df):
        raise TransformationError(f"Row index {index} out of range (0-{len(df)})")

    # Use real missing values so numeric columns stay numeric (a " " placeholder
    # turned them into text and broke sort/filter on them).
    new_row = df.iloc[:0].reindex([index])
    result = pd.concat([df.iloc[:index], new_row, df.iloc[index:]]).reset_index(drop=True)

    # A missing value would upcast int columns to float and bool columns to
    # object; keep them typed with pandas' nullable Int64 and boolean dtypes.
    for column in df.columns:
        if pd.api.types.is_bool_dtype(df[column]):
            result[column] = result[column].astype("boolean")
        elif pd.api.types.is_integer_dtype(df[column]):
            result[column] = result[column].astype("Int64")
    return result


def delete_row(df: pd.DataFrame, index: int) -> pd.DataFrame:
    """Delete the row at the specified index.

    Args:
        df: Source DataFrame.
        index: Row position to delete.

    Returns:
        DataFrame with row removed.
    """
    if index < 0 or index >= len(df):
        raise TransformationError(f"Row index {index} out of range (0-{len(df) - 1})")
    return pd.concat([df.iloc[:index], df.iloc[index + 1 :]]).reset_index(drop=True)


def add_column(df: pd.DataFrame, index: int, name: str) -> pd.DataFrame:
    """Insert a new empty column at the specified position.

    Args:
        df: Source DataFrame.
        index: Column position for insertion.
        name: Name for the new column.

    Returns:
        DataFrame with new column inserted.
    """
    if index < 0 or index > len(df.columns):
        raise TransformationError(f"Column index {index} out of range (0-{len(df.columns)})")

    if any(str(col).strip() == name.strip() for col in df.columns):
        raise TransformationError(f"Column '{name}' already exists. Please choose a different name.")

    df = df.copy()
    df.insert(index, name, None)
    return df


def delete_column(df: pd.DataFrame, index: int) -> pd.DataFrame:
    """Delete the column at the specified index.

    Args:
        df: Source DataFrame.
        index: Column position to delete.

    Returns:
        DataFrame with column removed.
    """
    if index < 0 or index >= len(df.columns):
        raise TransformationError(f"Column index {index} out of range (0-{len(df.columns) - 1})")

    if len(df.columns) == 1:
        # Deleting the only column leaves a zero-column frame. Saving that
        # writes an empty file, and the next read of a CSV/TSV working copy
        # fails with "No columns to parse from file", so the project stops
        # loading until an undo or revert. A dataset with no columns is not
        # a usable state, so refuse it here instead of persisting it.
        raise TransformationError("Cannot delete the only remaining column")

    column_name = df.columns[index]
    return df.drop(column_name, axis=1)


def change_cell_value(
    df: pd.DataFrame,
    row_index: int,
    col_index: int,
    value,
) -> pd.DataFrame:
    """Update a single cell value.

    Note: col_index is 1-based from the frontend (skipping S.No. column).

    Args:
        df: Source DataFrame.
        row_index: Row position (0-based).
        col_index: Column position (1-based from frontend).
        value: New cell value.

    Returns:
        DataFrame with updated cell.

    Raises:
        TransformationError: If an index is out of bounds, a numeric value is
            invalid or non-finite, a datetime value has an invalid format, or
            pandas cannot store the converted value in the target column.
    """
    df = df.copy()

    # col_index is 1-based (1..len(columns)); row_index is 0-based. Guard both
    # ends so a negative index can't silently wrap to the wrong cell.
    if row_index < 0 or row_index >= len(df) or col_index < 1 or col_index >= len(df.columns) + 1:
        raise TransformationError("Row or column index out of bounds")

    # col_index is 1-based from frontend (accounting for S.No. column)
    column_name = df.columns[col_index - 1]

    # Cast value to match the column's existing dtype so pandas doesn't reject
    # string values for numeric columns (the frontend always sends strings).
    col_dtype = df[column_name].dtype

    if value == "" or value is None:
        if pd.api.types.is_integer_dtype(col_dtype):
            # A plain numpy int64 column has no null sentinel, and assigning
            # None raises or upcasts to object. Use pandas' nullable Int64
            # dtype (matching boolean) so the column stays integer.
            df[column_name] = df[column_name].astype("Int64")
            value = pd.NA
        elif pd.api.types.is_float_dtype(col_dtype):
            # Float columns already support NaN natively.
            value = float("nan")
        elif pd.api.types.is_bool_dtype(col_dtype):
            # A plain numpy bool column has no null sentinel either, and
            # assigning None raises. Use pandas' nullable boolean dtype (the
            # same one add_row uses) so the column stays boolean.
            df[column_name] = df[column_name].astype("boolean")
            value = None
        else:
            value = None
    else:
        if pd.api.types.is_integer_dtype(col_dtype):
            normalized = str(value).strip()

            try:
                # Try int() first so large integer strings like
                # "9007199254740993" (above 2^53) keep full precision —
                # converting them through float would lose bits.
                value = int(normalized)
            except ValueError:
                try:
                    decimal_value = float(normalized)
                except (ValueError, TypeError, OverflowError):
                    raise TransformationError(
                        f"Invalid value {value!r} for integer column "
                        f"'{column_name}'. Expected an integer or decimal value."
                    ) from None

                if not math.isfinite(decimal_value):
                    raise TransformationError(
                        f"Invalid value {value!r} for column '{column_name}'. Expected a finite number."
                    ) from None

                # A decimal-formatted value cannot remain in an integer dtype.
                # Promote to object instead of float64 so existing large
                # integers retain their exact values.
                df[column_name] = df[column_name].astype(object)
                value = decimal_value
            else:
                # Reject values the column dtype cannot store: pandas raises
                # an uncaught AssertionError when such a value is assigned
                # below (HTTP 500), instead of a catchable error.
                bits = 8 * col_dtype.itemsize
                if col_dtype.kind == "u":
                    low, high = 0, 2**bits - 1
                else:
                    low, high = -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
                if value < low or value > high:
                    raise TransformationError(
                        f"Value {value!r} is out of range for integer column "
                        f"'{column_name}' ({col_dtype}: {low} to {high})."
                    )

        elif pd.api.types.is_float_dtype(col_dtype):
            try:
                value = float(value)
            except (ValueError, TypeError, OverflowError):
                raise TransformationError(
                    f"Invalid value {value!r} for float column '{column_name}'. Expected a numeric value."
                ) from None

            if not math.isfinite(value):
                raise TransformationError(
                    f"Invalid value {value!r} for column '{column_name}'. Expected a finite number."
                )

        elif pd.api.types.is_bool_dtype(col_dtype):
            # Same token set as cast_data_type()'s boolean branch, so a
            # value that cast-to-boolean would accept never gets rejected
            # by a cell edit.
            parsed = _parse_bool(value)
            if parsed is None:
                raise TransformationError(
                    f"Cannot interpret {value!r} as boolean for column "
                    f"'{column_name}'. Expected one of: true/false, 1/0, "
                    "yes/no, t/f, y/n, on/off."
                )
            value = parsed

        elif pd.api.types.is_datetime64_any_dtype(col_dtype):
            normalized = str(value).strip()

            try:
                # Accept only complete dates or timestamps.
                if len(normalized) == 10:
                    parsed = pd.to_datetime(
                        normalized,
                        format="%Y-%m-%d",
                        errors="raise",
                    )
                else:
                    parsed = pd.to_datetime(
                        normalized,
                        format="%Y-%m-%d %H:%M:%S",
                        errors="raise",
                    )
            except (ValueError, TypeError, OverflowError):
                raise TransformationError(
                    f"Invalid datetime for column '{column_name}'. Expected YYYY-MM-DD or YYYY-MM-DD HH:MM:SS."
                ) from None

            # _infer_datetime_columns can produce timezone-aware columns
            # (e.g. timestamps normalized through utc=True). Localize the edit
            # to the existing column timezone before assignment.
            col_tz = getattr(col_dtype, "tz", None)

            if col_tz is not None:
                parsed = parsed.tz_localize(col_tz)

            value = parsed

    if isinstance(value, (list, dict, set, tuple)):
        # The typed branches above already reject collections (a list cannot
        # parse as an int, float, bool, or datetime), but the fall-through
        # branch for string/object columns has no conversion step: assigning
        # a list or dict into an object-dtype cell succeeds silently, while
        # the same edit on a StringDtype column raises below. A mixed-type
        # column (e.g. from a JSON upload whose records disagree on a key's
        # type) is object dtype, so without this guard a JSON array/object
        # cell edit is accepted and shown back as a list/dict, yet saves as
        # its string form on reload — the edit does not round-trip.
        raise TransformationError(
            f"Cell value for column '{column_name}' must be a single value, not a {type(value).__name__}."
        )

    try:
        df.iat[row_index, col_index - 1] = value
    except (TypeError, ValueError, OverflowError) as exc:
        raise TransformationError(
            f"Cannot store {value!r} in column '{column_name}' ({df[column_name].dtype})."
        ) from exc

    if pd.api.types.is_object_dtype(col_dtype) or isinstance(col_dtype, pd.StringDtype):
        non_null = df[column_name].dropna()
        numeric_text = [str(item).strip() for item in non_null.tolist() if isinstance(item, str) and str(item).strip()]
        if (
            len(numeric_text) == len(non_null)
            and all(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text) for text in numeric_text)
            and not any(
                (integer_part := re.sub(r"[+-]", "", text).split(".", 1)[0]).startswith("0") and integer_part != "0"
                for text in numeric_text
            )
        ):
            df[column_name] = pd.to_numeric(df[column_name], errors="raise")

    return df


def rename_column(df: pd.DataFrame, col_index: int, new_name: str) -> pd.DataFrame:
    """Rename a column by its positional index.

    Args:
        df: Source DataFrame.
        col_index: 0-based column position.
        new_name: The new column name.

    Returns:
        DataFrame with the column renamed.

    Raises:
        TransformationError: If new_name is empty or whitespace.
        TransformationError: If col_index is out of range.
        TransformationError: If new_name matches an existing column, exactly or
            after trimming whitespace, unless it names the column being renamed.
    """
    if col_index < 0 or col_index >= len(df.columns):
        raise TransformationError(
            f"Column index {col_index} is out of range (DataFrame has {len(df.columns)} columns)."
        )
    if not new_name or not new_name.strip():
        raise TransformationError("New column name cannot be empty or whitespace.")

    old_name = df.columns[col_index]

    # A rename must not create two column names that are identical after trimming
    # whitespace ("Total " vs "Total"), exactly as an exact duplicate is refused.
    # Renaming a column to its own current name changes nothing and stays allowed.
    if new_name != old_name:
        new_name_stripped = new_name.strip()
        for col in df.columns:
            if col != old_name and col.strip() == new_name_stripped:
                raise TransformationError(f"Column '{new_name}' already exists. Please choose a different name.")

    return df.rename(columns={old_name: new_name})


def drop_duplicates(df: pd.DataFrame, columns: str, keep) -> pd.DataFrame:
    """Remove duplicate rows based on specified columns.

    Args:
        df: Source DataFrame.
        columns: Comma-separated column names.
        keep: Which duplicates to keep ('first', 'last', or False for none).

    Returns:
        DataFrame with duplicates removed.
    """
    col_list = [c.strip() for c in columns.split(",")]

    missing = [c for c in col_list if c not in df.columns]
    if missing:
        raise TransformationError(f"Columns {missing} not found in dataset")

    return df.drop_duplicates(subset=col_list, keep=keep)


def advanced_query(df: pd.DataFrame, query_string: str) -> pd.DataFrame:
    """Filter DataFrame using a pandas query expression.

    The query is prepared by :func:`prepare_query_expression`: non-identifier
    column names are wrapped in backticks without rewriting string literals,
    and the result is validated against an AST allowlist, so the string that
    is validated is the string that executes.

    Args:
        df: Source DataFrame.
        query_string: Pandas query syntax string.

    Returns:
        Filtered DataFrame.

    Raises:
        HTTPException: If the query is empty or uses unsupported syntax.
        TransformationError: If the query fails to execute.
    """
    try:
        expr = prepare_query_expression(query_string, list(df.columns))
    except HTTPException as e:
        # A query that cannot even parse has always surfaced from this
        # function as a TransformationError (it used to fail inside
        # df.query); keep that contract so endpoint and replay error
        # handling is unchanged. Validation rejections stay HTTPException,
        # matching the formula path.
        if e.detail == QUERY_PARSE_ERROR_DETAIL:
            raise TransformationError(f"Query execution failed: {e.detail}") from e
        raise

    logger.debug("Executing query: %s", expr)
    try:
        return df.query(expr, local_dict={"__builtins__": {}})
    except Exception as e:
        raise TransformationError(f"Query execution failed: {e}") from e


def drop_na(df: pd.DataFrame, columns: list[str] | None = None) -> pd.DataFrame:
    """Drop rows with missing/NaN values.

    Args:
        df: Source DataFrame.
        columns: Optional list of column names to check for NaN.
                 If None, drops rows where ANY column has NaN.

    Returns:
        DataFrame with NaN rows removed.
    """
    if columns is not None:
        if len(columns) == 0:
            raise TransformationError("columns list must not be empty")
        missing = [c for c in columns if c not in df.columns]
        if missing:
            raise TransformationError(f"Columns not found in dataset: {', '.join(missing)}")
        df = df.copy()
        return df.dropna(subset=columns).reset_index(drop=True)
    df = df.copy()
    return df.dropna().reset_index(drop=True)


def sample_rows(df: pd.DataFrame, sample_size: int, random_seed: int | None = None) -> pd.DataFrame:
    """Return a random sample of rows from the DataFrame.

    Args:
        df: Source DataFrame.
        sample_size: Number of rows to sample. Must be positive.
        random_seed: Optional seed for reproducibility (0 to 2^32-1).

    Returns:
        DataFrame with sampled rows and clean sequential indices.

    Raises:
        TransformationError: If sample_size is not positive.
    """
    if sample_size <= 0:
        raise TransformationError(f"Sample size must be positive, got {sample_size}")
    n_rows = len(df)
    actual_sample_size = min(sample_size, n_rows)
    if sample_size > n_rows:
        logger.warning("sample_size %d exceeds dataset length %d; clamping.", sample_size, n_rows)
    kwargs = {"n": actual_sample_size}
    if random_seed is not None:
        kwargs["random_state"] = random_seed
    sampled = df.sample(**kwargs)
    return sampled.reset_index(drop=True)
