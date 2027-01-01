"""HTTP semantics and integration tests for dataset merging endpoints.

Validates the full request/response lifecycle for relational joins across projects
and uploaded files: pre-merge diagnostic analysis, preview vs. commit execution,
transactional write locking, snapshot-backed undo/redo, error handling, and authorization.
"""

from __future__ import annotations

import uuid

import pandas as pd
import pytest

from app import models
from app.schemas import MAX_MERGE_ROWS_LIMIT, MergeExecuteRequest
from app.services.auth_service import create_access_token


@pytest.fixture(autouse=True)
def _mock_fsync_on_windows(monkeypatch):
    """Bypass Windows CRT _commit EBADF issue on read-only file handles during tests."""
    monkeypatch.setattr("os.fsync", lambda fd: None)


def _create_project_from_csv(client, name: str, csv_content: str) -> str:
    """Helper to upload a CSV and return the created project's ID."""
    response = client.post(
        "/projects/upload",
        files={"file": (f"{name}.csv", csv_content.encode("utf-8"), "text/csv")},
        data={"projectName": name, "projectDescription": f"Fixture for {name}"},
    )
    assert response.status_code == 200, response.text
    return response.json()["project_id"]


@pytest.fixture
def left_customers_project(client):
    """Left dataset: 4 customers with ID, name, and city."""
    csv_data = "cust_id,name,city\n1,Alice,Berlin\n2,Bob,Paris\n3,Charlie,Tokyo\n4,Diana,Madrid\n"
    return _create_project_from_csv(client, "customers", csv_data)


@pytest.fixture
def right_orders_project(client):
    """Right dataset: 5 orders mapped to customer IDs (including duplicate keys and one unmatched)."""
    csv_data = (
        "order_id,cust_id,total,status\n"
        "101,1,250.0,shipped\n"
        "102,1,90.0,pending\n"
        "103,2,140.0,delivered\n"
        "104,3,320.0,shipped\n"
        "105,99,500.0,cancelled\n"
    )
    return _create_project_from_csv(client, "orders", csv_data)


