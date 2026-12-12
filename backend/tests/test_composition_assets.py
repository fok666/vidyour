"""PUT composition save guard: clips must reference media assets of the project."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.compositions import create_compositions_router
from app.config import Settings
from app.db import Database
from app.models import Composition, MediaAsset, TimelineVisualClip

CREATED_AT = "2026-01-01T00:00:00+00:00"
STORED_AT = "2026-02-02T00:00:00+00:00"
INVALID = {"detail": "Invalid composition"}


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db_path = tmp_path / "vidyour.db"
    db = Database(lambda: sqlite3.connect(db_path, check_same_thread=False))
    db.init_db()
    return db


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
        create_compositions_router(database, settings), prefix="/api"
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


def _video_clip(clip_id: str, asset_id: str, start: float) -> dict[str, Any]:
    return {
        "id": clip_id,
        "asset_id": asset_id,
        "part_id": None,
        "kind": "video",
        "start_sec": start,
        "duration_sec": 2.0,
        "trim_start_sec": 0.0,
        "transition_in": "none",
        "ken_burns": "none",
        "color_preset": "original",
        "muted": False,
        "fade_in_sec": 0.0,
        "fade_out_sec": 0.0,
    }


def _audio_clip(clip_id: str, asset_id: str) -> dict[str, Any]:
    return {
        "id": clip_id,
        "asset_id": asset_id,
        "part_id": None,
        "track_index": 0,
        "start_sec": 0.0,
        "duration_sec": 6.0,
        "trim_start_sec": 0.0,
        "muted": False,
    }


def _store_only_v3(database: Database, project_id: str, city: MediaAsset) -> None:
    stored = _video_clip("V-3", city.id, 4.0)
    database.save_composition(
        Composition(
            project_id=project_id,
            video_clips=[TimelineVisualClip(**stored)],
            audio_clips=[],
            updated_at=STORED_AT,
        )
    )


def _project_id(database: Database, name: str = "Demo") -> str:
    project = database.create_project(name)
    assert project is not None
    return project.id


def test_save_with_a_clip_of_a_deleted_asset_is_refused(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    beach = _asset(database, project_id, "beach.mp4", "video")
    city = _asset(database, project_id, "city.mp4", "video")
    assert database.delete_media_asset(beach.id)
    _store_only_v3(database, project_id, city)
    payload = {
        "video_clips": [
            _video_clip("V-1", beach.id, 0.0),
            _video_clip("V-2", beach.id, 2.0),
            _video_clip("V-3", city.id, 4.0),
        ],
        "audio_clips": [],
    }

    # WHEN
    response = client.put(f"/api/projects/{project_id}/composition", json=payload)

    # THEN
    assert response.status_code == 422, response.text
    assert response.json() == INVALID
    stored = client.get(f"/api/projects/{project_id}/composition").json()
    assert [clip["id"] for clip in stored["video_clips"]] == ["V-3"]


def test_save_with_a_clip_of_another_projects_asset_is_refused(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_a = _project_id(database, "A")
    project_b = _project_id(database, "B")
    other = _asset(database, project_b, "other.mp4", "video")
    payload = {
        "video_clips": [_video_clip("V-1", other.id, 0.0)],
        "audio_clips": [],
    }

    # WHEN
    response = client.put(f"/api/projects/{project_a}/composition", json=payload)

    # THEN
    assert response.status_code == 422, response.text
    assert response.json() == INVALID
    assert database.get_composition(project_a) is None


def test_save_with_an_audio_clip_of_an_unknown_asset_is_refused(
    client: TestClient, database: Database
) -> None:
    # GIVEN
    project_id = _project_id(database)
    city = _asset(database, project_id, "city.mp4", "video")
    _store_only_v3(database, project_id, city)
    payload = {
        "video_clips": [_video_clip("V-3", city.id, 4.0)],
        "audio_clips": [_audio_clip("A-1", "missing-asset")],
    }

    # WHEN
    response = client.put(f"/api/projects/{project_id}/composition", json=payload)

    # THEN
    assert response.status_code == 422, response.text
    assert response.json() == INVALID
    stored = client.get(f"/api/projects/{project_id}/composition").json()
    assert stored["audio_clips"] == []
