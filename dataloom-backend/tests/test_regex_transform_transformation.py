"""Tests for regexTransform transformation."""

import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.schemas import OperationType, RegexAction, RegexTransformParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    operation_summary,
    regex_transform,
)


@pytest.fixture
def sample_regex_df() -> pd.DataFrame:
    """Provide a sample DataFrame with text values and missing entries."""
    return pd.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "text": ["Order-123", "order-456", "NoNumber", None],
        }
    )


class TestRegexTransformCore:
    """Test suite for regex_transform actions."""

    def test_regex_replace_in_place_and_case_sensitivity(self, sample_regex_df: pd.DataFrame):
        """Verify regex replace honors case_sensitive and preserves None."""
        res_cs = regex_transform(
            sample_regex_df,
            column="text",
            action="replace",
            pattern=r"Order-(\d+)",
            replacement=r"#\1",
            case_sensitive=True,
        )
        assert res_cs["text"].iloc[0] == "#123"
        assert res_cs["text"].iloc[1] == "order-456"
        assert res_cs["text"].iloc[2] == "NoNumber"
        assert res_cs["text"].iloc[3] is None

        res_ci = regex_transform(
            sample_regex_df,
            column="text",
            action="replace",
            pattern=r"order-(\d+)",
            replacement=r"#\1",
            case_sensitive=False,
        )
        assert res_ci["text"].iloc[0] == "#123"
        assert res_ci["text"].iloc[1] == "#456"

    def test_regex_extract_capture_group_and_full_match(self, sample_regex_df: pd.DataFrame):
        """Verify regex extract pulls first capture group or full match and creates output column."""
        res_group = regex_transform(
            sample_regex_df,
            column="text",
            action="extract",
            pattern=r"(\d+)",
        )
        assert "text_extract" in res_group.columns
        assert res_group["text_extract"].iloc[0] == "123"
        assert res_group["text_extract"].iloc[1] == "456"
        assert pd.isna(res_group["text_extract"].iloc[2])
        assert pd.isna(res_group["text_extract"].iloc[3])

        res_full = regex_transform(
            sample_regex_df,
            column="text",
            action="extract",
            pattern=r"\d+",
            output_column="digits",
        )
        assert res_full["digits"].iloc[0] == "123"

    def test_regex_match_boolean_indicator(self, sample_regex_df: pd.DataFrame):
        """Verify regex match produces boolean values and preserves nulls."""
        res = regex_transform(
            sample_regex_df,
            column="text",
            action="match",
            pattern=r"^order-\d+$",
            case_sensitive=False,
        )
        assert "text_match" in res.columns
        assert res["text_match"].iloc[0] is True
        assert res["text_match"].iloc[1] is True
        assert res["text_match"].iloc[2] is False
        assert res["text_match"].iloc[3] is None

    def test_all_null_column_and_in_place_extract(self):
        """Verify all-null columns return cleanly and in-place extract overwrites source column."""
        df_null = pd.DataFrame({"txt": [None, None]})
        res_null = regex_transform(df_null, column="txt", action="extract", pattern=r"\d+")
        assert "txt_extract" in res_null.columns
        assert res_null["txt_extract"].isna().all()

        df_in = pd.DataFrame({"code": ["A-10", "B-20"]})
        res_in = regex_transform(df_in, column="code", action="extract", pattern=r"(\d+)", output_column="code")
        assert list(res_in.columns) == ["code"]
        assert res_in["code"].tolist() == ["10", "20"]


