"""Pure transformation functions for dataset operations.

Each function takes a DataFrame and parameters, returns a new DataFrame.
No side effects -- saving to disk is handled by the caller.
"""

import ast
import keyword
import math
import numbers
import operator
import re
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import HTTPException

from app.schemas import MAX_MERGE_ROWS_LIMIT, FillStrategy, MeltParams, OperationType
from app.services.append_service import append_dataframes
from app.utils.logging import get_logger
from app.utils.pandas_helpers import parse_datetime_column, read_table_safe
from app.utils.security import QUERY_PARSE_ERROR_DETAIL, prepare_formula_expression, prepare_query_expression

logger = get_logger(__name__)


class TransformationError(Exception):
    """Raised when a transformation cannot be applied due to invalid input."""

    pass


_TRUE_TOKENS = ("true", "1", "yes", "t", "y", "on")
_FALSE_TOKENS = ("false", "0", "no", "f", "n", "off")
SUPPORTED_AGG_FUNCTIONS = {"sum", "mean", "count", "min", "max", "median"}


def _parse_bool(value) -> bool | None:
    """Return the boolean a user-typed value stands for, or None if it is not one."""
    normalized = str(value).strip().lower()
    if normalized in _TRUE_TOKENS:
        return True
    if normalized in _FALSE_TOKENS:
        return False
    return None


def _cast_to_bool(value, column: str) -> bool | None:
    """Interpret one value as a boolean for :func:`cast_data_type`.

    Nulls and blank strings stay null. Integral numbers map 1/0 (including 1.0/0.0, whose
    string form "1.0" is not a boolean token), and every other value must
    be one of the :func:`_parse_bool` tokens. Anything else raises
    TransformationError instead of silently becoming null: the previous
    implementation mapped every unrecognised value (e.g. "maybe", 2, 1.0)
    to None, so casting a column to boolean quietly destroyed its data.
    """
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        raise TransformationError(f"Cannot interpret {value!r} as boolean for column '{column}'.") from None
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Real):
        if float(value) in (0.0, 1.0):
            return bool(value)
        raise TransformationError(
            f"Cannot interpret {value!r} as boolean for column '{column}'. "
            "Expected a boolean value: true, false, 1, 0, yes, no, t, f, y, n, on, off."
        )
    if isinstance(value, str) and not value.strip():
        return None
    parsed = _parse_bool(value)
    if parsed is None:
        raise TransformationError(
            f"Cannot interpret {value!r} as boolean for column '{column}'. "
            "Expected a boolean value: true, false, 1, 0, yes, no, t, f, y, n, on, off."
        )
    return parsed


def get_column_type(df: pd.DataFrame, column: str) -> str:
    """Determine whether a column contains string, boolean or numeric data.

    Args:
        df: Source DataFrame.
        column: Column name to inspect.

    Returns:
        'string', 'boolean', 'numeric', or 'unknown'.
    """
    dtype = df[column].dtype
    if pd.api.types.is_string_dtype(dtype):
        return "string"
    # pandas counts bool as numeric, so check it first
    elif pd.api.types.is_bool_dtype(dtype):
        return "boolean"
    elif pd.api.types.is_numeric_dtype(dtype):
        return "numeric"
    return "unknown"


def _resolve_column(df: pd.DataFrame, column: str) -> str:
    """Resolve a requested column name to the DataFrame's actual column label.

    An exact match always wins. Otherwise the name is matched after stripping
    surrounding whitespace, but only when exactly one column matches. Names
    such as "Score " and "Score" both strip to "Score", so a stripped lookup
    alone cannot tell which one the caller meant.

    Args:
        df: Source DataFrame.
        column: Column name as sent by the client.

    Returns:
        The matching label from ``df.columns``.

    Raises:
        TransformationError: If no column matches, or if several columns match
            after stripping whitespace.
    """
    if column in df.columns:
        return column

    column_stripped = column.strip()
    matches = [col for col in df.columns if col.strip() == column_stripped]
    if len(matches) > 1:
        raise TransformationError(
            f"Column '{column}' is ambiguous: several column names match after trimming whitespace "
            f"({', '.join(repr(c) for c in matches)}). Rename the columns to make them unique."
        )
    if len(matches) == 1:
        return matches[0]

    available = list(df.columns)
    raise TransformationError(f"Column '{column}' not found. Available columns: {available}")


def _has_stripped_column(df: pd.DataFrame, name: str) -> bool:
    """Return True if any column's stripped name equals ``name`` stripped.

    Used to decide whether a *new* column name would collide with an existing
    column, which is stricter than resolving an existing column.
    """
    return any(col.strip() == name.strip() for col in df.columns)


