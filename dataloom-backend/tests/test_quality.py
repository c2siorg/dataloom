"""Tests for the data quality service and endpoints."""

import pandas as pd
import pytest

from app.services import quality_service as qs

# --- Service: detectors ---


class TestDetectDuplicates:
    def test_flags_exact_duplicates(self):
        df = pd.DataFrame({"a": [1, 2, 1], "b": ["x", "y", "x"]})
        issues = qs.detect_duplicates(df)
        assert len(issues) == 1
        assert issues[0]["issue_type"] == "duplicate_rows"
        assert issues[0]["severity"] == "medium"
        assert issues[0]["count"] == 1
        assert issues[0]["sample_rows"] == [2]

    def test_clean_dataframe_has_no_issues(self):
        assert qs.detect_duplicates(pd.DataFrame({"a": [1, 2, 3]})) == []


class TestDetectMissingValues:
    def test_mostly_empty_column_is_high_severity(self):
        df = pd.DataFrame({"x": [1, None, None, None]})
        issues = qs.detect_missing_values(df)
        assert len(issues) == 1
        assert issues[0]["severity"] == "high"
        assert issues[0]["count"] == 3

    def test_some_nulls_are_low_severity(self):
        df = pd.DataFrame({"x": [1, 2, 3, None]})
        issues = qs.detect_missing_values(df)
        assert issues[0]["severity"] == "low"
        assert issues[0]["sample_rows"] == [3]

    def test_sentinel_strings_count_as_missing(self):
        df = pd.DataFrame({"x": ["a", "N/A", "null", "b"]})
        issues = qs.detect_missing_values(df)
        assert issues[0]["count"] == 2

    def test_empty_dataframe(self):
        assert qs.detect_missing_values(pd.DataFrame()) == []


class TestDetectOutliers:
    def test_iqr_flags_extreme_value(self):
        df = pd.DataFrame({"v": [12, 15, 14, 13, 90, 16, 11, 14]})
        issues = qs.detect_outliers(df)
        assert len(issues) == 1
        assert issues[0]["column"] == "v"
        assert issues[0]["count"] == 1
        assert issues[0]["sample_rows"] == [4]

    def test_zscore_method(self):
        values = [10.0] * 30 + [10.5] * 30 + [9.5] * 30 + [200.0]
        issues = qs.detect_outliers(pd.DataFrame({"v": values}), method="zscore")
        assert len(issues) == 1
        assert issues[0]["count"] == 1

    def test_higher_sensitivity_flags_less(self):
        df = pd.DataFrame({"v": [12, 15, 14, 13, 22, 16, 11, 14]})
        default = qs.detect_outliers(df, sensitivity=1.5)
        loose = qs.detect_outliers(df, sensitivity=10.0)
        assert len(default) == 1
        assert loose == []

    def test_constant_column_is_skipped(self):
        assert qs.detect_outliers(pd.DataFrame({"v": [5, 5, 5, 5, 5]})) == []

    def test_too_few_values_skipped(self):
        assert qs.detect_outliers(pd.DataFrame({"v": [1, 100]})) == []

    def test_unknown_method_raises(self):
        with pytest.raises(ValueError):
            qs.detect_outliers(pd.DataFrame({"v": [1, 2, 3, 4]}), method="magic")

    @pytest.mark.parametrize("method", ["iqr", "zscore"])
    def test_infinities_flagged_consistently(self, method):
        df = pd.DataFrame({"v": [10.0, 11.0, 12.0, 13.0, 14.0, float("inf"), float("-inf")]})
        issues = qs.detect_outliers(df, method=method)
        assert len(issues) == 1
        assert issues[0]["count"] == 2
        assert issues[0]["sample_rows"] == [5, 6]

    @pytest.mark.parametrize("method", ["iqr", "zscore"])
    def test_constant_finite_values_with_infinity_flags_only_infinity(self, method):
        df = pd.DataFrame({"v": [5.0, 5.0, 5.0, 5.0, float("inf")]})
        issues = qs.detect_outliers(df, method=method)
        assert len(issues) == 1
        assert issues[0]["count"] == 1
        assert issues[0]["sample_rows"] == [4]

    @pytest.mark.parametrize("method", ["iqr", "zscore"])
    def test_all_infinities_flagged_without_crashing(self, method):
        df = pd.DataFrame({"v": [float("inf"), float("-inf"), float("inf"), float("-inf")]})
        issues = qs.detect_outliers(df, method=method)
        assert len(issues) == 1
        assert issues[0]["count"] == 4

    @pytest.mark.parametrize("method", ["iqr", "zscore"])
    def test_nullable_extension_dtypes_do_not_crash(self, method):
        df = pd.DataFrame(
            {
                "int_col": pd.Series([10, 11, 12, 13, 200, pd.NA], dtype="Int64"),
                "float_col": pd.Series([1.0, 1.1, 1.2, 1.3, pd.NA, float("inf")], dtype="Float64"),
            }
        )
        issues = qs.detect_outliers(df, method=method)
        by_col = {issue["column"]: issue for issue in issues}
        assert "float_col" in by_col
        assert by_col["float_col"]["count"] == 1
        assert by_col["float_col"]["sample_rows"] == [5]


