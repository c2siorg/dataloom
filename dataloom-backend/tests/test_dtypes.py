"""Tests for dtype mapping and dataframe_to_response dtypes field."""

import random

import pandas as pd
import pytest

from app.utils.pandas_helpers import (
    _DATETIME_SAMPLE_SIZE,
    _infer_datetime_columns,
    _sample_rules_out_datetime,
    dataframe_to_response,
    map_dtype,
)


@pytest.fixture
def sample_df():
    return pd.DataFrame(
        {
            "name": ["Alice", "Bob", "Charlie"],
            "age": [30, 25, 35],
            "city": ["New York", "Los Angeles", "Chicago"],
        }
    )


class TestMapDtype:
    def test_int_column(self, sample_df):
        assert map_dtype(sample_df["age"].dtype) == "int"

    def test_float_column(self):
        df = pd.DataFrame({"val": [1.5, 2.7]})
        assert map_dtype(df["val"].dtype) == "float"

    def test_str_column(self, sample_df):
        assert map_dtype(sample_df["name"].dtype) == "str"

    def test_bool_column(self):
        df = pd.DataFrame({"val": [True, False]})
        assert map_dtype(df["val"].dtype) == "bool"

    def test_datetime_column(self):
        df = pd.DataFrame({"val": pd.to_datetime(["2024-01-01", "2024-06-15"])})
        assert map_dtype(df["val"].dtype) == "datetime"


class TestDataframeToResponse:
    def test_includes_dtypes(self, sample_df):
        response = dataframe_to_response(sample_df)
        assert "dtypes" in response
        assert response["dtypes"]["name"] == "str"
        assert response["dtypes"]["age"] == "int"
        assert response["dtypes"]["city"] == "str"

    def test_dtypes_with_mixed_types(self):
        df = pd.DataFrame(
            {
                "id": [1, 2],
                "score": [9.5, 8.3],
                "active": [True, False],
                "label": ["a", "b"],
            }
        )
        response = dataframe_to_response(df)
        assert response["dtypes"]["id"] == "int"
        assert response["dtypes"]["score"] == "float"
        assert response["dtypes"]["active"] == "bool"
        assert response["dtypes"]["label"] == "str"

    def test_still_includes_columns_rows_row_count(self, sample_df):
        response = dataframe_to_response(sample_df)
        assert response["columns"] == ["name", "age", "city"]
        assert response["row_count"] == 3
        assert len(response["rows"]) == 3

    def test_preserves_nulls_without_coercing_them_to_empty_strings(self):
        df = pd.DataFrame(
            {
                "maybe_missing": [None, ""],
                "score": [float("inf"), 5.5],
                "when": pd.to_datetime(["2024-01-01", None]),
            }
        )

        response = dataframe_to_response(df)

        assert response["rows"][0][0] is None
        assert response["rows"][1][0] == ""
        assert response["rows"][0][1] is None
        assert response["rows"][1][1] == 5.5
        assert response["rows"][0][2] == "2024-01-01"
        assert response["rows"][1][2] is None

    def test_preserves_non_scalar_cells_without_isna_truthiness_errors(self):
        df = pd.DataFrame(
            {
                "payload": [[1, 2], [None], {"ok": True}],
            }
        )

        response = dataframe_to_response(df)

        assert response["rows"][0][0] == [1, 2]
        assert response["rows"][1][0] == [None]
        assert response["rows"][2][0] == {"ok": True}


