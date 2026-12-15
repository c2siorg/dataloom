"""Unit tests for transformation service functions."""

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.schemas import FilterCondition, FilterParameters
from app.services.transformation_service import (
    TransformationError,
    add_column,
    add_row,
    advanced_query,
    apply_filter,
    apply_logged_transformation,
    apply_sort,
    cast_data_type,
    change_cell_value,
    concat_columns,
    delete_column,
    delete_row,
    drop_duplicates,
    drop_na,
    fill_empty,
    get_column_type,
    pivot_table,
    rename_column,
    split_column,
    stamp_action_details,
    standardize_case,
    standardize_dates,
    string_replace,
    trim_whitespace,
)


@pytest.fixture
def sample_df():
    """Create a sample DataFrame for transformation tests."""
    return pd.DataFrame(
        {
            "name": ["Alice", "Bob", "Charlie"],
            "age": [30, 25, 35],
            "city": ["New York", "Los Angeles", "Chicago"],
        }
    )


class TestFilter:
    def test_filter_equals_mixed_type_object_column(self):
        df = pd.DataFrame({"id": pd.Series([1, "2", 3, 4], dtype=object), "city": ["Paris", "London", "Rome", "Oslo"]})
        assert apply_filter(df, "id", "=", "1")["city"].tolist() == ["Paris"]
        assert apply_filter(df, "id", "=", "3")["city"].tolist() == ["Rome"]
        assert apply_filter(df, "id", "=", "2")["city"].tolist() == ["London"]

    def test_filter_not_equals_mixed_type_object_column(self):
        df = pd.DataFrame({"id": pd.Series([1, "2", 3, 4], dtype=object)})
        assert len(apply_filter(df, "id", "!=", "2")) == 3
        assert len(apply_filter(df, "id", "!=", "1")) == 3

    def test_filter_uses_exact_column_when_names_differ_by_whitespace(self):
        df = pd.DataFrame([[1, 10], [2, 20], [3, 30]], columns=["Score ", "Score"])

        first = apply_filter(df, "Score ", "=", "1")
        second = apply_filter(df, "Score", "=", "10")

        assert first.to_dict("records") == [{"Score ": 1, "Score": 10}]
        assert second.to_dict("records") == [{"Score ": 1, "Score": 10}]

    def test_filter_ambiguous_stripped_name_raises(self):
        df = pd.DataFrame([[1, 10]], columns=["Score ", " Score"])

        with pytest.raises(TransformationError, match="ambiguous"):
            apply_filter(df, "Score", "=", "1")

    def test_filter_matches_stripped_name_when_unique(self):
        df = pd.DataFrame({"Score ": [1, 2]})

        assert apply_filter(df, "Score", "=", "2")["Score "].tolist() == [2]

    def test_filter_equals_string_case_insensitive(self, sample_df):
        df = pd.DataFrame({"Payment_Type": ["Cash", "CASH", "cash", "CARD"]})
        result = apply_filter(df, "Payment_Type", "=", "cash")
        assert len(result) == 3  # Should match Cash, CASH, cash

    def test_filter_equals_numeric_unchanged(self, sample_df):
        result = apply_filter(sample_df, "age", "=", "30")
        assert len(result) == 1
        assert result.iloc[0]["name"] == "Alice"

    def test_filter_equals_string(self, sample_df):
        result = apply_filter(sample_df, "name", "=", "Alice")
        assert len(result) == 1
        assert result.iloc[0]["name"] == "Alice"

    def test_filter_equals_boolean(self):
        df = pd.DataFrame({"name": ["a", "b", "c"], "active": [True, False, True]})
        for value in ("True", "true", "yes", "1"):
            assert apply_filter(df, "active", "=", value)["name"].tolist() == ["a", "c"]
        assert apply_filter(df, "active", "=", "False")["name"].tolist() == ["b"]

    def test_filter_not_equal_boolean(self):
        df = pd.DataFrame({"name": ["a", "b", "c"], "active": [True, False, True]})
        assert apply_filter(df, "active", "!=", "true")["name"].tolist() == ["b"]

    def test_filter_invalid_boolean_value(self):
        df = pd.DataFrame({"active": [True, False]})
        with pytest.raises(TransformationError, match="Invalid boolean value"):
            apply_filter(df, "active", "=", "maybe")

    def test_filter_numeric_nan_equals_raises(self):
        # NaN never equals anything, not even itself, so "=" would silently
        # return no rows even when the column holds NaN values.
        df = pd.DataFrame({"qty": [1.0, float("nan"), 3.0]})
        with pytest.raises(TransformationError, match="Invalid numeric value"):
            apply_filter(df, "qty", "=", "nan")

    def test_filter_numeric_nan_not_equals_raises(self):
        # "!=" has the mirror-image lie: it returns every row, NaN ones included.
        df = pd.DataFrame({"qty": [1.0, float("nan"), 3.0]})
        with pytest.raises(TransformationError, match="Invalid numeric value"):
            apply_filter(df, "qty", "!=", "nan")

    def test_filter_numeric_inf_still_compares(self):
        # Infinity is a well-defined comparison value, so it stays allowed.
        df = pd.DataFrame({"qty": [1.0, float("inf"), 3.0]})
        result = apply_filter(df, "qty", "=", "inf")
        assert len(result) == 1
        assert result.iloc[0]["qty"] == float("inf")

    def test_filter_greater_than_numeric(self, sample_df):
        result = apply_filter(sample_df, "age", ">", "28")
        assert len(result) == 2

    def test_filter_less_than(self, sample_df):
        result = apply_filter(sample_df, "age", "<", "30")
        assert len(result) == 1

    def test_filter_invalid_column(self, sample_df):
        with pytest.raises(TransformationError, match="not found"):
            apply_filter(sample_df, "nonexistent", "=", "value")

    def test_filter_not_equal(self, sample_df):
        result = apply_filter(sample_df, "name", "!=", "Alice")
        assert len(result) == 2
        assert "Alice" not in result["name"].values

    def test_filter_contains(self, sample_df):
        result = apply_filter(sample_df, "name", "contains", "li")
        assert len(result) == 2  # Alice and Charlie
        assert "Bob" not in result["name"].values

    def test_filter_contains_literal_metacharacters(self):
        """contains should match values with regex metacharacters literally, not crash."""
        df = pd.DataFrame({"c": ["price (USD)", "plain"]})
        result = apply_filter(df, "c", "contains", "(")
        assert len(result) == 1
        assert result.iloc[0]["c"] == "price (USD)"

    def test_filter_contains_dot_is_literal(self):
        """A '.' in the search value should match a literal dot, not any character."""
        df = pd.DataFrame({"c": ["a.b", "axb", "a+b"]})
        result = apply_filter(df, "c", "contains", "a.b")
        assert len(result) == 1
        assert result.iloc[0]["c"] == "a.b"

    def test_filter_invalid_condition(self, sample_df):
        with pytest.raises(TransformationError, match="Unsupported"):
            apply_filter(sample_df, "name", "invalid", "Alice")

    def test_filter_invalid_datetime_value(self):
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", "2024-02-01"])})
        with pytest.raises(TransformationError, match="Invalid datetime value"):
            apply_filter(df, "when", ">", "not-a-date")

    def test_filter_valid_datetime_value_still_filters(self):
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", "2024-02-01"])})
        result = apply_filter(df, "when", ">", "2024-01-15")
        assert len(result) == 1
        assert str(result.iloc[0]["when"]) == "2024-02-01 00:00:00"

    def test_filter_invalid_timedelta_value(self):
        # A timedelta column had no parseability check, so an unparseable
        # value silently returned no rows for "=" and every row (NaT ones
        # included) for "!=" — the same silent-wrong-result pair as the
        # datetime (#619) and numeric-NaN (#659) filters.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None])})
        for condition in ("=", "!=", ">", "<", ">=", "<="):
            with pytest.raises(TransformationError, match="Invalid timedelta value"):
                apply_filter(df, "dur", condition, "garbage")

    def test_filter_valid_timedelta_value_still_filters(self):
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None]), "name": ["a", "b", "c"]})
        assert apply_filter(df, "dur", "=", "1 days")["name"].tolist() == ["a"]
        assert apply_filter(df, "dur", ">", "1 days")["name"].tolist() == ["b"]
        # "contains" matches the string form and is not a comparison op,
        # so it keeps working on the unvalidated path.
        assert apply_filter(df, "dur", "contains", "days")["name"].tolist() == ["a", "b"]

    def test_filter_mixed_type_column_ordering_is_client_error(self):
        df = pd.DataFrame({"a": [1, "two", 3.0]})
        with pytest.raises(TransformationError, match="Cannot apply filter condition"):
            apply_filter(df, "a", ">", "2")

    def test_filter_not_contains_case_insensitive_and_keeps_nan(self):
        df = pd.DataFrame(
            {
                "id": [1, 2, 3, 4],
                "email": ["alice@example.com", "BOB@TEST.ORG", None, "carol@test.io"],
            }
        )
        result = apply_filter(df, "email", "not_contains", "@test.")
        assert result["id"].tolist() == [1, 3]

    def test_filter_not_contains_keeps_nan_even_when_searching_nan_text(self):
        df = pd.DataFrame({"id": [1, 2, 3], "note": ["nanobot", np.nan, "plain"]})
        result = apply_filter(df, "note", "not_contains", "nan")
        assert result["id"].tolist() == [2, 3]

    def test_filter_not_contains_literal_metacharacters(self):
        df = pd.DataFrame({"c": ["a.b", "axb", "price (USD)"]})
        assert apply_filter(df, "c", "not_contains", "a.b")["c"].tolist() == ["axb", "price (USD)"]
        assert apply_filter(df, "c", "not_contains", "(")["c"].tolist() == ["a.b", "axb"]

    def test_filter_not_contains_numeric_and_empty_result(self):
        df = pd.DataFrame({"code": [1234, 1299]})
        assert apply_filter(df, "code", "not_contains", "99")["code"].tolist() == [1234]
        empty = apply_filter(df, "code", "not_contains", "12")
        assert empty.empty
        assert list(empty.columns) == ["code"]

    def test_filter_starts_with_case_insensitive_and_excludes_nan(self):
        df = pd.DataFrame({"sku": ["INV-001", "inv-002", "ORD-003", None, np.nan]})
        result = apply_filter(df, "sku", "starts_with", "INV-")
        assert result["sku"].tolist() == ["INV-001", "inv-002"]
        # NaN must never match as the literal string "nan"
        assert apply_filter(df, "sku", "starts_with", "n").empty

    def test_filter_starts_with_numeric_column(self):
        df = pd.DataFrame({"code": [1234, 5678, 1299]})
        result = apply_filter(df, "code", "starts_with", "12")
        assert result["code"].tolist() == [1234, 1299]

    def test_filter_starts_with_literal_metacharacters_and_empty_result(self):
        df = pd.DataFrame({"c": ["a.b_file", "axb_file", "(draft) doc"]})
        assert apply_filter(df, "c", "starts_with", "a.b")["c"].tolist() == ["a.b_file"]
        assert apply_filter(df, "c", "starts_with", "(")["c"].tolist() == ["(draft) doc"]
        empty = apply_filter(df, "c", "starts_with", "zzz")
        assert empty.empty
        assert list(empty.columns) == ["c"]

    def test_filter_ends_with_case_insensitive_and_excludes_nan(self):
        df = pd.DataFrame({"file": ["report.pdf", "INVOICE.PDF", "notes.txt", None, np.nan]})
        result = apply_filter(df, "file", "ends_with", ".pdf")
        assert result["file"].tolist() == ["report.pdf", "INVOICE.PDF"]
        # NaN must never match as the literal string "nan"
        empty = apply_filter(df, "file", "ends_with", "n")
        assert empty.empty
        assert list(empty.columns) == ["file"]

    def test_filter_ends_with_numeric_and_literal_metacharacters(self):
        num_df = pd.DataFrame({"code": [1234, 5634, 5678]})
        assert apply_filter(num_df, "code", "ends_with", "34")["code"].tolist() == [1234, 5634]

        meta_df = pd.DataFrame({"c": ["ver_a.b", "ver_axb", "price (USD", "plain"]})
        assert apply_filter(meta_df, "c", "ends_with", "a.b")["c"].tolist() == ["ver_a.b"]
        assert apply_filter(meta_df, "c", "ends_with", "(").empty
        assert apply_filter(meta_df, "c", "ends_with", "(usd")["c"].tolist() == ["price (USD"]

    def test_filter_is_empty_and_is_not_empty(self):
        df = pd.DataFrame(
            {
                "id": [1, 2, 3, 4],
                "city": ["Paris", None, "Rome", np.nan],
                "amount": [10.0, np.nan, 30.0, 40.0],
            }
        )
        assert apply_filter(df, "city", "is_empty")["id"].tolist() == [2, 4]
        assert apply_filter(df, "city", "is_not_empty")["id"].tolist() == [1, 3]
        assert apply_filter(df, "amount", "is_empty", "")["id"].tolist() == [2]
        assert apply_filter(df, "amount", "is_not_empty", "")["id"].tolist() == [1, 3, 4]

        # Empty result when no missing values exist (or when all values are missing)
        no_empty = apply_filter(df, "id", "is_empty")
        assert no_empty.empty
        assert list(no_empty.columns) == ["id", "city", "amount"]

        all_missing = pd.DataFrame({"x": [None, np.nan]})
        none_filled = apply_filter(all_missing, "x", "is_not_empty")
        assert none_filled.empty
        assert list(none_filled.columns) == ["x"]

    def test_filter_parameters_schema_value_optional_only_for_empty_checks(self):
        for cond in (FilterCondition.IS_EMPTY, FilterCondition.IS_NOT_EMPTY, "is_empty", "is_not_empty"):
            params = FilterParameters(column="city", condition=cond)
            assert params.value == ""

        for cond in ("=", "!="):
            with pytest.raises(ValidationError):
                FilterParameters(column="city", condition=cond)
            params = FilterParameters(column="city", condition=cond, value="")
            assert params.value == ""

        for cond in (">", "<", ">=", "<=", "contains", "not_contains", "starts_with", "ends_with"):
            with pytest.raises(ValidationError):
                FilterParameters(column="city", condition=cond)
            with pytest.raises(ValidationError):
                FilterParameters(column="city", condition=cond, value="")

    def test_filter_distinguishes_empty_string_from_null(self):
        df = pd.DataFrame(
            {
                "id": [1, 2, 3, 4],
                "note": ["", None, np.nan, "hello"],
            }
        )
        assert apply_filter(df, "note", "=", "")["id"].tolist() == [1]
        assert apply_filter(df, "note", "!=", "")["id"].tolist() == [2, 3, 4]
        assert apply_filter(df, "note", "is_empty")["id"].tolist() == [2, 3]
        assert apply_filter(df, "note", "is_not_empty")["id"].tolist() == [1, 4]

    def test_filter_nullable_int64_with_na_handles_all_comparisons(self):
        df = pd.DataFrame({"qty": pd.Series([1, pd.NA, 3, 5], dtype="Int64"), "name": ["a", "b", "c", "d"]})
        assert apply_filter(df, "qty", "=", "3")["name"].tolist() == ["c"]
        assert apply_filter(df, "qty", "!=", "3")["name"].tolist() == ["a", "b", "d"]
        assert apply_filter(df, "qty", ">", "2")["name"].tolist() == ["c", "d"]
        assert apply_filter(df, "qty", "<", "3")["name"].tolist() == ["a"]
        assert apply_filter(df, "qty", ">=", "3")["name"].tolist() == ["c", "d"]
        assert apply_filter(df, "qty", "<=", "3")["name"].tolist() == ["a", "c"]

    def test_filter_nullable_boolean_with_na_handles_comparisons(self):
        df = pd.DataFrame({"flag": pd.Series([True, pd.NA, False], dtype="boolean"), "name": ["a", "b", "c"]})
        assert apply_filter(df, "flag", "=", "true")["name"].tolist() == ["a"]
        assert apply_filter(df, "flag", "=", "false")["name"].tolist() == ["c"]
        assert apply_filter(df, "flag", "!=", "true")["name"].tolist() == ["b", "c"]
        assert apply_filter(df, "flag", ">", "false")["name"].tolist() == ["a"]
        assert apply_filter(df, "flag", "<", "true")["name"].tolist() == ["c"]
        assert apply_filter(df, "flag", ">=", "true")["name"].tolist() == ["a"]
        assert apply_filter(df, "flag", "<=", "false")["name"].tolist() == ["c"]

    def test_filter_after_cast_to_integer_and_boolean_with_missing_values(self):
        df = pd.DataFrame({"qty": ["1", None, "3"], "flag": ["true", "", "false"], "name": ["a", "b", "c"]})
        casted = cast_data_type(cast_data_type(df, "qty", "integer"), "flag", "boolean")
        assert apply_filter(casted, "qty", "=", "1")["name"].tolist() == ["a"]
        assert apply_filter(casted, "qty", "!=", "1")["name"].tolist() == ["b", "c"]
        assert apply_filter(casted, "flag", "=", "false")["name"].tolist() == ["c"]
        assert apply_filter(casted, "flag", "!=", "false")["name"].tolist() == ["a", "b"]


