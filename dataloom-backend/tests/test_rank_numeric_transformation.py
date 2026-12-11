"""Tests for rankNumeric transformation."""

import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import OperationType, RankMethod, RankNaOption, RankNumericParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_summary,
    rank_numeric,
)


@pytest.fixture
def sample_rank_df() -> pd.DataFrame:
    """Provide a sample DataFrame with duplicate values for tie-breaking tests."""
    return pd.DataFrame({"id": [1, 2, 3, 4], "score": [10.0, 20.0, 20.0, 30.0]})


class TestRankNumericCore:
    """Test suite for rank_numeric tie-breaking, ordering, and percentiles."""

    def test_consecutive_large_integers_do_not_tie(self):
        df = pd.DataFrame({"score": [2**53 + 1, 2**53]})
        assert rank_numeric(df, "score")["score_rank"].tolist() == [2.0, 1.0]
        assert rank_numeric(df, "score", pct=True)["score_pct_rank"].tolist() == [1.0, 0.5]

    def test_default_average_ascending_rank(self, sample_rank_df: pd.DataFrame):
        """Verify default rank uses average tie-breaking in ascending order."""
        res = rank_numeric(sample_rank_df, column="score")
        assert "score_rank" in res.columns
        assert res["score_rank"].tolist() == [1.0, 2.5, 2.5, 4.0]

    def test_tie_breaking_methods_and_descending(self, sample_rank_df: pd.DataFrame):
        """Verify dense, min, max, and first tie-breaking methods with descending order."""
        res_dense = rank_numeric(sample_rank_df, column="score", method="dense", ascending=False)
        assert res_dense["score_rank"].tolist() == [3, 2, 2, 1]
        assert res_dense["score_rank"].dtype == "Int64"

        res_min = rank_numeric(sample_rank_df, column="score", method="min")
        assert res_min["score_rank"].tolist() == [1, 2, 2, 4]

        res_max = rank_numeric(sample_rank_df, column="score", method="max")
        assert res_max["score_rank"].tolist() == [1, 3, 3, 4]

        res_first = rank_numeric(sample_rank_df, column="score", method="first")
        assert res_first["score_rank"].tolist() == [1, 2, 3, 4]

    def test_percentile_ranking(self, sample_rank_df: pd.DataFrame):
        """Verify pct=True produces percentile ranks and uses _pct_rank suffix."""
        res = rank_numeric(sample_rank_df, column="score", pct=True)
        assert "score_pct_rank" in res.columns
        assert np.allclose(res["score_pct_rank"].tolist(), [0.25, 0.625, 0.625, 1.0])

    def test_na_option_handling_and_in_place(self):
        """Verify na_option keep/top/bottom and in-place overwrite."""
        df_na = pd.DataFrame({"score": [10.0, np.nan, 30.0]})

        res_keep = rank_numeric(df_na, column="score", method="dense", na_option="keep")
        assert res_keep["score_rank"].iloc[0] == 1
        assert pd.isna(res_keep["score_rank"].iloc[1])
        assert res_keep["score_rank"].iloc[2] == 2

        res_top = rank_numeric(df_na, column="score", method="dense", na_option="top")
        assert res_top["score_rank"].tolist() == [2, 1, 3]

        res_bottom = rank_numeric(df_na, column="score", method="dense", na_option="bottom", output_column="score")
        assert list(res_bottom.columns) == ["score"]
        assert res_bottom["score"].tolist() == [1, 3, 2]

    def test_numeric_string_coercion_and_empty_df(self):
        """Verify numeric string columns are coerced and empty DataFrames preserve columns."""
        df_str = pd.DataFrame({"score": ["10", "30", "20"]})
        res = rank_numeric(df_str, column="score", method="dense")
        assert res["score_rank"].tolist() == [1, 3, 2]

        empty_df = pd.DataFrame({"score": pd.Series([], dtype=float)})
        res_empty = rank_numeric(empty_df, column="score", method="dense")
        assert "score_rank" in res_empty.columns
        assert len(res_empty) == 0