class TestInferDatetimeColumns:
    def test_year_first_values_in_day_first_column_keep_their_month(self):
        # 13/01/2024 makes the column day-first; that must not turn
        # 2024-02-03 into 2 March.
        values = ["13/01/2024", "2024-02-03", "05/06/2024", "2024-02-03 10:30:00"] * 300
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert result.at[0, "event_date"] == pd.Timestamp("2024-01-13")
        assert result.at[1, "event_date"] == pd.Timestamp("2024-02-03")
        assert result.at[2, "event_date"] == pd.Timestamp("2024-06-05")
        assert result.at[3, "event_date"] == pd.Timestamp("2024-02-03 10:30:00")

    def test_year_first_values_with_mixed_offsets_keep_their_month(self):
        # Mixed offsets take the UTC fallback; year-first values stay year-first.
        values = ["13/01/2024", "2024-02-03T10:00:00Z", "2024-02-03T10:00:00+02:00"] * 300
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert result.at[0, "event_date"] == pd.Timestamp("2024-01-13", tz="UTC")
        assert result.at[1, "event_date"] == pd.Timestamp("2024-02-03 10:00:00", tz="UTC")
        assert result.at[2, "event_date"] == pd.Timestamp("2024-02-03 08:00:00", tz="UTC")

    def test_converts_valid_datetime_column(self):
        df = pd.DataFrame(
            {
                "created_at": [
                    "2024-01-10",
                    "2024-02-11",
                    "2024-03-12",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])
        assert result.at[0, "created_at"] == pd.Timestamp("2024-01-10")

    def test_supports_mixed_datetime_formats(self):
        df = pd.DataFrame(
            {
                "created_at": [
                    "2024-01-10",
                    "11/02/2024",
                    "March 12, 2024",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])

    def test_does_not_convert_bare_years(self):
        df = pd.DataFrame(
            {
                "grad_year": [
                    "2024",
                    "2025",
                    "2023",
                    "2022",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["grad_year"])
        assert result["grad_year"].tolist() == [
            "2024",
            "2025",
            "2023",
            "2022",
        ]

    def test_does_not_convert_numeric_ids(self):
        df = pd.DataFrame(
            {
                "student_id": [
                    "20240101",
                    "20240102",
                    "20240103",
                    "20240104",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["student_id"])
        assert result["student_id"].tolist() == [
            "20240101",
            "20240102",
            "20240103",
            "20240104",
        ]

    def test_does_not_convert_short_codes(self):
        df = pd.DataFrame(
            {
                "code": [
                    "A123",
                    "B456",
                    "C789",
                    "D012",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["code"])

    def test_does_not_convert_partial_dates(self):
        df = pd.DataFrame(
            {
                "period": [
                    "2024-01",
                    "2024-02",
                    "2024-03",
                    "2024-04",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["period"])

    def test_converts_at_exact_eighty_percent_threshold(self):
        df = pd.DataFrame(
            {
                "event_date": [
                    "2024-01-01",
                    "2024-02-01",
                    "2024-03-01",
                    "2024-04-01",
                    "invalid",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["event_date"])
        assert pd.isna(result.at[4, "event_date"])

    def test_does_not_convert_below_eighty_percent_threshold(self):
        df = pd.DataFrame(
            {
                "event_date": [
                    "2024-01-01",
                    "2024-02-01",
                    "2024-03-01",
                    "invalid",
                    "also-invalid",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_does_not_convert_when_date_shaped_values_are_invalid(self):
        df = pd.DataFrame(
            {
                "event_date": [
                    "2024-13-01",
                    "2024-14-02",
                    "2024-15-03",
                    "2024-01-01",
                    "2024-02-01",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_does_not_mutate_original_dataframe(self):
        df = pd.DataFrame(
            {
                "created_at": [
                    "2024-01-01",
                    "2024-02-01",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(df["created_at"])
        assert df["created_at"].tolist() == [
            "2024-01-01",
            "2024-02-01",
        ]

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])
        assert result["created_at"].tolist() == [
            pd.Timestamp("2024-01-01"),
            pd.Timestamp("2024-02-01"),
        ]

    def test_does_not_convert_mixed_type_object_column(self):
        df = pd.DataFrame(
            {
                "value": [
                    "2024-01-01",
                    "2024-02-01",
                    "2024-03-01",
                    "2024-04-01",
                    123,
                ]
            },
            dtype=object,
        )

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["value"])
        assert result["value"].tolist() == [
            "2024-01-01",
            "2024-02-01",
            "2024-03-01",
            "2024-04-01",
            123,
        ]

    def test_converts_datetime_values_with_time(self):
        df = pd.DataFrame(
            {
                "created_at": [
                    "2024-01-10 10:30:00",
                    "2024-02-11 11:45:30",
                    "2024-03-12T12:15:00",
                ]
            }
        )

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])
        assert result.at[0, "created_at"] == pd.Timestamp("2024-01-10 10:30:00")


def _dates(count, start="2024-01-01"):
    return [str(day.date()) for day in pd.date_range(start, periods=count, freq="D")]


def _notes(count):
    return [f"note {index}" for index in range(count)]


class TestSampledPreGate:
    """Columns larger than the sample size take the pre-gate path.

    The existing TestInferDatetimeColumns cases all use a handful of rows, so
    they bypass the gate entirely. These use more rows than the sample size.
    """

    def test_large_text_column_stays_text(self):
        df = pd.DataFrame({"notes": _notes(5000)})

        result = _infer_datetime_columns(df)

        assert result["notes"].dtype == df["notes"].dtype
        assert not pd.api.types.is_datetime64_any_dtype(result["notes"])

    def test_large_date_column_still_converts(self):
        df = pd.DataFrame({"event_date": _dates(5000)})

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_converts_at_exact_threshold_when_shuffled(self):
        values = _dates(4000) + _notes(1000)
        random.Random(0).shuffle(values)
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_does_not_convert_just_below_threshold(self):
        values = _dates(3950) + _notes(1050)
        random.Random(0).shuffle(values)
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_converts_when_junk_is_clustered_at_the_top(self):
        # A head-based sample would see only notes and wrongly reject.
        df = pd.DataFrame({"event_date": _notes(1000) + _dates(4000)})

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_large_mixed_type_column_stays_object(self):
        df = pd.DataFrame({"value": [*_dates(5000), 123]})

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["value"])
        assert result.at[5000, "value"] == 123

    def test_large_column_with_both_date_conventions_stays_text(self):
        values = ["13/01/2024", "01/13/2024"] * 2500
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result["event_date"])

    def test_inference_is_deterministic_across_calls(self):
        values = _dates(4000) + _notes(1000)
        random.Random(0).shuffle(values)
        df = pd.DataFrame({"event_date": values, "notes": _notes(5000)})

        first = _infer_datetime_columns(df)
        second = _infer_datetime_columns(df)

        assert first.dtypes.to_dict() == second.dtypes.to_dict()

    def test_rare_conflicting_conventions_yield_same_result_as_bypassed_gate(self, monkeypatch):
        values = ["05/06/2024"] * 5000 + ["13/01/2024", "01/13/2024"]
        random.Random(0).shuffle(values)
        df = pd.DataFrame({"event_date": values})

        result_with_gate = _infer_datetime_columns(df)

        monkeypatch.setattr("app.utils.pandas_helpers._sample_rules_out_datetime", lambda x: False)
        result_without_gate = _infer_datetime_columns(df)

        assert not pd.api.types.is_datetime64_any_dtype(result_with_gate["event_date"])
        assert result_with_gate["event_date"].tolist() == result_without_gate["event_date"].tolist()
        assert result_with_gate.dtypes.to_dict() == result_without_gate.dtypes.to_dict()


def _per_row_path(monkeypatch):
    """Force the per-row checks, as if every column were mostly unique."""
    monkeypatch.setattr("app.utils.pandas_helpers.sample_exceeds_distinct", lambda series, limit: True)


class TestDistinctValueChecks:
    """Columns with repeated values run the date checks once per distinct value.

    Each case compares against the per-row path, which must give the same result.
    """

    @pytest.mark.parametrize(
        "values",
        [
            pytest.param(_dates(300) * 20, id="repeated_iso_dates"),
            pytest.param(["13/01/2024", "05/06/2024", "28/02/2024"] * 2000, id="repeated_day_first"),
            pytest.param(["01/13/2024", "05/06/2024", "02/28/2024"] * 2000, id="repeated_month_first"),
            pytest.param(["05/06/2024"] * 5000 + ["13/01/2024", "01/13/2024"], id="rare_conflicting_conventions"),
            pytest.param(["2024-01-05", " 2024-01-05", "2024-01-05 "] * 2000, id="whitespace_variants"),
            pytest.param(_dates(40) * 100 + _notes(10) * 100, id="exactly_at_threshold"),
            pytest.param(_dates(39) * 100 + _notes(11) * 100, id="just_below_threshold"),
        ],
    )
    def test_same_result_as_per_row_checks(self, monkeypatch, values):
        random.Random(0).shuffle(values)
        df = pd.DataFrame({"event_date": values})

        distinct_result = _infer_datetime_columns(df)
        _per_row_path(monkeypatch)
        per_row_result = _infer_datetime_columns(df)

        assert distinct_result.dtypes.to_dict() == per_row_result.dtypes.to_dict()
        assert distinct_result["event_date"].equals(per_row_result["event_date"])

    def test_day_first_dates_parse_correctly(self):
        df = pd.DataFrame({"event_date": ["13/01/2024", "05/06/2024"] * 2000})

        result = _infer_datetime_columns(df)

        assert result.at[0, "event_date"] == pd.Timestamp("2024-01-13")
        assert result.at[1, "event_date"] == pd.Timestamp("2024-06-05")

    def test_checks_each_distinct_value_once(self, monkeypatch):
        from app.utils import pandas_helpers

        checked = []
        real_check = pandas_helpers._date_like_pattern

        def counting_check(value):
            checked.append(value)
            return real_check(value)

        monkeypatch.setattr(pandas_helpers, "_date_like_pattern", counting_check)
        df = pd.DataFrame({"event_date": _dates(300) * 20})

        _infer_datetime_columns(df)

        # 1,000 sampled values for the pre-gate, then each of the 300 distinct values once.
        assert len(checked) == _DATETIME_SAMPLE_SIZE + 300

    def test_iso_dates_skip_the_day_first_scan(self, monkeypatch):
        from app.utils import pandas_helpers

        scanned = []
        real_infer = pandas_helpers._infer_dayfirst

        def recording_infer(values):
            scanned.append(len(values))
            return real_infer(values)

        monkeypatch.setattr(pandas_helpers, "_infer_dayfirst", recording_infer)
        timestamps = pd.date_range("2024-01-01", periods=5000, freq="min")
        df = pd.DataFrame({"created_at": [str(ts) for ts in timestamps]})

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])
        # The sampled pre-gate scans its sample; the full column scans nothing,
        # because no ISO value can show day-first vs month-first.
        assert scanned[-1] == 0

    def test_day_first_detected_among_other_date_formats(self):
        # Only DD/MM/YYYY values without a time carry the convention; the
        # month-name values and the values with a time must not hide it.
        values = ["13/01/2024", "05/06/2024", "March 4, 2024", "05/06/2024 10:30"] * 1500
        df = pd.DataFrame({"event_date": values})

        result = _infer_datetime_columns(df)

        assert result.at[0, "event_date"] == pd.Timestamp("2024-01-13")
        assert result.at[1, "event_date"] == pd.Timestamp("2024-06-05")
        assert result.at[3, "event_date"] == pd.Timestamp("2024-06-05 10:30")

    def test_mostly_unique_column_still_converts(self):
        timestamps = pd.date_range("2024-01-01", periods=5000, freq="min")
        df = pd.DataFrame({"created_at": [str(ts) for ts in timestamps]})

        result = _infer_datetime_columns(df)

        assert pd.api.types.is_datetime64_any_dtype(result["created_at"])


class TestSampleRulesOutDatetime:
    def test_small_column_is_never_ruled_out(self):
        non_null = pd.Series(_notes(_DATETIME_SAMPLE_SIZE))

        assert _sample_rules_out_datetime(non_null) is False

    def test_large_text_column_is_ruled_out(self):
        assert _sample_rules_out_datetime(pd.Series(_notes(5000))) is True

    def test_large_date_column_is_not_ruled_out(self):
        assert _sample_rules_out_datetime(pd.Series(_dates(5000))) is False

    def test_non_string_values_rule_the_column_out(self):
        non_null = pd.Series([*_dates(5000), *range(5000)])

        assert _sample_rules_out_datetime(non_null) is True

    def test_conflicting_date_conventions_rule_the_column_out(self):
        non_null = pd.Series(["13/01/2024", "01/13/2024"] * 2500)

        assert _sample_rules_out_datetime(non_null) is True
