"""End-to-end tests for multi-format upload, lifecycle, and export.

These drive the real API with TestClient (upload -> store -> read -> DB ->
response), proving the whole pipeline works for each supported format, not just
the format registry in isolation.
"""

from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest
from fastapi import HTTPException

SAMPLE = pd.DataFrame(
    {
        "name": ["Alice", "Bob", "Charlie"],
        "age": [30, 25, 35],
        "city": ["New York", "Los Angeles", "Chicago"],
    }
)


def _encode(df: pd.DataFrame, ext: str) -> bytes:
    """Serialize a DataFrame to the on-disk bytes for the given format."""
    if ext == ".csv":
        return df.to_csv(index=False).encode()
    if ext == ".tsv":
        return df.to_csv(sep="\t", index=False).encode()
    if ext == ".json":
        return df.to_json(orient="records").encode()
    if ext == ".xls":
        return (Path(__file__).parent / "fixtures" / "sample.xls").read_bytes()
    if ext == ".xlsx":
        buf = BytesIO()
        df.to_excel(buf, index=False)
        return buf.getvalue()
    if ext == ".parquet":
        buf = BytesIO()
        df.to_parquet(buf, index=False)
        return buf.getvalue()
    raise ValueError(ext)


def _upload(client, content: bytes, filename: str):
    return client.post(
        "/projects/upload",
        files={"file": (filename, content, "application/octet-stream")},
        data={"projectName": "Multiformat", "projectDescription": "format test"},
    )


# --- Happy path: every format uploads and parses correctly ----------------


class TestUploadEachFormat:
    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    def test_upload_returns_correct_shape(self, client, ext):
        response = _upload(client, _encode(SAMPLE, ext), f"data{ext}")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["columns"] == ["name", "age", "city"]
        assert body["total_rows"] == 3
        assert body["rows"][0][0] == "Alice"
        assert Path(body["file_path"]).suffix == ".parquet"
        working_copy = pd.read_parquet(body["file_path"])
        assert working_copy["name"].tolist() == ["Alice", "Bob", "Charlie"]


# --- Full lifecycle through the API for a non-CSV format ------------------


class TestXlsxLifecycle:
    """Upload -> transform -> revert on .xlsx exercises Parquet working copies."""

    def test_transform_then_revert(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".xlsx"), "data.xlsx").json()["project_id"]

        filtered = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "filter",
                "parameters": {"column": "name", "condition": "=", "value": "Alice"},
            },
        )
        assert filtered.status_code == 200, filtered.text
        assert filtered.json()["row_count"] == 1

        reverted = client.post(f"/projects/{project_id}/revert")
        assert reverted.status_code == 200, reverted.text
        assert reverted.json()["total_rows"] == 3


class TestXlsLifecycle:
    def test_xls_upload_is_writable_and_defaults_to_xlsx_export(self, client):
        uploaded = _upload(client, _encode(SAMPLE, ".xls"), "data.xls")
        assert uploaded.status_code == 200, uploaded.text
        project_id = uploaded.json()["project_id"]

        transformed = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "filter",
                "parameters": {"column": "name", "condition": "=", "value": "Alice"},
            },
        )
        assert transformed.status_code == 200, transformed.text
        assert transformed.json()["row_count"] == 1

        exported = client.get(f"/projects/{project_id}/export")
        assert exported.status_code == 200, exported.text
        assert "spreadsheetml" in exported.headers["content-type"]
        assert exported.headers["content-disposition"].endswith('.xlsx"')


def test_datetime_like_text_does_not_change_after_cell_edit(client):
    content = b"when\n2024-01-01\nTBD\n2024-01-03\nTBD\n2024-01-05\n"
    uploaded = _upload(client, content, "dates.csv")
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    project_id = body["project_id"]
    assert body["dtypes"]["when"] == "str"

    edited = client.post(
        f"/projects/{project_id}/transform",
        json={
            "operation_type": "changeCellValue",
            "change_cell_value": {"row_index": 1, "col_index": 1, "fill_value": "2024-01-02"},
        },
    )
    assert edited.status_code == 200, edited.text

    reloaded = client.get(f"/projects/get/{project_id}")
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["dtypes"]["when"] == "str"
    assert [row[0] for row in reloaded.json()["rows"]] == [
        "2024-01-01",
        "2024-01-02",
        "2024-01-03",
        "TBD",
        "2024-01-05",
    ]


# --- Export returns the native format -------------------------------------


class TestExportNativeFormat:
    def test_export_xlsx_round_trips(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".xlsx"), "data.xlsx").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export")

        assert response.status_code == 200
        assert "spreadsheetml" in response.headers["content-type"]
        assert response.headers["content-disposition"].endswith('.xlsx"')
        # The downloaded bytes must re-open as a valid spreadsheet.
        result = pd.read_excel(BytesIO(response.content))
        assert result["name"].tolist() == ["Alice", "Bob", "Charlie"]

    def test_export_to_xls_is_rejected_with_clear_message(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "xls"})

        assert response.status_code == 400
        assert response.json()["detail"] == "Legacy .xls files are read-only; export as .xlsx instead."


