"""Unit tests for the in-process JobManager (fake job repository, mocked cleanup)."""

import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.jobs import JobManager
from app.models import Job

FIXED_NOW = "2026-11-22T12:00:00+00:00"
DATA_DIR = Path("/fake/data")
JOB_TMP_DIR = DATA_DIR / "tmp" / "job-1"


# ---------------------------------------------------------------------------
# In-memory fake job repository (owned by this module)
# ---------------------------------------------------------------------------


class FakeJobRepository:
    """Implements the job subset of app.db.Database in memory."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.history: list[dict[str, Any]] = []

    def create_job(self, job: Job) -> Job:
        self.jobs[job.id] = job
        self.history.append(job.model_dump())
        return job

    def get_job(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def list_jobs(self, project_id: str) -> list[Job]:
        return [j for j in self.jobs.values() if j.project_id == project_id]

    def update_job(self, job_id: str, **fields: Any) -> Job | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        updated = job.model_copy(update=fields)
        self.jobs[job_id] = updated
        self.history.append(updated.model_dump())
        return updated


@pytest.fixture
def repo() -> FakeJobRepository:
    return FakeJobRepository()


@pytest.fixture
def cleanup() -> MagicMock:
    return MagicMock(name="file_cleanup")


@pytest.fixture
def manager(repo: FakeJobRepository, cleanup: MagicMock):
    mgr = JobManager(
        max_workers=1,
        data_dir=DATA_DIR,
        executor=ThreadPoolExecutor(max_workers=1),
        repository=repo,  # type: ignore[arg-type]
        file_cleanup=cleanup,
        clock=lambda: FIXED_NOW,
        id_generator=lambda: "job-1",
    )
    yield mgr
    mgr.executor.shutdown(wait=True)  # type: ignore[union-attr]


def _run(manager: JobManager, worker) -> None:
    manager.submit("proj-1", "slice", worker)
    manager.wait("job-1", timeout=5)
    manager.executor.shutdown(wait=True)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Behavior 1: progress + successful completion
# ---------------------------------------------------------------------------


def test_successful_job_records_progress_and_completed_result(manager, repo):
    # GIVEN a JobManager with fake repo, stubbed id 'job-1' and fixed clock
    def worker(progress_cb):
        progress_cb(50, "Slicing")
        return {"parts_count": 3}

    # WHEN the worker is submitted and awaited
    _run(manager, worker)

    # THEN intermediate progress and final completion are recorded
    intermediate = [
        (h["progress"], h["message"]) for h in repo.history if h["id"] == "job-1"
    ]
    assert (50, "Slicing") in intermediate
    final = repo.jobs.get("job-1")
    assert final is not None, "job-1 was never recorded in the repository"
    assert final.status == "completed"
    assert final.progress == 100
    assert final.result == {"parts_count": 3}
    assert final.error is None
    assert final.project_id == "proj-1"
    assert final.kind == "slice"


# ---------------------------------------------------------------------------
# Behavior 2: CalledProcessError never leaks stderr into job.error + cleanup
# ---------------------------------------------------------------------------

STDERR_LINES = [f"line{i}" for i in range(1, 30)] + [
    "/srv/data/tmp/job-1/render.mp4: Invalid data"
]
STDERR_TEXT = "\n".join(STDERR_LINES)

CALLED_PROCESS_ERROR_STDERR = [
    pytest.param(STDERR_TEXT, id="stderr-str"),
    pytest.param(STDERR_TEXT.encode(), id="stderr-bytes"),
    pytest.param(b"", id="stderr-empty"),
]


@pytest.mark.parametrize("stderr", CALLED_PROCESS_ERROR_STDERR)
def test_called_process_error_records_generic_job_error_and_cleans_tmp(
    manager, repo, cleanup, stderr
):
    # GIVEN a worker raising CalledProcessError whose stderr holds paths and tool output
    def worker(progress_cb):
        raise subprocess.CalledProcessError(
            1, ["ffmpeg", "-i", "/srv/data/assets/a.mp4"], stderr=stderr
        )

    # WHEN it is submitted and awaited
    _run(manager, worker)

    # THEN the job failed with the fixed generic message and tmp cleanup still ran
    final = repo.jobs.get("job-1")
    assert final is not None, "job-1 was never recorded in the repository"
    assert final.status == "failed"
    assert final.error == "Job failed"
    cleanup.assert_any_call(JOB_TMP_DIR)


# ---------------------------------------------------------------------------
# Behavior 3: other exceptions never leak their text into job.error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(RuntimeError("Gemini rate limit exceeded (429)"), id="rate-limit"),
        pytest.param(FileNotFoundError("/srv/data/assets/a.mp4"), id="file-not-found"),
        pytest.param(RuntimeError("Render failed: /srv/data/tmp"), id="prefixed-render-failed"),
    ],
)
def test_other_exception_records_generic_job_error(manager, repo, cleanup, error):
    # GIVEN a worker raising an exception whose text is not an allow-listed message
    def worker(progress_cb):
        raise error

    # WHEN it is submitted and awaited
    _run(manager, worker)

    # THEN the job failed with the fixed generic message and tmp cleanup still ran
    final = repo.jobs.get("job-1")
    assert final is not None, "job-1 was never recorded in the repository"
    assert final.status == "failed"
    assert final.error == "Job failed"
    cleanup.assert_any_call(JOB_TMP_DIR)


# ---------------------------------------------------------------------------
# Behavior 4 (neutral): allow-listed public messages are recorded unchanged
# ---------------------------------------------------------------------------

PUBLIC_MESSAGES = [
    "Render failed",
    "Google Photos import failed",
    "Project not found",
    "Media analysis did not return a result",
]


@pytest.mark.parametrize("exc_type", [RuntimeError, ValueError])
@pytest.mark.parametrize("message", PUBLIC_MESSAGES)
def test_allow_listed_public_message_is_recorded_as_is(manager, repo, exc_type, message):
    # GIVEN a worker raising an allow-listed message
    def worker(progress_cb):
        raise exc_type(message)

    # WHEN it is submitted and awaited
    _run(manager, worker)

    # THEN the job failed with exactly that public message
    final = repo.jobs.get("job-1")
    assert final is not None, "job-1 was never recorded in the repository"
    assert final.status == "failed"
    assert final.error == message


# ---------------------------------------------------------------------------
# Behavior 5: failures are logged server-side with traceback and job id
# ---------------------------------------------------------------------------


def test_called_process_error_is_logged_server_side_with_traceback(manager, caplog):
    # GIVEN a worker raising CalledProcessError with 30 stderr lines
    stderr = "\n".join(f"line{i}" for i in range(1, 31))
    error = subprocess.CalledProcessError(1, ["ffmpeg"], stderr=stderr)

    def worker(progress_cb):
        raise error

    # WHEN it is submitted and awaited
    with caplog.at_level(logging.ERROR, logger="app.jobs"):
        _run(manager, worker)

    # THEN an ERROR record from app.jobs names the job and carries the stderr tail and traceback
    records = [
        r for r in caplog.records if r.name == "app.jobs" and r.levelno == logging.ERROR
    ]
    assert records, "no ERROR record was logged on logger 'app.jobs'"
    message = records[0].getMessage()
    assert "job-1" in message
    assert "line30" in message
    assert records[0].exc_info is not None
    assert records[0].exc_info[1] is error


def test_uninspectable_worker_runs_without_job_id(manager, repo):
    # GIVEN a callable whose signature cannot be inspected
    class UninspectableWorker:
        @property
        def __signature__(self):
            raise ValueError("signature unavailable")

        def __call__(self, progress_cb):
            return {"ran_without_job_id": True}

    # WHEN the worker is submitted and awaited
    _run(manager, UninspectableWorker())

    # THEN signature inspection failure falls back to calling it without job_id
    final = repo.jobs.get("job-1")
    assert final is not None, "job-1 was never recorded in the repository"
    assert final.status == "completed"
    assert final.result == {"ran_without_job_id": True}


def test_repositoryless_manager_returns_empty_results_and_waits_safely():
    # GIVEN a manager with no repository
    cleanup = MagicMock(name="file_cleanup")
    manager = JobManager(
        data_dir=DATA_DIR,
        executor=ThreadPoolExecutor(max_workers=1),
        repository=None,
        file_cleanup=cleanup,
        clock=lambda: FIXED_NOW,
        id_generator=lambda: "job-1",
    )
    ran: list[bool] = []

    try:
        # THEN repository-backed lookups return their empty results
        assert manager.get("job-1") is None
        assert manager.list_for_project("proj-1") == []
        assert manager.wait("unknown-job") is None

        # WHEN a job is submitted and awaited, it runs without repository writes
        submitted = manager.submit(
            "proj-1", "slice", lambda progress_cb: ran.append(True)
        )
        assert submitted is not None
        assert submitted.status == "queued"
        assert manager.wait("job-1", timeout=5) is None
        assert ran == [True]
    finally:
        manager.executor.shutdown(wait=True)  # type: ignore[union-attr]
