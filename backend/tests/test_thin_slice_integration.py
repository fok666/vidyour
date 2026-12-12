"""Thin-slice integration: BPM rule and heuristic candidates through the real app.

The app is composed by create_app with a temporary SQLite database and data dir,
AI_PROVIDER=local (the real HeuristicFallbackProvider chosen by settings), the
real SceneExtractor and AudioAnalyzer with real FFmpeg, and the real
BuiltinDemoAudioProvider (synthesized locally, no network).  Test videos are
generated with FFmpeg lavfi: cuts are background changes, motion is a moving
box whose speed sets the strength, static stretches are still frames.
"""

import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.jobs import JobManager
from app.main import create_app
from app.providers.audio import BuiltinDemoAudioProvider

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="FFmpeg and ffprobe are required for slice integration tests",
)

# Half a frame at 30 fps: keeps frame timestamps off the exact span edges.
EDGE = 0.016


class Rig:
    def __init__(self, root: Path) -> None:
        self.settings = Settings(
            _env_file=None,
            data_dir=root / "data",
            cors_origins="",
            ai_provider="local",
            gemini_api_key="",
            google_client_id="",
            google_client_secret="",
            google_redirect_uri="",
            jamendo_client_id="",
            freesound_api_key="",
            s3_bucket="",
        )
        self.settings.ensure_data_dirs()
        db_path = root / "slice.sqlite3"
        self.repository = Database(lambda: sqlite3.connect(db_path))
        self.repository.init_db()
        self.job_manager = JobManager(
            max_workers=1, data_dir=self.settings.data_dir, repository=self.repository
        )
        self.app = create_app(
            self.settings,
            repository=self.repository,
            job_manager=self.job_manager,
            audio_providers=[BuiltinDemoAudioProvider(data_dir=self.settings.data_dir)],
        )
        self.client: TestClient | None = None

    def close(self) -> None:
        self.job_manager.shutdown()


@pytest.fixture
def rig(tmp_path):
    instance = Rig(tmp_path)
    try:
        with TestClient(instance.app, base_url="http://localhost") as client:
            instance.client = client
            yield instance
    finally:
        instance.close()


def make_video(
    path: Path,
    duration: float,
    gray_spans: tuple[tuple[float, float], ...] = (),
    motion: tuple[tuple[float, float], ...] = (),
) -> Path:
    """Write a 30 fps video: black (or gray inside gray_spans) with a white box.

    A change of background is a cut.  The box is always present and only moves
    during the 2.0 s after each (start, speed in px/frame) of motion, so every
    other stretch is a still frame.
    """
    gray = "+".join(f"gte(t,{a - EDGE})*lt(t,{b - EDGE})" for a, b in gray_spans) or "0"
    travel = "+".join(f"{30 * v}*clip(t-{s - EDGE},0,2)" for s, v in motion) or "0"
    graph = (
        f"color=c=black:s=320x240:r=30:d={duration}[bg];"
        f"color=c=0x808080:s=320x240:r=30:d={duration}[gr];"
        f"color=c=white:s=80x80:r=30:d={duration}[box];"
        f"[bg][gr]overlay=enable='{gray}'[b1];"
        f"[b1][box]overlay=x='abs(mod({travel},480)-240)':y=80,format=yuv420p[v]"
    )
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-filter_complex", graph, "-map", "[v]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def create_project(rig: Rig, name: str = "Demo") -> dict:
    response = rig.client.post("/api/projects", json={"name": name})
    assert response.status_code == 201
    return response.json()


def get_project(rig: Rig, project_id: str) -> dict:
    response = rig.client.get(f"/api/projects/{project_id}")
    assert response.status_code == 200
    return response.json()


def set_bpm(rig: Rig, project_id: str, bpm: float | None) -> None:
    response = rig.client.patch(f"/api/projects/{project_id}", json={"bpm": bpm})
    assert response.status_code == 200


def import_track(rig: Rig, project_id: str, track_id: str) -> dict:
    response = rig.client.post(
        f"/api/projects/{project_id}/audio-catalog/import",
        json={"provider": "builtin", "track_id": track_id},
    )
    assert response.status_code == 200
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


