"""Tests for the formula column transformation (addFormulaCol)."""

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from app.services.transformation_service import (
    TransformationError,
    add_formula_column,
    apply_logged_transformation,
)
from app.utils.security import prepare_formula_expression


@pytest.fixture
def sample_df():
    return pd.DataFrame(
        {
            "price": [10.0, 20.0, 30.0],
            "quantity": [1, 2, 3],
            "unit cost": [4.0, 5.0, 6.0],
            "status": ["active", "inactive", "active"],
        }
    )


class TestPrepareFormulaExpression:
    def test_arithmetic_allowed(self):
        prepare_formula_expression("price * quantity", ["price", "quantity"])

    def test_comparison_allowed(self):
        prepare_formula_expression("price > 100", ["price"])

    def test_boolean_logic_allowed(self):
        prepare_formula_expression("price > 10 and quantity < 5", ["price", "quantity"])

    def test_string_literal_allowed(self):
        prepare_formula_expression('status == "active"', ["status"])

    def test_spaced_column_allowed(self):
        prepare_formula_expression("unit cost * 2", ["unit cost"])

    def test_empty_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("   ", ["price"])

    def test_function_call_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("abs(price)", ["price"])

    def test_attribute_access_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("price.T", ["price"])

    def test_subscript_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("price[0]", ["price"])

    def test_dunder_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("__import__", ["price"])

    def test_lambda_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("lambda x: x", ["price"])

    def test_statement_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("import osmodule", ["price"])

    def test_unknown_name_rejected(self):
        with pytest.raises(HTTPException) as exc_info:
            prepare_formula_expression("prices * 2", ["price", "quantity"])
        assert "prices" in exc_info.value.detail

    def test_returns_backtick_wrapped_expression(self):
        assert prepare_formula_expression("unit cost * 2", ["unit cost"]) == "`unit cost` * 2"

    def test_apostrophe_column_is_wrapped_not_quote_normalized(self):
        assert prepare_formula_expression("buyer's price * 2", ["buyer's price"]) == "`buyer's price` * 2"

    def test_string_literal_quotes_are_normalized(self):
        assert prepare_formula_expression("status == 'active'", ["status"]) == 'status == "active"'

    def test_overlapping_column_names_use_longest_match(self):
        expr = prepare_formula_expression("total amount due + 1", ["amount due", "total amount due"])
        assert expr == "`total amount due` + 1"

    def test_keyword_column_is_wrapped(self):
        assert prepare_formula_expression("True", ["True"]) == "`True`"

    def test_literal_matching_a_column_name_stays_a_literal(self):
        expr = prepare_formula_expression('status == "unit cost"', ["status", "unit cost"])
        assert expr == 'status == "unit cost"'

    def test_literal_matching_a_column_name_survives_quote_normalization(self):
        expr = prepare_formula_expression("status == 'unit cost'", ["status", "unit cost"])
        assert expr == 'status == "unit cost"'

    def test_apostrophe_column_before_a_literal(self):
        expr = prepare_formula_expression("buyer's price > 1 and status == 'active'", ["buyer's price", "status"])
        assert expr == '`buyer\'s price` > 1 and status == "active"'

    def test_mixed_quote_literal_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("status == 'he said \"hi\"'", ["status"])

    def test_reserved_placeholder_prefix_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("_dataloom_col_0 * 2", ["unit cost"])

    def test_giant_constant_power_rejected(self):
        # 10 ** 10 ** 8 asks pandas to build a hundred-million-digit integer
        # and stalls the worker; the validator must reject it, not evaluate it.
        with pytest.raises(HTTPException) as exc_info:
            prepare_formula_expression("10 ** 10 ** 8", ["price"])
        assert "too large" in exc_info.value.detail

    def test_power_exponent_above_limit_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression("10 ** 1001", ["price"])

    def test_nested_constant_power_result_rejected(self):
        # Each exponent is within the limit, but the result has ~1M digits.
        with pytest.raises(HTTPException):
            prepare_formula_expression("(10 ** 999) ** 1000", ["price"])

    def test_ordinary_powers_still_allowed(self):
        assert prepare_formula_expression("price ** 2", ["price"]) == "price ** 2"
        assert prepare_formula_expression("2 ** 70", ["price"]) == "2 ** 70"

    def test_small_string_repetition_allowed(self):
        assert prepare_formula_expression('"a" * 3', ["price"]) == '"a" * 3'

    def test_string_repetition_at_cap_allowed(self):
        assert prepare_formula_expression('"a" * 100000', ["price"]) == '"a" * 100000'

    def test_huge_string_repetition_rejected(self):
        with pytest.raises(HTTPException) as exc_info:
            prepare_formula_expression('"a" * 100001', ["price"])
        assert "100000" in exc_info.value.detail

    def test_power_folded_repetition_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression('"a" * 10 ** 9', ["price"])

    def test_subtraction_folded_repetition_rejected(self):
        # 10 ** 9 - 1 folds to a value just under a billion; it must still
        # read as huge, not as the 100,000 the sentinel arithmetic would
        # otherwise produce.
        with pytest.raises(HTTPException):
            prepare_formula_expression('"a" * (10 ** 9 - 1)', ["price"])

    def test_nested_repetition_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression('("a" * 1000) * 101', ["price"])

    def test_reversed_repetition_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression('100001 * "a"', ["price"])

    def test_concatenated_repetitions_rejected(self):
        with pytest.raises(HTTPException):
            prepare_formula_expression('"a" * 60000 + "b" * 60000', ["price"])


