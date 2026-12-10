"""Kill a real writer on either side of the working-copy database commit."""

import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, create_engine, select

from app import models
from app.api.dependencies import read_project_df
from app.api.endpoints.projects import export_project
from app.config import get_settings
from app.services.project_service import commit_undoable_change
from app.utils.project_locks import project_write_lock

WRITER = """
import os
import signal
import sys
import uuid

import pandas as pd
from sqlmodel import Session

from app import models
from app.database import engine
from app.services.project_service import commit_undoable_change
from app.utils.project_locks import project_write_lock

project_id = uuid.UUID(sys.argv[1])
boundary = sys.argv[2]
with Session(engine) as db, project_write_lock(project_id):
    project = db.get(models.Project, project_id)
    commit = db.commit

    def interrupt():
        if boundary == "after":
            commit()
        os.kill(os.getpid(), signal.SIGKILL)

    db.commit = interrupt
    commit_undoable_change(db, project, pd.DataFrame({"value": [2]}), [("sort", {})])
"""


@pytest.fixture(params=["sqlite", "postgres"])
def crash_database(request, tmp_path):
    if request.param == "sqlite":
        url = make_url(f"sqlite:///{tmp_path / 'crash.db'}")
        engine = create_engine(url)
        try:
            SQLModel.metadata.create_all(engine)
            yield engine, url
        finally:
            engine.dispose()
        return

    postgres_url = os.getenv("DATALOOM_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("Set DATALOOM_TEST_POSTGRES_URL to run process interruption checks against PostgreSQL")
    admin = create_engine(postgres_url)
    schema = f"test_working_copy_{uuid.uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    url = make_url(postgres_url).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(url)
    try:
        SQLModel.metadata.create_all(engine)
        yield engine, url
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.mark.skipif(os.name != "posix", reason="requires SIGKILL")
@pytest.mark.parametrize("boundary", ["before", "after"])
def test_interrupted_write_keeps_working_copy_and_history_together(crash_database, tmp_path, boundary, monkeypatch):
    engine, url = crash_database
    legacy_path = tmp_path / "data_copy.csv"
    legacy_path.write_text("value\n1\n", encoding="utf-8")
    project_id = uuid.uuid4()
    with Session(engine) as db:
        user = models.User(email="crash-test@example.com", password_hash="unused")
        db.add(user)
        db.flush()
        db.add(models.Project(project_id=project_id, owner_id=user.id, name="Crash test", file_path=str(legacy_path)))
        db.commit()

    process = subprocess.run(
        [sys.executable, "-c", WRITER, str(project_id), boundary],
        env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False), "UPLOAD_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert process.returncode == -signal.SIGKILL, process.stderr
    assert legacy_path.read_text(encoding="utf-8") == "value\n1\n"
    version_dir = tmp_path / "working-versions" / str(project_id)
    (interrupted_version,) = list(version_dir.glob("*.csv"))

    published = boundary == "after"
    expected = 2 if published else 1
    with Session(engine) as restarted:
        project = restarted.get(models.Project, project_id)
        assert (project.working_copy_path is not None) is published
        assert read_project_df(project)["value"].tolist() == [expected]
        logs = restarted.exec(select(models.ProjectChangeLog)).all()
        undo_steps = restarted.exec(select(models.UndoStep)).all()
        assert len(logs) == len(undo_steps) == int(published)
        if published:
            assert logs[0].undo_step_id == undo_steps[0].id
            assert Path(undo_steps[0].before_path).read_bytes() == legacy_path.read_bytes()

        response = export_project(fmt=None, delimiter=None, include_header=True, encoding=None, project=project)
        exported_path = Path(response.path)
        try:
            assert exported_path.read_text(encoding="utf-8") == f"value\n{expected}\n"
        finally:
            exported_path.unlink()

        monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path))
        with project_write_lock(project_id):
            commit_undoable_change(restarted, project, pd.DataFrame({"value": [3]}), [("sort", {})])
            assert read_project_df(project)["value"].tolist() == [3]
        assert not interrupted_version.exists()
        assert list(version_dir.glob("*.csv")) == [Path(project.working_copy_path)]