class TestDetectTypeMismatches:
    def test_mostly_numeric_column_flags_offenders(self):
        df = pd.DataFrame({"v": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "oops"]})
        issues = qs.detect_type_mismatches(df)
        assert len(issues) == 1
        assert issues[0]["severity"] == "high"
        assert issues[0]["count"] == 1
        assert issues[0]["sample_rows"] == [9]

    def test_fully_numeric_text_column_is_castable(self):
        df = pd.DataFrame({"v": ["1", "2", "3"]})
        issues = qs.detect_type_mismatches(df)
        assert len(issues) == 1
        assert issues[0]["severity"] == "medium"
        assert "cast" in issues[0]["detail"]

    def test_mostly_dates_flags_offenders(self):
        values = [f"2024-01-{d:02d}" for d in range(1, 10)] + ["not a date"]
        issues = qs.detect_type_mismatches(pd.DataFrame({"v": values}))
        assert len(issues) == 1
        assert issues[0]["severity"] == "high"
        assert issues[0]["count"] == 1

    def test_fully_date_text_column_is_castable(self):
        df = pd.DataFrame({"v": ["2024-01-05", "2024-01-06", "2024-01-07"]})
        issues = qs.detect_type_mismatches(df)
        assert len(issues) == 1
        assert issues[0]["severity"] == "medium"
        assert "cast" in issues[0]["detail"]

    def test_genuinely_textual_column_not_flagged(self):
        df = pd.DataFrame({"v": ["alpha", "beta", "gamma", "delta"]})
        assert qs.detect_type_mismatches(df) == []


class TestValidatePatterns:
    def test_counts_non_matching_values(self):
        df = pd.DataFrame({"sku": ["AB-1234", "CD-5678", "bad", None]})
        issues = qs.validate_patterns(df, [{"column": "sku", "pattern": r"[A-Z]{2}-\d{4}"}])
        assert len(issues) == 1
        assert issues[0]["count"] == 1  # null is skipped, not a violation
        assert issues[0]["severity"] == "medium"

    def test_custom_severity(self):
        df = pd.DataFrame({"sku": ["bad"]})
        issues = qs.validate_patterns(df, [{"column": "sku", "pattern": r"\d+", "severity": "critical"}])
        assert issues[0]["severity"] == "critical"

    def test_all_matching_yields_no_issue(self):
        df = pd.DataFrame({"sku": ["12", "34"]})
        assert qs.validate_patterns(df, [{"column": "sku", "pattern": r"\d+"}]) == []

    def test_invalid_regex_raises(self):
        with pytest.raises(ValueError):
            qs.validate_patterns(pd.DataFrame({"a": ["x"]}), [{"column": "a", "pattern": "("}])

    def test_unknown_column_raises(self):
        with pytest.raises(ValueError):
            qs.validate_patterns(pd.DataFrame({"a": ["x"]}), [{"column": "nope", "pattern": "x"}])

    def test_catastrophic_pattern_hits_time_budget(self, monkeypatch):
        monkeypatch.setattr(qs, "PATTERN_TIME_BUDGET_SECONDS", 0.1)
        df = pd.DataFrame({"a": ["a" * 40]})
        with pytest.raises(ValueError, match="budget"):
            qs.validate_patterns(df, [{"column": "a", "pattern": r"(a|a)+b"}])

    def test_skips_missing_values_before_regex_mapping(self, monkeypatch):
        real_compile = qs.regex.compile
        evaluated_values = []

        class SpyPattern:
            def __init__(self, pattern):
                self._pattern = pattern

            def fullmatch(self, value, timeout=None):
                evaluated_values.append(value)
                return self._pattern.fullmatch(value, timeout=timeout)

        def compile(pattern):
            return SpyPattern(real_compile(pattern))

        monkeypatch.setattr(qs.regex, "compile", compile)

        df = pd.DataFrame(
            {
                "sku": [
                    None,
                    "N/A",
                    "bad",
                    "12",
                    "34",
                ]
            }
        )

        issues = qs.validate_patterns(
            df,
            [{"column": "sku", "pattern": r"\d+"}],
        )

        assert evaluated_values == ["bad", "12", "34"]
        assert len(issues) == 1
        assert issues[0]["count"] == 1
        assert issues[0]["sample_rows"] == [2]


