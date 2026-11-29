"""HTTP lifecycle tests for the drop missing rows transformation (dropNa)."""

import io

import pytest
from fastapi.testclient import TestClient


class TestDropNaHttpLifecycle:
    """End-to-end HTTP preview, commit, undo, redo, and validation tests for dropNa."""

    def test_http_drop_na_all_columns_preview_commit_undo_redo(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name,email\n1,Alice,alice@example.com\n2,,bob@example.com\n3,Charlie,\n"
        files = {"file": ("users.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "DropNa All", "projectDescription": "test"},
        )
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "dropNa",
            "drop_na_params": None,
        }

        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        assert preview_resp.json()["total_rows"] == 1

        # Preview does not mutate saved working copy
        uncommitted = client.get(f"/projects/get/{project_id}").json()
        assert uncommitted["total_rows"] == 3

        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["total_rows"] == 1

        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["total_rows"] == 3

        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["total_rows"] == 1

    def test_http_drop_na_selected_columns(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name,email\n1,Alice,alice@example.com\n2,,bob@example.com\n3,Charlie,\n"
        files = {"file": ("users_subset.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "DropNa Subset", "projectDescription": "test"},
        )
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        resp = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "dropNa", "drop_na_params": {"columns": ["email"]}},
        )
        assert resp.status_code == 200
        assert resp.json()["total_rows"] == 2

    def test_http_drop_na_empty_columns_list_returns_422(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,Alice\n"
        files = {"file": ("empty_cols.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "DropNa Empty List", "projectDescription": "test"},
        )
        project_id = upload_resp.json()["project_id"]

        resp = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "dropNa", "drop_na_params": {"columns": []}},
        )
        assert resp.status_code == 422

    def test_http_drop_na_unknown_column_returns_400(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,Alice\n"
        files = {"file": ("unknown_col.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "DropNa Unknown Col", "projectDescription": "test"},
        )
        project_id = upload_resp.json()["project_id"]

        resp = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "dropNa", "drop_na_params": {"columns": ["nonexistent"]}},
        )
        assert resp.status_code == 400
        assert "Columns not found" in resp.json()["detail"]
