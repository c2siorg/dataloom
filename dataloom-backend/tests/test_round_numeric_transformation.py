"""Tests for the roundNumeric transformation."""

import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import OperationType, RoundingMode, RoundNumericParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_summary,
    round_numeric,
)


class TestRoundNumericModes:
    """Unit tests for round, floor, ceil, and trunc modes."""

    def test_round_decimals_in_place_and_output_column(self):
        df = pd.DataFrame({"val": [1.2345, -2.6789, 3.5, None]})
        res = round_numeric(df, column="val", mode="round", decimals=2)
        assert np.allclose(res["val"].dropna().tolist(), [1.23, -2.68, 3.5])
        assert pd.isna(res["val"].iloc[3])

        res_out = round_numeric(df, column="val", mode="round", decimals=0, output_column="val_r")
        assert res_out["val"].iloc[0] == 1.2345
        assert res_out["val_r"].iloc[0] == 1.0

    def test_floor_ceil_trunc_with_decimals(self):
        df = pd.DataFrame({"x": [1.29, -1.29, 2.01]})
        assert np.allclose(round_numeric(df, "x", mode="floor", decimals=1)["x"].tolist(), [1.2, -1.3, 2.0])
        assert np.allclose(round_numeric(df, "x", mode="ceil", decimals=1)["x"].tolist(), [1.3, -1.2, 2.1])
        assert np.allclose(round_numeric(df, "x", mode="trunc", decimals=1)["x"].tolist(), [1.2, -1.2, 2.0])

    def test_floor_ceil_trunc_exact_decimal_scaling(self):
        """Values like 2.3 and 0.29 must not suffer float scaling drift at decimals=2."""
        df = pd.DataFrame({"x": [2.3, 0.29, -2.3]})
        assert round_numeric(df, "x", mode="floor", decimals=2)["x"].tolist() == [2.3, 0.29, -2.3]
        assert round_numeric(df, "x", mode="ceil", decimals=2)["x"].tolist() == [2.3, 0.29, -2.3]
        assert round_numeric(df, "x", mode="trunc", decimals=2)["x"].tolist() == [2.3, 0.29, -2.3]

        neg_df = pd.DataFrame({"n": [1299.0, -1201.0]})
        assert round_numeric(neg_df, "n", mode="floor", decimals=-2)["n"].tolist() == [1200.0, -1300.0]

    def test_integer_dtype_preserved_for_non_positive_decimals(self):
        df = pd.DataFrame({"i": pd.Series([1234, 5678], dtype="int64")})
        res_round = round_numeric(df, "i", mode="round", decimals=-2)
        assert pd.api.types.is_integer_dtype(res_round["i"])
        assert res_round["i"].tolist() == [1200, 5700]

        res_floor = round_numeric(df, "i", mode="floor", decimals=-2)
        assert pd.api.types.is_integer_dtype(res_floor["i"])
        assert res_floor["i"].tolist() == [1200, 5600]

    @pytest.mark.parametrize("mode", ["round", "floor", "ceil", "trunc"])
    def test_large_finite_values(self, mode):
        df = pd.DataFrame({"n": [1e50, -1e50, np.finfo(float).max]})
        assert round_numeric(df, "n", mode=mode, decimals=12)["n"].tolist() == df["n"].tolist()

    def test_integer_rounding_preserves_precision_and_rejects_overflow(self):
        df = pd.DataFrame({"n": pd.Series([2**53 + 1, None], dtype="Int64")})
        assert round_numeric(df, "n", decimals=2)["n"].equals(df["n"])
        assert round_numeric(df, "n", decimals=-1)["n"].iloc[0] == 9007199254740990
        with pytest.raises(TransformationError, match="outside the range"):
            round_numeric(pd.DataFrame({"n": np.array([127], dtype="int8")}), "n", mode="ceil", decimals=-1)

    def test_negative_decimals_rounding(self):
        df = pd.DataFrame({"x": [1234, 5678]})
        res = round_numeric(df, "x", mode="round", decimals=-2)
        assert res["x"].tolist() == [1200.0, 5700.0]

    def test_numeric_string_coercion(self):
        df = pd.DataFrame({"s": ["1.234", "5.678", None]})
        res = round_numeric(df, "s", mode="round", decimals=1)
        assert np.allclose(res["s"].dropna().tolist(), [1.2, 5.7])
        assert pd.isna(res["s"].iloc[2])


