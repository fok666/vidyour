"""Heuristic fallback candidates: FFmpeg scene and motion passes stubbed by their -vf argument.

The provider's process_runner is replaced by an in-memory stub that returns canned
metadata=print stderr per pass. Candidate selection, window clamping and the
MediaAsset model are real.
"""

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest

from app.models import AIAnalysisResult, MediaAsset
from app.providers.ai.heuristic import HeuristicFallbackProvider

FPS = 10


@dataclass
class VideoStub:
    """One video as FFmpeg would report it.

    cuts are the scene-change times the scene pass reports after frame 0, which is
    the first frame of the stream at stream_start_sec. ydif_at gives the motion
    pass's YDIF for the frame at a time.
    """

    duration_sec: float
    cuts: list[float] = field(default_factory=list)
    ydif_at: Callable[[float], float] = lambda t: 0.0
    stream_start_sec: float = 0.0


def _scene_stderr(video: VideoStub) -> str:
    times = [video.stream_start_sec, *video.cuts]
    return "".join(
        f"[Parsed_metadata_1 @ 0x7f8b1c004a00] frame:{number} pts:{int(t * 15360)} pts_time:{t:g}\n"
        for number, t in enumerate(times)
    )


def _motion_stderr(video: VideoStub) -> str:
    lines = []
    frame = 0
    while True:
        t = round(video.stream_start_sec + frame / FPS, 6)
        if t >= video.duration_sec - 1e-9:
            break
        lines.append(
            f"[Parsed_metadata_1 @ 0x7f8b1c004a00] frame:{frame} pts:{int(t * 15360)} pts_time:{t:g}"
        )
        lines.append(
            f"[Parsed_metadata_2 @ 0x7f8b1c004a00] lavfi.signalstats.YDIF={video.ydif_at(t):g}"
        )
        frame += 1
    return "\n".join(lines) + "\n"


class FakeHeuristicFfmpeg:
    """subprocess.run-compatible stub: the scene pass has select= in -vf, the motion pass does not."""

    def __init__(self, videos: dict[str, VideoStub]) -> None:
        self.videos = videos
        self.calls: list[list[str]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        cmd = [str(part) for part in (args[0] if args else kwargs["args"])]
        self.calls.append(cmd)
        name = Path(cmd[cmd.index("-i") + 1]).name
        video_filter = cmd[cmd.index("-vf") + 1]
        video = self.videos[name]
        stderr = _scene_stderr(video) if "select=" in video_filter else _motion_stderr(video)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=stderr)


def _video(asset_id: str, filename: str, duration_sec: float) -> MediaAsset:
    return MediaAsset(
        id=asset_id,
        project_id="proj-1",
        kind="video",
        source="upload",
        filename=filename,
        local_path=f"assets/{filename}",
        still_path=None,
        thumbnail_path=None,
        duration_sec=duration_sec,
        width=1280,
        height=720,
        fps=30.0,
        has_audio=True,
        bpm=None,
        beat_grid=None,
        metadata={},
        created_at="2026-11-22T10:00:00Z",
    )


def _provider(videos: dict[str, VideoStub]) -> HeuristicFallbackProvider:
    return HeuristicFallbackProvider(process_runner=FakeHeuristicFfmpeg(videos), filesystem=None)


def _steps(*segments: tuple[float, float, float]) -> Callable[[float], float]:
    def ydif_at(t: float) -> float:
        for lo, hi, value in segments:
            if lo <= t < hi:
                return value
        return 0.0

    return ydif_at


def _summary(result: AIAnalysisResult | None) -> list[tuple[float, float, int | None, float, str]]:
    assert isinstance(result, AIAnalysisResult)
    return [
        (m.start_sec, m.end_sec, m.beat_length, m.score, m.reason) for m in result.moments
    ]