class TestRegexTransformValidation:
    """Test suite for regex_transform validation and error handling."""

    def test_missing_column_and_unknown_action_raises(self, sample_regex_df: pd.DataFrame):
        """Verify missing column and unknown action raise TransformationError."""
        with pytest.raises(TransformationError, match="not found"):
            regex_transform(sample_regex_df, column="missing", pattern=r"\d+")

        with pytest.raises(TransformationError, match="Unknown regex action"):
            regex_transform(sample_regex_df, column="text", action="split", pattern=r"\d+")

    def test_empty_or_invalid_pattern_raises(self, sample_regex_df: pd.DataFrame):
        """Verify empty or malformed regex raises TransformationError."""
        with pytest.raises(TransformationError, match="must not be empty"):
            regex_transform(sample_regex_df, column="text", pattern="")

        with pytest.raises(TransformationError, match="Invalid regular expression"):
            regex_transform(sample_regex_df, column="text", pattern=r"[unclosed")

    def test_rejects_numeric_boolean_and_temporal_columns(self):
        """Verify numeric, boolean, datetime, and timedelta columns are rejected."""
        for df_bad, col in [
            (pd.DataFrame({"n": [1, 2]}), "n"),
            (pd.DataFrame({"b": [True, False]}), "b"),
            (pd.DataFrame({"d": pd.to_datetime(["2024-01-01", "2024-01-02"])}), "d"),
            (pd.DataFrame({"t": pd.to_timedelta(["1D", "2D"])}), "t"),
        ]:
            with pytest.raises(TransformationError, match="not a text column"):
                regex_transform(df_bad, column=col, pattern=r"\d+")

    def test_output_column_collision_and_blank_raises(self, sample_regex_df: pd.DataFrame):
        """Verify output_column collision and blank strings raise TransformationError."""
        with pytest.raises(TransformationError, match="already exists"):
            regex_transform(sample_regex_df, column="text", action="extract", pattern=r"\d+", output_column="id")

        with pytest.raises(TransformationError, match="empty"):
            regex_transform(sample_regex_df, column="text", action="extract", pattern=r"\d+", output_column="   ")

        df_dup = pd.DataFrame({"text": ["a1"], "text_extract": ["x"]})
        with pytest.raises(TransformationError, match="already exists"):
            regex_transform(df_dup, column="text", action="extract", pattern=r"\d+")

    def test_regex_extract_optional_and_alternation_groups(self):
        """Verify extract branches on compiled.groups instead of m.lastindex."""
        df = pd.DataFrame({"txt": ["x", "xa", "b", "a"]})

        res_opt = regex_transform(df, column="txt", action="extract", pattern=r"x(a)?")
        assert pd.isna(res_opt["txt_extract"].iloc[0])
        assert res_opt["txt_extract"].iloc[1] == "a"
        assert pd.isna(res_opt["txt_extract"].iloc[2])

        res_alt = regex_transform(df, column="txt", action="extract", pattern=r"(a)|(b)")
        assert pd.isna(res_alt["txt_extract"].iloc[0])
        assert res_alt["txt_extract"].iloc[1] == "a"
        assert pd.isna(res_alt["txt_extract"].iloc[2])
        assert res_alt["txt_extract"].iloc[3] == "a"

    def test_pydantic_schema_validation(self):
        """Verify Pydantic schema validation rejects invalid regexes, templates, and oversized replacements."""
        params = RegexTransformParams(column="text", action=RegexAction.extract, pattern=r"(\d+)")
        assert params.action == RegexAction.extract

        with pytest.raises(ValueError, match="Invalid regular expression"):
            RegexTransformParams(column="text", pattern=r"[unclosed")

        for bad_tpl in (r"\9", r"\g<nope>", r"\x", "\\"):
            with pytest.raises(ValueError, match="Invalid regex replacement"):
                RegexTransformParams(column="text", action=RegexAction.replace, pattern=r"(a)", replacement=bad_tpl)

        with pytest.raises(ValueError):
            RegexTransformParams(column="text", action=RegexAction.replace, pattern=r"a", replacement="x" * 501)