class TestMergeAnalyzeEndpoints:
    """Tests for the pre-join diagnostic endpoints."""

    def test_analyze_project_merge_inner_join_cardinality_and_stats(
        self, client, left_customers_project, right_orders_project
    ):
        """Pre-join analysis must compute match rates, cardinality, and overlap accurately."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        response = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        assert data["left_row_count"] == 4
        assert data["right_row_count"] == 5
        # Customers 1, 2, 3 matched; Customer 4 unmatched
        assert data["matched_left_rows"] == 3
        assert data["unmatched_left_rows"] == 1
        assert data["unmatched_right_rows"] == 1
        assert data["relationship"] == "one-to-many"
        assert data["estimated_output_rows"] == 4  # Alice appears twice, Bob once, Charlie once
        assert data["has_duplicate_left_keys"] is False
        assert data["has_duplicate_right_keys"] is True  # cust_id 1 appears twice in orders

    def test_analyze_project_merge_unmatched_key_samples(self, client, left_customers_project, right_orders_project):
        """Unmatched keys should be surfaced in sample keys for user inspection."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "left",
        }
        response = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        assert response.status_code == 200, response.text

        data = response.json()
        # Customer 4 (Diana) is unmatched on right
        assert 4 in data["sample_unmatched_left_keys"]
        # Order 105 (cust_id 99) is unmatched on left
        assert 99 in data["sample_unmatched_right_keys"]

    def test_analyze_project_merge_target_project_not_found(self, client, left_customers_project):
        """404 returned when target project id does not exist."""
        payload = {
            "target_project_id": str(uuid.uuid4()),
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        response = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_analyze_project_merge_missing_keys_raises_400(self, client, left_customers_project, right_orders_project):
        """400 returned when specified key columns do not exist in the datasets."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["non_existent_key"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        response = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        assert response.status_code == 400
        assert "Left key column(s)" in response.json()["detail"]
        assert "non_existent_key" in response.json()["detail"]

    def test_analyze_project_merge_key_length_mismatch_raises_400(
        self, client, left_customers_project, right_orders_project
    ):
        """400 returned when left_on and right_on key lengths differ."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id", "name"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        response = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        assert response.status_code == 400
        assert "does not match right keys" in response.json()["detail"]

    def test_analyze_file_merge_multipart_upload(self, client, left_customers_project):
        """Analyze merge with a direct multipart uploaded CSV file without creating a project."""
        csv_bytes = b"cust_id,tier,points\n1,gold,1200\n2,silver,450\n5,bronze,50\n"
        response = client.post(
            f"/projects/{left_customers_project}/merge/analyze-file",
            files={"file": ("loyalty.csv", csv_bytes, "text/csv")},
            data={"left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["left_row_count"] == 4
        assert data["right_row_count"] == 3
        assert data["matched_left_rows"] == 2  # Customers 1 and 2
        assert data["estimated_output_rows"] == 2


class TestMergeExecuteEndpoints:
    """Tests for executing joins in preview and commit modes."""

    def test_merge_request_accepts_row_limit_boundaries_and_defaults(self):
        base_payload = {"target_project_id": str(uuid.uuid4())}

        assert MergeExecuteRequest.model_validate({**base_payload, "max_rows_limit": 1}).max_rows_limit == 1
        assert (
            MergeExecuteRequest.model_validate({**base_payload, "max_rows_limit": MAX_MERGE_ROWS_LIMIT}).max_rows_limit
            == MAX_MERGE_ROWS_LIMIT
        )
        assert MergeExecuteRequest.model_validate(base_payload).max_rows_limit == MAX_MERGE_ROWS_LIMIT

    def test_merge_project_preview_does_not_mutate_dataset_or_create_logs(
        self, client, left_customers_project, right_orders_project
    ):
        """Preview mode returns joined response without updating disk or change logs."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        # Execute with preview=True
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "true"},
            json=payload,
        )
        assert response.status_code == 200, response.text
        preview_data = response.json()
        assert preview_data["total_rows"] == 4
        assert "total" in preview_data["columns"]

        # Fetch the project directly: should still have original columns and 4 rows
        proj_get = client.get(f"/projects/get/{left_customers_project}")
        assert proj_get.status_code == 200
        assert "total" not in proj_get.json()["columns"]
        assert proj_get.json()["total_rows"] == 4

        # Verify no change logs were written
        logs = client.get(f"/logs/{left_customers_project}")
        assert logs.status_code == 200
        assert len(logs.json()) == 0

    def test_merge_project_commit_mutates_file_and_logs_operation(
        self, client, left_customers_project, right_orders_project
    ):
        """Non-preview execution updates dataset file and logs mergeDataset action."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json=payload,
        )
        assert response.status_code == 200, response.text
        committed_data = response.json()
        assert committed_data["total_rows"] == 4
        assert "total" in committed_data["columns"]
        assert "order_id" in committed_data["columns"]

        # Query project again to ensure disk state persisted
        fresh_proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert fresh_proj["total_rows"] == 4
        assert "total" in fresh_proj["columns"]

    def test_merge_project_undo_and_redo_workflow(self, client, left_customers_project, right_orders_project):
        """Committed merge can be undone and redone via undo/redo endpoints."""
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "left",
        }
        # Commit left merge
        commit_res = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json=payload,
        )
        assert commit_res.status_code == 200
        assert "total" in commit_res.json()["columns"]

        # Trigger Undo
        undo_res = client.post(f"/projects/{left_customers_project}/undo")
        assert undo_res.status_code == 200, undo_res.text
        # Project should be reverted back to 3 original customer columns
        undone_proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert "total" not in undone_proj["columns"]
        assert undone_proj["columns"] == ["cust_id", "name", "city"]

        # Trigger Redo
        redo_res = client.post(f"/projects/{left_customers_project}/redo")
        assert redo_res.status_code == 200, redo_res.text
        redone_proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert "total" in redone_proj["columns"]

    def test_merge_project_cartesian_explosion_aborts_with_400(self, client):
        """Cross join exceeding max_rows_limit must be safely rejected."""
        # Create two datasets with 100 rows each
        csv_a = "val_a\n" + "\n".join(f"a_{i}" for i in range(100))
        csv_b = "val_b\n" + "\n".join(f"b_{i}" for i in range(100))
        proj_a = _create_project_from_csv(client, "big_a", csv_a)
        proj_b = _create_project_from_csv(client, "big_b", csv_b)

        # Cross join of 100 * 100 = 10,000 rows. Set max_rows_limit=500
        payload = {
            "target_project_id": proj_b,
            "left_on": [],
            "right_on": [],
            "how": "cross",
            "max_rows_limit": 500,
        }
        response = client.post(
            f"/projects/{proj_a}/merge",
            params={"preview": "true"},
            json=payload,
        )
        assert response.status_code == 400
        assert "exceeding the safety limit" in response.json()["detail"]

    @pytest.mark.parametrize("preview", [True, False], ids=["preview", "commit"])
    @pytest.mark.parametrize("max_rows_limit", [None, 0, -1, MAX_MERGE_ROWS_LIMIT + 1])
    def test_merge_project_rejects_invalid_row_limits(
        self, client, left_customers_project, right_orders_project, preview, max_rows_limit
    ):
        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
            "max_rows_limit": max_rows_limit,
        }

        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": str(preview).lower()},
            json=payload,
        )

        assert response.status_code == 422

    def test_merge_file_preview_and_commit(self, client, left_customers_project):
        """Merging directly from an uploaded file supports preview and persistent commit."""
        csv_bytes = b"cust_id,balance\n1,9500\n2,1200\n"

        # 1. Preview
        prev_res = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "true"},
            files={"file": ("balance.csv", csv_bytes, "text/csv")},
            data={"left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
        )
        assert prev_res.status_code == 200
        assert prev_res.json()["total_rows"] == 2
        assert "balance" in prev_res.json()["columns"]

        # Ensure project was untouched
        assert "balance" not in client.get(f"/projects/get/{left_customers_project}").json()["columns"]

        # 2. Commit
        commit_res = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "false"},
            files={"file": ("balance.csv", csv_bytes, "text/csv")},
            data={"left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
        )
        assert commit_res.status_code == 200
        assert "balance" in commit_res.json()["columns"]

        # Ensure disk has the committed state
        after_commit = client.get(f"/projects/get/{left_customers_project}").json()
        assert "balance" in after_commit["columns"]
        assert after_commit["total_rows"] == 2

    def test_project_to_project_merge_undo_redo_immutable_replay(
        self, client, db, left_customers_project, right_orders_project
    ):
        """Replay during undo/redo uses an immutable snapshot unaffected by target mutations."""
        import pandas as pd

        from app.utils.pandas_helpers import save_table_safe

        payload = {
            "target_project_id": right_orders_project,
            "left_on": ["cust_id"],
            "right_on": ["cust_id"],
            "how": "inner",
        }
        # 1. Commit merge
        commit_res = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json=payload,
        )
        assert commit_res.status_code == 200
        assert "total" in commit_res.json()["columns"]

        # 2. Mutate right_orders_project
        target_proj = (
            db.query(models.Project).filter(models.Project.project_id == uuid.UUID(right_orders_project)).first()
        )
        mutated_df = pd.DataFrame({"cust_id": [999], "completely_new_col": ["corrupted"]})
        save_table_safe(mutated_df, target_proj.file_path)

        # 3. Undo in left_customers_project
        undo_res = client.post(f"/projects/{left_customers_project}/undo")
        assert undo_res.status_code == 200
        undone = client.get(f"/projects/get/{left_customers_project}").json()
        assert "total" not in undone["columns"]

        # 4. Redo in left_customers_project
        redo_res = client.post(f"/projects/{left_customers_project}/redo")
        assert redo_res.status_code == 200, redo_res.text
        redone = client.get(f"/projects/get/{left_customers_project}").json()
        # 'total' must still be present and 'completely_new_col' must NOT appear
        assert "total" in redone["columns"]
        assert "completely_new_col" not in redone["columns"]

    def test_failed_file_merge_leaves_no_orphaned_records(self, client, db, left_customers_project):
        """Failed file merge validation does not leave orphaned files in uploads or records in project_files."""
        from pathlib import Path

        from app.config import get_settings

        settings = get_settings()
        upload_path = Path(settings.upload_dir)
        initial_files = set(upload_path.glob("*orphaned_test*"))
        initial_db_files = (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == uuid.UUID(left_customers_project))
            .count()
        )

        csv_bytes = b"wrong_id,val\n1,100\n"
        response = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "false"},
            files={"file": ("orphaned_test.csv", csv_bytes, "text/csv")},
            data={"left_on": "non_existent_key", "right_on": "wrong_id", "how": "inner"},
        )
        assert response.status_code == 400
        assert "Left key column(s) ['non_existent_key'] not found" in response.json()["detail"]

        # Ensure no ProjectFile DB rows were inserted
        final_db_files = (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == uuid.UUID(left_customers_project))
            .count()
        )
        assert final_db_files == initial_db_files

        # Ensure no files matching orphaned_test were saved
        final_files = set(upload_path.glob("*orphaned_test*"))
        assert final_files == initial_files


