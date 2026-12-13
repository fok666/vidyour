"""Slice 2 integration: capabilities, analysis provider, render, delete and license.

The app is composed by create_app with a temporary SQLite database and data dir,
the real JobManager, the real HeuristicFallbackProvider chosen by settings, the
real render compiler with real FFmpeg and ffprobe, the real LocalStorageProvider
and download route, and the real BuiltinDemoAudioProvider (synthesized locally,
no network).  The only fake is a stub remote catalog provider that supplies a
CC-BY and a public-domain track without network.  Test videos are generated with
FFmpeg lavfi as in test_thin_slice_integration.py.
"""

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config as app_config
from app.config import Settings
from app.db import Database
from app.jobs import JobManager
from app.main import create_app
from app.models import AudioCatalogTrack, TimelineVisualClip
from app.providers.audio import BuiltinDemoAudioProvider
from app.services.render_compiler import build_render_plan

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="FFmpeg and ffprobe are required for slice integration tests",
)

CC_BY = "https://creativecommons.org/licenses/by/4.0/"
PUBLIC_DOMAIN = "https://creativecommons.org/publicdomain/zero/1.0/"
CC_BY_NC_SA = "https://creativecommons.org/licenses/by-nc-sa/4.0/"


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=True, capture_output=True, text=True)


def make_video(path: Path, duration: float) -> Path:
    _run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=s=320x240:r=30:d={duration}",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
            str(path),
        ]
    )
    return path


def make_wav(path: Path, duration: float) -> Path:
    _run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            str(path),
        ]
    )
    return path


def probe(path: Path) -> dict:
    out = _run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ]
    ).stdout
    return json.loads(out)


class StubCatalogProvider:
    """External catalog stand-in: CC-BY, public-domain and refused NC tracks."""

    name = "stub"

    def __init__(self, wav_source: Path) -> None:
        self.wav_source = wav_source
        self.downloads: list[str] = []
        self.tracks = [
            self._track("cc-by-1", CC_BY),
            self._track("pd-1", PUBLIC_DOMAIN),
            self._track("nc-1", CC_BY_NC_SA),
        ]

    @staticmethod
    def _track(track_id: str, license_url: str) -> AudioCatalogTrack:
        return AudioCatalogTrack(
            id=track_id,
            provider="stub",
            title=track_id,
            artist="Stub Artist",
            bpm=None,
            duration_sec=1.0,
            preview_url="",
            download_url="",
            license=license_url,
            attribution="Stub Artist",
        )

    def search(self, q="", bpm_min=None, bpm_max=None):
        return list(self.tracks)

    def lookup_track(self, track_id):
        return next((track for track in self.search() if track.id == track_id), None)

    def download_track(self, track_id, output_dir):
        self.downloads.append(track_id)
        target = Path(output_dir) / f"{track_id}.wav"
        shutil.copyfile(self.wav_source, target)
        return target


class Rig:
    def __init__(self, root: Path, ai_provider: str = "local", stub=None) -> None:
        self.settings = Settings(
            _env_file=None,
            data_dir=root / "data",
            cors_origins="",
            ai_provider=ai_provider,
            gemini_api_key="",
            bedrock_model_id="",
            aws_access_key_id="",
            aws_secret_access_key="",
            google_client_id="",
            google_client_secret="",
            google_redirect_uri="",
            jamendo_client_id="",
            freesound_api_key="",
            s3_bucket="",
        )
        self.settings.ensure_data_dirs()
        db_path = root / "slice2.sqlite3"
        self.repository = Database(lambda: sqlite3.connect(db_path))
        self.repository.init_db()
        self.job_manager = JobManager(
            max_workers=1, data_dir=self.settings.data_dir, repository=self.repository
        )
        providers = [BuiltinDemoAudioProvider(data_dir=self.settings.data_dir)]
        if stub is not None:
            providers.append(stub)
        self.app = create_app(
            self.settings,
            repository=self.repository,
            job_manager=self.job_manager,
            audio_providers=providers,
        )
        self.client: TestClient | None = None

    def close(self) -> None:
        self.job_manager.shutdown()