class TestDetectInconsistentFormats:
    def test_whitespace(self):
        df = pd.DataFrame({"city": ["NY ", "LA", " SF"]})
        issues = qs.detect_inconsistent_formats(df)
        ws = [i for i in issues if "whitespace" in i["detail"]]
        assert len(ws) == 1
        assert ws[0]["count"] == 2

    def test_mixed_casing(self):
        df = pd.DataFrame({"country": ["USA", "usa", "USA", "France"]})
        issues = qs.detect_inconsistent_formats(df)
        casing = [i for i in issues if "casing" in i["detail"]]
        assert len(casing) == 1
        assert casing[0]["count"] == 3  # all USA variants are affected

    def test_mixed_date_formats(self):
        df = pd.DataFrame({"d": ["2024-01-05", "2024-01-06", "05/01/2024", "2024-01-08"]})
        issues = qs.detect_inconsistent_formats(df)
        dates = [i for i in issues if "date format" in i["detail"]]
        assert len(dates) == 1

    def test_consistent_column_has_no_issues(self):
        df = pd.DataFrame({"city": ["NY", "LA", "SF"]})
        assert qs.detect_inconsistent_formats(df) == []


class TestSampledGatesOnLargeColumns:
    """Columns longer than the sample size take the sampled-gate paths.

    The cases above use a handful of rows, so they never reach the gates.
    """

    ROWS = 5000

    def _numbers(self, count):
        return [str(index % 997) for index in range(count)]

    def _dates(self, count):
        return [str(day.date()) for day in pd.date_range("2020-01-01", periods=count, freq="D")]

    def test_mostly_numeric_column_still_flags_offenders(self):
        values = self._numbers(self.ROWS - 50) + ["oops"] * 50
        issues = qs.detect_type_mismatches(pd.DataFrame({"v": values}))
        assert len(issues) == 1
        assert issues[0]["severity"] == "high"
        assert issues[0]["count"] == 50

    def test_fully_numeric_text_column_is_still_castable(self):
        issues = qs.detect_type_mismatches(pd.DataFrame({"v": self._numbers(self.ROWS)}))
        assert len(issues) == 1
        assert issues[0]["severity"] == "medium"

    def test_mostly_dates_column_still_flags_offenders(self):
        values = self._dates(self.ROWS - 50) + ["not a date"] * 50
        issues = qs.detect_type_mismatches(pd.DataFrame({"v": values}))
        assert len(issues) == 1
        assert issues[0]["severity"] == "high"
        assert issues[0]["count"] == 50

    def test_mixed_date_formats_still_flagged(self):
        values = [d.replace("-", "/") if index % 3 == 0 else d for index, d in enumerate(self._dates(self.ROWS))]
        issues = qs.detect_inconsistent_formats(pd.DataFrame({"d": values}))
        assert len([i for i in issues if "date format" in i["detail"]]) == 1

    def test_text_column_is_only_parsed_on_the_sample(self, monkeypatch):
        parsed_lengths = []
        real_to_numeric = pd.to_numeric

        def spy(values, *args, **kwargs):
            parsed_lengths.append(len(values))
            return real_to_numeric(values, *args, **kwargs)

        monkeypatch.setattr(pd, "to_numeric", spy)
        df = pd.DataFrame({"order_id": [f"ORD-{index:07d}" for index in range(self.ROWS)]})

        assert qs.detect_type_mismatches(df) == []
        assert qs.detect_inconsistent_formats(df) == []
        assert parsed_lengths
        assert max(parsed_lengths) < self.ROWS


# --- Service: scoring, remediations, assess_quality ---


