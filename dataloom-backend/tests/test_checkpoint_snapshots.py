"""Checkpoints keep a byte copy of the data they saved.

Revert and compare read that copy instead of replaying the change log onto the
original upload. A replay runs every step in memory on a frame read once, while
the live path re-reads the working copy (and re-infers its dtypes) between
steps, so the two can disagree; and a logged step that the current code no
longer accepts makes the replay fail for every later checkpoint. These tests go
through the real HTTP endpoints, as the undo/redo tests do.
"""

import uuid
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app import models
from app.config import get_settings
from app.services import file_service, project_service, replay_service
from app.utils.pandas_helpers import save_table_safe
from tests.conftest import TEST_USER_PASSWORD
from tests.test_undo_redo import _edit_cell, _rows, _sort, _transform, _upload, _working_copy

CODES_CSV = b"code,label\nx,first\ny,second\nz,third\n"
FILTER_AGE_OVER_26 = {
    "operation_type": "filter",
    "parameters": {"column": "age", "condition": ">", "value": "26"},
}


@pytest.fixture(autouse=True)
def _isolated_upload_dir(tmp_path, monkeypatch):
    """Keep uploads and snapshots in a per-test directory, so file counts are exact."""
    monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path / "uploads"))


@pytest.fixture
def snapshot_limit(monkeypatch):
    def _set(limit: int) -> None:
        monkeypatch.setattr(get_settings(), "checkpoint_snapshot_limit", limit)

    return _set


def _save(client, project_id: str, message: str) -> dict:
    response = client.post(f"/projects/{project_id}/save", params={"commit_message": message})
    assert response.status_code == 200, response.text
    return response.json()


def _checkpoint(db, project_id: str, message: str) -> models.Checkpoint:
    db.expire_all()
    return (
        db.query(models.Checkpoint)
        .filter(models.Checkpoint.project_id == uuid.UUID(project_id), models.Checkpoint.message == message)
        .one()
    )


def _revert(client, project_id: str, checkpoint_id):
    return client.post(f"/projects/{project_id}/revert", params={"checkpoint_id": str(checkpoint_id)})


def _compare(client, project_id: str, checkpoint_id):
    return client.get(f"/logs/checkpoints/{project_id}/{checkpoint_id}/compare")


def _checkpoint_files(project_id: str) -> list[Path]:
    directory = Path(get_settings().upload_dir).resolve() / "snapshots" / project_id / "checkpoints"
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _codes_sorted_and_saved(client, db) -> tuple[str, list, bytes]:
    """Edit ``code`` to 10/9/100 and sort it. The live path re-reads the column
    as integers after the edits; a replay keeps it as text and sorts it as text."""
    project_id = _upload(client, CODES_CSV, "codes.csv")
    for row_index, value in enumerate(["10", "9", "100"]):
        _transform(client, project_id, _edit_cell(row_index, 1, value))
    _transform(client, project_id, _sort("code"))
    saved = _save(client, project_id, "sorted")["rows"]
    return project_id, saved, _working_copy(db, project_id).read_bytes()


