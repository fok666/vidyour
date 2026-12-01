"""Tests for the local render download guard and its endpoint.

Collaborator contracts pinned here (owned by this module, no shared conftest):
- Job manager fake: ``get(job_id)`` returns an ``app.models.Job`` or ``None``.
- App settings stub: ``SimpleNamespace(data_dir=...)``; the route reads only ``data_dir``.
- Data directory: an isolated ``tmp_path`` tree with render files and symlinks;
  real path resolution is the behaviour under test.
- Router: ``create_renders_router(job_manager=..., app_settings=...)`` mounted under
  ``/api`` on a FastAPI app and driven through ``TestClient``.
"""

import logging
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.renders import _render_file, create_renders_router
from app.models import Job


def _job(job_id: str, status: str = "completed", storage_backend: str | None = "local"):
    result = {} if storage_backend is None else {"storage_backend": storage_backend}
    return Job(
        id=job_id,
        project_id="project-1",
        kind="render",
        status=status,
        progress=100 if status == "completed" else 0,
        message="",
        result=result,
        error=None,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


class FakeJobManager:
    def __init__(self, jobs=None, default=None):
        self.jobs = {job.id: job for job in (jobs or [])}
        self.default = default

    def get(self, job_id):
        if self.default is not None:
            return self.default
        return self.jobs.get(job_id)


def _client(tmp_path: Path, job_manager) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_renders_router(
            job_manager=job_manager,
            app_settings=SimpleNamespace(data_dir=tmp_path / "data"),
        ),
        prefix="/api",
    )
    return TestClient(app)


class _SubmitCapturingJobManager:
    def __init__(self, tmp_root: Path):
        self.worker = None
        self._tmp_root = tmp_root

    def tmp_dir(self, job_id):
        return str(self._tmp_root / "jobs" / job_id)

    def submit(self, project_id, kind, worker):
        self.worker = worker
        return _job("job-1", status="running")


class _FailingRenderCompiler:
    SECRET = "ffmpeg failed /secret/path SECRET_DETAIL"

    def build_render_plan(self, project, composition, assets, output_path):
        return SimpleNamespace(total_duration_sec=1.0)

    def execute_render_plan(self, plan, progress):
        raise RuntimeError(self.SECRET)


class _Repository:
    def get_project(self, project_id):
        return SimpleNamespace(id=project_id, name="Project")

    def get_composition(self, project_id):
        return SimpleNamespace(video_clips=[], audio_clips=[])

    def list_media_assets(self, project_id):
        return []