class TestScoring:
    def test_clean_dataframe_scores_100(self):
        df = pd.DataFrame({"a": [1, 2, 3, 4], "b": ["w", "x", "y", "z"]})
        report = qs.assess_quality(df)
        assert report["overall_score"] == 100.0
        assert report["issue_count"] == 0
        assert report["issues"] == []
        assert report["remediations"] == []
        assert report["column_scores"] == {"a": 100.0, "b": 100.0}

    def test_dirtier_data_scores_lower(self):
        clean = pd.DataFrame({"a": [1, 2, 3, 4]})
        dirty = pd.DataFrame({"a": [1, None, None, 1]})
        assert qs.assess_quality(dirty)["overall_score"] < qs.assess_quality(clean)["overall_score"]

    def test_score_is_bounded(self):
        df = pd.DataFrame({"a": [None, None], "b": [None, None]})
        score = qs.assess_quality(df)["overall_score"]
        assert 0.0 <= score <= 100.0

    def test_empty_dataframe_scores_100(self):
        assert qs.assess_quality(pd.DataFrame())["overall_score"] == 100.0

    def test_column_scores_isolate_the_bad_column(self):
        df = pd.DataFrame({"good": [1, 2, 3, 4], "bad": [1, None, None, None]})
        scores = qs.assess_quality(df)["column_scores"]
        assert scores["good"] == 100.0
        assert scores["bad"] < 100.0

    def test_issues_sorted_by_severity(self):
        df = pd.DataFrame(
            {
                "mostly_null": [1, None, None, None],  # high
                "some_null": [1, 2, 3, None],  # low
            }
        )
        issues = qs.assess_quality(df)["issues"]
        severities = [i["severity"] for i in issues]
        assert severities == sorted(severities, key=["critical", "high", "medium", "low"].index)


class TestRemediations:
    def test_duplicates_map_to_drop_duplicate_operation(self):
        df = pd.DataFrame({"a": [1, 1], "b": [2, 2]})
        report = qs.assess_quality(df)
        ops = {r["issue_type"]: r["operation"] for r in report["remediations"]}
        assert ops["duplicate_rows"] == "dropDuplicate"

    def test_each_issue_gets_a_remediation(self):
        df = pd.DataFrame({"a": [1, None, 3, 4], "b": ["x ", "Y", "y", "z"]})
        report = qs.assess_quality(df)
        assert len(report["remediations"]) == len(report["issues"])

    def test_outlier_remediation_maps_to_handle_outliers(self):
        df = pd.DataFrame({"v": [12, 15, 14, 13, 90, 16, 11, 14]})
        report = qs.assess_quality(df)
        outlier = next(r for r in report["remediations"] if r["issue_type"] == "outliers")
        assert outlier["operation"] == "handleOutliers"
        assert outlier["suggestion"] == "Clip or remove 1 outlier value(s) in 'v'"
        assert report["outlier_method"] == "iqr"
        assert report["outlier_sensitivity"] == 1.5

    def test_outlier_remediation_resolves_issue_when_applied(self):
        """Applying handle_outliers (clip) clears the detected outlier issue."""
        from app.services.transformation_service import handle_outliers

        df = pd.DataFrame({"id": list(range(8)), "v": [12, 15, 14, 13, 90, 16, 11, 14]})
        before = qs.assess_quality(df)
        assert any(r["operation"] == "handleOutliers" for r in before["remediations"])

        cleaned = handle_outliers(df, column="v", method="iqr", action="clip")
        after = qs.assess_quality(cleaned)
        assert after["issues"] == []
        assert after["overall_score"] == 100.0

    def test_mostly_empty_column_remediation_is_manual(self):
        df = pd.DataFrame({"x": [1, None, None, None]})
        report = qs.assess_quality(df)
        rem = next(r for r in report["remediations"] if r["issue_type"] == "missing_values")
        assert "dropping" in rem["suggestion"]
        assert rem["operation"] is None

    def test_date_format_remediation_maps_to_standardize_dates(self):
        df = pd.DataFrame({"d": ["2024-01-05", "2024-01-06", "05/01/2024", "2024-01-08"]})
        remediations = qs.suggest_remediations(qs.detect_inconsistent_formats(df))
        assert remediations[0]["operation"] == "standardizeDates"

    def test_casing_issue_on_column_named_whitespace(self):
        """Sub-case dispatch must not string-match column names in the detail."""
        df = pd.DataFrame({"whitespace_count": ["High", "high", "HIGH", "low"]})
        issues = qs.detect_inconsistent_formats(df)
        remediations = qs.suggest_remediations(issues)
        assert len(remediations) == 1
        assert remediations[0]["operation"] == "standardizeCase"
        assert "casing" in remediations[0]["suggestion"]

    def test_casing_remediation_resolves_issue_when_applied(self):
        """Applying standardize_case clears the inconsistent casing issue."""
        from app.services.transformation_service import standardize_case

        df = pd.DataFrame({"id": [1, 2, 3, 4], "country": ["USA", "usa", "Usa", "Canada"]})
        before = qs.assess_quality(df)
        assert any(r["operation"] == "standardizeCase" for r in before["remediations"])

        cleaned = standardize_case(df, "country", "upper")
        after = qs.assess_quality(cleaned)
        assert after["issues"] == []
        assert after["overall_score"] == 100.0


