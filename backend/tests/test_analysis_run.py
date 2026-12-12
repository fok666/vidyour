"""run_analysis and the parts listing: one part per moment, BPM None, and replacement of old parts."""

import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.analysis import create_analysis_router
from app.api.compositions import create_compositions_router
from app.config import Settings
from app.db import Database
from app.jobs import JobManager
from app.models import (
    AIAnalysisResult,
    AIMoment,
    Composition,
    DetectedPart,
    MediaAsset,
    TimelineVisualClip,
)

FIXED_NOW = "2026-01-01T00:00:00+00:00"


class _Runtime:
    def __init__(
        self, tmp_path: Path, clock_value: str = FIXED_NOW, **settings_overrides
    ) -> None:
        self.settings = Settings(
            _env_file=None, data_dir=tmp_path / "analysis-data", **settings_overrides
        )
        self.settings.ensure_data_dirs()
        self.repository = Database(
            lambda: sqlite3.connect(tmp_path / "analysis-run.sqlite3"),
            clock=lambda: clock_value,
        )
        self.repository.init_db()
        self.job_manager = JobManager(
            max_workers=1,
            data_dir=self.settings.data_dir,
            repository=self.repository,
        )

    def close(self) -> None:
        self.job_manager.shutdown()


class _RecordingProvider:
    def __init__(self, moments: list[AIMoment]) -> None:
        self.moments = moments
        self.calls: list[dict] = []

    def analyze_project_media(self, assets, bpm, allowed_lengths, ai_context, result_target):
        self.calls.append({"bpm": bpm, "allowed_lengths": allowed_lengths})
        return AIAnalysisResult(moments=self.moments, suggested_sequence=[])


class _RecordingSceneExtractor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def extract_visual_part(self, asset, moment, bpm, *, data_dir):
        self.calls.append({"bpm": bpm, "asset_id": asset.id, "start_sec": moment.start_sec})
        return DetectedPart(
            id=f"{asset.id}-part-{1000 - moment.start_sec:010.3f}",
            project_id=asset.project_id,
            asset_id=asset.id,
            part_type="visual_moment",
            start_sec=moment.start_sec,
            end_sec=moment.end_sec,
            beat_length=moment.beat_length,
            label=moment.label,
            score=moment.score,
            ai_reason=moment.reason,
            suggested_effect="none",
            clip_path=asset.local_path,
            thumbnail_path=None,
            created_at=FIXED_NOW,
        )


def _video(project_id: str, asset_id: str = "walk") -> MediaAsset:
    return MediaAsset(
        id=asset_id,
        project_id=project_id,
        kind="video",
        source="upload",
        filename="walk.mp4",
        local_path=f"media/{asset_id}.mp4",
        still_path=None,
        thumbnail_path=None,
        duration_sec=10.0,
        width=320,
        height=240,
        fps=24.0,
        has_audio=False,
        bpm=None,
        beat_grid=None,
        metadata={},
        created_at=FIXED_NOW,
    )


def _moment(asset_id: str, start_sec: float, score: float) -> AIMoment:
    return AIMoment(
        asset_id=asset_id,
        start_sec=start_sec,
        end_sec=start_sec + 2.0,
        beat_length=None,
        label="Moment",
        score=score,
        reason="Test moment",
        suggested_effect="none",
    )


def _client(runtime: _Runtime, provider, extractor) -> TestClient:
    application = FastAPI()
    application.include_router(
        create_analysis_router(
            repository=runtime.repository,
            job_manager=runtime.job_manager,
            analyzer=object(),
            scene_extractor=extractor,
            providers=provider,
            app_settings=runtime.settings,
        ),
        prefix="/api",
    )
    application.include_router(
        create_compositions_router(
            repository=runtime.repository,
            app_settings=runtime.settings,
        ),
        prefix="/api",
    )
    return TestClient(application)


def test_analysis_lists_one_visual_part_per_moment_ordered_by_score(tmp_path):
    runtime = _Runtime(tmp_path)
    try:
        project = runtime.repository.create_project("Every moment")
        runtime.repository.update_project(project.id, bpm=120.0)
        runtime.repository.create_media_asset(_video(project.id, "walk"))
        provider = _RecordingProvider(
            [
                _moment("walk", 13.0, 0.5),
                _moment("walk", 9.0, 1.0),
                _moment("walk", 1.0, 0.5),
            ]
        )
        extractor = _RecordingSceneExtractor()

        with _client(runtime, provider, extractor) as client:
            started = client.post(f"/api/projects/{project.id}/analyze")
            assert started.status_code == 200
            job = runtime.job_manager.wait(started.json()["id"], timeout=5)
            parts = client.get(f"/api/projects/{project.id}/parts").json()
    finally:
        runtime.close()

    visual = [part for part in parts if part["asset_id"] == "walk"]
    assert job is not None
    assert job.status == "completed"
    assert len(visual) == 3
    assert [part["start_sec"] for part in visual] == [9.0, 1.0, 13.0]
    assert [part["score"] for part in visual] == [1.0, 0.5, 0.5]


