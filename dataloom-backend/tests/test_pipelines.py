"""Tests for reusable transformation pipelines."""

import uuid
from pathlib import Path

import pandas as pd
import pytest

from app import models
from app.services import project_service
from app.services.pipeline_service import apply_pipeline, check_steps_compatibility, pipeline_steps
from app.services.project_service import commit_undoable_change
from app.services.transformation_service import TransformationError
from app.services.working_copy_service import committed_working_path
from app.utils.pandas_helpers import read_table_safe


def _upload(client, sample_csv, name):
    with open(sample_csv, "rb") as f:
        response = client.post(
            "/projects/upload",
            files={"file": ("test.csv", f, "text/csv")},
            data={"projectName": name, "projectDescription": "fixture"},
        )
    assert response.status_code == 200, response.text
    return response.json()["project_id"]


@pytest.fixture
def project_id(client, sample_csv):
    return _upload(client, sample_csv, "Pipeline Source")


@pytest.fixture
def target_project_id(client, sample_csv):
    return _upload(client, sample_csv, "Pipeline Target")


def _apply_transforms(client, project_id):
    """Apply a filter then a sort so the project has two pending log entries."""
    r1 = client.post(
        f"/projects/{project_id}/transform",
        json={
            "operation_type": "filter",
            "parameters": {"column": "age", "condition": ">", "value": "26"},
        },
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        f"/projects/{project_id}/transform",
        json={"operation_type": "sort", "sort_params": {"column": "name", "ascending": True}},
    )
    assert r2.status_code == 200, r2.text


def _steps_from_logs(client, project_id):
    """Build pipeline steps from a project's logs, oldest first (run order)."""
    logs = sorted(client.get(f"/logs/{project_id}").json(), key=lambda log: log["id"])
    return [{"action_type": log["action_type"], "action_details": log["action_details"]} for log in logs]


def _create_pipeline(client, project_id, name="Clean up", steps=None):
    if steps is None:
        steps = _steps_from_logs(client, project_id)
    return client.post(
        "/pipelines",
        json={"name": name, "project_id": project_id, "steps": steps},
    )


class TestCreatePipeline:
    def test_create_from_logs(self, client, project_id):
        _apply_transforms(client, project_id)
        response = _create_pipeline(client, project_id)
        assert response.status_code == 200, response.text

        body = response.json()
        assert body["name"] == "Clean up"
        assert [step["action_type"] for step in body["steps"]] == ["filter", "sort"]
        assert [step["step_order"] for step in body["steps"]] == [0, 1]

    def test_step_order_is_preserved_as_given(self, client, project_id):
        _apply_transforms(client, project_id)
        steps = list(reversed(_steps_from_logs(client, project_id)))  # sort first, then filter
        response = _create_pipeline(client, project_id, steps=steps)
        assert response.status_code == 200
        assert [step["action_type"] for step in response.json()["steps"]] == ["sort", "filter"]

    def test_from_scratch_step_without_a_matching_log(self, client, project_id):
        # A step authored in the builder, never run on this project, saves fine.
        details = {"parameters": {"column": "age", "condition": ">", "value": "26"}}
        steps = [{"action_type": "filter", "action_details": details}]
        response = _create_pipeline(client, project_id, steps=steps)
        assert response.status_code == 200
        assert [step["action_type"] for step in response.json()["steps"]] == ["filter"]

    def test_unknown_action_type_rejected(self, client, project_id):
        response = _create_pipeline(client, project_id, steps=[{"action_type": "bogus", "action_details": {}}])
        assert response.status_code == 400
        assert "unknown action type" in response.json()["detail"].lower()

    def test_addfile_step_rejected(self, client, project_id):
        response = _create_pipeline(client, project_id, steps=[{"action_type": "addFile", "action_details": {}}])
        assert response.status_code == 400
        assert "addfile" in response.json()["detail"].lower()

    def test_blank_name_rejected(self, client, project_id):
        _apply_transforms(client, project_id)
        response = _create_pipeline(client, project_id, name="   ")
        assert response.status_code == 422

    def test_empty_steps_rejected(self, client, project_id):
        response = _create_pipeline(client, project_id, steps=[])
        assert response.status_code == 422


