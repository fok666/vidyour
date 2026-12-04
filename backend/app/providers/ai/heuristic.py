"""Deterministic local analysis provider interface."""

import math
import re
import subprocess
from itertools import combinations
from typing import Any, Callable

from app.models import AIAnalysisResult, AIMoment, MediaAsset
from app.providers.ai.base import beats_to_seconds
from app.providers.ai.candidates import candidate_label, candidate_reason, select_candidates
from app.services.scene_extractor import NULL_BPM_WINDOW_SEC, clamp_moment_to_asset

# Only the lines printed by FFmpeg's own filters (metadata=print, showinfo) carry frame
# data. Anything else on stderr, such as the uploaded file's metadata tags, is ignored.
_FILTER_LINE = re.compile(r"^\[Parsed_(?:metadata|showinfo)_\d+ @ 0x[0-9a-fA-F]+\] (.*)$")
_PTS_TIME = re.compile(r"pts_time:([\d.]+)")
_MEAN_Y = re.compile(r"mean:\[([\d.]+)")
_STDEV_Y = re.compile(r"stdev:\[([\d.]+)")
_SIGNALSTAT = re.compile(r"lavfi\.signalstats\.(YAVG|YDIF)=([\d.]+)")
_YDIF = re.compile(r"lavfi\.signalstats\.YDIF=([\d.eE+-]+)")
_SCENE_FILTER = "select='gt(scene,0.28)+eq(n,0)',signalstats,metadata=print,showinfo"
_MOTION_FILTER = "signalstats,metadata=print"
_CANDIDATE_BEATS = 4
# Luminance is scaled by 255 and contrast (a variance) by 255**2, so each term is 0..1.
_SIGNATURE_SCALES = (255.0, 255.0**2)
# Luma values (YAVG, YDIF, mean, stdev) live on the 0..255 scale. Bounding them keeps the
# motion prefix sums and the contrast square finite, whatever a file's metadata claims.
_LUMA_MAX = 255.0
# Used as the time limit for a video whose duration is unknown, so a time is still bounded.
_MAX_PTS_SEC = 1e6


def _signature_distance(
    first: tuple[float, float], second: tuple[float, float]
) -> float:
    """Normalised distance between two visual signatures (mean luminance, mean contrast)."""
    return sum(
        abs(a - b) / scale
        for a, b, scale in zip(first, second, _SIGNATURE_SCALES)
    )


def _filter_messages(stderr: str) -> list[str]:
    """Message bodies of the FFmpeg filter lines in stderr, in order.

    Only '\\n' ends a line: str.splitlines() also breaks on U+2028, U+2029 and U+0085, which
    a file's metadata tag can carry, so it could forge a filter line inside a tag value.
    """
    messages: list[str] = []
    for line in stderr.split("\n"):
        match = _FILTER_LINE.match(line)
        if match:
            messages.append(match.group(1))
    return messages


def _bounded(text: str, low: float, high: float) -> float | None:
    """Parse a number, or return None when it is malformed, non-finite or outside [low, high]."""
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value) or not low <= value <= high:
        return None
    return value


def _time_limit(duration_sec: float) -> float:
    """Largest pts_time accepted for a video: its duration, or a generous cap if unknown."""
    return duration_sec if duration_sec > 0 else _MAX_PTS_SEC