class TestRevertRestoresWhatWasSaved:
    def test_revert_returns_the_saved_data(self, client, db):
        """Regression: replay returned ``'10', '100', '9'`` as text — data never saved."""
        project_id, saved_rows, saved_bytes = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")
        _transform(client, project_id, _sort("label", ascending=False))

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == saved_rows == [[9, "second"], [10, "first"], [100, "third"]]
        assert _working_copy(db, project_id).read_bytes() == saved_bytes
        assert _rows(client, project_id) == saved_rows

    def test_revert_is_logged_at_the_checkpoint_position(self, client, db):
        project_id, _, _ = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")
        _transform(client, project_id, _sort("label"))

        assert _revert(client, project_id, checkpoint.id).status_code == 200

        last = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == uuid.UUID(project_id))
            .order_by(models.ProjectChangeLog.change_log_id.desc())
            .first()
        )
        assert last.action_type == "revert"
        assert last.applied is True
        assert last.action_details == {
            "checkpoint_id": str(checkpoint.id),
            "log_position": checkpoint.log_position,
            "state_digest": replay_service.state_digest(pd.read_csv(checkpoint.snapshot_path)),
        }
        unapplied = (
            db.query(models.ProjectChangeLog)
            .filter(
                models.ProjectChangeLog.project_id == uuid.UUID(project_id), models.ProjectChangeLog.applied.is_(False)
            )
            .count()
        )
        assert unapplied == 0

    def test_revert_survives_a_step_that_no_longer_replays(self, client, db):
        """A step the current code rejects must not make the checkpoint unrestorable.

        Casting text to integer used to coerce unparseable values to null; it is
        now a TransformationError. A project that logged such a cast earlier
        holds a row a replay can no longer apply.
        """
        project_id = _upload(client, b"name,qty\nAlice,3\nBob,unknown\nCara,5\n", "qty.csv")
        working_copy = _working_copy(db, project_id)
        # What the cast wrote when it was accepted, and the row it logged.
        save_table_safe(pd.DataFrame({"name": ["Alice", "Bob", "Cara"], "qty": [3, None, 5]}), str(working_copy))
        project_service.log_transformation(
            db,
            uuid.UUID(project_id),
            "castDataType",
            {"cast_data_type_params": {"column": "qty", "target_type": "integer"}},
        )
        saved_rows = _save(client, project_id, "after cast")["rows"]
        saved_bytes = working_copy.read_bytes()
        checkpoint = _checkpoint(db, project_id, "after cast")
        _transform(client, project_id, _sort("name", ascending=False))

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == saved_rows
        assert working_copy.read_bytes() == saved_bytes
        assert _compare(client, project_id, checkpoint.id).status_code == 200

    def test_revert_twice_in_a_row_is_stable(self, client, db):
        project_id, saved_rows, saved_bytes = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")

        for _ in range(2):
            _transform(client, project_id, _sort("label", ascending=False))
            assert _revert(client, project_id, checkpoint.id).json()["rows"] == saved_rows

        assert _working_copy(db, project_id).read_bytes() == saved_bytes