class TestListAndDelete:
    def test_list_returns_own_pipelines(self, client, project_id):
        _apply_transforms(client, project_id)
        _create_pipeline(client, project_id)

        response = client.get("/pipelines")
        assert response.status_code == 200
        assert len(response.json()) == 1
        assert response.json()[0]["name"] == "Clean up"

    def test_delete_removes_pipeline_and_steps(self, client, db, project_id):
        _apply_transforms(client, project_id)
        pipeline_id = _create_pipeline(client, project_id).json()["id"]

        response = client.delete(f"/pipelines/{pipeline_id}")
        assert response.status_code == 200
        assert client.get("/pipelines").json() == []
        assert db.query(models.PipelineStep).count() == 0

    def test_unknown_pipeline_404(self, client):
        response = client.delete("/pipelines/00000000-0000-0000-0000-000000000000")
        assert response.status_code == 404


class TestCheckCompatibility:
    def test_compatible_project(self, client, project_id, target_project_id):
        _apply_transforms(client, project_id)
        pipeline_id = _create_pipeline(client, project_id).json()["id"]

        response = client.post(f"/pipelines/{pipeline_id}/check", json={"project_id": target_project_id})
        assert response.status_code == 200
        assert response.json()["compatible"] is True

    def test_incompatible_reports_failing_step(self, db, test_user):
        pipeline = models.Pipeline(name="p", owner_id=test_user.id)
        db.add(pipeline)
        db.flush()
        db.add(
            models.PipelineStep(
                pipeline_id=pipeline.id,
                step_order=0,
                action_type="filter",
                action_details={"parameters": {"column": "missing", "condition": ">", "value": "1"}},
            )
        )
        db.commit()
        db.refresh(pipeline)

        df = pd.DataFrame({"a": [1, 2]})
        result = check_steps_compatibility(df, pipeline_steps(pipeline))
        assert result.compatible is False
        assert result.failing_step == 0
        assert result.action_type == "filter"
        assert "missing" in result.reason


