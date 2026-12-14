import uuid

from app.services.project_service import create_project


class TestLogsEndpoint:
    def test_get_logs_nonexistent_project_returns_404(self, client):
        nonexistent_id = uuid.uuid4()
        response = client.get(f"/logs/{nonexistent_id}")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert isinstance(detail, str)
        assert "not found" in detail.lower()

    def test_get_checkpoints_nonexistent_project_returns_404(self, client):
        nonexistent_id = uuid.uuid4()
        response = client.get(f"/logs/checkpoints/{nonexistent_id}")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert isinstance(detail, str)
        assert "not found" in detail.lower()

    def test_get_logs_existing_project_returns_200(self, client, db, test_user):
        project = create_project(
            db, name="logs-test-project", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        response = client.get(f"/logs/{project.project_id}")
        assert response.status_code == 200
        assert isinstance(response.json(), list)

    def test_get_logs_existing_project_no_logs_returns_empty_list(self, client, db, test_user):
        project = create_project(
            db, name="logs-empty-project", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )

        response = client.get(f"/logs/{project.project_id}")
        assert response.status_code == 200
        assert response.json() == []

    def test_delete_checkpoint_nonexistent_returns_404(self, client, db, test_user):
        project = create_project(
            db, name="delete-checkpoint-404-project", file_path="/tmp/test.csv", description="", owner_id=test_user.id
        )
        nonexistent_checkpoint_id = uuid.uuid4()

        response = client.delete(f"/logs/checkpoints/{project.project_id}/{nonexistent_checkpoint_id}")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert isinstance(detail, str)
        assert "not found" in detail.lower()

    def test_delete_checkpoint_removes_checkpoint(self, client, db, test_user):
        from app.models import Checkpoint
        from app.services.project_service import create_checkpoint

        project = create_project(
            db,
            name="delete-checkpoint-removed-project",
            file_path="/tmp/test.csv",
            description="",
            owner_id=test_user.id,
        )
        checkpoint = create_checkpoint(db, project.project_id, "to be deleted")

        response = client.delete(f"/logs/checkpoints/{project.project_id}/{checkpoint.id}")
        assert response.status_code == 200
        assert response.json()["success"] is True

        deleted = db.query(Checkpoint).filter(Checkpoint.id == checkpoint.id).first()
        assert deleted is None

    def test_delete_checkpoint_leaves_the_change_log_alone(self, client, db, test_user):
        """The log is shared history, so deleting a checkpoint keeps its rows."""
        from app.models import ProjectChangeLog
        from app.services.project_service import create_checkpoint, log_transformation

        project = create_project(
            db,
            name="delete-checkpoint-keeps-logs-project",
            file_path="/tmp/test.csv",
            description="",
            owner_id=test_user.id,
        )
        log_transformation(db, project.project_id, "filter", {"column": "a"})
        checkpoint = create_checkpoint(db, project.project_id, "checkpoint to delete")

        log = db.query(ProjectChangeLog).filter(ProjectChangeLog.project_id == project.project_id).first()
        assert checkpoint.log_position == log.change_log_id

        response = client.delete(f"/logs/checkpoints/{project.project_id}/{checkpoint.id}")
        assert response.status_code == 200
        assert response.json()["success"] is True

        db.refresh(log)
        assert db.get(ProjectChangeLog, log.change_log_id).applied is True

    def test_get_logs_orders_by_change_log_id_desc_when_timestamps_tie(self, client, db, test_user):
        """Rows logged in the same batch share a timestamp and must still return newest-first."""
        from datetime import UTC, datetime

        from app.models import ProjectChangeLog

        project = create_project(
            db,
            name="logs-order-project",
            file_path="/tmp/test.csv",
            description="",
            owner_id=test_user.id,
        )
        shared_ts = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        operations = [("filter", {"step": 1}), ("sort", {"step": 2}), ("renameCol", {"step": 3})]
        created_ids = []
        for action_type, details in operations:
            row = ProjectChangeLog(
                project_id=project.project_id,
                action_type=action_type,
                action_details=details,
                timestamp=shared_ts,
            )
            db.add(row)
            db.flush()
            created_ids.append(row.change_log_id)
        db.commit()

        response = client.get(f"/logs/{project.project_id}")
        assert response.status_code == 200
        data = response.json()
        assert [entry["id"] for entry in data] == list(reversed(created_ids))
        assert [entry["action_type"] for entry in data] == ["renameCol", "sort", "filter"]