class TestSort:
    def test_sort_ascending(self, sample_df):
        result = apply_sort(sample_df, "age", True)
        assert result.iloc[0]["age"] == 25

    def test_sort_descending(self, sample_df):
        result = apply_sort(sample_df, "age", False)
        assert result.iloc[0]["age"] == 35

    def test_sort_invalid_column(self, sample_df):
        with pytest.raises(TransformationError):
            apply_sort(sample_df, "nonexistent", True)

    def test_sort_mixed_type_column(self):
        """A column holding mixed Python types — e.g. from a JSON upload whose
        records disagree on a key's type — cannot be compared element-wise.
        Sorting it must fail as a TransformationError, not as a raw TypeError
        that the endpoint can only answer with a 500."""
        df = pd.DataFrame({"v": [1, "x", 2.5], "name": ["a", "b", "c"]})
        with pytest.raises(TransformationError, match="mixed types"):
            apply_sort(df, "v", True)

    def test_sort_mixed_type_column_via_criteria(self):
        df = pd.DataFrame({"v": [1, "x", 2.5], "name": ["a", "b", "c"]})
        with pytest.raises(TransformationError, match="mixed types"):
            apply_sort(df, criteria=[{"column": "v", "ascending": True}])

    def test_multi_column_sort(self, sample_df):
        """Multi-column sort should sort by multiple criteria in order."""
        criteria = [
            {"column": "age", "ascending": True},
            {"column": "name", "ascending": False},
        ]
        result = apply_sort(sample_df, criteria=criteria)
        # Verify actual row order — age ascending: Bob(25), Alice(30), Charlie(35)
        assert list(result["age"]) == [25, 30, 35]
        assert list(result["name"]) == ["Bob", "Alice", "Charlie"]
        assert list(result.columns) == list(sample_df.columns)
        assert len(result) == len(sample_df)

    def test_multi_column_sort_empty_criteria(self, sample_df):
        """Empty criteria list should raise TransformationError."""
        with pytest.raises(TransformationError, match="At least one sort criterion is required"):
            apply_sort(sample_df, criteria=[])

    def test_multi_column_sort_missing_column(self, sample_df):
        """Missing column in criteria should raise TransformationError."""
        with pytest.raises(TransformationError, match="Column name is required"):
            apply_sort(sample_df, criteria=[{"column": "", "ascending": True}])

    def test_multi_column_sort_invalid_column(self, sample_df):
        """Invalid column name should raise TransformationError."""
        with pytest.raises(TransformationError, match="not found"):
            apply_sort(sample_df, criteria=[{"column": "nonexistent", "ascending": True}])


class TestAddRow:
    def test_add_row_at_beginning(self, sample_df):
        result = add_row(sample_df, 0)
        assert len(result) == 4
        assert result.iloc[0].isna().all()

    def test_add_row_at_end(self, sample_df):
        result = add_row(sample_df, 3)
        assert len(result) == 4

    def test_add_row_out_of_range(self, sample_df):
        with pytest.raises(TransformationError):
            add_row(sample_df, -1)

    def test_add_row_keeps_numeric_columns_numeric(self, sample_df):
        """A blank row must not turn numeric columns into text (#649)."""
        result = add_row(sample_df, 1)
        assert pd.api.types.is_integer_dtype(result["age"])
        assert result["age"][0] == 30
        assert pd.isna(result["age"][1])

        floats = add_row(pd.DataFrame({"price": [1.5, 2.5]}), 1)
        assert floats["price"].dtype == float

    def test_add_row_keeps_boolean_columns_boolean(self):
        """A blank row must not turn a bool column into object dtype."""
        df = pd.DataFrame({"active": [True, False]})
        result = add_row(df, 1)
        assert get_column_type(result, "active") == "boolean"
        assert result["active"][0]
        assert pd.isna(result["active"][1])
        assert not result["active"][2]

    def test_add_row_then_sort_and_filter_numeric_column(self, sample_df):
        """Sort and filter on a numeric column still work after adding a row (#649)."""
        result = add_row(sample_df, 1)
        assert apply_sort(result, "age")["age"].dropna().tolist() == [25, 30, 35]
        assert apply_filter(result, "age", ">", "28")["age"].tolist() == [30, 35]


class TestDeleteRow:
    def test_delete_row(self, sample_df):
        result = delete_row(sample_df, 1)
        assert len(result) == 2
        assert "Bob" not in result["name"].values

    def test_delete_row_out_of_range(self, sample_df):
        with pytest.raises(TransformationError):
            delete_row(sample_df, 10)

    def test_delete_row_uses_position_after_sort(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B", "C"],
                "age": [30, 20, 40],
            }
        )

        sorted_df = apply_sort(df, "age", ascending=True)
        result = delete_row(sorted_df, 0)

        assert result["name"].tolist() == ["A", "C"]