def _write(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# --- _render_file ---------------------------------------------------------


def test_render_file_returns_resolved_path_for_regular_render(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")

    result = _render_file(tmp_path / "data", "job-1")

    assert result == Path(os.path.realpath(tmp_path / "data" / "renders" / "job-1.mp4"))


def test_render_file_rejects_symlink_escaping_data_dir(tmp_path):
    _write(tmp_path / "outside" / "secret.mp4", b"TOPSECRET")
    renders = tmp_path / "data" / "renders"
    renders.mkdir(parents=True)
    os.symlink(tmp_path / "outside" / "secret.mp4", renders / "job-2.mp4")

    assert _render_file(tmp_path / "data", "job-2") is None


def test_render_file_returns_none_when_file_is_missing(tmp_path):
    (tmp_path / "data" / "renders").mkdir(parents=True)

    assert _render_file(tmp_path / "data", "job-3") is None


def test_render_worker_failure_is_generic_but_logged_with_cause(tmp_path, caplog):
    # R1: the public job error stays generic, while the original cause must be
    # logged server-side at ERROR level so operators can diagnose the failure.
    job_manager = _SubmitCapturingJobManager(tmp_path)
    app_settings = SimpleNamespace(data_dir=tmp_path / "data")
    (tmp_path / "data").mkdir()
    app = FastAPI()
    app.include_router(
        create_renders_router(
            repository=_Repository(),
            job_manager=job_manager,
            render_compiler=_FailingRenderCompiler(),
            storage_provider=SimpleNamespace(),
            app_settings=app_settings,
        ),
        prefix="/api",
    )
    client = TestClient(app)

    response = client.post("/api/projects/project-1/render")
    assert response.status_code == 200
    assert job_manager.worker is not None

    with caplog.at_level(logging.ERROR, logger="app.api.renders"):
        with pytest.raises(RuntimeError) as raised:
            job_manager.worker(lambda *args, **kwargs: None, job_id="job-1")

    assert str(raised.value) == "Render failed"
    assert type(raised.value) is RuntimeError

    error_records = [
        record
        for record in caplog.records
        if record.name.startswith("app") and record.levelno >= logging.ERROR
    ]
    logged = []
    for record in error_records:
        logged.append(record.getMessage())
        if record.exc_info:
            logged.append(logging.Formatter().formatException(record.exc_info))
    assert any(_FailingRenderCompiler.SECRET in text for text in logged), (
        "original cause was not logged at ERROR level"
    )


# --- download endpoint ----------------------------------------------------


@pytest.mark.parametrize("job_id", ["%2E%2E", "job.1", "job%20one", "x" * 129])
def test_download_rejects_invalid_job_ids(tmp_path, job_id):
    # Each id is rejected only by _JOB_ID. A render file named after the decoded
    # id exists, so removing the check would make the handler serve it (200).
    decoded = unquote(job_id)
    _write(tmp_path / "data" / "renders" / f"{decoded}.mp4", b"INVALIDID")
    client = _client(tmp_path, FakeJobManager(default=_job("any")))

    response = client.get(f"/api/renders/{job_id}/download")

    assert response.status_code == 404
    assert response.json() == {"detail": "Render not found"}
    assert b"INVALIDID" not in response.content


@pytest.mark.parametrize("job_id", ["a%2Fb", "..%2Fx"])
def test_download_rejects_slash_job_ids(tmp_path, job_id):
    # Slash ids are either rejected by routing (path segment mismatch) or by
    # _JOB_ID; both must yield 404 and never the file behind the decoded path.
    decoded = unquote(job_id)
    _write(tmp_path / "data" / "renders" / f"{decoded}.mp4", b"INVALIDID")
    client = _client(tmp_path, FakeJobManager(default=_job("any")))

    response = client.get(f"/api/renders/{job_id}/download")

    assert response.status_code == 404
    assert b"INVALIDID" not in response.content


def test_download_completed_job_without_render_file_is_not_found(tmp_path):
    (tmp_path / "data" / "renders").mkdir(parents=True)
    client = _client(tmp_path, FakeJobManager([_job("job-1")]))

    response = client.get("/api/renders/job-1/download")

    assert response.status_code == 404
    assert response.json() == {"detail": "Render not found"}


def test_download_does_not_serve_symlink_escaping_data_dir(tmp_path):
    _write(tmp_path / "outside" / "secret.mp4", b"TOPSECRET")
    renders = tmp_path / "data" / "renders"
    renders.mkdir(parents=True)
    os.symlink(tmp_path / "outside" / "secret.mp4", renders / "job-2.mp4")
    client = _client(tmp_path, FakeJobManager([_job("job-2")]))

    response = client.get("/api/renders/job-2/download")

    assert response.status_code == 404
    assert response.json() == {"detail": "Render not found"}
    assert b"TOPSECRET" not in response.content


def test_download_unknown_job_is_not_found(tmp_path):
    client = _client(tmp_path, FakeJobManager([]))

    response = client.get("/api/renders/job-9/download")

    assert response.status_code == 404
    assert response.json() == {"detail": "Render not found"}


def test_download_incomplete_job_is_not_found(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")
    client = _client(tmp_path, FakeJobManager([_job("job-1", status="running")]))

    response = client.get("/api/renders/job-1/download")

    assert response.status_code == 404
    assert response.json() == {"detail": "Render not found"}


def test_download_serves_whole_file_without_range(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")
    client = _client(tmp_path, FakeJobManager([_job("job-1")]))

    response = client.get("/api/renders/job-1/download")

    assert response.status_code == 200
    assert response.content == b"0123456789"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-type"] == "video/mp4"


def test_download_serves_partial_content_for_range(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")
    client = _client(tmp_path, FakeJobManager([_job("job-1")]))

    response = client.get(
        "/api/renders/job-1/download", headers={"Range": "bytes=2-5"}
    )

    assert response.status_code == 206
    assert response.content == b"2345"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert response.headers["content-length"] == "4"


def test_download_unsatisfiable_range_returns_416(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")
    client = _client(tmp_path, FakeJobManager([_job("job-1")]))

    response = client.get("/api/renders/job-1/download", headers={"Range": "bytes=10-"})

    assert response.status_code == 416
    assert response.content == b""
    assert response.headers["content-range"] == "bytes */10"


def test_download_with_download_flag_sets_attachment_disposition(tmp_path):
    _write(tmp_path / "data" / "renders" / "job-1.mp4", b"0123456789")
    client = _client(tmp_path, FakeJobManager([_job("job-1")]))

    response = client.get("/api/renders/job-1/download?download=1")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == (
        'attachment; filename="job-1.mp4"'
    )
