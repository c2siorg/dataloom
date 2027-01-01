"""Pandas utility functions for safe multi-format I/O and response building."""

import json
import math
import os
import re
import secrets
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi import HTTPException

from app.config import get_settings
from app.utils import df_cache
from app.utils.file_formats import TableWriteOptions, get_format
from app.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class DatasetFileStats:
    """Size and shape of a dataset file; ``None`` for anything that could not be read."""

    file_size_bytes: int | None = None
    row_count: int | None = None
    column_count: int | None = None


def _to_jsonable(value: Any) -> Any:
    """Recursively convert a nested value into JSON-serialisable scalars."""
    if isinstance(value, dict):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, set):
        return [_to_jsonable(item) for item in sorted(value, key=repr)]
    # pyarrow reads Parquet list columns back as numpy arrays, which are
    # unhashable and not JSON-serialisable as-is.
    if isinstance(value, np.ndarray):
        return _to_jsonable(value.tolist())
    return value


def _scalarize_unhashable_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Store nested cell values as JSON strings, mirroring the JSON reader.

    Parquet is the one supported upload format that can carry nested values
    into a DataFrame: list columns arrive as numpy arrays and struct columns
    as dicts. Both are unhashable, so every downstream aggregation over the
    column (``value_counts`` in profiling, ``duplicated`` in quality checks,
    ``groupby`` in bar charts) raises a raw ``TypeError``. A tabular tool has
    no cell editor for nested values, so — exactly as the JSON reader already
    does for arrays — the nested value becomes its JSON-string representation
    and every other cell in the column is left untouched.
    """
    nested_columns = [
        column
        for column in df.columns
        if (pd.api.types.is_object_dtype(df[column].dtype) or isinstance(df[column].dtype, pd.StringDtype))
        if any(isinstance(v, (list, dict, tuple, set, np.ndarray)) for v in df[column])
    ]
    if not nested_columns:
        return df
    df = df.copy()
    for column in nested_columns:
        df[column] = [
            json.dumps(_to_jsonable(v), default=str, ensure_ascii=False)
            if isinstance(v, (list, dict, tuple, set, np.ndarray))
            else v
            for v in df[column]
        ]
    return df


def _bytes_to_text(values: list[Any]) -> list[Any]:
    """Convert one column's ``bytes`` cells to text, leaving other cells as-is.

    A column whose bytes are all valid UTF-8 is text stored in a binary
    column, so it decodes. Anything else (hashes, UUIDs, images) becomes its
    Python bytes literal, e.g. ``b'\\xff\\x00'``: readable, lossless, and
    what the nested-value pass above and the CSV writer already produce for
    ``bytes``.
    """
    try:
        return [v.decode("utf-8") if isinstance(v, bytes) else v for v in values]
    except UnicodeDecodeError:
        return [repr(v) if isinstance(v, bytes) else v for v in values]


def _stringify_bytes_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Store ``bytes`` cell values as text.

    Parquet binary columns (``binary``, ``large_binary``, ``fixed_size_binary``)
    arrive as Python ``bytes``. A tabular tool has no cell editor for raw
    bytes, and they break the same consumers nested values do: the response
    encoder decodes them as UTF-8 and raises on anything else, and the ``.str``
    accessor used by profiling and quality checks refuses them. Null cells
    stay null.
    """
    bytes_columns = [
        column
        for column in df.select_dtypes(include=["object"]).columns
        if any(isinstance(v, bytes) for v in df[column])
    ]
    if not bytes_columns:
        return df
    df = df.copy()
    for column in bytes_columns:
        df[column] = _bytes_to_text(df[column].tolist())
    return df