def _make_rig(tmp_path: Path, ai_provider: str = "local", stub=None):
    rig = Rig(tmp_path, ai_provider=ai_provider, stub=stub)
    return rig


@pytest.fixture
def rig(tmp_path):
    instance = _make_rig(tmp_path)
    try:
        with TestClient(instance.app, base_url="http://localhost") as client:
            instance.client = client
            yield instance
    finally:
        instance.close()


@pytest.fixture
def gemini_rig(tmp_path):
    instance = _make_rig(tmp_path, ai_provider="gemini")
    try:
        with TestClient(instance.app, base_url="http://localhost") as client:
            instance.client = client
            yield instance
    finally:
        instance.close()


@pytest.fixture
def stub_rig(tmp_path):
    stub = StubCatalogProvider(make_wav(tmp_path / "stub.wav", 1.0))
    instance = _make_rig(tmp_path, stub=stub)
    instance.stub = stub
    try:
        with TestClient(instance.app, base_url="http://localhost") as client:
            instance.client = client
            yield instance
    finally:
        instance.close()


def create_project(rig: Rig, name: str = "Demo") -> dict:
    response = rig.client.post("/api/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()


def upload_video(rig: Rig, project_id: str, path: Path) -> dict:
    response = rig.client.post(
        f"/api/projects/{project_id}/media/upload",
        files=[("files", (path.name, path.read_bytes(), "video/mp4"))],
    )
    assert response.status_code == 200
    (asset,) = response.json()
    assert asset["kind"] == "video"
    return asset


def import_track(rig: Rig, project_id: str, provider: str, track_id: str):
    return rig.client.post(
        f"/api/projects/{project_id}/audio-catalog/import",
        json={"provider": provider, "track_id": track_id},
    )


def video_clip(clip_id, asset_id, start, duration, **overrides) -> dict:
    clip = {
        "id": clip_id,
        "asset_id": asset_id,
        "part_id": None,
        "kind": "video",
        "start_sec": start,
        "duration_sec": duration,
        "trim_start_sec": 0.0,
        "speed": 1.0,
        "transition_in": "none",
        "transition_duration_sec": 0.5,
        "ken_burns": "none",
        "color_preset": "original",
        "volume": 0.0,
        "muted": True,
        "fade_in_sec": 0.0,
        "fade_out_sec": 0.0,
    }
    clip.update(overrides)
    return clip


def audio_clip(clip_id, asset_id, start, duration) -> dict:
    return {
        "id": clip_id,
        "asset_id": asset_id,
        "part_id": None,
        "track_index": 0,
        "start_sec": start,
        "duration_sec": duration,
        "trim_start_sec": 0.0,
        "volume": 1.0,
        "muted": False,
        "fade_in_sec": 0.0,
        "fade_out_sec": 0.0,
    }


def put_composition(rig: Rig, project_id: str, video_clips, audio_clips=()):
    return rig.client.put(
        f"/api/projects/{project_id}/composition",
        json={"video_clips": list(video_clips), "audio_clips": list(audio_clips)},
    )


def run_job(rig: Rig, response, timeout: float = 180) -> dict:
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    assert rig.job_manager.wait(job_id, timeout=timeout) is not None
    polled = rig.client.get(f"/api/jobs/{job_id}")
    assert polled.status_code == 200
    job = polled.json()
    assert job["status"] == "completed", job.get("error")
    return job


def stored_clip_ids(rig: Rig, project_id: str) -> list[str]:
    response = rig.client.get(f"/api/projects/{project_id}/composition")
    assert response.status_code == 200
    return [clip["id"] for clip in response.json()["video_clips"]]


# --- R3: capabilities and analysis job result ---


def test_unconfigured_gemini_reports_a_local_fallback(gemini_rig):
    response = gemini_rig.client.get("/api/config/capabilities")

    assert response.status_code == 200
    body = response.json()
    assert body["requested_ai_provider"] == "gemini"
    assert body["active_ai_provider"] == "local"
    assert body["ai_fallback"] is True


def test_analysis_with_unconfigured_gemini_completes_with_the_local_provider(
    gemini_rig, tmp_path
):
    project = create_project(gemini_rig)
    patched = gemini_rig.client.patch(
        f"/api/projects/{project['id']}", json={"bpm": 120.0}
    )
    assert patched.status_code == 200
    upload_video(gemini_rig, project["id"], make_video(tmp_path / "ten.mp4", 10.0))

    job = run_job(
        gemini_rig, gemini_rig.client.post(f"/api/projects/{project['id']}/analyze")
    )

    assert job["status"] == "completed"
    assert job["result"]["ai_provider"] == "local"


# --- R7: hard cuts at speed 1.0 ---


def test_render_ignores_stored_transition_and_speed(rig, tmp_path, monkeypatch):
    project = create_project(rig)
    walk = upload_video(rig, project["id"], make_video(tmp_path / "walk.mp4", 6.0))
    stored = [
        video_clip("V1", walk["id"], 0.0, 2.0),
        video_clip(
            "V2", walk["id"], 2.0, 2.0,
            transition_in="crossfade", transition_duration_sec=0.5, speed=2.0,
        ),
    ]
    assert put_composition(rig, project["id"], stored).status_code == 200

    job = run_job(rig, rig.client.post(f"/api/projects/{project['id']}/render"))

    rendered = rig.settings.data_dir / "renders" / f"{job['id']}.mp4"
    assert rendered.is_file()
    duration = float(probe(rendered)["format"]["duration"])
    assert duration == pytest.approx(4.0, abs=0.1)

    monkeypatch.setattr(app_config, "settings", rig.settings)
    project_model = rig.repository.get_project(project["id"])
    assets = {a.id: a for a in rig.repository.list_media_assets(project["id"])}
    out = Path("tmp") / "plan" / "render.mp4"

    def plan_for(clips):
        composition = rig.repository.get_composition(project["id"]).model_copy(
            update={"video_clips": clips}
        )
        return build_render_plan(project_model, composition, assets, out)

    stored_plan = plan_for(rig.repository.get_composition(project["id"]).video_clips)
    plain_plan = plan_for(
        [
            TimelineVisualClip(**video_clip("V1", walk["id"], 0.0, 2.0)),
            TimelineVisualClip(
                **video_clip(
                    "V2", walk["id"], 2.0, 2.0,
                    transition_in="none", transition_duration_sec=0.0, speed=1.0,
                )
            ),
        ]
    )

    assert stored_plan.command == plain_plan.command
    assert "xfade" not in stored_plan.filter_complex


# --- R8: delete prunes clips and a stale save cannot bring them back ---


@pytest.fixture
def beach_city(rig, tmp_path):
    project = create_project(rig)
    beach = upload_video(rig, project["id"], make_video(tmp_path / "beach.mp4", 3.0))
    city = upload_video(rig, project["id"], make_video(tmp_path / "city.mp4", 3.0))
    clips = [
        video_clip("V-1", beach["id"], 0.0, 1.0),
        video_clip("V-2", beach["id"], 1.0, 1.0),
        video_clip("V-3", city["id"], 2.0, 1.0),
    ]
    assert put_composition(rig, project["id"], clips).status_code == 200
    return project, beach, clips


def test_deleting_an_asset_removes_its_clips_from_the_stored_composition(
    rig, beach_city
):
    project, beach, _ = beach_city

    deleted = rig.client.delete(f"/api/media/{beach['id']}")

    assert deleted.status_code == 200
    assert deleted.json() == {"removed_clips": 2}
    assert stored_clip_ids(rig, project["id"]) == ["V-3"]


def test_stale_composition_save_after_a_delete_is_refused(rig, beach_city):
    project, beach, clips = beach_city
    assert rig.client.delete(f"/api/media/{beach['id']}").status_code == 200

    stale = put_composition(rig, project["id"], clips)

    assert stale.status_code == 422
    assert stale.json() == {"detail": "Invalid composition"}
    assert stored_clip_ids(rig, project["id"]) == ["V-3"]


# --- R9: render length, container and codecs, local download ---


def test_forty_hard_cut_clips_render_h264_aac_to_the_end_of_v1(rig, tmp_path):
    project = create_project(rig)
    walk = upload_video(rig, project["id"], make_video(tmp_path / "walk.mp4", 1.0))
    track = import_track(rig, project["id"], "builtin", "builtin-110")
    assert track.status_code == 200
    clips = [
        video_clip(f"V{i + 1}", walk["id"], round(i * 0.37, 6), 0.37)
        for i in range(40)
    ]
    audio = [audio_clip("A1", track.json()["id"], 0.0, 20.0)]
    assert put_composition(rig, project["id"], clips, audio).status_code == 200

    job = run_job(
        rig, rig.client.post(f"/api/projects/{project['id']}/render"), timeout=300
    )

    assert job["result"]["storage_backend"] == "local"
    assert job["result"]["download_url"] == f"/api/renders/{job['id']}/download"
    rendered = rig.settings.data_dir / "renders" / f"{job['id']}.mp4"
    info = probe(rendered)
    streams = {s["codec_type"]: s for s in info["streams"]}
    assert len(info["streams"]) == 2
    assert streams["video"]["codec_name"] == "h264"
    assert streams["audio"]["codec_name"] == "aac"
    assert float(info["format"]["duration"]) == pytest.approx(14.8, abs=0.1)
    assert float(streams["video"]["duration"]) == pytest.approx(14.8, abs=0.1)
    assert float(streams["audio"]["duration"]) == pytest.approx(14.8, abs=0.1)

    download = rig.client.get(job["result"]["download_url"])
    assert download.status_code == 200
    assert download.content == rendered.read_bytes()


# --- R10: audio catalog license rule ---


def test_nc_track_is_refused_and_nothing_is_stored(stub_rig):
    project = create_project(stub_rig)

    response = import_track(stub_rig, project["id"], "stub", "nc-1")

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Only CC0, public-domain or CC BY audio can be used"
    }
    assert stub_rig.stub.downloads == []
    listed = stub_rig.client.get(f"/api/projects/{project['id']}/media")
    assert listed.status_code == 200
    assert listed.json() == []


def test_cc_by_track_is_imported_with_license_and_attribution(stub_rig):
    project = create_project(stub_rig)

    response = import_track(stub_rig, project["id"], "stub", "cc-by-1")

    assert response.status_code == 200
    asset = response.json()
    assert asset["kind"] == "audio"
    assert asset["metadata"]["license"] == CC_BY
    assert asset["metadata"]["attribution"] == "Stub Artist"


def test_public_domain_track_is_imported_with_its_license(stub_rig):
    project = create_project(stub_rig)

    response = import_track(stub_rig, project["id"], "stub", "pd-1")

    assert response.status_code == 200
    asset = response.json()
    assert asset["kind"] == "audio"
    assert asset["metadata"]["license"] == PUBLIC_DOMAIN
    listed = stub_rig.client.get(f"/api/projects/{project['id']}/media").json()
    assert [item["id"] for item in listed] == [asset["id"]]


def test_builtin_track_is_imported_with_the_cc0_license(rig):
    project = create_project(rig)

    response = import_track(rig, project["id"], "builtin", "builtin-110")

    assert response.status_code == 200
    asset = response.json()
    assert asset["kind"] == "audio"
    assert asset["metadata"]["license"] == "CC0"
