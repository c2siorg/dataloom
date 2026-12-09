import pandas as pd
import pytest
from pydantic import ValidationError

from app.schemas import DateComponent, ExtractDatePartParams, OperationType
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    extract_date_part,
    operation_summary,
)


class TestExtractDatePartUnit:
    @pytest.mark.parametrize(
        ("component", "expected"),
        [
            ("year", [2024.0, 2023.0]),
            ("month", [3.0, 11.0]),
            ("day", [15.0, 2.0]),
            ("day_of_week", [4.0, 3.0]),
            ("hour", [14.0, 9.0]),
            ("quarter", [1.0, 4.0]),
        ],
    )
    def test_extracts_all_components(self, component, expected):
        df = pd.DataFrame({"order_date": ["2024-03-15 14:30:00", "2023-11-02 09:15:00"]})
        result = extract_date_part(df, column="order_date", component=component)
        out_col = f"order_date_{component}"
        assert out_col in result.columns
        assert result[out_col].tolist() == expected

    def test_custom_output_column(self):
        df = pd.DataFrame({"created_at": pd.to_datetime(["2024-07-04 10:00:00"])})
        result = extract_date_part(df, column="created_at", component="month", output_column="created_month")
        assert result["created_month"].tolist() == [7.0]

    def test_preserves_missing_dates_as_nan(self):
        df = pd.DataFrame({"order_date": ["2024-03-15", None, "2024-12-01"]})
        result = extract_date_part(df, column="order_date", component="year")
        assert result["order_date_year"].iloc[0] == 2024.0
        assert pd.isna(result["order_date_year"].iloc[1])
        assert result["order_date_year"].iloc[2] == 2024.0


class TestExtractDatePartGuardrails:
    def test_missing_column_raises(self):
        df = pd.DataFrame({"order_date": ["2024-03-15"]})
        with pytest.raises(TransformationError):
            extract_date_part(df, column="missing", component="year")

    def test_non_date_string_column_rejected(self):
        df = pd.DataFrame({"city": ["Colombo", "Tokyo"]})
        with pytest.raises(TransformationError, match="cannot be parsed as datetime"):
            extract_date_part(df, column="city", component="year")

    @pytest.mark.parametrize("values", [[1, 2, 3], [True, False, True]])
    def test_numeric_and_bool_columns_rejected(self, values):
        df = pd.DataFrame({"num": values})
        with pytest.raises(TransformationError):
            extract_date_part(df, column="num", component="year")

    def test_invalid_component_raises(self):
        df = pd.DataFrame({"order_date": ["2024-03-15"]})
        with pytest.raises(TransformationError, match="Unsupported date component"):
            extract_date_part(df, column="order_date", component="century")

    def test_output_column_collision_rejected(self):
        df = pd.DataFrame({"order_date": ["2024-03-15"], "order_date_year": [2024]})
        with pytest.raises(TransformationError, match="already exists"):
            extract_date_part(df, column="order_date", component="year")

    def test_blank_output_column_rejected(self):
        df = pd.DataFrame({"order_date": ["2024-03-15"]})
        with pytest.raises(TransformationError, match="must not be empty"):
            extract_date_part(df, column="order_date", component="year", output_column="   ")

    def test_schema_validation(self):
        params = ExtractDatePartParams(column="order_date", component=DateComponent.quarter)
        assert params.component == DateComponent.quarter
        with pytest.raises(ValidationError):
            ExtractDatePartParams(column="order_date", component="invalid")


class TestExtractDatePartRegistryAndHttp:
    def test_registered_and_reusable(self):
        spec = TRANSFORMATION_REGISTRY[OperationType.extractDatePart]
        assert spec.reusable is True
        summary = operation_summary(
            OperationType.extractDatePart,
            {"extract_date_part_params": {"column": "order_date", "component": "year"}},
        )
        assert "column: order_date" in summary

    def test_http_transform_preview_commit_undo_redo(self, client, monkeypatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_data = "id,order_date\n1,2024-03-15\n2,2025-07-20\n"
        upload_res = client.post(
            "/projects/upload",
            files={"file": ("dates.csv", csv_data.encode("utf-8"), "text/csv")},
            data={"projectName": "Extract Date Test", "projectDescription": "Test"},
        )
        assert upload_res.status_code == 200
        proj_id = upload_res.json()["project_id"]

        payload = {
            "operation_type": "extractDatePart",
            "extract_date_part_params": {"column": "order_date", "component": "year"},
        }

        prev_res = client.post(f"/projects/{proj_id}/transform", params={"preview": "true"}, json=payload)
        assert prev_res.status_code == 200
        assert "order_date_year" in prev_res.json()["columns"]

        curr = client.get(f"/projects/get/{proj_id}").json()
        assert "order_date_year" not in curr["columns"]

        commit_res = client.post(f"/projects/{proj_id}/transform", json=payload)
        assert commit_res.status_code == 200
        assert "order_date_year" in commit_res.json()["columns"]

        assert client.post(f"/projects/{proj_id}/undo").status_code == 200
        undone = client.get(f"/projects/get/{proj_id}").json()
        assert "order_date_year" not in undone["columns"]

        assert client.post(f"/projects/{proj_id}/redo").status_code == 200
        redone = client.get(f"/projects/get/{proj_id}").json()
        assert "order_date_year" in redone["columns"]
