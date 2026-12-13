"""Integration tests proving callers bind the private-file guards to the configured data dir."""

import io
import sqlite3
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import app.config as app_config
from app.api.audio_catalog import create_audio_catalog_router
from app.api.gallery import create_gallery_router
from app.api.media import create_media_router, store_media_file
from app.config import Settings
from app.db import Database
from app.models import AudioCatalogTrack
from app.providers.storage.local import LocalStorageProvider


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


def _repository(tmp_path: Path) -> Database:
    db_path = tmp_path / "wiring.sqlite3"
    repository = Database(lambda: sqlite3.connect(db_path))
    repository.init_db()
    return repository


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 200)).save(output, format="PNG")
    return output.getvalue()


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    settings.ensure_data_dirs()
    return settings


def _other_global(monkeypatch, tmp_path: Path) -> Path:
    other = tmp_path / "other"
    monkeypatch.setattr(app_config.settings, "data_dir", other)
    return other


def _picker():
    return SimpleNamespace(file_writer=None)


class _FakeAudioProvider:
    name = "fake"

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.file_writer = None
        self.recorded: list[tuple[bytes, int]] = []
        self.temp_dir: Path | None = None

    def search(self):
        return [
            AudioCatalogTrack(
                id="t1",
                provider=self.name,
                title="Track",
                artist="",
                bpm=None,
                duration_sec=0,
                preview_url="",
                download_url="",
                license="CC0",
                attribution="",
            )
        ]

    def lookup_track(self, track_id):
        return next((track for track in self.search() if track.id == track_id), None)

    def download_track(self, track_id, temp_dir):
        self.temp_dir = Path(temp_dir)
        return self.behaviour(self, track_id, Path(temp_dir))


def _audio_client(tmp_path: Path, provider) -> tuple[TestClient, str]:
    settings = _settings(tmp_path)
    repository = _repository(tmp_path)
    project = repository.create_project("P")
    assert project is not None
    application = FastAPI()
    application.include_router(
        create_audio_catalog_router(
            providers=[provider],
            repository=repository,
            app_settings=settings,
        ),
        prefix="/api",
    )
    return TestClient(application), project.id


def test_media_upload_writes_inside_configured_data_dir_not_global(
    tmp_path, monkeypatch
):
    other = _other_global(monkeypatch, tmp_path)
    settings = _settings(tmp_path)
    repository = _repository(tmp_path)
    project = repository.create_project("P")
    assert project is not None
    application = FastAPI()
    application.include_router(
        create_media_router(repository=repository, app_settings=settings),
        prefix="/api",
    )

    response = TestClient(application).post(
        f"/api/projects/{project.id}/media/upload",
        files=[("files", ("photo.png", _png_bytes(), "image/png"))],
    )

    assert response.status_code == 200, response.text
    asset_id = response.json()[0]["id"]
    asset = settings.data_dir / "assets" / f"{asset_id}.png"
    thumb = settings.data_dir / "thumbs" / f"{asset_id}.jpg"
    assert asset.is_file() and thumb.is_file()
    assert _mode(asset) == 0o600
    assert _mode(thumb) == 0o600
    assert _files(other) == []


def test_local_storage_store_render_uses_own_data_dir_not_global(
    tmp_path, monkeypatch
):
    other = _other_global(monkeypatch, tmp_path)
    data = tmp_path / "data"
    source = data / "tmp" / "job-1" / "render.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"render-bytes")

    stored = LocalStorageProvider(data_dir=data).store_render(
        source, "p1", "job-1", "Demo", 4.0
    )

    destination = data / "renders" / "job-1.mp4"
    assert destination.read_bytes() == b"render-bytes"
    assert _mode(destination) == 0o600
    assert stored is not None and stored.size_bytes == 12
    assert _files(other) == []


def test_local_storage_rejects_source_outside_data_dir(tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")

    with pytest.raises(ValueError):
        LocalStorageProvider(data_dir=tmp_path / "data").store_render(
            outside, "p1", "job-1", "Demo", 4.0
        )

    assert not (tmp_path / "data" / "renders" / "job-1.mp4").exists()


def test_store_media_file_rejects_source_outside_data_dir(tmp_path):
    settings = _settings(tmp_path)
    repository = _repository(tmp_path)
    project = repository.create_project("P")
    assert project is not None
    outside = tmp_path / "outside.png"
    outside.write_bytes(_png_bytes())

    with pytest.raises(ValueError):
        store_media_file(outside, "photo.png", project.id, repository, settings)

    assert repository.list_media_assets(project.id) == []
    assert _files(settings.data_dir / "assets") == []


def test_gallery_file_writer_rejects_path_outside_data_dir(tmp_path):
    picker = _picker()
    create_gallery_router(
        provider=picker, app_settings=Settings(_env_file=None, data_dir=tmp_path / "data")
    )
    outside = tmp_path / "outside.jpg"

    with pytest.raises(ValueError):
        picker.file_writer(outside, b"x")

    assert not outside.exists()


def test_audio_catalog_writer_rejects_path_outside_data_dir(tmp_path):
    outside = tmp_path / "outside.wav"

    def behaviour(provider, _track_id, _temp_dir):
        provider.file_writer(outside, b"RIFF")
        return outside

    client, project_id = _audio_client(tmp_path, _FakeAudioProvider(behaviour))

    response = client.post(
        f"/api/projects/{project_id}/audio-catalog/import",
        json={"provider": "fake", "track_id": "t1"},
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Audio provider import failed"}
    assert not outside.exists()


def test_gallery_file_writer_writes_inside_configured_data_dir(
    tmp_path, monkeypatch
):
    other = _other_global(monkeypatch, tmp_path)
    picker = _picker()
    create_gallery_router(
        provider=picker, app_settings=Settings(_env_file=None, data_dir=tmp_path / "data")
    )
    target = tmp_path / "data" / "tmp" / "s1" / "in.jpg"

    picker.file_writer(target, b"jpeg")

    assert target.read_bytes() == b"jpeg"
    assert _mode(target) == 0o600
    assert _files(other) == []


def test_audio_catalog_writer_writes_inside_configured_data_dir(
    tmp_path, monkeypatch
):
    other = _other_global(monkeypatch, tmp_path)

    def behaviour(provider, _track_id, temp_dir):
        path = temp_dir / "t1.wav"
        provider.file_writer(path, b"RIFF")
        provider.recorded.append((path.read_bytes(), _mode(path)))
        raise RuntimeError("stop")

    provider = _FakeAudioProvider(behaviour)
    client, project_id = _audio_client(tmp_path, provider)

    response = client.post(
        f"/api/projects/{project_id}/audio-catalog/import",
        json={"provider": "fake", "track_id": "t1"},
    )

    assert response.status_code == 502
    assert provider.recorded == [(b"RIFF", 0o600)]
    assert provider.temp_dir is not None
    assert provider.temp_dir.resolve().is_relative_to(
        (tmp_path / "data" / "tmp").resolve()
    )
    assert _files(other) == []
