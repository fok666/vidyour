"""Asset delete over the media router: timeline clips of the asset are pruned and counted."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import media as media_module
from app.api.analysis import create_analysis_router
from app.api.compositions import create_compositions_router
from app.api.media import create_media_router
from app.config import Settings
from app.db import Database
from app.models import (
    Composition,
    DetectedPart,
    MediaAsset,
    TimelineAudioClip,
    TimelineVisualClip,
)

CREATED_AT = "2026-01-01T00:00:00+00:00"
STORED_AT = "2026-02-02T00:00:00+00:00"


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db_path = tmp_path / "vidyour.db"
    db = Database(lambda: sqlite3.connect(db_path, check_same_thread=False))
    db.init_db()
    return db


@pytest.fixture(autouse=True)
def removed_files(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Recorder in place of file removal; no file is touched."""
    removed: list[str] = []
    monkeypatch.setattr(
        media_module,
        "_remove_asset_files",
        lambda _settings, asset: removed.append(asset.id),
    )
    return removed


@pytest.fixture
def client(tmp_path: Path, database: Database) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        cors_origins="",
        ai_provider="local",
    )
    application = FastAPI()
    application.include_router(
        create_media_router(database, settings), prefix="/api"
    )
    application.include_router(
        create_compositions_router(database, settings), prefix="/api"
    )
    application.include_router(
        create_analysis_router(repository=database, app_settings=settings),
        prefix="/api",
    )
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client


def _asset(database: Database, project_id: str, filename: str, kind: str) -> MediaAsset:
    asset = MediaAsset(
        id=f"asset-{filename}",
        project_id=project_id,
        kind=kind,
        source="upload",
        filename=filename,
        local_path=f"assets/{filename}",
        still_path=None,
        thumbnail_path=None,
        duration_sec=10.0,
        width=None,
        height=None,
        fps=None,
        has_audio=kind == "audio",
        bpm=None,
        beat_grid=None,
        metadata={},
        created_at=CREATED_AT,
    )
    database.create_media_asset(asset)
    return asset


def _part(database: Database, project_id: str, asset: MediaAsset) -> DetectedPart:
    part = DetectedPart(
        id=f"part-{asset.filename}",
        project_id=project_id,
        asset_id=asset.id,
        part_type="visual_clip",
        start_sec=0.0,
        end_sec=4.0,
        beat_length=None,
        label=asset.filename,
        score=0.5,
        ai_reason="",
        clip_path=None,
        thumbnail_path=None,
        created_at=CREATED_AT,
    )
    database.create_detected_part(part)
    return part


def _video_clip(clip_id: str, asset: MediaAsset, start: float) -> TimelineVisualClip:
    return TimelineVisualClip(
        id=clip_id,
        asset_id=asset.id,
        part_id=None,
        kind="video",
        start_sec=start,
        duration_sec=2.0,
        trim_start_sec=0.0,
        transition_in="none",
        ken_burns="none",
        color_preset="original",
        muted=False,
        fade_in_sec=0.0,
        fade_out_sec=0.0,
    )


def _audio_clip(clip_id: str, asset: MediaAsset) -> TimelineAudioClip:
    return TimelineAudioClip(
        id=clip_id,
        asset_id=asset.id,
        part_id=None,
        track_index=0,
        start_sec=0.0,
        duration_sec=6.0,
        trim_start_sec=0.0,
        muted=False,
    )


def _store(
    database: Database,
    project_id: str,
    video: list[TimelineVisualClip],
    audio: list[TimelineAudioClip] | None = None,
) -> None:
    database.save_composition(
        Composition(
            project_id=project_id,
            video_clips=video,
            audio_clips=audio or [],
            updated_at=STORED_AT,
        )
    )


def _project_id(database: Database) -> str:
    project = database.create_project("Demo")
    assert project is not None
    return project.id


def _composition(client: TestClient, project_id: str) -> dict[str, Any]:
    response = client.get(f"/api/projects/{project_id}/composition")
    assert response.status_code == 200, response.text
    return response.json()


def test_deleting_an_asset_removes_its_video_clips_and_parts(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    beach = _asset(database, project_id, "beach.mp4", "video")
    city = _asset(database, project_id, "city.mp4", "video")
    _part(database, project_id, beach)
    city_part = _part(database, project_id, city)
    _store(
        database,
        project_id,
        [
            _video_clip("V-1", beach, 0.0),
            _video_clip("V-2", beach, 2.0),
            _video_clip("V-3", city, 4.0),
        ],
    )

    # WHEN
    response = client.delete(f"/api/media/{beach.id}")

    # THEN
    assert response.status_code == 200, response.text
    assert response.json() == {"removed_clips": 2}
    composition = _composition(client, project_id)
    assert [clip["id"] for clip in composition["video_clips"]] == ["V-3"]
    parts = client.get(f"/api/projects/{project_id}/parts")
    assert parts.status_code == 200, parts.text
    assert [part["id"] for part in parts.json()] == [city_part.id]


def test_deleting_an_audio_asset_removes_its_audio_clips(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    song = _asset(database, project_id, "song.wav", "audio")
    city = _asset(database, project_id, "city.mp4", "video")
    _store(
        database,
        project_id,
        [_video_clip("V-3", city, 0.0)],
        [_audio_clip("A-1", song)],
    )

    # WHEN
    response = client.delete(f"/api/media/{song.id}")

    # THEN
    assert response.status_code == 200, response.text
    assert response.json() == {"removed_clips": 1}
    composition = _composition(client, project_id)
    assert composition["audio_clips"] == []
    assert [clip["id"] for clip in composition["video_clips"]] == ["V-3"]


def test_deleting_an_asset_without_clips_leaves_the_composition_untouched(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    beach = _asset(database, project_id, "beach.mp4", "video")
    city = _asset(database, project_id, "city.mp4", "video")
    _store(database, project_id, [_video_clip("V-3", city, 0.0)])

    # WHEN
    response = client.delete(f"/api/media/{beach.id}")

    # THEN
    assert response.status_code == 200, response.text
    assert response.json() == {"removed_clips": 0}
    stored = database.get_composition(project_id)
    assert stored is not None
    assert [clip.id for clip in stored.video_clips] == ["V-3"]
    assert stored.updated_at == STORED_AT


def test_deleting_an_asset_without_a_stored_composition_writes_none(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    beach = _asset(database, project_id, "beach.mp4", "video")

    # WHEN
    response = client.delete(f"/api/media/{beach.id}")

    # THEN
    assert response.status_code == 200, response.text
    assert response.json() == {"removed_clips": 0}
    assert database.get_composition(project_id) is None