class TestMergeAuthAndSecurity:
    """Security, tenant isolation, and authentication guardrails."""

    def test_unauthenticated_requests_are_rejected(self, anon_client):
        """Anonymous access to merge endpoints must return 401."""
        dummy_id = str(uuid.uuid4())
        res = anon_client.post(f"/projects/{dummy_id}/merge/analyze", json={})
        assert res.status_code == 401

    def test_merge_cross_user_isolation(self, client, db, left_customers_project):
        """Users cannot merge with or analyze datasets belonging to another user."""
        # Create second user and project
        other_user = models.User(email="other@user.com", password_hash="hash")
        db.add(other_user)
        db.commit()
        db.refresh(other_user)

        other_token = create_access_token(other_user.id)
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as other_client:
            other_client.headers["Cookie"] = f"access_token={other_token}"
            other_proj_id = _create_project_from_csv(other_client, "secret_data", "key,secret\n1,classified\n")

        # Attempt to analyze other user's project using first client
        payload = {
            "target_project_id": other_proj_id,
            "left_on": ["cust_id"],
            "right_on": ["key"],
            "how": "inner",
        }
        res = client.post(f"/projects/{left_customers_project}/merge/analyze", json=payload)
        # Should return 404 to avoid leaking existence of other user's resource
        assert res.status_code == 404


