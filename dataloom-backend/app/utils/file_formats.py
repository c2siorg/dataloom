"""File-format registry for multi-format dataset I/O.

Each supported upload format is described by a :class:`FileFormat` entry that
knows how to read it into a DataFrame, write a DataFrame back out, and what
media type to serve it with. The rest of the application stays format-agnostic:
transforms operate purely on DataFrames, and project working copies use
Parquet to preserve inferred and explicitly assigned dtypes between requests.

To add a new format, register one :class:`FileFormat` below — no changes are
needed in the transform, save, or revert layers.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


@dataclass(frozen=True)
class TableWriteOptions:
    """Optional settings for writing a DataFrame to disk."""

    delimiter: str | None = None
    include_header: bool = True
    encoding: str | None = None

    def has_options(self) -> bool:
        return self.delimiter is not None or self.encoding is not None or not self.include_header


@dataclass(frozen=True)
class FileFormat:
    """Describes how to read, write, and serve a single dataset file format.

    Attributes:
        extension: The lowercased file extension including the leading dot.
        read: Callable that loads a path into a DataFrame.
        write: Callable that writes a DataFrame to a path.
        media_type: HTTP content type used when serving the file for download.
    """

    extension: str
    read: Callable[[Path], pd.DataFrame]
    write: Callable[[pd.DataFrame, Path, TableWriteOptions | None], None]
    media_type: str


# --- CSV / TSV ------------------------------------------------------------


_DELIMITER_ALIASES = {"comma": ",", "tab": "\t", "semicolon": ";", "pipe": "|"}
_ENCODINGS = {"utf-8", "latin-1", "ascii", "utf-16"}


def _resolve_delimited_options(options: TableWriteOptions | None, default_sep: str) -> dict:
    options = options or TableWriteOptions()

    sep = default_sep
    if options.delimiter is not None:
        sep = _DELIMITER_ALIASES.get(options.delimiter.lower())
        if sep is None:
            raise ValueError(f"Unsupported delimiter '{options.delimiter}'. Supported: {sorted(_DELIMITER_ALIASES)}")

    encoding = options.encoding or "utf-8"
    if encoding.lower() not in _ENCODINGS:
        raise ValueError(f"Unsupported encoding '{encoding}'. Supported: {sorted(_ENCODINGS)}")

    return {
        "sep": sep,
        "header": options.include_header,
        "index": False,
        "encoding": encoding,
    }


def _read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path)


def _write_csv(df: pd.DataFrame, path: Path, options: TableWriteOptions | None = None) -> None:
    resolved = _resolve_delimited_options(options, default_sep=",")
    encoding = resolved.pop("encoding")
    with open(path, "w", newline="", encoding=encoding) as f:
        df.to_csv(f, lineterminator="\n", **resolved)


def _read_tsv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, sep="\t")


def _write_tsv(df: pd.DataFrame, path: Path, options: TableWriteOptions | None = None) -> None:
    resolved = _resolve_delimited_options(options, default_sep="\t")
    encoding = resolved.pop("encoding")
    with open(path, "w", newline="", encoding=encoding) as f:
        df.to_csv(f, lineterminator="\n", **resolved)


# --- Spreadsheet formula injection ------------------------------------------

# Formats a spreadsheet application (Excel, Google Sheets, LibreOffice Calc)
# will evaluate formulas in. ``.xls`` is absent because it is read-only here:
# it is never written, and a native ``.xls`` download serves the uploaded file
# itself byte for byte.
SPREADSHEET_EXPORT_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx"})

_FORMULA_LEADING_CHARS = ("=", "+", "-", "@")
_PLAIN_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def _neutralize_formula_cell(value):
    """Prefix a formula-leading string cell with a single quote.

    Spreadsheet applications evaluate a cell whose text starts with ``=``,
    ``+``, ``-`` or ``@`` (optionally after whitespace) as a formula instead
    of displaying it (CWE-1236). A leading single quote is the conventional
    escape: the cell is then treated as text. Plain numbers written as text
    (``-5``, ``+3.14``) are left alone — a spreadsheet parses them as numbers,
    not formulas, and quoting them would change their displayed value.
    """
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" \t\r\n")
    if not stripped or stripped[0] not in _FORMULA_LEADING_CHARS:
        return value
    if _PLAIN_NUMBER.match(stripped):
        return value
    return "'" + value


def sanitize_formula_cells(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of ``df`` with spreadsheet-formula cells neutralised.

    Applied at export time only, to the formats in
    :data:`SPREADSHEET_EXPORT_EXTENSIONS`: the stored dataset and the grid
    keep the user's original values, while a downloaded file can no longer
    execute a cell as a formula when opened in a spreadsheet application.
    Only text cells change; numbers, dates and empty cells pass through.

    Column headers get the same treatment: a header starting with ``=``,
    ``+``, ``-`` or ``@`` is written verbatim into the header row of a CSV/TSV
    export (and stored as a live formula cell by the XLSX writer), so a
    dataset whose column is named e.g. ``=2+5`` would hand the spreadsheet a
    formula in the header row. Headers are neutralised with the same rule as
    cells; the stored dataset keeps the original names.
    """
    sanitized = df.copy()
    for col in sanitized.columns:
        series = sanitized[col]
        if series.dtype == object or isinstance(series.dtype, pd.StringDtype):
            sanitized[col] = series.map(_neutralize_formula_cell)
    sanitized.columns = [_neutralize_formula_cell(label) for label in sanitized.columns]
    return sanitized


