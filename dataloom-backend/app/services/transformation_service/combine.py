"""Transforms that bring in another file: append and merge."""

from pathlib import Path

import pandas as pd

from app.schemas import MAX_MERGE_ROWS_LIMIT
from app.services.append_service import append_dataframes
from app.services.transformation_service.common import TransformationError
from app.utils.logging import get_logger
from app.utils.pandas_helpers import read_table_safe

logger = get_logger(__name__)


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
