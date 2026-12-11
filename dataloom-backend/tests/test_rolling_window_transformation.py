"""Tests for rollingWindow transformation."""

import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import OperationType, RollingAggFunc, RollingWindowParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_summary,
    rolling_window,
)


@pytest.fixture
def sample_rolling_df() -> pd.DataFrame:
    """Provide a sample DataFrame with numeric values."""
    return pd.DataFrame({"id": [1, 2, 3, 4, 5], "val": [10.0, 20.0, 30.0, 40.0, 50.0]})


class TestRollingWindowCore:
    """Test suite for rolling_window transformations."""

    @pytest.mark.parametrize("func", ["cummin", "cummax"])
    def test_cumulative_extrema_keep_large_integers(self, func):
        first = 2**53 + 1
        df = pd.DataFrame({"n": [first, first - 1, first + 2]})
        result = rolling_window(df, column="n", func=func)
        expected = [first, first, first + 2] if func == "cummax" else [first, first - 1, first - 1]
        assert result[f"n_{func}"].tolist() == expected

    def test_rolling_mean_default(self, sample_rolling_df: pd.DataFrame):
        """Verify rolling mean with default window_size=3 creates val_mean column."""
        result = rolling_window(sample_rolling_df, column="val", func="mean", window_size=3)
        assert "val_mean" in result.columns
        assert pd.isna(result["val_mean"].iloc[0])
        assert pd.isna(result["val_mean"].iloc[1])
        assert np.allclose(result["val_mean"].iloc[2:].tolist(), [20.0, 30.0, 40.0])

    def test_rolling_sum_and_min_periods(self, sample_rolling_df: pd.DataFrame):
        """Verify rolling sum with min_periods=1 computes partial leading windows."""
        result = rolling_window(
            sample_rolling_df,
            column="val",
            func="sum",
            window_size=3,
            min_periods=1,
            output_column="rolling_sum",
        )
        assert result["rolling_sum"].tolist() == [10.0, 30.0, 60.0, 90.0, 120.0]

    def test_rolling_min_max_std_median(self, sample_rolling_df: pd.DataFrame):
        """Verify min, max, std, and median rolling aggregations."""
        res_min = rolling_window(sample_rolling_df, column="val", func="min", window_size=2)
        assert np.allclose(res_min["val_min"].iloc[1:].tolist(), [10.0, 20.0, 30.0, 40.0])

        res_max = rolling_window(sample_rolling_df, column="val", func="max", window_size=2)
        assert np.allclose(res_max["val_max"].iloc[1:].tolist(), [20.0, 30.0, 40.0, 50.0])

        res_median = rolling_window(sample_rolling_df, column="val", func="median", window_size=3)
        assert np.allclose(res_median["val_median"].iloc[2:].tolist(), [20.0, 30.0, 40.0])

        res_std = rolling_window(sample_rolling_df, column="val", func="std", window_size=2)
        assert np.allclose(res_std["val_std"].iloc[1:].tolist(), [np.std([10.0, 20.0], ddof=1)] * 4)

    def test_rolling_center_alignment(self, sample_rolling_df: pd.DataFrame):
        """Verify center=True centers the rolling window on each row."""
        result = rolling_window(sample_rolling_df, column="val", func="mean", window_size=3, center=True)
        assert pd.isna(result["val_mean"].iloc[0])
        assert np.allclose(result["val_mean"].iloc[1:4].tolist(), [20.0, 30.0, 40.0])
        assert pd.isna(result["val_mean"].iloc[4])

    def test_cumulative_functions(self, sample_rolling_df: pd.DataFrame):
        """Verify cumulative sum, max, and min aggregations."""
        res_sum = rolling_window(sample_rolling_df, column="val", func="cumsum")
        assert res_sum["val_cumsum"].tolist() == [10.0, 30.0, 60.0, 100.0, 150.0]

        df_mixed = pd.DataFrame({"val": [5.0, 2.0, 8.0, 1.0]})
        res_max = rolling_window(df_mixed, column="val", func="cummax")
        assert res_max["val_cummax"].tolist() == [5.0, 5.0, 8.0, 8.0]

        res_min = rolling_window(df_mixed, column="val", func="cummin")
        assert res_min["val_cummin"].tolist() == [5.0, 2.0, 2.0, 1.0]

    def test_in_place_overwrite(self, sample_rolling_df: pd.DataFrame):
        """Verify passing output_column equal to column overwrites in-place."""
        result = rolling_window(sample_rolling_df, column="val", func="cumsum", output_column="val")
        assert list(result.columns) == ["id", "val"]
        assert result["val"].tolist() == [10.0, 30.0, 60.0, 100.0, 150.0]

    def test_preserves_nan_and_handles_empty_df(self):
        """Verify NaNs are preserved and empty DataFrames return expected columns."""
        df_nan = pd.DataFrame({"val": [1.0, np.nan, 3.0, 4.0]})
        res = rolling_window(df_nan, column="val", func="cumsum")
        assert res["val_cumsum"].iloc[0] == 1.0
        assert pd.isna(res["val_cumsum"].iloc[1])
        assert res["val_cumsum"].iloc[2] == 4.0
        assert res["val_cumsum"].iloc[3] == 8.0

        empty_df = pd.DataFrame({"val": pd.Series([], dtype=float)})
        res_empty = rolling_window(empty_df, column="val", func="mean", window_size=3)
        assert "val_mean" in res_empty.columns
        assert len(res_empty) == 0

    def test_numeric_string_coercion(self):
        """Verify string columns containing valid numbers are coerced cleanly."""
        df_str = pd.DataFrame({"val": ["10", "20", "30"]})
        res = rolling_window(df_str, column="val", func="cumsum")
        assert res["val_cumsum"].tolist() == [10.0, 30.0, 60.0]


