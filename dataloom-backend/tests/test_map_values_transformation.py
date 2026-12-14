"""Tests for the mapValues transformation."""

import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas import MapValuesParams, OperationType
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    map_values,
    operation_summary,
)


@pytest.fixture
def sample_df() -> pd.DataFrame:
    """Fixture providing a deterministic dataset for value mapping tests."""
    return pd.DataFrame(
        {
            "status": ["A", "B", "C", None, "A"],
            "code": [1, 2, 3, 1, None],
            "flag": [True, False, True, False, True],
        }
    )


class TestMapValuesCore:
    """Core mapping behavior, fallback, and null preservation."""

    def test_basic_string_mapping_preserves_unmapped(self, sample_df: pd.DataFrame):
        result = map_values(sample_df, column="status", mapping={"A": "Active", "B": "Blocked"})

        assert result["status"].iloc[0] == "Active"
        assert result["status"].iloc[1] == "Blocked"
        assert result["status"].iloc[2] == "C"
        assert pd.isna(result["status"].iloc[3])
        assert result["status"].iloc[4] == "Active"
        # Source DataFrame is not mutated
        assert sample_df["status"].iloc[0] == "A"

    def test_unmapped_replaced_with_default_when_preserve_false(self, sample_df: pd.DataFrame):
        result = map_values(
            sample_df,
            column="status",
            mapping={"A": "Active"},
            default_value="Other",
            preserve_unmapped=False,
        )

        assert result["status"].iloc[0] == "Active"
        assert result["status"].iloc[1] == "Other"
        assert result["status"].iloc[2] == "Other"
        # Null remains null even when preserve_unmapped=False
        assert pd.isna(result["status"].iloc[3])

    def test_json_string_keys_match_numeric_and_bool_values(self, sample_df: pd.DataFrame):
        num_result = map_values(sample_df, column="code", mapping={"1": "low", "2": "med"})
        assert num_result["code"].iloc[0] == "low"
        assert num_result["code"].iloc[1] == "med"
        assert num_result["code"].iloc[2] == 3

        bool_result = map_values(sample_df, column="flag", mapping={"True": "yes", "False": "no"})
        assert list(bool_result["flag"]) == ["yes", "no", "yes", "no", "yes"]

    def test_mapping_to_none_is_honored(self, sample_df: pd.DataFrame):
        result = map_values(
            sample_df,
            column="status",
            mapping={"B": None},
            default_value="fallback",
            preserve_unmapped=False,
        )

        assert result["status"].iloc[0] == "fallback"
        assert pd.isna(result["status"].iloc[1])
        assert result["status"].iloc[2] == "fallback"

    def test_output_column_writes_new_column(self, sample_df: pd.DataFrame):
        result = map_values(
            sample_df,
            column="status",
            mapping={"A": 1, "B": 2, "C": 3},
            output_column="status_num",
        )

        assert "status_num" in result.columns
        assert result["status"].iloc[0] == "A"
        assert result["status_num"].iloc[0] == 1.0
        assert np.isnan(result["status_num"].iloc[3])


class TestMapValuesValidation:
    """Guardrails and schema validation tests."""

    def test_missing_column_raises(self, sample_df: pd.DataFrame):
        with pytest.raises(TransformationError, match="not found"):
            map_values(sample_df, column="nonexistent", mapping={"A": "B"})

    def test_empty_mapping_raises(self, sample_df: pd.DataFrame):
        with pytest.raises(TransformationError, match="at least one entry"):
            map_values(sample_df, column="status", mapping={})

    def test_existing_output_column_collision_raises(self, sample_df: pd.DataFrame):
        with pytest.raises(TransformationError, match="already exists"):
            map_values(sample_df, column="status", mapping={"A": "X"}, output_column="code")

    def test_blank_output_column_raises(self, sample_df: pd.DataFrame):
        with pytest.raises(TransformationError, match="must not be empty"):
            map_values(sample_df, column="status", mapping={"A": "X"}, output_column="   ")

    def test_schema_rejects_empty_mapping(self):
        with pytest.raises(ValidationError):
            MapValuesParams(column="status", mapping={})


class TestMapValuesIntegration:
    """Registry, replay, summary, and HTTP lifecycle tests."""

    def test_registry_and_replay(self, sample_df: pd.DataFrame):
        spec = TRANSFORMATION_REGISTRY[OperationType.mapValues]
        assert spec.reusable is True
        assert spec.params_field == "map_values_params"

        details = {
            "map_values_params": {
                "column": "status",
                "mapping": {"A": "Active", "B": "Blocked"},
                "default_value": "Unknown",
                "preserve_unmapped": False,
                "output_column": "status_label",
            }
        }
        replayed = apply_logged_transformation(sample_df, OperationType.mapValues, details)
        assert replayed["status_label"].iloc[0] == "Active"
        assert replayed["status_label"].iloc[2] == "Unknown"

        summary = operation_summary(OperationType.mapValues, details)
        assert "column: status" in summary

    def test_http_transform_preview_commit_undo_redo(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,tier\n1,G\n2,S\n3,B\n"
        files = {"file": ("tiers.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "MapValues Project", "projectDescription": "Testing mapValues"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "mapValues",
            "map_values_params": {
                "column": "tier",
                "mapping": {"G": "Gold", "S": "Silver"},
                "default_value": "Standard",
                "preserve_unmapped": False,
                "output_column": "tier_name",
            },
        }

        preview_resp = client.post(f"/projects/{project_id}/transform", params={"preview": "true"}, json=payload)
        assert preview_resp.status_code == 200
        preview_data = preview_resp.json()
        idx = preview_data["columns"].index("tier_name")
        assert [row[idx] for row in preview_data["rows"]] == ["Gold", "Silver", "Standard"]

        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        assert "tier_name" in commit_resp.json()["columns"]

        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        assert "tier_name" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        assert "tier_name" in client.get(f"/projects/get/{project_id}").json()["columns"]


@pytest.mark.parametrize("bad_value", [["nested"], {"key": 1}, float("inf")])
@pytest.mark.parametrize("use_default", [True, False])
def test_non_scalar_or_nonfinite_replacements_rejected_on_input_and_replay(sample_df, bad_value, use_default):
    params = {"column": "status", "mapping": {"A": "ok" if use_default else bad_value}}
    if use_default:
        params.update(default_value=bad_value, preserve_unmapped=False)
    with pytest.raises(ValidationError):
        MapValuesParams(**params)
    with pytest.raises(TransformationError, match="scalar"):
        apply_logged_transformation(sample_df, OperationType.mapValues, {"map_values_params": params}, replay=True)