class TestMergeReplayRowLimit:
    """Project merge logs persist max_rows_limit so replay reuses the original request limit."""

    @staticmethod
    def _logged_merge_details(db, project_id: str) -> dict:
        log = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == uuid.UUID(project_id))
            .order_by(models.ProjectChangeLog.change_log_id.desc())
            .first()
        )
        assert log is not None, "merge commit should write a user log"
        return log.action_details

    def test_project_merge_logs_custom_max_rows_limit(self, client, db, left_customers_project, right_orders_project):
        """Committed project merge stores the effective max_rows_limit in action_details."""
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
                "max_rows_limit": 10,
            },
        )
        assert response.status_code == 200, response.text

        details = self._logged_merge_details(db, left_customers_project)
        assert details["max_rows_limit"] == 10

    def test_project_merge_logs_default_max_rows_limit(self, client, db, left_customers_project, right_orders_project):
        """Omitting max_rows_limit records the schema default rather than nothing."""
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
            },
        )
        assert response.status_code == 200, response.text

        details = self._logged_merge_details(db, left_customers_project)
        assert details["max_rows_limit"] == MAX_MERGE_ROWS_LIMIT

    def test_file_merge_log_has_no_max_rows_limit(self, client, db, left_customers_project):
        """Uploaded-file merge behavior is unchanged: its log carries no row limit."""
        file_content = "cust_id,total\n1,100\n2,200\n"
        response = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "false"},
            files={"file": ("totals.csv", file_content.encode("utf-8"), "text/csv")},
            data={"left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
        )
        assert response.status_code == 200, response.text

        details = self._logged_merge_details(db, left_customers_project)
        assert "filename" in details
        assert "max_rows_limit" not in details

    def test_replay_forwards_recorded_max_rows_limit(self, client, left_customers_project, right_orders_project):
        """Redo after undo replays a merge that was committed with a custom limit."""
        commit_res = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
                "max_rows_limit": 10,
            },
        )
        assert commit_res.status_code == 200, commit_res.text
        assert client.post(f"/projects/{left_customers_project}/undo").status_code == 200
        redo_res = client.post(f"/projects/{left_customers_project}/redo")
        assert redo_res.status_code == 200, redo_res.text
        assert "total" in redo_res.json()["columns"]


