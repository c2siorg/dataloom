"""Cleaning transforms: fill empty cells, casts, whitespace, text case, dates and string replace."""

import math
import re
from collections.abc import Callable
from datetime import date, datetime

import pandas as pd

from app.schemas import FillStrategy, TextTransformCase
from app.services.transformation_service.common import (
    TransformationError,
    _cast_to_bool,
    _has_stripped_column,
    _is_nullable_integer_dtype,
    _parse_bool,
    _resolve_column,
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
    df[column] = df[column].astype(str).str.replace(find_value, replace_value, regex=False)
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
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_modes = {m.value for m in TextTransformCase}
    mode_str = str(mode).lower().strip()
    if mode_str not in valid_modes:
        raise TransformationError(f"Unknown text transform mode: '{mode}'. Supported modes: {sorted(valid_modes)}")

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
    if (
        pd.api.types.is_bool_dtype(series)
        or (pd.api.types.is_numeric_dtype(series) and not series.isna().all())
        or pd.api.types.is_datetime64_any_dtype(series)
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


_NESTED_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*?{]")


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
            replacement template is invalid, action is unsupported, or output_column collides.
    """
    column = _resolve_column(df, column)
    action_str = str(action).lower().strip()
    if action_str not in {"replace", "extract", "match"}:
        raise TransformationError(
            f"Unknown regex action: '{action}'. Supported actions: ['extract', 'match', 'replace']"
        )

    if not pattern:
        raise TransformationError("pattern must not be empty.")
    if _NESTED_QUANTIFIER_RE.search(pattern):
        raise TransformationError("Nested quantifiers in regex pattern are disallowed to prevent backtracking.")

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern, flags=flags)
    except re.error as err:
        raise TransformationError(f"Invalid regular expression '{pattern}': {err}") from err

    if action_str == "replace":
        try:
            compiled.sub(replacement, "")
        except re.error as err:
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
        default_col = f"{column}_{action_str}"
        if _has_stripped_column(df, default_col):
            raise TransformationError(
                f"Output column '{default_col}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = default_col

    series = df[column]
    non_null = series.dropna()
    if non_null.empty:
        result_df = df.copy()
        if target_col != column:
            result_df[target_col] = pd.Series(None, index=df.index, dtype=object)
        return result_df

    if (
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_numeric_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
    ):
        raise TransformationError(
            f"Column '{column}' is not a text column. Regex transformations require string or object data."
        )

    def _extract_one(text: str) -> str | None:
        m = compiled.search(text)
        if m is None:
            return None
        return m.group(1) if m.lastindex else m.group(0)

    result_df = df.copy()
    mask = series.notna()
    result_col = pd.Series(index=series.index, dtype=object)

    if mask.any():
        str_series = series.loc[mask].astype(str)
        if action_str == "replace":
            transformed = str_series.map(lambda s: compiled.sub(replacement, s))
        elif action_str == "extract":
            transformed = str_series.map(_extract_one)
        else:
            transformed = str_series.map(lambda s: compiled.search(s) is not None)
        result_col.loc[mask] = transformed

    result_df[target_col] = result_col.where(mask, None)
    return result_df
