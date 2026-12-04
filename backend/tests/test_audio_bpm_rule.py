"""Project BPM rule over the media router: audio analysis sets it, deleting the setting asset resets it."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import AppContext
from app.api.media import create_media_router
from app.api.projects import create_projects_router
from app.config import Settings
from app.db import Database

FFPROBE_AUDIO_JSON = json.dumps(
    {"streams": [{"codec_type": "audio"}], "format": {"duration": "4.0"}}
)


class StubAnalyzer:
    """Reports the BPM set on it before each upload; no beat tracking runs."""

    def __init__(self) -> None:
        self.bpm: float | None = None
        self.beat_offset_sec = 0.0

    def analyze_audio(self, _audio_path: Any) -> Any:
        if self.bpm is None:
            return None
        return SimpleNamespace(
            bpm=self.bpm,
            beat_offset_sec=self.beat_offset_sec,
            beat_times=[self.beat_offset_sec],
            downbeats=[self.beat_offset_sec],
            waveform=[],
            sections=[],
        )


def fake_process_runner(_command: list[str], **_kwargs: Any) -> Any:
    """Canned ffprobe output for the uploaded audio; no external process runs."""
    return SimpleNamespace(stdout=FFPROBE_AUDIO_JSON)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db_path = tmp_path / "vidyour.db"
    db = Database(lambda: sqlite3.connect(db_path, check_same_thread=False))
    db.init_db()
    return db


@pytest.fixture
def analyzer() -> StubAnalyzer:
    return StubAnalyzer()


@pytest.fixture
def client(tmp_path: Path, database: Database, analyzer: StubAnalyzer) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        cors_origins="",
        ai_provider="local",
    )
    context = AppContext(settings=settings, repository=database, analyzer=analyzer)
    application = FastAPI()
    application.include_router(create_projects_router(context=context), prefix="/api")
    application.include_router(
        create_media_router(process_runner=fake_process_runner, context=context),
        prefix="/api",
    )
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client


def _new_project(client: TestClient) -> str:
    response = client.post("/api/projects", json={"name": "Demo"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _upload_audio(client: TestClient, project_id: str, filename: str = "song.wav") -> Any:
    response = client.post(
        f"/api/projects/{project_id}/media/upload",
        files=[("files", (filename, b"stub-audio", "audio/wav"))],
    )
    assert response.status_code == 200, response.text
    return response.json()[0]


def _get_project(client: TestClient, project_id: str) -> dict[str, Any]:
    response = client.get(f"/api/projects/{project_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_first_analyzed_audio_sets_null_project_bpm_and_records_its_asset(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    analyzer.bpm, analyzer.beat_offset_sec = 110.0, 0.25

    # WHEN
    asset = _upload_audio(client, project_id)

    # THEN
    body = _get_project(client, project_id)
    assert (body["bpm"], body["beat_offset_sec"], body["bpm_manual"], body["bpm_asset_id"]) == (
        110.0, 0.25, False, asset["id"],
    )


def test_analyzed_audio_does_not_override_user_entered_bpm(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    patched = client.patch(f"/api/projects/{project_id}", json={"bpm": 90.0})
    assert patched.status_code == 200, patched.text
    analyzer.bpm = 110.0

    # WHEN
    _upload_audio(client, project_id)

    # THEN
    body = _get_project(client, project_id)
    assert (body["bpm"], body["bpm_manual"]) == (90.0, True)


def test_deleting_setting_audio_resets_project_bpm_to_null(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    analyzer.bpm, analyzer.beat_offset_sec = 110.0, 0.25
    setting_asset = _upload_audio(client, project_id, "a.wav")
    analyzer.bpm = 110.0
    _upload_audio(client, project_id, "b.wav")

    # WHEN
    response = client.delete(f"/api/media/{setting_asset['id']}")

    # THEN
    assert response.status_code == 204
    body = _get_project(client, project_id)
    assert (body["bpm"], body["beat_offset_sec"], body["bpm_asset_id"]) == (None, 0.0, None)


def test_deleting_other_audio_keeps_project_bpm(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    analyzer.bpm, analyzer.beat_offset_sec = 110.0, 0.25
    setting_asset = _upload_audio(client, project_id, "a.wav")
    analyzer.bpm = 110.0
    other_asset = _upload_audio(client, project_id, "b.wav")

    # WHEN
    response = client.delete(f"/api/media/{other_asset['id']}")

    # THEN
    assert response.status_code == 204
    body = _get_project(client, project_id)
    assert (body["bpm"], body["beat_offset_sec"], body["bpm_manual"], body["bpm_asset_id"]) == (
        110.0, 0.25, False, setting_asset["id"],
    )


def test_deleting_audio_keeps_user_entered_bpm(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    analyzer.bpm = 110.0
    setting_asset = _upload_audio(client, project_id, "a.wav")
    patched = client.patch(f"/api/projects/{project_id}", json={"bpm": 90.0})
    assert patched.status_code == 200, patched.text
    assert _get_project(client, project_id)["bpm_asset_id"] == setting_asset["id"]

    # WHEN
    response = client.delete(f"/api/media/{setting_asset['id']}")

    # THEN
    assert response.status_code == 204
    body = _get_project(client, project_id)
    assert (body["bpm"], body["bpm_manual"]) == (90.0, True)


def test_first_analyzed_audio_after_reset_sets_bpm_while_other_audio_remains(
    client: TestClient, analyzer: StubAnalyzer
) -> None:
    # GIVEN
    project_id = _new_project(client)
    analyzer.bpm = 110.0
    setting_asset = _upload_audio(client, project_id, "a.wav")
    analyzer.bpm = 100.0
    _upload_audio(client, project_id, "b.wav")
    deleted = client.delete(f"/api/media/{setting_asset['id']}")
    assert deleted.status_code == 204, deleted.text
    analyzer.bpm = 128.0

    # WHEN
    new_asset = _upload_audio(client, project_id, "c.wav")

    # THEN
    body = _get_project(client, project_id)
    assert (body["bpm"], body["bpm_asset_id"]) == (128.0, new_asset["id"])