class TestCheckDraftSteps:
    def test_compatible_draft(self, client, project_id, target_project_id):
        _apply_transforms(client, project_id)
        steps = _steps_from_logs(client, project_id)
        response = client.post(
            "/pipelines/check-steps",
            json={"project_id": target_project_id, "steps": steps},
        )
        assert response.status_code == 200, response.text
        assert response.json()["compatible"] is True

    def test_incompatible_draft_reports_first_failing_step(self, client, target_project_id):
        trim = {"trim_whitespace_params": {"column": "name"}}
        bad_filter = {"parameters": {"column": "missing", "condition": ">", "value": "1"}}
        steps = [
            {"action_type": "trimWhitespace", "action_details": trim},
            {"action_type": "filter", "action_details": bad_filter},
        ]
        response = client.post(
            "/pipelines/check-steps",
            json={"project_id": target_project_id, "steps": steps},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["compatible"] is False
        assert body["failing_step"] == 1
        assert body["action_type"] == "filter"

    def test_add_file_draft_step_is_incompatible(self, client, target_project_id):
        steps = [
            {"action_type": "trimWhitespace", "action_details": {"trim_whitespace_params": {"column": "name"}}},
            {"action_type": "addFile", "action_details": {"add_file_params": {"file_name": "extra.csv"}}},
        ]
        response = client.post(
            "/pipelines/check-steps",
            json={"project_id": target_project_id, "steps": steps},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["compatible"] is False
        assert body["failing_step"] == 1
        assert body["action_type"] == "addFile"
        assert "addFile" in body["reason"]

    def test_pandas_native_failure_is_reported_not_a_500(self, client, target_project_id):
        """Transform functions pass user input straight to pandas, which raises its
        own error types — here AttributeError from the query parser. A step that
        cannot run is a step failure, not a server fault."""
        steps = [
            {"action_type": "advQueryFilter", "action_details": {"adv_query": {"query": "age >> 3"}}},
        ]
        response = client.post(
            "/pipelines/check-steps",
            json={"project_id": target_project_id, "steps": steps},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["compatible"] is False
        assert body["failing_step"] == 0
        assert body["action_type"] == "advQueryFilter"
        assert body["reason"]

    def test_unknown_action_type_draft_is_incompatible(self, client, target_project_id):
        """The draft check rejects what the save path rejects, rather than replaying it."""
        steps = [
            {"action_type": "trimWhitespace", "action_details": {"trim_whitespace_params": {"column": "name"}}},
            {"action_type": "notAnOperation", "action_details": {}},
        ]
        response = client.post(
            "/pipelines/check-steps",
            json={"project_id": target_project_id, "steps": steps},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["compatible"] is False
        assert body["failing_step"] == 1
        assert body["action_type"] == "notAnOperation"
        assert "Unknown action type" in body["reason"]


class TestApplyPipeline:
    def test_apply_transforms_target_and_logs_steps(self, client, project_id, target_project_id):
        _apply_transforms(client, project_id)
        pipeline_id = _create_pipeline(client, project_id).json()["id"]

        response = client.post(f"/pipelines/{pipeline_id}/apply", json={"project_id": target_project_id})
        assert response.status_code == 200, response.text

        body = response.json()
        assert body["operation_type"] == "pipeline"
        # sample_csv: ages 30, 25, 35, 30 → filter age > 26 keeps 3 rows, sorted by name.
        assert body["row_count"] == 3
        names = [row[body["columns"].index("name")] for row in body["rows"]]
        assert names == sorted(names)

        details = client.get(f"/projects/get/{target_project_id}").json()
        assert details["row_count"] == 3

        logs = client.get(f"/logs/{target_project_id}").json()
        assert sorted(log["action_type"] for log in logs) == ["filter", "sort"]

    def test_apply_restores_file_if_log_transformation_fails(
        self, client, db, project_id, target_project_id, monkeypatch
    ):
        """A logging failure must not leave the target transformed but unlogged."""
        _apply_transforms(client, project_id)
        pipeline_id = _create_pipeline(client, project_id).json()["id"]

        target = db.query(models.Project).filter(models.Project.project_id == uuid.UUID(target_project_id)).first()
        original_df = read_table_safe(target.file_path)

        from app.services import project_service

        def boom(*args, **kwargs):
            raise RuntimeError("db log failure")

        monkeypatch.setattr(project_service, "_add_log_rows", boom)

        with pytest.raises(RuntimeError, match="db log failure"):
            client.post(f"/pipelines/{pipeline_id}/apply", json={"project_id": target_project_id})

        assert read_table_safe(target.file_path).equals(original_df)

    def test_apply_failure_returns_400_with_step_context(self, db, test_user):
        pipeline = models.Pipeline(name="p", owner_id=test_user.id)
        db.add(pipeline)
        db.flush()
        db.add(
            models.PipelineStep(
                pipeline_id=pipeline.id,
                step_order=0,
                action_type="filter",
                action_details={"parameters": {"column": "missing", "condition": ">", "value": "1"}},
            )
        )
        db.commit()
        db.refresh(pipeline)

        df = pd.DataFrame({"a": [1, 2]})
        with pytest.raises(TransformationError, match=r"step 0 \(filter\)"):
            apply_pipeline(df, pipeline_steps(pipeline))


class TestAuthIsolation:
    def test_anonymous_cannot_list(self, anon_client):
        assert anon_client.get("/pipelines").status_code == 401

    def test_other_users_pipeline_hidden(self, client, db, project_id):
        other = models.User(email="other@test.com", password_hash="x")
        db.add(other)
        db.commit()
        db.refresh(other)

        pipeline = models.Pipeline(name="theirs", owner_id=other.id)
        db.add(pipeline)
        db.commit()
        db.refresh(pipeline)

        assert client.get("/pipelines").json() == []
        assert client.delete(f"/pipelines/{pipeline.id}").status_code == 404
        assert client.post(f"/pipelines/{pipeline.id}/check", json={"project_id": project_id}).status_code == 404
        assert client.post(f"/pipelines/{pipeline.id}/apply", json={"project_id": project_id}).status_code == 404


class TestCommitUndoableChange:
    """The shared write-and-log path used by the transform, apply and append paths."""

    def test_logs_every_entry_in_order_as_one_undo_step(self, db, project_id):
        project = db.query(models.Project).filter(models.Project.project_id == uuid.UUID(project_id)).first()
        df = read_table_safe(committed_working_path(project))

        commit_undoable_change(
            db,
            project,
            df.head(1),
            [("filter", {"operation_type": "filter"}), ("sort", {"operation_type": "sort"})],
        )

        logs = (
            db.query(models.ProjectChangeLog)
            .filter(models.ProjectChangeLog.project_id == project.project_id)
            .order_by(models.ProjectChangeLog.change_log_id)
            .all()
        )
        assert [log.action_type for log in logs] == ["filter", "sort"]
        step = db.query(models.UndoStep).filter(models.UndoStep.project_id == project.project_id).one()
        assert {log.undo_step_id for log in logs} == {step.id}
        assert [entry["action_type"] for entry in step.entries] == ["filter", "sort"]
        assert len(read_table_safe(committed_working_path(project))) == 1

    def test_restores_the_file_and_reraises_when_logging_fails(self, db, project_id, monkeypatch):
        """The file must never stay transformed with no log behind it."""
        project = db.query(models.Project).filter(models.Project.project_id == uuid.UUID(project_id)).first()
        original_bytes = Path(project.file_path).read_bytes()
        df = read_table_safe(committed_working_path(project))

        def boom(*args, **kwargs):
            raise RuntimeError("db log failure")

        monkeypatch.setattr(project_service, "_add_log_rows", boom)

        with pytest.raises(RuntimeError, match="db log failure"):
            commit_undoable_change(
                db,
                project,
                df.head(1),
                [("filter", {"operation_type": "filter"}), ("sort", {"operation_type": "sort"})],
            )

        assert Path(project.file_path).read_bytes() == original_bytes
        assert db.query(models.ProjectChangeLog).filter_by(project_id=project.project_id).count() == 0
        assert db.query(models.UndoStep).filter_by(project_id=project.project_id).count() == 0


class TestPipelineExport:
    """Tests for standalone pandas script export and portable JSON round-trip."""

    @staticmethod
    def _exec_script_fn(script: str):
        ns: dict = {}
        exec(compile(script, "<exported_pipeline>", "exec"), ns)  # noqa: S102
        return ns["run_pipeline"]

    def test_export_pandas_script_executes_standalone(self, client, project_id, tmp_path):
        import subprocess
        import sys

        from app.services.transformation_service import apply_logged_transformation

        steps = [
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "age", "condition": ">", "value": "25"}},
            },
            {
                "action_type": "fillEmpty",
                "action_details": {"fill_empty_params": {"index": 2, "strategy": "custom", "fill_value": "Unknown"}},
            },
            {
                "action_type": "standardizeCase",
                "action_details": {"standardize_case_params": {"column": "name", "case_type": "upper"}},
            },
            {"action_type": "sort", "action_details": {"sort_params": {"column": "age", "ascending": False}}},
        ]
        created = _create_pipeline(client, project_id, name='Export "Test" Pipeline', steps=steps)
        assert created.status_code == 200, created.text
        pipeline_id = created.json()["id"]

        resp = client.get(f"/pipelines/{pipeline_id}/export/script")
        assert resp.status_code == 200, resp.text
        assert "attachment;" in resp.headers.get("content-disposition", "")
        script = resp.text
        assert "import dataloom" not in script
        assert "from app" not in script

        in_csv = tmp_path / "in.csv"
        out_csv = tmp_path / "out.csv"
        script_path = tmp_path / "run_pipeline.py"
        in_csv.write_text("name,age,city\nalice,30,\nbob,20,Boston\ncharlie,35,Denver\n", encoding="utf-8")
        script_path.write_text(script, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, str(script_path), str(in_csv), str(out_csv)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stderr

        script_df = pd.read_csv(out_csv)
        app_df = pd.read_csv(in_csv)
        for s in steps:
            app_df = apply_logged_transformation(app_df, s["action_type"], s["action_details"])
        app_df = app_df.reset_index(drop=True)
        pd.testing.assert_frame_equal(script_df, app_df, check_dtype=False)

    def test_export_and_import_json_round_trip(self, client, project_id, target_project_id):
        steps = [
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "age", "condition": ">=", "value": "30"}},
            },
            {
                "action_type": "standardizeCase",
                "action_details": {"standardize_case_params": {"column": "name", "case_type": "lower"}},
            },
            {"action_type": "sort", "action_details": {"sort_params": {"column": "name", "ascending": True}}},
        ]
        created = _create_pipeline(client, project_id, name="Round Trip", steps=steps)
        assert created.status_code == 200
        pipeline_id = created.json()["id"]

        export_resp = client.get(f"/pipelines/{pipeline_id}/export/json")
        assert export_resp.status_code == 200
        exported = export_resp.json()
        assert exported["version"] == 1
        assert exported["name"] == "Round Trip"
        assert [s["action_type"] for s in exported["steps"]] == ["filter", "standardizeCase", "sort"]

        import_resp = client.post(
            "/pipelines/import",
            json={
                "name": exported["name"],
                "description": exported["description"],
                "steps": [
                    {"action_type": s["action_type"], "action_details": s["action_details"]} for s in exported["steps"]
                ],
            },
        )
        assert import_resp.status_code == 200, import_resp.text
        reimported = import_resp.json()
        assert reimported["id"] != pipeline_id
        assert reimported["name"] == "Round Trip"
        assert [s["action_type"] for s in reimported["steps"]] == ["filter", "standardizeCase", "sort"]
        assert reimported["steps"][0]["action_details"] == steps[0]["action_details"]

        apply_resp = client.post(f"/pipelines/{reimported['id']}/apply", json={"project_id": target_project_id})
        assert apply_resp.status_code == 200, apply_resp.text
        assert apply_resp.json()["row_count"] >= 1

    @pytest.mark.parametrize(
        "step",
        [
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "name", "condition": "=", "value": "BOB"}},
            },
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "name", "condition": "!=", "value": "BOB"}},
            },
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "name", "condition": "contains", "value": "LIC"}},
            },
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "active", "condition": "=", "value": "yes"}},
            },
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "name", "condition": ">", "value": "bob"}},
            },
            {
                "action_type": "fillEmpty",
                "action_details": {"fill_empty_params": {"index": 2, "strategy": "custom", "fill_value": "Unknown"}},
            },
            {
                "action_type": "fillEmpty",
                "action_details": {"fill_empty_params": {"index": None, "strategy": "custom", "fill_value": "0"}},
            },
            {"action_type": "fillEmpty", "action_details": {"fill_empty_params": {"index": 1, "strategy": "mean"}}},
            {"action_type": "fillEmpty", "action_details": {"fill_empty_params": {"index": 1, "strategy": "median"}}},
            {"action_type": "fillEmpty", "action_details": {"fill_empty_params": {"index": 2, "strategy": "ffill"}}},
            {
                "action_type": "standardizeCase",
                "action_details": {"standardize_case_params": {"column": "name", "case_type": "sentence"}},
            },
            {
                "action_type": "standardizeCase",
                "action_details": {"standardize_case_params": {"column": "name", "case_type": "title"}},
            },
            {
                "action_type": "castDataType",
                "action_details": {"cast_data_type_params": {"column": "flag_str", "target_type": "boolean"}},
            },
            {
                "action_type": "castDataType",
                "action_details": {"cast_data_type_params": {"column": "age", "target_type": "float"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "age", "method": "standard"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "age", "method": "minmax"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "const", "method": "minmax"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "const", "method": "standard"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "const", "method": "robust"}},
            },
            {
                "action_type": "scaleNumeric",
                "action_details": {"scale_numeric_params": {"column": "const", "method": "maxabs"}},
            },
            {
                "action_type": "clipNumeric",
                "action_details": {"clip_numeric_params": {"column": "age", "lower": 22.0, "upper": 32.0}},
            },
            {
                "action_type": "mathTransform",
                "action_details": {"math_transform_params": {"column": "age", "func": "log1p"}},
            },
            {
                "action_type": "mathTransform",
                "action_details": {"math_transform_params": {"column": "age", "func": "abs"}},
            },
            {
                "action_type": "dropDuplicate",
                "action_details": {"drop_duplicate": {"columns": "name", "keep": "first"}},
            },
            {
                "action_type": "stringReplace",
                "action_details": {
                    "string_replace_params": {"column": "name", "find_value": "o", "replace_value": "O"}
                },
            },
            {
                "action_type": "sort",
                "action_details": {
                    "sort_params": {
                        "criteria": [
                            {"column": "age", "ascending": False},
                            {"column": "name", "ascending": True},
                        ]
                    }
                },
            },
        ],
    )
    def test_export_script_matches_in_app_transform(self, client, project_id, step):
        from app.services.transformation_service import apply_logged_transformation

        created = _create_pipeline(client, project_id, name=r"C:\users\parity\test", steps=[step])
        assert created.status_code == 200, created.text
        resp = client.get(f"/pipelines/{created.json()['id']}/export/script")
        assert resp.status_code == 200, resp.text

        in_df = pd.DataFrame(
            {
                "name": [" alice. next", "bob", "o'neil 3rd", None, "Bob"],
                "age": [30.0, 20.0, 35.0, float("nan"), 20.0],
                "city": ["NY", None, "LA", "SF", None],
                "const": [5.0, 5.0, float("nan"), 5.0, 5.0],
                "active": [True, False, True, False, True],
                "flag_str": ["yes", "no", "true", "", "FALSE"],
            }
        )
        run_pipeline = self._exec_script_fn(resp.text)
        script_df = run_pipeline(in_df).reset_index(drop=True)
        app_df = apply_logged_transformation(in_df, step["action_type"], step["action_details"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(script_df, app_df, check_dtype=False)

    @pytest.mark.parametrize(
        ("step", "bad_df"),
        [
            (
                {
                    "action_type": "castDataType",
                    "action_details": {"cast_data_type_params": {"column": "txt", "target_type": "integer"}},
                },
                pd.DataFrame({"txt": ["abc", "12"]}),
            ),
            (
                {
                    "action_type": "castDataType",
                    "action_details": {"cast_data_type_params": {"column": "txt", "target_type": "float"}},
                },
                pd.DataFrame({"txt": ["abc", "1.5"]}),
            ),
            (
                {
                    "action_type": "castDataType",
                    "action_details": {"cast_data_type_params": {"column": "txt", "target_type": "datetime"}},
                },
                pd.DataFrame({"txt": ["not-a-date", "2024-01-01"]}),
            ),
            (
                {
                    "action_type": "castDataType",
                    "action_details": {"cast_data_type_params": {"column": "txt", "target_type": "boolean"}},
                },
                pd.DataFrame({"txt": ["maybe", "yes"]}),
            ),
            (
                {
                    "action_type": "scaleNumeric",
                    "action_details": {"scale_numeric_params": {"column": "txt", "method": "standard"}},
                },
                pd.DataFrame({"txt": ["abc", "def"]}),
            ),
            (
                {
                    "action_type": "mathTransform",
                    "action_details": {"math_transform_params": {"column": "num", "func": "log"}},
                },
                pd.DataFrame({"num": [0.0, 2.0]}),
            ),
            (
                {
                    "action_type": "mathTransform",
                    "action_details": {"math_transform_params": {"column": "num", "func": "sqrt"}},
                },
                pd.DataFrame({"num": [-1.0, 4.0]}),
            ),
            (
                {"action_type": "fillEmpty", "action_details": {"fill_empty_params": {"index": 0, "strategy": "mean"}}},
                pd.DataFrame({"txt": ["a", None]}),
            ),
            (
                {
                    "action_type": "filter",
                    "action_details": {"parameters": {"column": "active", "condition": "=", "value": "maybe"}},
                },
                pd.DataFrame({"active": [True, False]}),
            ),
        ],
    )
    def test_export_script_runtime_guards_raise_like_app(self, client, project_id, step, bad_df):
        from app.services.transformation_service import TransformationError, apply_logged_transformation

        created = _create_pipeline(client, project_id, name="Guard Parity", steps=[step])
        assert created.status_code == 200, created.text
        resp = client.get(f"/pipelines/{created.json()['id']}/export/script")
        assert resp.status_code == 200, resp.text

        with pytest.raises(TransformationError):
            apply_logged_transformation(bad_df, step["action_type"], step["action_details"])

        run_pipeline = self._exec_script_fn(resp.text)
        with pytest.raises(ValueError):
            run_pipeline(bad_df)

    @pytest.mark.parametrize(
        "action_details",
        [
            {"del_col_params": {"index": 1}},
            {"col_params": {"index": 1}},
        ],
    )
    def test_export_script_del_col_registry_and_legacy_parity(self, client, project_id, tmp_path, action_details):
        import subprocess
        import sys

        from app.services.transformation_service import apply_logged_transformation

        step = {"action_type": "delCol", "action_details": action_details}
        created = _create_pipeline(client, project_id, name="DelCol Parity", steps=[step])
        assert created.status_code == 200, created.text

        resp = client.get(f"/pipelines/{created.json()['id']}/export/script")
        assert resp.status_code == 200, resp.text

        in_df = pd.DataFrame({"name": ["alice", "bob"], "age": [30, 20], "city": ["NY", "LA"]})
        in_csv = tmp_path / "in.csv"
        out_csv = tmp_path / "out.csv"
        script_path = tmp_path / "del_col.py"
        in_df.to_csv(in_csv, index=False)
        script_path.write_text(resp.text, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, str(script_path), str(in_csv), str(out_csv)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stderr

        script_df = pd.read_csv(out_csv)
        app_df = apply_logged_transformation(in_df, "delCol", action_details)
        assert list(script_df.columns) == list(app_df.columns) == ["name", "city"]

    @pytest.mark.parametrize(
        ("step", "expected_msg"),
        [
            (
                {"action_type": "melt", "action_details": {"melt_params": {"id_vars": ["name"]}}},
                "Unsupported operation",
            ),
            (
                {
                    "action_type": "mathTransform",
                    "action_details": {"math_transform_params": {"column": "age", "func": "system('id')"}},
                },
                "Unsupported math function",
            ),
            (
                {
                    "action_type": "scaleNumeric",
                    "action_details": {"scale_numeric_params": {"column": "age", "method": "zscore"}},
                },
                "Unsupported scaling method",
            ),
            (
                {
                    "action_type": "filter",
                    "action_details": {"parameters": {"column": "name", "condition": "starts_with", "value": "a"}},
                },
                "Unsupported filter condition",
            ),
            (
                {"action_type": "sort", "action_details": {"sort_params": {"criteria": [{}]}}},
                "missing a valid 'column'",
            ),
            (
                {
                    "action_type": "scaleNumeric",
                    "action_details": {
                        "scale_numeric_params": {"column": "age", "method": "minmax", "target_min": None}
                    },
                },
                "finite number",
            ),
            ({"action_type": "sample", "action_details": {"sample_params": {"sample_size": None}}}, "positive integer"),
            (
                {
                    "action_type": "fillEmpty",
                    "action_details": {"fill_empty_params": {"index": 0, "strategy": "custom"}},
                },
                "non-empty 'fill_value'",
            ),
        ],
    )
    def test_export_script_rejects_unsupported_and_malformed_steps(self, client, step, expected_msg):
        imported = client.post("/pipelines/import", json={"name": "Bad Step", "steps": [step]})
        assert imported.status_code == 200, imported.text
        resp = client.get(f"/pipelines/{imported.json()['id']}/export/script")
        assert resp.status_code == 400, resp.text
        assert expected_msg in resp.json()["detail"]

    def test_import_rejects_non_reusable_step(self, client):
        resp = client.post(
            "/pipelines/import",
            json={
                "name": "Bad Import",
                "steps": [{"action_type": "addFile", "action_details": {"file_path": "/tmp/other.csv"}}],
            },
        )
        assert resp.status_code == 400
        assert "cannot be included in a pipeline" in resp.json()["detail"]

    def test_export_unknown_pipeline_returns_404(self, client):
        unknown_id = str(uuid.uuid4())
        assert client.get(f"/pipelines/{unknown_id}/export/script").status_code == 404
        assert client.get(f"/pipelines/{unknown_id}/export/json").status_code == 404
