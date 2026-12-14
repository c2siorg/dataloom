"""Limits on how much data an uploaded file may expand to.

``max_upload_size_bytes`` caps the bytes a client sends, which bounds the data
only for plain-text formats. Parquet and XLSX are compressed: a Parquet file of
a few hundred kilobytes can declare tens of millions of rows, and a small XLSX
can unzip to hundreds of megabytes of XML. Parsing either takes the memory and
CPU of the expanded data, on the single process that serves every user.

Two limits close that gap, both derived from the upload cap unless set:

* ``max_dataset_cells`` (rows x columns of the parsed frame): defaults to one
  cell per allowed upload byte. Every cell a CSV, TSV or JSON file spells out
  takes at least one byte, so no rectangular plain-text upload under the cap
  can exceed it.

  The limit counts the frame an upload becomes, not the cells it spells out.
  A JSON file is read into one rectangular frame over the union of its
  records' keys, and a short CSV row is padded to the header's width; those
  filled-in cells take no bytes of the file but take memory like any other.
  So a sparse JSON (or ragged CSV) under the byte cap can exceed the limit,
  and is refused with a 413 like a compressed file would be. This is
  intended: a 10 MB JSON of records with distinct keys would otherwise expand
  to billions of cells. Raise ``MAX_DATASET_CELLS`` to accept larger sparse
  files.
* ``max_uncompressed_upload_bytes``: for compressed formats, the size of the
  data once decompressed. Defaults to 20x the upload cap; real spreadsheets
  unzip to about 9x their size.

Parquet and XLSX are checked from their metadata, and JSON from its records'
keys, before any frame is built; every format is checked again after parsing. The checks apply to files as they
are uploaded (new project, appended file and its preview, merge analysis and
merge), not to project data already stored, so existing projects stay readable.
"""

import zipfile
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from fastapi import HTTPException

from app.config import get_settings
from app.utils import df_cache
from app.utils.file_formats import json_table_shape
from app.utils.logging import get_logger
from app.utils.pandas_helpers import read_table_safe
from app.utils.security import format_size_limit

logger = get_logger(__name__)

# Decompressed size allowed per byte of upload cap, for compressed formats.
UNCOMPRESSED_BYTES_PER_UPLOAD_BYTE = 20


class DatasetTooLarge(HTTPException):
    """413 for an uploaded file whose data exceeds the configured limits.

    A subclass so the upload handlers that turn parse failures into a 400 can
    let it through unchanged.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=413, detail=detail)


def max_dataset_cells() -> int:
    """The most cells (rows x columns) an uploaded file may parse to."""
    settings = get_settings()
    return settings.max_dataset_cells or settings.max_upload_size_bytes


def max_uncompressed_upload_bytes() -> int:
    """The most bytes a compressed upload may decompress to."""
    settings = get_settings()
    return settings.max_uncompressed_upload_bytes or (
        settings.max_upload_size_bytes * UNCOMPRESSED_BYTES_PER_UPLOAD_BYTE
    )


def _check_cells(rows: int, columns: int) -> None:
    limit = max_dataset_cells()
    cells = rows * columns
    if cells > limit:
        raise DatasetTooLarge(
            f"The uploaded file holds {rows:,} rows x {columns:,} columns ({cells:,} cells); "
            f"the limit is {limit:,} cells."
        )


def _check_uncompressed(uncompressed_bytes: int) -> None:
    limit = max_uncompressed_upload_bytes()
    if uncompressed_bytes > limit:
        raise DatasetTooLarge(
            f"The uploaded file decompresses to {format_size_limit(uncompressed_bytes)}; "
            f"the limit is {format_size_limit(limit)}."
        )


def _check_parquet(path: Path) -> None:
    try:
        metadata = pq.read_metadata(path)
    except Exception:
        # Not readable as Parquet: leave the error to the parser, which reports
        # it as an unparseable upload.
        return
    _check_cells(metadata.num_rows, metadata.num_columns)
    _check_uncompressed(sum(metadata.row_group(i).total_byte_size for i in range(metadata.num_row_groups)))


def _check_xlsx(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            # zipfile never yields more than an entry's declared size, so the
            # central directory bounds what the parser can decompress.
            uncompressed = sum(info.file_size for info in archive.infolist())
    except (zipfile.BadZipFile, OSError):
        return
    _check_uncompressed(uncompressed)


def _check_json(path: Path) -> None:
    # The reader unions every record's keys into a dense frame; refuse an
    # oversized one before it is allocated.
    shape = json_table_shape(path)
    if shape is not None:
        _check_cells(*shape)


_PRE_PARSE_CHECKS = {
    ".json": _check_json,
    ".parquet": _check_parquet,
    ".xlsx": _check_xlsx,
}


def check_uploaded_file(path: str | Path) -> None:
    """Refuse an oversized upload before its DataFrame is built.

    Parquet and XLSX are checked from their metadata, JSON from the rows and
    distinct keys its records would expand to.

    Raises:
        DatasetTooLarge: If the file declares more cells, or more decompressed
            bytes, than the limits allow.
    """
    path = Path(path)
    check = _PRE_PARSE_CHECKS.get(path.suffix.lower())
    if check is not None:
        check(path)


def enforce_dataset_limits(df: pd.DataFrame) -> None:
    """Refuse a parsed upload with more cells than the limit allows.

    Raises:
        DatasetTooLarge: If ``df`` has more cells than the limit.
    """
    _check_cells(len(df), len(df.columns))


def read_uploaded_table(path: str | Path, *, use_cache: bool = True) -> pd.DataFrame:
    """Parse an uploaded file, refusing it if its data exceeds the limits.

    Args:
        path: The uploaded file.
        use_cache: Passed to :func:`read_table_safe`.

    Raises:
        DatasetTooLarge: If the file exceeds the limits; checked before parsing
            where the format allows it, and again after.
        HTTPException: Whatever :func:`read_table_safe` raises for a file it
            cannot parse.
    """
    try:
        check_uploaded_file(path)
        df = read_table_safe(path, use_cache=use_cache)
        enforce_dataset_limits(df)
    except DatasetTooLarge as e:
        # A refused frame must not stay resident in the cache.
        df_cache.invalidate(path)
        logger.warning("Upload refused for size: file=%s, reason=%s", Path(path).name, e.detail)
        raise
    return df