def apply_filter(df: pd.DataFrame, column: str, condition: str, value: str) -> pd.DataFrame:
    """Filter DataFrame rows by a column condition.

    Automatically casts value to float for numeric columns.
    Column names are matched exactly, or by their stripped form when that is unambiguous.

    Args:
        df: Source DataFrame.
        column: Column name to filter on.
        condition: One of '=', '!=', '>', '<', '>=', '<=', 'contains'.
        value: The comparison value (as string, cast if needed).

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
        "contains": lambda col, val: df[col.astype(str).str.contains(val, na=False, case=False, regex=False)],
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

    if name in df.columns:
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
        # Clearing a cell stores Python None. Numeric columns are upcast to
        # object so None can coexist with the remaining values (int64 has no
        # null sentinel; we upcast float64 too for consistency with the int
        # path, even though NaN would fit natively).
        if pd.api.types.is_integer_dtype(col_dtype) or pd.api.types.is_float_dtype(col_dtype):
            df[column_name] = df[column_name].astype(object)
        elif pd.api.types.is_bool_dtype(col_dtype):
            # A plain numpy bool column has no null sentinel either, and
            # assigning None raises. Use pandas' nullable boolean dtype (the
            # same one add_row uses) so the column stays boolean.
            df[column_name] = df[column_name].astype("boolean")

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

    return df


def _coerce_fill_value(value):
    """Attempt to coerce a string fill value to int or float for correct typing.

    Falls back to the original string if it cannot be parsed as a number.
    Whitespace-only strings are rejected upstream by the custom-strategy guard
    in fill_empty(), so this function assumes the input has already been
    validated as non-blank.
    """
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return value
    return value


def _is_object_bool_column(column: pd.Series) -> bool:
    """True for object-dtype columns whose non-null values are all booleans.

    A CSV boolean column with a missing value reads as object dtype holding
    plain Python bools, so the bool-dtype check in _coerce_custom_fill_value
    cannot see it as boolean — the same trap _is_non_numeric_for_statistics
    already guards for the mean/median strategies. Without this, a text
    fill value silently rewrites the column as mixed-type strings.
    """
    if not pd.api.types.is_object_dtype(column.dtype):
        return False
    non_null = column.dropna()
    return len(non_null) > 0 and all(isinstance(value, bool) for value in non_null)


def _coerce_custom_fill_value(value, column: pd.Series, column_name: str, *, coerce_strings: bool = True):
    """Coerce a custom fillEmpty value to the column's dtype, or reject it.

    ``Series.fillna`` accepts almost anything, and the failure modes are both
    bad: a value that cannot be stored in a nullable dtype (``Int64``,
    ``boolean``) or a non-scalar value raises a raw ``TypeError`` that the
    endpoint can only answer with a 500, while a text value in a float or
    datetime column silently rewrites the column as object dtype, destroying
    the type for every later operation. A value that cannot live in the
    column is a client error, and a value that can live there must keep the
    column's dtype.

    ``coerce_strings`` preserves the two existing call sites' behaviour for
    untyped columns: a single-column fill coerces numeric strings (as
    ``_coerce_fill_value`` always did), while an all-columns fill leaves
    strings untouched in non-numeric columns.
    """
    if isinstance(value, (list, dict, set, tuple)):
        raise TransformationError(
            f"Fill value for column '{column_name}' must be a single value, not a {type(value).__name__}"
        )

    dtype = column.dtype

    # pandas counts bool as numeric, so check it before the numeric branch.
    if pd.api.types.is_bool_dtype(dtype) or _is_object_bool_column(column):
        if isinstance(value, bool):
            return value
        parsed = _parse_bool(value)
        if parsed is None:
            raise TransformationError(
                f"Cannot fill boolean column '{column_name}' with {value!r}. Expected a boolean value."
            )
        return parsed

    if pd.api.types.is_datetime64_any_dtype(dtype):
        if isinstance(value, (datetime, date)):
            return pd.Timestamp(value)
        if isinstance(value, str):
            try:
                return pd.to_datetime(value)
            except (ValueError, TypeError, OverflowError):
                pass
        raise TransformationError(f"Cannot fill datetime column '{column_name}' with {value!r}. Expected a date value.")

    if pd.api.types.is_numeric_dtype(dtype):
        if isinstance(value, bool):
            raise TransformationError(f"Cannot fill numeric column '{column_name}' with a boolean value.")
        coerced = _coerce_fill_value(value)
        if isinstance(coerced, str):
            raise TransformationError(f"Cannot fill numeric column '{column_name}' with non-numeric value {value!r}.")
        if isinstance(coerced, float) and not math.isfinite(coerced):
            raise TransformationError(f"Cannot fill numeric column '{column_name}' with non-finite value {value!r}.")
        return coerced

    return _coerce_fill_value(value) if coerce_strings else value


def _fillna_custom(series: pd.Series, value, column_name: str, *, coerce_strings: bool = True) -> pd.Series:
    """Fill a series with a custom value, as a client error on failure.

    The dtype guard above rejects the known un-storable values; this wrap
    covers whatever pandas still refuses (e.g. a naive date into a
    timezone-aware datetime column) so it surfaces as a 400, never a 500.
    """
    try:
        return series.fillna(_coerce_custom_fill_value(value, series, column_name, coerce_strings=coerce_strings))
    except TransformationError:
        raise
    except (TypeError, ValueError) as exc:
        raise TransformationError(f"Cannot fill column '{column_name}' with {value!r}: {exc}") from exc


def _is_non_numeric_for_statistics(series: pd.Series) -> bool:
    """True when a column must not feed the mean/median fill strategies.

    The mean/median branches reject a column only when ``pd.to_numeric``
    coerces all of its values to NaN, but that guard lets datetimes and
    booleans through: ``to_numeric`` converts datetimes to nanosecond
    integers and booleans to 0/1 instead of NaN, so a datetime column
    would be filled with a raw nanosecond count and a boolean column
    with 0.5. Object columns of plain Python bools (e.g. a CSV boolean
    column with a missing value, which pandas reads as object dtype)
    need the same rejection.
    """
    if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_bool_dtype(series):
        return True
    non_null = series.dropna()
    return len(non_null) > 0 and all(isinstance(v, bool) for v in non_null)


def _is_nullable_integer_dtype(dtype) -> bool:
    """Return True for pandas nullable integer extension dtypes (Int8..Int64, UInt8..UInt64)."""
    return isinstance(dtype, pd.api.extensions.ExtensionDtype) and pd.api.types.is_integer_dtype(dtype)


def _fillna_numeric_stat(series: pd.Series, fill_value: float) -> pd.Series:
    """Fill nulls with a computed float statistic, promoting nullable integers when needed.

    Pandas nullable integer dtypes (``Int64``, ``UInt8``, etc.) keep their dtype
    when no nulls are filled or when ``fill_value`` is an exact integer, but
    raise ``TypeError`` on fractional floats such as ``1.5``. Promote to
    ``float`` in that case so behaviour matches standard numeric columns.
    """
    if _is_nullable_integer_dtype(series.dtype) and series.isna().any() and not fill_value.is_integer():
        return series.astype(float).fillna(fill_value)
    return series.fillna(fill_value)


def fill_empty(
    df: pd.DataFrame,
    fill_value=None,
    column_index: int = None,
    strategy: str = "custom",
) -> pd.DataFrame:
    """Fill empty/NaN cells using a specified strategy.

    Args:
        df: Source DataFrame.
        fill_value: Literal fill value used for the custom strategy.
        column_index: Optional specific column index. If None, fills all columns
            for custom, ffill, and bfill strategies.
        strategy: One of custom, mean, median, mode, ffill, or bfill.

    Returns:
        DataFrame with empty cells filled.
    """

    if strategy not in FillStrategy:
        raise TransformationError(f"Unsupported fill strategy: '{strategy}'")

    if strategy == "custom" and (fill_value is None or (isinstance(fill_value, str) and fill_value.strip() == "")):
        raise TransformationError("A fill value is required when using the custom strategy")

    df = df.copy()

    if column_index is not None:
        if column_index < 0 or column_index >= len(df.columns):
            raise TransformationError(f"Column index {column_index} out of range")

        column_name = df.columns[column_index]
        series = df[column_name]

        if strategy == "custom":
            df[column_name] = _fillna_custom(series, fill_value, column_name)

        elif strategy == "mean":
            if _is_non_numeric_for_statistics(series):
                raise TransformationError(f"Cannot compute mean on non-numeric column '{column_name}'")

            numeric_series = pd.to_numeric(series, errors="coerce")
            if numeric_series.dropna().empty:
                raise TransformationError(f"Cannot compute mean on non-numeric column '{column_name}'")

            non_numeric_mask = series.notna() & numeric_series.isna()
            if non_numeric_mask.any():
                raise TransformationError(f"Cannot compute mean on column '{column_name}': contains non-numeric values")

            computed_fill_value = round(float(numeric_series.mean()), 2)
            df[column_name] = _fillna_numeric_stat(series, computed_fill_value)

        elif strategy == "median":
            if _is_non_numeric_for_statistics(series):
                raise TransformationError(f"Cannot compute median on non-numeric column '{column_name}'")

            numeric_series = pd.to_numeric(series, errors="coerce")
            if numeric_series.dropna().empty:
                raise TransformationError(f"Cannot compute median on non-numeric column '{column_name}'")

            non_numeric_mask = series.notna() & numeric_series.isna()
            if non_numeric_mask.any():
                raise TransformationError(
                    f"Cannot compute median on column '{column_name}': contains non-numeric values"
                )

            computed_fill_value = round(float(numeric_series.median()), 2)
            df[column_name] = _fillna_numeric_stat(series, computed_fill_value)

        elif strategy == "mode":
            mode_value = series.mode(dropna=True)
            if mode_value.empty:
                raise TransformationError(f"Cannot compute mode: column '{column_name}' has no non-empty values")

            df[column_name] = series.fillna(mode_value.iloc[0])

        elif strategy == "ffill":
            df[column_name] = series.ffill()

        elif strategy == "bfill":
            df[column_name] = series.bfill()

        return df

    if strategy == "custom":
        # A column with nothing to fill is a no-op, so it is returned
        # unchanged without validating the fill value against it: a text
        # fill over all columns must not be rejected by a complete
        # numeric, boolean or datetime column that fillna would never
        # touch. Only columns that actually have nulls are validated.
        return df.apply(
            lambda col: (
                col if not col.isna().any() else _fillna_custom(col, fill_value, str(col.name), coerce_strings=False)
            ),
        )

    if strategy == "ffill":
        return df.ffill()

    if strategy == "bfill":
        return df.bfill()

    raise TransformationError(f"Strategy '{strategy}' requires a specific column to be selected")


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


def cast_data_type(df: pd.DataFrame, column: str, target_type: str) -> pd.DataFrame:
    """Cast a column to a different data type.

    Args:
        df: Source DataFrame.
        column: Column name to cast.
        target_type: One of 'string', 'integer', 'float', 'boolean', 'datetime'.

    Returns:
        DataFrame with the column cast to the target type.
    """
    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")

    df = df.copy()
    try:
        # Casting between numeric and datetime dtypes silently reinterprets
        # the values instead of converting them: pandas reads numbers as
        # nanoseconds since 1970-01-01 (a year column becomes 1970-01-01)
        # and dates as nanosecond counts (2024-01-01 becomes
        # 1704067200000000). There is no unit parameter, so neither
        # direction has a correct result — refuse instead of returning
        # nonsense.
        if target_type == "datetime" and pd.api.types.is_numeric_dtype(df[column]):
            raise TransformationError(
                f"Cannot cast numeric column '{column}' to datetime: "
                "numbers would be read as nanoseconds since 1970-01-01"
            )
        if target_type in ("integer", "float") and pd.api.types.is_datetime64_any_dtype(df[column]):
            raise TransformationError(
                f"Cannot cast datetime column '{column}' to {target_type}: "
                "dates would become nanosecond counts since 1970-01-01"
            )

        if target_type == "string":
            df[column] = df[column].astype(str)
        elif target_type in ("integer", "float"):
            coerced = pd.to_numeric(df[column], errors="coerce")
            # Nulls and blank strings stay null (the same contract as the
            # boolean and datetime branches); any other value that does not
            # parse is a client error, not a silent null — casting a text
            # column to a number used to return 200 with every value wiped.
            # Strings float() itself accepts ("nan", "inf", ...) parse to
            # real floats and stay allowed.
            present = df[column].notna()
            is_blank_string = df[column].map(lambda v: isinstance(v, str) and v.strip() == "")
            is_float_literal = df[column].map(
                lambda v: (
                    isinstance(v, str)
                    and v.strip().lower()
                    in {"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}
                )
            )
            unparseable = coerced.isna() & present & ~is_blank_string & ~is_float_literal
            if unparseable.any():
                first_bad = df[column][unparseable].iloc[0]
                raise TransformationError(
                    f"Cannot cast column '{column}' to {target_type}: value {first_bad!r} is not a valid number"
                )
            if target_type == "integer":
                # Use pandas' nullable Int64 so NaNs from nulls/blanks coexist with ints.
                df[column] = coerced.astype("Int64")
            else:
                df[column] = coerced.astype(float)
        elif target_type == "boolean":
            df[column] = df[column].apply(lambda v: _cast_to_bool(v, column))
        elif target_type == "datetime":
            parsed = pd.to_datetime(df[column], errors="coerce")
            # Nulls and blank strings stay null (the same contract as the
            # boolean branch); any other value that does not parse is a
            # client error, not a silent null — casting a text column to
            # datetime used to return 200 with every value wiped to NaT.
            present = df[column].notna()
            is_blank_string = df[column].map(lambda v: isinstance(v, str) and v.strip() == "")
            unparseable = parsed.isna() & present & ~is_blank_string
            if unparseable.any():
                first_bad = df[column][unparseable].iloc[0]
                raise TransformationError(
                    f"Cannot cast column '{column}' to datetime: value {first_bad!r} is not a valid date"
                )
            df[column] = parsed
        else:
            raise TransformationError(f"Unsupported target type: {target_type}")
    except TransformationError:
        raise
    except Exception as e:
        raise TransformationError(f"Failed to cast column '{column}' to {target_type}: {e}") from e

    return df


def trim_whitespace(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Trim leading and trailing whitespace from string columns.

    Args:
        df: Source DataFrame.
        column: Column name to trim, or "All string columns" to trim all string columns.

    Returns:
        DataFrame with whitespace trimmed from specified column(s).
    """
    df = df.copy()

    if column == "All string columns":
        for col in df.columns:
            if pd.api.types.is_string_dtype(df[col]) or pd.api.types.is_object_dtype(df[col]):
                df[col] = df[col].apply(lambda x: x.strip() if isinstance(x, str) else x)
    else:
        if column not in df.columns:
            raise TransformationError(f"Column '{column}' not found")
        df[column] = df[column].apply(lambda x: x.strip() if isinstance(x, str) else x)

    return df


