import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas.enums import OperationType
from app.schemas.transforms import ConcatColumnsParams, SplitColumnParams
from app.services.transformation_service import TransformationError, concat_columns, split_column
from app.services.transformation_service.registry import TRANSFORMATION_REGISTRY


class TestSplitColumnSchemas:
    def test_empty_delimiter_rejected(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full", delimiter="", new_columns=["a", "b"])

    def test_fewer_than_two_new_columns_rejected(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full", delimiter=",", new_columns=["only_one"])

    def test_duplicate_new_columns_rejected(self):
        with pytest.raises(ValidationError):
            SplitColumnParams(column="full", delimiter=",", new_columns=["a", "a"])


class TestConcatColumnsSchemas:
    def test_fewer_than_two_columns_rejected(self):
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["a"], separator=" ", new_column="out")

    def test_empty_new_column_rejected(self):
        with pytest.raises(ValidationError):
            ConcatColumnsParams(columns=["a", "b"], separator=" ", new_column="   ")


class TestSplitColumnTransform:
    def test_split_keeps_remainder_and_handles_short_and_empty_rows(self):
        df = pd.DataFrame({"full": ["Turing, Alan, M", "Ada", None], "other": [1, 2, 3]})
        res = split_column(df, "full", ", ", ["last", "first"])
        assert list(res.columns) == ["full", "last", "first", "other"]
        assert res["last"].tolist() == ["Turing", "Ada", None]
        assert res["first"].tolist() == ["Alan, M", None, None]

    def test_split_drop_source_and_regex_metachar_literal(self):
        df = pd.DataFrame({"code": ["a.b.c", "x|y"]})
        res = split_column(df, "code", ".", ["p1", "p2"], drop_source=True)
        assert list(res.columns) == ["p1", "p2"]
        assert res["p1"].tolist() == ["a", "x|y"]
        assert res["p2"].tolist() == ["b.c", None]

    def test_split_non_text_column_rejected(self):
        df = pd.DataFrame({"num": [1, 2, 3]})
        with pytest.raises(TransformationError, match="Cast Data Type"):
            split_column(df, "num", ",", ["a", "b"])

    def test_split_clashing_output_column_rejected(self):
        df = pd.DataFrame({"full": ["a,b"], "a": [1]})
        with pytest.raises(TransformationError, match="already exist"):
            split_column(df, "full", ",", ["a", "b"])


class TestConcatColumnsTransform:
    def test_concat_skip_nulls_true_and_false(self):
        df = pd.DataFrame({"first": ["Grace", "Ada"], "last": [None, "Lovelace"]})
        res_skip = concat_columns(df, ["first", "last"], separator=" ", new_column="full", skip_nulls=True)
        assert res_skip["full"].tolist() == ["Grace", "Ada Lovelace"]

        res_strict = concat_columns(df, ["first", "last"], separator=" ", new_column="full", skip_nulls=False)
        assert res_strict["full"].iloc[0] is None
        assert res_strict["full"].iloc[1] == "Ada Lovelace"

    def test_concat_whole_number_floats_strip_dot_zero(self):
        df = pd.DataFrame({"city": ["Delhi", "Mumbai"], "zip": [110001.0, float("nan")]})
        res = concat_columns(df, ["city", "zip"], separator="-", new_column="label", skip_nulls=True)
        assert res["label"].tolist() == ["Delhi-110001", "Mumbai"]

    def test_concat_drop_sources(self):
        df = pd.DataFrame({"a": ["x"], "b": ["y"], "c": [1]})
        res = concat_columns(df, ["a", "b"], separator="_", new_column="ab", drop_sources=True)
        assert list(res.columns) == ["ab", "c"]
        assert res["ab"].tolist() == ["x_y"]


class TestRegistryAndHttpLifecycle:
    def test_registry_specs_present_and_reusable(self):
        assert TRANSFORMATION_REGISTRY[OperationType.splitCol].reusable is True
        assert TRANSFORMATION_REGISTRY[OperationType.concatCols].reusable is True

    def test_http_preview_commit_undo_redo(self, client: TestClient):
        upload = client.post(
            "/projects/upload",
            data={"projectName": "SplitConcat", "projectDescription": "test"},
            files={"file": ("data.csv", b'full,id\n"Lovelace, Ada",1\n', "text/csv")},
        )
        assert upload.status_code == 200
        pid = upload.json()["project_id"]

        prev = client.post(
            f"/projects/{pid}/transform?preview=true",
            json={
                "operation_type": "splitCol",
                "split_col_params": {
                    "column": "full",
                    "delimiter": ", ",
                    "new_columns": ["last", "first"],
                    "drop_source": False,
                },
            },
        )
        assert prev.status_code == 200
        assert prev.json()["columns"] == ["full", "last", "first", "id"]

        commit = client.post(
            f"/projects/{pid}/transform?preview=false",
            json={
                "operation_type": "splitCol",
                "split_col_params": {
                    "column": "full",
                    "delimiter": ", ",
                    "new_columns": ["last", "first"],
                    "drop_source": False,
                },
            },
        )
        assert commit.status_code == 200

        undo = client.post(f"/projects/{pid}/undo")
        assert undo.status_code == 200
        assert undo.json()["columns"] == ["full", "id"]

        redo = client.post(f"/projects/{pid}/redo")
        assert redo.status_code == 200
        assert redo.json()["columns"] == ["full", "last", "first", "id"]