def test_heuristic_scene_change_candidate_is_clamped_into_video() -> None:
    # GIVEN a 10.0 s video whose scene pass reports one cut at 9.0 s and whose motion pass is flat
    provider = _provider({"end.mp4": VideoStub(duration_sec=10.0, cuts=[9.0])})
    # WHEN a 120 BPM project is analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-end", "end.mp4", 10.0)], 120.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the single candidate is the cut, moved back so its 4-beat window ends at the video end
    assert _summary(result) == [(8.0, 10.0, 4, 0.0, "Scene change at 8.0 s")]
    assert result.moments[0].label == "scene_change"
    assert result.moments[0].asset_id == "vid-end"


def test_heuristic_null_bpm_offers_motion_windows_with_null_beat_length() -> None:
    # GIVEN a 10.0 s video with no cut, YDIF 20 in [1, 3), 10 in [6, 8) and 0 elsewhere
    provider = _provider(
        {"calm.mp4": VideoStub(duration_sec=10.0, ydif_at=_steps((1.0, 3.0, 20.0), (6.0, 8.0, 10.0)))}
    )
    # WHEN analysed with no BPM
    result = provider.analyze_project_media(
        [_video("vid-calm", "calm.mp4", 10.0)], None, [], "", "seamless_flow"
    )
    # THEN the motion peaks start at 1.0 and 6.0, each a fixed 2.0 s window with no beat length
    assert isinstance(result, AIAnalysisResult)
    assert [m.start_sec for m in result.moments] == [1.0, 6.0]
    assert all(m.beat_length is None for m in result.moments)
    assert all(m.end_sec - m.start_sec == 2.0 for m in result.moments)


def test_heuristic_null_bpm_short_video_is_one_window_of_its_whole_length() -> None:
    # GIVEN a 1.5 s video with no cut and YDIF 0 everywhere
    provider = _provider({"blip.mp4": VideoStub(duration_sec=1.5)})
    # WHEN analysed with no BPM
    result = provider.analyze_project_media(
        [_video("vid-blip", "blip.mp4", 1.5)], None, [], "", "seamless_flow"
    )
    # THEN exactly one moment spans the whole video, with no beat length and the no-motion reason
    assert _summary(result) == [(0.0, 1.5, None, 0.0, "No scene change or motion found")]


def test_heuristic_motion_peaks_are_ranked_by_score_and_non_overlapping() -> None:
    # GIVEN a 20.0 s continuous shot at 120 BPM with no cut and four motion bursts
    provider = _provider(
        {
            "pan.mp4": VideoStub(
                duration_sec=20.0,
                ydif_at=_steps(
                    (9.0, 11.0, 40.0), (1.0, 3.0, 30.0), (13.0, 15.0, 20.0), (5.0, 7.0, 10.0)
                ),
            )
        }
    )
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-pan", "pan.mp4", 20.0)], 120.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the four bursts are the candidates, ranked by their motion relative to the strongest
    assert isinstance(result, AIAnalysisResult)
    assert [m.start_sec for m in result.moments] == [9.0, 1.0, 13.0, 5.0]
    assert [m.end_sec - m.start_sec for m in result.moments] == [2.0, 2.0, 2.0, 2.0]
    assert all(m.beat_length == 4 for m in result.moments)
    assert all(m.label == "motion" for m in result.moments)
    assert [m.reason for m in result.moments] == [
        "Motion at 9.0 s",
        "Motion at 1.0 s",
        "Motion at 13.0 s",
        "Motion at 5.0 s",
    ]
    assert [m.score for m in result.moments] == [1.0, 0.75, 0.5, 0.25]


def test_heuristic_short_video_window_halves_to_two_beats() -> None:
    # GIVEN a 1.5 s video at 120 BPM, shorter than 4 beats, with no cut and YDIF 0 everywhere
    provider = _provider({"short.mp4": VideoStub(duration_sec=1.5)})
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-short", "short.mp4", 1.5)], 120.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the window halves to 2 beats, 1.0 s, at the start of the video
    assert _summary(result) == [(0.0, 1.0, 2, 0.0, "No scene change or motion found")]


