"""Tests for the multi-format file registry and format-aware I/O helpers."""

import json

import pandas as pd
import pytest
from fastapi import HTTPException

from app.utils.file_formats import (
    SPREADSHEET_EXPORT_EXTENSIONS,
    TableWriteOptions,
    get_format,
    sanitize_formula_cells,
    supported_extensions,
)
from app.utils.pandas_helpers import read_table_safe, save_table_safe


class TestRegistry:
    def test_supported_extensions(self):
        assert set(supported_extensions()) == {".csv", ".tsv", ".json", ".xls", ".xlsx", ".parquet"}

    def test_get_format_is_case_insensitive(self):
        assert get_format("DATA.CSV").extension == ".csv"

    def test_xls_uses_legacy_excel_media_type(self):
        assert get_format("report.xls").media_type == "application/vnd.ms-excel"

    def test_xls_reader_selects_xlrd(self, tmp_path, monkeypatch):
        path = tmp_path / "report.xls"
        expected = pd.DataFrame({"name": ["Alice"]})

        def fake_read_excel(actual_path, *, engine):
            assert actual_path == path
            assert engine == "xlrd"
            return expected

        monkeypatch.setattr(pd, "read_excel", fake_read_excel)

        assert get_format(path).read(path) is expected

    def test_get_format_unsupported_raises(self):
        with pytest.raises(ValueError, match="Unsupported file format '.txt'"):
            get_format("notes.txt")


