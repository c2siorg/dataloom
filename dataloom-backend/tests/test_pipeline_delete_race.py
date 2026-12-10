import uuid

import pytest

from app import models
from app.jobs.registry import _run_pipeline
from app.jobs.runner import JobFailed


class _DummyCtx:
    def set_total(self, _total: int) -> None:
        pass

    def stage(self, _msg: str) -> None:
        pass

    def replay_hook(self, _idx: int, _total: int, _label: str) -> None:
        pass


def test_run_pipeline_deleted_during_commit_raises_job_failed(db, test_user):
    """If a pipeline is deleted while _run_pipeline waits on project_write_lock, raise JobFailed cleanly."""
    pid = uuid.uuid4()
    project = models.Project(
        project_id=pid,
        name="Race Project",
        file_path="nonexistent.csv",
        owner_id=test_user.id,
    )
    pipeline = models.Pipeline(
        name="Race Pipeline",
        owner_id=test_user.id,
    )
    db.add(project)
    db.add(pipeline)
    db.commit()
    db.refresh(pipeline)

    class _FakeJob:
        id = "job-1"
        project_id = pid
        user_id = test_user.id
        params = {"pipeline_id": pipeline.id}

    # Simulate another request deleting the pipeline right after session.commit()
    orig_commit = db.commit

    def delete_on_commit():
        orig_commit()
        p = db.get(models.Pipeline, pipeline.id)
        if p is not None:
            db.delete(p)
            orig_commit()

    db.commit = delete_on_commit  # type: ignore[method-assign]

    with pytest.raises(JobFailed, match="deleted before the Run started"):
        _run_pipeline(_DummyCtx(), db, _FakeJob())  # type: ignore[arg-type]
