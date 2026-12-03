"""Regression tests for non-string column labels in Excel uploads (.xlsx/.xls)."""

from datetime import datetime
from io import BytesIO

import openpyxl
import pandas as pd
import pytest

from app.config import get_settings
from app.utils.file_formats import get_format
from app.utils.pandas_helpers import read_table_safe

_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_bytes_from_rows(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _isolated_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class TestExcelColumnNormalization:
    def test_xlsx_numeric_and_mixed_headers_are_normalized_to_strings(self, tmp_path):
        path = tmp_path / "mixed.xlsx"
        path.write_bytes(
            _xlsx_bytes_from_rows(
                [
                    [2024, 1.5, True, datetime(2024, 1, 2)],
                    [10, 2.5, False, 99],
                ]
            )
        )

        df = read_table_safe(path)

        assert all(isinstance(col, str) for col in df.columns)
        assert df.columns.tolist() == ["2024", "1.5", "True", "2024-01-02 00:00:00"]

    def test_xlsx_numeric_header_collision_preserves_existing_string_names(self, tmp_path):
        path = tmp_path / "collision.xlsx"
        path.write_bytes(
            _xlsx_bytes_from_rows(
                [
                    [2024, "2024", "2024.1"],
                    [1, 2, 3],
                ]
            )
        )

        df = read_table_safe(path)

        assert all(isinstance(col, str) for col in df.columns)
        assert len(set(df.columns)) == 3
        assert df.columns.tolist() == ["2024.2", "2024", "2024.1"]
        assert df["2024"].tolist() == [2]
        assert df["2024.1"].tolist() == [3]
        assert df["2024.2"].tolist() == [1]

    def test_xls_reader_normalizes_non_string_columns_and_preserves_string_identity(self, tmp_path, monkeypatch):
        path = tmp_path / "legacy.xls"

        raw_numeric = pd.DataFrame([[10, 20]], columns=pd.Index([2024, 2025.5], dtype=object))
        monkeypatch.setattr(pd, "read_excel", lambda *_args, **_kwargs: raw_numeric)
        df_norm = get_format(path).read(path)
        assert all(isinstance(col, str) for col in df_norm.columns)
        assert df_norm.columns.tolist() == ["2024", "2025.5"]
        assert raw_numeric.columns.tolist() == [2024, 2025.5]

        already_str = pd.DataFrame({"name": ["Alice"]})
        monkeypatch.setattr(pd, "read_excel", lambda *_args, **_kwargs: already_str)
        assert get_format(path).read(path) is already_str

    def test_xls_reader_handles_missing_scalar_headers_and_duplicates(self, tmp_path, monkeypatch):
        path = tmp_path / "missing.xls"
        raw = pd.DataFrame([[1, 2, 3]], columns=[None, float("nan"), "Unnamed"])
        monkeypatch.setattr(pd, "read_excel", lambda *_args, **_kwargs: raw)

        df = get_format(path).read(path)

        assert all(isinstance(col, str) for col in df.columns)
        assert df.columns.tolist() == ["Unnamed.1", "Unnamed.2", "Unnamed"]


class TestExcelHeaderEndpoints:
    def test_numeric_header_xlsx_works_across_upload_profile_charts_report_and_transform(self, client):
        content = _xlsx_bytes_from_rows(
            [
                [2024, 2025],
                [10, 40],
                [20, 50],
                [30, 60],
            ]
        )

        upload = client.post(
            "/projects/upload",
            files={"file": ("years.xlsx", content, _XLSX_MIME)},
            data={"projectName": "Annual Numbers", "projectDescription": "numeric headers"},
        )
        assert upload.status_code == 200, upload.text
        body = upload.json()
        assert body["columns"] == ["2024", "2025"]
        assert body["dtypes"] == {"2024": "int", "2025": "int"}
        project_id = body["project_id"]

        details = client.get(f"/projects/get/{project_id}")
        assert details.status_code == 200
        assert details.json()["columns"] == ["2024", "2025"]

        profiles = client.get(f"/projects/{project_id}/profile/columns")
        assert profiles.status_code == 200
        assert [p["column"] for p in profiles.json()["profiles"]] == ["2024", "2025"]

        col_profile = client.get(f"/projects/{project_id}/profile/column", params={"column_name": "2024"})
        assert col_profile.status_code == 200
        assert col_profile.json()["column"] == "2024"

        suggestions = client.get(f"/projects/{project_id}/charts/suggest")
        assert suggestions.status_code == 200

        chart = client.get(
            f"/projects/{project_id}/charts",
            params={"chart_type": "histogram", "column": "2024"},
        )
        assert chart.status_code == 200

        report = client.get(f"/projects/{project_id}/report")
        assert report.status_code == 200
        assert report.headers["content-type"] == "application/pdf"

        sorted_resp = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "sort",
                "sort_params": {"column": "2024", "ascending": False},
            },
        )
        assert sorted_resp.status_code == 200, sorted_resp.text
        assert sorted_resp.json()["columns"] == ["2024", "2025"]
        assert sorted_resp.json()["rows"] == [[30, 60], [20, 50], [10, 40]]

    def test_append_numeric_header_xlsx_aligns_columns(self, client):
        base = _xlsx_bytes_from_rows([[2024, 2025], [10, 40]])
        extra = _xlsx_bytes_from_rows([[2024, 2025], [20, 50]])

        upload = client.post(
            "/projects/upload",
            files={"file": ("base.xlsx", base, _XLSX_MIME)},
            data={"projectName": "Append Years", "projectDescription": "numeric headers"},
        )
        assert upload.status_code == 200, upload.text
        project_id = upload.json()["project_id"]

        preview = client.post(
            f"/projects/{project_id}/files/preview",
            files={"file": ("extra.xlsx", extra, _XLSX_MIME)},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["matched_columns"] == ["2024", "2025"]
        assert preview.json()["new_columns"] == []

        appended = client.post(
            f"/projects/{project_id}/files",
            files={"file": ("extra.xlsx", extra, _XLSX_MIME)},
        )
        assert appended.status_code == 200, appended.text
        assert appended.json()["total_rows"] == 2
        assert appended.json()["columns"] == ["2024", "2025"]