class TestAddFormulaColumn:
    def test_arithmetic(self, sample_df):
        result = add_formula_column(sample_df, "total", "price * quantity")
        assert result["total"].tolist() == [10.0, 40.0, 90.0]

    def test_source_columns_untouched(self, sample_df):
        result = add_formula_column(sample_df, "total", "price * quantity")
        assert list(result.columns) == ["price", "quantity", "unit cost", "status", "total"]
        pd.testing.assert_frame_equal(result.drop(columns=["total"]), sample_df)

    def test_comparison_produces_bool(self, sample_df):
        result = add_formula_column(sample_df, "expensive", "price > 15")
        assert result["expensive"].tolist() == [False, True, True]

    def test_spaced_column_name(self, sample_df):
        result = add_formula_column(sample_df, "margin", "price - unit cost")
        assert result["margin"].tolist() == [6.0, 15.0, 24.0]

    def test_string_comparison(self, sample_df):
        result = add_formula_column(sample_df, "is_active", 'status == "active"')
        assert result["is_active"].tolist() == [True, False, True]

    def test_scalar_broadcasts(self, sample_df):
        result = add_formula_column(sample_df, "constant", "2 + 3")
        assert result["constant"].tolist() == [5, 5, 5]

    def test_division_by_zero_yields_inf(self, sample_df):
        result = add_formula_column(sample_df, "ratio", "price / 0")
        assert np.isinf(result["ratio"]).all()

    def test_power_overflow_rejected(self):
        df = pd.DataFrame({"a": [2, 3]})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "a ** 1000")

    def test_complex_result_rejected(self):
        df = pd.DataFrame({"a": [1, 2, 3]})
        with pytest.raises(TransformationError, match="complex"):
            add_formula_column(df, "c", "(-1) ** 0.5")

    def test_complex_result_replay_reproduces_recorded_step(self):
        # A complex result could be saved (as its CSV string form) before
        # the guard existed, so a recorded step must still replay; only
        # fresh submissions are rejected.
        df = pd.DataFrame({"a": [1, 2, 3]})
        details = {"formula_col_params": {"column_name": "c", "expression": "(-1) ** 0.5"}}
        replayed = apply_logged_transformation(df, "addFormulaCol", details, replay=True)
        assert "c" in replayed.columns
        assert replayed["c"].tolist() == pytest.approx([complex(0, 1)] * 3)

        # Applying the same recorded step to new data keeps the guard on.
        with pytest.raises(TransformationError, match="complex"):
            apply_logged_transformation(df, "addFormulaCol", details)

    def test_real_formula_still_allowed(self):
        df = pd.DataFrame({"a": [1, 2, 3]})
        result = add_formula_column(df, "c", "a ** 0.5")
        assert result["c"].tolist() == [1.0, 2**0.5, 3**0.5]

    def test_multiplication_overflow_rejected(self):
        df = pd.DataFrame({"a": [1000000000, 2]})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "a * a * a")

    def test_uint_overflow_rejected(self):
        df = pd.DataFrame({"a": pd.array([2**32, 3], dtype="uint64")})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "a * a")

    def test_giant_constant_exponent_rejected(self):
        # The exact re-check must refuse a ** 99999999 before computing it:
        # the true result is ~30M digits and cannot fit int64, so this is
        # an overflow, not a value worth materialising.
        df = pd.DataFrame({"a": [2, 3]})
        with pytest.raises(HTTPException, match="Power exponent is too large"):
            add_formula_column(df, "c", "a ** 99999999")

    def test_giant_column_exponent_rejected(self):
        df = pd.DataFrame({"a": [2, 3], "b": [99999999, 5]})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "a ** b")

    def test_column_exponent_in_range_allowed(self):
        df = pd.DataFrame({"a": [2, 3], "b": [10, 10]})
        result = add_formula_column(df, "c", "a ** b")
        assert result["c"].tolist() == [1024, 59049]

    def test_negative_overflow_rejected(self):
        # Subtracting 1 from the smallest int64 wraps to the largest; the
        # exact value (-2**63 - 1) does not fit, so it must be a 400.
        df = pd.DataFrame({"a": [-9223372036854775808], "b": [1]})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "a - b")

    def test_backtick_column_power_overflow_rejected(self):
        df = pd.DataFrame({"my col": [2, 3]})
        with pytest.raises(TransformationError, match="overflows"):
            add_formula_column(df, "c", "my col ** 1000")

    def test_bool_column_formula_allowed(self):
        df = pd.DataFrame({"a": [True, False, True]})
        result = add_formula_column(df, "c", "a + 1")
        assert result["c"].tolist() == [2, 1, 2]

    def test_comparison_with_power_uses_exact_values(self):
        # The power forces the fallback path, so the comparison around it
        # must also be evaluated exactly rather than on wrapped values.
        df = pd.DataFrame({"a": [2, 3]})
        result = add_formula_column(df, "c", "(a ** 10) > 100")
        assert result["c"].tolist() == [True, True]

    def test_in_range_int_formula_allowed(self):
        df = pd.DataFrame({"a": [1000000000, 1000000000], "b": [1000000000, 3]})
        result = add_formula_column(df, "c", "a * b")
        assert result["c"].tolist() == [1000000000000000000, 3000000000]

    def test_large_in_range_subtraction_above_2_pow_53_allowed(self):
        # Epoch-nanosecond-scale operands: the exact difference is small,
        # and it must not be rejected just because the operands exceed the
        # 2**53 float64 precision limit.
        df = pd.DataFrame({"ts1": [1700000000000000000], "ts2": [1700000000000000300]})
        result = add_formula_column(df, "c", "ts2 - ts1")
        assert result["c"].tolist() == [300]

    def test_large_in_range_modulo_above_2_pow_53_allowed(self):
        df = pd.DataFrame({"a": [1700000000000000300], "b": [97]})
        result = add_formula_column(df, "c", "a % b")
        assert result["c"].tolist() == [73]

    def test_int_formula_with_nulls_allowed(self):
        df = pd.DataFrame({"a": pd.array([2, None], dtype="Int64")})
        result = add_formula_column(df, "c", "a + 1")
        assert result["c"].tolist() == [3, pd.NA]

    def test_string_power_operand_returns_400_not_500(self):
        # `10 ** -\"a\"` is rejected at evaluation; validation itself must
        # not crash folding the string operand.
        df = pd.DataFrame({"a": [2, 3]})
        with pytest.raises(TransformationError, match="could not be evaluated"):
            add_formula_column(df, "c", '10 ** -"a"')

    def test_comparison_exponent_evaluates(self):
        df = pd.DataFrame({"a": [1, 2]})
        result = add_formula_column(df, "c", "2 ** (1 < 2)")
        assert result["c"].tolist() == [2, 2]

    def test_blank_name_raises(self, sample_df):
        with pytest.raises(TransformationError, match="empty"):
            add_formula_column(sample_df, "   ", "price * 2")

    def test_duplicate_name_raises(self, sample_df):
        with pytest.raises(TransformationError, match="already exists"):
            add_formula_column(sample_df, "price", "quantity * 2")

    def test_unknown_column_raises(self, sample_df):
        with pytest.raises(HTTPException):
            add_formula_column(sample_df, "total", "missing * 2")

    def test_apostrophe_column_name(self):
        df = pd.DataFrame({"buyer's price": [1.0, 2.0]})
        result = add_formula_column(df, "doubled", "buyer's price * 2")
        assert result["doubled"].tolist() == [2.0, 4.0]

    def test_overlapping_column_names(self):
        df = pd.DataFrame({"amount due": [1, 2], "total amount due": [10, 20]})
        result = add_formula_column(df, "sum", "total amount due + amount due")
        assert result["sum"].tolist() == [11, 22]

    def test_keyword_column_name_uses_column_values(self):
        df = pd.DataFrame({"True": [1, 0, 1]})
        result = add_formula_column(df, "copy", "True")
        assert result["copy"].tolist() == [1, 0, 1]

    def test_literal_equal_to_a_column_name_compares_values(self, sample_df):
        df = sample_df.assign(status=["unit cost", "other", "unit cost"])
        result = add_formula_column(df, "is_unit_cost", 'status == "unit cost"')
        assert result["is_unit_cost"].tolist() == [True, False, True]

    def test_giant_constant_power_rejected_without_evaluating(self, sample_df):
        # Must fail fast at validation: evaluating 10 ** 10 ** 8 hangs.
        with pytest.raises(HTTPException):
            add_formula_column(sample_df, "huge", "10 ** 10 ** 8")

    def test_replay_matches_direct_apply(self, sample_df):
        details = {"formula_col_params": {"column_name": "total", "expression": "price * quantity"}}
        replayed = apply_logged_transformation(sample_df, "addFormulaCol", details)
        direct = add_formula_column(sample_df, "total", "price * quantity")
        pd.testing.assert_frame_equal(replayed, direct)

    def test_small_string_repetition_evaluates(self, sample_df):
        result = add_formula_column(sample_df, "pad", '"a" * 3')
        assert result["pad"].tolist() == ["aaa", "aaa", "aaa"]

    def test_string_repetition_at_cap_evaluates(self, sample_df):
        result = add_formula_column(sample_df, "pad", '"a" * 100000')
        assert all(len(v) == 100000 for v in result["pad"])

    def test_huge_string_repetition_rejected(self, sample_df):
        with pytest.raises(HTTPException, match="100000"):
            add_formula_column(sample_df, "pad", '"a" * 100001')

    def test_power_folded_repetition_rejected(self, sample_df):
        with pytest.raises(HTTPException):
            add_formula_column(sample_df, "pad", '"a" * 10 ** 9')