class HeuristicFallbackProvider:
    name = "local"

    def __init__(
        self,
        scene_detector: Callable[..., Any] | None = None,
        media_probe: Any = None,
        process_runner: Callable[..., Any] | None = None,
        filesystem: Any = None,
    ) -> None:
        self.scene_detector = scene_detector
        self.media_probe = media_probe
        self.process_runner = process_runner
        self.filesystem = filesystem

    def _run_ffmpeg(self, asset: MediaAsset, video_filter: str) -> str:
        run = self.process_runner or subprocess.run
        completed = run(
            ["ffmpeg", "-hide_banner", "-i", asset.local_path,
             "-vf", video_filter, "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        return completed.stderr or ""

    @staticmethod
    def _scene_cuts(scene_stderr: str, time_limit: float) -> list[float]:
        # The scene pass reports frame 0 first (eq(n,0)); it is dropped by its index.
        times: list[float] = []
        for message in _filter_messages(scene_stderr):
            pts = _PTS_TIME.search(message)
            timestamp = _bounded(pts.group(1), 0.0, time_limit) if pts else None
            if timestamp is not None:
                times.append(timestamp)
        return list(dict.fromkeys(times))[1:]

    @classmethod
    def _scene_frames(
        cls, scene_stderr: str, time_limit: float
    ) -> list[tuple[float, float, float, float]]:
        frames: dict[float, dict[str, float]] = {}
        current_time: float | None = None
        for line in _filter_messages(scene_stderr):
            pts = _PTS_TIME.search(line)
            if pts:
                current_time = _bounded(pts.group(1), 0.0, time_limit)
            if current_time is None:
                continue
            frame = frames.setdefault(current_time, {})
            mean, stdev, signalstat = (
                _MEAN_Y.search(line),
                _STDEV_Y.search(line),
                _SIGNALSTAT.search(line),
            )
            if mean and (value := _bounded(mean.group(1), 0.0, _LUMA_MAX)) is not None:
                frame["luminance"] = value
            if stdev and (value := _bounded(stdev.group(1), 0.0, _LUMA_MAX)) is not None:
                frame["contrast"] = value ** 2
            if signalstat and (
                value := _bounded(signalstat.group(2), 0.0, _LUMA_MAX)
            ) is not None:
                key = signalstat.group(1)
                frame["luminance" if key == "YAVG" else "activity"] = value

        ordered = sorted(frames.items())
        parsed: list[tuple[float, float, float, float]] = []
        previous_luminance: float | None = None
        for timestamp, features in ordered:
            luminance = features.get("luminance", 0.0)
            contrast = features.get("contrast", 0.0)
            activity = features.get("activity", 0.0)
            if not activity and previous_luminance is not None:
                activity = abs(luminance - previous_luminance)
            parsed.append((timestamp, luminance, contrast, activity))
            previous_luminance = luminance
        return parsed

    def _motion_frames(self, asset: MediaAsset) -> list[tuple[float, float]]:
        frames: list[tuple[float, float]] = []
        current_time: float | None = None
        time_limit = _time_limit(asset.duration_sec or 0.0)
        for line in _filter_messages(self._run_ffmpeg(asset, _MOTION_FILTER)):
            pts = _PTS_TIME.search(line)
            if pts:
                current_time = _bounded(pts.group(1), 0.0, time_limit)
            ydif = _YDIF.search(line)
            if ydif and current_time is not None:
                motion = _bounded(ydif.group(1), 0.0, _LUMA_MAX)
                if motion is not None:
                    frames.append((current_time, motion))
        return frames

    def _video_moments(
        self, asset: MediaAsset, bpm: float | None, scene_stderr: str, effect: str
    ) -> list[AIMoment]:
        duration = asset.duration_sec or 0.0
        window = clamp_moment_to_asset(0.0, _CANDIDATE_BEATS, bpm, duration)
        window_sec = window.end_sec - window.start_sec
        picks = select_candidates(
            self._motion_frames(asset),
            self._scene_cuts(scene_stderr, _time_limit(duration)),
            duration,
            window_sec,
        )
        moments: list[AIMoment] = []
        for pick in picks:
            placed = clamp_moment_to_asset(pick.start_sec, window.beat_length, bpm, duration)
            moments.append(
                AIMoment(
                    asset_id=asset.id,
                    start_sec=placed.start_sec,
                    end_sec=placed.end_sec,
                    beat_length=placed.beat_length,
                    label=candidate_label(pick.kind),
                    # A non-finite score would break the stored NOT NULL score and JSON output.
                    score=pick.score if math.isfinite(pick.score) else 0.0,
                    reason=candidate_reason(pick.kind, placed.start_sec),
                    suggested_effect=effect,
                )
            )
        return moments

    def analyze_project_media(
        self,
        assets: list[MediaAsset],
        bpm: float | None,
        allowed_beat_lengths: list[int],
        ai_context: str,
        result_target: str,
    ) -> AIAnalysisResult | None:
        effect = "crossfade" if result_target == "seamless_flow" else "cut"
        moments: list[AIMoment] = []
        visual_signatures: dict[str, tuple[float, float]] = {}
        for index, asset in enumerate(assets):
            if asset.kind == "video":
                scene_stderr = self._run_ffmpeg(asset, _SCENE_FILTER)
                frames = self._scene_frames(scene_stderr, _time_limit(asset.duration_sec or 0.0))
                if frames:
                    visual_signatures[asset.id] = (
                        sum(frame[1] for frame in frames) / len(frames),
                        sum(frame[2] for frame in frames) / len(frames),
                    )
                moments.extend(self._video_moments(asset, bpm, scene_stderr, effect))
                continue
            beats = (
                allowed_beat_lengths[index % len(allowed_beat_lengths)]
                if bpm is not None and allowed_beat_lengths
                else None
            )
            end = beats_to_seconds(beats, bpm) if beats else NULL_BPM_WINDOW_SEC
            if asset.duration_sec:
                end = min(end, asset.duration_sec)
            moments.append(
                AIMoment(
                    asset_id=asset.id, start_sec=0.0, end_sec=end, beat_length=beats,
                    label="photo", score=0.5, reason="Local scene-change heuristic",
                    suggested_effect=effect,
                )
            )
        sequence = [asset.id for asset in assets]
        if result_target == "perfect_loop" and len(visual_signatures) >= 2:
            first, last = min(
                combinations(visual_signatures, 2),
                key=lambda pair: _signature_distance(
                    visual_signatures[pair[0]], visual_signatures[pair[1]]
                ),
            )
            sequence = [first] + [a for a in sequence if a not in (first, last)] + [last]
        return AIAnalysisResult(moments=moments, suggested_sequence=sequence)
