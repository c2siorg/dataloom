"""Tests for the coalesceCols transformation."""

import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import CoalesceColsParams, OperationType
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    coalesce_cols,
    operation_summary,
)


class TestCoalesceCols:
    """Unit tests for left-to-right column coalescing."""

    def test_coalesce_three_columns_preserves_sources(self):
        df = pd.DataFrame(
            {
                "primary": ["a@x.com", None, None, None],
                "secondary": ["b@x.com", "b2@x.com", None, None],
                "fallback": ["c@x.com", "c2@x.com", "c3@x.com", None],
            }
        )
        res = coalesce_cols(df, columns=["primary", "secondary", "fallback"], output_column="email")
        assert list(res.columns) == ["primary", "secondary", "fallback", "email"]
        assert res["email"].iloc[0] == "a@x.com"
        assert res["email"].iloc[1] == "b2@x.com"
        assert res["email"].iloc[2] == "c3@x.com"
        assert pd.isna(res["email"].iloc[3])

    def test_coalesce_drop_source_columns(self):
        df = pd.DataFrame({"id": [1, 2], "a": [10.0, None], "b": [20.0, 30.0]})
        res = coalesce_cols(df, columns=["a", "b"], output_column="merged", drop_source_columns=True)
        assert list(res.columns) == ["id", "merged"]
        assert res["merged"].tolist() == [10.0, 30.0]

    def test_coalesce_overwrite_source_when_dropped(self):
        df = pd.DataFrame({"a": [1.0, None], "b": [2.0, 5.0]})
        res = coalesce_cols(df, columns=["a", "b"], output_column="a", drop_source_columns=True)
        assert list(res.columns) == ["a"]
        assert res["a"].tolist() == [1.0, 5.0]

    def test_empty_dataframe_deterministic(self):
        df = pd.DataFrame({"a": pd.Series([], dtype=float), "b": pd.Series([], dtype=float)})
        res = coalesce_cols(df, columns=["a", "b"], output_column="c")
        assert list(res.columns) == ["a", "b", "c"]
        assert len(res) == 0


class TestCoalesceGuardrails:
    """Validation and error-handling tests for coalesceCols."""

    def test_exact_source_does_not_drop_a_similar_header(self):
        df = pd.DataFrame({"city": ["Paris", None], "city ": ["A", "B"], "fallback": ["C", "D"]})
        result = coalesce_cols(df, ["city", "fallback"], "result", drop_source_columns=True)
        assert result.to_dict("list") == {"city ": ["A", "B"], "result": ["Paris", "D"]}
        with pytest.raises(TransformationError, match="ambiguous"):
            coalesce_cols(df, [" city", "fallback"], "result")
        with pytest.raises(TransformationError, match="already exists"):
            coalesce_cols(df, ["city ", "fallback"], "city", drop_source_columns=True)

    def test_missing_column_raises(self):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        with pytest.raises(TransformationError, match="not found"):
            coalesce_cols(df, columns=["a", "missing"], output_column="c")

    def test_fewer_than_two_columns_raises(self):
        df = pd.DataFrame({"a": [1, 2]})
        with pytest.raises(TransformationError, match="At least 2 columns"):
            coalesce_cols(df, columns=["a"], output_column="c")

    def test_duplicate_columns_raises(self):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        with pytest.raises(TransformationError, match="Duplicate column"):
            coalesce_cols(df, columns=["a", "a"], output_column="c")

    def test_output_column_collision_raises(self):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4], "c": [5, 6]})
        with pytest.raises(TransformationError, match="already exists"):
            coalesce_cols(df, columns=["a", "b"], output_column="c")

    def test_blank_output_column_raises(self):
        df = pd.DataFrame({"a": [1], "b": [2]})
        with pytest.raises(TransformationError, match="must not be empty"):
            coalesce_cols(df, columns=["a", "b"], output_column="   ")

    def test_pydantic_schema(self):
        params = CoalesceColsParams(columns=["a", "b"], output_column=" c ", drop_source_columns=True)
        assert params.output_column == "c"
        assert params.drop_source_columns is True


class TestCoalesceRegistryAndHttp:
    """Registry replay and HTTP lifecycle tests."""

    def test_registry_spec_and_replay(self):
        spec = TRANSFORMATION_REGISTRY.get(OperationType.coalesceCols)
        assert spec is not None
        assert spec.func == "coalesce_cols"
        assert spec.reusable is True

        df = pd.DataFrame({"a": [None, "x"], "b": ["y", "z"]})
        details = {"coalesce_cols_params": {"columns": ["a", "b"], "output_column": "out"}}
        res = apply_logged_transformation(df, OperationType.coalesceCols, details)
        assert res["out"].tolist() == ["y", "x"]
        assert "output_column: out" in operation_summary(OperationType.coalesceCols, details)

    def test_http_preview_commit_undo_redo(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,phone1,phone2\n1,111,\n2,,222\n"
        upload = client.post(
            "/projects/upload",
            files={"file": ("contacts.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
            data={"projectName": "Coalesce Test", "projectDescription": "test"},
        )
        assert upload.status_code == 200
        project_id = upload.json()["project_id"]

        payload = {
            "operation_type": "coalesceCols",
            "coalesce_cols_params": {
                "columns": ["phone1", "phone2"],
                "output_column": "phone",
                "drop_source_columns": False,
            },
        }
        prev = client.post(f"/projects/{project_id}/transform", params={"preview": "true"}, json=payload)
        assert prev.status_code == 200
        assert "phone" in prev.json()["columns"]

        commit = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit.status_code == 200
        assert "phone" in client.get(f"/projects/get/{project_id}").json()["columns"]

        assert client.post(f"/projects/{project_id}/undo").status_code == 200
        assert "phone" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        assert client.post(f"/projects/{project_id}/redo").status_code == 200
        assert "phone" in client.get(f"/projects/get/{project_id}").json()["columns"]