class TestMergeSuffixValidation:
    """Identical or empty suffixes are rejected before the merge runs.

    Identical suffixes made pandas emit duplicate column names: non-cross
    merges crashed with an uncaught ValueError (HTTP 500) in the key
    recombination block, and a committed cross merge saved duplicate labels
    into the project's working copy.
    """

    @pytest.mark.parametrize("suffixes", [["_x", "_x"], ["", "_x"], ["_x", ""]])
    def test_project_merge_rejects_bad_suffixes_with_422(
        self, client, left_customers_project, right_orders_project, suffixes
    ):
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "true"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
                "suffixes": suffixes,
            },
        )
        assert response.status_code == 422, response.text

    def test_file_merge_rejects_bad_suffixes_with_400(self, client, left_customers_project):
        response = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "true"},
            files={"file": ("orders.csv", b"cust_id,order_id\n1,1001\n", "text/csv")},
            data={
                "left_on": "cust_id",
                "right_on": "cust_id",
                "how": "inner",
                "suffix_left": "_x",
                "suffix_right": "_x",
            },
        )
        assert response.status_code == 400, response.text
        assert "suffix" in response.json()["detail"].lower()

    def test_analyze_file_merge_rejects_identical_suffixes_with_400(self, client, left_customers_project):
        response = client.post(
            f"/projects/{left_customers_project}/merge/analyze-file",
            files={"file": ("orders.csv", b"cust_id,order_id\n1,1001\n", "text/csv")},
            data={
                "left_on": "cust_id",
                "right_on": "cust_id",
                "how": "inner",
                "suffix_left": "_x",
                "suffix_right": "_x",
            },
        )
        assert response.status_code == 400, response.text
        assert "suffix" in response.json()["detail"].lower()

    def test_file_merge_cross_with_identical_suffixes_is_rejected(self, client, left_customers_project):
        """The cross-join path must not commit duplicate column names either."""
        response = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "false"},
            files={"file": ("orders.csv", b"order_id,total\n1,100\n", "text/csv")},
            data={"how": "cross", "suffix_left": "_x", "suffix_right": "_x"},
        )
        assert response.status_code == 400, response.text

        # The project must be untouched: no merge columns, no duplicate labels.
        proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert proj["columns"] == ["cust_id", "name", "city"]

    def test_valid_suffixes_still_work(self, client, left_customers_project, right_orders_project):
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "true"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
                "suffixes": ["_l", "_r"],
            },
        )
        assert response.status_code == 200, response.text
        columns = response.json()["columns"]
        assert len(columns) == len(set(columns))
        assert "cust_id" in columns and "order_id" in columns