class TestRollingWindowValidation:
    """Test suite for error handling and validation."""

    def test_missing_column_raises(self, sample_rolling_df: pd.DataFrame):
        """Verify missing column raises TransformationError."""
        with pytest.raises(TransformationError, match="not found"):
            rolling_window(sample_rolling_df, column="missing")

    def test_unknown_function_raises(self, sample_rolling_df: pd.DataFrame):
        """Verify unknown aggregation function raises TransformationError."""
        with pytest.raises(TransformationError, match="Unknown rolling function"):
            rolling_window(sample_rolling_df, column="val", func="invalid_func")

    def test_invalid_window_size_and_min_periods_raises(self, sample_rolling_df: pd.DataFrame):
        """Verify invalid window_size and min_periods > window_size raise TransformationError."""
        with pytest.raises(TransformationError, match="window_size"):
            rolling_window(sample_rolling_df, column="val", window_size=0)

        with pytest.raises(TransformationError, match="min_periods"):
            rolling_window(sample_rolling_df, column="val", window_size=2, min_periods=5)

    def test_rejects_boolean_temporal_and_text_columns(self):
        """Verify boolean, datetime, timedelta, and non-numeric text columns are rejected."""
        df_bool = pd.DataFrame({"flag": [True, False, True]})
        with pytest.raises(TransformationError, match="not a numeric column"):
            rolling_window(df_bool, column="flag")

        df_dt = pd.DataFrame({"ts": pd.to_datetime(["2024-01-01", "2024-01-02"])})
        with pytest.raises(TransformationError, match="not a numeric column"):
            rolling_window(df_dt, column="ts")

        df_td = pd.DataFrame({"dur": pd.to_timedelta(["1D", "2D"])})
        with pytest.raises(TransformationError, match="not a numeric column"):
            rolling_window(df_td, column="dur")

        df_txt = pd.DataFrame({"txt": ["abc", "def"]})
        with pytest.raises(TransformationError, match="non-numeric"):
            rolling_window(df_txt, column="txt")

    def test_output_column_collision_and_blank_raises(self, sample_rolling_df: pd.DataFrame):
        """Verify output_column collision and blank strings raise TransformationError."""
        with pytest.raises(TransformationError, match="already exists"):
            rolling_window(sample_rolling_df, column="val", output_column="id")

        with pytest.raises(TransformationError, match="empty"):
            rolling_window(sample_rolling_df, column="val", output_column="   ")

        df_col_exists = pd.DataFrame({"val": [1.0, 2.0], "val_mean": [0.0, 0.0]})
        with pytest.raises(TransformationError, match="already exists"):
            rolling_window(df_col_exists, column="val", func="mean")

    def test_pydantic_schema_validation(self):
        """Verify Pydantic schema validation for RollingWindowParams."""
        params = RollingWindowParams(column="val", func=RollingAggFunc.mean, window_size=5, min_periods=2)
        assert params.window_size == 5
        assert params.min_periods == 2

        with pytest.raises(ValueError, match="min_periods"):
            RollingWindowParams(column="val", window_size=3, min_periods=4)