# --- JSON (one level of nesting) ------------------------------------------


def _scalarize(value):
    """Coerce a JSON value into a cell value.

    Arrays are stored as their JSON-string representation; scalars pass through
    unchanged. Nested objects are handled by the caller, which flattens exactly
    one level and rejects anything deeper.
    """
    if isinstance(value, list):
        return json.dumps(value)
    return value


def _flatten_record(item: object) -> dict:
    """Flatten one JSON record into ``column -> cell``, one level of nesting deep.

    Raises:
        ValueError: If the record is not an object or nests more than one level.
    """
    if not isinstance(item, dict):
        raise ValueError("Each JSON record must be an object.")
    flat: dict = {}
    for key, value in item.items():
        if isinstance(value, dict):
            for subkey, subvalue in value.items():
                if isinstance(subvalue, dict):
                    raise ValueError(
                        f"Nested object too deep at '{key}.{subkey}'; only one level of nesting is supported."
                    )
                flat[f"{key}.{subkey}"] = _scalarize(subvalue)
        else:
            flat[key] = _scalarize(value)
    return flat


def json_table_shape(path: Path) -> tuple[int, int] | None:
    """The ``(rows, columns)`` a JSON file reads as, without building the frame.

    The reader unions every record's keys into one rectangular frame, so the
    column count is the number of distinct flattened keys, not the widest
    record. Returns None for a file the reader would reject, leaving that
    error to it.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return None

    columns: set[str] = set()
    for item in data:
        try:
            columns.update(_flatten_record(item))
        except ValueError:
            return None
    return len(data), len(columns)


def _read_json(path: Path) -> pd.DataFrame:
    """Read a JSON file into a DataFrame, flattening at most one level.

    Accepts either a single object or an array of objects. A nested object is
    flattened into ``parent.child`` columns; arrays become JSON strings. Nesting
    deeper than one level is rejected so the failure surfaces at upload time.

    Raises:
        ValueError: If the JSON is not object-shaped or nests more than one level.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("JSON must be an object or an array of objects.")

    records = [_flatten_record(item) for item in data]

    df = pd.DataFrame(records)
    if df.columns.empty:
        raise ValueError("JSON file contains no columns or records.")
    return df


def _write_json(df: pd.DataFrame, path: Path, *_ignored) -> None:
    df.to_json(path, orient="records", indent=2, date_format="iso")


