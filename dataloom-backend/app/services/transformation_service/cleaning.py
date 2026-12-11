"""Cleaning transforms: fill empty cells, casts, whitespace, text case, dates, string replace, split and concat."""

import math
import numbers
import re
import time
from collections.abc import Callable
from datetime import date, datetime

import pandas as pd
import regex

from app.schemas import DateComponent, FillStrategy, TextTransformCase
from app.services.transformation_service.common import (
    TransformationError,
    _cast_to_bool,
    _has_stripped_column,
    _is_nullable_integer_dtype,
    _parse_bool,
    _resolve_column,
    _resolve_output_column,
)
from app.utils.pandas_helpers import parse_datetime_column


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

    if pd.api.types.is_timedelta64_dtype(dtype):
        if isinstance(value, pd.Timedelta):
            return value
        if isinstance(value, str):
            try:
                return pd.to_timedelta(value)
            except (ValueError, TypeError, OverflowError):
                pass
        raise TransformationError(
            f"Cannot fill timedelta column '{column_name}' with {value!r}. Expected a duration value."
        )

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
    coerces all of its values to NaN, but that guard lets datetimes,
    timedeltas and booleans through: ``to_numeric`` converts datetimes and
    timedeltas to nanosecond integers and booleans to 0/1 instead of NaN,
    so a datetime column would be filled with a raw nanosecond count, a
    timedelta column with the mean of its nanosecond counts (and a null
    timedeltas NaT counts as the int64 minimum, so the "mean" is a
    garbage negative float), and a boolean column with 0.5. Object
    columns of plain Python bools (e.g. a CSV boolean column with a
    missing value, which pandas reads as object dtype) need the same
    rejection.
    """
    if (
        pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_bool_dtype(series)
    ):
        return True
    non_null = series.dropna()
    return len(non_null) > 0 and all(isinstance(v, bool) for v in non_null)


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
        if target_type in ("integer", "float") and pd.api.types.is_timedelta64_dtype(df[column]):
            # Same trap as the datetime branch above: pd.to_numeric
            # converts timedeltas to nanosecond integers instead of NaN
            # (one day becomes 86400000000000), and a null becomes the
            # int64 minimum, so the cast would silently rewrite the
            # durations as meaningless counts. Refuse instead.
            raise TransformationError(
                f"Cannot cast timedelta column '{column}' to {target_type}: durations would become nanosecond counts"
            )

        if target_type == "string":
            series = df[column]
            # Preserve missing values as null rather than turning None/NaN/<NA>/NaT into strings.
            df[column] = series.astype(str).astype(object).where(series.notna(), None)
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
            df[column] = df[column].apply(lambda v: _cast_to_bool(v, column)).astype("boolean")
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
    series = df[column]
    # Preserve missing values rather than turning NaN/None/<NA> into literal strings.
    replaced = series.astype(str).str.replace(find_value, replace_value, regex=False)
    df[column] = replaced.astype(object).where(series.notna(), series)
    return df


def text_transform(
    df: pd.DataFrame,
    column: str,
    mode: str = "alphanumeric_only",
    output_column: str | None = None,
) -> pd.DataFrame:
    """Apply pattern cleaning or sentence-style capitalization to a text column.

    Narrowed to modes not covered by ``standardizeCase`` (which handles ``lower``,
    ``upper``, ``title``, and ``sentence``):
    - ``alphanumeric_only``: Strips non-alphanumeric punctuation and symbols (including
      underscores) while preserving whitespace.
    - ``capitalize``: Capitalizes the first character of the string and lowercases the rest.

    Args:
        df: Source DataFrame.
        column: Column name to transform.
        mode: Text transformation mode ('alphanumeric_only' or 'capitalize').
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column does not exist, mode is unknown,
            column is non-text, or output_column collides.
    """
    column = _resolve_column(df, column)

    valid_modes = {m.value for m in TextTransformCase}
    mode_str = str(mode).lower().strip()
    if mode_str not in valid_modes:
        raise TransformationError(f"Unknown text transform mode: '{mode}'. Supported modes: {sorted(valid_modes)}")

    target_col = _resolve_output_column(df, column, output_column)

    series = df[column]
    if (
        pd.api.types.is_bool_dtype(series)
        or (pd.api.types.is_numeric_dtype(series) and not series.isna().all())
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
    ):
        raise TransformationError(
            f"Column '{column}' is not a text column. Text transformations require string or object data."
        )

    non_null = series.dropna()
    if non_null.empty:
        result_df = df.copy()
        if target_col != column:
            result_df[target_col] = pd.Series(None, index=df.index, dtype=object)
        return result_df

    result_df = df.copy()
    mask = series.notna()
    result_col = pd.Series(index=series.index, dtype=object)
    str_series = series.loc[mask].astype(str)

    if mode_str == TextTransformCase.capitalize.value:
        transformed = str_series.str.capitalize()
    else:
        # Explicitly strip punctuation and underscores while preserving whitespace
        transformed = str_series.str.replace(r"[^\w\s]|_", "", regex=True)

    result_col.loc[mask] = transformed
    result_df[target_col] = result_col.where(mask, None)
    return result_df


def split_column(
    df: pd.DataFrame,
    column: str,
    delimiter: str,
    new_columns: list[str],
    drop_source: bool = False,
) -> pd.DataFrame:
    """Split a text column on a literal delimiter into named output columns.

    Uses ``Series.str.split(delimiter, n=len(new_columns) - 1, expand=True, regex=False)``
    so regex metacharacters in ``delimiter`` match literally and the last output column
    retains any remainder. Rows with fewer parts leave trailing output columns empty,
    and an empty source cell leaves all output columns empty.

    Args:
        df: Source DataFrame.
        column: Name of the text column to split.
        delimiter: Non-empty literal delimiter string.
        new_columns: 2 to 20 unique output column names that do not clash with existing columns.
        drop_source: When True, replace the source column in place; otherwise insert
            new columns immediately after the source column.

    Returns:
        Transformed DataFrame with the split columns inserted.

    Raises:
        TransformationError: If the source column is missing, is not a text column,
            the delimiter is empty, or output column names are invalid/colliding.
    """
    column = _resolve_column(df, column)

    if not isinstance(delimiter, str) or delimiter == "":
        raise TransformationError("delimiter must not be empty")

    if not new_columns or len(new_columns) < 2 or len(new_columns) > 20:
        raise TransformationError("new_columns must contain between 2 and 20 column names")

    cleaned_new_cols: list[str] = []
    seen: set[str] = set()
    for raw_name in new_columns:
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            raise TransformationError("Output column names must not be empty or whitespace")
        if name in seen:
            raise TransformationError(f"Duplicate output column name '{name}' in new_columns")
        if _has_stripped_column(df, name):
            raise TransformationError(f"Column '{name}' already exists. Please choose a different name.")
        seen.add(name)
        cleaned_new_cols.append(name)

    series = df[column]
    non_text_msg = f"Column '{column}' is not a text column. Use Cast Data Type to convert it to string first."
    if (
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_integer_dtype(series)
    ):
        raise TransformationError(non_text_msg)

    non_null = series.dropna()
    if not non_null.empty and (pd.api.types.is_float_dtype(series) or not all(isinstance(v, str) for v in non_null)):
        raise TransformationError(non_text_msg)

    n_cols = len(cleaned_new_cols)
    if non_null.empty:
        split_df = pd.DataFrame(
            {name: pd.Series([None] * len(df), index=df.index, dtype=object) for name in cleaned_new_cols},
            index=df.index,
        )
    else:
        cleaned_series = series.where(series != "", other=None)
        raw_split = cleaned_series.str.split(delimiter, n=n_cols - 1, expand=True, regex=False)
        for idx in range(n_cols):
            if idx not in raw_split.columns:
                raw_split[idx] = pd.Series([None] * len(df), index=df.index, dtype=object)
        split_df = raw_split[list(range(n_cols))].rename(columns=dict(enumerate(cleaned_new_cols)))

    col_pos = list(df.columns).index(column)
    left_end = col_pos if drop_source else col_pos + 1
    left = df.iloc[:, :left_end].copy()
    right = df.iloc[:, col_pos + 1 :].copy()
    return pd.concat([left, split_df, right], axis=1)


def _series_to_concat_tokens(series: pd.Series) -> list[str | None]:
    """Convert a Series of any supported dtype into per-row text tokens (or None for empty/null)."""
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        non_null = series.dropna()
        if non_null.empty:
            return [None] * len(series)
        has_tz = series.dt.tz is not None
        has_time = (
            non_null.dt.hour.ne(0)
            | non_null.dt.minute.ne(0)
            | non_null.dt.second.ne(0)
            | non_null.dt.microsecond.ne(0)
            | non_null.dt.nanosecond.ne(0)
        ).any()
        if not has_time and not has_tz:
            formatted = series.dt.strftime("%Y-%m-%d")
            return [val if pd.notna(orig) else None for orig, val in zip(series, formatted, strict=True)]
        return [None if pd.isna(val) else str(val) for val in series]

    tokens: list[str | None] = []
    for val in series:
        if pd.isna(val):
            tokens.append(None)
        elif isinstance(val, str):
            tokens.append(None if val == "" else val)
        elif pd.api.types.is_bool(val):
            tokens.append(str(bool(val)))
        elif isinstance(val, numbers.Integral):
            tokens.append(str(int(val)))
        elif isinstance(val, numbers.Real):
            fval = float(val)
            if math.isfinite(fval) and fval.is_integer():
                tokens.append(str(int(fval)))
            else:
                tokens.append(str(fval))
        else:
            text = str(val)
            tokens.append(None if text == "" else text)
    return tokens


def concat_columns(
    df: pd.DataFrame,
    columns: list[str],
    separator: str,
    new_column: str,
    skip_nulls: bool = True,
    drop_sources: bool = False,
) -> pd.DataFrame:
    """Concatenate two or more columns into a new column with a separator.

    Each source column is converted to text before joining so mixed column types
    work seamlessly, and whole-number floats are formatted without a trailing ``.0``.

    Args:
        df: Source DataFrame.
        columns: 2 or more existing column names, joined in the given order.
        separator: Separator string placed between values (may be empty).
        new_column: Name for the destination column; must not already exist.
        skip_nulls: When True, empty/null values and their separators are omitted
            (all-empty rows remain empty). When False, any empty/null value yields
            an empty result for that row.
        drop_sources: When True, drop the source columns after building ``new_column``.

    Returns:
        Transformed DataFrame with ``new_column`` added.

    Raises:
        TransformationError: If fewer than 2 columns are given, columns are missing
            or duplicated, or ``new_column`` is blank or collides with an existing column.
    """
    if not columns or len(columns) < 2:
        raise TransformationError("At least 2 columns are required for concatenation")

    if not isinstance(separator, str):
        raise TransformationError("separator must be a string")

    new_col_clean = new_column.strip() if isinstance(new_column, str) else ""
    if not new_col_clean:
        raise TransformationError("new_column must not be empty or whitespace")

    resolved_columns: list[str] = []
    seen_resolved: set[str] = set()
    for col in columns:
        if not isinstance(col, str) or not col.strip():
            raise TransformationError("Source column names must not be empty or whitespace")
        resolved = _resolve_column(df, col)
        if resolved in seen_resolved:
            raise TransformationError(f"Duplicate column '{col}' in columns")
        seen_resolved.add(resolved)
        resolved_columns.append(resolved)

    if _has_stripped_column(df, new_col_clean):
        raise TransformationError(f"Column '{new_col_clean}' already exists. Please choose a different name.")

    per_col_tokens = [_series_to_concat_tokens(df[col]) for col in resolved_columns]

    joined_values: list[str | None] = []
    for row_parts in zip(*per_col_tokens, strict=True):
        if skip_nulls:
            present = [part for part in row_parts if part is not None]
            joined_values.append(separator.join(present) if present else None)
        elif any(part is None for part in row_parts):
            joined_values.append(None)
        else:
            joined_values.append(separator.join(part for part in row_parts if part is not None))

    result_df = df.copy()
    result_df[new_col_clean] = pd.Series(joined_values, index=df.index, dtype=object)
    if drop_sources:
        result_df = result_df.drop(columns=resolved_columns)
    return result_df


def extract_date_part(
    df: pd.DataFrame,
    column: str,
    component: str = "year",
    output_column: str | None = None,
) -> pd.DataFrame:
    """Extract a temporal component (year, month, day, day_of_week, hour, quarter) from a datetime column.

    All datetime parsing normalizes values to UTC (``utc=True``) so mixed-offset strings
    are handled consistently without falling back to object dtype. Timezone-aware timestamps
    therefore reflect their UTC wall-clock components.

    Args:
        df: Source DataFrame.
        column: Column name containing dates or timestamps.
        component: Temporal component name: 'year', 'month', 'day', 'day_of_week', 'hour', or 'quarter'.
        output_column: Destination column name. Defaults to '{column}_{component}'.
            Pass the column name itself to overwrite in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, component is invalid, values cannot be
            parsed as dates, or output column collides with an existing column.
    """
    column = _resolve_column(df, column)

    valid_components = {c.value for c in DateComponent}
    comp_str = str(component).lower().strip()
    if comp_str not in valid_components:
        raise TransformationError(
            f"Unknown date component: '{component}'. Supported components: {sorted(valid_components)}"
        )

    destination = output_column if output_column is not None else f"{column}_{comp_str}"
    target_col = _resolve_output_column(df, column, destination)

    series = df[column]
    if pd.api.types.is_bool_dtype(series) or pd.api.types.is_numeric_dtype(series):
        raise TransformationError(
            f"Column '{column}' is numeric or boolean. "
            "Date component extraction requires a date, timestamp, or string column."
        )

    try:
        parsed_dates = pd.to_datetime(series, format="mixed", errors="coerce", utc=True)
    except Exception as err:
        raise TransformationError(f"Column '{column}' could not be parsed as datetime: {err}") from err

    non_null_original = series.dropna()
    if not non_null_original.empty and parsed_dates.dropna().empty:
        raise TransformationError(f"Column '{column}' could not be parsed as datetime.")

    getters = {
        DateComponent.year.value: lambda dt: dt.year,
        DateComponent.month.value: lambda dt: dt.month,
        DateComponent.day.value: lambda dt: dt.day,
        DateComponent.day_of_week.value: lambda dt: dt.dayofweek,
        DateComponent.hour.value: lambda dt: dt.hour,
        DateComponent.quarter.value: lambda dt: dt.quarter,
    }

    extracted = getters[comp_str](parsed_dates.dt)
    result_df = df.copy()
    result_df[target_col] = extracted.astype("Int64")
    return result_df


def coalesce_cols(
    df: pd.DataFrame,
    columns: list[str],
    output_column: str,
    drop_source_columns: bool = False,
) -> pd.DataFrame:
    """Coalesce multiple columns left-to-right, taking the first non-null value per row.

    Args:
        df: Source DataFrame.
        columns: Ordered list of at least 2 column names to coalesce.
        output_column: Destination column name.
        drop_source_columns: If True, removes the source columns after coalescing.

    Returns:
        Transformed DataFrame containing the coalesced column.

    Raises:
        TransformationError: If fewer than 2 columns are given, any column is missing,
            duplicate columns are passed, or output_column is blank/collides.
    """
    if not columns or len(columns) < 2:
        raise TransformationError("At least 2 columns are required for coalesceCols.")

    resolved_cols = [_resolve_column(df, col) for col in columns]
    sources = set(resolved_cols)
    if len(sources) != len(resolved_cols):
        raise TransformationError("Duplicate column in coalesceCols.")

    out_col_clean = output_column.strip() if output_column else ""
    if not out_col_clean:
        raise TransformationError("output_column must not be empty or whitespace only.")

    if any(col.strip() == out_col_clean and not (drop_source_columns and col in sources) for col in df.columns):
        raise TransformationError(
            f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
        )

    coalesced = df[resolved_cols[0]].copy()
    for col in resolved_cols[1:]:
        coalesced = coalesced.combine_first(df[col])

    result_df = df.copy()
    if drop_source_columns:
        cols_to_drop = [c for c in resolved_cols if c != out_col_clean]
        if cols_to_drop:
            result_df = result_df.drop(columns=cols_to_drop)
    result_df[out_col_clean] = coalesced
    return result_df


_UNMAPPED_SENTINEL = object()


def map_values(
    df: pd.DataFrame,
    column: str,
    mapping: dict,
    default_value=None,
    preserve_unmapped: bool = True,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Map discrete values in a column using a lookup dictionary.

    Args:
        df: Source DataFrame.
        column: Source column name to map.
        mapping: Non-empty dictionary mapping source values to replacement values.
        default_value: Value used for unmapped entries when ``preserve_unmapped`` is False.
        preserve_unmapped: When True, unmapped non-null values keep their original value.
        output_column: Optional target column name; overwrites ``column`` when omitted.

    Returns:
        DataFrame with mapped values in ``output_column`` or ``column``.
    """
    if column not in df.columns:
        raise TransformationError(f"Column '{column}' not found")

    if not isinstance(mapping, dict) or not mapping:
        raise TransformationError("mapping must contain at least one entry")

    target_col = column
    if output_column is not None:
        if not output_column.strip():
            raise TransformationError("output_column must not be empty")
        if output_column != column and output_column in df.columns:
            raise TransformationError(f"Output column '{output_column}' already exists")
        target_col = output_column

    for replacement in (*mapping.values(), default_value):
        if replacement is not None and (
            not isinstance(replacement, (str, int, float, bool))
            or (isinstance(replacement, float) and not math.isfinite(replacement))
        ):
            raise TransformationError("Mapping replacements must be finite scalar values or null")

    def _lookup(val):
        if pd.isna(val):
            return val
        if not isinstance(val, bool) and val in mapping:
            return mapping[val]
        str_val = str(val)
        if str_val in mapping:
            return mapping[str_val]
        if isinstance(val, float) and val.is_integer():
            int_str = str(int(val))
            if int_str in mapping:
                return mapping[int_str]
        return _UNMAPPED_SENTINEL

    def _map_cell(val):
        resolved = _lookup(val)
        if resolved is _UNMAPPED_SENTINEL:
            return val if preserve_unmapped else default_value
        return resolved

    df = df.copy()
    df[target_col] = df[column].map(_map_cell)
    return df


