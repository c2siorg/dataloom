"""Shared pieces of the transformation functions: the error type, column lookup and bool parsing."""

import numbers

import pandas as pd


class TransformationError(Exception):
    """Raised when a transformation cannot be applied due to invalid input."""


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
    if pd.api.types.is_bool_dtype(dtype):
        return "boolean"
    if pd.api.types.is_numeric_dtype(dtype):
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


def _resolve_output_column(df: pd.DataFrame, column: str, output_column: str | None) -> str:
    """Resolve an optional destination column name and guard against collisions.

    When ``output_column`` is None, returns ``column`` for in-place mutation.
    Otherwise strips whitespace, rejects blank names, and rejects collisions
    with any column other than the already-resolved source ``column``.
    """
    if output_column is None:
        return column

    out_col_clean = output_column.strip()
    if not out_col_clean:
        raise TransformationError("output_column must not be empty or whitespace only.")

    if any(col != column and col.strip() == out_col_clean for col in df.columns):
        raise TransformationError(
            f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
        )
    return column if out_col_clean == column.strip() else out_col_clean


def _is_nullable_integer_dtype(dtype) -> bool:
    """Return True for pandas nullable integer extension dtypes (Int8..Int64, UInt8..UInt64)."""
    return isinstance(dtype, pd.api.extensions.ExtensionDtype) and pd.api.types.is_integer_dtype(dtype)