class TestApplyLoggedTransformationFilterSort:
    """Replay must cover filter and sort — both are logged by the transform endpoint
    and must replay cleanly during revert. Regression: revert previously raised
    "Unknown action type in log replay: filter"."""

    def test_filter_replay_matches_apply_filter(self, sample_df):
        details = {"parameters": {"column": "age", "condition": ">=", "value": "28"}}
        replayed = apply_logged_transformation(sample_df, "filter", details)
        direct = apply_filter(sample_df, "age", ">=", "28")
        pd.testing.assert_frame_equal(replayed, direct)

    @pytest.mark.parametrize(
        ("condition", "params"),
        [
            ("not_contains", {"column": "city", "condition": "not_contains", "value": "york"}),
            ("starts_with", {"column": "name", "condition": "starts_with", "value": "al"}),
            ("ends_with", {"column": "city", "condition": "ends_with", "value": "go"}),
            ("is_empty", {"column": "city", "condition": "is_empty"}),
            ("is_not_empty", {"column": "city", "condition": "is_not_empty"}),
            ("is_not_empty", {"column": "city", "condition": "is_not_empty", "value": ""}),
        ],
    )
    def test_expanded_filter_operators_replay_matches_apply_filter(self, condition, params):
        df = pd.DataFrame(
            {
                "name": ["Alice", "Bob", "Charlie"],
                "city": ["New York", None, "Chicago"],
            }
        )
        replayed = apply_logged_transformation(df, "filter", {"parameters": params})
        direct = apply_filter(df, params["column"], condition, params.get("value", ""))
        pd.testing.assert_frame_equal(replayed, direct)

    def test_sort_replay_matches_apply_sort(self, sample_df):
        details = {"sort_params": {"column": "age", "ascending": False}}
        replayed = apply_logged_transformation(sample_df, "sort", details)
        direct = apply_sort(sample_df, "age", False)
        pd.testing.assert_frame_equal(replayed, direct)

    def test_filter_neq_replay_preserves_historical_and_new_null_semantics(self):
        df = pd.DataFrame({"qty": ["1", None, "3"], "row": ["a", "b", "c"]})
        cast_details = {"cast_data_type_params": {"column": "qty", "target_type": "integer"}}
        casted = apply_logged_transformation(df, "castDataType", cast_details, replay=True)

        historical_details = {"parameters": {"column": "qty", "condition": "!=", "value": "1"}}
        historical_replay = apply_logged_transformation(casted, "filter", historical_details, replay=True)
        assert historical_replay["row"].tolist() == ["c"]

        new_details = stamp_action_details("filter", historical_details)
        new_replay = apply_logged_transformation(casted, "filter", new_details, replay=True)
        assert new_replay["row"].tolist() == ["b", "c"]

        # Pipeline runs (replay=False) always use the new null-preserving semantics.
        pipeline_run = apply_logged_transformation(casted, "filter", historical_details)
        assert pipeline_run["row"].tolist() == ["b", "c"]

    def test_filter_neq_replay_nullable_boolean_historical_and_new(self):
        df = pd.DataFrame({"flag": ["true", None, "false"], "row": ["a", "b", "c"]})
        casted = cast_data_type(df, "flag", "boolean")

        historical_details = {"parameters": {"column": "flag", "condition": "!=", "value": "true"}}
        assert apply_logged_transformation(casted, "filter", historical_details, replay=True)["row"].tolist() == ["c"]

        new_details = stamp_action_details("filter", historical_details)
        assert apply_logged_transformation(casted, "filter", new_details, replay=True)["row"].tolist() == ["b", "c"]

    def test_http_filter_neq_nullable_int_checkpoint_revert_preserves_na(self, client, monkeypatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_data = "row,qty\n1,1\n2,\n3,3\n"
        upload_res = client.post(
            "/projects/upload",
            files={"file": ("nullable_filter.csv", csv_data.encode("utf-8"), "text/csv")},
            data={"projectName": "Nullable Filter Replay", "projectDescription": "Test fixture"},
        )
        assert upload_res.status_code == 200
        proj_id = upload_res.json()["project_id"]

        cast_res = client.post(
            f"/projects/{proj_id}/transform",
            json={
                "operation_type": "castDataType",
                "cast_data_type_params": {"column": "qty", "target_type": "integer"},
            },
        )
        assert cast_res.status_code == 200

        filter_res = client.post(
            f"/projects/{proj_id}/transform",
            json={"operation_type": "filter", "parameters": {"column": "qty", "condition": "!=", "value": "1"}},
        )
        assert filter_res.status_code == 200
        assert [r[0] for r in filter_res.json()["rows"]] == [2, 3]

        save_res = client.post(f"/projects/{proj_id}/save", params={"commit_message": "filtered"})
        assert save_res.status_code == 200
        checkpoints_res = client.get(f"/logs/checkpoints/{proj_id}")
        assert checkpoints_res.status_code == 200
        checkpoint_id = checkpoints_res.json()[-1]["id"]

        del_res = client.post(
            f"/projects/{proj_id}/transform",
            json={"operation_type": "delRow", "row_params": {"index": 0}},
        )
        assert del_res.status_code == 200
        assert [r[0] for r in del_res.json()["rows"]] == [3]

        revert_res = client.post(f"/projects/{proj_id}/revert", params={"checkpoint_id": checkpoint_id})
        assert revert_res.status_code == 200
        assert [r[0] for r in revert_res.json()["rows"]] == [2, 3]


class TestApplyLoggedTransformationDelRow:
    """Replay must match live delete_row (RangeIndex) for save/checkpoint consistency."""

    def test_del_row_replay_matches_delete_row(self, sample_df):
        details = {"row_params": {"index": 1}}
        replayed = apply_logged_transformation(sample_df, "delRow", details)
        direct = delete_row(sample_df, 1)
        pd.testing.assert_frame_equal(replayed, direct)
        assert replayed.index.equals(pd.RangeIndex(len(replayed)))

    def test_del_row_replay_out_of_range(self, sample_df):
        with pytest.raises(TransformationError):
            apply_logged_transformation(sample_df, "delRow", {"row_params": {"index": 99}})

    def test_chained_del_row_replay_keeps_range_index(self, sample_df):
        df = apply_logged_transformation(sample_df, "delRow", {"row_params": {"index": 2}})
        df = apply_logged_transformation(df, "delRow", {"row_params": {"index": 0}})
        assert len(df) == 1
        assert df.index.equals(pd.RangeIndex(1))
        assert df.iloc[0]["name"] == "Bob"


class TestAddColumn:
    def test_add_column(self, sample_df):
        result = add_column(sample_df, 1, "email")
        assert "email" in result.columns
        assert list(result.columns).index("email") == 1

    def test_add_column_out_of_range(self, sample_df):
        with pytest.raises(TransformationError):
            add_column(sample_df, -1, "test")

    def test_add_column_duplicate_name(self, sample_df):
        with pytest.raises(TransformationError, match="already exists"):
            add_column(sample_df, 1, "name")

    def test_add_column_whitespace_collision(self, sample_df):
        with pytest.raises(TransformationError, match="already exists"):
            add_column(sample_df, 0, " name ")


class TestDeleteColumn:
    def test_delete_column(self, sample_df):
        result = delete_column(sample_df, 1)
        assert "age" not in result.columns

    def test_delete_column_out_of_range(self, sample_df):
        with pytest.raises(TransformationError):
            delete_column(sample_df, 10)

    def test_delete_last_column_raises(self):
        # A zero-column frame cannot be saved and re-read (an empty CSV has
        # no columns to parse), so deleting the only column must be refused.
        df = pd.DataFrame({"only": [1, 2, 3]})
        with pytest.raises(TransformationError, match="only remaining column"):
            delete_column(df, 0)

    def test_delete_column_from_two_columns_works(self):
        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        result = delete_column(df, 0)
        assert result.columns.tolist() == ["b"]


class TestChangeCellValue:
    def test_change_cell(self, sample_df):
        result = change_cell_value(sample_df, 0, 1, "Alice Updated")

        assert result.iloc[0]["name"] == "Alice Updated"

    # out-of-bounds indices — col_index is 1-based, row_index is 0-based
    def test_negative_row_index_raises(self, sample_df):
        with pytest.raises(TransformationError, match="out of bounds"):
            change_cell_value(sample_df, -1, 1, "x")

    def test_negative_col_index_raises(self, sample_df):
        # col_index < 1 must be rejected, not silently wrap to the last column.
        with pytest.raises(TransformationError, match="out of bounds"):
            change_cell_value(sample_df, 0, 0, "x")

    def test_row_index_past_end_raises(self, sample_df):
        with pytest.raises(TransformationError, match="out of bounds"):
            change_cell_value(sample_df, len(sample_df), 1, "x")

    def test_col_index_past_end_raises(self, sample_df):
        with pytest.raises(TransformationError, match="out of bounds"):
            change_cell_value(
                sample_df,
                0,
                len(sample_df.columns) + 1,
                "x",
            )

    # int column — frontend always sends strings
    def test_int_cell_with_numeric_string_preserves_dtype(self, sample_df):
        result = change_cell_value(sample_df, 0, 2, "31")

        assert result.iloc[0]["age"] == 31
        assert pd.api.types.is_integer_dtype(result["age"].dtype)

    def test_int_cell_with_fractional_string_promotes_column_to_object(
        self,
        sample_df,
    ):
        # A fractional value cannot be represented by an integer dtype. The
        # column is promoted to object instead of float64 so existing large
        # integers retain their exact values.
        result = change_cell_value(sample_df, 0, 2, "31.7")

        assert result.iloc[0]["age"] == pytest.approx(31.7)
        assert result["age"].dtype == object

        # Existing integer values remain integers instead of being coerced to
        # float64.
        assert result.iloc[1]["age"] == sample_df.iloc[1]["age"]
        assert isinstance(result.iloc[1]["age"], (int, np.integer))

    def test_int_cell_with_decimal_whole_number_promotes_column_to_object(
        self,
        sample_df,
    ):
        # Decimal-formatted input follows the decimal parsing path even when
        # its fractional component is zero.
        result = change_cell_value(sample_df, 0, 2, "31.0")

        assert result.iloc[0]["age"] == pytest.approx(31.0)
        assert result["age"].dtype == object

        # Existing integer values remain exact and are not converted to
        # float64.
        assert result.iloc[1]["age"] == sample_df.iloc[1]["age"]
        assert isinstance(result.iloc[1]["age"], (int, np.integer))

    def test_int_cell_preserves_precision_for_large_integer_string(
        self,
        sample_df,
    ):
        # 2^53 + 1 cannot be represented exactly as float64. Parsing valid
        # integer strings directly with int() preserves the value.
        result = change_cell_value(
            sample_df,
            0,
            2,
            "9007199254740993",
        )

        assert result.iloc[0]["age"] == 9007199254740993
        assert pd.api.types.is_integer_dtype(result["age"].dtype)

    def test_int_cell_with_overflowing_exponent_raises(self, sample_df):
        # Non-finite numeric values must be rejected rather than converting the
        # column to object and preserving the invalid string.
        with pytest.raises(
            TransformationError,
            match="finite number",
        ):
            change_cell_value(sample_df, 0, 2, "1e500")

    def test_int_cell_with_non_numeric_string_raises(self, sample_df):
        with pytest.raises(
            TransformationError,
            match="Expected an integer or decimal value",
        ):
            change_cell_value(sample_df, 0, 2, "hello")

    def test_int_cell_value_above_int64_max_raises(self, sample_df):
        # 2**63 does not fit int64: assigning it made pandas raise an
        # uncaught AssertionError (HTTP 500) instead of a client error.
        with pytest.raises(TransformationError, match="out of range"):
            change_cell_value(sample_df, 0, 2, 2**63)

    def test_int_cell_value_above_int64_max_as_string_raises(self, sample_df):
        # The frontend sends cell values as strings, so the same overflow
        # must be rejected in string form too.
        with pytest.raises(TransformationError, match="out of range"):
            change_cell_value(sample_df, 0, 2, "9223372036854775808")

    def test_int_cell_value_below_int64_min_raises(self, sample_df):
        with pytest.raises(TransformationError, match="out of range"):
            change_cell_value(sample_df, 0, 2, -(2**63) - 1)

    def test_int_cell_value_at_int64_bounds_accepted(self, sample_df):
        result = change_cell_value(sample_df, 0, 2, 2**63 - 1)
        assert result.iloc[0]["age"] == 2**63 - 1
        assert pd.api.types.is_integer_dtype(result["age"].dtype)

        result = change_cell_value(sample_df, 0, 2, -(2**63))
        assert result.iloc[0]["age"] == -(2**63)
        assert pd.api.types.is_integer_dtype(result["age"].dtype)

    def test_invalid_int_edit_does_not_modify_original_dataframe(
        self,
        sample_df,
    ):
        original = sample_df.copy(deep=True)

        with pytest.raises(TransformationError):
            change_cell_value(sample_df, 0, 2, "hello")

        pd.testing.assert_frame_equal(sample_df, original)
        assert pd.api.types.is_integer_dtype(sample_df["age"].dtype)

    # float column
    def test_float_cell_with_decimal_string(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "score": [1.0, 2.0],
            }
        )

        result = change_cell_value(df, 0, 2, "3.14")

        assert result.iloc[0]["score"] == pytest.approx(3.14)
        assert pd.api.types.is_float_dtype(result["score"].dtype)

    def test_float_cell_with_integer_string_preserves_float_dtype(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "score": [1.0, 2.0],
            }
        )

        result = change_cell_value(df, 0, 2, "1200")

        assert result.iloc[0]["score"] == pytest.approx(1200.0)
        assert pd.api.types.is_float_dtype(result["score"].dtype)

    def test_float_cell_rejects_invalid_numeric_string(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "score": [1200.0, 1400.0],
            }
        )

        with pytest.raises(
            TransformationError,
            match="Expected a numeric value",
        ):
            change_cell_value(df, 0, 2, "1200 05")

    @pytest.mark.parametrize(
        "raw",
        [
            "nan",
            "NaN",
            "inf",
            "-inf",
            "Infinity",
            "-Infinity",
            "1e500",
        ],
    )
    def test_float_cell_rejects_non_finite_values(self, raw):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "score": [1.0, 2.0],
            }
        )

        with pytest.raises(
            TransformationError,
            match="finite number",
        ):
            change_cell_value(df, 0, 2, raw)

    def test_invalid_float_edit_does_not_modify_original_dataframe(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "score": [1200.0, 1400.0],
            }
        )
        original = df.copy(deep=True)

        with pytest.raises(TransformationError):
            change_cell_value(df, 0, 2, "1200 05")

        pd.testing.assert_frame_equal(df, original)
        assert pd.api.types.is_float_dtype(df["score"].dtype)

    # bool column — explicit truthy/falsy matrix, raise on unknown
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("true", True),
            ("True", True),
            ("1", True),
            ("yes", True),
            ("t", True),
            ("y", True),
            ("on", True),
            ("false", False),
            ("False", False),
            ("0", False),
            ("no", False),
            ("f", False),
            ("n", False),
            ("off", False),
        ],
    )
    def test_bool_cell_truthy_falsy_matrix(self, raw, expected):
        df = pd.DataFrame(
            {
                "name": ["A"],
                "active": [True],
            }
        )

        result = change_cell_value(df, 0, 2, raw)

        # pandas stores booleans as np.bool_; compare by value, not identity.
        assert bool(result.iloc[0]["active"]) == expected
        assert pd.api.types.is_bool_dtype(result["active"].dtype)

    def test_bool_cell_rejects_unknown_token(self):
        df = pd.DataFrame(
            {
                "name": ["A"],
                "active": [True],
            }
        )

        with pytest.raises(TransformationError, match="as boolean"):
            change_cell_value(df, 0, 2, "foo")

    def test_clear_numeric_cell_stores_none(self, sample_df):
        result = change_cell_value(sample_df, 0, 2, "")

        assert pd.isna(result.iloc[0]["age"])
        assert result["age"].dtype == "Int64"

    def test_clear_float_cell_stores_nan_and_keeps_dtype(self):
        df = pd.DataFrame({"name": ["A", "B", "C"], "score": [1.5, 2.5, 3.5]})
        result = change_cell_value(df, 0, 2, "")

        assert pd.isna(result.iloc[0]["score"])
        assert pd.api.types.is_float_dtype(result["score"].dtype)

    def test_clear_boolean_cell_stores_missing_value_and_keeps_dtype(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B", "C"],
                "active": [True, False, True],
            }
        )

        result = change_cell_value(df, 1, 2, "")

        # The cleared cell is a real missing value, and the column stays boolean
        # (pandas' nullable boolean dtype) instead of raising.
        assert pd.isna(result.iloc[1]["active"])
        assert bool(result.iloc[0]["active"]) is True
        assert bool(result.iloc[2]["active"]) is True
        assert pd.api.types.is_bool_dtype(result["active"].dtype)

    def test_clear_boolean_cell_accepts_none(self):
        df = pd.DataFrame({"active": [True, False]})

        result = change_cell_value(df, 0, 1, None)

        assert pd.isna(result.iloc[0]["active"])
        assert pd.api.types.is_bool_dtype(result["active"].dtype)

    def test_clear_cell_on_nullable_boolean_column_keeps_missing_value(self):
        df = pd.DataFrame({"active": pd.array([True, None, False], dtype="boolean")})

        result = change_cell_value(df, 2, 1, "")

        assert pd.isna(result.iloc[1]["active"])
        assert pd.isna(result.iloc[2]["active"])
        assert bool(result.iloc[0]["active"]) is True
        assert result["active"].dtype == "boolean"

    def test_replay_clear_boolean_cell(self):
        df = pd.DataFrame({"active": [True, False, True]})
        details = {"change_cell_value": {"row_index": 1, "col_index": 1, "fill_value": ""}}

        result = apply_logged_transformation(df, "changeCellValue", details)

        assert pd.isna(result.iloc[1]["active"])
        assert pd.api.types.is_bool_dtype(result["active"].dtype)

    def test_decimal_edit_preserves_large_integers(self):
        df = pd.DataFrame(
            {
                "value": pd.Series(
                    [9007199254740993, 10],
                    dtype="int64",
                )
            }
        )

        result = change_cell_value(
            df=df,
            row_index=1,
            col_index=1,
            value="10.5",
        )

        assert result.at[0, "value"] == 9007199254740993
        assert isinstance(result.at[0, "value"], (int, np.integer))
        assert result.at[1, "value"] == pytest.approx(10.5)
        assert result["value"].dtype == object

    def test_non_scalar_value_on_object_column_raises(self):
        # A mixed-type column (e.g. from a JSON upload whose records disagree
        # on a key's type) is object dtype, and assigning a list or dict into
        # an object cell succeeds silently — while the same edit on a
        # StringDtype column raises. The stored value then serializes as its
        # string form on reload, so the edit does not round-trip.
        df = pd.DataFrame({"m": pd.Series([1, "two", 3], dtype=object), "v": [10, 20, 30]})
        for value in (["x"], {"k": 1}):
            with pytest.raises(TransformationError, match="single value"):
                change_cell_value(df, 0, 1, value)

    def test_single_element_list_on_string_column_raises(self):
        # pandas unwraps a one-element list when assigning into a StringDtype
        # cell, so ["x"] used to succeed as "x" while ["x", "y"] raised.
        df = pd.DataFrame({"name": pd.array(["a", "b"], dtype="string")})
        with pytest.raises(TransformationError, match="single value"):
            change_cell_value(df, 0, 1, ["x"])

    def test_change_cell_uses_position_after_sort(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B", "C"],
                "age": [30, 20, 40],
            }
        )

        sorted_df = apply_sort(df, "age", ascending=True)
        result = change_cell_value(sorted_df, 0, 1, "EDITED")

        assert result.iloc[0]["name"] == "EDITED"
        assert result.loc[0, "name"] == "A"