def analyze(rig: Rig, project_id: str) -> dict:
    started = rig.client.post(f"/api/projects/{project_id}/analyze")
    assert started.status_code == 200
    job_id = started.json()["id"]
    assert rig.job_manager.wait(job_id, timeout=180) is not None
    response = rig.client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200
    job = response.json()
    assert job["status"] == "completed", job.get("error")
    return job


def visual_parts(rig: Rig, project_id: str, asset_id: str) -> list[dict]:
    response = rig.client.get(f"/api/projects/{project_id}/parts")
    assert response.status_code == 200
    return [
        part
        for part in response.json()
        if part["part_type"] == "visual_clip" and part["asset_id"] == asset_id
    ]


def window_signature(parts: list[dict]) -> list[tuple[float, float, float | None]]:
    return [(p["start_sec"], p["end_sec"], p["beat_length"]) for p in parts]


# --- Project BPM through catalog import and asset delete (R1, R2) ---


def test_first_imported_track_sets_the_project_bpm(rig):
    project = create_project(rig)
    assert project["bpm"] is None

    import_track(rig, project["id"], "builtin-110")

    stored = get_project(rig, project["id"])
    assert stored["bpm"] == pytest.approx(110.0, abs=1.5)
    assert stored["bpm_manual"] is False


def test_second_imported_track_leaves_the_project_bpm_unchanged(rig):
    project = create_project(rig)
    import_track(rig, project["id"], "builtin-110")
    first_bpm = get_project(rig, project["id"])["bpm"]

    import_track(rig, project["id"], "builtin-140")

    assert get_project(rig, project["id"])["bpm"] == first_bpm


def test_manual_bpm_survives_an_imported_track(rig):
    project = create_project(rig)
    set_bpm(rig, project["id"], 90.0)

    import_track(rig, project["id"], "builtin-110")

    stored = get_project(rig, project["id"])
    assert stored["bpm"] == 90.0
    assert stored["bpm_manual"] is True


def test_deleting_the_asset_that_set_the_bpm_resets_it_to_null(rig):
    project = create_project(rig)
    setter = import_track(rig, project["id"], "builtin-110")
    import_track(rig, project["id"], "builtin-140")
    assert get_project(rig, project["id"])["bpm"] == pytest.approx(110.0, abs=1.5)

    deleted = rig.client.delete(f"/api/media/{setter['id']}")

    assert deleted.status_code == 200
    assert deleted.json() == {"removed_clips": 0}
    assert get_project(rig, project["id"])["bpm"] is None


# --- Heuristic candidates through POST /analyze (R4, R5, R23) ---


def test_scene_change_candidates_are_ranked_non_overlapping_and_repeatable(
    rig, tmp_path
):
    project = create_project(rig)
    set_bpm(rig, project["id"], 120.0)
    # Cuts at 3, 6, ... 18 s; the 2.0 s after each cut moves at its own speed.
    video = make_video(
        tmp_path / "walk.mp4",
        20,
        gray_spans=((3, 6), (9, 12), (15, 18)),
        motion=((3, 6), (6, 12), (9, 4), (12, 16), (15, 20), (18, 8)),
    )
    asset = upload_video(rig, project["id"], video)

    signatures = []
    for _ in range(2):
        analyze(rig, project["id"])
        parts = visual_parts(rig, project["id"], asset["id"])

        assert len(parts) == 4
        scores = [part["score"] for part in parts]
        assert scores == sorted(scores, reverse=True)
        assert scores[0] == 1.0
        assert all(score < 1.0 for score in scores[1:])
        for part in parts:
            assert part["beat_length"] == 4
            assert part["end_sec"] == pytest.approx(part["start_sec"] + 2.0)
            assert part["ai_reason"] == f"Scene change at {part['start_sec']:.1f} s"
        ordered = sorted(parts, key=lambda part: part["start_sec"])
        for earlier, later in zip(ordered, ordered[1:]):
            assert earlier["end_sec"] <= later["start_sec"]
        signatures.append(window_signature(parts))

    assert signatures[0] == signatures[1]
    # The four strongest of the six cuts, strongest first.
    assert [start for start, _, _ in signatures[0]] == [12.0, 6.0, 15.0, 18.0]