class TestPipelineAndHttpLifecycle:
    """Test suite for registry integration, replay, and HTTP lifecycle."""

    def test_transformation_registry_spec(self):
        """Verify rollingWindow registry spec is configured as reusable."""
        spec = TRANSFORMATION_REGISTRY.get(OperationType.rollingWindow)
        assert spec is not None
        assert spec.func == "rolling_window"
        assert spec.reusable is True

        payload = {
            "rolling_window_params": {
                "column": "v",
                "func": "sum",
                "window_size": 4,
                "min_periods": 2,
                "center": True,
                "output_column": "v_sum",
            }
        }
        assert spec.build_args(payload) == ("v", "sum", 4, 2, True, "v_sum")

    def test_pipeline_replay_apply_logged_transformation(self, sample_rolling_df: pd.DataFrame):
        """Verify apply_logged_transformation replays rollingWindow cleanly."""
        details = {"rolling_window_params": {"column": "val", "func": "cumsum"}}
        result = apply_logged_transformation(sample_rolling_df, OperationType.rollingWindow, details)
        assert result["val_cumsum"].tolist() == [10.0, 30.0, 60.0, 100.0, 150.0]

    def test_operation_summary_formatting(self):
        """Verify operation_summary renders rollingWindow parameters cleanly."""
        details = {"rolling_window_params": {"column": "price", "func": "mean", "window_size": 7}}
        summary = operation_summary(OperationType.rollingWindow, details)
        assert "column: price" in summary
        assert "window_size: 7" in summary

    def test_http_transform_endpoint_preview_and_commit(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """Verify full HTTP lifecycle: preview, commit, undo, and redo."""
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,score\n1,10.0\n2,20.0\n3,30.0\n"
        files = {"file": ("rolling.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "Rolling Project", "projectDescription": "Rolling window test"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "rollingWindow",
            "rolling_window_params": {
                "column": "score",
                "func": "cumsum",
                "output_column": "score_cum",
            },
        }

        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        cum_idx = preview_resp.json()["columns"].index("score_cum")
        assert [row[cum_idx] for row in preview_resp.json()["rows"]] == [10.0, 30.0, 60.0]

        get_uncommitted = client.get(f"/projects/get/{project_id}")
        assert "score_cum" not in get_uncommitted.json()["columns"]

        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        assert "score_cum" in client.get(f"/projects/get/{project_id}").json()["columns"]

        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        assert "score_cum" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        assert "score_cum" in client.get(f"/projects/get/{project_id}").json()["columns"]

    def test_cumulative_allows_min_periods_exceeding_window_size(self):
        from app.schemas import RollingWindowParams

        params = RollingWindowParams(column="score", func="cumsum", window_size=3, min_periods=5)
        assert params.min_periods == 5
        df = pd.DataFrame({"score": [1.0, 2.0, 3.0]})
        res = rolling_window(df, "score", func="cumsum", window_size=3, min_periods=5)
        assert res["score_cumsum"].tolist() == [1.0, 3.0, 6.0]