class TestFillEmpty:
    def test_fill_all_columns(self):
        df = pd.DataFrame({"a": [1, None, 3], "b": [None, 5, None]})
        result = fill_empty(df, 0)
        assert result["a"].tolist() == [1.0, 0, 3.0]
        assert result["b"].tolist() == [0, 5.0, 0]

    def test_fill_specific_column(self):
        df = pd.DataFrame({"a": [1, None, 3], "b": [None, 5, None]})
        result = fill_empty(df, 0, column_index=0)
        assert result["a"].tolist() == [1.0, 0, 3.0]
        assert pd.isna(result["b"].iloc[0])

    def test_fill_custom_requires_value(self):
        # Custom strategy must keep the existing API explicit when no fill value is provided.
        df = pd.DataFrame({"a": [1, None, 3]})
        with pytest.raises(TransformationError, match="fill value is required"):
            fill_empty(df, strategy="custom")

    def test_fill_custom_text_on_numeric_column_raises(self):
        # A text fill in a float column used to succeed and silently rewrite
        # the column as object dtype ([1.0, "abc", 3.0]); it is a client error.
        df = pd.DataFrame({"score": [1.0, None, 3.0]})
        with pytest.raises(TransformationError, match="non-numeric"):
            fill_empty(df, fill_value="abc", column_index=0, strategy="custom")

    def test_fill_custom_numeric_string_on_numeric_column_still_fills(self):
        df = pd.DataFrame({"score": [1.0, None, 3.0]})
        result = fill_empty(df, fill_value="5", column_index=0, strategy="custom")
        assert result["score"].tolist() == [1.0, 5.0, 3.0]
        assert pd.api.types.is_float_dtype(result["score"])

    def test_fill_custom_text_on_int64_column_raises(self):
        # A nullable Int64 column (as produced by casting to integer) raised a
        # raw TypeError from fillna; it must surface as a TransformationError.
        df = pd.DataFrame({"n": pd.array([1, None, 3], dtype="Int64")})
        with pytest.raises(TransformationError, match="non-numeric"):
            fill_empty(df, fill_value="abc", column_index=0, strategy="custom")

    def test_fill_custom_numeric_string_on_int64_column_preserves_dtype(self):
        df = pd.DataFrame({"n": pd.array([1, None, 3], dtype="Int64")})
        result = fill_empty(df, fill_value="5", column_index=0, strategy="custom")
        assert result["n"].tolist() == [1, 5, 3]
        assert str(result["n"].dtype) == "Int64"

    def test_fill_custom_bool_token_on_boolean_column(self):
        df = pd.DataFrame({"flag": pd.array([True, None, False], dtype="boolean")})
        result = fill_empty(df, fill_value="false", column_index=0, strategy="custom")
        assert result["flag"].tolist() == [True, False, False]
        assert str(result["flag"].dtype) == "boolean"

    def test_fill_custom_text_on_boolean_column_raises(self):
        df = pd.DataFrame({"flag": pd.array([True, None, False], dtype="boolean")})
        with pytest.raises(TransformationError, match="boolean"):
            fill_empty(df, fill_value="5", column_index=0, strategy="custom")

    def test_fill_custom_text_on_object_bool_column_raises(self):
        # A CSV boolean column with a missing value reads as object dtype
        # holding plain Python bools, so the bool-dtype guard never saw it:
        # filling "abc" silently rewrote the column as [True, "abc", False].
        df = pd.DataFrame({"flag": [True, None, False]})
        assert str(df["flag"].dtype) == "object"
        with pytest.raises(TransformationError, match="boolean"):
            fill_empty(df, fill_value="abc", column_index=0, strategy="custom")
        with pytest.raises(TransformationError, match="boolean"):
            fill_empty(df, fill_value="5", column_index=0, strategy="custom")

    def test_fill_custom_bool_token_on_object_bool_column(self):
        # A recognised boolean token still fills, parsed to a real bool.
        df = pd.DataFrame({"flag": [True, None, False]})
        result = fill_empty(df, fill_value="yes", column_index=0, strategy="custom")
        assert result["flag"].tolist() == [True, True, False]
        assert all(isinstance(v, bool) for v in result["flag"])

    def test_fill_custom_text_on_plain_object_column_still_fills(self):
        # The object-bool detection must not over-reject genuine text columns.
        df = pd.DataFrame({"s": ["a", None, "c"]})
        result = fill_empty(df, fill_value="x", column_index=0, strategy="custom")
        assert result["s"].tolist() == ["a", "x", "c"]

    def test_fill_custom_date_string_on_datetime_column_preserves_dtype(self):
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", None, "2024-01-03"])})
        result = fill_empty(df, fill_value="2024-02-01", column_index=0, strategy="custom")
        assert result["when"].iloc[1] == pd.Timestamp("2024-02-01")
        assert pd.api.types.is_datetime64_any_dtype(result["when"])

    def test_fill_custom_text_on_datetime_column_raises(self):
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", None, "2024-01-03"])})
        with pytest.raises(TransformationError, match="date value"):
            fill_empty(df, fill_value="abc", column_index=0, strategy="custom")

    def test_fill_custom_list_value_raises(self):
        # fillna() requires a scalar; a JSON array fill value raised a raw
        # TypeError (HTTP 500) instead of a client error.
        df = pd.DataFrame({"s": ["a", None, "c"]})
        with pytest.raises(TransformationError, match="single value"):
            fill_empty(df, fill_value=["x"], column_index=0, strategy="custom")

    def test_fill_custom_all_columns_rejects_for_typed_column(self):
        # The all-columns path must apply the same per-column guard: a text
        # fill over a frame holding a numeric column is rejected, not applied
        # to the string columns while corrupting the numeric one.
        df = pd.DataFrame({"score": [1.0, None], "s": ["a", None]})
        with pytest.raises(TransformationError, match="non-numeric"):
            fill_empty(df, fill_value="abc", strategy="custom")

    def test_fill_custom_all_columns_skips_columns_without_nulls(self):
        # A text fill over all columns must not be rejected by a complete
        # numeric column: fillna on a column with nothing to fill is a
        # no-op, so only the string column with nulls is filled and the
        # numeric column comes back untouched, dtype included.
        df = pd.DataFrame({"score": [1.0, 2.0], "s": ["a", None]})
        result = fill_empty(df, fill_value="N/A", strategy="custom")
        assert result["score"].tolist() == [1.0, 2.0]
        assert pd.api.types.is_float_dtype(result["score"])
        assert result["s"].tolist() == ["a", "N/A"]

    def test_fill_mean_for_numeric_column(self):
        # Mean strategy fills NaN with the numeric column average: (10 + 30) / 2 = 20.
        df = pd.DataFrame({"score": [10, None, 30]})
        result = fill_empty(df, column_index=0, strategy="mean")
        assert result["score"].tolist() == [10.0, 20.0, 30.0]

    def test_fill_median_for_numeric_column(self):
        # Median strategy fills NaN with the middle value of the non-empty values.
        df = pd.DataFrame({"score": [10, None, 50]})
        result = fill_empty(df, column_index=0, strategy="median")
        assert result["score"].tolist() == [10.0, 30.0, 50.0]

    def test_fill_mode_for_string_column(self):
        # Mode strategy supports categorical/string columns by using the most frequent value.
        df = pd.DataFrame({"city": ["Delhi", None, "Delhi", "Mumbai"]})
        result = fill_empty(df, column_index=0, strategy="mode")
        assert result["city"].tolist() == ["Delhi", "Delhi", "Delhi", "Mumbai"]

    def test_fill_forward_fill_specific_column(self):
        # Forward fill propagates the last valid value downward within the selected column.
        df = pd.DataFrame({"a": [1, None, None, 4], "b": [None, 2, None, 5]})
        result = fill_empty(df, column_index=0, strategy="ffill")
        assert result["a"].tolist() == [1.0, 1.0, 1.0, 4.0]
        assert pd.isna(result["b"].iloc[0])  # column b untouched

    def test_fill_backward_fill_specific_column(self):
        # Backward fill propagates the next valid value upward within the selected column.
        df = pd.DataFrame({"a": [None, None, 3, 4], "b": [None, 2, None, 5]})
        result = fill_empty(df, column_index=0, strategy="bfill")
        assert result["a"].tolist() == [3.0, 3.0, 3.0, 4.0]
        assert pd.isna(result["b"].iloc[0])  # column b untouched

    def test_fill_forward_fill_all_columns(self):
        # All-column forward fill is supported because it does not need per-column statistics.
        df = pd.DataFrame({"a": [1, None, 3], "b": [None, 5, None]})
        result = fill_empty(df, strategy="ffill")
        assert result["a"].tolist() == [1.0, 1.0, 3.0]
        assert pd.isna(result["b"].iloc[0])
        assert result["b"].tolist()[1:] == [5.0, 5.0]

    def test_fill_backward_fill_all_columns(self):
        # All-column backward fill is supported because it does not need per-column statistics.
        df = pd.DataFrame({"a": [1, None, 3], "b": [None, 5, None]})
        result = fill_empty(df, strategy="bfill")
        assert result["a"].tolist() == [1.0, 3.0, 3.0]
        assert result["b"].iloc[0] == 5.0
        assert pd.isna(result["b"].iloc[2])

    def test_fill_mean_non_numeric_column_raises(self):
        # Mean requires numeric data and should fail clearly for string columns.
        df = pd.DataFrame({"name": ["Alice", None, "Bob"]})
        with pytest.raises(TransformationError, match="Cannot compute mean on non-numeric column"):
            fill_empty(df, column_index=0, strategy="mean")

    def test_fill_median_non_numeric_column_raises(self):
        # Median requires numeric data and should fail clearly for string columns.
        df = pd.DataFrame({"name": ["Alice", None, "Bob"]})
        with pytest.raises(TransformationError, match="Cannot compute median on non-numeric column"):
            fill_empty(df, column_index=0, strategy="median")

    def test_fill_mean_datetime_column_raises(self):
        # Datetime columns slip through the old to_numeric guard: pandas
        # converts datetimes to nanosecond integers instead of NaN, so the
        # "mean" was a raw nanosecond count written back into a date column.
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", None, "2024-01-03"])})
        with pytest.raises(TransformationError, match="Cannot compute mean on non-numeric column"):
            fill_empty(df, column_index=0, strategy="mean")

    def test_fill_median_datetime_column_raises(self):
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", None, "2024-01-03"])})
        with pytest.raises(TransformationError, match="Cannot compute median on non-numeric column"):
            fill_empty(df, column_index=0, strategy="median")

    def test_fill_mean_boolean_column_raises(self):
        # Booleans convert to 0/1 under to_numeric, so a boolean column
        # would otherwise be filled with 0.5 — not a boolean at all.
        df = pd.DataFrame({"flag": pd.array([True, None, False], dtype="boolean")})
        with pytest.raises(TransformationError, match="Cannot compute mean on non-numeric column"):
            fill_empty(df, column_index=0, strategy="mean")
        df = pd.DataFrame({"flag": [True, None, False]})
        with pytest.raises(TransformationError, match="Cannot compute mean on non-numeric column"):
            fill_empty(df, column_index=0, strategy="mean")
        with pytest.raises(TransformationError, match="Cannot compute median on non-numeric column"):
            fill_empty(df, column_index=0, strategy="median")

    def test_fill_mean_timedelta_column_raises(self):
        # Timedelta columns slip through the same to_numeric guard as
        # datetimes: pandas converts them to nanosecond integers, and a
        # null (NaT) counts as the int64 minimum, so the "mean" of
        # [1 day, null, 3 days] came out as -3.07e18 — a garbage float
        # written back into the duration column.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", None, "3 days"])})
        with pytest.raises(TransformationError, match="Cannot compute mean on non-numeric column"):
            fill_empty(df, column_index=0, strategy="mean")

    def test_fill_median_timedelta_column_raises(self):
        # Median has the same hole: it filled the null with 86400000000.0
        # (one day in nanoseconds, as a float) instead of a Timedelta.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", None, "3 days"])})
        with pytest.raises(TransformationError, match="Cannot compute median on non-numeric column"):
            fill_empty(df, column_index=0, strategy="median")

    def test_fill_custom_timedelta_column_still_works(self):
        # Only the numeric statistics are rejected: a custom fill on a
        # timedelta column fills a real Timedelta and must keep working.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", None, "3 days"])})
        result = fill_empty(df, fill_value="2 days", column_index=0, strategy="custom")
        assert result["dur"].tolist() == list(pd.to_timedelta(["1 days", "2 days", "3 days"]))

    def test_fill_custom_timedelta_column_rejects_non_duration(self):
        # A timedelta column fell through to the passthrough: a text value
        # silently rewrote it as object dtype holding a mix of Timedelta
        # and plain strings, and a number was stored as-is — the same
        # silent corruption the datetime and numeric branches already
        # reject. Only real durations (Timedelta, parseable strings) fill.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", None, "3 days"])})
        with pytest.raises(TransformationError, match="Cannot fill timedelta column"):
            fill_empty(df, fill_value="abc", column_index=0, strategy="custom")
        with pytest.raises(TransformationError, match="Cannot fill timedelta column"):
            fill_empty(df, fill_value=5, column_index=0, strategy="custom")
        result = fill_empty(df, fill_value=pd.Timedelta("2 days"), column_index=0, strategy="custom")
        assert result["dur"].tolist() == list(pd.to_timedelta(["1 days", "2 days", "3 days"]))

    def test_fill_mode_timedelta_column_still_works(self):
        # Mode on a timedelta column fills a real Timedelta and must keep
        # working, like mode on a datetime column.
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", None, "1 days"])})
        result = fill_empty(df, column_index=0, strategy="mode")
        assert result["dur"].tolist() == list(pd.to_timedelta(["1 days", "1 days", "1 days"]))

    def test_fill_mode_datetime_column_still_works(self):
        # Only the numeric statistics are rejected: mode on a datetime
        # column fills a real date and must keep working.
        df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", None, "2024-01-01"])})
        result = fill_empty(df, column_index=0, strategy="mode")
        assert result["when"].tolist() == list(pd.to_datetime(["2024-01-01", "2024-01-01", "2024-01-01"]))

    def test_fill_statistical_strategy_requires_specific_column(self):
        # Statistical strategies need one selected column so the computed value is unambiguous.
        df = pd.DataFrame({"a": [1, None, 3]})
        with pytest.raises(TransformationError, match="requires a specific column"):
            fill_empty(df, strategy="mean")

    def test_fill_unsupported_strategy_raises(self):
        df = pd.DataFrame({"a": [1, None, 3]})
        with pytest.raises(TransformationError, match="Unsupported fill strategy"):
            fill_empty(df, column_index=0, strategy="unknown")

    def test_fill_empty_mean_rounds_to_two_decimals(self):
        df = pd.DataFrame({"score": [10, None, 17.3333333333]})
        result = fill_empty(df, column_index=0, strategy="mean")
        assert result["score"].iloc[1] == 13.67

    def test_fill_empty_median_rounds_to_two_decimals(self):
        df = pd.DataFrame({"score": [10.111, None, 20.555]})
        result = fill_empty(df, column_index=0, strategy="median")
        assert result["score"].iloc[1] == 15.33

    @pytest.mark.parametrize("strategy", ["mean", "median"])
    def test_fill_empty_stat_fractional_on_nullable_int64_promotes_to_float(self, strategy):
        df = pd.DataFrame({"val": pd.Series([1, 2, pd.NA], dtype="Int64")})
        result = fill_empty(df, column_index=0, strategy=strategy)
        assert result["val"].tolist() == [1.0, 2.0, 1.5]
        assert pd.api.types.is_float_dtype(result["val"])

    @pytest.mark.parametrize("strategy", ["mean", "median"])
    def test_fill_empty_stat_integral_on_nullable_int64_preserves_dtype(self, strategy):
        df = pd.DataFrame({"val": pd.Series([1, 3, pd.NA], dtype="Int64")})
        result = fill_empty(df, column_index=0, strategy=strategy)
        assert result["val"].tolist() == [1, 3, 2]
        assert str(result["val"].dtype) == "Int64"

    @pytest.mark.parametrize("strategy", ["mean", "median"])
    def test_fill_empty_stat_no_nulls_on_nullable_int64_preserves_dtype(self, strategy):
        df = pd.DataFrame({"val": pd.Series([1, 2], dtype="Int64")})
        result = fill_empty(df, column_index=0, strategy=strategy)
        assert result["val"].tolist() == [1, 2]
        assert str(result["val"].dtype) == "Int64"

    def test_replay_cast_to_integer_then_fill_empty_mean(self):
        df = pd.DataFrame({"val": ["1", "2", None]})
        df = apply_logged_transformation(
            df, "castDataType", {"cast_data_type_params": {"column": "val", "target_type": "integer"}}
        )
        df = apply_logged_transformation(df, "fillEmpty", {"fill_empty_params": {"index": 0, "strategy": "mean"}})
        assert df["val"].tolist() == [1.0, 2.0, 1.5]

    def test_replay_add_row_then_fill_empty_mean(self):
        df = pd.DataFrame({"val": [1, 2]})
        df = apply_logged_transformation(df, "addRow", {"row_params": {"index": 2}})
        df = apply_logged_transformation(df, "fillEmpty", {"fill_empty_params": {"index": 0, "strategy": "mean"}})
        assert df["val"].tolist() == [1.0, 2.0, 1.5]

    # datetime column
    def test_datetime_cell_with_valid_date_preserves_dtype(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "created_at": pd.to_datetime(["2024-01-01", "2024-02-01"]),
            }
        )

        result = change_cell_value(df, 0, 2, "2024-05-22")

        assert result.iloc[0]["created_at"] == pd.Timestamp("2024-05-22")
        assert pd.api.types.is_datetime64_any_dtype(result["created_at"].dtype)

    def test_datetime_cell_with_valid_timestamp_preserves_dtype(self):
        df = pd.DataFrame(
            {
                "name": ["A", "B"],
                "created_at": pd.to_datetime(["2024-01-01", "2024-02-01"]),
            }
        )

        result = change_cell_value(df, 0, 2, "2024-05-22 14:30:15")

        assert result.iloc[0]["created_at"] == pd.Timestamp("2024-05-22 14:30:15")
        assert pd.api.types.is_datetime64_any_dtype(result["created_at"].dtype)

    @pytest.mark.parametrize(
        "raw",
        [
            "2024-05",
            "2024",
            "2024-05.",
            "22-05-2024",
            "2024/05/22",
            "not-a-date",
        ],
    )
    def test_datetime_cell_rejects_incomplete_or_invalid_values(self, raw):
        df = pd.DataFrame(
            {
                "name": ["A"],
                "created_at": pd.to_datetime(["2024-01-01"]),
            }
        )

        with pytest.raises(TransformationError, match="Invalid datetime"):
            change_cell_value(df, 0, 2, raw)

    def test_invalid_datetime_edit_does_not_modify_original_dataframe(self):
        df = pd.DataFrame(
            {
                "created_at": pd.to_datetime(["2024-01-01"]),
            }
        )

        with pytest.raises(TransformationError):
            change_cell_value(df, 0, 1, "2024-05")

        assert df.iloc[0]["created_at"] == pd.Timestamp("2024-01-01")
        assert pd.api.types.is_datetime64_any_dtype(df["created_at"].dtype)

    def test_clear_datetime_cell_stores_missing_value_and_preserves_dtype(self):
        df = pd.DataFrame(
            {
                "created_at": pd.to_datetime(["2024-01-01", "2024-02-01"]),
            }
        )

        result = change_cell_value(df, 0, 1, "")

        assert pd.isna(result.iloc[0]["created_at"])
        assert pd.api.types.is_datetime64_any_dtype(result["created_at"].dtype)


