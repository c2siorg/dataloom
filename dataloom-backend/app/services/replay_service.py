"""Replay a project's change log onto its original dataset.

The change log only grows. Every action is a row, and a save, a revert or a
checkpoint delete never removes or hides one. A checkpoint therefore *points
at* a row — ``Checkpoint.log_position`` is the last row the save covered —
instead of owning a group of rows, and a revert is logged as a row of its own
that points at the position it restored.

Restoring is then one rule: start from the original file and replay the log up
to the target position, where a normal row applies its transform and a revert
row replaces the data with the state at its own target before replay continues.
Because the log is never rewritten, deleting a checkpoint removes only the
pointer, and every revert row that points at that position keeps working.

A revert to a checkpoint that kept a snapshot file restores those bytes, which
a replay of the log can disagree with. Replay therefore reads the same file
for that revert row while the checkpoint still has it. Once it is gone, the
row's recorded digest of the restored data is checked against the replayed
state, and a mismatch is reported as :class:`CheckpointStateUnavailable`
instead of silently restoring different data.
"""

import hashlib
from collections.abc import Callable, Mapping, Sequence

import pandas as pd

from app import models
from app.services.file_service import snapshot_exists
from app.services.transformation_service import TransformationError, apply_logged_transformation, operation_label
from app.utils.pandas_helpers import read_table_safe

# Action type of the row a revert appends. It is change-log bookkeeping, not a
# transformation, so it has no TRANSFORMATION_REGISTRY entry.
REVERT_ACTION_TYPE = "revert"
REVERT_LABEL = "Revert"

_REVERT_POSITION_KEY = "log_position"
_REVERT_CHECKPOINT_KEY = "checkpoint_id"
_REVERT_DIGEST_KEY = "state_digest"

# Rows hashed per chunk by state_digest, so a large frame is never serialized whole.
_DIGEST_CHUNK_ROWS = 10_000


class CheckpointStateUnavailable(TransformationError):
    """A revert restored saved data that neither its snapshot nor a replay can reproduce."""


def state_digest(df: pd.DataFrame) -> str:
    """A digest of the data a DataFrame would write, header included.

    Hashes the CSV serialization, so two frames digest equal when they would
    produce the same table, whatever dtypes they hold in memory.
    """
    digest = hashlib.sha256()
    digest.update(df.iloc[0:0].to_csv(index=False).encode())
    for start in range(0, len(df), _DIGEST_CHUNK_ROWS):
        digest.update(df.iloc[start : start + _DIGEST_CHUNK_ROWS].to_csv(index=False, header=False).encode())
    return digest.hexdigest()


def revert_action_details(
    checkpoint_id: object | None,
    log_position: int | None,
    restored_digest: str | None = None,
) -> dict:
    """Serialize the row a revert appends.

    Both values are the ones resolved when the revert ran: the checkpoint the
    user went back to (``None`` for a full revert to the original file) and the
    log position that checkpoint points at. Storing the position rather than
    looking the checkpoint up later is what lets a checkpoint be deleted
    without breaking the reverts that targeted it.

    ``restored_digest`` is :func:`state_digest` of the data the revert wrote,
    recorded when it was restored from a checkpoint snapshot rather than
    replayed. A later replay that has lost the snapshot checks its result
    against it.
    """
    details = {
        _REVERT_CHECKPOINT_KEY: str(checkpoint_id) if checkpoint_id is not None else None,
        _REVERT_POSITION_KEY: log_position,
    }
    if restored_digest is not None:
        details[_REVERT_DIGEST_KEY] = restored_digest
    return details


def checkpoint_snapshot_paths(db: object, project_id: object) -> dict[str, str]:
    """Map each checkpoint id (as a string) to its snapshot file, if still on disk."""
    rows = (
        db.query(models.Checkpoint.id, models.Checkpoint.snapshot_path)
        .filter(
            models.Checkpoint.project_id == project_id,
            models.Checkpoint.snapshot_path.is_not(None),
        )
        .all()
    )
    return {str(checkpoint_id): path for checkpoint_id, path in rows if snapshot_exists(path)}


def load_log_rows(
    db: object,
    project_id: object,
    upto_position: int | None = None,
) -> list[models.ProjectChangeLog]:
    """Fetch a project's change log, oldest first.

    Ordered by ``change_log_id`` and never by ``timestamp``: every row of a
    pipeline Run shares one timestamp, and the row id is the log's only total
    order.

    Args:
        db: Database session.
        project_id: The project whose log to read.
        upto_position: Replay stops here. ``None`` reads the whole log, which
            is what rebuilds an unsaved working copy.

    Returns:
        The rows, in log order.
    """
    query = db.query(models.ProjectChangeLog).filter(models.ProjectChangeLog.project_id == project_id)
    if upto_position is not None:
        query = query.filter(models.ProjectChangeLog.change_log_id <= upto_position)
    return query.order_by(models.ProjectChangeLog.change_log_id).all()