class TestRoundTrip:
    """Each format must survive a write → read round-trip via the helpers."""

    @pytest.mark.parametrize("ext", [".csv", ".tsv", ".xlsx", ".parquet"])
    def test_tabular_round_trip(self, ext, tmp_path):
        df = pd.DataFrame({"name": ["Alice", "Bob"], "age": [30, 25]})
        path = tmp_path / f"data{ext}"

        save_table_safe(df, path)
        result = read_table_safe(path)

        pd.testing.assert_frame_equal(result.reset_index(drop=True), df)

    def test_tsv_splits_on_tab_from_fixture(self, tmp_path):
        """Read a hand-authored TSV to prove it splits on tabs, not commas.

        A write→read round-trip can't catch this: if both sides wrongly used a
        comma they'd still agree. Reading content we typed by hand can't be
        fooled — and the comma inside a value confirms it isn't a delimiter.
        """
        path = tmp_path / "data.tsv"
        path.write_text("name\tnote\nAlice\tlives in NYC, USA\n")

        df = read_table_safe(path)

        assert df.columns.tolist() == ["name", "note"]
        assert df.iloc[0]["note"] == "lives in NYC, USA"

    def test_csv_write_uses_delimited_options(self, tmp_path):
        df = pd.DataFrame({"name": ["Alice"], "city": ["Málaga"]})
        path = tmp_path / "data.csv"

        save_table_safe(
            df,
            path,
            TableWriteOptions(delimiter="pipe", include_header=False, encoding="latin-1"),
        )

        assert path.read_bytes() == "Alice|Málaga\n".encode("latin-1")

    def test_tsv_write_defaults_to_tab_with_options(self, tmp_path):
        df = pd.DataFrame({"name": ["Alice"], "note": ["lives in NYC, USA"]})
        path = tmp_path / "data.tsv"

        save_table_safe(df, path, TableWriteOptions(include_header=False))

        assert path.read_text() == "Alice\tlives in NYC, USA\n"

    def test_invalid_delimited_options_are_400(self, tmp_path):
        df = pd.DataFrame({"name": ["Alice"]})
        path = tmp_path / "data.csv"

        with pytest.raises(HTTPException) as exc:
            save_table_safe(df, path, TableWriteOptions(delimiter="colon"))

        assert exc.value.status_code == 400
        assert "Unsupported delimiter" in exc.value.detail

    def test_delimited_encoding_errors_are_400(self, tmp_path):
        df = pd.DataFrame({"name": ["Málaga"]})
        path = tmp_path / "data.csv"

        with pytest.raises(HTTPException) as exc:
            save_table_safe(df, path, TableWriteOptions(encoding="ascii"))

        assert exc.value.status_code == 400
        assert "ascii" in exc.value.detail

    def test_non_delimited_writers_ignore_options(self, tmp_path):
        df = pd.DataFrame({"name": ["Alice"]})
        path = tmp_path / "data.json"

        save_table_safe(df, path, TableWriteOptions(delimiter="colon", include_header=False, encoding="utf-16"))

        assert json.loads(path.read_text()) == [{"name": "Alice"}]

    def test_xls_write_is_rejected_with_clear_message(self, tmp_path):
        df = pd.DataFrame({"name": ["Alice"]})

        with pytest.raises(HTTPException) as exc:
            save_table_safe(df, tmp_path / "data.xls")

        assert exc.value.status_code == 400
        assert exc.value.detail == "Legacy .xls files are read-only; export as .xlsx instead."

    def test_parquet_write_survives_mixed_type_column(self, tmp_path):
        """A mixed-type object column must not crash the parquet writer.

        pyarrow rejects columns holding e.g. both ints and strings; the writer
        stringifies only the rejected column so export never 500s.
        """
        df = pd.DataFrame(
            {
                "id": [1, 2, 3],
                "val": pd.Series([10, "oops", None], dtype=object),
                "nullable_int": pd.Series([1, 2, None], dtype=object),
            }
        )
        path = tmp_path / "mixed.parquet"

        save_table_safe(df, path)  # must not raise
        result = read_table_safe(path)

        assert result["val"].iloc[:2].tolist() == ["10", "oops"]
        assert pd.isna(result["val"].iloc[2])
        assert result["id"].tolist() == [1, 2, 3]
        assert result["nullable_int"].dropna().tolist() == [1, 2]
        assert pd.isna(result["nullable_int"].iloc[2])

    def test_parquet_write_fallback_preserves_missing_values(self, tmp_path):
        """The mixed-type fallback must keep None/NaN as null rather than 'None'/'nan' strings."""
        df = pd.DataFrame(
            {
                "val": [10, "oops", None, float("nan")],
                "city": ["NYC", None, "LA", float("nan")],
            }
        )
        path = tmp_path / "mixed_nulls.parquet"

        save_table_safe(df, path)
        result = read_table_safe(path)

        assert result["val"].iloc[:2].tolist() == ["10", "oops"]
        assert pd.isna(result["val"].iloc[2])
        assert pd.isna(result["val"].iloc[3])
        assert result["city"].iloc[0] == "NYC"
        assert pd.isna(result["city"].iloc[1])
        assert result["city"].iloc[2] == "LA"
        assert pd.isna(result["city"].iloc[3])

    def test_parquet_preserves_dtypes(self, tmp_path):
        """Parquet is binary and should keep integer dtype (unlike CSV)."""
        df = pd.DataFrame({"age": [30, 25]})
        path = tmp_path / "data.parquet"

        save_table_safe(df, path)
        result = read_table_safe(path)

        assert result["age"].dtype == df["age"].dtype

    def test_read_table_safe_infers_datetime_column(self, tmp_path):
        path = tmp_path / "dates.csv"
        path.write_text("created_at,value\n2024-01-01,10\n2024-02-01,20\n2024-03-01,30\n")

        result = read_table_safe(path)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])
        assert pd.api.types.is_integer_dtype(result["value"])
        assert result["created_at"].tolist() == [
            pd.Timestamp("2024-01-01"),
            pd.Timestamp("2024-02-01"),
            pd.Timestamp("2024-03-01"),
        ]

    def test_read_table_safe_preserves_parquet_datetime_like_strings(self, tmp_path):
        path = tmp_path / "dates.parquet"
        expected = pd.DataFrame({"created_at": ["2024-01-01", "2024-02-01", "2024-03-01"]})
        expected.to_parquet(path, index=False)

        result = read_table_safe(path)

        assert result["created_at"].tolist() == expected["created_at"].tolist()
        assert not pd.api.types.is_datetime64_any_dtype(result["created_at"])

    def test_read_table_safe_does_not_infer_string_years_as_datetime(
        self,
        tmp_path,
    ):
        # JSON preserves these values as strings, unlike CSV, which may infer
        # an integer dtype before datetime inference runs.
        path = tmp_path / "years.json"
        path.write_text(
            json.dumps(
                [
                    {"grad_year": "2024"},
                    {"grad_year": "2025"},
                    {"grad_year": "2023"},
                    {"grad_year": "2022"},
                ]
            )
        )

        result = read_table_safe(path)

        assert not pd.api.types.is_datetime64_any_dtype(result["grad_year"])
        assert result["grad_year"].tolist() == [
            "2024",
            "2025",
            "2023",
            "2022",
        ]

    @pytest.mark.parametrize("ext", [".csv", ".tsv"])
    def test_delimited_write_emits_lf_only(self, ext, tmp_path):
        """CSV/TSV must be written with LF line endings, never CRLF (Windows regression)."""
        df = pd.DataFrame({"name": ["Alice", "Bob"], "note": ["plain", "line one\nline two"]})
        path = tmp_path / f"data{ext}"

        get_format(path).write(df, path, TableWriteOptions())

        data = path.read_bytes()
        assert b"\r" not in data
        assert data.count(b"\n") == 4  # header + 2 rows + the newline embedded in a field