class TestDropDuplicates:
    def test_drop_duplicates(self):
        df = pd.DataFrame(
            {
                "name": ["Alice", "Bob", "Alice"],
                "age": [30, 25, 30],
            }
        )
        result = drop_duplicates(df, "name", "first")
        assert len(result) == 2

    def test_drop_duplicates_missing_column(self, sample_df):
        with pytest.raises(TransformationError):
            drop_duplicates(sample_df, "nonexistent", "first")

    def test_schema_rejects_keep_true(self):
        # keep=True is not a valid pandas option and would crash downstream;
        # the schema must reject it instead of forwarding it to drop_duplicates.
        from app import schemas

        with pytest.raises(ValueError):
            schemas.DropDuplicates(columns="name", keep=True)

    @pytest.mark.parametrize("keep", ["first", "last", False])
    def test_schema_accepts_valid_keep(self, keep):
        from app import schemas

        params = schemas.DropDuplicates(columns="name", keep=keep)
        assert params.keep == keep


class TestAdvancedQuery:
    def test_simple_query(self, sample_df):
        result = advanced_query(sample_df, "age > 28")
        assert len(result) == 2

    def test_injection_blocked(self, sample_df):
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            advanced_query(sample_df, "__import__('os').system('ls')")

    def test_query_with_existing_backticks(self, sample_df):
        df = sample_df.rename(columns={"name": "full name"})
        result = advanced_query(df, '`full name` == "Alice"')
        assert len(result) == 1

    def test_query_with_apostrophe_in_string(self):
        df = pd.DataFrame({"city": ["St. John's", "New York"]})
        result = advanced_query(df, 'city == "St. John\'s"')
        assert len(result) == 1

    def test_query_invalid_column_raises_transformation_error(self, sample_df):
        with pytest.raises(TransformationError):
            advanced_query(sample_df, "invalid_column > 10")

    def test_query_malformed_syntax_raises_transformation_error(self, sample_df):
        with pytest.raises(TransformationError):
            advanced_query(sample_df, "age >")

    def test_query_literal_equal_to_column_name_is_not_rewritten(self):
        # The literal "unit cost" is data, not a column reference: rewriting it
        # into a backticked column name silently compared the wrong things.
        df = pd.DataFrame({"unit cost": [10, 20], "city": ["unit cost", "other"]})
        result = advanced_query(df, 'city == "unit cost"')
        assert len(result) == 1

    def test_query_overlapping_column_names(self):
        # "unit cost" is a prefix of "unit cost total"; substituting the
        # shorter name first used to corrupt the longer reference.
        df = pd.DataFrame({"unit cost": [1, 2], "unit cost total": [100, 200]})
        result = advanced_query(df, "unit cost total > 150")
        assert len(result) == 1

    def test_query_at_reference_blocked(self, sample_df):
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            advanced_query(sample_df, "@pd.read_csv('/etc/passwd')")

    def test_query_scope_oracle_blocked(self, sample_df, tmp_path):
        # Regression test for the sandbox escape: this used to evaluate
        # pd.read_csv against server files and leak the answer through the
        # filtered row count (3 rows when the guess was right, 0 when wrong).
        from fastapi import HTTPException

        secret = tmp_path / "secret.csv"
        secret.write_text("code\n42\n")
        with pytest.raises(HTTPException):
            advanced_query(sample_df, f"age > 0 and @pd.read_csv('{secret}')['code'].max() == 42")

    def test_query_method_call_blocked(self, sample_df):
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            advanced_query(sample_df, "age.isin([30])")

    def test_query_attribute_access_blocked(self, sample_df):
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            advanced_query(sample_df, "name.str.len() > 3")

    def test_query_in_list(self, sample_df):
        result = advanced_query(sample_df, "age in [25, 35]")
        assert len(result) == 2

    def test_query_giant_constant_power_rejected_without_evaluating(self, sample_df):
        # Must fail fast at validation: evaluating 10 ** 10 ** 8 hangs.
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            advanced_query(sample_df, "age > 10 ** 10 ** 8")

    def test_query_arithmetic_and_boolean(self, sample_df):
        result = advanced_query(sample_df, "age * 2 > 65")
        assert len(result) == 1
        assert result.iloc[0]["name"] == "Charlie"

    def test_query_small_string_repetition_evaluates(self, sample_df):
        result = advanced_query(sample_df, 'name == "a" * 1')
        assert len(result) == 0

    def test_query_huge_string_repetition_blocked(self, sample_df):
        with pytest.raises(HTTPException):
            advanced_query(sample_df, 'name == "a" * 100001')


class TestPivotTable:
    @pytest.fixture
    def pivot_df(self):
        return pd.DataFrame(
            {
                "city": ["NY", "LA", "NY", "LA"],
                "product": ["A", "A", "B", "B"],
                "sales": [100, 200, 150, 250],
                "notes": ["good", "bad", "okay", "great"],
            }
        )

    def test_simple_pivot(self, pivot_df):
        result = pivot_table(pivot_df, "city", "sales", aggfunc="sum")
        assert "city" in result.columns
        assert "sales" in result.columns

    def test_pivot_with_column(self, pivot_df):
        result = pivot_table(pivot_df, "city", "sales", column="product", aggfunc="sum")
        assert list(result.columns) == ["city", "A", "B"]
        assert result.columns.name is None

    def test_pivot_rejects_empty_index(self, pivot_df):
        with pytest.raises(TransformationError, match="At least one index column is required"):
            pivot_table(pivot_df, "  ", "sales")

    def test_pivot_rejects_value_as_index_column(self, pivot_df):
        with pytest.raises(TransformationError, match="cannot also be an index column"):
            pivot_table(pivot_df, "sales", "sales")

        with pytest.raises(TransformationError, match="cannot also be an index column"):
            pivot_table(pivot_df, "city, sales", "sales")

    def test_pivot_rejects_pivot_column_as_index_column(self, pivot_df):
        with pytest.raises(TransformationError, match="cannot also be an index column"):
            pivot_table(pivot_df, "city", "sales", column="city")

    def test_pivot_rejects_pivot_column_as_value_column(self, pivot_df):
        with pytest.raises(TransformationError, match="cannot also be the value column"):
            pivot_table(pivot_df, "city", "sales", column="sales")

    def test_pivot_rejects_unsupported_aggfunc(self, pivot_df):
        with pytest.raises(TransformationError, match="Unsupported aggregation function"):
            pivot_table(pivot_df, "city", "sales", aggfunc="invalid_agg")

    def test_pivot_rejects_non_numeric_aggregation(self, pivot_df):
        with pytest.raises(TransformationError, match="Cannot aggregate column"):
            pivot_table(pivot_df, "city", "notes", aggfunc="mean")

    def test_pivot_rejects_column_values_that_collide_after_string_conversion(self):
        """Pivot column values are stringified for the result, so values that
        differ only by type (1 and "1", from a JSON upload whose records
        disagree on a key's type) would silently produce two columns with the
        same name — and every later column-by-name operation then acts on
        both at once (deleting one index deletes both). Reject the pivot
        instead of producing an ambiguous dataset."""
        df = pd.DataFrame({"grp": ["x", "x", "x"], "cat": [1, "1", 1], "v": [10, 20, 30]})
        with pytest.raises(TransformationError, match="duplicate column names"):
            pivot_table(df, "grp", "v", column="cat", aggfunc="sum")

        df_float = pd.DataFrame({"grp": ["x", "x"], "cat": [1.0, "1.0"], "v": [10, 20]})
        with pytest.raises(TransformationError, match="duplicate column names"):
            pivot_table(df_float, "grp", "v", column="cat", aggfunc="sum")

    def test_pivot_rejects_sum_on_text_column(self, pivot_df):
        # pandas silently concatenates strings for sum, so pivoting the
        # notes column with sum used to return joined values ("goodbad").
        with pytest.raises(TransformationError, match="Cannot sum text column"):
            pivot_table(pivot_df, "city", "notes", aggfunc="sum")

    def test_pivot_sum_still_works_on_object_dtype_integers(self):
        # A mixed-type upload can leave an all-integer column as object
        # dtype; the text guard must not reject those values.
        df = pd.DataFrame(
            {
                "city": ["a", "a", "b"],
                "qty": pd.Series([10, 20, 30], dtype=object),
            }
        )
        result = pivot_table(df, "city", "qty", aggfunc="sum")
        assert list(result["qty"]) == [30, 30]

    def test_pivot_rejects_sum_on_mixed_number_and_string_column(self, pivot_df):
        # The main edge of the isinstance scan: an object column holding
        # both numbers and strings must be rejected, not partially summed.
        df = pd.DataFrame(
            {
                "city": ["a", "a", "b"],
                "qty": pd.Series([10, "x", 30], dtype=object),
            }
        )
        with pytest.raises(TransformationError, match="Cannot sum text column"):
            pivot_table(df, "city", "qty", aggfunc="sum")

    def test_pivot_with_multiple_indices(self, pivot_df):
        result = pivot_table(pivot_df, "city, product", "sales", aggfunc="sum")
        assert "city" in result.columns
        assert "product" in result.columns
        assert "sales" in result.columns
        assert len(result) == 4

    def test_pivot_count_on_string_column(self, pivot_df):
        result = pivot_table(pivot_df, "city", "notes", column="product", aggfunc="count")
        assert list(result.columns) == ["city", "A", "B"]
        ny_row = result[result["city"] == "NY"]
        assert ny_row["A"].iloc[0] == 1

    def test_pivot_strips_whitespace_in_column_names(self, pivot_df):
        result = pivot_table(pivot_df, " city , product ", " sales ", aggfunc="sum")
        assert "city" in result.columns
        assert "product" in result.columns
        assert "sales" in result.columns

    def test_pivot_logged_transformation(self, pivot_df):
        result = apply_logged_transformation(
            pivot_df,
            "pivotTables",
            {
                "pivot_query": {
                    "index": "city",
                    "value": "sales",
                    "column": "product",
                    "aggfun": "sum",
                }
            },
        )
        assert list(result.columns) == ["city", "A", "B"]

    def test_pivot_deduplicates_index_columns(self, pivot_df):
        result = pivot_table(pivot_df, "city, city", "sales", aggfunc="sum")
        assert list(result.columns) == ["city", "sales"]
        assert len(result) == 2

    def test_pivot_logged_transformation_validation_error(self, pivot_df):
        with pytest.raises(TransformationError, match="cannot also be an index column"):
            apply_logged_transformation(
                pivot_df,
                "pivotTables",
                {
                    "pivot_query": {
                        "index": "city, sales",
                        "value": "sales",
                        "column": None,
                        "aggfun": "sum",
                    }
                },
            )