# --- Exports must not carry live spreadsheet formulas ----------------------

FORMULA_SAMPLE = b"name,note\nAlice,=1+1\nBob,\"+2+2+cmd|' /C calc'!A0\"\nCarol,hello\nDave,-5\n"

# A column whose *name* starts with a formula character: the header row is
# written verbatim into CSV/TSV exports, so the name itself is the vector.
HEADER_FORMULA_SAMPLE = b"=2+5,note\nAlice,hello\nBob,world\n"
HEADER_FORMULA_SAMPLE_AT = b"name,@cmd\nAlice,hello\nBob,world\n"


class TestExportFormulaSanitization:
    """A cell starting with =, +, - or @ must reach a spreadsheet application
    as text, not as a formula (CWE-1236) — while the stored dataset keeps the
    original values untouched."""

    def test_native_csv_export_neutralizes_formula_cells(self, client):
        project_id = _upload(client, FORMULA_SAMPLE, "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export")

        assert response.status_code == 200
        exported = pd.read_csv(BytesIO(response.content), dtype=str)
        assert exported["note"].tolist() == ["'=1+1", "'+2+2+cmd|' /C calc'!A0", "hello", "-5"]

    def test_xlsx_export_neutralizes_formula_cells(self, client):
        project_id = _upload(client, FORMULA_SAMPLE, "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "xlsx"})

        assert response.status_code == 200
        exported = pd.read_excel(BytesIO(response.content), dtype=str)
        assert exported["note"].iloc[0] == "'=1+1"
        assert exported["note"].iloc[1] == "'+2+2+cmd|' /C calc'!A0"

    def test_export_leaves_the_stored_dataset_untouched(self, client):
        project_id = _upload(client, FORMULA_SAMPLE, "data.csv").json()["project_id"]

        client.get(f"/projects/{project_id}/export")
        project = client.get(f"/projects/get/{project_id}")

        assert project.status_code == 200, project.text
        notes = [row[1] for row in project.json()["rows"]]
        assert notes == ["=1+1", "+2+2+cmd|' /C calc'!A0", "hello", "-5"]

    def test_native_csv_export_neutralizes_formula_headers(self, client):
        project_id = _upload(client, HEADER_FORMULA_SAMPLE, "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export")

        assert response.status_code == 200
        assert response.content.decode().splitlines()[0] == "'=2+5,note"

    def test_tsv_export_neutralizes_formula_headers(self, client):
        project_id = _upload(client, HEADER_FORMULA_SAMPLE_AT, "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "tsv"})

        assert response.status_code == 200
        assert response.content.decode().splitlines()[0] == "name\t'@cmd"

    def test_xlsx_export_neutralizes_formula_headers(self, client):
        project_id = _upload(client, HEADER_FORMULA_SAMPLE, "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "xlsx"})

        assert response.status_code == 200
        exported = pd.read_excel(BytesIO(response.content), dtype=str)
        assert list(exported.columns) == ["'=2+5", "note"]

    def test_export_leaves_formula_headers_untouched_in_the_stored_dataset(self, client):
        project_id = _upload(client, HEADER_FORMULA_SAMPLE, "data.csv").json()["project_id"]

        client.get(f"/projects/{project_id}/export")
        project = client.get(f"/projects/get/{project_id}")

        assert project.status_code == 200, project.text
        assert project.json()["columns"] == ["=2+5", "note"]


def _decode(content: bytes, ext: str) -> pd.DataFrame:
    """Parse downloaded export bytes for the given target format."""
    if ext == "csv":
        return pd.read_csv(BytesIO(content))
    if ext == "tsv":
        return pd.read_csv(BytesIO(content), sep="\t")
    if ext == "json":
        return pd.read_json(BytesIO(content))
    if ext == "xlsx":
        return pd.read_excel(BytesIO(content))
    if ext == "parquet":
        return pd.read_parquet(BytesIO(content))
    raise ValueError(ext)


class TestExportConversionMatrix:
    """Any supported source format must be exportable to any target format."""

    @pytest.mark.parametrize("source_ext", [".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"])
    @pytest.mark.parametrize("target", ["csv", "tsv", "json", "xlsx", "parquet"])
    def test_convert(self, client, source_ext, target):
        project_id = _upload(client, _encode(SAMPLE, source_ext), f"data{source_ext}").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": target})

        assert response.status_code == 200, response.text
        assert response.headers["content-disposition"].endswith(f'.{target}"')
        result = _decode(response.content, target)
        assert result["name"].tolist() == ["Alice", "Bob", "Charlie"]
        assert result["age"].tolist() == [30, 25, 35]

    def test_unsupported_target_format_is_400(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "txt"})

        assert response.status_code == 400

    def test_failed_conversion_write_removes_temp_file(self, client, monkeypatch):
        from app.api.endpoints import projects as projects_endpoint

        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]
        temp_paths = []
        original_named_temporary_file = projects_endpoint.tempfile.NamedTemporaryFile

        def tracking_named_temporary_file(*args, **kwargs):
            tmp = original_named_temporary_file(*args, **kwargs)
            temp_paths.append(Path(tmp.name))
            return tmp

        def boom(*args, **kwargs):
            raise HTTPException(status_code=500, detail="simulated write failure")

        monkeypatch.setattr(projects_endpoint.tempfile, "NamedTemporaryFile", tracking_named_temporary_file)
        monkeypatch.setattr(projects_endpoint, "save_table_safe", boom)

        response = client.get(f"/projects/{project_id}/export", params={"format": "json"})

        assert response.status_code == 500
        assert temp_paths
        assert all(not path.exists() for path in temp_paths)


class TestExportOptions:
    """CSV/TSV exports honor delimiter, header, and encoding options"""

    @pytest.mark.parametrize(
        ("delimiter", "sep"),
        [("comma", ","), ("tab", "\t"), ("semicolon", ";"), ("pipe", "|")],
    )
    def test_delimiter(self, client, delimiter, sep):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "delimiter": delimiter},
        )

        assert response.status_code == 200, response.text
        assert sep.encode() in response.content
        result = pd.read_csv(BytesIO(response.content), sep=sep)
        assert result["name"].tolist() == ["Alice", "Bob", "Charlie"]
        assert result.columns.tolist() == ["name", "age", "city"]

    def test_exclude_header(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "include_header": "false"},
        )

        assert response.status_code == 200, response.text
        # With no header row the first parsed row is data, not the column names.
        result = pd.read_csv(BytesIO(response.content), header=None)
        assert result.iloc[0].tolist() == ["Alice", 30, "New York"]

    def test_include_header_by_default(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(f"/projects/{project_id}/export", params={"format": "csv"})

        assert response.content.startswith(b"name,age,city")

    @pytest.mark.parametrize("encoding", ["utf-8", "latin-1", "utf-16"])
    def test_encoding_roundtrip(self, client, encoding):
        accented = pd.DataFrame({"city": ["Montréal", "São Paulo"]})
        project_id = _upload(client, _encode(accented, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "encoding": encoding},
        )

        assert response.status_code == 200, response.text
        result = pd.read_csv(BytesIO(response.content), encoding=encoding)
        assert result["city"].tolist() == ["Montréal", "São Paulo"]

    def test_tsv_delimiter_defaults_to_tab(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "tsv", "include_header": "false"},
        )

        assert response.status_code == 200, response.text
        assert b"\t" in response.content

    def test_invalid_delimiter_is_400(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "delimiter": "colon"},
        )

        assert response.status_code == 400

    def test_invalid_encoding_is_400(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "encoding": "utf-99"},
        )

        assert response.status_code == 400

    def test_unencodable_data_for_ascii_is_400(self, client):
        accented = pd.DataFrame({"city": ["Montréal"]})
        project_id = _upload(client, _encode(accented, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "encoding": "ascii"},
        )

        assert response.status_code == 400

    def test_content_disposition_filename(self, client):
        project_id = _upload(client, _encode(SAMPLE, ".csv"), "data.csv").json()["project_id"]

        response = client.get(
            f"/projects/{project_id}/export",
            params={"format": "csv", "delimiter": "pipe"},
        )

        assert 'filename="Multiformat.csv"' in response.headers["content-disposition"]


