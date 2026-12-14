"""Parquet binary columns must not crash the upload or the project it creates.

pyarrow reads ``binary``, ``large_binary`` and ``fixed_size_binary`` columns
back as Python ``bytes``. The response encoder decodes ``bytes`` as UTF-8, so
before the read-layer fix an upload with non-UTF-8 bytes raised a raw
UnicodeDecodeError (HTTP 500) after the project row was committed, and the
project could not be opened afterwards. Profiling and quality checks also
raised a raw TypeError (HTTP 500) on any ``bytes`` column, because the ``.str``
accessor refuses it. Bytes cells are converted to text at read time, next to
the nested-value pass: a column of valid UTF-8 decodes, any other column
becomes Python bytes literals, and nulls stay null.
"""

from io import BytesIO

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.services import profiling_service, quality_service, visualization_service
from app.utils.pandas_helpers import read_table_safe

BINARY_TYPES = [pa.binary(), pa.large_binary(), pa.binary(2)]


def _binary_parquet_bytes(binary_type: pa.DataType | None = None) -> bytes:
    table = pa.table(
        {
            "raw": pa.array([b"ab", b"\xff\x00", None, b"ab"], binary_type or pa.binary()),
            "text": pa.array([b"ab", "hé".encode(), None, b"ab"], pa.binary()),
            "n": [1.5, 2.5, 3.5, 4.5],
        }
    )
    buf = BytesIO()
    pq.write_table(table, buf)
    return buf.getvalue()


def _upload_binary(client):
    response = client.post(
        "/projects/upload",
        files={"file": ("binary.parquet", _binary_parquet_bytes(), "application/octet-stream")},
        data={"projectName": "Binary", "projectDescription": "parquet binary test"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("binary_type", BINARY_TYPES, ids=str)
def test_read_converts_bytes_cells_to_text_and_keeps_nulls(tmp_path, binary_type):
    path = tmp_path / "binary.parquet"
    path.write_bytes(_binary_parquet_bytes(binary_type))

    df = read_table_safe(path, use_cache=False)

    # A column with any non-UTF-8 value keeps every value as a bytes literal.
    assert df["raw"].dropna().tolist() == ["b'ab'", "b'\\xff\\x00'", "b'ab'"]
    # A column of valid UTF-8 is text stored as binary, so it decodes.
    assert df["text"].dropna().tolist() == ["ab", "hé", "ab"]
    assert df["raw"].isna().tolist() == [False, False, True, False]
    assert df["text"].isna().tolist() == [False, False, True, False]
    assert df["n"].tolist() == [1.5, 2.5, 3.5, 4.5]


def test_read_leaves_string_columns_untouched(tmp_path):
    path = tmp_path / "plain.parquet"
    pd.DataFrame({"s": ["b'ab'", None, "x"], "n": [1, 2, 3]}).to_parquet(path, index=False)

    df = read_table_safe(path, use_cache=False)

    assert df["s"].dropna().tolist() == ["b'ab'", "x"]
    assert df["n"].tolist() == [1, 2, 3]


def test_binary_columns_profile_assess_and_chart(tmp_path):
    path = tmp_path / "binary.parquet"
    path.write_bytes(_binary_parquet_bytes())
    df = read_table_safe(path, use_cache=False)

    profile = profiling_service.column_profile(df, "raw")
    assert profile["unique_count"] == 2
    assert profile["top_values"][0] == {"value": "b'ab'", "count": 2, "percentage": 66.6667}

    assert profiling_service.dataset_summary(df)["row_count"] == 4
    assert quality_service.assess_quality(df)

    bar = visualization_service.build_bar_chart(df, "raw", None, "count")
    assert bar["series"][0]["data"] == [{"x": "b'ab'", "y": 2.0}, {"x": "b'\\xff\\x00'", "y": 1.0}]
    assert visualization_service.suggest_charts(df)


def test_upload_binary_parquet_then_open_profile_report_and_charts(client):
    uploaded = _upload_binary(client)
    project_id = uploaded["project_id"]
    assert uploaded["rows"][1] == ["b'\\xff\\x00'", "hé", 2.5]
    assert uploaded["rows"][2] == [None, None, 3.5]

    project = client.get(f"/projects/get/{project_id}")
    assert project.status_code == 200, project.text
    assert project.json()["rows"] == uploaded["rows"]

    summary = client.get(f"/projects/{project_id}/profile/summary")
    assert summary.status_code == 200, summary.text
    assert summary.json()["row_count"] == 4
    assert summary.json()["column_count"] == 3

    columns = client.get(f"/projects/{project_id}/profile/columns")
    assert columns.status_code == 200, columns.text

    quality = client.post(f"/projects/{project_id}/quality", json={})
    assert quality.status_code == 200, quality.text

    report = client.get(f"/projects/{project_id}/report")
    assert report.status_code == 200, report.text
    assert report.content.startswith(b"%PDF")

    suggest = client.get(f"/projects/{project_id}/charts/suggest")
    assert suggest.status_code == 200, suggest.text