class TestRenameColumn:
    def test_rename_column_to_existing_name(self, sample_df):
        with pytest.raises(TransformationError, match="already exists"):
            rename_column(sample_df, 1, "name")  # Try to rename "age" to "name"

    def test_rename_column_to_same_name(self, sample_df):
        # Renaming to the same name should succeed (no-op)
        result = rename_column(sample_df, 0, "name")
        assert result.shape == sample_df.shape
        pd.testing.assert_frame_equal(result, sample_df)

    def test_rename_column_case_sensitive(self, sample_df):
        # Renaming to different case should succeed (case-sensitive)
        result = rename_column(sample_df, 1, "Age")  # Rename "age" to "Age"
        assert list(result.columns) == ["name", "Age", "city"]
        assert result.iloc[0]["Age"] == 30

    def test_rename_column_with_preexisting_duplicate(self):
        df = pd.DataFrame([[1, 2, 3]], columns=["name", "name", "age"])
        with pytest.raises(TransformationError, match="already exists"):
            rename_column(df, 2, "name")


class TestCastDataType:
    def test_cast_to_string(self, sample_df):
        result = cast_data_type(sample_df, "age", "string")
        # Values should be string representations regardless of exact dtype
        assert result["age"].iloc[0] == "30"
        assert result["age"].iloc[1] == "25"

    def test_cast_to_string_preserves_missing_values(self):
        df = pd.DataFrame(
            {
                "obj": ["hello", None, np.nan],
                "flt": [1.5, np.nan, 2.5],
                "nullable_int": pd.Series([10, pd.NA, 30], dtype="Int64"),
                "dt": pd.to_datetime(["2024-01-01", None, "2024-01-03"]),
            }
        )

        for col in ("obj", "flt", "nullable_int", "dt"):
            result = cast_data_type(df, col, "string")
            assert isinstance(result[col].iloc[0], str)
            assert pd.isna(result[col].iloc[1])

        assert pd.isna(cast_data_type(df, "obj", "string")["obj"].iloc[2])

    def test_cast_to_integer(self):
        df = pd.DataFrame({"val": ["1", "2", None]})
        result = cast_data_type(df, "val", "integer")
        assert result["val"].iloc[0] == 1
        assert pd.isna(result["val"].iloc[2])  # null stays null

    def test_cast_to_integer_rejects_unparseable_values(self):
        df = pd.DataFrame({"city": ["Paris", "London"]})
        with pytest.raises(TransformationError, match="not a valid number"):
            cast_data_type(df, "city", "integer")

    def test_cast_to_integer_rejects_mixed_parseable_and_garbage(self):
        df = pd.DataFrame({"val": ["1", "bad"]})
        with pytest.raises(TransformationError, match="not a valid number"):
            cast_data_type(df, "val", "integer")

    def test_cast_to_float_rejects_unparseable_values(self):
        df = pd.DataFrame({"city": ["Paris", "London"]})
        with pytest.raises(TransformationError, match="not a valid number"):
            cast_data_type(df, "city", "float")

    def test_cast_to_numeric_keeps_nulls_and_blanks_null(self):
        df = pd.DataFrame({"val": ["1", None, ""]})
        result = cast_data_type(df, "val", "integer")
        assert result["val"].iloc[0] == 1
        assert pd.isna(result["val"].iloc[1])
        assert pd.isna(result["val"].iloc[2])

    def test_cast_to_float_accepts_float_literals(self):
        df = pd.DataFrame({"val": ["nan", "inf", "3"]})
        result = cast_data_type(df, "val", "float")
        assert pd.isna(result["val"].iloc[0])
        assert result["val"].iloc[1] == float("inf")
        assert result["val"].iloc[2] == 3.0

    def test_cast_to_float(self):
        df = pd.DataFrame({"val": ["1.5", "2.7", "3.14"]})
        result = cast_data_type(df, "val", "float")
        assert pd.api.types.is_float_dtype(result["val"])
        assert result["val"].iloc[0] == 1.5

    def test_cast_integer_like_values_to_float(self):
        df = pd.DataFrame({"val": [1, 2, 3]})
        result = cast_data_type(df, "val", "float")
        assert pd.api.types.is_float_dtype(result["val"])
        assert result["val"].tolist() == [1.0, 2.0, 3.0]

    def test_cast_to_boolean_truthy_falsy(self):
        df = pd.DataFrame({"flag": ["true", "false", "yes", "no", "1", "0"]})
        result = cast_data_type(df, "flag", "boolean")
        assert result["flag"].iloc[0]
        assert not result["flag"].iloc[1]
        assert result["flag"].iloc[2]
        assert not result["flag"].iloc[3]
        assert result["flag"].iloc[4]
        assert not result["flag"].iloc[5]

    def test_cast_to_boolean_with_nulls_preserves_bool_dtype(self):
        from app.utils.pandas_helpers import map_dtype

        df = pd.DataFrame({"flag": ["true", "false", None, "true"]})
        result = cast_data_type(df, "flag", "boolean")
        assert str(result["flag"].dtype) == "boolean"
        assert map_dtype(result["flag"].dtype) == "bool"
        assert bool(result["flag"].iloc[0]) is True
        assert bool(result["flag"].iloc[1]) is False
        assert pd.isna(result["flag"].iloc[2])
        assert bool(result["flag"].iloc[3]) is True

    def test_cast_to_boolean_rejects_unrecognised_values(self):
        df = pd.DataFrame({"flag": ["maybe", "true"]})
        with pytest.raises(TransformationError, match="Cannot interpret 'maybe' as boolean"):
            cast_data_type(df, "flag", "boolean")

    def test_cast_to_boolean_rejects_non_boolean_numbers(self):
        df = pd.DataFrame({"flag": [2, 0]})
        with pytest.raises(TransformationError, match="Cannot interpret 2 as boolean"):
            cast_data_type(df, "flag", "boolean")

    def test_cast_to_boolean_accepts_integral_floats_and_keeps_nulls(self):
        df = pd.DataFrame({"flag": [1.0, 0.0, None, ""]})
        result = cast_data_type(df, "flag", "boolean")
        assert bool(result["flag"].iloc[0]) is True
        assert bool(result["flag"].iloc[1]) is False
        assert pd.isna(result["flag"].iloc[2])
        assert pd.isna(result["flag"].iloc[3])

    def test_cast_to_datetime(self):
        df = pd.DataFrame({"date": ["2024-01-01", "2024-06-15"]})
        result = cast_data_type(df, "date", "datetime")
        assert pd.api.types.is_datetime64_any_dtype(result["date"])
        assert result["date"].iloc[0] == pd.Timestamp("2024-01-01")

    def test_cast_to_datetime_rejects_unparseable_values(self):
        df = pd.DataFrame({"city": ["Paris", "London"]})
        with pytest.raises(TransformationError, match="not a valid date"):
            cast_data_type(df, "city", "datetime")

    def test_cast_to_datetime_rejects_mixed_parseable_and_garbage(self):
        df = pd.DataFrame({"date": ["2024-01-01", "garbage"]})
        with pytest.raises(TransformationError, match="not a valid date"):
            cast_data_type(df, "date", "datetime")

    def test_cast_to_datetime_keeps_nulls_and_blanks_null(self):
        df = pd.DataFrame({"date": ["2024-01-01", None, ""]})
        result = cast_data_type(df, "date", "datetime")
        assert pd.api.types.is_datetime64_any_dtype(result["date"])
        assert result["date"].iloc[0] == pd.Timestamp("2024-01-01")
        assert pd.isna(result["date"].iloc[1])
        assert pd.isna(result["date"].iloc[2])

    def test_cast_numeric_to_datetime_rejected(self):
        df = pd.DataFrame({"year": [2024, 2025]})
        with pytest.raises(TransformationError, match="nanoseconds"):
            cast_data_type(df, "year", "datetime")

    def test_cast_float_to_datetime_rejected(self):
        df = pd.DataFrame({"year": [2024.0, 2025.0]})
        with pytest.raises(TransformationError, match="nanoseconds"):
            cast_data_type(df, "year", "datetime")

    def test_cast_datetime_to_integer_rejected(self):
        df = pd.DataFrame({"date": pd.to_datetime(["2024-01-01", "2024-06-15"])})
        with pytest.raises(TransformationError, match="nanosecond"):
            cast_data_type(df, "date", "integer")

    def test_cast_datetime_to_float_rejected(self):
        df = pd.DataFrame({"date": pd.to_datetime(["2024-01-01", "2024-06-15"])})
        with pytest.raises(TransformationError, match="nanosecond"):
            cast_data_type(df, "date", "float")

    def test_cast_timedelta_to_integer_rejected(self):
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None])})
        with pytest.raises(TransformationError, match="nanosecond"):
            cast_data_type(df, "dur", "integer")

    def test_cast_timedelta_to_float_rejected(self):
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None])})
        with pytest.raises(TransformationError, match="nanosecond"):
            cast_data_type(df, "dur", "float")

    def test_cast_timedelta_to_string_still_allowed(self):
        df = pd.DataFrame({"dur": pd.to_timedelta(["1 days", "2 days", None])})
        result = cast_data_type(df, "dur", "string")
        assert result["dur"].tolist()[:2] == ["1 days", "2 days"]

    def test_cast_bool_to_integer_still_allowed(self):
        df = pd.DataFrame({"flag": [True, False]})
        result = cast_data_type(df, "flag", "integer")
        assert result["flag"].tolist() == [1, 0]

    def test_cast_invalid_column(self, sample_df):
        with pytest.raises(TransformationError, match="not found"):
            cast_data_type(sample_df, "nonexistent", "integer")

    def test_cast_unsupported_type(self, sample_df):
        with pytest.raises(TransformationError, match="Unsupported target type"):
            cast_data_type(sample_df, "age", "complex")


class TestTrimWhitespace:
    def test_trim_specific_column(self):
        df = pd.DataFrame({"name": ["  Alice  ", " Bob", "Charlie "], "age": [30, 25, 35]})
        result = trim_whitespace(df, "name")
        assert result["name"].tolist() == ["Alice", "Bob", "Charlie"]
        # Non-target column should be unchanged
        assert result["age"].tolist() == [30, 25, 35]

    def test_trim_all_string_columns(self):
        df = pd.DataFrame(
            {
                "name": ["  Alice  ", " Bob"],
                "city": [" NYC ", "LA "],
                "age": [30, 25],
            }
        )
        result = trim_whitespace(df, "All string columns")
        assert result["name"].tolist() == ["Alice", "Bob"]
        assert result["city"].tolist() == ["NYC", "LA"]
        # Numeric column should be untouched
        assert result["age"].tolist() == [30, 25]

    def test_trim_column_not_found(self, sample_df):
        with pytest.raises(TransformationError, match="not found"):
            trim_whitespace(sample_df, "nonexistent")


class TestStandardizeCase:
    def test_lowercase_specific_column(self):
        df = pd.DataFrame({"name": ["ALICE", "BoB", "charlie"], "city": ["NYC", "LA", "SF"]})
        result = standardize_case(df, "name", "lower")
        assert result["name"].tolist() == ["alice", "bob", "charlie"]
        assert result["city"].tolist() == ["NYC", "LA", "SF"]

    def test_uppercase_specific_column(self):
        df = pd.DataFrame({"name": ["alice", "BoB", "CHARLIE"]})
        result = standardize_case(df, "name", "upper")
        assert result["name"].tolist() == ["ALICE", "BOB", "CHARLIE"]

    def test_title_case_specific_column(self):
        df = pd.DataFrame({"city": ["new york", "LOS ANGELES", "sAn fRaNcIsCo"]})
        result = standardize_case(df, "city", "title")
        assert result["city"].tolist() == ["New York", "Los Angeles", "San Francisco"]

    def test_title_case_handles_contractions_hyphens_and_ordinals(self):
        df = pd.DataFrame(
            {
                "text": [
                    "don't stop",
                    "ALICE'S CAFE",
                    "rock'n'roll",
                    "jean-luc picard",
                    "1st place",
                    "  hello   world  ",
                ]
            }
        )
        result = standardize_case(df, "text", "title")
        assert result["text"].tolist() == [
            "Don't Stop",
            "Alice's Cafe",
            "Rock'n'roll",
            "Jean-Luc Picard",
            "1st Place",
            "  Hello   World  ",
        ]

    def test_sentence_case_specific_column(self):
        df = pd.DataFrame(
            {
                "notes": [
                    "HELLO WORLD",
                    "first sentence. SECOND SENTENCE! third?",
                    "  leading space HERE",
                    "user@EXAMPLE.com",
                ]
            }
        )
        result = standardize_case(df, "notes", "sentence")
        assert result["notes"].tolist() == [
            "Hello world",
            "First sentence. Second sentence! Third?",
            "  Leading space here",
            "User@example.com",
        ]

    def test_all_string_columns(self):
        df = pd.DataFrame(
            {
                "name": ["ALICE", "bOb"],
                "city": ["new york", "CHICAGO"],
                "age": [30, 25],
                "active": [True, False],
            }
        )
        result = standardize_case(df, "All string columns", "title")
        assert result["name"].tolist() == ["Alice", "Bob"]
        assert result["city"].tolist() == ["New York", "Chicago"]
        assert result["age"].tolist() == [30, 25]
        assert result["active"].tolist() == [True, False]

    def test_preserves_missing_values(self):
        df = pd.DataFrame({"name": ["ALICE", None, np.nan, "BoB"]})
        result = standardize_case(df, "name", "lower")
        assert result["name"].iloc[0] == "alice"
        assert pd.isna(result["name"].iloc[1])
        assert pd.isna(result["name"].iloc[2])
        assert result["name"].iloc[3] == "bob"

    def test_all_null_column_does_not_raise(self):
        df = pd.DataFrame({"name": [np.nan, np.nan]})
        assert standardize_case(df, "name", "lower")["name"].isna().all()

    def test_does_not_mutate_input_dataframe(self):
        df = pd.DataFrame({"name": ["ALICE", "Bob"]})
        _ = standardize_case(df, "name", "lower")
        assert df["name"].tolist() == ["ALICE", "Bob"]

    def test_column_not_found_raises(self, sample_df):
        with pytest.raises(TransformationError, match="not found"):
            standardize_case(sample_df, "nonexistent", "lower")

    def test_unsupported_case_type_raises(self, sample_df):
        with pytest.raises(TransformationError, match="Unsupported case type"):
            standardize_case(sample_df, "name", "camel")

    def test_non_text_columns_raise(self):
        df = pd.DataFrame(
            {
                "int_col": [1, 2],
                "float_col": [1.5, 2.5],
                "bool_col": [True, False],
                "nullable_bool": pd.Series([True, None], dtype=object),
                "date_col": pd.to_datetime(["2026-01-01", "2026-01-02"]),
                "timedelta_col": pd.to_timedelta(["1 days", "2 days"]),
            }
        )
        for col in ["int_col", "float_col", "bool_col", "nullable_bool", "date_col", "timedelta_col"]:
            with pytest.raises(TransformationError, match="not a text column"):
                standardize_case(df, col, "lower")


