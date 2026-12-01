"""Tests for per-step pipeline preview endpoint (POST /pipelines/preview-step)."""

import io
import uuid


def _upload_csv(client, csv_text: str, name: str = "Preview Test") -> str:
    resp = client.post(
        "/projects/upload",
        files={"file": ("data.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
        data={"projectName": name, "projectDescription": "Step preview fixture"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["project_id"]


class TestPipelineStepPreview:
    """Verify non-mutating paginated per-step preview for draft pipelines."""

    def test_preview_first_n_steps_and_pagination(self, client):
        project_id = _upload_csv(
            client,
            "name,age\nalice,30\nbob,20\ncharlie,35\ndiana,28\neve,40\n",
        )
        steps = [
            {
                "action_type": "filter",
                "action_details": {"parameters": {"column": "age", "condition": ">=", "value": "28"}},
            },
            {"action_type": "sort", "action_details": {"sort_params": {"column": "age", "ascending": False}}},
            {
                "action_type": "standardizeCase",
                "action_details": {"standardize_case_params": {"column": "name", "case_type": "upper"}},
            },
        ]

        # Step 0 only: filtered (4 rows) in original order
        r0 = client.post("/pipelines/preview-step", json={"project_id": project_id, "steps": steps, "step_index": 0})
        assert r0.status_code == 200, r0.text
        d0 = r0.json()
        assert d0["total_rows"] == 4
        assert [row[0] for row in d0["rows"]] == ["alice", "charlie", "diana", "eve"]

        # Step 1: filtered + sorted descending by age, paginated page_size=2, page=2
        r1 = client.post(
            "/pipelines/preview-step",
            params={"page": 2, "page_size": 2},
            json={"project_id": project_id, "steps": steps, "step_index": 1},
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["total_rows"] == 4
        assert d1["total_pages"] == 2
        assert d1["page"] == 2
        assert [row[0] for row in d1["rows"]] == ["alice", "diana"]

        # Step 2: uppercased names
        r2 = client.post("/pipelines/preview-step", json={"project_id": project_id, "steps": steps, "step_index": 2})
        assert r2.status_code == 200
        assert [row[0] for row in r2.json()["rows"]] == ["EVE", "CHARLIE", "ALICE", "DIANA"]

        # Underlying project remains untouched
        proj = client.get(f"/projects/get/{project_id}").json()
        assert proj["total_rows"] == 5
        assert [row[0] for row in proj["rows"]] == ["alice", "bob", "charlie", "diana", "eve"]

    def test_preview_out_of_range_step_index_returns_400(self, client):
        project_id = _upload_csv(client, "name,age\nalice,30\n")
        steps = [{"action_type": "sort", "action_details": {"sort_params": {"column": "age", "ascending": True}}}]
        resp = client.post("/pipelines/preview-step", json={"project_id": project_id, "steps": steps, "step_index": 3})
        assert resp.status_code == 400
        assert "out of range" in resp.json()["detail"]

    def test_preview_failing_step_returns_400(self, client):
        project_id = _upload_csv(client, "name,age\nalice,30\n")
        steps = [
            {"action_type": "sort", "action_details": {"sort_params": {"column": "missing_col", "ascending": True}}}
        ]
        resp = client.post("/pipelines/preview-step", json={"project_id": project_id, "steps": steps, "step_index": 0})
        assert resp.status_code == 400
        assert "failed" in resp.json()["detail"].lower()

    def test_preview_unknown_project_returns_404(self, client):
        resp = client.post(
            "/pipelines/preview-step",
            json={
                "project_id": str(uuid.uuid4()),
                "steps": [{"action_type": "sort", "action_details": {"sort_params": {"column": "a"}}}],
                "step_index": 0,
            },
        )
        assert resp.status_code == 404
