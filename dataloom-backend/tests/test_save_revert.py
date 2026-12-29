"""Tests for save and revert logic in the project service."""

import shutil
from datetime import UTC, datetime
from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from app import models
from app.services.project_service import (
    create_checkpoint,
    create_project,
    get_checkpoints,
    log_transformation,
)
from app.services.transformation_service import add_column, rename_column
from app.services.working_copy_service import committed_working_path
from app.utils.pandas_helpers import read_table_safe, save_table_safe


class TestCheckpoint:
    def test_create_checkpoint_marks_logs(self, db, test_user):
        """Creating a checkpoint should mark unapplied logs as applied."""
        project = create_project(db, name="test", file_path="/tmp/test.csv", description="test", owner_id=test_user.id)

        # Log a transformation
        log_transformation(db, project.project_id, "addRow", {"row_params": {"index": 0}})

        # Verify log is unapplied
        logs = db.query(models.ProjectChangeLog).filter_by(project_id=project.project_id).all()
        assert len(logs) == 1
        assert logs[0].applied is False

        # Create checkpoint
        checkpoint = create_checkpoint(db, project.project_id, "First save")

        # Verify log is now applied, and that the checkpoint points at it
        db.refresh(logs[0])
        assert logs[0].applied is True
        assert checkpoint.log_position == logs[0].change_log_id

    def test_checkpoint_message(self, db, test_user):
        """Checkpoint should store the commit message."""
        project = create_project(db, name="test", file_path="/tmp/test.csv", description="test", owner_id=test_user.id)

        checkpoint = create_checkpoint(db, project.project_id, "My save message")
        assert checkpoint.message == "My save message"


