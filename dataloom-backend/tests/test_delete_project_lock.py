from contextlib import contextmanager
from unittest.mock import patch

from fastapi.testclient import TestClient


def test_delete_project_acquires_project_write_lock(client: TestClient):
    """DELETE /projects/{project_id} must acquire project_write_lock(project_id)."""
    upload = client.post(
        "/projects/upload",
        data={"projectName": "Lock Test", "projectDescription": "test"},
        files={"file": ("data.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert upload.status_code == 200
    project_id = upload.json()["project_id"]

    acquired: list[str] = []

    @contextmanager
    def spy_write_lock(pid: str):
        acquired.append(pid)
        yield

    with patch("app.api.endpoints.projects.project_write_lock", side_effect=spy_write_lock):
        res = client.delete(f"/projects/{project_id}")

    assert res.status_code == 200
    assert [str(pid) for pid in acquired] == [project_id]