def test_report_is_json_safe():
    """No NaN/inf anywhere in the payload — same invariant as profiling."""
    import json

    df = pd.DataFrame({"v": [1.0, None, float("inf"), 4.0], "s": ["a", "N/A", "b ", "B"]})
    report = qs.assess_quality(df)
    json.dumps(report, allow_nan=False)  # raises if NaN/inf leaked


# --- Endpoints ---


@pytest.fixture
def project(client, sample_csv):
    """Upload the sample CSV and return the created project payload."""
    with open(sample_csv, "rb") as f:
        response = client.post(
            "/projects/upload",
            files={"file": ("test.csv", f, "text/csv")},
            data={"projectName": "Quality", "projectDescription": "fixture"},
        )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def project_id(project):
    return project["project_id"]


class TestQualityEndpoint:
    def test_run_assessment_returns_report(self, client, project_id):
        response = client.post(f"/projects/{project_id}/quality")
        assert response.status_code == 200, response.text
        body = response.json()
        assert 0 <= body["overall_score"] <= 100
        assert body["issue_count"] == len(body["issues"])
        assert len(body["remediations"]) == len(body["issues"])
        assert body["outlier_method"] == "iqr"
        assert body["outlier_sensitivity"] == 1.5
        # sample_csv has a duplicate row, so at least that issue exists
        assert any(i["issue_type"] == "duplicate_rows" for i in body["issues"])

    def test_assessment_is_stateless_and_repeatable(self, client, project_id):
        first = client.post(f"/projects/{project_id}/quality").json()
        second = client.post(f"/projects/{project_id}/quality").json()
        assert first == second

    def test_pattern_rules_are_applied(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/quality",
            json={"pattern_rules": [{"column": "city", "pattern": r"[A-Z][a-z]+"}]},
        )
        assert response.status_code == 200
        violations = [i for i in response.json()["issues"] if i["issue_type"] == "pattern_violation"]
        # "New York" and "Los Angeles" contain spaces, so they fail the pattern
        assert len(violations) == 1
        assert violations[0]["column"] == "city"

    def test_invalid_regex_returns_422(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/quality",
            json={"pattern_rules": [{"column": "city", "pattern": "("}]},
        )
        assert response.status_code == 422

    def test_unknown_rule_column_returns_422(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/quality",
            json={"pattern_rules": [{"column": "nope", "pattern": "x"}]},
        )
        assert response.status_code == 422

    def test_zscore_method_accepted(self, client, project_id):
        response = client.post(
            f"/projects/{project_id}/quality",
            json={"outlier_method": "zscore", "outlier_sensitivity": 2.5},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["outlier_method"] == "zscore"
        assert body["outlier_sensitivity"] == 2.5

    def test_invalid_method_rejected_by_schema(self, client, project_id):
        response = client.post(f"/projects/{project_id}/quality", json={"outlier_method": "magic"})
        assert response.status_code == 422

    def test_requires_auth(self, anon_client, project_id):
        response = anon_client.post(f"/projects/{project_id}/quality")
        assert response.status_code == 401


def test_quality_handles_mixed_timezone_text_column():
    from app.services.quality_service import assess_quality

    df = pd.DataFrame(
        {
            "ts": [
                "2024-01-01T00:00:00Z",
                "2024-01-02T00:00:00+02:00",
                "2024-01-03T00:00:00Z",
                "2024-01-04T00:00:00+02:00",
                "2024-01-05T00:00:00Z",
                "pending",
            ]
        }
    )
    report = assess_quality(df)
    assert report is not None
    assert any(issue["column"] == "ts" for issue in report["issues"])


def test_detect_outliers_zscore_flags_infinite_and_real_outliers():
    df = pd.DataFrame({"v": [10.0, 11.0, 10.5, 10.2, 9.8, 10.1, 100.0, float("inf")]})
    issues = qs.detect_outliers(df, method="zscore", sensitivity=2.0)
    assert len(issues) == 1
    assert issues[0]["count"] == 2


def test_detect_type_mismatches_handles_string_dtype():
    df = pd.DataFrame({"num_text": pd.Series(["1", "2", "3", "4", "bad"], dtype="string")})
    issues = qs.detect_type_mismatches(df)
    assert len(issues) == 1
    assert issues[0]["issue_type"] == "type_mismatch"