def replay_log_rows(
    df: pd.DataFrame,
    rows: Sequence[models.ProjectChangeLog],
    on_step: Callable[[int, int, str], None] | None = None,
    checkpoint_snapshots: Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """Replay ``rows``, already in log order, onto ``df``.

    A revert row whose checkpoint still has a snapshot file (an entry of
    ``checkpoint_snapshots``) reads that file, as the revert itself did. Rows
    before the last revert row that needs nothing earlier are skipped, since
    that row replaces the data wholesale.

    Args:
        df: The project's original data, or whatever the caller is replaying onto.
        rows: The change-log rows to apply, oldest first.
        on_step: Optional hook called before row ``index`` of ``total`` with the
            Operation's label, so a background job can report progress. A revert
            row reports as ``Revert``. Whatever the hook raises propagates.
        checkpoint_snapshots: Checkpoint id (as a string) to its snapshot file,
            from :func:`checkpoint_snapshot_paths`.

    Returns:
        The replayed DataFrame.

    Raises:
        ValueError: If a revert row's target position is not one of the rows
            being replayed, which means the log no longer holds that state.
        CheckpointStateUnavailable: If a revert row restored a snapshot that is
            gone and replaying its target produces different data.
    """
    original_df = df
    snapshots = checkpoint_snapshots or {}
    rows = rows[_replay_start(rows, snapshots) :]
    wanted_positions = _revert_target_positions(rows)
    states: dict[int, pd.DataFrame] = {}
    total = len(rows)

    for index, row in enumerate(rows):
        if on_step is not None:
            label = REVERT_LABEL if row.action_type == REVERT_ACTION_TYPE else operation_label(row.action_type)
            on_step(index, total, label)
        if row.action_type == REVERT_ACTION_TYPE:
            df = _restore_target_state(original_df, row.action_details, states, snapshots)
        else:
            df = apply_logged_transformation(df, row.action_type, row.action_details)
        if row.change_log_id in wanted_positions:
            states[row.change_log_id] = df
    return df


def restore_checkpoint_state(
    db: object,
    project_id: object,
    original_path: str,
    log_position: int | None,
    on_step: Callable[[int, int, str], None] | None = None,
) -> pd.DataFrame:
    """Rebuild the data a checkpoint was saved with.

    A ``None`` position means the checkpoint was taken before any row was
    written, so it holds the original file — which is also the state a full
    revert goes back to.
    """
    df = read_table_safe(original_path)
    if log_position is None:
        return df
    return replay_log_rows(
        df,
        load_log_rows(db, project_id, upto_position=log_position),
        on_step=on_step,
        checkpoint_snapshots=checkpoint_snapshot_paths(db, project_id),
    )


def _self_contained(row: models.ProjectChangeLog, snapshots: Mapping[str, str]) -> bool:
    """Whether a revert row restores its state without any earlier row."""
    if row.action_type != REVERT_ACTION_TYPE or not isinstance(row.action_details, dict):
        return False
    if row.action_details.get(_REVERT_POSITION_KEY) is None:
        return True
    return row.action_details.get(_REVERT_CHECKPOINT_KEY) in snapshots


def _replay_start(rows: Sequence[models.ProjectChangeLog], snapshots: Mapping[str, str]) -> int:
    """Index of the last self-contained revert row no later row reaches behind, else 0.

    Everything before that row only matters for states a later revert row
    targets, so a later revert row that replays to a position before it keeps
    the earlier rows in.
    """
    earliest_needed = None
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        if _self_contained(row, snapshots) and (earliest_needed is None or earliest_needed >= row.change_log_id):
            return index
        if (
            row.action_type == REVERT_ACTION_TYPE
            and isinstance(row.action_details, dict)
            and not _self_contained(row, snapshots)
        ):
            position = row.action_details.get(_REVERT_POSITION_KEY)
            if earliest_needed is None or position < earliest_needed:
                earliest_needed = position
    return 0


def _revert_target_positions(rows: Sequence[models.ProjectChangeLog]) -> set[int]:
    """Every log position some revert row in ``rows`` restores."""
    positions = set()
    for row in rows:
        if row.action_type != REVERT_ACTION_TYPE:
            continue
        position = row.action_details.get(_REVERT_POSITION_KEY)
        if position is not None:
            positions.add(position)
    return positions


def _restore_target_state(
    original_df: pd.DataFrame,
    details: dict,
    states: dict[int, pd.DataFrame],
    snapshots: Mapping[str, str],
) -> pd.DataFrame:
    """Return the state a revert row points at.

    A row with no target position is a revert to the original file. A row whose
    checkpoint still has its snapshot reads it. Anything else must have been
    replayed already: a revert can only go back to a checkpoint that existed
    when it ran, so its position is always earlier in the log than the revert
    row itself."""
    if not isinstance(details, dict):
        raise ValueError(f"Revert row has unreadable details: {details!r}")

    position = details.get(_REVERT_POSITION_KEY)
    if position is None:
        return original_df

    snapshot_path = snapshots.get(details.get(_REVERT_CHECKPOINT_KEY))
    if snapshot_path is not None:
        return read_table_safe(snapshot_path)

    state = states.get(position)
    if state is None:
        raise ValueError(f"Revert row targets log position {position}, which the replay never reached")

    expected = details.get(_REVERT_DIGEST_KEY)
    if expected is not None and state_digest(state) != expected:
        raise CheckpointStateUnavailable(
            "A revert restored a saved checkpoint whose copy is no longer available, "
            "and replaying the change log does not reproduce that data"
        )
    return state