def test_reanalysis_replaces_old_parts_and_keeps_composition_clips(tmp_path):
    runtime = _Runtime(tmp_path)
    try:
        project = runtime.repository.create_project("Re-analysis")
        runtime.repository.update_project(project.id, bpm=120.0)
        runtime.repository.create_media_asset(_video(project.id, "walk"))
        for part_id, start in (("P1", 3.0), ("P2", 7.0)):
            runtime.repository.create_detected_part(
                DetectedPart(
                    id=part_id,
                    project_id=project.id,
                    asset_id="walk",
                    part_type="visual_moment",
                    start_sec=start,
                    end_sec=start + 2.0,
                    beat_length=None,
                    label="Old",
                    score=0.1,
                    ai_reason="Earlier analysis",
                    suggested_effect="none",
                    clip_path="media/walk.mp4",
                    thumbnail_path=None,
                    created_at=FIXED_NOW,
                )
            )
        runtime.repository.save_composition(
            Composition(
                project_id=project.id,
                snap_subdivision="beat",
                video_clips=[
                    TimelineVisualClip(
                        id="clip-1",
                        asset_id="walk",
                        part_id="P1",
                        kind="video",
                        start_sec=0.0,
                        duration_sec=2.0,
                        trim_start_sec=1.5,
                        transition_in="none",
                        ken_burns="none",
                        color_preset="original",
                        muted=False,
                        fade_in_sec=0.0,
                        fade_out_sec=0.0,
                    )
                ],
                audio_clips=[],
                updated_at=FIXED_NOW,
            )
        )
        provider = _RecordingProvider(
            [_moment("walk", 1.0, 1.0), _moment("walk", 5.0, 0.5)]
        )
        extractor = _RecordingSceneExtractor()

        with _client(runtime, provider, extractor) as client:
            started = client.post(f"/api/projects/{project.id}/analyze")
            assert started.status_code == 200
            job = runtime.job_manager.wait(started.json()["id"], timeout=5)
            parts = client.get(f"/api/projects/{project.id}/parts").json()
            composition = client.get(f"/api/projects/{project.id}/composition").json()
    finally:
        runtime.close()

    assert job is not None
    assert job.status == "completed"
    assert [(part["start_sec"], part["score"]) for part in parts] == [
        (1.0, 1.0),
        (5.0, 0.5),
    ]
    assert "P1" not in {part["id"] for part in parts}
    assert "P2" not in {part["id"] for part in parts}
    assert [
        (clip["start_sec"], clip["duration_sec"], clip["trim_start_sec"], clip["part_id"])
        for clip in composition["video_clips"]
    ] == [(0.0, 2.0, 1.5, "P1")]


def test_analysis_without_bpm_gives_provider_and_extractor_no_bpm(tmp_path):
    runtime = _Runtime(tmp_path)
    try:
        project = runtime.repository.create_project("No BPM")
        assert project.bpm is None
        runtime.repository.create_media_asset(_video(project.id, "walk"))
        provider = _RecordingProvider([_moment("walk", 1.0, 1.0)])
        extractor = _RecordingSceneExtractor()

        job = None
        error = None
        try:
            with _client(runtime, provider, extractor) as client:
                started = client.post(f"/api/projects/{project.id}/analyze")
                assert started.status_code == 200
                job = runtime.job_manager.wait(started.json()["id"], timeout=5)
        except Exception as exc:  # the defect surfaces as a failed job, not a 500
            error = exc
    finally:
        runtime.close()

    assert error is None, f"analysis refused: {error}"
    assert job is not None
    assert job.status == "completed"
    assert provider.calls == [{"bpm": None, "allowed_lengths": []}]
    assert [call["bpm"] for call in extractor.calls] == [None]


def _analyze_to_the_end(runtime: _Runtime, project_id: str, provider):
    extractor = _RecordingSceneExtractor()
    with _client(runtime, provider, extractor) as client:
        started = client.post(f"/api/projects/{project_id}/analyze")
        assert started.status_code == 200
        return runtime.job_manager.wait(started.json()["id"], timeout=5)


def test_analysis_result_names_local_when_gemini_is_requested_without_a_key(tmp_path):
    runtime = _Runtime(tmp_path, ai_provider="gemini", gemini_api_key="")
    try:
        project = runtime.repository.create_project("Gemini without key")
        runtime.repository.update_project(project.id, bpm=120.0)
        runtime.repository.create_media_asset(_video(project.id, "walk"))
        provider = _RecordingProvider([_moment("walk", 1.0, 1.0)])

        job = _analyze_to_the_end(runtime, project.id, provider)
    finally:
        runtime.close()

    assert job is not None
    assert job.status == "completed"
    result = job.result
    assert result.get("ai_provider") == "local"
    assert result.get("visual_parts") == 1
    assert result.get("audio_parts") == 0
    assert len(result.get("part_ids")) == 1
    assert isinstance(result.get("suggested_sequence"), list)


def test_analysis_result_names_gemini_when_auto_has_a_gemini_key(tmp_path):
    runtime = _Runtime(tmp_path, ai_provider="auto", gemini_api_key="gk")
    try:
        project = runtime.repository.create_project("Auto with key")
        runtime.repository.update_project(project.id, bpm=120.0)
        runtime.repository.create_media_asset(_video(project.id, "walk"))
        provider = _RecordingProvider([_moment("walk", 1.0, 1.0)])

        job = _analyze_to_the_end(runtime, project.id, provider)
    finally:
        runtime.close()

    assert job is not None
    assert job.status == "completed"
    assert job.result.get("ai_provider") == "gemini"