def _read_and_infer(path: Path) -> pd.DataFrame:
    """Parse a dataset file and infer datetime columns where its format needs it.

    Split out of :func:`read_table_safe` so it can be handed to the DataFrame
    cache as a plain ``path -> DataFrame`` loader.
    """
    fmt = get_format(path)
    df = fmt.read(path)
    # Only Parquet can carry nested cells into a DataFrame: CSV/TSV/Excel
    # cells are always scalars and the JSON reader already scalarises
    # arrays, so scanning every object column of every read for nested
    # values would roughly double the cost of a plain CSV read (the
    # data-path benchmarks regressed ~91% on ``test_read_csv_uncached``
    # when this ran unconditionally).
    if fmt.extension == ".parquet":
        return _stringify_bytes_columns(_scalarize_unhashable_columns(df))
    return _infer_datetime_columns(df)


def read_table_safe(path: Path, *, use_cache: bool = True) -> pd.DataFrame:
    """Read a dataset file safely, dispatching on its format, with error handling.

    The format is resolved from the file extension via the format registry, so
    CSV/TSV/JSON/XLS/XLSX/Parquet all flow through this single helper.

    Datetime-like strings are inferred on formats that do not store dtypes.
    Parquet schemas are trusted so intentional date-like strings and explicit
    casts survive subsequent reads.

    Args:
        path: Path to the dataset file.
        use_cache: Whether a cache hit may satisfy this read. Callers reading a
            throwaway file (e.g. a temp upload) should pass ``False``, since
            caching it would only cost memory for an entry no one will look up
            again.

    Returns:
        DataFrame with the file contents.

    Raises:
        HTTPException: 404 if the file is missing, 400 if the contents are
            invalid for the format, 500 otherwise.
    """
    try:
        if use_cache and get_settings().df_cache_enabled:
            return df_cache.get_df_cache().get_or_load(path, _read_and_infer)
        return _read_and_infer(path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {path}") from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading file: {str(e)}") from e


def dataset_file_stats(path: Path) -> DatasetFileStats:
    """Return the size and shape of a dataset file without raising.

    The file is read through :func:`read_table_safe`, so it shares the
    DataFrame cache with the data endpoints and an unchanged file is not
    re-parsed on every call. A missing or unreadable file yields ``None``
    fields instead of an error, so a summary payload such as the project cards
    can degrade one entry rather than fail the whole response.

    Args:
        path: Path to the dataset file.

    Returns:
        DatasetFileStats with whatever could be determined.
    """
    try:
        file_size_bytes = path.stat().st_size
    except OSError:
        return DatasetFileStats()
    try:
        df = read_table_safe(path)
    except HTTPException as e:
        logger.warning("Could not read dataset stats for %s: %s", path, e.detail)
        return DatasetFileStats(file_size_bytes=file_size_bytes)
    return DatasetFileStats(file_size_bytes=file_size_bytes, row_count=len(df), column_count=len(df.columns))


