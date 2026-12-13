"""Tests for the text pattern cleaning and capitalization transformation (textTransform).

Verifies alphanumeric_only and capitalize modes (complementing standardizeCase),
along with missing value preservation, column collision prevention,
pipeline replay, and full transactional HTTP lifecycle.
"""

import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import (
    OperationType,
    TextTransformCase,
    TextTransformParams,
)
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_summary,
    text_transform,
)


@pytest.fixture
def sample_text_df() -> pd.DataFrame:
    """Fixture providing diverse text samples for pattern and capitalization testing."""
    return pd.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "raw_text": ["hello WORLD!", "Data-Loom 2026", "mIxEd_CaSe text", "already clean"],
        }
    )


class TestTextTransformModes:
    """Test suite for pattern filtering and capitalization modes."""

    def test_capitalize_transformation(self, sample_text_df: pd.DataFrame):
        """Verify capitalize mode capitalizes the first character and lowercases the rest."""
        cap_res = text_transform(sample_text_df, column="raw_text", mode="capitalize")
        assert cap_res["raw_text"].iloc[0] == "Hello world!"
        assert cap_res["raw_text"].iloc[1] == "Data-loom 2026"

    def test_alphanumeric_only_filter(self):
        """Verify alphanumeric_only strips punctuation and symbols while retaining spaces."""
        df = pd.DataFrame({"text": ["Hello, World! #2026", "user@domain.com", "$100.50 [test]"]})
        result = text_transform(df, column="text", mode="alphanumeric_only")
        assert result["text"].iloc[0] == "Hello World 2026"
        assert result["text"].iloc[1] == "userdomaincom"
        assert result["text"].iloc[2] == "10050 test"

    def test_output_column_preserves_original(self, sample_text_df: pd.DataFrame):
        """Verify specifying output_column preserves original text column intact."""
        result = text_transform(sample_text_df, column="raw_text", mode="alphanumeric_only", output_column="text_clean")
        assert "text_clean" in result.columns
        assert result["raw_text"].iloc[0] == "hello WORLD!"
        assert result["text_clean"].iloc[0] == "hello WORLD"

    def test_preserves_missing_values(self):
        """Verify NaN / None values remain missing without raising TypeError."""
        df = pd.DataFrame({"text": ["hello!", None, float("nan"), "world?"]})
        result = text_transform(df, column="text", mode="alphanumeric_only")
        assert result["text"].iloc[0] == "hello"
        assert pd.isna(result["text"].iloc[1])
        assert pd.isna(result["text"].iloc[2])
        assert result["text"].iloc[3] == "world"