# --- Excel ----------------------------------------------------------------


def _normalize_excel_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize non-string Excel column labels into distinct strings.

    Unlike CSV/TSV/JSON/Parquet readers, ``pd.read_excel`` preserves native cell
    types (such as ints, floats, booleans, and datetimes) in ``df.columns``.
    Downstream schemas, profiling, and chart builders require string column
    names, so convert non-string labels while keeping existing string names
    intact and disambiguating collisions (e.g. ``2024`` alongside ``"2024"``).
    """
    if all(isinstance(col, str) for col in df.columns):
        return df

    used = {col for col in df.columns if isinstance(col, str)}
    normalized: list[str] = []
    for col in df.columns:
        if isinstance(col, str):
            normalized.append(col)
            continue
        base = "Unnamed" if (pd.api.types.is_scalar(col) and pd.isna(col)) else str(col)
        candidate = base
        suffix = 1
        while candidate in used:
            candidate = f"{base}.{suffix}"
            suffix += 1
        used.add(candidate)
        normalized.append(candidate)

    result = df.copy(deep=False)
    result.columns = normalized
    return result


def _read_xls(path: Path) -> pd.DataFrame:
    # xlrd is the only supported pandas engine for legacy binary workbooks.
    return _normalize_excel_columns(pd.read_excel(path, engine="xlrd"))


def _write_xls(df: pd.DataFrame, path: Path, *_ignored) -> None:
    raise ValueError("Legacy .xls files are read-only; export as .xlsx instead.")


def _read_xlsx(path: Path) -> pd.DataFrame:
    # Default to the first sheet; multi-sheet selection can be added later.
    return _normalize_excel_columns(pd.read_excel(path))


def _write_xlsx(df: pd.DataFrame, path: Path, *_ignored) -> None:
    tz_cols = [col for col in df.columns if isinstance(df[col].dtype, pd.DatetimeTZDtype)]
    if tz_cols:
        export_df = df.copy()
        for col in tz_cols:
            export_df[col] = export_df[col].dt.tz_localize(None)
        export_df.to_excel(path, index=False)
    else:
        df.to_excel(path, index=False)


# --- Parquet --------------------------------------------------------------


_MIXED_COLUMN_METADATA_KEY = b"dataloom.mixed_columns"
_MIXED_VALUE_PREFIX = "__dataloom_mixed_v1__:"


def _encode_mixed_value(value) -> str | None:
    """Encode a scalar with its type so a mixed object column can round-trip."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, pd.Timedelta):
        kind, encoded = "timedelta", int(value.value)
    elif isinstance(value, pd.Timestamp):
        kind, encoded = "timestamp", value.isoformat(timespec="nanoseconds")
    elif isinstance(value, bool):
        kind, encoded = "bool", value
    elif isinstance(value, int):
        kind, encoded = "int", value
    elif isinstance(value, float):
        kind, encoded = "float", value
    elif isinstance(value, str):
        kind, encoded = "str", value
    elif isinstance(value, datetime):
        kind, encoded = "datetime", value.isoformat()
    elif isinstance(value, date):
        kind, encoded = "date", value.isoformat()
    elif isinstance(value, Decimal):
        kind, encoded = "decimal", str(value)
    else:
        kind, encoded = "str", str(value)
    return _MIXED_VALUE_PREFIX + json.dumps({"type": kind, "value": encoded})


def _decode_mixed_value(value):
    """Decode a tagged mixed-column value written by :func:`_write_parquet`."""
    if not isinstance(value, str) or not value.startswith(_MIXED_VALUE_PREFIX):
        return value
    encoded = json.loads(value[len(_MIXED_VALUE_PREFIX) :])
    kind, raw = encoded["type"], encoded["value"]
    if kind == "timedelta":
        return pd.to_timedelta(int(raw), unit="ns")
    if kind == "timestamp":
        return pd.Timestamp(raw)
    if kind == "bool":
        return bool(raw)
    if kind == "int":
        return int(raw)
    if kind == "float":
        return float(raw)
    if kind == "datetime":
        return datetime.fromisoformat(raw)
    if kind == "date":
        return date.fromisoformat(raw)
    if kind == "decimal":
        return Decimal(raw)
    return raw