class TestCompare:
    def test_compare_right_after_save_reports_no_changes(self, client, db):
        """Regression: replay kept the cast to text that the live CSV re-read had
        turned back into numbers, so compare reported changed cells."""
        project_id = _upload(client, b"name,age\nAlice,30\nBob,\nCara,41\n", "ages.csv")
        _transform(client, project_id, {"operation_type": "dropNa", "drop_na_params": {"columns": ["age"]}})
        _transform(
            client,
            project_id,
            {"operation_type": "castDataType", "cast_data_type_params": {"column": "age", "target_type": "string"}},
        )
        _save(client, project_id, "clean")
        checkpoint = _checkpoint(db, project_id, "clean")

        response = _compare(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        summary = response.json()["summary"]
        assert (summary["added_rows"], summary["removed_rows"], summary["changed_cells"]) == (0, 0, 0)

    def test_compare_reads_the_checkpoint_snapshot(self, client, db):
        project_id, _, _ = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")
        _transform(client, project_id, _edit_cell(0, 1, "7"))

        summary = _compare(client, project_id, checkpoint.id).json()["summary"]

        assert summary["changed_cells"] == 1


class TestReplayFallback:
    def test_checkpoint_without_a_snapshot_replays(self, client, db):
        """Checkpoints saved before snapshots existed keep restoring by replay."""
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        _transform(client, project_id, FILTER_AGE_OVER_26)
        checkpoint = project_service.create_checkpoint(db, uuid.UUID(project_id), "legacy")
        assert checkpoint.snapshot_path is None
        _transform(client, project_id, _sort("name", ascending=False))

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Alice", "Charlie"]

    def test_missing_snapshot_file_falls_back_to_replay(self, client, db):
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        _transform(client, project_id, FILTER_AGE_OVER_26)
        _save(client, project_id, "filtered")
        checkpoint = _checkpoint(db, project_id, "filtered")
        Path(checkpoint.snapshot_path).unlink()

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Alice", "Charlie"]
        assert _compare(client, project_id, checkpoint.id).status_code == 200

    def test_snapshot_in_another_format_is_written_in_the_working_format(self, client, db, snapshot_limit):
        """If the working copy's format changed since the save, the frame is
        written in the current format rather than swapping in foreign bytes."""
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\n")
        _save(client, project_id, "saved")
        checkpoint = _checkpoint(db, project_id, "saved")
        parquet_path = Path(checkpoint.snapshot_path).with_suffix(".parquet")
        pd.DataFrame({"name": ["Zed"], "age": [99]}).to_parquet(parquet_path, index=False)
        checkpoint.snapshot_path = str(parquet_path)
        db.commit()

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert pd.read_csv(_working_copy(db, project_id)).to_dict("records") == [{"name": "Zed", "age": 99}]


def _set_undo_snapshot_limit(monkeypatch, limit: int) -> None:
    monkeypatch.setattr(get_settings(), "undo_snapshot_limit", limit)


def _revert_to_sorted_then_save_later(client, db) -> tuple[str, models.Checkpoint, models.Checkpoint, list, bytes]:
    """Revert to a checkpoint whose snapshot a replay disagrees with, edit, and save again.

    Returns the project, the reverted-to checkpoint, the later checkpoint, the
    rows the later save returned and the working copy's bytes at that save.
    """
    project_id, _, _ = _codes_sorted_and_saved(client, db)
    sorted_checkpoint = _checkpoint(db, project_id, "sorted")
    _transform(client, project_id, _sort("label", ascending=False))
    assert _revert(client, project_id, sorted_checkpoint.id).status_code == 200
    _transform(client, project_id, _edit_cell(0, 2, "edited"))
    later_rows = _save(client, project_id, "later")["rows"]
    later_bytes = _working_copy(db, project_id).read_bytes()
    return project_id, sorted_checkpoint, _checkpoint(db, project_id, "later"), later_rows, later_bytes


class TestReplayAfterASnapshotRevert:
    """A revert from a snapshot is logged at the checkpoint's position; a later
    replay must land on the bytes that revert restored, not on what replaying
    the log up to that position produces."""

    def test_later_checkpoint_without_a_copy_replays_through_the_snapshot(self, client, db):
        project_id, _, later, later_rows, later_bytes = _revert_to_sorted_then_save_later(client, db)
        assert later_rows == [[9, "edited"], [10, "first"], [100, "third"]]
        Path(later.snapshot_path).unlink()
        _transform(client, project_id, _sort("label"))

        response = _revert(client, project_id, later.id)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == later_rows
        assert _rows(client, project_id) == later_rows
        summary = _compare(client, project_id, later.id).json()["summary"]
        assert (summary["added_rows"], summary["removed_rows"], summary["changed_cells"]) == (0, 0, 0)

    def test_lost_snapshot_that_replay_disagrees_with_is_reported(self, client, db):
        project_id, sorted_checkpoint, later, _, _ = _revert_to_sorted_then_save_later(client, db)
        Path(later.snapshot_path).unlink()
        Path(sorted_checkpoint.snapshot_path).unlink()
        _transform(client, project_id, _sort("label"))
        before = _working_copy(db, project_id).read_bytes()

        response = _revert(client, project_id, later.id)

        assert response.status_code == 400, response.text
        assert "does not reproduce" in response.json()["detail"]
        assert _working_copy(db, project_id).read_bytes() == before
        assert _compare(client, project_id, later.id).status_code == 400

    def test_lost_snapshot_that_replay_agrees_with_still_restores(self, client, db):
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        _transform(client, project_id, FILTER_AGE_OVER_26)
        _save(client, project_id, "filtered")
        filtered = _checkpoint(db, project_id, "filtered")
        _transform(client, project_id, _sort("name", ascending=False))
        assert _revert(client, project_id, filtered.id).status_code == 200
        _transform(client, project_id, _sort("age"))
        _save(client, project_id, "later")
        later = _checkpoint(db, project_id, "later")
        Path(filtered.snapshot_path).unlink()
        Path(later.snapshot_path).unlink()

        response = _revert(client, project_id, later.id)

        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Alice", "Charlie"]

    def test_undo_fallback_replays_through_the_snapshot(self, client, db, monkeypatch):
        """Undo without a snapshot of its own replays the whole log, revert rows included."""
        project_id, saved_rows, saved_bytes = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")
        _transform(client, project_id, _sort("label", ascending=False))
        assert _revert(client, project_id, checkpoint.id).status_code == 200
        _set_undo_snapshot_limit(monkeypatch, 0)
        _transform(client, project_id, _sort("label", ascending=False))

        response = client.post(f"/projects/{project_id}/undo")

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == saved_rows

    def test_rows_before_the_snapshot_revert_are_not_replayed(self, client, db):
        """A step that no longer replays, logged before the revert, cannot break later checkpoints."""
        project_id = _upload(client, b"name,qty\nAlice,3\nBob,unknown\nCara,5\n", "qty.csv")
        working_copy = _working_copy(db, project_id)
        save_table_safe(pd.DataFrame({"name": ["Alice", "Bob", "Cara"], "qty": [3, None, 5]}), str(working_copy))
        project_service.log_transformation(
            db,
            uuid.UUID(project_id),
            "castDataType",
            {"cast_data_type_params": {"column": "qty", "target_type": "integer"}},
        )
        _save(client, project_id, "after cast")
        after_cast = _checkpoint(db, project_id, "after cast")
        _transform(client, project_id, _sort("name", ascending=False))
        assert _revert(client, project_id, after_cast.id).status_code == 200
        _transform(client, project_id, _sort("name", ascending=False))
        later_rows = _save(client, project_id, "later")["rows"]
        later = _checkpoint(db, project_id, "later")
        Path(later.snapshot_path).unlink()
        _transform(client, project_id, _sort("name"))

        response = _revert(client, project_id, later.id)

        assert response.status_code == 200, response.text
        assert response.json()["rows"] == later_rows


class TestSnapshotLifecycle:
    def test_save_keeps_a_copy_of_the_working_copy(self, client, db):
        project_id, _, saved_bytes = _codes_sorted_and_saved(client, db)
        checkpoint = _checkpoint(db, project_id, "sorted")

        assert Path(checkpoint.snapshot_path).read_bytes() == saved_bytes
        assert _checkpoint_files(project_id) == [Path(checkpoint.snapshot_path)]

    def test_limit_zero_takes_no_copy(self, client, db, snapshot_limit):
        snapshot_limit(0)
        project_id = _upload(client)
        _save(client, project_id, "plain")

        assert _checkpoint(db, project_id, "plain").snapshot_path is None
        assert _checkpoint_files(project_id) == []

    def test_oldest_snapshots_are_evicted_past_the_limit(self, client, db, snapshot_limit):
        snapshot_limit(2)
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        for message, payload in [
            ("one", _sort("age")),
            ("two", _sort("name", ascending=False)),
            ("three", FILTER_AGE_OVER_26),
        ]:
            _transform(client, project_id, payload)
            _save(client, project_id, message)

        one, two, three = (_checkpoint(db, project_id, m) for m in ("one", "two", "three"))
        assert one.snapshot_path is None
        assert {Path(two.snapshot_path), Path(three.snapshot_path)} == set(_checkpoint_files(project_id))

        # The evicted checkpoint still restores, by replay.
        response = _revert(client, project_id, one.id)
        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Bob", "Alice", "Charlie"]

    def test_failed_save_leaves_no_checkpoint_and_no_file(self, client, db, monkeypatch):
        project_id = _upload(client)
        real_commit = db.commit

        def failing_commit():
            monkeypatch.setattr(db, "commit", real_commit)
            raise SQLAlchemyError("boom")

        monkeypatch.setattr(db, "commit", failing_commit)
        with pytest.raises(SQLAlchemyError):
            project_service.create_checkpoint(
                db, uuid.UUID(project_id), "fails", working_path=str(_working_copy(db, project_id))
            )

        assert db.query(models.Checkpoint).filter_by(project_id=uuid.UUID(project_id)).count() == 0
        assert _checkpoint_files(project_id) == []

    def test_save_succeeds_without_a_copy_when_copying_fails(self, client, db, monkeypatch):
        """A failed copy (e.g. a full disk) must not lose the save; the checkpoint replays."""

        def no_space(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(project_service, "take_checkpoint_snapshot", no_space)
        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        _transform(client, project_id, FILTER_AGE_OVER_26)
        _save(client, project_id, "no copy")
        checkpoint = _checkpoint(db, project_id, "no copy")
        assert checkpoint.snapshot_path is None
        _transform(client, project_id, _sort("name", ascending=False))

        response = _revert(client, project_id, checkpoint.id)

        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Alice", "Charlie"]

    def test_partial_copy_is_removed_and_the_save_replays(self, client, db, monkeypatch):
        """A copy that fails after writing some bytes must not leave an untracked file behind."""

        def copy_then_fail(src, dst, *args, **kwargs):
            Path(dst).write_bytes(Path(src).read_bytes()[:5])
            raise OSError(28, "No space left on device")

        project_id = _upload(client, b"name,age\nAlice,30\nBob,25\nCharlie,35\n")
        _transform(client, project_id, FILTER_AGE_OVER_26)
        with monkeypatch.context() as patch:
            patch.setattr(file_service.shutil, "copyfile", copy_then_fail)
            _save(client, project_id, "no copy")

        checkpoint = _checkpoint(db, project_id, "no copy")
        assert checkpoint.snapshot_path is None
        assert _checkpoint_files(project_id) == []
        _transform(client, project_id, _sort("name", ascending=False))
        response = _revert(client, project_id, checkpoint.id)
        assert response.status_code == 200, response.text
        assert [row[0] for row in response.json()["rows"]] == ["Alice", "Charlie"]

    def test_deleting_a_checkpoint_deletes_its_snapshot(self, client, db):
        project_id = _upload(client)
        _save(client, project_id, "gone")
        _save(client, project_id, "kept")
        gone, kept = _checkpoint(db, project_id, "gone"), _checkpoint(db, project_id, "kept")

        response = client.delete(f"/logs/checkpoints/{project_id}/{gone.id}")

        assert response.status_code == 200, response.text
        assert _checkpoint_files(project_id) == [Path(kept.snapshot_path)]

    def test_reset_deletes_checkpoint_snapshots(self, client, db):
        project_id = _upload(client)
        _transform(client, project_id, _sort("age"))
        _save(client, project_id, "saved")

        response = client.post(f"/projects/{project_id}/reset")

        assert response.status_code == 200, response.text
        assert _checkpoint_files(project_id) == []

    def test_deleting_the_project_deletes_checkpoint_snapshots(self, client, db):
        project_id = _upload(client)
        _save(client, project_id, "saved")

        assert client.delete(f"/projects/{project_id}").status_code == 200
        assert _checkpoint_files(project_id) == []

    def test_deleting_the_account_deletes_checkpoint_snapshots(self, client, db):
        project_id = _upload(client)
        _save(client, project_id, "saved")

        response = client.request("DELETE", "/auth/me", json={"password": TEST_USER_PASSWORD})

        assert response.status_code == 200, response.text
        assert _checkpoint_files(project_id) == []