class TestMergeAtomicityLocksAndSummary:
    """Regression coverage for target locking, atomic failure cleanup, and report summaries."""

    def test_project_merge_acquires_target_read_lock(
        self, client, left_customers_project, right_orders_project, monkeypatch
    ):
        """Non-preview project merge must block on project_read_lock while a writer holds target."""
        import threading
        from contextlib import contextmanager

        from app.api.endpoints import merges as merges_ep
        from app.utils.project_locks import project_write_lock

        target_uuid = uuid.UUID(right_orders_project)
        writer_entered = threading.Event()
        release_writer = threading.Event()
        read_lock_requested = threading.Event()
        read_lock_acquired = threading.Event()
        merge_finished = threading.Event()
        worker_errors: list[BaseException] = []

        orig_read_lock = merges_ep.project_read_lock

        @contextmanager
        def _observed_read_lock(pid):
            if pid == target_uuid:
                read_lock_requested.set()
            with orig_read_lock(pid):
                if pid == target_uuid:
                    read_lock_acquired.set()
                yield

        monkeypatch.setattr(merges_ep, "project_read_lock", _observed_read_lock)

        def _hold_target_write():
            with project_write_lock(target_uuid):
                writer_entered.set()
                release_writer.wait(timeout=5)

        holder = threading.Thread(target=_hold_target_write, daemon=True)
        holder.start()
        assert writer_entered.wait(timeout=2)

        def _run_merge():
            try:
                res = client.post(
                    f"/projects/{left_customers_project}/merge",
                    params={"preview": "false"},
                    json={
                        "target_project_id": right_orders_project,
                        "left_on": ["cust_id"],
                        "right_on": ["cust_id"],
                        "how": "inner",
                    },
                )
                assert res.status_code == 200, res.text
            except BaseException as exc:  # pragma: no cover - surfaced in main thread assertion
                worker_errors.append(exc)
            finally:
                merge_finished.set()

        try:
            merger = threading.Thread(target=_run_merge, daemon=True)
            merger.start()
            # Deterministic wait until merge actually enters project_read_lock(target)
            assert read_lock_requested.wait(timeout=2)
            assert not read_lock_acquired.is_set()
            assert not merge_finished.is_set()
        finally:
            release_writer.set()

        assert merge_finished.wait(timeout=5)
        holder.join(timeout=2)
        merger.join(timeout=2)
        assert not worker_errors, f"merge thread raised: {worker_errors[0]!r}"
        assert read_lock_acquired.is_set()

    def test_self_merge_commit_succeeds_without_deadlock(self, client, left_customers_project):
        """Self-merging a project with itself must not deadlock on non-reentrant RW locks."""
        response = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json={
                "target_project_id": left_customers_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
                "suffixes": ["_a", "_b"],
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["total_rows"] == 4
        assert "name_a" in data["columns"] and "name_b" in data["columns"]

    def test_concurrent_opposite_merges_do_not_deadlock(self, tmp_path, monkeypatch):
        """Concurrent A->B and B->A commits run the real lock+DB commit path without deadlock."""
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from sqlmodel import Session, SQLModel, create_engine

        from app.api.endpoints import merges as merges_ep
        from app.config import get_settings
        from app.schemas import MergeExecuteRequest

        monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path / "uploads"))
        file_engine = create_engine(
            f"sqlite:///{tmp_path / 'concurrent.db'}",
            connect_args={"check_same_thread": False, "timeout": 10},
        )
        SQLModel.metadata.create_all(bind=file_engine)

        try:
            owner_id = uuid.uuid4()
            # Use disjoint non-key columns so either serialization order produces a valid merge
            path_a = tmp_path / "proj_a.csv"
            path_b = tmp_path / "proj_b.csv"
            path_a.write_text("cust_id,name\n1,Alice\n2,Bob\n", encoding="utf-8")
            path_b.write_text("cust_id,tier\n1,gold\n2,silver\n", encoding="utf-8")

            id_a, id_b = sorted([uuid.uuid4(), uuid.uuid4()])
            with Session(file_engine) as seed_db:
                owner = models.User(id=owner_id, email="concurrent@test.com", password_hash="hash")
                proj_a = models.Project(project_id=id_a, name="proj_a", file_path=str(path_a), owner_id=owner_id)
                proj_b = models.Project(project_id=id_b, name="proj_b", file_path=str(path_b), owner_id=owner_id)
                seed_db.add_all([owner, proj_a, proj_b])
                seed_db.commit()

            start_together = threading.Barrier(2)

            def _merge(left_id, right_id):
                req = MergeExecuteRequest(
                    target_project_id=right_id,
                    left_on=["cust_id"],
                    right_on=["cust_id"],
                    how="inner",
                    suffixes=("_l", "_r"),
                )
                with Session(file_engine) as thread_db:
                    left_proj = thread_db.get(models.Project, left_id)
                    thread_owner = thread_db.get(models.User, owner_id)
                    start_together.wait(timeout=2)
                    return merges_ep.execute_project_merge(
                        project_id=left_id,
                        request=req,
                        preview=False,
                        page=1,
                        page_size=50,
                        project=left_proj,
                        db=thread_db,
                        user=thread_owner,
                    )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_merge, id_a, id_b)
                f2 = pool.submit(_merge, id_b, id_a)
                assert f1.result(timeout=10)["total_rows"] == 2
                assert f2.result(timeout=10)["total_rows"] == 2

            with Session(file_engine) as verify_db:
                assert verify_db.query(models.ProjectFile).count() == 2
                assert verify_db.query(models.ProjectChangeLog).count() == 2
        finally:
            file_engine.dispose()

    def test_project_merge_failure_rolls_back_project_file_and_unlinks_snapshot(
        self, client, db, left_customers_project, right_orders_project, monkeypatch
    ):
        """If commit_undoable_change fails, no orphan ProjectFile row or snapshot file remains."""
        from pathlib import Path

        from app.api.endpoints import merges as merges_ep
        from app.utils import pandas_helpers

        written_paths: list[Path] = []
        orig_save = pandas_helpers.save_table_safe

        def _tracking_save(df, path):
            written_paths.append(Path(path))
            return orig_save(df, path)

        monkeypatch.setattr(merges_ep, "save_table_safe", _tracking_save)
        monkeypatch.setattr(
            merges_ep,
            "commit_undoable_change",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated commit failure")),
        )

        with pytest.raises(RuntimeError, match="simulated commit failure"):
            client.post(
                f"/projects/{left_customers_project}/merge",
                params={"preview": "false"},
                json={
                    "target_project_id": right_orders_project,
                    "left_on": ["cust_id"],
                    "right_on": ["cust_id"],
                    "how": "inner",
                },
            )

        assert written_paths and not written_paths[0].exists()
        assert (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == uuid.UUID(left_customers_project))
            .count()
            == 0
        )
        proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert proj["columns"] == ["cust_id", "name", "city"]

    def test_project_merge_db_commit_failure_restores_working_copy_and_cleans_up(
        self, client, db, left_customers_project, right_orders_project, monkeypatch
    ):
        """If db.commit fails after the merged working copy was staged, keep the old one and clean up.

        The merged data is written to a new working version that only the
        commit selects, so a failed commit leaves the committed working copy
        untouched and removes both the staged version and the stored file.
        """
        from pathlib import Path

        from app.api.endpoints import merges as merges_ep
        from app.utils import pandas_helpers
        from app.utils.security import resolve_upload_path

        proj_row = db.get(models.Project, uuid.UUID(left_customers_project))
        assert proj_row is not None
        working_path = Path(proj_row.file_path)
        original_bytes = working_path.read_bytes()

        written_snapshots: list[Path] = []
        orig_save = pandas_helpers.save_table_safe

        def _tracking_save(df, path):
            written_snapshots.append(Path(path))
            return orig_save(df, path)

        monkeypatch.setattr(merges_ep, "save_table_safe", _tracking_save)

        versions_dir = resolve_upload_path(f"working-versions/{left_customers_project}")
        saw_merged_working_copy: list[bool] = []

        def _fail_commit():
            staged = [path for path in versions_dir.glob("*") if path.is_file()]
            saw_merged_working_copy.append(
                any(
                    "order_id"
                    in (
                        pd.read_parquet(path).columns
                        if path.suffix.lower() == ".parquet"
                        else path.read_text(encoding="utf-8")
                    )
                    for path in staged
                )
            )
            raise RuntimeError("simulated db commit failure")

        monkeypatch.setattr(db, "commit", _fail_commit)

        with pytest.raises(RuntimeError, match="simulated db commit failure"):
            client.post(
                f"/projects/{left_customers_project}/merge",
                params={"preview": "false"},
                json={
                    "target_project_id": right_orders_project,
                    "left_on": ["cust_id"],
                    "right_on": ["cust_id"],
                    "how": "inner",
                },
            )

        assert saw_merged_working_copy == [True]
        assert working_path.read_bytes() == original_bytes
        assert not [path for path in versions_dir.glob("*") if path.is_file()]
        assert written_snapshots and not written_snapshots[0].exists()
        assert (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == uuid.UUID(left_customers_project))
            .count()
            == 0
        )
        assert (
            db.query(models.UndoStep).filter(models.UndoStep.project_id == uuid.UUID(left_customers_project)).count()
            == 0
        )
        proj = client.get(f"/projects/get/{left_customers_project}").json()
        assert proj["columns"] == ["cust_id", "name", "city"]

    def test_file_merge_failure_rolls_back_project_file_and_unlinks_upload(
        self, client, db, left_customers_project, monkeypatch
    ):
        """If file merge fails at commit time, both ProjectFile row and uploaded file are removed."""
        from pathlib import Path

        from app.api.endpoints import merges as merges_ep

        stored_paths: list[Path] = []
        orig_store = merges_ep.store_added_file

        def _tracking_store(file):
            p = orig_store(file)
            stored_paths.append(Path(p))
            return p

        monkeypatch.setattr(merges_ep, "store_added_file", _tracking_store)
        monkeypatch.setattr(
            merges_ep,
            "commit_undoable_change",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated file commit failure")),
        )

        with pytest.raises(RuntimeError, match="simulated file commit failure"):
            client.post(
                f"/projects/{left_customers_project}/merge/file",
                params={"preview": "false"},
                files={"file": ("orders.csv", b"cust_id,order_id\n1,1001\n", "text/csv")},
                data={"left_on": "cust_id", "right_on": "cust_id", "how": "inner"},
            )

        assert stored_paths and not stored_paths[0].exists()
        assert (
            db.query(models.ProjectFile)
            .filter(models.ProjectFile.project_id == uuid.UUID(left_customers_project))
            .count()
            == 0
        )

    def test_merge_logs_populate_merge_params_and_operation_summary(
        self, client, db, left_customers_project, right_orders_project
    ):
        """Committed merges populate merge_params so operation_summary renders non-empty text without paths."""
        from app.schemas import OperationType
        from app.services.transformation_service import operation_summary

        res1 = client.post(
            f"/projects/{left_customers_project}/merge",
            params={"preview": "false"},
            json={
                "target_project_id": right_orders_project,
                "left_on": ["cust_id"],
                "right_on": ["cust_id"],
                "how": "inner",
            },
        )
        assert res1.status_code == 200, res1.text

        proj_log = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == uuid.UUID(left_customers_project))
            .order_by(models.ProjectChangeLog.change_log_id.desc())
            .first()
        )
        assert proj_log is not None
        assert "merge_params" in proj_log.action_details
        assert "file_path" not in proj_log.action_details["merge_params"]
        proj_summary = operation_summary(OperationType.mergeDataset, proj_log.action_details)
        assert "orders" in proj_summary
        assert "inner" in proj_summary
        assert "cust_id" in proj_summary
        assert "uploads" not in proj_summary

        res2 = client.post(
            f"/projects/{left_customers_project}/merge/file",
            params={"preview": "false"},
            files={"file": ("extra_info.csv", b"cust_id,tier\n1,gold\n", "text/csv")},
            data={"left_on": "cust_id", "right_on": "cust_id", "how": "left"},
        )
        assert res2.status_code == 200, res2.text

        file_log = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == uuid.UUID(left_customers_project))
            .order_by(models.ProjectChangeLog.change_log_id.desc())
            .first()
        )
        file_summary = operation_summary(OperationType.mergeDataset, file_log.action_details)
        assert "extra_info.csv" in file_summary
        assert "left" in file_summary
        assert "uploads" not in file_summary