_SENTENCE_START_RE = re.compile(r"(^\s*|[.!?]\s+)([^\W\d_])")
_TITLE_WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")


def _to_title_case(value: str) -> str:
    """Convert text to title case on word boundaries without mis-capitalizing contractions."""
    return _TITLE_WORD_RE.sub(lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), value)


def _to_sentence_case(value: str) -> str:
    """Convert text to sentence case, capitalizing the first letter of each sentence."""
    return _SENTENCE_START_RE.sub(lambda m: m.group(1) + m.group(2).upper(), value.lower())


_CASE_CONVERTERS: dict[str, Callable[[str], str]] = {
    "lower": str.lower,
    "upper": str.upper,
    "title": _to_title_case,
    "sentence": _to_sentence_case,
}


def standardize_case(df: pd.DataFrame, column: str, case_type: str) -> pd.DataFrame:
    """Standardize text casing in one column or across all string columns.

    When ``column`` is ``"All string columns"`` (matching :func:`trim_whitespace`),
    every string/object column is converted and non-text columns are skipped
    unchanged. When a single column is named, non-text columns raise
    :class:`TransformationError`.

    Args:
        df: Source DataFrame.
        column: Column name to convert, or "All string columns" to convert all
            string/object columns.
        case_type: One of "lower", "upper", "title", or "sentence".

    Returns:
        DataFrame with standardized text casing in the target column(s).

    Raises:
        TransformationError: If a named column is missing, is not a text column,
            or the requested case_type is unsupported.
    """
    converter = _CASE_CONVERTERS.get(case_type)
    if converter is None:
        raise TransformationError(f"Unsupported case type: '{case_type}'")

    df = df.copy()

    if column == "All string columns":
        for col in df.columns:
            if pd.api.types.is_string_dtype(df[col]) or pd.api.types.is_object_dtype(df[col]):
                df[col] = df[col].map(lambda x: converter(x) if isinstance(x, str) else x)
        return df

    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")

    series = df[column]
    if (
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_integer_dtype(series)
    ):
        raise TransformationError(f"Column '{column}' is not a text column")

    non_null = series.dropna()
    if non_null.empty:
        return df

    if pd.api.types.is_float_dtype(series) or not any(isinstance(v, str) for v in non_null):
        raise TransformationError(f"Column '{column}' is not a text column")

    df[column] = series.map(lambda x: converter(x) if isinstance(x, str) else x)
    return df


_DATE_OUTPUT_PATTERNS = {
    "iso": "%Y-%m-%d",
    "dmy": "%d-%m-%Y",
    "mdy": "%m-%d-%Y",
}


def standardize_dates(df: pd.DataFrame, column: str, output_format: str) -> pd.DataFrame:
    """Rewrite a date column into a single output format.

    The column is parsed under one inferred day/month convention rather than
    row by row, so a column that mixes DD/MM and MM/DD rows is refused instead
    of being half-corrupted. Values that do not parse (placeholders like
    "UNKNOWN") keep their original text rather than becoming NaN.

    Args:
        df: Source DataFrame.
        column: Column name to standardize.
        output_format: One of "iso", "dmy", "mdy".

    Returns:
        DataFrame with the column rewritten in the requested format.

    Raises:
        TransformationError: If the column is missing, the output format is
        unsupported, or the column cannot be parsed unambiguously.
    """
    df = df.copy()

    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")

    pattern = _DATE_OUTPUT_PATTERNS.get(output_format)

    if pattern is None:
        raise TransformationError(f"Unsupported output format: {output_format}")

    try:
        parsed = parse_datetime_column(df[column])
    except ValueError as e:
        raise TransformationError(f"Cannot standardize dates in '{column}': {e}") from e

    formatted = parsed.dt.strftime(pattern)
    # strftime renders NaT as NaN, which would destroy unparseable values.
    df[column] = formatted.where(parsed.notna(), df[column])

    return df


