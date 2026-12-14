"""Tests for the limits on how much data an upload may expand to (app/utils/dataset_limits.py).

The byte cap alone does not bound compressed formats: a Parquet file of a few
hundred kilobytes can declare tens of millions of rows, and a small XLSX can
unzip to hundreds of megabytes of XML.
"""

import io
import json
import uuid
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app import models
from app.config import get_settings
from app.utils import dataset_limits

CSV = b"name,age\nAlice,30\nBob,25\n"


@pytest.fixture(autouse=True)
def _isolated_upload_dir(tmp_path, monkeypatch):
    """Keep uploads in a per-test directory, so leftover files can be counted."""
    monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path / "uploads"))


@pytest.fixture
def limits(monkeypatch):
    def _set(**values) -> None:
        for name, value in values.items():
            monkeypatch.setattr(get_settings(), name, value)

    return _set


@pytest.fixture
def parse_spy(monkeypatch):
    """Record every file the limited reader actually parses."""
    parsed = []
    original = dataset_limits.read_table_safe

    def spy(path, *args, **kwargs):
        parsed.append(Path(path).suffix)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(dataset_limits, "read_table_safe", spy)
    return parsed


def _parquet(rows: int, columns: int = 1) -> bytes:
    """A Parquet file of constant columns: tiny on disk, ``rows`` long once read."""
    table = pa.table({f"c{i}": pa.array(np.zeros(rows, dtype=np.int64)) for i in range(columns)})
    buffer = io.BytesIO()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()


def _xlsx(rows: int, columns: int = 10) -> bytes:
    """A minimal XLSX whose single sheet holds ``rows`` x ``columns`` inline "x" cells."""
    cell = '<c t="inlineStr"><is><t>x</t></is></c>'
    header = "".join(f'<c t="inlineStr"><is><t>h{i}</t></is></c>' for i in range(columns))
    body = f"<row>{header}</row>" + f"<row>{cell * columns}</row>" * rows
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{pkg}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="rId1" '
            f'Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="rId1" '
            f'Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml", f'<worksheet xmlns="{ns}"><sheetData>{body}</sheetData></worksheet>'
        )
    return buffer.getvalue()


def _upload(client, name: str, content: bytes):
    return client.post(
        "/projects/upload",
        files={"file": (name, content, "application/octet-stream")},
        data={"projectName": "limits", "projectDescription": "dataset limits"},
    )


def _project(client) -> str:
    response = _upload(client, "base.csv", CSV)
    assert response.status_code == 200, response.text
    return response.json()["project_id"]


def _uploaded_files() -> list[Path]:
    upload_dir = Path(get_settings().upload_dir)
    return sorted(path for path in upload_dir.rglob("*") if path.is_file()) if upload_dir.is_dir() else []


class TestCompressedBombsAreRefusedBeforeParsing:
    def test_tiny_parquet_declaring_millions_of_rows(self, client, db, parse_spy):
        """With the default limits: a ~100 KB Parquet file that reads as 12M rows."""
        content = _parquet(12_000_000)
        assert len(content) < 200_000

        response = _upload(client, "tiny.parquet", content)

        assert response.status_code == 413, response.text
        assert response.json()["detail"] == (
            "The uploaded file holds 12,000,000 rows x 1 columns (12,000,000 cells); the limit is 10,485,760 cells."
        )
        assert parse_spy == []
        assert _uploaded_files() == []
        assert db.query(models.Project).count() == 0

    def test_xlsx_that_unzips_past_the_limit(self, client, db, limits, parse_spy):
        limits(max_uncompressed_upload_bytes=200_000)
        content = _xlsx(2_000)
        assert len(content) < 20_000

        response = _upload(client, "bomb.xlsx", content)

        assert response.status_code == 413, response.text
        assert response.json()["detail"].startswith("The uploaded file decompresses to ")
        assert parse_spy == []
        assert _uploaded_files() == []

    def test_parquet_whose_pages_decompress_past_the_limit(self, client, limits, parse_spy):
        """A few long strings: few cells, but far more bytes once decompressed."""
        limits(max_uncompressed_upload_bytes=1_000_000)
        table = pa.table({"text": pa.array(["a" * 2_000_000] * 3)})
        buffer = io.BytesIO()
        pq.write_table(table, buffer, compression="zstd", use_dictionary=False)

        response = _upload(client, "long.parquet", buffer.getvalue())

        assert response.status_code == 413, response.text
        assert parse_spy == []


class TestParsedSizeIsChecked:
    def test_csv_over_the_cell_limit(self, client, db, limits):
        limits(max_dataset_cells=3)

        response = _upload(client, "people.csv", CSV)

        assert response.status_code == 413, response.text
        assert (
            response.json()["detail"] == "The uploaded file holds 2 rows x 2 columns (4 cells); the limit is 3 cells."
        )
        assert _uploaded_files() == []
        assert db.query(models.Project).count() == 0

    def test_xlsx_over_the_cell_limit_after_parsing(self, client, limits):
        limits(max_dataset_cells=50)

        response = _upload(client, "wide.xlsx", _xlsx(10, columns=10))

        assert response.status_code == 413, response.text
        assert (
            response.json()["detail"]
            == "The uploaded file holds 10 rows x 10 columns (100 cells); the limit is 50 cells."
        )