@pytest.fixture
def project_id(client, sample_csv):
    with open(sample_csv, "rb") as f:
        response = client.post(
            "/projects/upload",
            files={"file": ("test.csv", f, "text/csv")},
            data={"projectName": "Formula Columns", "projectDescription": "fixture"},
        )
    assert response.status_code == 200, response.text
    return response.json()["project_id"]


class TestFormulaColumnEndpoint:
    def _payload(self, name="double_age", expression="age * 2"):
        return {
            "operation_type": "addFormulaCol",
            "formula_col_params": {"column_name": name, "expression": expression},
        }

    def test_apply_persists_column(self, client, project_id):
        response = client.post(f"/projects/{project_id}/transform", json=self._payload())
        assert response.status_code == 200, response.text
        assert "double_age" in response.json()["columns"]

        details = client.get(f"/projects/get/{project_id}").json()
        assert "double_age" in details["columns"]

    def test_apply_is_logged(self, client, project_id):
        client.post(f"/projects/{project_id}/transform", json=self._payload())

        logs = client.get(f"/logs/{project_id}").json()
        assert any(log["action_type"] == "addFormulaCol" for log in logs)

    def test_preview_does_not_persist(self, client, project_id):
        response = client.post(f"/projects/{project_id}/transform?preview=true", json=self._payload())
        assert response.status_code == 200
        assert "double_age" in response.json()["columns"]

        details = client.get(f"/projects/get/{project_id}").json()
        assert "double_age" not in details["columns"]

    def test_missing_params_returns_400(self, client, project_id):
        response = client.post(f"/projects/{project_id}/transform", json={"operation_type": "addFormulaCol"})
        assert response.status_code == 400
        assert response.json()["detail"] == "Formula column parameters required"

    def test_dangerous_expression_returns_400(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform",
            json=self._payload(name="evil", expression="__import__('os').system('true')"),
        )
        assert response.status_code == 400

    def test_giant_power_returns_400_without_hanging(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform?preview=true",
            json=self._payload(name="huge", expression="10 ** 10 ** 8"),
        )
        assert response.status_code == 400
        assert "too large" in response.json()["detail"]

    def test_complex_result_returns_400(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform?preview=true",
            json=self._payload(name="c", expression="(-1) ** 0.5"),
        )
        assert response.status_code == 400
        assert "complex" in response.json()["detail"]

    def test_unknown_column_returns_400(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform",
            json=self._payload(name="oops", expression="missing_column * 2"),
        )
        assert response.status_code == 400

    def test_blank_params_return_422(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform",
            json=self._payload(name="", expression=""),
        )
        assert response.status_code == 422

    def test_huge_string_repetition_returns_400(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/transform?preview=true",
            json=self._payload(name="pad", expression='"a" * 100001'),
        )
        assert response.status_code == 400
        assert "100000" in response.json()["detail"]