class TestGuardrailsAndEdgeCases:
    """Test suite for boundary safety, missing inputs, and collision guards."""

    def test_missing_column_raises_error(self, sample_text_df: pd.DataFrame):
        """Verify referencing non-existent column raises TransformationError."""
        with pytest.raises(TransformationError, match="Column 'non_existent' not found"):
            text_transform(sample_text_df, column="non_existent", mode="alphanumeric_only")

    def test_unknown_mode_raises_error(self, sample_text_df: pd.DataFrame):
        """Verify invalid or redundant modes raise TransformationError with supported modes list."""
        for mode in ("invalid_mode", "lower", "upper", "title"):
            with pytest.raises(TransformationError, match="Unknown text transform mode"):
                text_transform(sample_text_df, column="raw_text", mode=mode)

    def test_output_column_collision_rejected(self, sample_text_df: pd.DataFrame):
        """Verify output_column colliding with existing column raises TransformationError."""
        with pytest.raises(TransformationError, match="already exists"):
            text_transform(sample_text_df, column="raw_text", output_column="id")

    def test_output_column_same_as_input_column_allowed(self, sample_text_df: pd.DataFrame):
        """Verify explicit in-place replacement using input column name succeeds."""
        result = text_transform(sample_text_df, column="raw_text", mode="capitalize", output_column="raw_text")
        assert result["raw_text"].iloc[0] == "Hello world!"

    def test_non_text_columns_rejected(self):
        """Verify numeric and boolean columns raise TransformationError."""
        df = pd.DataFrame({"num": [1, 2, 3], "flag": [True, False, True]})
        with pytest.raises(TransformationError, match="not a text column"):
            text_transform(df, column="num", mode="alphanumeric_only")
        with pytest.raises(TransformationError, match="not a text column"):
            text_transform(df, column="flag", mode="capitalize")

    def test_empty_dataframe_schema_deterministic(self):
        """Verify empty DataFrame returns deterministic schema with target column added."""
        df = pd.DataFrame({"text": pd.Series([], dtype=str)})
        result = text_transform(df, column="text", mode="alphanumeric_only", output_column="text_clean")
        assert "text_clean" in result.columns
        assert len(result) == 0
        assert list(result.columns) == ["text", "text_clean"]

    def test_all_null_column_preserved(self):
        """Verify all-null column returns without raising not-a-text-column error."""
        df = pd.DataFrame({"empty": [None, None, float("nan")]})
        result = text_transform(df, column="empty", mode="alphanumeric_only")
        assert result["empty"].isna().all()

    def test_whitespace_in_column_name_in_place_replace(self):
        """Verify output_column equal to stripped input column replaces in place."""
        df = pd.DataFrame({"  name  ": ["alice!", "bob?"]})
        result = text_transform(df, column="name", mode="alphanumeric_only", output_column="name")
        assert list(result.columns) == ["  name  "]
        assert result["  name  "].tolist() == ["alice", "bob"]

    def test_whitespace_output_column_rejected(self, sample_text_df: pd.DataFrame):
        """Verify blank or whitespace output_column is rejected."""
        with pytest.raises(TransformationError, match="output_column must not be empty"):
            text_transform(sample_text_df, column="raw_text", output_column="   ")

    def test_datetime_column_rejected(self):
        """Verify datetime columns are rejected."""
        df = pd.DataFrame({"dt": pd.to_datetime(["2026-01-01", "2026-02-01"])})
        with pytest.raises(TransformationError, match="not a text column"):
            text_transform(df, column="dt", mode="alphanumeric_only")

    def test_timedelta_column_rejected(self):
        """Verify timedelta columns are rejected instead of being rewritten as object text."""
        df = pd.DataFrame({"duration": pd.to_timedelta(["1 days", "2 days 03:00:00"])})
        for mode in ("alphanumeric_only", "capitalize"):
            with pytest.raises(TransformationError, match="not a text column"):
                text_transform(df, column="duration", mode=mode)

        # The guard must reject before any copy is written, so the input keeps its dtype and values.
        assert pd.api.types.is_timedelta64_dtype(df["duration"])
        assert df["duration"].tolist() == pd.to_timedelta(["1 days", "2 days 03:00:00"]).tolist()

    def test_alphanumeric_only_strips_underscore(self):
        """Verify alphanumeric_only strips underscores as non-alphanumeric characters."""
        df = pd.DataFrame({"text": ["user_name_123!#", "hello_world"]})
        result = text_transform(df, column="text", mode="alphanumeric_only")
        assert result["text"].tolist() == ["username123", "helloworld"]

    def test_output_column_whitespace_collision_rejected(self):
        """Verify output_column collision check normalizes whitespace."""
        df = pd.DataFrame({"txt": ["a", "b"], "target ": ["c", "d"]})
        with pytest.raises(TransformationError, match="already exists"):
            text_transform(df, column="txt", output_column="target")

    def test_pydantic_schema_validation(self):
        """Verify Pydantic schema parses and validates parameters."""
        params = TextTransformParams(column="raw_text", mode=TextTransformCase.alphanumeric_only, output_column="out")
        assert params.column == "raw_text"
        assert params.mode == TextTransformCase.alphanumeric_only