class TestUploadsWithinTheLimitsAreAccepted:
    def test_densest_csv_under_the_byte_cap(self, client, limits):
        """The default cell limit can never refuse a rectangular plain-text upload under
        the byte cap: every cell it spells out takes at least one byte of the file."""
        cap = 64 * 1024
        limits(max_upload_size_bytes=cap)
        width = 50
        line = b"," * (width - 1) + b"\n"
        content = b",".join(f"c{i}".encode() for i in range(width)) + b"\n"
        content += line * ((cap - len(content)) // len(line))
        assert len(content) <= cap

        response = _upload(client, "dense.csv", content)

        assert response.status_code == 200, response.text

    @pytest.mark.parametrize("name", ["data.parquet", "data.xlsx"])
    def test_ordinary_compressed_files(self, client, name):
        df = pd.DataFrame({"id": range(2_000), "city": ["Pune", "Delhi"] * 1_000})
        buffer = io.BytesIO()
        if name.endswith(".parquet"):
            df.to_parquet(buffer, index=False)
        else:
            df.to_excel(buffer, index=False)

        response = _upload(client, name, buffer.getvalue())

        assert response.status_code == 200, response.text
        assert response.json()["total_rows"] == 2_000

    @pytest.mark.parametrize(("name", "content"), [("broken.parquet", b"not parquet"), ("broken.xlsx", b"not a zip")])
    def test_unreadable_files_are_still_a_400(self, client, name, content):
        response = _upload(client, name, content)

        assert response.status_code == 400, response.text


def _sparse_json(records: int) -> bytes:
    """Records that each use a key no other record has: ``records`` x ``records`` cells once read."""
    return json.dumps([{f"k{i}": 1} for i in range(records)], separators=(",", ":")).encode()


class TestSparseJson:
    """The JSON reader unions record keys into a dense frame, so cells a record
    omits count against the limit even though they take no bytes of the file."""

    def test_sparse_json_under_the_byte_cap_is_refused_before_parsing(self, client, db, parse_spy):
        content = _sparse_json(5_000)  # 25,000,000 cells from under 100 KB
        assert len(content) < 100_000

        response = _upload(client, "sparse.json", content)

        assert response.status_code == 413, response.text
        assert response.json()["detail"] == (
            "The uploaded file holds 5,000 rows x 5,000 columns (25,000,000 cells); the limit is 10,485,760 cells."
        )
        assert parse_spy == []
        assert _uploaded_files() == []
        assert db.query(models.Project).count() == 0

    def test_columns_are_the_union_of_flattened_keys(self, client, limits, parse_spy):
        limits(max_dataset_cells=5)
        content = json.dumps([{"a": 1, "meta": {"x": 1}}, {"b": 2, "meta": {"y": 2}}]).encode()

        response = _upload(client, "nested.json", content)

        assert response.status_code == 413, response.text
        assert response.json()["detail"].startswith("The uploaded file holds 2 rows x 4 columns (8 cells)")
        assert parse_spy == []

    def test_sparse_json_within_the_limit_is_accepted(self, client, limits):
        limits(max_dataset_cells=100)

        response = _upload(client, "sparse.json", _sparse_json(10))

        assert response.status_code == 200, response.text
        assert response.json()["total_rows"] == 10
        assert len(response.json()["columns"]) == 10

    @pytest.mark.parametrize(
        "content", [b"{not json", b"[1, 2]", b'[{"a": {"b": {"c": 1}}}]'], ids=["invalid", "scalars", "too-deep"]
    )
    def test_unreadable_json_is_still_a_400(self, client, content):
        response = _upload(client, "bad.json", content)

        assert response.status_code == 400, response.text


class TestEveryUploadPathIsLimited:
    @pytest.mark.parametrize(
        ("path", "data"),
        [
            ("/projects/{id}/files", {}),
            ("/projects/{id}/files/preview", {}),
            ("/projects/{id}/merge/analyze-file", {"left_on": "c0", "right_on": "c0"}),
            ("/projects/{id}/merge/file", {"left_on": "c0", "right_on": "c0"}),
        ],
        ids=["append", "append-preview", "merge-analyze", "merge"],
    )
    def test_refused_with_413_and_nothing_stored(self, client, db, parse_spy, path, data):
        project_id = _project(client)
        files_before = _uploaded_files()
        parse_spy.clear()

        response = client.post(
            path.format(id=project_id),
            files={"file": ("tiny.parquet", _parquet(12_000_000), "application/octet-stream")},
            data=data,
        )

        assert response.status_code == 413, response.text
        assert response.json()["detail"].endswith("the limit is 10,485,760 cells.")
        assert parse_spy == []
        assert _uploaded_files() == files_before
        assert db.query(models.ProjectFile).filter_by(project_id=uuid.UUID(project_id)).count() == 0


class TestUploadLimitsEndpoint:
    def test_reports_the_derived_limits(self, client, limits):
        limits(max_upload_size_bytes=1_000)

        response = client.get("/projects/upload-limits")

        assert response.json() == {
            "max_upload_size_bytes": 1_000,
            "max_dataset_cells": 1_000,
            "max_uncompressed_upload_bytes": 20_000,
        }

    def test_reports_explicit_limits(self, client, limits):
        limits(max_dataset_cells=123, max_uncompressed_upload_bytes=456)

        body = client.get("/projects/upload-limits").json()

        assert (body["max_dataset_cells"], body["max_uncompressed_upload_bytes"]) == (123, 456)