class TestSaveEndpointRegressions:
    def test_delete_checkpointed_project_removes_logs_and_checkpoints(self, client, db, test_user, tmp_path):
        """Deleting a saved project should remove dependent logs before checkpoints."""
        original_path = tmp_path / "checkpointed.csv"
        copy_path = tmp_path / "checkpointed_copy.csv"
        pd.DataFrame({"name": ["Alice"], "age": [30]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(
            db,
            name="Checkpointed Delete",
            file_path=str(copy_path),
            description="Delete regression",
            owner_id=test_user.id,
        )
        log_transformation(
            db,
            project.project_id,
            "renameCol",
            {"rename_col_params": {"col_index": 1, "new_name": "years"}},
        )
        create_checkpoint(db, project.project_id, "saved")
        project_id = project.project_id

        response = client.delete(f"/projects/{project_id}")

        assert response.status_code == 200
        assert db.get(models.Project, project_id) is None
        assert db.query(models.ProjectChangeLog).filter_by(project_id=project_id).count() == 0
        assert db.query(models.Checkpoint).filter_by(project_id=project_id).count() == 0

    def test_second_save_preserves_previously_checkpointed_transforms(self, client, db, test_user, tmp_path):
        """A later save should keep earlier checkpointed transforms intact."""
        original_path = tmp_path / "sample.csv"
        copy_path = tmp_path / "sample_copy.csv"

        pd.DataFrame(
            {
                "name": ["Alice", "Bob"],
                "age": [30, 25],
                "city": ["New York", "Los Angeles"],
            }
        ).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(
            db, "Cumulative Save", str(copy_path), "Regression for repeated saves", owner_id=test_user.id
        )

        renamed_df = rename_column(read_table_safe(committed_working_path(project)), 1, "years")
        save_table_safe(renamed_df, project.file_path)
        log_transformation(
            db,
            project.project_id,
            "renameCol",
            {"rename_col_params": {"col_index": 1, "new_name": "years"}},
        )

        first_save_response = client.post(
            f"/projects/{project.project_id}/save",
            params={"commit_message": "first checkpoint"},
        )
        assert first_save_response.status_code == 200
        first_save = first_save_response.json()
        assert first_save["columns"] == ["name", "years", "city"]

        extended_df = add_column(read_table_safe(committed_working_path(project)), 3, "country")
        save_table_safe(extended_df, project.file_path)
        log_transformation(
            db,
            project.project_id,
            "addCol",
            {"add_col_params": {"index": 3, "name": "country"}},
        )

        second_save_response = client.post(
            f"/projects/{project.project_id}/save",
            params={"commit_message": "second checkpoint"},
        )
        assert second_save_response.status_code == 200
        second_save = second_save_response.json()
        assert second_save["columns"] == ["name", "years", "city", "country"]
        assert read_table_safe(committed_working_path(project)).columns.tolist() == ["name", "years", "city", "country"]


class TestGetCheckpoints:
    def test_get_checkpoints_empty_project_returns_empty_list(self, db, test_user):
        """get_checkpoints should return an empty list when no checkpoints exist."""
        project = create_project(
            db, name="get-checkpoints-empty", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        result = get_checkpoints(db, project.project_id)

        assert result == []

    def test_get_checkpoints_returns_all_checkpoints(self, db, test_user):
        """get_checkpoints should return all checkpoints for a project."""
        project = create_project(
            db, name="get-checkpoints-all", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        create_checkpoint(db, project.project_id, "first save")
        create_checkpoint(db, project.project_id, "second save")
        create_checkpoint(db, project.project_id, "third save")

        result = get_checkpoints(db, project.project_id)

        assert len(result) == 3

    def test_get_checkpoints_ordered_by_created_at_desc(self, db, test_user):
        """get_checkpoints should return checkpoints newest first."""
        project = create_project(
            db, name="get-checkpoints-order", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        create_checkpoint(db, project.project_id, "first save")
        create_checkpoint(db, project.project_id, "second save")
        create_checkpoint(db, project.project_id, "third save")

        result = get_checkpoints(db, project.project_id)

        assert len(result) == 3
        messages = [c.message for c in result]
        assert set(messages) == {"first save", "second save", "third save"}
        # verify ordering — each created_at should be >= the next
        for i in range(len(result) - 1):
            assert result[i].created_at >= result[i + 1].created_at

    def test_get_checkpoints_does_not_return_other_project_checkpoints(self, db, test_user):
        """get_checkpoints should only return checkpoints for the given project."""
        project_a = create_project(
            db, name="get-checkpoints-project-a", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )
        project_b = create_project(
            db, name="get-checkpoints-project-b", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        create_checkpoint(db, project_a.project_id, "project a save")
        create_checkpoint(db, project_b.project_id, "project b save")

        result = get_checkpoints(db, project_a.project_id)

        assert len(result) == 1
        assert result[0].message == "project a save"


class TestRevertEndpointRegressions:
    def test_revert_replays_transformations_in_change_log_id_order(self, client, db, test_user, tmp_path):
        """Revert must replay transformations ordered by change_log_id so dependent steps succeed."""
        original_path = tmp_path / "orders.csv"
        copy_path = tmp_path / "orders_copy.csv"

        pd.DataFrame(
            {
                "name": ["Alice", "Bob"],
                "score": [10, 20],
            }
        ).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(
            db, "Revert Order Test", str(copy_path), "Test sequential dependencies during revert", owner_id=test_user.id
        )

        now = datetime.now(UTC)
        log1 = models.ProjectChangeLog(
            project_id=project.project_id,
            action_type="addCol",
            action_details={"add_col_params": {"index": 2, "name": "bonus"}},
            timestamp=now,
        )
        log2 = models.ProjectChangeLog(
            project_id=project.project_id,
            action_type="renameCol",
            action_details={"rename_col_params": {"col_index": 2, "new_name": "extra"}},
            timestamp=now,
        )
        log3 = models.ProjectChangeLog(
            project_id=project.project_id,
            action_type="renameCol",
            action_details={"rename_col_params": {"col_index": 2, "new_name": "final_extra"}},
            timestamp=now,
        )
        log4 = models.ProjectChangeLog(
            project_id=project.project_id,
            action_type="addFormulaCol",
            action_details={"formula_col_params": {"column_name": "double_score", "expression": "score * 2"}},
            timestamp=now,
        )
        db.add_all([log1, log2, log3, log4])
        db.commit()

        checkpoint = create_checkpoint(db, project.project_id, "dependent transforms checkpoint")

        mutated_df = pd.DataFrame({"mutated": [1, 2]})
        save_table_safe(mutated_df, project.file_path)

        response = client.post(
            f"/projects/{project.project_id}/revert",
            params={"checkpoint_id": str(checkpoint.id)},
        )
        assert response.status_code == 200, response.text
        reverted = response.json()
        expected_columns = ["name", "score", "final_extra", "double_score"]
        assert reverted["columns"] == expected_columns
        assert read_table_safe(committed_working_path(project)).columns.tolist() == expected_columns

    def test_revert_keeps_rows_of_contains_filter_recorded_before_numeric_text(self, client, db, test_user, tmp_path):
        """A contains filter logged before numeric_text existed must restore the rows it kept then."""
        original_path = tmp_path / "stock.csv"
        copy_path = tmp_path / "stock_copy.csv"
        pd.DataFrame({"id": [1, 2, 3, 4], "qty": [15, 20, None, 33]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(db, "Old Filter", str(copy_path), "Recorded contains filter", owner_id=test_user.id)
        db.add(
            models.ProjectChangeLog(
                project_id=project.project_id,
                action_type="filter",
                action_details={"parameters": {"column": "qty", "condition": "contains", "value": "0"}},
                timestamp=datetime.now(UTC),
            )
        )
        db.commit()
        checkpoint = create_checkpoint(db, project.project_id, "saved before the fix")
        save_table_safe(pd.DataFrame({"mutated": [1]}), project.file_path)

        response = client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(checkpoint.id)})

        assert response.status_code == 200, response.text
        # "15.0", "20.0" and "33.0" all contained a 0 when this step was recorded.
        assert read_table_safe(committed_working_path(project))["id"].tolist() == [1, 2, 4]

    def test_revert_of_new_contains_filter_matches_what_was_applied(self, client, db, test_user, tmp_path):
        """A contains filter applied now is logged with numeric_text and restores the same rows."""
        original_path = tmp_path / "stock.csv"
        copy_path = tmp_path / "stock_copy.csv"
        pd.DataFrame({"id": [1, 2, 3, 4], "qty": [15, 20, None, 33]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)
        project = create_project(db, "New Filter", str(copy_path), "Fresh contains filter", owner_id=test_user.id)

        applied = client.post(
            f"/projects/{project.project_id}/transform",
            json={"operation_type": "filter", "parameters": {"column": "qty", "condition": "contains", "value": "0"}},
        )
        assert applied.status_code == 200, applied.text
        assert read_table_safe(committed_working_path(project))["id"].tolist() == [2]

        log = db.query(models.ProjectChangeLog).filter_by(project_id=project.project_id).one()
        assert log.action_details["parameters"]["numeric_text"] == "display"

        saved = client.post(f"/projects/{project.project_id}/save", params={"commit_message": "after the fix"})
        assert saved.status_code == 200, saved.text
        checkpoint = get_checkpoints(db, project.project_id)[0]
        save_table_safe(pd.DataFrame({"mutated": [1]}), project.file_path)

        response = client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(checkpoint.id)})

        assert response.status_code == 200, response.text
        assert read_table_safe(committed_working_path(project))["id"].tolist() == [2]

    def test_revert_after_pipeline_run_of_unstamped_contains_filter_matches_the_run(
        self, client, db, test_user, tmp_path
    ):
        """A pipeline step saved without numeric_text is logged as it ran, so revert restores the same rows."""
        original_path = tmp_path / "stock.csv"
        copy_path = tmp_path / "stock_copy.csv"
        pd.DataFrame({"id": [1, 2, 3, 4], "qty": [15, 20, None, 33]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)
        project = create_project(db, "Pipeline Run", str(copy_path), "Saved contains filter", owner_id=test_user.id)

        pipeline = models.Pipeline(name="old filter", owner_id=test_user.id)
        db.add(pipeline)
        db.flush()
        db.add(
            models.PipelineStep(
                pipeline_id=pipeline.id,
                step_order=0,
                action_type="filter",
                action_details={"parameters": {"column": "qty", "condition": "contains", "value": "0"}},
            )
        )
        db.commit()

        applied = client.post(f"/pipelines/{pipeline.id}/apply", json={"project_id": str(project.project_id)})
        assert applied.status_code == 200, applied.text
        assert read_table_safe(committed_working_path(project))["id"].tolist() == [2]

        log = db.query(models.ProjectChangeLog).filter_by(project_id=project.project_id).one()
        assert log.action_details["parameters"]["numeric_text"] == "display"

        saved = client.post(f"/projects/{project.project_id}/save", params={"commit_message": "after the run"})
        assert saved.status_code == 200, saved.text
        checkpoint = get_checkpoints(db, project.project_id)[0]
        save_table_safe(pd.DataFrame({"mutated": [1]}), project.file_path)

        response = client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(checkpoint.id)})

        assert response.status_code == 200, response.text
        assert read_table_safe(committed_working_path(project))["id"].tolist() == [2]

    def test_revert_restores_working_file_on_database_commit_failure(self, client, db, test_user, tmp_path):
        """Working file must be preserved if database commit fails during revert."""
        original_path = tmp_path / "data.csv"
        copy_path = tmp_path / "data_copy.csv"

        pd.DataFrame({"col_orig": [1, 2]}).to_csv(original_path, index=False)
        working_df = pd.DataFrame({"col_working": [10, 20]})
        working_df.to_csv(copy_path, index=False)

        project = create_project(
            db, "Atomic Revert Test", str(copy_path), "Test rollback on commit failure", owner_id=test_user.id
        )
        checkpoint = create_checkpoint(db, project.project_id, "checkpoint 1")

        with (
            patch.object(Session, "commit", side_effect=SQLAlchemyError("Simulated commit error")),
            pytest.raises(SQLAlchemyError),
        ):
            client.post(
                f"/projects/{project.project_id}/revert",
                params={"checkpoint_id": str(checkpoint.id)},
            )

        current_disk_df = read_table_safe(committed_working_path(project))
        assert current_disk_df.columns.tolist() == ["col_working"]

    def test_revert_and_compare_include_logs_from_deleted_earlier_checkpoint(self, client, db, test_user, tmp_path):
        """Deleting an earlier checkpoint must not drop its transforms from later checkpoint replay/compare."""
        original_path = tmp_path / "deleted_ckpt.csv"
        copy_path = tmp_path / "deleted_ckpt_copy.csv"
        pd.DataFrame({"name": ["Alice"], "age": [30]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(
            db, "Deleted Checkpoint Replay", str(copy_path), "Regression test", owner_id=test_user.id
        )

        # Checkpoint 1: rename age -> years
        log_transformation(
            db,
            project.project_id,
            "renameCol",
            {"rename_col_params": {"col_index": 1, "new_name": "years"}},
        )
        c1 = create_checkpoint(db, project.project_id, "first")

        # Checkpoint 2: add country column
        log_transformation(
            db,
            project.project_id,
            "addCol",
            {"add_col_params": {"index": 2, "name": "country"}},
        )
        c2 = create_checkpoint(db, project.project_id, "second")

        # Delete C1 (unlinks its log)
        del_res = client.delete(f"/logs/checkpoints/{project.project_id}/{c1.id}")
        assert del_res.status_code == 200

        # Overwrite working copy so revert actually replays from original
        save_table_safe(pd.DataFrame({"mutated": [1]}), project.file_path)

        rev_res = client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(c2.id)})
        assert rev_res.status_code == 200
        assert rev_res.json()["columns"] == ["name", "years", "country"]

    def test_revert_same_second_checkpoints_replays_only_target(self, client, db, test_user, tmp_path):
        """Checkpoints sharing the same created_at timestamp must still stop replay at the target checkpoint."""
        original_path = tmp_path / "same_sec.csv"
        copy_path = tmp_path / "same_sec_copy.csv"
        pd.DataFrame({"name": ["Alice"], "age": [30]}).to_csv(original_path, index=False)
        shutil.copy2(original_path, copy_path)

        project = create_project(
            db, "Same Second Checkpoints", str(copy_path), "Regression test", owner_id=test_user.id
        )
        shared_ts = datetime(2025, 6, 1, 12, 0, 0)

        log_transformation(db, project.project_id, "addCol", {"add_col_params": {"index": 2, "name": "first_col"}})
        c1 = create_checkpoint(db, project.project_id, "c1")
        c1.created_at = shared_ts

        log_transformation(db, project.project_id, "addCol", {"add_col_params": {"index": 3, "name": "second_col"}})
        c2 = create_checkpoint(db, project.project_id, "c2")
        c2.created_at = shared_ts
        db.commit()

        rev_res = client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(c1.id)})
        assert rev_res.status_code == 200
        assert rev_res.json()["columns"] == ["name", "age", "first_col"]

    def test_revert_preserves_working_file_if_write_fails(self, client, db, test_user, tmp_path):
        """A failed write during revert must never overwrite or corrupt the committed working file."""
        original_path = tmp_path / "backup_fail.csv"
        copy_path = tmp_path / "backup_fail_copy.csv"
        pd.DataFrame({"col_orig": [1, 2]}).to_csv(original_path, index=False)
        pd.DataFrame({"col_working": [10, 20]}).to_csv(copy_path, index=False)

        project = create_project(db, "Backup Failure Test", str(copy_path), "Test", owner_id=test_user.id)
        checkpoint = create_checkpoint(db, project.project_id, "ckpt")

        with (
            patch("app.services.project_service.save_table_safe", side_effect=OSError("disk full")),
            pytest.raises(OSError),
        ):
            client.post(f"/projects/{project.project_id}/revert", params={"checkpoint_id": str(checkpoint.id)})

        current_disk_df = read_table_safe(project.file_path)
        assert current_disk_df.columns.tolist() == ["col_working"]
