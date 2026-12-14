"""Tests for Split Column (splitCol) and Concatenate Columns (concatCols).

Verifies Pydantic schema validation, edge cases, registry metadata, provenance
summaries, pipeline replay across projects, and transactional HTTP preview,
commit, undo, and redo lifecycles.
"""

import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas import ConcatColumnsParams, OperationType, SplitColumnParams
from app.services.transformation_service import (
    TRANSFORMATION_REGISTRY,
    TransformationError,
    apply_logged_transformation,
    concat_columns,
    operation_label,
    operation_summary,
    split_column,
)


class TestSplitAndConcatSchemasAndRegistry:
    """Schema validation and registry wiring tests for splitCol and concatCols."""

    def test_split_column_schema_accepts_valid_inputs_including_space_delimiter(self):
        params = SplitColumnParams(
            column="full_name",
            delimiter=" ",
            new_columns=[" first_name ", "last_name"],
            drop_source=True,
        )
        assert params.delimiter == " "
        assert params.new_columns == ["first_name", "last_name"]
        assert params.drop_source is True

    def test_split_column_schema_rejects_empty_delimiter(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full_name", delimiter="", new_columns=["a", "b"])

    def test_split_column_schema_rejects_fewer_than_two_or_more_than_twenty_columns(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full_name", delimiter=",", new_columns=["only_one"])
        with pytest.raises(ValidationError):
            SplitColumnParams(
                column="full_name",
                delimiter=",",
                new_columns=[f"col_{i}" for i in range(21)],
            )

    def test_split_column_schema_rejects_blank_duplicate_or_clashing_names(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full_name", delimiter=",", new_columns=["first", "   "])
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full_name", delimiter=",", new_columns=["dup", " dup "])
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full_name", delimiter=",", new_columns=["full_name", "rest"])

    def test_concat_columns_schema_accepts_empty_separator_and_defaults(self):
        params = ConcatColumnsParams(
            columns=["first_name", "last_name"],
            separator="",
            new_column=" full_name ",
        )
        assert params.separator == ""
        assert params.new_column == "full_name"
        assert params.skip_nulls is True
        assert params.drop_sources is False

    def test_concat_columns_schema_rejects_fewer_than_two_duplicate_or_clashing_columns(self):
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["only_one"], separator=" ", new_column="out")
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["first", " first "], separator=" ", new_column="out")
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["first", "   "], separator=" ", new_column="out")
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["first", "last"], separator=" ", new_column="first")
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["first", "last"], separator=" ", new_column="   ")

    def test_service_clashing_with_unrelated_existing_columns_rejected(self):
        df = pd.DataFrame({"id": ["1", "2"], "full_name": ["Lovelace, Ada", "Turing, Alan"]})
        with pytest.raises(TransformationError, match="already exists"):
            split_column(df, "full_name", ", ", ["id", "first_name"])
        with pytest.raises(TransformationError, match="already exists"):
            concat_columns(df, ["id", "full_name"], " - ", "id ")

    def test_registry_specs_are_reusable_and_have_labels_and_summaries(self):
        split_spec = TRANSFORMATION_REGISTRY.get(OperationType.splitCol)
        assert split_spec is not None
        assert split_spec.func == "split_column"
        assert split_spec.reusable is True
        assert operation_label(OperationType.splitCol) == "Split column"

        split_details = {
            "split_col_params": {
                "column": "full_name",
                "delimiter": ", ",
                "new_columns": ["last_name", "first_name"],
                "drop_source": True,
            }
        }
        assert split_spec.build_args(split_details) == (
            "full_name",
            ", ",
            ["last_name", "first_name"],
            True,
        )
        split_summary = operation_summary(OperationType.splitCol, split_details)
        assert "column: full_name" in split_summary
        assert "last_name, first_name" in split_summary

        concat_spec = TRANSFORMATION_REGISTRY.get(OperationType.concatCols)
        assert concat_spec is not None
        assert concat_spec.func == "concat_columns"
        assert concat_spec.reusable is True
        assert operation_label(OperationType.concatCols) == "Concatenate columns"

        concat_details = {
            "concat_cols_params": {
                "columns": ["first_name", "last_name"],
                "separator": " ",
                "new_column": "full_name",
                "skip_nulls": True,
                "drop_sources": False,
            }
        }
        assert concat_spec.build_args(concat_details) == (
            ["first_name", "last_name"],
            " ",
            "full_name",
            True,
            False,
        )
        concat_summary = operation_summary(OperationType.concatCols, concat_details)
        assert "columns: first_name, last_name" in concat_summary
        assert "new_column: full_name" in concat_summary

    def test_replay_split_and_concat_on_another_dataframe(self):
        other_df = pd.DataFrame(
            {
                "author": ["Hopper, Grace, B", "Knuth", None],
                "zip": [110001.0, np.nan, 560001.0],
            }
        )
        after_split = apply_logged_transformation(
            other_df,
            OperationType.splitCol,
            {
                "split_col_params": {
                    "column": "author",
                    "delimiter": ", ",
                    "new_columns": ["surname", "given"],
                    "drop_source": True,
                }
            },
        )
        assert list(after_split.columns) == ["surname", "given", "zip"]
        assert after_split["surname"].iloc[0] == "Hopper"
        assert after_split["given"].iloc[0] == "Grace, B"
        assert after_split["surname"].iloc[1] == "Knuth"
        assert pd.isna(after_split["given"].iloc[1])

        after_concat = apply_logged_transformation(
            after_split,
            OperationType.concatCols,
            {
                "concat_cols_params": {
                    "columns": ["surname", "zip"],
                    "separator": " #",
                    "new_column": "tag",
                    "skip_nulls": True,
                    "drop_sources": False,
                }
            },
        )
        assert after_concat["tag"].iloc[0] == "Hopper #110001"
        assert after_concat["tag"].iloc[1] == "Knuth"
        assert after_concat["tag"].iloc[2] == "560001"