class TestJson:
    def test_flat_records(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps([{"name": "Alice", "age": 30}, {"name": "Bob", "age": 25}]))

        df = read_table_safe(path)

        assert df.columns.tolist() == ["name", "age"]
        assert df.iloc[0]["name"] == "Alice"

    def test_single_object_is_treated_as_one_record(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps({"name": "Alice", "age": 30}))

        df = read_table_safe(path)

        assert len(df) == 1

    def test_one_level_nesting_is_flattened(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps([{"name": "Alice", "address": {"city": "NYC", "zip": "10001"}}]))

        df = read_table_safe(path)

        assert "address.city" in df.columns
        assert df.iloc[0]["address.city"] == "NYC"

    def test_arrays_become_json_strings(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps([{"name": "Alice", "tags": ["a", "b"]}]))

        df = read_table_safe(path)

        assert df.iloc[0]["tags"] == '["a", "b"]'

    def test_deep_nesting_rejected_as_400(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps([{"name": "Alice", "address": {"geo": {"lat": 1, "lng": 2}}}]))

        with pytest.raises(HTTPException) as exc:
            read_table_safe(path)
        assert exc.value.status_code == 400
        assert "only one level of nesting" in exc.value.detail

    def test_non_object_records_rejected_as_400(self, tmp_path):
        path = tmp_path / "data.json"
        path.write_text(json.dumps([1, 2, 3]))

        with pytest.raises(HTTPException) as exc:
            read_table_safe(path)
        assert exc.value.status_code == 400

    def test_raw_utf8_read_is_locale_independent(self, tmp_path, monkeypatch):
        """A JSON upload with raw UTF-8 bytes must decode correctly anywhere.

        Most tools emit JSON as raw UTF-8 (ensure_ascii=False), but ``open()``
        without an explicit encoding uses the platform default codec, so the
        same file decodes to mojibake (or raises UnicodeDecodeError) on non-UTF-8
        locales: Western Windows (cp1252), or an ASCII C/POSIX locale in slim
        containers. This can't reproduce on the maintainers' UTF-8 dev boxes, so
        we simulate the platform default by forcing cp1252 whenever the reader
        opens the file in text mode without asking for an encoding.
        """
        import app.utils.file_formats as file_formats

        real_open = open

        def platform_default_open(file, mode="r", *args, **kwargs):
            if "b" not in mode and "encoding" not in kwargs and len(args) < 2:
                kwargs["encoding"] = "cp1252"
            return real_open(file, mode, *args, **kwargs)

        monkeypatch.setattr(file_formats, "open", platform_default_open, raising=False)

        path = tmp_path / "data.json"
        path.write_bytes(json.dumps([{"city": "München", "note": "café"}], ensure_ascii=False).encode("utf-8"))

        df = read_table_safe(path)

        assert df.iloc[0]["city"] == "München"
        assert df.iloc[0]["note"] == "café"

    def test_datetime_columns_round_trip_as_iso_strings_instead_of_epoch(self, tmp_path):
        df = pd.DataFrame(
            {
                "created_at": pd.to_datetime(["2024-01-01", "2024-02-01 12:30:00", None], format="mixed"),
                "ts": pd.to_datetime(["2024-01-01T10:00:00Z", "2024-02-01T15:00:00Z", None], utc=True),
            }
        )
        path = tmp_path / "dates.json"

        save_table_safe(df, path)
        records = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(records[0]["created_at"], str)
        assert records[0]["created_at"].startswith("2024-01-01")
        assert records[2]["created_at"] is None
        assert isinstance(records[0]["ts"], str)
        assert records[0]["ts"].startswith("2024-01-01T10:00:00")
        assert records[2]["ts"] is None

        reloaded = read_table_safe(path)
        assert pd.api.types.is_datetime64_any_dtype(reloaded["created_at"])
        assert pd.api.types.is_datetime64_any_dtype(reloaded["ts"])
        assert reloaded["created_at"].iloc[0] == pd.Timestamp("2024-01-01")
        assert reloaded["created_at"].iloc[1] == pd.Timestamp("2024-02-01 12:30:00")
        assert pd.isna(reloaded["created_at"].iloc[2])
        assert pd.isna(reloaded["ts"].iloc[2])

    def test_timedelta_column_serializes_as_iso_duration_instead_of_epoch(self, tmp_path):
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None])})
        path = tmp_path / "durations.json"

        save_table_safe(df, path)
        records = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(records[0]["dur"], str)
        assert records[0]["dur"].startswith("P")
        assert records[1]["dur"].startswith("P")
        assert records[2]["dur"] is None