REGEX_TIME_BUDGET_SECONDS = 5.0


def regex_transform(
    df: pd.DataFrame,
    column: str,
    action: str = "replace",
    pattern: str = "",
    replacement: str = "",
    case_sensitive: bool = True,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Apply regex replace, extract, or match on a text column.

    Supports:
    - ``replace``: Replace regex matches with ``replacement`` (defaults to in-place).
    - ``extract``: Extract first capture group (or full match if no groups) into a new column
      (defaults to ``{column}_extract``); non-matching rows become ``None``.
    - ``match``: Return boolean match indicator (defaults to ``{column}_match``).

    Evaluation uses the ``regex`` module with a shared per-transform time budget
    (``REGEX_TIME_BUDGET_SECONDS``) across all rows to protect against catastrophic
    backtracking.

    Args:
        df: Source DataFrame.
        column: Text column name.
        action: One of ``replace``, ``extract``, or ``match``.
        pattern: Non-empty regular expression pattern.
        replacement: Replacement string used when ``action == 'replace'``.
        case_sensitive: Whether matching is case-sensitive.
        output_column: Destination column name. Pass column name to overwrite in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If column is missing/non-text, pattern is empty or invalid,
            replacement template is invalid, evaluation exceeds the time budget,
            action is unsupported, or output_column collides.
    """
    column = _resolve_column(df, column)
    action_str = str(action).lower().strip()
    if action_str not in {"replace", "extract", "match"}:
        raise TransformationError(
            f"Unknown regex action: '{action}'. Supported actions: ['extract', 'match', 'replace']"
        )

    if not pattern:
        raise TransformationError("pattern must not be empty.")

    flags = 0 if case_sensitive else regex.IGNORECASE
    try:
        compiled = regex.compile(pattern, flags=flags)
    except regex.error as err:
        raise TransformationError(f"Invalid regular expression '{pattern}': {err}") from err

    if action_str == "replace":
        try:
            compiled.sub(replacement, "")
        except regex.error as err:
            raise TransformationError(f"Invalid regex replacement '{replacement}': {err}") from err

    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if _has_stripped_column(df, out_col_clean) and out_col_clean != column.strip():
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column.strip() else out_col_clean
    elif action_str == "replace":
        target_col = column
    else:
        default_col = f"{column.strip()}_{action_str}"
        if _has_stripped_column(df, default_col):
            raise TransformationError(
                f"Output column '{default_col}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = default_col

    series = df[column]
    if (
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_numeric_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
    ):
        raise TransformationError(
            f"Column '{column}' is not a text column. Regex transformations require string or object data."
        )

    non_null = series.dropna()
    if non_null.empty:
        result_df = df.copy()
        if target_col != column:
            result_df[target_col] = pd.Series(None, index=df.index, dtype=object)
        return result_df

    deadline = time.monotonic() + REGEX_TIME_BUDGET_SECONDS

    def _remaining_timeout() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Regex evaluation exceeded the time budget.")
        return remaining

    def _replace_one(text: str) -> str:
        return compiled.sub(replacement, text, timeout=_remaining_timeout())

    def _extract_one(text: str) -> str | None:
        m = compiled.search(text, timeout=_remaining_timeout())
        if m is None:
            return None
        return m.group(1) if m.lastindex else m.group(0)

    def _match_one(text: str) -> bool:
        return compiled.search(text, timeout=_remaining_timeout()) is not None

    result_df = df.copy()
    mask = series.notna()
    result_col = pd.Series(index=series.index, dtype=object)

    if mask.any():
        str_series = series.loc[mask].astype(str)
        try:
            if action_str == "replace":
                transformed = str_series.map(_replace_one)
            elif action_str == "extract":
                transformed = str_series.map(_extract_one)
            else:
                transformed = str_series.map(_match_one)
        except TimeoutError as err:
            raise TransformationError(
                f"Regex evaluation timed out after {REGEX_TIME_BUDGET_SECONDS}s on column '{column}'."
            ) from err
        except regex.error as err:
            raise TransformationError(f"Invalid regex replacement '{replacement}': {err}") from err
        result_col.loc[mask] = transformed

    result_df[target_col] = result_col.where(mask, None)
    return result_df