def save_table_safe(
    df: pd.DataFrame,
    path: Path | str,
    options: TableWriteOptions | None = None,
) -> None:
    """Save a DataFrame atomically, dispatching on the destination file's format.

    The DataFrame is first serialized to a temporary file in the destination
    directory. The existing working copy is replaced only after serialization
    succeeds and the temporary file has been flushed to disk.

    A failed write therefore leaves the previous working copy untouched.

    Args:
        df: DataFrame to save.
        path: Destination file path; its extension selects the writer.
        options: Optional settings for formats that support configurable writes.

    Raises:
        HTTPException: If the file cannot be saved.
    """
    path = Path(path)
    temp_path: Path | None = None

    try:
        fd, temp_path = _create_temp_file(path)
        os.close(fd)

        get_format(path).write(df, temp_path, options)

        if path.exists():
            shutil.copymode(path, temp_path)

        with temp_path.open("r+b") as temp_file:
            os.fsync(temp_file.fileno())

        os.replace(temp_path, path)
        temp_path = None

        df_cache.invalidate(path)

    except (ValueError, UnicodeEncodeError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error saving file: {str(e)}") from e
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Could not remove temporary dataset file: %s", temp_path)


def _create_temp_file(path: Path) -> tuple[int, Path]:
    """Create an exclusive sibling temporary file with normal file permissions."""
    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
    for _ in range(100):
        temp_path = path.with_name(f".{path.name}.{secrets.token_hex(8)}{path.suffix}")
        try:
            return os.open(temp_path, flags, 0o666), temp_path
        except FileExistsError:
            continue
    raise FileExistsError(f"Could not create a temporary file for {path}")


def map_dtype(dtype) -> str:
    """Map a pandas dtype to a short label string."""
    kind = dtype.kind

    if kind in ("i", "u"):
        return "int"
    if kind == "f":
        return "float"
    if kind == "b":
        return "bool"
    if kind == "M":
        return "datetime"
    if kind in ("O", "U", "S"):
        return "str"

    return "unknown"


_TIME_SUFFIX = (
    r"(?:[ T]\d{1,2}:\d{2}"
    r"(?::\d{2}(?:\.\d{1,6})?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?"
    r")?"
)

_DATE_LIKE_PATTERNS = (
    # YYYY-MM-DD, YYYY/MM/DD, YYYY.MM.DD, optionally with a time.
    re.compile(rf"\d{{4}}([./-])\d{{1,2}}\1\d{{1,2}}{_TIME_SUFFIX}"),
    # DD-MM-YYYY, MM-DD-YYYY and equivalent slash/dot formats.
    re.compile(rf"\d{{1,2}}([./-])\d{{1,2}}\1\d{{4}}{_TIME_SUFFIX}"),
    # January 10, 2024 / Jan 10 2024.
    re.compile(
        rf"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|"
        rf"may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|"
        rf"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        rf"\s+\d{{1,2}},?\s+\d{{4}}{_TIME_SUFFIX}",
        re.IGNORECASE,
    ),
    # 10 January 2024 / 10 Jan 2024.
    re.compile(
        rf"\d{{1,2}}\s+"
        rf"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|"
        rf"may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|"
        rf"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        rf"\s+\d{{4}}{_TIME_SUFFIX}",
        re.IGNORECASE,
    ),
)

_AMBIGUOUS_NUMERIC_DATE = re.compile(r"(\d{1,2})([./-])(\d{1,2})\2\d{4}")

# Index in _DATE_LIKE_PATTERNS of the DD-MM-YYYY / MM-DD-YYYY pattern. Every
# value _AMBIGUOUS_NUMERIC_DATE matches also matches this pattern and no other,
# so only values that matched it can tell day-first from month-first.
_NUMERIC_DAY_MONTH_PATTERN = 1

# Minimum share of a column's non-null values that must look like dates, and
# must then parse, before the column is converted.
_MIN_DATETIME_RATE = 0.8

# Sampled pre-gate: columns longer than the sample size are screened on a
# fixed-seed random sample before the full-column scan runs. The seed keeps
# inference reproducible — the same file must always yield the same dtypes.
_DATETIME_SAMPLE_SIZE = 1000
_DATETIME_SAMPLE_SEED = 20260919

# The sample rejects well below _MIN_DATETIME_RATE so sampling error can never
# rule out a column the full check would have converted: the standard error of
# a 1,000-value sample at 80% is about 1.3 percentage points.
_DATETIME_GATE_RATE = 0.5

# A 1,000-value sample with more distinct values than this comes from a column
# where most values appear about once, so checking distinct values would not
# save work. A column whose values each appear twice already samples about 997.
_MOSTLY_UNIQUE_SAMPLE_DISTINCT = 990


def _infer_dayfirst(values: pd.Series) -> bool | None:
    """Infer day-first vs month-first convention from unambiguous rows.

    Returns True/False when rows with one component > 12 disambiguate the
    column's convention. Returns None when the column has evidence for
    both conventions (genuinely inconsistent), so the caller can skip
    inference rather than silently corrupt half the rows.
    """
    day_first = month_first = False
    for value in values:
        match = _AMBIGUOUS_NUMERIC_DATE.fullmatch(value.strip())
        if not match:
            continue
        first, second = int(match.group(1)), int(match.group(3))
        if first > 12 >= second:
            day_first = True
        elif second > 12 >= first:
            month_first = True
    if day_first and month_first:
        return None
    return day_first


def _date_like_pattern(value: str) -> int:
    """Return the index of the first date pattern a string matches, or -1.

    Bare years, numeric identifiers, short codes, and partial dates match no
    pattern even when pandas could parse them.

    Args:
        value: String value to inspect.

    Returns:
        Index into ``_DATE_LIKE_PATTERNS``, or -1 if the value does not
        resemble a complete date or datetime.
    """
    normalized = value.strip()

    if normalized:
        for index, pattern in enumerate(_DATE_LIKE_PATTERNS):
            if pattern.fullmatch(normalized):
                return index

    return -1


def _looks_like_datetime(value: str) -> bool:
    """Return whether a string has the structure of a complete date.

    Bare years, numeric identifiers, short codes, and partial dates are
    intentionally rejected even when pandas could parse them.

    Args:
        value: String value to inspect.

    Returns:
        True if the value resembles a complete date or datetime.
    """
    return _date_like_pattern(value) >= 0


def _is_year_first_date(value) -> bool:
    """Return whether a value is a year-first date such as ``2024-02-03``.

    pandas applies ``dayfirst`` to these as well and reads ``2024-02-03`` as
    2 March, but a date that starts with the year is always year-month-day.
    """
    return isinstance(value, str) and _DATE_LIKE_PATTERNS[0].fullmatch(value.strip()) is not None


def _to_datetime_mixed(values: pd.Series, dayfirst: bool, **kwargs) -> pd.Series:
    """Parse mixed-format date strings under one day/month convention.

    ``dayfirst`` only decides between DD/MM and MM/DD. Year-first values are
    parsed year-month-day even in a day-first column.

    Args:
        values: Stripped date strings.
        dayfirst: Whether numeric DD/MM vs MM/DD dates are day-first.
        **kwargs: Passed on to ``pd.to_datetime`` (e.g. ``utc=True``).

    Returns:
        The parsed Series, with unparseable values as NaT.

    Raises:
        ValueError: As ``pd.to_datetime``, e.g. for mixed UTC offsets without
        ``utc=True``.
    """
    converted = pd.to_datetime(values, format="mixed", dayfirst=dayfirst, errors="coerce", **kwargs)

    if dayfirst:
        year_first = values.map(_is_year_first_date).astype(bool)
        if year_first.any():
            converted.loc[year_first] = pd.to_datetime(
                values[year_first], format="mixed", dayfirst=False, errors="coerce", **kwargs
            )

    return converted


def parse_datetime_column(series: pd.Series) -> pd.Series:
    """Parse a string column to datetime under a single inferred convention.

    Columns that are already ``datetime64`` (e.g. auto-inferred at read time by
    ``_infer_datetime_columns``) are returned as-is.  For string columns, the
    same guards ``_infer_datetime_columns`` uses are applied: mixed-type columns
    are refused, values are stripped before inference, and a column with evidence
    for both DD/MM and MM/DD is refused rather than silently parsed month-first.

    When mixed UTC offsets prevent a single ``pd.to_datetime`` call from
    succeeding, each value is parsed individually so every timestamp retains its
    local date instead of being silently shifted to UTC.

    Args:
        series: Source Series of date strings or Timestamps.

    Returns:
        The parsed datetime Series, with unparseable rows as NaT.

    Raises:
        ValueError: If the column mixes strings with other types, or mixes
        day-first and month-first conventions.
    """
    # Already-datetime columns (common after _infer_datetime_columns at read
    # time) need no further parsing.
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return series

    non_null = series.dropna()

    if not non_null.map(lambda value: isinstance(value, str)).all():
        raise ValueError("Column mixes strings with non-string values")

    # .map over .str.strip() so an all-null column (float64 dtype, no .str
    # accessor) does not raise; the check above guarantees every value is a str.
    dayfirst = _infer_dayfirst(non_null.map(str.strip))

    if dayfirst is None:
        raise ValueError("Column mixes day-first and month-first date conventions")

    normalized = series.map(lambda value: value.strip() if isinstance(value, str) else value)

    try:
        return _to_datetime_mixed(normalized, dayfirst)
    except ValueError:
        # Mixed UTC offsets ('Z' alongside '+02:00' rows) make pandas raise
        # instead of honoring errors="coerce".  Parse each value individually
        # and strip the timezone so the local calendar date is preserved —
        # normalizing to UTC would silently shift dates near midnight.
        def _parse_single(value):
            if not isinstance(value, str) or not value.strip():
                return pd.NaT
            try:
                ts = pd.to_datetime(value.strip(), dayfirst=dayfirst and not _is_year_first_date(value))
                return ts.tz_localize(None) if ts.tzinfo is not None else ts
            except (ValueError, TypeError):
                return pd.NaT

        return normalized.map(_parse_single)


def _sample_rules_out_datetime(non_null: pd.Series) -> bool:
    """Pre-screen a large column on a sample of its values.

    True means the full check would also reject; False means nothing.

    The gate is one-sided by design: it can only let ``_infer_datetime_columns``
    skip a column early, never convert one. Conversion stays entirely with the
    full-column rules.

    Note that this gate is statistical, not a proof (unlike exact row counts):
    a sample might technically under-represent valid dates in a highly skewed column.

    Columns at or below the sample size return False — sampling them would
    just do the same work twice.

    Args:
        non_null: The column's non-null values.

    Returns:
        True if the sample alone proves the column cannot be converted.
    """
    if len(non_null) <= _DATETIME_SAMPLE_SIZE:
        return False

    sample = non_null.sample(_DATETIME_SAMPLE_SIZE, random_state=_DATETIME_SAMPLE_SEED)

    # A non-string anywhere in the sample is a non-string in the column, which
    # the full path's mixed-type guard refuses outright.
    if not sample.map(lambda value: isinstance(value, str)).all():
        return True

    normalized_sample = sample.map(str.strip)

    if normalized_sample.map(_looks_like_datetime).mean() < _DATETIME_GATE_RATE:
        return True

    # Both DD/MM and MM/DD evidence in the sample means both are in the column,
    # so the full path's _infer_dayfirst would return None and skip it too.
    return _infer_dayfirst(normalized_sample) is None


def sample_rules_out_rate(
    values: pd.Series,
    predicate: Callable[[pd.Series], pd.Series],
    *,
    gate_rate: float = _DATETIME_GATE_RATE,
) -> bool:
    """Pre-screen an expensive full-column rate check on a fixed-seed sample.

    True means the predicate held for less than ``gate_rate`` of the sample,
    which rules out an 80% rule on the full column (see
    ``_DATETIME_GATE_RATE``), so the caller may skip the full check. False
    means nothing, and columns at or below the sample size always return
    False. Like ``_sample_rules_out_datetime``, the gate only ever skips work;
    every number the caller reports is still computed on the full column.

    Args:
        values: The values the full check would run on.
        predicate: Vectorized check mapping a Series to a boolean Series; it
            must be the same check the full-column path runs.
        gate_rate: Sample rate below which the column is ruled out.

    Returns:
        True if the sample rules out the full-column rate.
    """
    if len(values) <= _DATETIME_SAMPLE_SIZE:
        return False
    sample = values.sample(_DATETIME_SAMPLE_SIZE, random_state=_DATETIME_SAMPLE_SEED)
    return bool(predicate(sample).mean() < gate_rate)


def sample_exceeds_distinct(series: pd.Series, limit: int) -> bool:
    """Return True when a fixed-seed sample has more than ``limit`` distinct non-null values.

    A sample's distinct values are a subset of the column's, so True proves
    the full column exceeds ``limit`` as well. False means nothing, and
    columns at or below the sample size always return False.

    Args:
        series: The column to check.
        limit: The distinct-value count to test against.

    Returns:
        True if the full column certainly has more than ``limit`` distinct values.
    """
    if len(series) <= _DATETIME_SAMPLE_SIZE:
        return False
    sample = series.sample(_DATETIME_SAMPLE_SIZE, random_state=_DATETIME_SAMPLE_SEED)
    return bool(sample.nunique(dropna=True) > limit)


def _infer_datetime_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Infer datetime columns from string/object columns.

    A column is converted only when at least 80% of its non-null string values
    resemble complete dates and can be parsed successfully. Bare years,
    numeric identifiers, short codes, partial dates, mixed date conventions,
    and mixed-type object columns are not inferred as datetime values.

    Numeric day/month dates use one convention for the entire column instead
    of allowing pandas to infer each row independently. Columns containing
    mixed UTC offsets are normalized to UTC when pandas cannot represent them
    directly using a single timezone-aware dtype.

    Columns longer than the sample size are pre-screened on a fixed-seed random
    sample that can only rule a column out; the full-column rules below remain
    the only way a column is converted, so results are unchanged.

    Args:
        df: Source DataFrame.

    Returns:
        A copied DataFrame with eligible columns converted to datetime dtype.
    """
    df = df.copy()

    string_columns = df.select_dtypes(include=["object", "string"]).columns

    for col in string_columns:
        non_null = df[col].dropna()

        if non_null.empty:
            continue

        if _sample_rules_out_datetime(non_null):
            continue

        if pd.api.types.is_object_dtype(non_null.dtype):
            string_values = non_null[non_null.map(lambda value: isinstance(value, str))]
        else:
            # A string dtype holds only strings once nulls are dropped.
            string_values = non_null

        if string_values.empty:
            continue

        # Do not infer mixed-type object columns. Parsing the entire column could
        # reinterpret non-string numbers as nanosecond timestamps.
        if len(string_values) != len(non_null):
            continue

        normalized_values = string_values.str.strip()

        # Date columns repeat values heavily (many rows per day), so check each
        # distinct value once and weight by its count. Both checks depend only
        # on the values, so the results are identical to checking every row.
        # A mostly-unique column gains nothing from this and pays for building
        # the distinct values, so it keeps the per-row path; a sample spots
        # most such columns before value_counts runs on the whole column.
        mostly_unique = sample_exceeds_distinct(normalized_values, _MOSTLY_UNIQUE_SAMPLE_DISTINCT)
        counts = None if mostly_unique else normalized_values.value_counts(sort=False)
        if counts is not None and len(counts) * 2 <= len(normalized_values):
            candidates = counts.index.to_series()
            matched_pattern = candidates.map(_date_like_pattern).to_numpy()
            date_like_rate = counts.to_numpy()[matched_pattern >= 0].sum() / len(normalized_values)
        else:
            candidates = normalized_values
            matched_pattern = candidates.map(_date_like_pattern).to_numpy()
            date_like_rate = (matched_pattern >= 0).mean()

        if date_like_rate < _MIN_DATETIME_RATE:
            continue

        # Only values in DD-MM-YYYY shape can show the convention, so an ISO
        # column skips the scan. The result is the same as scanning every value.
        dayfirst = _infer_dayfirst(candidates[matched_pattern == _NUMERIC_DAY_MONTH_PATTERN])

        if dayfirst is None:
            # Mixes DD/MM and MM/DD conventions across rows — too ambiguous
            # to guess safely, leave as text.
            continue

        normalized_column = df[col].map(lambda value: value.strip() if isinstance(value, str) else value)

        try:
            converted = _to_datetime_mixed(normalized_column, dayfirst)
        except ValueError:
            # Mixed UTC offsets ('Z' alongside '+02:00' rows) make pandas
            # raise instead of honoring errors="coerce". Normalize to UTC
            # so the column still parses instead of taking the whole read
            # path down (read_table_safe has no other error boundary here).
            try:
                converted = _to_datetime_mixed(normalized_column, dayfirst, utc=True)
            except ValueError:
                # Datetime inference is best effort. A column that still cannot
                # be parsed must remain unchanged rather than making the entire
                # dataset unreadable.
                continue

        # Use all non-null source values as the denominator so the boundary
        # reflects the complete column rather than only the date-shaped subset.
        parse_success_rate = converted[df[col].notna()].notna().mean()

        if parse_success_rate >= _MIN_DATETIME_RATE:
            df[col] = converted

    return df


def _format_datetime_columns_for_response(df: pd.DataFrame) -> pd.DataFrame:
    """Format datetime columns for display without changing reported dtypes.

    Date-only columns are returned as ``YYYY-MM-DD``. Columns containing at
    least one meaningful time component are returned as
    ``YYYY-MM-DD HH:MM:SS``.

    Args:
        df: Source DataFrame containing inferred datetime columns.

    Returns:
        A copied DataFrame with datetime columns converted to display strings.
    """
    formatted_df = df.copy()

    datetime_columns = formatted_df.select_dtypes(include=["datetime64[ns]", "datetimetz"]).columns

    for col in datetime_columns:
        series = formatted_df[col]

        non_null = series.dropna()
        if non_null.empty:
            continue

        has_time = (
            non_null.dt.hour.ne(0) | non_null.dt.minute.ne(0) | non_null.dt.second.ne(0) | non_null.dt.microsecond.ne(0)
        ).any()

        if has_time:
            formatted_df[col] = series.dt.strftime("%Y-%m-%d %H:%M:%S")
        else:
            formatted_df[col] = series.dt.strftime("%Y-%m-%d")

    return formatted_df


def dataframe_to_response(df: pd.DataFrame) -> dict[str, Any]:
    """Convert a DataFrame to an API response dict.

    Datetime dtypes are captured before formatting values for display, so the
    response reports ``datetime`` while date-only values do not unnecessarily
    include ``T00:00:00``.

    Args:
        df: Source DataFrame.

    Returns:
        Dict with columns, rows, row_count, and dtypes.
    """
    dtypes = {col: map_dtype(dtype) for col, dtype in df.dtypes.items()}
    columns = df.columns.tolist()

    display_df = _format_datetime_columns_for_response(df)

    # Preserve null semantics: real empty strings stay "", while missing and
    # non-finite values serialize to null.
    normalized_df = display_df.astype(object)
    normalized_df = normalized_df.where(pd.notna(normalized_df), None)
    normalized_df = normalized_df.replace(
        [float("inf"), float("-inf")],
        None,
    )

    rows = normalized_df.values.tolist()

    return {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "dtypes": dtypes,
    }


def paginate_dataframe(df: pd.DataFrame, page: int, page_size: int) -> tuple[pd.DataFrame, dict[str, int]]:
    """Paginate a DataFrame and return the slice alongside pagination metadata.

    Inputs are normalized defensively rather than trusted. Every current call
    site validates them through FastAPI (``ge=1, le=100``), but this is a shared
    public helper called directly by tests and potentially by future callers
    that do not come through a validated query param, so out-of-range values
    must not raise:

    - ``page`` below 1 is treated as 1; above the last page it clamps down to
      the last page (as it already did).
    - ``page_size`` below 1 is treated as 1, so a zero cannot divide by zero.

    Values inside the valid range are returned unchanged.

    Args:
        df: The DataFrame to paginate.
        page: The requested 1-indexed page number.
        page_size: The number of rows per page.

    Returns:
        A tuple of (sliced_df, pagination_dict) where pagination_dict contains
        total_rows, total_pages, page, and page_size. The reported ``page`` and
        ``page_size`` are the normalized values actually used for the slice.
    """
    effective_page_size = max(1, page_size)
    requested_page = max(1, page)

    total_rows = len(df)
    total_pages = max(1, math.ceil(total_rows / effective_page_size))
    effective_page = min(requested_page, total_pages)

    start = (effective_page - 1) * effective_page_size
    end = start + effective_page_size
    sliced_df = df.iloc[start:end]

    pagination = {
        "total_rows": total_rows,
        "total_pages": total_pages,
        "page": effective_page,
        "page_size": effective_page_size,
    }

    return sliced_df, pagination