def test_motion_candidates_in_a_continuous_shot_are_placed_at_the_peaks(rig, tmp_path):
    project = create_project(rig)
    set_bpm(rig, project["id"], 120.0)
    # No cut; 2.0 s motion peaks from 9, 1, 13 and 5 s, strongest first.
    video = make_video(
        tmp_path / "pan.mp4",
        20,
        motion=((9, 20), (1, 16), (13, 12), (5, 8)),
    )
    asset = upload_video(rig, project["id"], video)

    analyze(rig, project["id"])
    parts = visual_parts(rig, project["id"], asset["id"])

    assert [part["start_sec"] for part in parts] == [9.0, 1.0, 13.0, 5.0]
    assert parts[0]["score"] == 1.0
    assert all(part["score"] < 1.0 for part in parts[1:])
    for part in parts:
        assert part["label"] == "motion"
        assert part["ai_reason"] == f"Motion at {part['start_sec']:.1f} s"
        assert part["end_sec"] == pytest.approx(part["start_sec"] + 2.0)
        assert part["beat_length"] == 4


def test_static_video_gets_one_opening_part_with_no_finding(rig, tmp_path):
    project = create_project(rig)
    set_bpm(rig, project["id"], 120.0)
    asset = upload_video(rig, project["id"], make_video(tmp_path / "wall.mp4", 10))

    analyze(rig, project["id"])
    parts = visual_parts(rig, project["id"], asset["id"])

    assert len(parts) == 1
    assert parts[0]["start_sec"] == 0.0
    assert parts[0]["end_sec"] == pytest.approx(2.0)
    assert parts[0]["score"] == 0.0
    assert parts[0]["ai_reason"] == "No scene change or motion found"


def test_scene_change_near_the_end_is_clamped_into_the_video(rig, tmp_path):
    project = create_project(rig)
    set_bpm(rig, project["id"], 120.0)
    asset = upload_video(
        rig, project["id"], make_video(tmp_path / "end.mp4", 10, gray_spans=((9, 10),))
    )

    analyze(rig, project["id"])
    parts = visual_parts(rig, project["id"], asset["id"])

    assert len(parts) == 1
    assert parts[0]["start_sec"] == pytest.approx(8.0)
    assert parts[0]["end_sec"] == pytest.approx(10.0)
    assert parts[0]["beat_length"] == 4
    assert parts[0]["ai_reason"] == "Scene change at 8.0 s"


def test_analysis_without_a_bpm_completes_with_fixed_two_second_parts(rig, tmp_path):
    project = create_project(rig)
    assert project["bpm"] is None
    video = make_video(tmp_path / "walk.mp4", 10, motion=((3, 20), (7, 12)))
    asset = upload_video(rig, project["id"], video)
    assert get_project(rig, project["id"])["bpm"] is None

    analyze(rig, project["id"])
    parts = visual_parts(rig, project["id"], asset["id"])

    assert parts
    for part in parts:
        assert part["beat_length"] is None
        assert part["end_sec"] == pytest.approx(part["start_sec"] + 2.0)


def test_reanalysis_replaces_every_part_and_keeps_saved_clips(rig, tmp_path):
    project = create_project(rig)
    set_bpm(rig, project["id"], 120.0)
    video = make_video(tmp_path / "pan.mp4", 20, motion=((9, 20), (1, 16), (13, 12)))
    asset = upload_video(rig, project["id"], video)
    analyze(rig, project["id"])
    first = visual_parts(rig, project["id"], asset["id"])
    assert len(first) >= 2
    first_ids = {part["id"] for part in first}
    p1 = first[0]

    clip = {
        "id": "V1",
        "asset_id": asset["id"],
        "part_id": p1["id"],
        "kind": "video",
        "start_sec": 0.0,
        "duration_sec": 2.0,
        "trim_start_sec": 1.5,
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
    saved = rig.client.put(
        f"/api/projects/{project['id']}/composition",
        json={"video_clips": [clip], "audio_clips": []},
    )
    assert saved.status_code == 200

    analyze(rig, project["id"])

    all_parts = rig.client.get(f"/api/projects/{project['id']}/parts").json()
    assert first_ids.isdisjoint({part["id"] for part in all_parts})
    assert all_parts
    (kept,) = rig.client.get(f"/api/projects/{project['id']}/composition").json()[
        "video_clips"
    ]
    assert kept["start_sec"] == 0.0
    assert kept["duration_sec"] == 2.0
    assert kept["trim_start_sec"] == 1.5
    assert kept["part_id"] == p1["id"]