class TestSplitAndConcatHttpLifecycle:
    """End-to-end HTTP tests for preview, commit, undo, redo, and error responses."""

    def test_split_col_http_preview_commit_undo_redo(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = 'id,full_name,city\n1,"Lovelace, Ada",London\n2,"Turing, Alan, M",Manchester\n3,Cher,LA\n4,,NYC\n'
        files = {"file": ("people.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "Split Project", "projectDescription": "Split column test"},
        )
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "splitCol",
            "split_col_params": {
                "column": "full_name",
                "delimiter": ", ",
                "new_columns": ["last_name", "first_name"],
                "drop_source": True,
            },
        }

        # Step 1: Preview does not persist changes
        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        preview_data = preview_resp.json()
        assert preview_data["columns"] == ["id", "last_name", "first_name", "city"]
        assert preview_data["rows"] == [
            [1, "Lovelace", "Ada", "London"],
            [2, "Turing", "Alan, M", "Manchester"],
            [3, "Cher", None, "LA"],
            [4, None, None, "NYC"],
        ]

        uncommitted = client.get(f"/projects/get/{project_id}").json()
        assert uncommitted["columns"] == ["id", "full_name", "city"]

        # Step 2: Commit transformation
        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        committed = client.get(f"/projects/get/{project_id}").json()
        assert committed["columns"] == ["id", "last_name", "first_name", "city"]
        assert committed["rows"][1] == [2, "Turing", "Alan, M", "Manchester"]

        # Step 3: Undo restores original column
        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        undone = client.get(f"/projects/get/{project_id}").json()
        assert undone["columns"] == ["id", "full_name", "city"]

        # Step 4: Redo re-applies split
        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        redone = client.get(f"/projects/get/{project_id}").json()
        assert redone["columns"] == ["id", "last_name", "first_name", "city"]

    def test_split_keeps_source_across_preview_commit_undo_and_redo(self, client: TestClient):
        upload = client.post(
            "/projects/upload",
            data={"projectName": "Keep source", "projectDescription": "Split column test"},
            files={"file": ("names.csv", b'full,id\n"Lovelace, Ada",1\n', "text/csv")},
        )
        assert upload.status_code == 200
        pid = upload.json()["project_id"]
        payload = {
            "operation_type": "splitCol",
            "split_col_params": {
                "column": "full",
                "delimiter": ", ",
                "new_columns": ["last", "first"],
                "drop_source": False,
            },
        }
        expected = ["full", "last", "first", "id"]
        preview = client.post(f"/projects/{pid}/transform", params={"preview": "true"}, json=payload)
        assert preview.status_code == 200
        assert preview.json()["columns"] == expected
        committed = client.post(f"/projects/{pid}/transform", json=payload)
        assert committed.status_code == 200
        assert committed.json()["columns"] == expected
        undone = client.post(f"/projects/{pid}/undo")
        assert undone.status_code == 200
        assert undone.json()["columns"] == ["full", "id"]
        redone = client.post(f"/projects/{pid}/redo")
        assert redone.status_code == 200
        assert redone.json()["columns"] == expected
        assert redone.json()["rows"] == [["Lovelace, Ada", "Lovelace", "Ada", 1]]

    def test_concat_cols_http_preview_commit_undo_redo_with_csv_float_ids(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        # Missing postal_code on row 2 makes pd.read_csv parse postal_code as float64;
        # concatCols must render 110001 rather than "110001.0".
        csv_content = "first_name,last_name,postal_code\nAda,Lovelace,110001\nGrace,,\nAlan,Turing,560001\n"
        files = {"file": ("contacts.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "Concat Project", "projectDescription": "Concat columns test"},
        )
        assert upload_resp.status_code == 200
        project_id = upload_resp.json()["project_id"]

        payload = {
            "operation_type": "concatCols",
            "concat_cols_params": {
                "columns": ["first_name", "last_name", "postal_code"],
                "separator": " ",
                "new_column": "display_label",
                "skip_nulls": True,
                "drop_sources": False,
            },
        }

        # Step 1: Preview
        preview_resp = client.post(
            f"/projects/{project_id}/transform",
            params={"preview": "true"},
            json=payload,
        )
        assert preview_resp.status_code == 200
        label_idx = preview_resp.json()["columns"].index("display_label")
        assert [r[label_idx] for r in preview_resp.json()["rows"]] == [
            "Ada Lovelace 110001",
            "Grace",
            "Alan Turing 560001",
        ]

        uncommitted = client.get(f"/projects/get/{project_id}").json()
        assert "display_label" not in uncommitted["columns"]

        # Step 2: Commit
        commit_resp = client.post(f"/projects/{project_id}/transform", json=payload)
        assert commit_resp.status_code == 200
        committed = client.get(f"/projects/get/{project_id}").json()
        assert [r[label_idx] for r in committed["rows"]] == [
            "Ada Lovelace 110001",
            "Grace",
            "Alan Turing 560001",
        ]

        # Step 3: Undo
        undo_resp = client.post(f"/projects/{project_id}/undo")
        assert undo_resp.status_code == 200
        undone = client.get(f"/projects/get/{project_id}").json()
        assert "display_label" not in undone["columns"]

        # Step 4: Redo
        redo_resp = client.post(f"/projects/{project_id}/redo")
        assert redo_resp.status_code == 200
        redone = client.get(f"/projects/get/{project_id}").json()
        assert [r[label_idx] for r in redone["rows"]] == [
            "Ada Lovelace 110001",
            "Grace",
            "Alan Turing 560001",
        ]

    def test_http_missing_params_and_non_text_guard_return_400(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        csv_content = "id,name\n1,Alice\n2,Bob\n"
        files = {"file": ("guard.csv", io.BytesIO(csv_content.encode("utf-8")), "text/csv")}
        upload_resp = client.post(
            "/projects/upload",
            files=files,
            data={"projectName": "Guard Project", "projectDescription": "test"},
        )
        project_id = upload_resp.json()["project_id"]

        missing_split = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "splitCol"},
        )
        assert missing_split.status_code == 400
        assert "Split column parameters required" in missing_split.json()["detail"]

        missing_concat = client.post(
            f"/projects/{project_id}/transform",
            json={"operation_type": "concatCols"},
        )
        assert missing_concat.status_code == 400
        assert "Concatenate columns parameters required" in missing_concat.json()["detail"]

        numeric_split = client.post(
            f"/projects/{project_id}/transform",
            json={
                "operation_type": "splitCol",
                "split_col_params": {
                    "column": "id",
                    "delimiter": "-",
                    "new_columns": ["p1", "p2"],
                },
            },
        )
        assert numeric_split.status_code == 400
        assert "Cast Data Type" in numeric_split.json()["detail"]

    def test_saved_pipeline_replays_split_and_concat_on_another_project(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr("os.fsync", lambda fd: None)
        src_csv = 'raw_name,dept\n"Lovelace, Ada",Math\n'
        dst_csv = 'raw_name,dept\n"Turing, Alan, M",CS\n"Hopper",Navy\n'

        src_id = client.post(
            "/projects/upload",
            files={"file": ("src.csv", io.BytesIO(src_csv.encode("utf-8")), "text/csv")},
            data={"projectName": "Source", "projectDescription": "src"},
        ).json()["project_id"]

        dst_id = client.post(
            "/projects/upload",
            files={"file": ("dst.csv", io.BytesIO(dst_csv.encode("utf-8")), "text/csv")},
            data={"projectName": "Target", "projectDescription": "dst"},
        ).json()["project_id"]

        steps = [
            {
                "action_type": "splitCol",
                "action_details": {
                    "operation_type": "splitCol",
                    "split_col_params": {
                        "column": "raw_name",
                        "delimiter": ", ",
                        "new_columns": ["last_name", "first_name"],
                        "drop_source": True,
                    },
                },
            },
            {
                "action_type": "concatCols",
                "action_details": {
                    "operation_type": "concatCols",
                    "concat_cols_params": {
                        "columns": ["first_name", "last_name", "dept"],
                        "separator": " · ",
                        "new_column": "badge",
                        "skip_nulls": True,
                        "drop_sources": False,
                    },
                },
            },
        ]

        create_resp = client.post(
            "/pipelines",
            json={"name": "Split & Badge", "project_id": src_id, "steps": steps},
        )
        assert create_resp.status_code == 200
        pipeline_id = create_resp.json()["id"]

        apply_resp = client.post(f"/pipelines/{pipeline_id}/apply", json={"project_id": dst_id})
        assert apply_resp.status_code == 200
        applied = apply_resp.json()
        assert applied["columns"] == ["last_name", "first_name", "dept", "badge"]
        assert applied["rows"] == [
            ["Turing", "Alan, M", "CS", "Alan, M · Turing · CS"],
            ["Hopper", None, "Navy", "Hopper · Navy"],
        ]