class TestRankNumericValidation:
    """Test suite for rank_numeric validation and error handling."""

    def test_missing_column_and_invalid_options_raise(self, sample_rank_df: pd.DataFrame):
        """Verify missing column, unknown method, and unknown na_option raise TransformationError."""
        with pytest.raises(TransformationError, match="not found"):
            rank_numeric(sample_rank_df, column="missing")

        with pytest.raises(TransformationError, match="Unknown rank method"):
            rank_numeric(sample_rank_df, column="score", method="invalid")

        with pytest.raises(TransformationError, match="Unknown na_option"):
            rank_numeric(sample_rank_df, column="score", na_option="middle")

    def test_rejects_boolean_temporal_and_text_columns(self):
        """Verify boolean, datetime, timedelta, and non-numeric text columns are rejected."""
        for df_bad, col, msg in [
            (pd.DataFrame({"b": [True, False]}), "b", "not a numeric column"),
            (pd.DataFrame({"d": pd.to_datetime(["2024-01-01", "2024-01-02"])}), "d", "not a numeric column"),
            (pd.DataFrame({"t": pd.to_timedelta(["1D", "2D"])}), "t", "not a numeric column"),
            (pd.DataFrame({"s": ["abc", "def"]}), "s", "non-numeric"),
        ]:
            with pytest.raises(TransformationError, match=msg):
                rank_numeric(df_bad, column=col)

    def test_output_column_collision_and_blank_raises(self, sample_rank_df: pd.DataFrame):
        """Verify output_column collision and blank strings raise TransformationError."""
        with pytest.raises(TransformationError, match="already exists"):
            rank_numeric(sample_rank_df, column="score", output_column="id")

        with pytest.raises(TransformationError, match="empty"):
            rank_numeric(sample_rank_df, column="score", output_column="   ")

        df_dup = pd.DataFrame({"score": [1.0, 2.0], "score_rank": [1, 2]})
        with pytest.raises(TransformationError, match="already exists"):
            rank_numeric(df_dup, column="score")

    def test_pydantic_schema_validation(self):
        """Verify Pydantic schema validation for RankNumericParams."""
        params = RankNumericParams(
            column="score",
            method=RankMethod.dense,
            ascending=False,
            pct=False,
            na_option=RankNaOption.bottom,
        )
        assert params.method == RankMethod.dense
        assert params.na_option == RankNaOption.bottom


class TestPipelineAndHttpLifecycle:
    """Test suite for registry integration, replay, and HTTP lifecycle."""

    def test_transformation_registry_spec(self):
        """Verify rankNumeric registry spec is configured as reusable."""
        spec = TRANSFORMATION_REGISTRY.get(OperationType.rankNumeric)
        assert spec is not None
        assert spec.func == "rank_numeric"
        assert spec.reusable is True

        payload = {
            "rank_numeric_params": {
                "column": "score",
                "method": "dense",
                "ascending": False,
                "pct": True,
                "na_option": "bottom",
                "output_column": "pct",
            }
        }
        assert spec.build_args(payload) == ("score", "dense", False, True, "bottom", "pct")

    def test_pipeline_replay_apply_logged_transformation(self, sample_rank_df: pd.DataFrame):
        """Verify apply_logged_transformation replays rankNumeric cleanly."""
        details = {"rank_numeric_params": {"column": "score", "method": "dense"}}
        result = apply_logged_transformation(sample_rank_df, OperationType.rankNumeric, details)
        assert result["score_rank"].tolist() == [1, 2, 2, 3]

    def test_operation_summary_formatting(self):
        """Verify operation_summary renders rankNumeric parameters cleanly."""
        details = {"rank_numeric_params": {"column": "score", "method": "dense", "ascending": False}}
        summary = operation_summary(OperationType.rankNumeric, details)
        assert "column: score" in summary
        assert "method: dense" in summary

    def test_http_transform_endpoint_preview_and_commit(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """Verify full HTTP lifecycle: preview, commit, undo, and redo."""
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,score\n1,10.0\n2,30.0\n3,20.0\n"
        files = {"file": ("rank.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "Rank Project", "projectDescription": "Rank numeric test"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "rankNumeric",
            "rank_numeric_params": {
                "column": "score",
                "method": "dense",
                "ascending": False,
                "output_column": "rank_desc",
            },
        }

        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        idx = preview_resp.json()["columns"].index("rank_desc")
        assert [row[idx] for row in preview_resp.json()["rows"]] == [3, 1, 2]

        assert "rank_desc" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        assert "rank_desc" in client.get(f"/projects/get/{project_id}").json()["columns"]

        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        assert "rank_desc" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        assert "rank_desc" in client.get(f"/projects/get/{project_id}").json()["columns"]