# --- Broken / malformed inputs fail gracefully (no 500 crash) -------------


class TestBrokenInputs:
    def test_malformed_json_is_400(self, client):
        response = _upload(client, b"{not valid json", "broken.json")
        assert response.status_code == 400

    def test_deeply_nested_json_is_400(self, client):
        content = b'[{"name": "Alice", "address": {"geo": {"lat": 1}}}]'
        response = _upload(client, content, "nested.json")
        assert response.status_code == 400
        assert "nesting" in response.json()["detail"].lower()

    def test_corrupt_xlsx_is_400_not_500(self, client):
        # Random bytes with an .xlsx extension is not a real spreadsheet.
        response = _upload(client, b"this is not a real xlsx file", "corrupt.xlsx")
        assert response.status_code == 400
        assert response.json()["detail"]  # non-empty, client-facing message

    def test_corrupt_parquet_is_400_not_500(self, client):
        # Garbage bytes with a .parquet extension must fail gracefully, not 500.
        response = _upload(client, b"this is not a real parquet file", "corrupt.parquet")
        assert response.status_code == 400
        assert response.json()["detail"]  # non-empty, client-facing message

    def test_empty_file_is_400(self, client):
        response = _upload(client, b"", "empty.csv")
        assert response.status_code == 400

    def test_unsupported_extension_is_rejected(self, client):
        response = _upload(client, b"hello", "notes.txt")
        assert response.status_code == 400

    def test_empty_json_array_is_400(self, client):
        response = _upload(client, b"[]", "empty.json")
        assert response.status_code == 400
        assert "no columns" in response.json()["detail"].lower()

    def test_empty_json_object_is_400(self, client):
        response = _upload(client, b"{}", "empty_obj.json")
        assert response.status_code == 400
        assert "no columns" in response.json()["detail"].lower()