def handle_outliers(
    df: pd.DataFrame,
    column: str,
    method: str = "iqr",
    action: str = "clip",
    sensitivity: float | None = None,
    lower_percentile: float | None = None,
    upper_percentile: float | None = None,
    flag_column: str | None = None,
) -> pd.DataFrame:
    """Detect and remediate statistical outliers in a numeric column.

    Supports Tukey's IQR fences, Z-score distance, and percentile bounds,
    with four remediation actions:
    - ``clip`` (Winsorization): Clamp extreme values to lower/upper thresholds.
    - ``drop``: Remove rows containing outlier values.
    - ``set_null``: Replace outlier values with NaN for downstream imputation.
    - ``flag``: Append a boolean indicator column (e.g. ``<col>_is_outlier``).

    Args:
        df: Source DataFrame.
        column: Column name to evaluate.
        method: Outlier detection algorithm: 'iqr', 'zscore', or 'percentile'.
        action: Remediation strategy: 'clip', 'drop', 'set_null', or 'flag'.
        sensitivity: Fence multiplier for IQR (default 1.5) or |z| threshold (default 3.0).
        lower_percentile: Lower quantile for percentile method (default 0.01).
        upper_percentile: Upper quantile for percentile method (default 0.99).
        flag_column: Custom name for the boolean indicator column when action='flag'.

    Returns:
        New transformed DataFrame with outliers remediated.

    Raises:
        TransformationError: If the column is missing, non-numeric, or parameters are invalid.
    """
    column = _resolve_column(df, column)

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(
            f"Column '{column}' is boolean. Outlier detection requires continuous or discrete numeric data."
        )
    if not pd.api.types.is_numeric_dtype(series):
        # Datetime and timedelta columns are not numeric, but pd.to_numeric
        # converts them to nanosecond integers instead of NaN, so the guard
        # below would let them through and the column would come back as raw
        # integers. Reject them here, before the coercion (the same trap
        # _is_non_numeric_for_statistics guards for the fillEmpty
        # mean/median strategies).
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise TransformationError(f"Column '{column}' is {series.dtype}. Outlier detection requires numeric data.")
        numeric_series = pd.to_numeric(series.dropna(), errors="coerce")
        if numeric_series.isna().any() or numeric_series.empty:
            raise TransformationError(f"Column '{column}' is not numeric. Outlier detection requires numeric data.")
        series = pd.to_numeric(series, errors="coerce")

    valid_methods = {"iqr", "zscore", "percentile"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown outlier method: '{method}'. Supported methods: {sorted(valid_methods)}")

    valid_actions = {"clip", "drop", "set_null", "flag"}
    action_str = str(action).lower().strip()
    if action_str not in valid_actions:
        raise TransformationError(f"Unknown outlier action: '{action}'. Supported actions: {sorted(valid_actions)}")

    flag_col = None
    if action_str == "flag":
        flag_col = flag_column.strip() if flag_column and flag_column.strip() else f"{column}_is_outlier"
        if _has_stripped_column(df, flag_col):
            raise TransformationError(
                f"Flag column '{flag_col}' already exists in DataFrame. Please specify a different flag_column name."
            )

    non_null = series.dropna()
    if len(non_null) < 4:
        logger.warning(
            "Column '%s' has fewer than 4 non-null values (%d); skipping outlier detection.", column, len(non_null)
        )
        result_df = df.copy()
        if not pd.api.types.is_numeric_dtype(df[column]):
            result_df[column] = series
        if action_str == "flag" and flag_col is not None:
            result_df[flag_col] = False
        return result_df

    if method_str == "iqr":
        k = 1.5 if sensitivity is None else float(sensitivity)
        if k <= 0:
            raise TransformationError("Sensitivity multiplier for IQR method must be positive.")
        q1 = float(non_null.quantile(0.25))
        q3 = float(non_null.quantile(0.75))
        iqr = q3 - q1
        lower_bound = q1 - k * iqr
        upper_bound = q3 + k * iqr
        outlier_mask = (series < lower_bound) | (series > upper_bound)

    elif method_str == "zscore":
        thresh = 3.0 if sensitivity is None else float(sensitivity)
        if thresh <= 0:
            raise TransformationError("Sensitivity threshold for Z-score method must be positive.")
        mean = float(non_null.mean())
        std = float(non_null.std(ddof=0))
        if std == 0 or math.isclose(std, 0.0, abs_tol=1e-8):
            outlier_mask = pd.Series(False, index=series.index)
            lower_bound = None
            upper_bound = None
        else:
            lower_bound = mean - thresh * std
            upper_bound = mean + thresh * std
            outlier_mask = ((series - mean) / std).abs() > thresh

    elif method_str == "percentile":
        low_p = 0.01 if lower_percentile is None else float(lower_percentile)
        high_p = 0.99 if upper_percentile is None else float(upper_percentile)
        if not (0.0 <= low_p < high_p <= 1.0):
            raise TransformationError(
                f"Invalid percentiles: lower ({low_p}) must be less than upper ({high_p}), both in [0, 1]."
            )
        lower_bound = float(non_null.quantile(low_p))
        upper_bound = float(non_null.quantile(high_p))
        outlier_mask = (series < lower_bound) | (series > upper_bound)

    outlier_mask = outlier_mask.fillna(False)
    result_df = df.copy()
    if not pd.api.types.is_numeric_dtype(df[column]):
        result_df[column] = series

    if action_str == "clip":
        if lower_bound is not None and upper_bound is not None:
            target = series
            if _is_nullable_integer_dtype(series.dtype):
                clipped_low = bool((series < lower_bound).fillna(False).any())
                clipped_high = bool((series > upper_bound).fillna(False).any())
                if (clipped_low and not float(lower_bound).is_integer()) or (
                    clipped_high and not float(upper_bound).is_integer()
                ):
                    target = series.astype(float)
            result_df[column] = target.clip(lower=lower_bound, upper=upper_bound)

    elif action_str == "drop":
        result_df = result_df[~outlier_mask].reset_index(drop=True)

    elif action_str == "set_null":
        if outlier_mask.any():
            if _is_nullable_integer_dtype(result_df[column].dtype):
                result_df.loc[outlier_mask, column] = pd.NA
            else:
                if pd.api.types.is_integer_dtype(result_df[column]):
                    result_df[column] = result_df[column].astype(float)
                result_df.loc[outlier_mask, column] = float("nan")

    elif action_str == "flag":
        result_df[flag_col] = outlier_mask

    return result_df


def scale_numeric(
    df: pd.DataFrame,
    column: str,
    method: str = "minmax",
    target_min: float = 0.0,
    target_max: float = 1.0,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Scale and normalize values in a numeric column.

    Supports four statistical scaling techniques:
    - ``minmax``: Linearly project values into ``[target_min, target_max]``.
    - ``standard``: Standardize to zero mean and unit variance (Z-score).
    - ``robust``: Center by median and scale by Interquartile Range (IQR).
    - ``maxabs``: Scale by the maximum absolute value into ``[-1, 1]``.

    Args:
        df: Source DataFrame.
        column: Column name to scale.
        method: Scaling algorithm: 'minmax', 'standard', 'robust', or 'maxabs'.
        target_min: Lower bound for 'minmax' scaling (default 0.0).
        target_max: Upper bound for 'minmax' scaling (default 1.0).
        output_column: Optional name for a new destination column. If omitted,
            the transformation overwrites the source column in-place.

    Returns:
        New DataFrame with scaled values.

    Raises:
        TransformationError: If the column is missing, non-numeric, boolean,
            parameters are invalid, or output_column collides with existing columns.
    """
    column = _resolve_column(df, column)

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(
            f"Column '{column}' is boolean. Feature scaling requires continuous or discrete numeric data."
        )
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if not non_null_raw.empty:
            numeric_series = pd.to_numeric(non_null_raw, errors="coerce")
            if numeric_series.isna().any():
                raise TransformationError(f"Column '{column}' is not numeric. Feature scaling requires numeric data.")
        series = pd.to_numeric(series, errors="coerce")

    valid_methods = {"minmax", "standard", "robust", "maxabs"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown scaling method: '{method}'. Supported methods: {sorted(valid_methods)}")

    if math.isnan(target_min) or math.isnan(target_max):
        raise TransformationError("target_min and target_max must not be NaN.")
    if method_str == "minmax" and target_min >= target_max:
        raise TransformationError(f"target_min ({target_min}) must be strictly less than target_max ({target_max}).")

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        column_stripped = column.strip()
        if _has_stripped_column(df, out_col_clean) and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    non_null = series.dropna()
    # Non-finite values (inf/-inf) silently corrupt every scaling method:
    # min/max, mean/std and the quartiles all become inf or NaN, so finite
    # rows collapse onto a single value and inf rows come back NaN. Reject
    # them instead of returning silently wrong data. NaN stays allowed —
    # it is excluded from the statistics and preserved in place below.
    if ((non_null == float("inf")) | (non_null == float("-inf"))).any():
        raise TransformationError(
            f"Column '{column}' contains non-finite values (inf or -inf). Feature scaling requires finite values."
        )
    result_df = df.copy()

    if non_null.empty:
        if target_col != column:
            result_df[target_col] = pd.Series(float("nan"), index=df.index, dtype=float)
        else:
            result_df[target_col] = result_df[target_col].astype(float)
        return result_df

    if method_str == "minmax":
        min_val = float(non_null.min())
        max_val = float(non_null.max())
        diff = max_val - min_val
        if diff == 0 or math.isclose(diff, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(target_min, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - min_val) / diff * (target_max - target_min) + target_min

    elif method_str == "standard":
        mean_val = float(non_null.mean())
        std_val = float(non_null.std(ddof=0))
        if std_val == 0 or math.isclose(std_val, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - mean_val) / std_val

    elif method_str == "robust":
        median_val = float(non_null.median())
        q1 = float(non_null.quantile(0.25))
        q3 = float(non_null.quantile(0.75))
        iqr = q3 - q1
        if iqr == 0 or math.isclose(iqr, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - median_val) / iqr

    elif method_str == "maxabs":
        max_abs = float(non_null.abs().max())
        if max_abs == 0 or math.isclose(max_abs, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = series / max_abs

    result_df[target_col] = scaled_series.astype(float)
    return result_df


def clip_numeric(
    df: pd.DataFrame,
    column: str,
    lower: float | None = None,
    upper: float | None = None,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Clamp numeric column values within lower and/or upper bounds.

    Args:
        df: Source DataFrame.
        column: Column name to clip.
        lower: Minimum allowable value (values below are clamped to lower).
        upper: Maximum allowable value (values above are clamped to upper).
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, non-numeric, bounds are invalid,
            or output column collides with an existing column.
    """
    column = _resolve_column(df, column)

    if lower is not None and (math.isnan(lower) or math.isinf(lower)):
        raise TransformationError("Lower bound must not be NaN or Inf.")
    if upper is not None and (math.isnan(upper) or math.isinf(upper)):
        raise TransformationError("Upper bound must not be NaN or Inf.")
    if lower is None and upper is None:
        raise TransformationError("At least one of 'lower' or 'upper' boundary must be provided.")
    if lower is not None and upper is not None and lower > upper:
        raise TransformationError(f"Lower bound ({lower}) cannot be greater than upper bound ({upper}).")

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Clamping requires a numeric column.")
    if not pd.api.types.is_numeric_dtype(series):
        # Datetime and timedelta columns are not numeric, but pd.to_numeric
        # converts them to nanosecond integers instead of NaN, so the
        # coercion below would let them through and the column would come
        # back as raw integers. Reject them here, before the coercion (the
        # same trap _is_non_numeric_for_statistics guards for the fillEmpty
        # mean/median strategies, and the one handleOutliers rejects).
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise TransformationError(
                f"Column '{column}' is {series.dtype}. Clamping requires an integer or float column."
            )
        non_null_series = series.dropna()
        if non_null_series.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_series, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Clamping requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        column_stripped = column.strip()
        if _has_stripped_column(df, out_col_clean) and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    result_df = df.copy()
    if pd.api.types.is_integer_dtype(series):
        orig_dtype = series.dtype
        lower_is_int = lower is None or float(lower).is_integer()
        upper_is_int = upper is None or float(upper).is_integer()
        if lower_is_int and upper_is_int:
            clipped = series.clip(
                lower=int(lower) if lower is not None else None,
                upper=int(upper) if upper is not None else None,
            ).astype(orig_dtype)
        else:
            clipped = series_numeric.clip(lower=lower, upper=upper)
    else:
        clipped = series_numeric.clip(lower=lower, upper=upper)

    result_df[target_col] = clipped
    return result_df


def encode_categorical(
    df: pd.DataFrame,
    column: str,
    method: str = "one_hot",
    prefix: str | None = None,
    drop_first: bool = False,
    max_categories: int = 50,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Encode categorical column values into numeric representations.

    Supports three encoding techniques:
    - ``one_hot``: Expands discrete categories into binary 0/1 indicator columns.
      Optionally drops the first category level (``drop_first=True``) to prevent
      multicollinearity in linear regression.
    - ``label``: Maps unique category levels to sequential integers (0, 1, 2, ...),
      preserving missing (NaN) values.
    - ``frequency``: Replaces categories with their relative frequency (count / total non-nulls).

    Args:
        df: Source DataFrame.
        column: Column name to encode.
        method: Algorithm name: 'one_hot', 'label', or 'frequency'.
        prefix: Custom prefix for generated one-hot columns (default: column name).
        drop_first: Whether to omit the first category level in one-hot encoding.
        max_categories: Maximum allowed distinct categories for one-hot encoding before raising an error.
        output_column: Name for the destination column when using 'label' or 'frequency'.
            If omitted, updates the column in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, category count exceeds max_categories in one_hot,
            output column name collides with existing columns, or method is invalid.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_methods = {"one_hot", "label", "frequency"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown encoding method: '{method}'. Supported methods: {sorted(valid_methods)}")

    series = df[column]
    non_null = series.dropna()

    try:
        distinct_categories = sorted(non_null.unique())
        use_string_keys = False
    except TypeError:
        distinct_categories = sorted(non_null.astype(str).unique())
        use_string_keys = True

    num_categories = len(distinct_categories)
    result_df = df.copy()

    if method_str == "one_hot":
        if output_column is not None:
            raise TransformationError(
                "output_column cannot be specified for 'one_hot' encoding (use 'prefix' instead)."
            )

        if len(df) == 0:
            return result_df

        if non_null.empty:
            raise TransformationError(
                f"Cannot perform one-hot encoding on column '{column}': column contains only missing/null values."
            )

        if num_categories > max_categories:
            raise TransformationError(
                f"Column '{column}' contains {num_categories} unique categories, "
                f"which exceeds the safety limit of {max_categories}. "
                "Please increase max_categories if intentional or filter the dataset first."
            )

        prefix_str = prefix.strip() if prefix and prefix.strip() else column
        str_distinct = [str(cat) for cat in distinct_categories]
        categories_to_encode = str_distinct[1:] if drop_first else str_distinct

        dummy_col_names = [f"{prefix_str}_{cat}" for cat in categories_to_encode]
        collisions = [
            col
            for col in dummy_col_names
            if col.strip() in stripped_to_original and stripped_to_original[col.strip()] != column
        ]
        if collisions:
            raise TransformationError(
                f"Generated dummy column(s) {collisions} already exist in DataFrame. "
                "Please specify a distinct prefix to avoid overwriting existing data."
            )

        col_pos = list(df.columns).index(column)
        left = df.iloc[:, :col_pos]
        right = df.iloc[:, col_pos + 1 :]
        dummy_dict = {
            f"{prefix_str}_{cat}": (
                ((series.astype(str) == str(cat)) if use_string_keys else (series == cat)) & series.notna()
            ).astype(int)
            for cat in categories_to_encode
        }
        dummy_df = pd.DataFrame(dummy_dict, index=df.index)
        return pd.concat([left, dummy_df, right], axis=1)

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    if non_null.empty:
        if target_col != column:
            result_df[target_col] = pd.Series(float("nan"), index=df.index, dtype=float)
        else:
            result_df[target_col] = result_df[target_col].astype(float)
        return result_df

    if method_str == "label":
        mapping = {cat: float(idx) for idx, cat in enumerate(distinct_categories)}
        if use_string_keys:
            encoded = series.astype(str).map(mapping).where(series.notna(), float("nan"))
        else:
            encoded = series.map(mapping)
        result_df[target_col] = encoded.astype(float)
        return result_df

    elif method_str == "frequency":
        total_count = len(non_null)
        if use_string_keys:
            freq_map = (non_null.astype(str).value_counts() / total_count).to_dict()
            encoded = series.astype(str).map(freq_map).where(series.notna(), float("nan"))
        else:
            freq_map = (non_null.value_counts() / total_count).to_dict()
            encoded = series.map(freq_map)
        result_df[target_col] = encoded.astype(float)
        return result_df


def math_transform(
    df: pd.DataFrame,
    column: str,
    func: str = "log",
    output_column: str | None = None,
) -> pd.DataFrame:
    """Apply a mathematical function (log, log10, log1p, exp, sqrt, abs) to a numeric column.

    Args:
        df: Source DataFrame.
        column: Numeric column name to transform.
        func: Mathematical function name: 'log', 'log10', 'log1p', 'exp', 'sqrt', or 'abs'.
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column does not exist, is not numeric, values violate
            domain constraints (e.g. non-positive values for log), or output column collides.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_funcs = {"log", "log10", "log1p", "exp", "sqrt", "abs"}
    func_str = str(func).lower().strip()
    if func_str not in valid_funcs:
        raise TransformationError(f"Unknown math function: '{func}'. Supported functions: {sorted(valid_funcs)}")

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Math transform requires a numeric column.")
    if pd.api.types.is_datetime64_any_dtype(series.dtype) or pd.api.types.is_timedelta64_dtype(series.dtype):
        raise TransformationError(
            f"Column '{column}' is datetime or timedelta. Math transform requires an integer or float column."
        )
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Math transform requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    non_null = series_numeric.dropna()
    if not non_null.empty:
        if np.isinf(non_null).any():
            raise TransformationError(f"Cannot compute '{func_str}' on column '{column}': contains infinite values.")
        if func_str in ("log", "log10") and (non_null <= 0).any():
            raise TransformationError(
                f"Cannot compute '{func_str}' on column '{column}': contains non-positive values (<= 0)."
            )
        elif func_str == "log1p" and (non_null <= -1).any():
            raise TransformationError(f"Cannot compute 'log1p' on column '{column}': contains values <= -1.")
        elif func_str == "sqrt" and (non_null < 0).any():
            raise TransformationError(f"Cannot compute 'sqrt' on column '{column}': contains negative values (< 0).")

    dispatch = {
        "log": np.log,
        "log10": np.log10,
        "log1p": np.log1p,
        "sqrt": np.sqrt,
    }
    if func_str in dispatch:
        computed = dispatch[func_str](series_numeric.astype(float))
    elif func_str == "exp":
        with np.errstate(over="ignore"):
            computed = np.exp(series_numeric.astype(float))
        if np.isinf(computed).any():
            raise TransformationError(
                f"Function 'exp' caused numerical overflow on column '{column}'. Values exceed maximum float limit."
            )
    elif func_str == "abs":
        if pd.api.types.is_integer_dtype(series_numeric) and (series_numeric == -9223372036854775808).any():
            raise TransformationError(
                f"Cannot compute 'abs' on column '{column}': contains -9223372036854775808 (INT64_MIN), "
                "which overflows 64-bit signed integer limits."
            )
        computed = series_numeric.abs()
    else:
        raise TransformationError(f"Unknown math function: '{func}'. Supported functions: {sorted(valid_funcs)}")

    result_df = df.copy()
    result_df[target_col] = computed
    return result_df
    return result_df


def bin_numeric(
    df: pd.DataFrame,
    column: str,
    method: str = "equal_width",
    bins: int = 5,
    custom_edges: list[float] | None = None,
    labels: list[str] | None = None,
    include_lowest: bool = True,
    right: bool = True,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Discretize and bin numeric column values into intervals or categorical labels.

    Supports:
    - ``equal_width``: Partitions range into equal-width bins.
    - ``equal_frequency``: Partitions values into quantile-based frequency bins.
    - ``custom``: Uses user-defined boundary edges.

    Args:
        df: Source DataFrame.
        column: Column name to bin.
        method: Binning method: 'equal_width', 'equal_frequency', or 'custom'.
        bins: Number of bins for equal_width or equal_frequency (2 to 100).
        custom_edges: Monotonically increasing bin edges for 'custom' method.
        labels: Custom categorical labels for bins.
        include_lowest: Whether first interval includes left edge.
        right: Whether intervals include right boundary.
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, non-numeric, parameters are invalid,
            or output column collides with an existing column.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_methods = {"equal_width", "equal_frequency", "custom"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown binning method: '{method}'. Supported methods: {sorted(valid_methods)}")

    if method_str == "custom":
        if not custom_edges or len(custom_edges) < 2:
            raise TransformationError("custom_edges must contain at least 2 boundary values when method is 'custom'")
        if not all(math.isfinite(edge) for edge in custom_edges):
            raise TransformationError("custom_edges must be finite numbers (no NaN or infinity)")
        for i in range(len(custom_edges) - 1):
            if custom_edges[i] >= custom_edges[i + 1]:
                raise TransformationError("custom_edges must be strictly monotonically increasing")
        if labels is not None and len(labels) != len(custom_edges) - 1:
            raise TransformationError(
                f"Number of labels ({len(labels)}) must equal number of intervals ({len(custom_edges) - 1})"
            )
    else:
        if custom_edges is not None:
            raise TransformationError("custom_edges can only be specified when method is 'custom'")
        if not isinstance(bins, int) or bins < 2 or bins > 100:
            raise TransformationError(f"bins must be an integer between 2 and 100, got: {bins}")
        if labels is not None and len(labels) != bins:
            raise TransformationError(f"Number of labels ({len(labels)}) must equal bins ({bins})")

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Binning requires a numeric column.")
    # pd.to_numeric would silently turn these into int64 nanoseconds.
    if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
        raise TransformationError(
            f"Column '{column}' is a datetime or duration column. Binning requires a numeric column."
        )
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Binning requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    non_null = series_numeric.dropna()
    if non_null.empty:
        result_df = df.copy()
        result_df[target_col] = pd.Series(None, index=df.index, dtype=object)
        return result_df
    if np.isinf(non_null.astype(float)).any():
        raise TransformationError(f"Column '{column}' contains infinite values. Binning requires finite numbers.")

    def _cat_to_object_series(cat_s: pd.Series, use_str: bool = False) -> pd.Series:
        return pd.Series(
            [(str(v) if use_str else v) if pd.notna(v) else None for v in cat_s],
            index=cat_s.index,
            dtype=object,
        )

    if method_str == "equal_width":
        min_val = non_null.min()
        max_val = non_null.max()
        if min_val == max_val:
            val_label = labels[0] if labels is not None else f"[{min_val}]"
            binned = pd.Series(val_label, index=series_numeric.index, dtype=object)
            binned[series_numeric.isna()] = None
        else:
            cat_series = pd.cut(
                series_numeric,
                bins=bins,
                labels=labels if labels is not None else False,
                include_lowest=include_lowest,
                right=right,
            )
            binned = _cat_to_object_series(cat_series, use_str=(labels is None))
    elif method_str == "equal_frequency":
        try:
            cat_series = pd.qcut(
                series_numeric,
                q=bins,
                labels=labels if labels is not None else False,
                duplicates="drop",
            )
        except ValueError as err:
            if (
                "Bin labels must be one fewer than the number of bin edges" in str(err)
                or "duplicate" in str(err).lower()
            ):
                raise TransformationError(
                    "Equal frequency binning produced duplicate quantile boundaries. "
                    "Try using fewer bins or omitting custom labels."
                ) from err
            raise TransformationError(f"Equal frequency binning failed: {err}") from err
        binned = _cat_to_object_series(cat_series, use_str=(labels is None))
    elif method_str == "custom":
        try:
            cat_series = pd.cut(
                series_numeric,
                bins=custom_edges,
                labels=labels if labels is not None else False,
                include_lowest=include_lowest,
                right=right,
            )
        except ValueError as err:
            raise TransformationError(f"Custom binning failed: {err}") from err
        binned = _cat_to_object_series(cat_series, use_str=(labels is None))

    result_df = df.copy()
    result_df[target_col] = binned
    return result_df


def string_replace(df: pd.DataFrame, column: str, find_value: str, replace_value: str) -> pd.DataFrame:
    """Replace occurrences of a substring in a column.

    Args:
        df: Source DataFrame.
        column: Column name to perform replacement on.
        find_value: The substring to find.
        replace_value: The string to replace it with.

    Returns:
        DataFrame with replacements applied.
    """
    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")

    if not find_value:
        raise TransformationError("find_value must not be empty")

    df = df.copy()
    df[column] = df[column].astype(str).str.replace(find_value, replace_value, regex=False)
    return df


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


def melt_dataframe(df: pd.DataFrame, params: MeltParams | dict) -> pd.DataFrame:
    """Unpivot a DataFrame from wide to long format.

    Args:
        df: Source DataFrame.
        params: MeltParams object or dictionary with id_vars, value_vars, var_name, value_name.

    Returns:
        Melted DataFrame.

    Raises:
        TransformationError: If columns are missing or overlap.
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


class _ExactIntTooLargeError(Exception):
    """Internal: an exact intermediate exceeded _EXACT_INT_BIT_CAP bits."""

    pass


# Largest exact integer the overflow re-check will materialise, in bits.
# int64 values are at most 63 bits, so legitimate intermediates stay far
# below this; anything above it cannot fit the result dtype anyway, and
# refusing to compute it keeps ``a ** 99999999`` from hanging the worker.
_EXACT_INT_BIT_CAP = 8192

_EXACT_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_EXACT_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _exact_int_min_max(value) -> tuple[int, int] | None:
    """(min, max) of the integer values in a scalar or Series, or None.

    Returns None when the value is not integral throughout (floats, strings,
    or mixed object columns): those paths cannot produce a giant int, so no
    size estimate applies to them.
    """
    if isinstance(value, bool):
        return (int(value), int(value))
    if isinstance(value, numbers.Integral):
        return (int(value), int(value))
    if isinstance(value, pd.Series):
        if len(value) == 0:
            return (0, 0)
        try:
            low = value.min()
            high = value.max()
        except TypeError:
            return None
        if isinstance(low, (bool, numbers.Integral)) and isinstance(high, (bool, numbers.Integral)):
            return (int(low), int(high))
        return None
    return None


def _check_pow_size(base, exponent) -> None:
    """Raise _ExactIntTooLargeError if ``base ** exponent`` would be huge.

    Estimated from the largest base magnitude and the largest non-negative
    exponent before anything is computed: a negative exponent can only
    produce a float (or 1), and a base of 0, 1, or -1 stays bounded, so
    those need no check.
    """
    base_range = _exact_int_min_max(base)
    exp_range = _exact_int_min_max(exponent)
    if base_range is None or exp_range is None or exp_range[1] <= 0:
        return
    max_base = max(abs(base_range[0]), abs(base_range[1]))
    if max_base <= 1:
        return
    if exp_range[1] * max(1, max_base.bit_length()) > _EXACT_INT_BIT_CAP:
        raise _ExactIntTooLargeError(f"{max_base} ** {exp_range[1]} exceeds the exact-evaluation cap")


def _eval_exact_node(node, namespace: dict[str, pd.Series]):
    """Evaluate one AST node of a validated formula with exact arithmetic.

    Only the node types the formula allowlist permits are implemented, so a
    node outside that set fails closed instead of executing. Column values
    are object-dtype Series holding Python ints, so arithmetic is exact;
    boolean logic follows pandas ``eval`` semantics (elementwise ``&``/``|``
    on Series, short-circuit ``and``/``or`` on scalars).
    """
    if isinstance(node, ast.Expression):
        return _eval_exact_node(node.body, namespace)
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, int | float | str | bool):
            raise TransformationError(f"Formula contains unsupported literal: {type(node.value).__name__}")
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in namespace:
            raise NameError(f"Unknown name '{node.id}' in formula")
        return namespace[node.id]
    if isinstance(node, ast.BinOp):
        left = _eval_exact_node(node.left, namespace)
        right = _eval_exact_node(node.right, namespace)
        if isinstance(node.op, ast.Pow):
            _check_pow_size(left, right)
        try:
            return _EXACT_BINOPS[type(node.op)](left, right)
        except KeyError:
            raise TransformationError(f"Formula contains unsupported operator: {type(node.op).__name__}") from None
    if isinstance(node, ast.UnaryOp):
        value = _eval_exact_node(node.operand, namespace)
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        if isinstance(node.op, ast.Not):
            return ~value if isinstance(value, pd.Series) else (not value)
        raise TransformationError(f"Formula contains unsupported operator: {type(node.op).__name__}")
    if isinstance(node, ast.BoolOp):
        values = [_eval_exact_node(child, namespace) for child in node.values]
        if any(isinstance(value, pd.Series) for value in values):
            result = values[0]
            for value in values[1:]:
                result = (result & value) if isinstance(node.op, ast.And) else (result | value)
            return result
        result = values[0]
        for value in values[1:]:
            result = (result and value) if isinstance(node.op, ast.And) else (result or value)
        return result
    if isinstance(node, ast.Compare):
        left = _eval_exact_node(node.left, namespace)
        result = None
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_exact_node(comparator, namespace)
            try:
                compared = _EXACT_COMPARE_OPS[type(op)](left, right)
            except KeyError:
                raise TransformationError(f"Formula contains unsupported operator: {type(op).__name__}") from None
            result = compared if result is None else (result & compared)
            left = right
        return result
    raise TransformationError(f"Formula contains unsupported syntax: {type(node).__name__}")


def _evaluate_formula_exactly(df: pd.DataFrame, expr: str) -> pd.Series:
    """Re-evaluate an already-validated formula with exact integer arithmetic.

    Integer and boolean columns are converted to object dtype, which holds
    arbitrary-precision Python ints, so no intermediate result wraps or
    rounds. The frame is a shallow copy: columns are only replaced on the
    copy, never mutated, so the caller's data is untouched.

    ``DataFrame.eval`` handles most expressions on the converted frame. The
    few it refuses on object dtype (notably ``**``) fall back to a restricted
    AST walker over the same validated expression — never raw ``eval()``.
    The walker only implements the node types the formula allowlist permits,
    and it refuses powers whose result would exceed ``_EXACT_INT_BIT_CAP``
    bits before computing them, so ``a ** 99999999`` is rejected instead of
    materialising a gigantic int.
    """
    ref_df = df.copy(deep=False)
    for col in ref_df.columns:
        if pd.api.types.is_integer_dtype(ref_df[col].dtype) or pd.api.types.is_bool_dtype(ref_df[col].dtype):
            ref_df[col] = ref_df[col].astype(object)
    try:
        return ref_df.eval(expr, local_dict={"__builtins__": {}})
    except TypeError:
        # pandas' expression parser refuses a few operators (notably **)
        # on object dtype even though the arithmetic itself is well-defined
        # for Python ints. Evaluate the same validated expression directly
        # over the converted columns instead: non-identifier column names
        # appear backtick-wrapped in the validated string, so swap each for
        # a generated placeholder bound to that column.
        namespace: dict[str, pd.Series] = {}
        rewritten = expr
        for position, col in enumerate(ref_df.columns):
            if f"`{col}`" in rewritten:
                placeholder = f"_exact_ref_col_{position}"
                rewritten = rewritten.replace(f"`{col}`", placeholder)
                namespace[placeholder] = ref_df[col]
            elif isinstance(col, str) and col.isidentifier() and not keyword.iskeyword(col):
                namespace[col] = ref_df[col]
        tree = ast.parse(rewritten, mode="eval")
        try:
            return _eval_exact_node(tree.body, namespace)
        except _ExactIntTooLargeError:
            raise TransformationError("Formula result overflows the 64-bit integer range") from None


def _reject_formula_int_overflow(df: pd.DataFrame, expr: str, result: pd.Series) -> None:
    """Reject a formula whose integer result silently wrapped past its range.

    pandas evaluates integer arithmetic in fixed-width dtypes, so
    ``a ** 1000`` wraps modulo 2**64 instead of erroring. Re-evaluate the
    same expression exactly (see ``_evaluate_formula_exactly``) and reject
    when an exact value disagrees with the computed one: disagreement means
    the true result does not fit the result dtype, so the computed value
    wrapped. Exact comparison also keeps large in-range formulas working —
    subtracting two epoch-nanosecond timestamps (~1.7e18, above the 2**53
    float64 precision limit) is checked exactly instead of against a
    rounded float reference. Only integer-dtype results are checked; float,
    boolean and object results cannot wrap this way. If the exact
    re-evaluation cannot run, the original result is left untouched, with a
    warning logged, rather than breaking a formula that works today.
    """
    if not isinstance(result, pd.Series):
        return
    if not pd.api.types.is_integer_dtype(result.dtype):
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ref = _evaluate_formula_exactly(df, expr)
    except TransformationError:
        # The re-check itself concluded the result overflows (e.g. the
        # exact-evaluation cap refused a giant power): that is a verdict,
        # not a failure to check, so it must reach the caller as a 400.
        raise
    except Exception:
        logger.warning("Could not re-check a formula result for integer overflow; leaving it unchecked")
        return
    if not isinstance(ref, pd.Series):
        return
    ref_vals = ref.to_numpy(dtype=object)
    int_vals = result.to_numpy(dtype=object)
    ref_na = pd.isna(ref_vals)
    int_na = pd.isna(int_vals)
    both_present = ~ref_na & ~int_na
    mismatched = bool((ref_na != int_na).any()) or bool((ref_vals[both_present] != int_vals[both_present]).any())
    if mismatched:
        raise TransformationError("Formula result overflows the 64-bit integer range")


def add_formula_column(df: pd.DataFrame, column_name: str, expression: str) -> pd.DataFrame:
    """Add a computed column evaluated from a sandboxed formula expression.

    The expression is validated against an AST allowlist (arithmetic,
    comparisons, boolean logic, column references, and literals only) before
    being evaluated with ``DataFrame.eval`` — never raw ``eval()``. The
    integer-overflow re-check uses the same validated expression through a
    restricted AST walker, also without ``eval()``.

    Args:
        df: Source DataFrame.
        column_name: Name for the new computed column.
        expression: Formula referencing existing columns, e.g. ``price * quantity``.

    Returns:
        DataFrame with the computed column appended.

    Raises:
        TransformationError: If the target name is blank, already exists, the
            formula cannot be evaluated against the dataset, or its integer
            result overflows the 64-bit range.
        HTTPException: If the formula fails validation — empty, dangerous,
            unparseable, or referencing an unknown column.
    """
    column_name = column_name.strip()
    if not column_name:
        raise TransformationError("New column name must not be empty")
    if column_name in df.columns:
        raise TransformationError(f"Column '{column_name}' already exists")

    # The validator returns the exact string to evaluate, with quotes
    # normalized and non-identifier column names backtick-wrapped, so the
    # string that passes the AST allowlist is the string that runs.
    expr = prepare_formula_expression(expression, list(df.columns))

    df = df.copy()
    try:
        result = df.eval(expr, local_dict={"__builtins__": {}})
    except Exception as e:
        reason = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
        raise TransformationError(f"Formula could not be evaluated: {reason}") from e

    if isinstance(result, pd.DataFrame):
        raise TransformationError("Formula must produce a single column of values")

    _reject_formula_int_overflow(df, expr, result)

    df[column_name] = result
    return df


def apply_add_file(df: pd.DataFrame, file_path: str) -> pd.DataFrame:
    """Append a stored inventory file's rows onto the DataFrame.

    The one deliberately impure function in this module: replaying an append
    requires reading the immutable stored file back from disk. The path always
    comes from server-written ``addFile`` log entries (or the endpoint that
    writes them), never from client input.

    Args:
        df: Source DataFrame.
        file_path: Path to the stored inventory file (inside the upload dir).

    Returns:
        The combined DataFrame with columns unioned and a fresh index.

    Raises:
        TransformationError: If the stored file is missing or unreadable.
    """
    try:
        new_df = read_table_safe(Path(file_path))
    except Exception as e:
        logger.warning("Could not read stored file for addFile replay: %s", file_path)
        raise TransformationError("Stored file for this append is missing or unreadable") from e
    return append_dataframes(df, new_df)


def apply_merge_dataset(
    df: pd.DataFrame,
    file_path: str | None = None,
    left_on: list[str] | str | None = None,
    right_on: list[str] | str | None = None,
    how: str = "inner",
    suffixes: list[str] | tuple[str, str] = ("_left", "_right"),
    max_rows_limit: int | None = None,
) -> pd.DataFrame:
    """Replay a mergeDataset transformation from an immutable stored file.

    Args:
        df: Source DataFrame.
        file_path: Path to the stored lookup file.
        left_on: Left key column(s).
        right_on: Right key column(s).
        how: Relational join type.
        suffixes: Overlapping column suffixes.
        max_rows_limit: Row limit recorded when the merge was committed. ``None``
            (historical logs without the field) falls back to the default limit.

    Returns:
        The merged DataFrame with normalized columns and index.
    """
    if not file_path:
        logger.warning("No file_path recorded for mergeDataset replay; returning DataFrame unchanged.")
        return df
    try:
        right_df = read_table_safe(Path(file_path))
    except Exception as e:
        logger.warning("Could not read stored file for mergeDataset replay: %s", file_path)
        raise TransformationError("Stored file for this merge is missing or unreadable") from e
    from app.services.merge_service import merge_dataframes

    limit = MAX_MERGE_ROWS_LIMIT if max_rows_limit is None else max_rows_limit
    return merge_dataframes(
        df, right_df, left_on=left_on, right_on=right_on, how=how, suffixes=tuple(suffixes), max_rows_limit=limit
    )


@dataclass(frozen=True)
class TransformationSpec:
    """Describes how to validate, dispatch, and persist one transformation.

    Attributes:
        func: Name of the pure transformation function in this module, resolved at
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
    """

    func: str
    label: str
    params_field: str | None
    missing_error: str | None
    build_args: Callable[[dict], tuple]
    replay_tolerant: bool = False
    reusable: bool = True


def _col_params(details: dict, field: str) -> dict:
    """Resolve column params, falling back to the legacy ``col_params`` log key."""
    return details.get(field) or details.get("col_params")


def resolve_transformation(name: str) -> Callable[..., pd.DataFrame]:
    """Resolve a registry function name to the current module-level callable.

    Looked up dynamically so tests (and any future wrapping) can patch the
    function on this module and have both the execution and replay paths honor it.
    """
    return globals()[name]


TRANSFORMATION_REGISTRY: dict[OperationType, TransformationSpec] = {
    OperationType.filter: TransformationSpec(
        func="apply_filter",
        label="Filter",
        params_field="parameters",
        missing_error="Filter parameters required",
        build_args=lambda d: (d["parameters"]["column"], d["parameters"]["condition"], d["parameters"]["value"]),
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
        build_args=lambda d: (
            (d.get("merge_params") or d).get("file_path"),
            (d.get("merge_params") or d).get("left_on"),
            (d.get("merge_params") or d).get("right_on"),
            (d.get("merge_params") or d).get("how", "inner"),
            (d.get("merge_params") or d).get("suffixes", ("_left", "_right")),
            (d.get("merge_params") or d).get("max_rows_limit"),
        ),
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
        ),
        reusable=True,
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

    parts = [f"{key}: {_summary_value(value)}" for key, value in params.items() if value not in (None, "", [], {})]
    summary = ", ".join(parts)
    return summary if len(summary) <= max_length else summary[: max_length - 1] + "…"


def apply_logged_transformation(df: pd.DataFrame, action_type: str, action_details: dict) -> pd.DataFrame:
    """Replay a logged transformation from its serialized form.

    Used by the save endpoint to apply pending transformations to the original
    dataset file. Each action_details dict contains the serialized parameters
    from the original TransformationInput, so dispatch resolves through the same
    TRANSFORMATION_REGISTRY the execution path uses.

    Args:
        df: Source DataFrame.
        action_type: The operation type string.
        action_details: Dict of the full transformation parameters.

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

    return resolve_transformation(spec.func)(df, *args)
