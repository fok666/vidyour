"""Audio catalog import license rule: only CC0 or public-domain tracks are imported."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.audio_catalog import create_audio_catalog_router
from app.api.media import create_media_router
from app.config import Settings
from app.db import Database
from app.models import AudioCatalogTrack

LICENSE_REFUSED = {"detail": "Only CC0 or public-domain audio can be used"}
TRACK_ID = "track-1"


class FakeCatalogProvider:
    """In-memory provider: one track under test; records downloads, writes nothing."""

    name = "fake"

    def __init__(self, license_value: str) -> None:
        self.track = AudioCatalogTrack(
            id=TRACK_ID,
            provider=self.name,
            title="Song",
            artist="Artist",
            bpm=120.0,
            duration_sec=30.0,
            preview_url="",
            download_url="",
            license=license_value,
            attribution="",
        )
        self.downloads: list[str] = []

    def search(self) -> list[AudioCatalogTrack]:
        return [self.track]

    def download_track(self, track_id: str, destination: Path) -> Path:
        self.downloads.append(track_id)
        return Path(destination) / f"{track_id}.mp3"


class StubAnalyzer:
    def analyze(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a refused import never reaches the analyzer")


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db_path = tmp_path / "vidyour.db"
    db = Database(lambda: sqlite3.connect(db_path, check_same_thread=False))
    db.init_db()
    return db


def _client(
    tmp_path: Path, database: Database, provider: FakeCatalogProvider
) -> TestClient:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        cors_origins="",
        ai_provider="local",
    )
    application = FastAPI()
    application.include_router(
        create_audio_catalog_router(
            providers=[provider],
            repository=database,
            analyzer=StubAnalyzer(),
            app_settings=settings,
        ),
        prefix="/api",
    )
    application.include_router(create_media_router(database, settings), prefix="/api")
    return TestClient(application, raise_server_exceptions=False)


@pytest.mark.parametrize(
    "license_value",
    ["https://creativecommons.org/licenses/by/4.0/", ""],
    ids=["by-4.0", "empty"],
)
def test_import_of_track_with_disallowed_license_is_refused_without_download_or_asset(
    tmp_path: Path, database: Database, license_value: str
) -> None:
    # GIVEN
    provider = FakeCatalogProvider(license_value)
    project = database.create_project("Demo")
    assert project is not None
    with _client(tmp_path, database, provider) as client:
        # WHEN
        response = client.post(
            f"/api/projects/{project.id}/audio-catalog/import",
            json={"provider": provider.name, "track_id": TRACK_ID},
        )

        # THEN
        media = client.get(f"/api/projects/{project.id}/media").json()
    assert (response.status_code, response.json(), provider.downloads, media) == (
        422,
        LICENSE_REFUSED,
        [],
        [],
    )