def test_heuristic_candidates_do_not_depend_on_result_target() -> None:
    # GIVEN a 10.0 s video with cuts at 2.0 and 6.0 s, YDIF 5 in [2, 4), 30 in [6, 8) and 0 elsewhere
    provider = _provider(
        {
            "run.mp4": VideoStub(
                duration_sec=10.0,
                cuts=[2.0, 6.0],
                ydif_at=_steps((2.0, 4.0, 5.0), (6.0, 8.0, 30.0)),
            )
        }
    )
    assets = [_video("vid-run", "run.mp4", 10.0)]
    expected = [
        (6.0, 8.0, 4, 1.0, "Scene change at 6.0 s"),
        (2.0, 4.0, 4, 5 / 30, "Scene change at 2.0 s"),
    ]
    # WHEN analysed for seamless flow twice and for high energy once
    first = _summary(provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow"))
    second = _summary(provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow"))
    high = _summary(provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "high_energy"))
    # THEN all three return the same two candidates in the same order
    assert first == expected
    assert second == expected
    assert high == expected


def test_heuristic_frame_zero_is_not_a_scene_change_when_stream_starts_late() -> None:
    # GIVEN a 10.0 s static video whose video stream starts at 0.1 s, so the scene pass
    # reports frame 0 at 0.1 s and a cut at 4.0 s, with YDIF 0 from 0.1 s on
    provider = _provider(
        {"phone.mp4": VideoStub(duration_sec=10.0, cuts=[4.0], stream_start_sec=0.1)}
    )
    # WHEN analysed at 120 BPM for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-phone", "phone.mp4", 10.0)], 120.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the only candidate is the cut at 4.0 s; the frame at 0.1 s is not a scene change
    assert _summary(result) == [(4.0, 6.0, 4, 0.0, "Scene change at 4.0 s")]


def test_heuristic_file_metadata_tags_cannot_inject_frame_values() -> None:
    # GIVEN a 3.0 s video whose motion pass has a genuine YDIF burst of 20 in [1, 2) and no cut
    video = VideoStub(duration_sec=3.0, ydif_at=_steps((1.0, 2.0, 20.0)))
    assets = [_video("vid-tags", "tags.mp4", 3.0)]
    baseline = _summary(
        _provider({"tags.mp4": video}).analyze_project_media(
            assets, 120.0, [2, 4, 8], "", "seamless_flow"
        )
    )
    # AND the file's own metadata tags, repeated on stderr by both passes, carry a non-finite
    # YDIF, a malformed pts_time and a pts_time that would collide with a genuine frame
    tag_lines = (
        "    title           : x pts_time:1.0 lavfi.signalstats.YDIF=1e999\n"
        "    comment         : pts_time:1.2.3\n"
    )
    fake = FakeHeuristicFfmpeg({"tags.mp4": video})

    def runner_with_tags(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        completed = fake(*args, **kwargs)
        return subprocess.CompletedProcess(
            completed.args, 0, stdout="", stderr=completed.stderr + tag_lines
        )

    provider = HeuristicFallbackProvider(process_runner=runner_with_tags, filesystem=None)
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN only the genuine candidates are returned, identical to the clean run, with finite scores
    assert baseline
    assert _summary(result) == baseline
    assert isinstance(result, AIAnalysisResult)
    assert all(math.isfinite(m.score) for m in result.moments)
    assert all(math.isfinite(m.start_sec) and math.isfinite(m.end_sec) for m in result.moments)
    assert all("nan" not in m.reason.lower() for m in result.moments)


_UNICODE_LINE_BREAKS = (" ", " ", "\u0085")


def _provider_with_stderr(
    video: VideoStub, *, scene_extra: str = "", motion_extra: str = ""
) -> HeuristicFallbackProvider:
    """Clean FFmpeg stub whose stderr has extra text appended per pass (scene or motion)."""
    fake = FakeHeuristicFfmpeg({"forged.mp4": video})

    def runner(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        completed = fake(*args, **kwargs)
        video_filter = completed.args[completed.args.index("-vf") + 1]
        extra = scene_extra if "select=" in video_filter else motion_extra
        return subprocess.CompletedProcess(
            completed.args, 0, stdout="", stderr=completed.stderr + extra
        )

    return HeuristicFallbackProvider(process_runner=runner, filesystem=None)


@pytest.mark.parametrize("separator", _UNICODE_LINE_BREAKS)
def test_heuristic_forged_filter_lines_behind_unicode_line_breaks_are_not_parsed(
    separator: str,
) -> None:
    # GIVEN a 3.0 s video whose motion pass has a genuine YDIF burst of 20 in [1, 2) and no cut
    video = VideoStub(duration_sec=3.0, ydif_at=_steps((1.0, 2.0, 20.0)))
    assets = [_video("vid-forged", "forged.mp4", 3.0)]
    baseline = _summary(
        _provider({"forged.mp4": video}).analyze_project_media(
            assets, 120.0, [2, 4, 8], "", "seamless_flow"
        )
    )
    # AND a file metadata tag, printed by both passes, whose value hides forged filter lines
    # behind a Unicode line break: a fake scene cut at 1.0 s and a fake YDIF of 1e308
    forged = (
        f"    title           : x{separator}[Parsed_metadata_1 @ 0x1] pts_time:1.0"
        f"{separator}[Parsed_metadata_2 @ 0x1] lavfi.signalstats.YDIF=1e308\n"
    )
    provider = _provider_with_stderr(video, scene_extra=forged, motion_extra=forged)
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN the candidates are identical to the clean run, so the forged text was not parsed
    assert baseline
    assert _summary(result) == baseline
    assert isinstance(result, AIAnalysisResult)
    assert all(math.isfinite(m.score) for m in result.moments)


@pytest.mark.parametrize(
    ("scene_extra", "motion_extra"),
    [
        # YDIF above the 0..255 luma range, at a time inside the video, in the weaker burst
        ("", "[Parsed_metadata_2 @ 0x1] pts_time:4.5 lavfi.signalstats.YDIF=300\n"),
        # pts_time beyond the 6.0 s duration, as a fake scene cut and as a motion frame
        (
            "[Parsed_metadata_1 @ 0x1] pts_time:7.0\n",
            "[Parsed_metadata_2 @ 0x1] pts_time:7.0 lavfi.signalstats.YDIF=20\n",
        ),
    ],
    ids=["ydif_above_255", "pts_beyond_duration"],
)
def test_heuristic_out_of_range_forged_values_are_ignored(
    scene_extra: str, motion_extra: str
) -> None:
    # GIVEN a 6.0 s video with no cut, a genuine YDIF burst of 20 in [1, 2) and a weaker one of 10 in [4, 5)
    video = VideoStub(duration_sec=6.0, ydif_at=_steps((1.0, 2.0, 20.0), (4.0, 5.0, 10.0)))
    assets = [_video("vid-range", "forged.mp4", 6.0)]
    baseline = _summary(
        _provider({"forged.mp4": video}).analyze_project_media(
            assets, 120.0, [2, 4, 8], "", "seamless_flow"
        )
    )
    # WHEN the stderr of each pass also carries the forged out-of-range line
    provider = _provider_with_stderr(
        video, scene_extra=scene_extra, motion_extra=motion_extra
    )
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN the candidate set matches the clean run
    assert baseline
    assert _summary(result) == baseline


def test_heuristic_every_returned_score_is_finite_under_forged_values() -> None:
    # GIVEN a 3.0 s video whose motion pass has a genuine YDIF burst of 20 in [1, 2) and no cut
    video = VideoStub(duration_sec=3.0, ydif_at=_steps((1.0, 2.0, 20.0)))
    assets = [_video("vid-finite", "forged.mp4", 3.0)]
    # AND both passes carry non-finite and overflowing forged YDIF values, some behind a
    # Unicode line break and some on their own lines
    forged_motion = (
        "    title           : x [Parsed_metadata_2 @ 0x1] pts_time:1.5"
        " lavfi.signalstats.YDIF=1e308\n"
        "[Parsed_metadata_2 @ 0x1] pts_time:1.5 lavfi.signalstats.YDIF=inf\n"
        "[Parsed_metadata_2 @ 0x1] pts_time:1.5 lavfi.signalstats.YDIF=nan\n"
        "[Parsed_metadata_2 @ 0x1] pts_time:1.5 lavfi.signalstats.YDIF=1e999\n"
    )
    provider = _provider_with_stderr(
        video,
        scene_extra="[Parsed_metadata_1 @ 0x1] pts_time:2.0 lavfi.signalstats.YDIF=1e308\n",
        motion_extra=forged_motion,
    )
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN every returned score, start and end is a finite number
    assert isinstance(result, AIAnalysisResult)
    assert result.moments
    assert all(math.isfinite(m.score) for m in result.moments)
    assert all(math.isfinite(m.start_sec) and math.isfinite(m.end_sec) for m in result.moments)


def _photo(asset_id: str, filename: str, duration_sec: float) -> MediaAsset:
    return MediaAsset(
        id=asset_id,
        project_id="proj-1",
        kind="photo",
        source="upload",
        filename=filename,
        local_path=f"assets/{filename}",
        still_path=None,
        thumbnail_path=None,
        duration_sec=duration_sec,
        width=1280,
        height=720,
        fps=None,
        has_audio=False,
        bpm=None,
        beat_grid=None,
        metadata={},
        created_at="2026-11-22T10:00:00Z",
    )


def test_heuristic_scene_change_window_is_four_beats_at_non_120_bpm() -> None:
    # GIVEN a 10.0 s video at 90 BPM, where 4 beats is 2.667 s, with a cut at 9.0 s and a flat motion pass
    provider = _provider({"nine.mp4": VideoStub(duration_sec=10.0, cuts=[9.0])})
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-nine", "nine.mp4", 10.0)], 90.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the candidate keeps a 4-beat window sized from 90 BPM, moved back to end at the video end
    assert isinstance(result, AIAnalysisResult)
    assert len(result.moments) == 1
    moment = result.moments[0]
    assert moment.beat_length == 4
    assert moment.end_sec - moment.start_sec == pytest.approx(4 * 60.0 / 90.0)
    assert moment.end_sec == pytest.approx(10.0)
    assert moment.start_sec == pytest.approx(10.0 - 4 * 60.0 / 90.0)


def test_heuristic_short_video_halves_to_one_beat_when_shorter_than_two_beats() -> None:
    # GIVEN a 0.8 s video at 120 BPM, shorter than 2 beats (1.0 s), with no cut and YDIF 0 everywhere
    provider = _provider({"tiny.mp4": VideoStub(duration_sec=0.8)})
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-tiny", "tiny.mp4", 0.8)], 120.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the window halves from 4 to 2 and then to 1 beat, 0.5 s, at the start of the video
    assert _summary(result) == [(0.0, 0.5, 1, 0.0, "No scene change or motion found")]


def test_heuristic_photo_moments_take_beats_by_index_with_photo_label() -> None:
    # GIVEN two 10.0 s photos at 120 BPM and allowed beat lengths [2, 4, 8]
    provider = _provider({})
    assets = [_photo("photo-a", "a.jpg", 10.0), _photo("photo-b", "b.jpg", 10.0)]
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN each photo starts at 0.0 with its indexed beat length (2 beats = 1.0 s, 4 beats = 2.0 s)
    assert isinstance(result, AIAnalysisResult)
    assert [m.asset_id for m in result.moments] == ["photo-a", "photo-b"]
    assert [m.label for m in result.moments] == ["photo", "photo"]
    assert [m.beat_length for m in result.moments] == [2, 4]
    assert [(m.start_sec, m.end_sec) for m in result.moments] == [(0.0, 1.0), (0.0, 2.0)]
    assert [m.score for m in result.moments] == [0.5, 0.5]


def test_heuristic_candidate_window_is_sized_from_project_bpm_when_video_is_longer() -> None:
    # GIVEN a 10.0 s video at 90 BPM, where 4 beats is 2.667 s, with cuts at 3.0 s and 5.2 s
    # and a flat motion pass; the two cuts are 2.2 s apart, closer than one 2.667 s window
    provider = _provider(
        {"long.mp4": VideoStub(duration_sec=10.0, cuts=[3.0, 5.2])}
    )
    # WHEN analysed for seamless flow
    result = provider.analyze_project_media(
        [_video("vid-long", "long.mp4", 10.0)], 90.0, [2, 4, 8], "", "seamless_flow"
    )
    # THEN the 2.667 s window overlaps the second cut, so only the cut at 3.0 s is kept,
    # and its window is 4 beats at 90 BPM, which is 2.667 s long
    assert isinstance(result, AIAnalysisResult)
    assert len(result.moments) == 1
    moment = result.moments[0]
    assert moment.start_sec == pytest.approx(3.0)
    assert moment.end_sec - moment.start_sec == pytest.approx(4 * 60.0 / 90.0)
    assert moment.end_sec == pytest.approx(3.0 + 4 * 60.0 / 90.0)


@pytest.mark.parametrize(
    ("scene_extra", "motion_extra"),
    [
        # a file tag value that ends with a forged scene cut and a forged motion frame
        (
            "    title           : x [Parsed_metadata_1 @ 0x1] pts_time:2.5\n",
            "    title           : x [Parsed_metadata_2 @ 0x1] pts_time:4.5 lavfi.signalstats.YDIF=200\n",
        ),
    ],
    ids=["mid_line_marker_after_tag_text"],
)
def test_heuristic_filter_marker_must_start_the_line(
    scene_extra: str, motion_extra: str
) -> None:
    # GIVEN a 6.0 s video with no cut, a genuine YDIF burst of 20 in [1, 2) and a weaker one of 10 in [4, 5)
    video = VideoStub(duration_sec=6.0, ydif_at=_steps((1.0, 2.0, 20.0), (4.0, 5.0, 10.0)))
    assets = [_video("vid-anchor", "forged.mp4", 6.0)]
    baseline = _summary(
        _provider({"forged.mp4": video}).analyze_project_media(
            assets, 120.0, [2, 4, 8], "", "seamless_flow"
        )
    )
    # WHEN the stderr of each pass carries a filter-looking marker that is preceded by text
    provider = _provider_with_stderr(
        video, scene_extra=scene_extra, motion_extra=motion_extra
    )
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN its numbers create neither a scene cut nor a motion peak: the candidates match the clean run
    assert baseline
    assert _summary(result) == baseline


@pytest.mark.parametrize(
    "malformed_line",
    [
        # pts_time that does not parse as a number, carrying a YDIF that would win at 0.0 s
        "[Parsed_metadata_2 @ 0x1] pts_time:1.2.3 lavfi.signalstats.YDIF=200\n",
        # YDIF that does not parse as a number, at 4.5 s inside the weaker burst
        "[Parsed_metadata_2 @ 0x1] pts_time:4.5 lavfi.signalstats.YDIF=2.0.0\n",
    ],
    ids=["malformed_pts_time", "malformed_ydif"],
)
def test_heuristic_malformed_filter_numbers_skip_the_frame(malformed_line: str) -> None:
    # GIVEN a 6.0 s video with no cut, a genuine YDIF burst of 20 in [1, 2) and a weaker one of 10 in [4, 5)
    video = VideoStub(duration_sec=6.0, ydif_at=_steps((1.0, 2.0, 20.0), (4.0, 5.0, 10.0)))
    assets = [_video("vid-malformed", "forged.mp4", 6.0)]
    baseline = _summary(
        _provider({"forged.mp4": video}).analyze_project_media(
            assets, 120.0, [2, 4, 8], "", "seamless_flow"
        )
    )
    # WHEN a well-formed filter line of the motion pass carries a malformed number
    provider = _provider_with_stderr(video, motion_extra=malformed_line)
    result = provider.analyze_project_media(assets, 120.0, [2, 4, 8], "", "seamless_flow")
    # THEN that frame is skipped, so the candidates and their scores are identical to the clean run
    assert baseline
    assert _summary(result) == baseline