def _read_parquet(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
    metadata = pq.read_schema(path).metadata or {}
    mixed_columns = json.loads(metadata.get(_MIXED_COLUMN_METADATA_KEY, b"[]"))
    for column in mixed_columns:
        if column in df.columns:
            df[column] = df[column].map(_decode_mixed_value).astype(object)
    return df


def _write_parquet(df: pd.DataFrame, path: Path, *_ignored) -> None:
    try:
        df.to_parquet(path, index=False)
    except (ValueError, TypeError):
        # pyarrow rejects mixed-type object columns (e.g. a column holding both
        # ints and strings after cell edits). Stringify only columns pyarrow
        # cannot represent, preserving nulls and dtypes in unrelated columns.
        coerced = df.copy()
        coerced_columns = []
        for column in df.select_dtypes(include="object").columns:
            try:
                pa.array(df[column], from_pandas=True)
            except (pa.ArrowException, TypeError, ValueError):
                coerced[column] = df[column].map(_encode_mixed_value).astype("string")
                coerced_columns.append(column)
        if not coerced_columns:
            raise
        table = pa.Table.from_pandas(coerced, preserve_index=False)
        metadata = dict(table.schema.metadata or {})
        metadata[_MIXED_COLUMN_METADATA_KEY] = json.dumps(coerced_columns).encode()
        pq.write_table(table.replace_schema_metadata(metadata), path)


def write_plain_parquet(df: pd.DataFrame, path: Path) -> None:
    """Write a public Parquet export without internal mixed-value tags."""
    plain = df.copy()
    for column in plain.select_dtypes(include="object").columns:
        try:
            pa.array(plain[column], from_pandas=True)
        except (pa.ArrowException, TypeError, ValueError):
            series = plain[column]
            plain[column] = series.astype(str).where(series.notna(), None).astype(object)
    plain.to_parquet(path, index=False)


_FORMATS: dict[str, FileFormat] = {
    fmt.extension: fmt
    for fmt in [
        FileFormat(".csv", _read_csv, _write_csv, "text/csv"),
        FileFormat(".tsv", _read_tsv, _write_tsv, "text/tab-separated-values"),
        FileFormat(".json", _read_json, _write_json, "application/json"),
        FileFormat(".xls", _read_xls, _write_xls, "application/vnd.ms-excel"),
        FileFormat(
            ".xlsx",
            _read_xlsx,
            _write_xlsx,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        FileFormat(".parquet", _read_parquet, _write_parquet, "application/vnd.apache.parquet"),
    ]
}


def supported_extensions() -> list[str]:
    """Return the list of supported file extensions (with leading dots)."""
    return list(_FORMATS.keys())


def get_format_for_extension(ext: str) -> FileFormat:
    """Look up the :class:`FileFormat` for a bare extension (e.g. ``csv`` or ``.csv``).

    Args:
        ext: An extension, with or without the leading dot.

    Returns:
        The matching FileFormat.

    Raises:
        ValueError: If the extension is not supported.
    """
    ext = ext.lower()
    if not ext.startswith("."):
        ext = f".{ext}"
    fmt = _FORMATS.get(ext)
    if fmt is None:
        raise ValueError(f"Unsupported file format '{ext}'. Supported: {supported_extensions()}")
    return fmt


def get_format(path) -> FileFormat:
    """Look up the :class:`FileFormat` for a path by its extension.

    Args:
        path: A filesystem path or string whose suffix identifies the format.

    Returns:
        The matching FileFormat.

    Raises:
        ValueError: If the extension is not supported.
    """
    return get_format_for_extension(Path(path).suffix)