class TestPipelineAndHttpLifecycle:
    """Test suite for pipeline registry integration and HTTP lifecycle."""

    def test_transformation_registry_spec(self):
        """Verify textTransform registry spec is configured as reusable."""
        spec = TRANSFORMATION_REGISTRY.get(OperationType.textTransform)
        assert spec is not None
        assert spec.func == "text_transform"
        assert spec.reusable is True

        payload = {"text_transform_params": {"column": "name", "mode": "alphanumeric_only", "output_column": "clean"}}
        args = spec.build_args(payload)
        assert args == ("name", "alphanumeric_only", "clean")

    def test_pipeline_replay_apply_logged_transformation(self, sample_text_df: pd.DataFrame):
        """Verify apply_logged_transformation re-applies text transformation cleanly."""
        details = {"text_transform_params": {"column": "raw_text", "mode": "capitalize"}}
        result = apply_logged_transformation(sample_text_df, OperationType.textTransform, details)
        assert result["raw_text"].iloc[0] == "Hello world!"

    def test_operation_summary_formatting(self):
        """Verify operation_summary outputs clean human-readable parameter summary."""
        details = {"text_transform_params": {"column": "city", "mode": "alphanumeric_only"}}
        summary = operation_summary(OperationType.textTransform, details)
        assert "column: city" in summary
        assert "mode: alphanumeric_only" in summary

    def test_http_transform_endpoint_preview_and_commit(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """Verify full HTTP lifecycle: preview mode, commit persistence, undo, and redo."""
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,alice_smith!\n2,BOB-JONES?\n"
        files = {"file": ("people.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "Text Project", "projectDescription": "Pattern cleaning test"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        transform_payload = {
            "operation_type": "textTransform",
            "text_transform_params": {
                "column": "name",
                "mode": "alphanumeric_only",
            },
        }

        # Step 1: Preview mode (uncommitted)
        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=transform_payload,
        )
        assert preview_resp.status_code == 200
        name_idx = preview_resp.json()["columns"].index("name")
        assert preview_resp.json()["rows"][0][name_idx] == "alicesmith"
        assert preview_resp.json()["rows"][1][name_idx] == "BOBJONES"

        # Step 2: Verify project remains uncommitted
        get_uncommitted = client.get(f"/projects/get/{project_id}")
        assert get_uncommitted.json()["rows"][0][name_idx] == "alice_smith!"

        # Step 3: Commit transformation
        commit_resp = client.post(f"/projects/{project_id}/transform", json=transform_payload)
        assert commit_resp.status_code == 200
        get_committed = client.get(f"/projects/get/{project_id}")
        assert get_committed.json()["rows"][0][name_idx] == "alicesmith"

        # Step 4: Undo transformation
        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        get_undone = client.get(f"/projects/get/{project_id}")
        assert get_undone.json()["rows"][0][name_idx] == "alice_smith!"

        # Step 5: Redo transformation
        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        get_redone = client.get(f"/projects/get/{project_id}")
        assert get_redone.json()["rows"][0][name_idx] == "alicesmith"

    def test_http_timedelta_column_returns_400(self, client: TestClient):
        """Verify a timedelta column is rejected with a 400 instead of a 200 that flips it to object."""
        df = pd.DataFrame({"duration": pd.to_timedelta(["1 days", "2 days 03:00:00"])})
        buffer = io.BytesIO()
        df.to_parquet(buffer)

        upload_resp = client.post(
            "/projects/upload",
            files={"file": ("durations.parquet", buffer.getvalue(), "application/octet-stream")},
            data={"projectName": "Timedelta Project", "projectDescription": "Dtype guard"},
        )
        assert upload_resp.status_code == 200, upload_resp.text
        project_id = upload_resp.json()["project_id"]

        transform_resp = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "textTransform",
                "text_transform_params": {"column": "duration", "mode": "alphanumeric_only"},
            },
        )
        assert transform_resp.status_code == 400, transform_resp.text
        assert "not a text column" in transform_resp.json()["detail"]
