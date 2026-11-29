"""Tests for the text case standardization transformation (standardizeCase).

Verifies Pydantic schema validation, registry metadata, provenance summaries,
pipeline replay, and transactional HTTP preview, commit, undo, and redo lifecycles.
"""

import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas import OperationType, StandardizeCaseParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    apply_logged_transformation,
    operation_label,
    operation_summary,
)


class TestStandardizeCaseSchemaAndRegistry:
    """Schema validation and registry wiring tests for standardizeCase."""

    def test_valid_case_types(self):
        for case_type in ("lower", "upper", "title", "sentence"):
            params = StandardizeCaseParams(column="name", case_type=case_type)
            assert params.case_type == case_type

    def test_invalid_case_type_rejected_by_schema(self):
        with pytest.raises(ValidationError):
            StandardizeCaseParams(column="name", case_type="snake_case")

    def test_registry_spec_is_reusable_and_summarizable(self):
        spec = TRANSFORMATION_REGISTRY.get(OperationType.standardizeCase)
        assert spec is not None
        assert spec.func == "standardize_case"
        assert spec.reusable is True
        assert operation_label(OperationType.standardizeCase) == "Standardize text case"

        details = {"standardize_case_params": {"column": "city", "case_type": "upper"}}
        assert spec.build_args(details) == ("city", "upper")
        summary = operation_summary(OperationType.standardizeCase, details)
        assert "column: city" in summary
        assert "case_type: upper" in summary

    def test_replay_all_string_columns(self):
        df = pd.DataFrame({"a": ["FOO", "Bar"], "b": ["BAZ", "Qux"], "n": [1, 2]})
        details = {"standardize_case_params": {"column": "All string columns", "case_type": "lower"}}
        result = apply_logged_transformation(df, OperationType.standardizeCase, details)
        assert result["a"].tolist() == ["foo", "bar"]
        assert result["b"].tolist() == ["baz", "qux"]
        assert result["n"].tolist() == [1, 2]


class TestStandardizeCaseHttpLifecycle:
    """End-to-end HTTP tests for preview, commit, undo, redo, and error responses."""

    def test_http_preview_commit_undo_redo(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,country,city\n1,usa,new york\n2,USA,LOS ANGELES\n3,Usa,chIcAgO\n"
        files = {"file": ("places.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "Case Project", "projectDescription": "Case standardization test"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "standardizeCase",
            "standardize_case_params": {
                "column": "country",
                "case_type": "upper",
            },
        }

        # Step 1: Preview mode does not persist changes
        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        country_idx = preview_resp.json()["columns"].index("country")
        assert [row[country_idx] for row in preview_resp.json()["rows"]] == ["USA", "USA", "USA"]

        uncommitted = client.get(f"/projects/get/{project_id}").json()
        assert [row[country_idx] for row in uncommitted["rows"]] == ["usa", "USA", "Usa"]

        # Step 2: Commit transformation
        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        committed = client.get(f"/projects/get/{project_id}").json()
        assert [row[country_idx] for row in committed["rows"]] == ["USA", "USA", "USA"]

        # Step 3: Undo restores original casing
        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        undone = client.get(f"/projects/get/{project_id}").json()
        assert [row[country_idx] for row in undone["rows"]] == ["usa", "USA", "Usa"]

        # Step 4: Redo re-applies casing standardization
        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        redone = client.get(f"/projects/get/{project_id}").json()
        assert [row[country_idx] for row in redone["rows"]] == ["USA", "USA", "USA"]

    def test_http_missing_params_returns_400(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,Alice\n"
        files = {"file": ("names.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "Missing Params", "projectDescription": "test"},
        )
        project_id = upload_resp.json()["project_id"]

        resp = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "standardizeCase"},
        )
        assert resp.status_code == 400
        assert "Standardize case parameters required" in resp.json()["detail"]

    def test_http_numeric_column_returns_400(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,Alice\n2,Bob\n"
        files = {"file": ("nums.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "Numeric Guard", "projectDescription": "test"},
        )
        project_id = upload_resp.json()["project_id"]

        resp = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "standardizeCase",
                "standardize_case_params": {"column": "id", "case_type": "lower"},
            },
        )
        assert resp.status_code == 400
        assert "not a text column" in resp.json()["detail"]