class TestPipelineAndHttpLifecycle:
    """Test suite for registry integration, replay, and HTTP lifecycle."""

    def test_transformation_registry_spec(self):
        """Verify regexTransform registry spec is configured as reusable."""
        spec = TRANSFORMATION_REGISTRY.get(OperationType.regexTransform)
        assert spec is not None
        assert spec.func == "regex_transform"
        assert spec.reusable is True

        payload = {
            "regex_transform_params": {
                "column": "email",
                "action": "extract",
                "pattern": r"@(.+)$",
                "replacement": "",
                "case_sensitive": False,
                "output_column": "domain",
            }
        }
        assert spec.build_args(payload) == ("email", "extract", r"@(.+)$", "", False, "domain")

    def test_pipeline_replay_apply_logged_transformation(self, sample_regex_df: pd.DataFrame):
        """Verify apply_logged_transformation replays regexTransform cleanly."""
        details = {
            "regex_transform_params": {
                "column": "text",
                "action": "extract",
                "pattern": r"(\d+)",
            }
        }
        result = apply_logged_transformation(sample_regex_df, OperationType.regexTransform, details)
        assert result["text_extract"].iloc[0] == "123"

    def test_operation_summary_formatting(self):
        """Verify operation_summary renders regexTransform parameters cleanly."""
        details = {"regex_transform_params": {"column": "text", "action": "extract", "pattern": r"\d+"}}
        summary = operation_summary(OperationType.regexTransform, details)
        assert "column: text" in summary
        assert "action: extract" in summary

    def test_http_transform_endpoint_preview_and_commit(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """Verify full HTTP lifecycle: preview, commit, undo, and redo."""
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,code\n1,item-10\n2,item-20\n"
        files = {"file": ("regex.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        data = {"projectName": "Regex Project", "projectDescription": "Regex transform test"}
        upload_resp = client.post("/projects/upload", files=files, data=data)
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "regexTransform",
            "regex_transform_params": {
                "column": "code",
                "action": "extract",
                "pattern": r"(\d+)",
                "output_column": "item_num",
            },
        }

        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        idx = preview_resp.json()["columns"].index("item_num")
        assert [row[idx] for row in preview_resp.json()["rows"]] == ["10", "20"]

        assert "item_num" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        assert "item_num" in client.get(f"/projects/get/{project_id}").json()["columns"]

        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        assert "item_num" not in client.get(f"/projects/get/{project_id}").json()["columns"]

        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        assert "item_num" in client.get(f"/projects/get/{project_id}").json()["columns"]

    @pytest.mark.parametrize("bad_replacement", [r"\9", r"\g<nope>", r"\g<9>", r"\x", "\\"])
    @pytest.mark.parametrize("rows", [["a", "b"], ["zzz", "yyy"], [None, None]])
    def test_invalid_replacement_group_raises_transformation_error(self, bad_replacement: str, rows: list[str | None]):
        df = pd.DataFrame({"txt": rows})
        with pytest.raises(TransformationError, match="Invalid regex replacement"):
            regex_transform(df, "txt", action="replace", pattern=r"(a)", replacement=bad_replacement)

    def test_timeout_budget_converts_to_transformation_error(self, monkeypatch: pytest.MonkeyPatch):
        import app.services.transformation_service.cleaning as cleaning_mod

        monkeypatch.setattr(cleaning_mod, "REGEX_TIME_BUDGET_SECONDS", 0.0)
        df = pd.DataFrame({"txt": ["aaaa"]})
        for action in ("match", "extract", "replace"):
            with pytest.raises(TransformationError, match="timed out"):
                regex_transform(df, "txt", action=action, pattern=r"(a+)+$")

    def test_all_null_numeric_column_rejected_and_stripped_default_output(self):
        df_num_null = pd.DataFrame({"num": pd.Series([None, None], dtype="float64")})
        with pytest.raises(TransformationError, match="not a text column"):
            regex_transform(df_num_null, "num", action="replace", pattern=r"\d+")

        df_ws = pd.DataFrame({" code ": ["A-10", "B-20"]})
        res = regex_transform(df_ws, "code", action="extract", pattern=r"(\d+)")
        assert "code_extract" in res.columns

    def test_mixed_object_column_coerced_to_str(self):
        df = pd.DataFrame({"mixed": pd.Series(["id-10", 20, None], dtype=object)})
        res = regex_transform(df, "mixed", action="match", pattern=r"\d+")
        assert res["mixed_match"].iloc[:2].tolist() == [True, True]
        assert pd.isna(res["mixed_match"].iloc[2])