class TestRoundNumericGuardrails:
    """Validation and edge-case tests."""

    def test_rejects_boolean_datetime_timedelta_and_inf(self):
        with pytest.raises(TransformationError, match="boolean"):
            round_numeric(pd.DataFrame({"b": [True, False]}), "b")
        with pytest.raises(TransformationError, match="datetime or timedelta"):
            round_numeric(pd.DataFrame({"d": pd.date_range("2026-01-01", periods=2)}), "d")
        with pytest.raises(TransformationError, match="infinite"):
            round_numeric(pd.DataFrame({"f": [1.0, float("inf")]}), "f")

    def test_rejects_non_numeric_and_invalid_params(self):
        with pytest.raises(TransformationError, match="not numeric"):
            round_numeric(pd.DataFrame({"s": ["a", "b"]}), "s")
        with pytest.raises(TransformationError, match="Unknown rounding mode"):
            round_numeric(pd.DataFrame({"x": [1.0]}), "x", mode="bad")
        with pytest.raises(TransformationError, match="decimals must be"):
            round_numeric(pd.DataFrame({"x": [1.0]}), "x", decimals=20)

    def test_output_column_collision_and_in_place_whitespace(self):
        df = pd.DataFrame({" a ": [1.23], "other": [2]})
        with pytest.raises(TransformationError, match="already exists"):
            round_numeric(df, "a", output_column="other")
        res = round_numeric(df, "a", decimals=1, output_column="a")
        assert list(res.columns) == [" a ", "other"]
        assert res[" a "].iloc[0] == 1.2

    def test_pydantic_schema(self):
        params = RoundNumericParams(column="x", mode=RoundingMode.ceil, decimals=2)
        assert params.mode == RoundingMode.ceil
        assert params.decimals == 2


class TestRoundNumericRegistryAndHttp:
    """Registry replay and HTTP lifecycle tests."""

    def test_registry_and_replay(self):
        spec = TRANSFORMATION_REGISTRY.get(OperationType.roundNumeric)
        assert spec is not None
        assert spec.func == "round_numeric"
        assert spec.reusable is True

        df = pd.DataFrame({"x": [1.234, 5.678]})
        details = {"round_numeric_params": {"column": "x", "mode": "floor", "decimals": 1}}
        res = apply_logged_transformation(df, OperationType.roundNumeric, details)
        assert np.allclose(res["x"].tolist(), [1.2, 5.6])
        assert "mode: floor" in operation_summary(OperationType.roundNumeric, details)

    def test_http_preview_commit_undo_redo(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,price\n1,10.567\n2,20.123\n"
        upload = client.post(
            "/projects/upload",
            files={"file": ("prices.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")},
            data={"projectName": "Round Test", "projectDescription": "test"},
        )
        assert upload.status_code == 200
        project_id = upload.json()["project_id"]

        payload = {
            "operation_type": "roundNumeric",
            "round_numeric_params": {"column": "price", "mode": "round", "decimals": 1},
        }
        prev = client.post(f"/projects/{project_id}/transform", params={"preview": "true"}, json=payload)
        assert prev.status_code == 200
        assert prev.json()["rows"][0][1] == 10.6

        assert client.post(f"/projects/{project_id}/transform", json=payload).status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["rows"][0][1] == 10.6

        assert client.post(f"/projects/{project_id}/undo").status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["rows"][0][1] == 10.567

        assert client.post(f"/projects/{project_id}/redo").status_code == 200
        assert client.get(f"/projects/get/{project_id}").json()["rows"][0][1] == 10.6