class TestStandardizeDates:
    def test_iso_output(self):
        df = pd.DataFrame({"d": ["2026-05-20", "2026-03-26"]})
        assert standardize_dates(df, "d", "iso")["d"].tolist() == ["2026-05-20", "2026-03-26"]

    def test_dmy_output(self):
        df = pd.DataFrame({"d": ["2026-05-20", "2026-03-26"]})
        assert standardize_dates(df, "d", "dmy")["d"].tolist() == ["20-05-2026", "26-03-2026"]

    def test_mdy_output(self):
        df = pd.DataFrame({"d": ["2026-05-20", "2026-03-26"]})
        assert standardize_dates(df, "d", "mdy")["d"].tolist() == ["05-20-2026", "03-26-2026"]

    def test_mixed_formats_use_one_inferred_convention(self):
        """26-03-2026 is unambiguously day-first, so 03/04/2026 is 3 April."""
        df = pd.DataFrame({"d": ["2026-05-20", "03/04/2026", "26-03-2026"]})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist() == ["2026-05-20", "2026-04-03", "2026-03-26"]

    def test_year_first_dates_are_not_read_day_first(self):
        """26-03-2026 makes the column day-first, but 2026-02-03 is still 3 February."""
        df = pd.DataFrame({"d": ["2026-02-03", "26-03-2026", "2026-02-03 10:30:00"]})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist() == ["2026-02-03", "2026-03-26", "2026-02-03"]

    def test_year_first_dates_with_mixed_offsets_are_not_read_day_first(self):
        """The per-value fallback for mixed UTC offsets keeps year-first dates too."""
        df = pd.DataFrame({"d": ["2026-02-03T10:00:00+05:30", "2026-02-03T10:00:00Z", "26-03-2026"]})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist() == ["2026-02-03", "2026-02-03", "2026-03-26"]

    def test_unparseable_values_survive_verbatim(self):
        df = pd.DataFrame({"d": ["2026-05-20", "UNKNOWN", "Yesterday", "26-03-2026"]})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist() == ["2026-05-20", "UNKNOWN", "Yesterday", "2026-03-26"]

    def test_both_conventions_raises(self):
        df = pd.DataFrame({"d": ["26-03-2026", "03/20/2026"]})
        with pytest.raises(TransformationError, match="conventions"):
            standardize_dates(df, "d", "iso")

    def test_nan_values_do_not_raise(self):
        df = pd.DataFrame({"d": ["2026-05-20", np.nan, "26-03-2026"]})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist()[0] == "2026-05-20"
        assert result["d"].tolist()[2] == "2026-03-26"
        assert pd.isna(result["d"].iloc[1])

    def test_all_null_column_does_not_raise(self):
        df = pd.DataFrame({"d": [np.nan, np.nan]})
        assert standardize_dates(df, "d", "iso")["d"].isna().all()

    def test_mixed_type_column_raises(self):
        df = pd.DataFrame({"d": ["2026-05-20", 20260326]})
        with pytest.raises(TransformationError, match="non-string"):
            standardize_dates(df, "d", "iso")

    def test_column_not_found(self, sample_df):
        with pytest.raises(TransformationError, match="not found"):
            standardize_dates(sample_df, "nonexistent", "iso")

    def test_already_datetime_column(self):
        """Column auto-inferred to datetime64 at read time should standardize, not raise."""
        df = pd.DataFrame({"d": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])})
        result = standardize_dates(df, "d", "iso")
        assert result["d"].tolist() == ["2026-01-05", "2026-01-06", "2026-01-07"]

    def test_mixed_utc_offsets_preserve_local_date(self):
        """Timestamps near midnight with positive offsets must keep their local date."""
        df = pd.DataFrame({"d": ["2026-01-01T02:00:00+05:30", "2026-01-01T10:00:00Z"]})
        result = standardize_dates(df, "d", "iso")
        # The +05:30 timestamp's local date is Jan 1 — must NOT shift to Dec 31.
        assert result["d"].tolist() == ["2026-01-01", "2026-01-01"]


class TestDropNa:
    def test_drop_na_all_columns(self):
        df = pd.DataFrame(
            {
                "name": ["Alice", None, "Charlie"],
                "age": [30, 25, None],
            }
        )
        result = drop_na(df, columns=None)
        assert len(result) == 1
        assert result.iloc[0]["name"] == "Alice"

    def test_drop_na_specific_columns(self):
        df = pd.DataFrame(
            {
                "name": ["Alice", None, "Charlie"],
                "age": [30, 25, None],
            }
        )
        # Only drop rows where 'age' is NaN; 'name' NaN row (index 1) has age=25 so it survives
        result = drop_na(df, columns=["age"])
        assert len(result) == 2
        assert result.iloc[0]["name"] == "Alice"
        assert result.iloc[1]["name"] is None or pd.isna(result.iloc[1]["name"])

    def test_drop_na_empty_columns_list_raises(self):
        df = pd.DataFrame({"name": ["Alice", None]})
        with pytest.raises(TransformationError, match="must not be empty"):
            drop_na(df, columns=[])

    def test_drop_na_nonexistent_column_raises(self):
        df = pd.DataFrame({"name": ["Alice", None]})
        with pytest.raises(TransformationError, match="not found"):
            drop_na(df, columns=["nonexistent"])