class TestHelperErrors:
    def test_missing_file_is_404(self, tmp_path):
        with pytest.raises(HTTPException) as exc:
            read_table_safe(tmp_path / "nope.csv")
        assert exc.value.status_code == 404


class TestSanitizeFormulaCells:
    def test_spreadsheet_extensions_are_the_writable_spreadsheet_formats(self):
        assert frozenset({".csv", ".tsv", ".xlsx"}) == SPREADSHEET_EXPORT_EXTENSIONS

    def test_formula_leading_cells_are_prefixed_with_a_quote(self):
        df = pd.DataFrame(
            {
                "note": [
                    "=1+1",
                    "+2+2+cmd|' /C calc'!A0",
                    "-2+3+cmd|' /C calc'!A0",
                    "@SUM(A1:A10)",
                    "  =1+1",
                    "\t@SUM(A1:A10)",
                ]
            }
        )

        result = sanitize_formula_cells(df)

        assert result["note"].tolist() == [
            "'=1+1",
            "'+2+2+cmd|' /C calc'!A0",
            "'-2+3+cmd|' /C calc'!A0",
            "'@SUM(A1:A10)",
            "'  =1+1",
            "'\t@SUM(A1:A10)",
        ]

    def test_plain_values_and_plain_numbers_are_untouched(self):
        df = pd.DataFrame({"note": ["hello", "-5", "+3.14", "-.5", "1e5", "", "a=b"]})

        result = sanitize_formula_cells(df)

        assert result["note"].tolist() == ["hello", "-5", "+3.14", "-.5", "1e5", "", "a=b"]

    def test_non_text_columns_and_cells_pass_through(self):
        df = pd.DataFrame({"n": [1, -5, 3], "note": ["=1+1", None, "ok"]})

        result = sanitize_formula_cells(df)

        assert result["n"].tolist() == [1, -5, 3]
        assert result["note"].iloc[0] == "'=1+1"
        assert pd.isna(result["note"].iloc[1])
        assert result["note"].iloc[2] == "ok"

    def test_input_frame_is_not_mutated(self):
        df = pd.DataFrame({"note": ["=1+1"]})

        sanitize_formula_cells(df)

        assert df["note"].tolist() == ["=1+1"]

    def test_formula_leading_headers_are_prefixed_with_a_quote(self):
        df = pd.DataFrame(
            {
                "=2+5": ["Alice"],
                "@cmd": ["Bob"],
                "+total": ["Carol"],
                "  -off": ["Dave"],
                "note": ["hello"],
            }
        )

        result = sanitize_formula_cells(df)

        assert list(result.columns) == ["'=2+5", "'@cmd", "'+total", "'  -off", "note"]
        # Cell values are neutralised by the same rule, as before.
        assert result["note"].tolist() == ["hello"]

    def test_plain_number_and_normal_headers_are_untouched(self):
        df = pd.DataFrame({"-5": ["a"], "name": ["b"], 0: ["c"]})

        result = sanitize_formula_cells(df)

        assert list(result.columns) == ["-5", "name", 0]

    def test_header_neutralisation_does_not_mutate_the_input_frame(self):
        df = pd.DataFrame({"=2+5": ["Alice"]})

        sanitize_formula_cells(df)

        assert list(df.columns) == ["=2+5"]


def test_write_xlsx_strips_timezone_from_datetimetz_columns(tmp_path):
    """Exporting timezone-aware datetime columns to .xlsx strips tz info without mutating input."""
    from app.utils.file_formats import _write_xlsx

    df = pd.DataFrame(
        {
            "event": ["a", "b"],
            "ts": pd.to_datetime(["2024-01-01T10:00:00Z", "2024-01-01T12:00:00+02:00"], utc=True),
        }
    )
    out_path = tmp_path / "tz_export.xlsx"

    _write_xlsx(df, out_path)

    assert out_path.exists()
    assert isinstance(df["ts"].dtype, pd.DatetimeTZDtype)
    read_back = pd.read_excel(out_path)
    assert list(read_back["event"]) == ["a", "b"]
    assert len(read_back) == 2