class TestApplyLoggedTransformation:
    # ------------------------------------------------------------------ addRow
    def test_add_row(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "addRow",
            {"row_params": {"index": 1}},
        )
        assert len(result) == 4
        assert result.iloc[1].isna().all()

    # ------------------------------------------------------------------ delRow
    def test_del_row(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "delRow",
            {"row_params": {"index": 1}},
        )

        assert len(result) == 2
        assert result["name"].tolist() == ["Alice", "Charlie"]
        assert list(result.index) == [0, 1]

    def test_del_row_out_of_range(self, sample_df):
        with pytest.raises(TransformationError, match="out of range"):
            apply_logged_transformation(
                sample_df,
                "delRow",
                {"row_params": {"index": 99}},
            )

    # ------------------------------------------------------------------ addCol
    def test_add_col_via_add_col_params(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "addCol",
            {"add_col_params": {"index": 1, "name": "email"}},
        )
        assert "email" in result.columns
        assert list(result.columns).index("email") == 1

    def test_add_col_via_col_params_fallback(self, sample_df):
        # col_params is the fallback key path
        result = apply_logged_transformation(
            sample_df,
            "addCol",
            {"col_params": {"index": 2, "name": "score"}},
        )
        assert "score" in result.columns
        assert list(result.columns).index("score") == 2

    # ------------------------------------------------------------------ delCol
    def test_del_col_via_del_col_params(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "delCol",
            {"del_col_params": {"index": 1}},
        )
        assert "age" not in result.columns

    def test_del_col_via_col_params_fallback(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "delCol",
            {"col_params": {"index": 2}},
        )
        assert "city" not in result.columns

    # -------------------------------------------------------- changeCellValue
    def test_change_cell_value(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "changeCellValue",
            {"change_cell_value": {"row_index": 0, "col_index": 1, "fill_value": "Alicia"}},
        )
        assert result.iloc[0]["name"] == "Alicia"

    # ---------------------------------------------------------------- fillEmpty
    def test_fill_empty_all_columns(self):
        df = pd.DataFrame({"a": [1, None], "b": [None, 2]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": 0}},
        )
        assert result["a"].tolist() == [1.0, 0]
        assert result["b"].tolist() == [0, 2.0]

    def test_fill_empty_specific_column(self):
        df = pd.DataFrame({"a": [1, None], "b": [None, 2]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": 99, "index": 0}},
        )
        assert result["a"].tolist() == [1.0, 99]
        assert pd.isna(result["b"].iloc[0])  # column b untouched

    def test_fill_empty_mean_strategy_replay(self):
        # Replay must pass the logged strategy into fill_empty so saved datasets match live transforms.
        df = pd.DataFrame({"score": [10, None, 30]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": None, "index": 0, "strategy": "mean"}},
        )
        assert result["score"].tolist() == [10.0, 20.0, 30.0]

    def test_fill_empty_median_strategy_replay(self):
        # Replay must support median because it is persisted in action_details like other parameters.
        df = pd.DataFrame({"score": [10, None, 50]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": None, "index": 0, "strategy": "median"}},
        )
        assert result["score"].tolist() == [10.0, 30.0, 50.0]

    def test_fill_empty_mode_strategy_replay(self):
        # Replay must support non-numeric mode fills for categorical data.
        df = pd.DataFrame({"city": ["Delhi", None, "Delhi", "Mumbai"]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": None, "index": 0, "strategy": "mode"}},
        )
        assert result["city"].tolist() == ["Delhi", "Delhi", "Delhi", "Mumbai"]

    def test_fill_empty_forward_fill_strategy_replay(self):
        # Replay must preserve forward-fill behavior for logged transformations.
        df = pd.DataFrame({"a": [1, None, None, 4]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": None, "index": 0, "strategy": "ffill"}},
        )
        assert result["a"].tolist() == [1.0, 1.0, 1.0, 4.0]

    def test_fill_empty_backward_fill_strategy_replay(self):
        # Replay must preserve backward-fill behavior for logged transformations.
        df = pd.DataFrame({"a": [None, None, 3, 4]})
        result = apply_logged_transformation(
            df,
            "fillEmpty",
            {"fill_empty_params": {"fill_value": None, "index": 0, "strategy": "bfill"}},
        )
        assert result["a"].tolist() == [3.0, 3.0, 3.0, 4.0]

    # -------------------------------------------------------------- dropDuplicate
    def test_drop_duplicate(self):
        df = pd.DataFrame({"name": ["Alice", "Bob", "Alice"], "age": [30, 25, 30]})
        result = apply_logged_transformation(
            df,
            "dropDuplicate",
            {"drop_duplicate": {"columns": "name", "keep": "first"}},
        )
        assert len(result) == 2
        assert result["name"].tolist().count("Alice") == 1

    # --------------------------------------------------------------- renameCol
    def test_rename_col(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "renameCol",
            {"rename_col_params": {"col_index": 1, "new_name": "years"}},
        )
        assert "years" in result.columns
        assert "age" not in result.columns

    # ------------------------------------------------------------ castDataType
    def test_cast_data_type(self, sample_df):
        result = apply_logged_transformation(
            sample_df,
            "castDataType",
            {"cast_data_type_params": {"column": "age", "target_type": "string"}},
        )
        assert result["age"].iloc[0] == "30"

    # ---------------------------------------------------------- trimWhitespace
    def test_trim_whitespace(self):
        df = pd.DataFrame({"name": ["  Alice  ", " Bob"], "age": [30, 25]})
        result = apply_logged_transformation(
            df,
            "trimWhitespace",
            {"trim_whitespace_params": {"column": "name"}},
        )
        assert result["name"].tolist() == ["Alice", "Bob"]

    # --------------------------------------------------------- standardizeCase
    def test_standardize_case(self):
        df = pd.DataFrame({"name": ["ALICE", "bOb"], "age": [30, 25]})
        result = apply_logged_transformation(
            df,
            "standardizeCase",
            {"standardize_case_params": {"column": "name", "case_type": "title"}},
        )
        assert result["name"].tolist() == ["Alice", "Bob"]

    # ---------------------------------------------------------------- splitCol
    def test_split_col(self):
        df = pd.DataFrame({"full": ["Lovelace, Ada", "Turing, Alan"], "age": [36, 41]})
        result = apply_logged_transformation(
            df,
            "splitCol",
            {
                "split_col_params": {
                    "column": "full",
                    "delimiter": ", ",
                    "new_columns": ["last_name", "first_name"],
                    "drop_source": True,
                }
            },
        )
        assert list(result.columns) == ["last_name", "first_name", "age"]
        assert result["last_name"].tolist() == ["Lovelace", "Turing"]
        assert result["first_name"].tolist() == ["Ada", "Alan"]

    # -------------------------------------------------------------- concatCols
    def test_concat_cols(self):
        df = pd.DataFrame({"first": ["Ada", "Grace"], "last": ["Lovelace", None]})
        result = apply_logged_transformation(
            df,
            "concatCols",
            {
                "concat_cols_params": {
                    "columns": ["first", "last"],
                    "separator": " ",
                    "new_column": "full_name",
                }
            },
        )
        assert result["full_name"].tolist() == ["Ada Lovelace", "Grace"]

    # ------------------------------------------------------------------ dropNa
    def test_drop_na_all_columns(self):
        df = pd.DataFrame({"name": ["Alice", None], "age": [30, None]})
        result = apply_logged_transformation(
            df,
            "dropNa",
            {"drop_na_params": {"columns": None}},
        )
        assert len(result) == 1
        assert result.iloc[0]["name"] == "Alice"

    def test_drop_na_specific_columns(self):
        df = pd.DataFrame({"name": ["Alice", None, "Charlie"], "age": [30, 25, None]})
        result = apply_logged_transformation(
            df,
            "dropNa",
            {"drop_na_params": {"columns": ["age"]}},
        )
        assert len(result) == 2

    def test_drop_na_missing_drop_na_params_key(self, sample_df):
        # When drop_na_params key is absent entirely, columns defaults to None
        # (no NaN in sample_df, so all rows survive)
        result = apply_logged_transformation(sample_df, "dropNa", {})
        assert len(result) == len(sample_df)

    # --------------------------------------------------------- unknown action
    def test_unknown_action_type_raises_transformation_error(self, sample_df):
        with pytest.raises(TransformationError, match="Unknown action type"):
            apply_logged_transformation(sample_df, "nonExistentAction", {})


class TestStringReplace:
    def test_replaces_matching_substring(self, sample_df):
        result = string_replace(sample_df, "city", "New York", "Los Angeles")

        assert result["city"].tolist() == [
            "Los Angeles",
            "Los Angeles",
            "Chicago",
        ]

    def test_replaces_multiple_occurrences_in_same_value(self):
        df = pd.DataFrame({"text": ["foo foo", "foo bar", "bar"]})
        result = string_replace(df, "text", "foo", "baz")
        assert result["text"].tolist() == ["baz baz", "baz bar", "bar"]

    def test_does_not_use_regex(self):
        df = pd.DataFrame({"text": ["a.b", "axb", "a.b.c"]})
        result = string_replace(df, "text", ".", "-")
        assert result["text"].tolist() == ["a-b", "axb", "a-b-c"]

    def test_missing_column_raises(self, sample_df):
        with pytest.raises(TransformationError, match="Column 'missing' not found"):
            string_replace(sample_df, "missing", "foo", "bar")

    def test_empty_find_value_raises(self, sample_df):
        with pytest.raises(TransformationError, match="find_value must not be empty"):
            string_replace(sample_df, "city", "", "x")

    def test_non_string_column_is_converted_to_string(self, sample_df):
        result = string_replace(sample_df, "age", "3", "4")

        assert result["age"].tolist() == ["40", "25", "45"]

    def test_original_dataframe_is_not_modified(self, sample_df):
        original = sample_df.copy()
        string_replace(sample_df, "city", "New York", "Los Angeles")
        pd.testing.assert_frame_equal(sample_df, original)

    def test_returns_dataframe_with_same_columns(self, sample_df):
        result = string_replace(sample_df, "city", "New York", "Los Angeles")
        assert result.columns.tolist() == sample_df.columns.tolist()
        assert len(result) == len(sample_df)

    def test_preserves_missing_values_across_dtypes(self):
        df = pd.DataFrame(
            {
                "text": ["foo", None, np.nan, "nan"],
                "num": [1.5, np.nan, 2.5, 3.5],
                "nullable_int": pd.Series([10, pd.NA, 30, 40], dtype="Int64"),
            }
        )

        text_res = string_replace(df, "text", "nan", "missing_label")
        assert text_res["text"].iloc[0] == "foo"
        assert pd.isna(text_res["text"].iloc[1])
        assert pd.isna(text_res["text"].iloc[2])
        assert text_res["text"].iloc[3] == "missing_label"

        num_res = string_replace(df, "num", "1", "9")
        assert num_res["num"].iloc[0] == "9.5"
        assert pd.isna(num_res["num"].iloc[1])

        int_res = string_replace(df, "nullable_int", "10", "99")
        assert int_res["nullable_int"].iloc[0] == "99"
        assert pd.isna(int_res["nullable_int"].iloc[1])


class TestSplitColumn:
    def test_splits_column_keeping_source_right_after_it(self):
        df = pd.DataFrame(
            {
                "id": [1, 2],
                "full_name": ["Lovelace, Ada", "Turing, Alan"],
                "city": ["London", "Manchester"],
            }
        )
        result = split_column(df, "full_name", ", ", ["last_name", "first_name"], drop_source=False)
        assert list(result.columns) == ["id", "full_name", "last_name", "first_name", "city"]
        assert result["last_name"].tolist() == ["Lovelace", "Turing"]
        assert result["first_name"].tolist() == ["Ada", "Alan"]

    def test_splits_column_replacing_source_when_drop_source_true(self):
        df = pd.DataFrame(
            {
                "id": [1, 2],
                "full_name": ["Lovelace, Ada", "Turing, Alan"],
                "city": ["London", "Manchester"],
            }
        )
        result = split_column(df, "full_name", ", ", ["last_name", "first_name"], drop_source=True)
        assert list(result.columns) == ["id", "last_name", "first_name", "city"]

    def test_keeps_remainder_in_last_new_column(self):
        df = pd.DataFrame({"name": ["Turing, Alan, M", "Lovelace, Ada"]})
        result = split_column(df, "name", ", ", ["last_name", "first_name"])
        assert result["last_name"].tolist() == ["Turing", "Lovelace"]
        assert result["first_name"].tolist() == ["Alan, M", "Ada"]

    def test_short_rows_and_empty_cells_leave_extra_columns_empty(self):
        df = pd.DataFrame({"name": ["Lovelace, Ada", "Cher", "", None, np.nan]})
        result = split_column(df, "name", ", ", ["part1", "part2", "part3"])
        assert list(result.columns) == ["name", "part1", "part2", "part3"]
        assert result.loc[0, "part1"] == "Lovelace"
        assert result.loc[0, "part2"] == "Ada"
        assert pd.isna(result.loc[0, "part3"])
        assert result.loc[1, "part1"] == "Cher"
        assert pd.isna(result.loc[1, "part2"])
        assert pd.isna(result.loc[1, "part3"])
        for row_idx in (2, 3, 4):
            assert pd.isna(result.loc[row_idx, "part1"])
            assert pd.isna(result.loc[row_idx, "part2"])
            assert pd.isna(result.loc[row_idx, "part3"])

    def test_regex_metacharacters_matched_literally(self):
        for delim, value, expected in [
            (".", "a.b.c", ["a", "b.c"]),
            ("|", "a|b|c", ["a", "b|c"]),
            ("+", "a+b+c", ["a", "b+c"]),
            ("[", "a[b[c", ["a", "b[c"]),
        ]:
            df = pd.DataFrame({"raw": [value]})
            result = split_column(df, "raw", delim, ["left", "right"], drop_source=True)
            assert [result.loc[0, "left"], result.loc[0, "right"]] == expected

    def test_non_text_columns_rejected_with_cast_data_type_hint(self):
        df = pd.DataFrame(
            {
                "int_col": [1, 2],
                "float_col": [1.5, 2.5],
                "bool_col": [True, False],
                "nullable_bool": pd.Series([True, None], dtype=object),
                "mixed_obj": pd.Series(["a,b", 123], dtype=object),
                "date_col": pd.to_datetime(["2026-01-01", "2026-01-02"]),
                "timedelta_col": pd.to_timedelta(["1 days", "2 days"]),
            }
        )
        for col in ["int_col", "float_col", "bool_col", "nullable_bool", "mixed_obj", "date_col", "timedelta_col"]:
            with pytest.raises(TransformationError, match="Cast Data Type"):
                split_column(df, col, ",", ["c1", "c2"])

    def test_all_null_column_and_filtered_index_preserved(self):
        df = pd.DataFrame({"id": [10, 20, 30], "notes": [np.nan, np.nan, np.nan]})
        filtered = df[df["id"] >= 20]
        result = split_column(filtered, "notes", ",", ["n1", "n2"])
        assert list(result.index) == [1, 2]
        assert result["n1"].isna().all()
        assert result["n2"].isna().all()

    def test_does_not_mutate_input_dataframe(self):
        df = pd.DataFrame({"full": ["a,b", "c,d"]})
        original = df.copy()
        _ = split_column(df, "full", ",", ["first", "second"], drop_source=True)
        pd.testing.assert_frame_equal(df, original)


class TestConcatColumns:
    def test_joins_columns_in_given_order(self):
        df = pd.DataFrame({"first": ["Ada", "Alan"], "last": ["Lovelace", "Turing"]})
        result = concat_columns(df, ["last", "first"], ", ", "formatted")
        assert result["formatted"].tolist() == ["Lovelace, Ada", "Turing, Alan"]
        assert "first" in result.columns and "last" in result.columns

    def test_skip_nulls_true_omits_empty_values_and_separators(self):
        df = pd.DataFrame(
            {
                "first": ["Grace", None, "Ada", None, ""],
                "middle": ["", "M", None, None, ""],
                "last": [None, "Turing", "Lovelace", None, ""],
            }
        )
        result = concat_columns(df, ["first", "middle", "last"], " ", "full_name", skip_nulls=True)
        assert result.loc[0, "full_name"] == "Grace"
        assert result.loc[1, "full_name"] == "M Turing"
        assert result.loc[2, "full_name"] == "Ada Lovelace"
        assert pd.isna(result.loc[3, "full_name"])
        assert pd.isna(result.loc[4, "full_name"])

    def test_skip_nulls_false_returns_empty_when_any_value_missing(self):
        df = pd.DataFrame(
            {
                "first": ["Ada", "Grace", "Alan"],
                "last": ["Lovelace", None, ""],
            }
        )
        result = concat_columns(df, ["first", "last"], " ", "full_name", skip_nulls=False)
        assert result.loc[0, "full_name"] == "Ada Lovelace"
        assert pd.isna(result.loc[1, "full_name"])
        assert pd.isna(result.loc[2, "full_name"])

    def test_mixed_types_and_whole_number_floats_without_trailing_dot_zero(self):
        df = pd.DataFrame(
            {
                "city": ["Delhi", "Mumbai", "Pune"],
                "pin": [110001.0, np.nan, 411001.0],
                "rate": [12.5, 10.0, 8.25],
                "active": [True, False, True],
            }
        )
        result = concat_columns(df, ["city", "pin", "rate", "active"], "-", "summary", skip_nulls=True)
        assert result["summary"].tolist() == [
            "Delhi-110001-12.5-True",
            "Mumbai-10-False",
            "Pune-411001-8.25-True",
        ]

    def test_empty_separator_and_drop_sources(self):
        df = pd.DataFrame({"prefix": ["INV", "INV"], "num": [101, 102], "amount": [50, 75]})
        result = concat_columns(df, ["prefix", "num"], "", "invoice_id", drop_sources=True)
        assert list(result.columns) == ["amount", "invoice_id"]
        assert result["invoice_id"].tolist() == ["INV101", "INV102"]

    def test_does_not_mutate_input_dataframe(self):
        df = pd.DataFrame({"a": ["x"], "b": ["y"]})
        original = df.copy()
        _ = concat_columns(df, ["a", "b"], "-", "ab", drop_sources=True)
        pd.testing.assert_frame_equal(df, original)

    def test_preserves_datetime_fractional_seconds_and_utc_offsets(self):
        df = pd.DataFrame(
            {
                "event": ["a", "b", "c", "d"],
                "ts_utc": pd.to_datetime(
                    [
                        "2026-01-15 12:30:45+00:00",
                        "2026-01-15 12:30:45.123456+00:00",
                        "2026-01-15 12:30:45.123456789+00:00",
                        None,
                    ],
                    format="ISO8601",
                ),
                "ts_offset": pd.to_datetime(
                    [
                        "2026-01-15 00:00:00+05:30",
                        "2026-01-15 00:00:00.500000+05:30",
                        "2026-01-15 00:00:00+05:30",
                        "2026-01-15 00:00:00+05:30",
                    ],
                    format="ISO8601",
                ),
                "date_only": pd.to_datetime(["2026-01-15", "2026-01-16", "2026-01-17", None]),
            }
        )

        res_utc = concat_columns(df, ["event", "ts_utc"], "|", "key", drop_sources=True)
        assert list(res_utc.columns) == ["ts_offset", "date_only", "key"]
        assert res_utc["key"].tolist() == [
            "a|2026-01-15 12:30:45+00:00",
            "b|2026-01-15 12:30:45.123456+00:00",
            "c|2026-01-15 12:30:45.123456789+00:00",
            "d",
        ]
        # Distinct source timestamps remain distinct after concatenation
        assert len(set(res_utc["key"].iloc[:3])) == 3

        res_offset = concat_columns(df, ["event", "ts_offset"], "|", "key_off")
        assert res_offset["key_off"].iloc[0] == "a|2026-01-15 00:00:00+05:30"
        assert res_offset["key_off"].iloc[1] == "b|2026-01-15 00:00:00.500000+05:30"

        res_date = concat_columns(df, ["event", "date_only"], "|", "key_date")
        assert res_date["key_date"].tolist() == [
            "a|2026-01-15",
            "b|2026-01-16",
            "c|2026-01-17",
            "d",
        ]


class TestMeltBlankNames:
    def test_melt_params_rejects_empty_and_whitespace(self):
        from pydantic import ValidationError

        from app.schemas.transforms import MeltParams

        with pytest.raises(ValidationError, match="cannot be empty or whitespace-only"):
            MeltParams(id_vars=["id"], var_name="", value_name="val")

        with pytest.raises(ValidationError, match="cannot be empty or whitespace-only"):
            MeltParams(id_vars=["id"], var_name="var", value_name="   ")

    def test_melt_dataframe_rejects_empty_and_whitespace(self):
        from app.services.transformation_service.reshape import melt_dataframe

        df = pd.DataFrame({"id": [1, 2], "a": [10, 20]})
        with pytest.raises(TransformationError, match="cannot be empty or whitespace-only"):
            melt_dataframe(df, {"id_vars": ["id"], "var_name": "", "value_name": "val"})

        with pytest.raises(TransformationError, match="cannot be empty or whitespace-only"):
            melt_dataframe(df, {"id_vars": ["id"], "var_name": "var", "value_name": "   "})

    @pytest.mark.parametrize("name", [" amount ", "   "])
    def test_replay_preserves_recorded_headers(self, name):
        from app.services.transformation_service import apply_logged_transformation

        df = pd.DataFrame({"id": [1], "a": [10]})
        details = {"melt_params": {"id_vars": ["id"], "value_name": name}}
        replayed = apply_logged_transformation(df, "melt", details, replay=True)
        assert replayed.columns.tolist() == ["id", "variable", name]
        assert replayed[name].tolist() == [10]
