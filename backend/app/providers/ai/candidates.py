"""Candidate window placement, motion scoring and greedy selection for one video."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import floor
from typing import Literal

CandidateKind = Literal["scene_change", "motion", "none"]

EPS = 1e-6
MOTION_THRESHOLD = 3.0
MAX_CANDIDATES = 4
GRID_STEP_SEC = 0.5


@dataclass(frozen=True)
class Candidate:
    start_sec: float
    score: float
    kind: CandidateKind


class _FrameTable:
    """Frames sorted by time with prefix sums, so a window's mean YDIF is two lookups."""

    def __init__(self, frames: list[tuple[float, float]], duration_sec: float) -> None:
        ordered = sorted((t, y) for t, y in frames if -EPS <= t < duration_sec - EPS)
        self._times = [t for t, _ in ordered]
        self._prefix = [0.0]
        for _, ydif in ordered:
            self._prefix.append(self._prefix[-1] + ydif)

    def mean(self, start: float, end: float, exclude_start: bool = False) -> float:
        if exclude_start:
            lo = bisect_right(self._times, start + EPS)
        else:
            lo = bisect_left(self._times, start - EPS)
        hi = bisect_left(self._times, end - EPS)
        if hi <= lo:
            return 0.0
        return (self._prefix[hi] - self._prefix[lo]) / (hi - lo)


def _grid_starts(duration_sec: float, window_sec: float) -> list[float]:
    last_index = floor((duration_sec - window_sec) / GRID_STEP_SEC + EPS)
    return [k * GRID_STEP_SEC for k in range(last_index + 1)]


def _starts_at_cut(start: float, scene_changes: list[float]) -> bool:
    return any(abs(start - cut) <= EPS for cut in scene_changes)


def _contains_cut(start: float, scene_changes: list[float], window_sec: float) -> bool:
    return any(start + EPS < cut < start + window_sec - EPS for cut in scene_changes)


def _overlaps(first: Candidate, second: Candidate, window_sec: float) -> bool:
    return first.start_sec < second.start_sec + window_sec - EPS and (
        second.start_sec < first.start_sec + window_sec - EPS
    )


def select_candidates(
    frames: list[tuple[float, float]],
    scene_changes: list[float],
    duration_sec: float,
    window_sec: float,
) -> list[Candidate]:
    table = _FrameTable(frames, duration_sec)

    # (start, motion measure, kind) for every candidate window
    windows: list[tuple[float, float, CandidateKind]] = []
    for cut in scene_changes:
        measure = table.mean(cut, cut + window_sec, exclude_start=True)
        windows.append((cut, measure, "scene_change"))

    for start in _grid_starts(duration_sec, window_sec):
        if _starts_at_cut(start, scene_changes) or _contains_cut(start, scene_changes, window_sec):
            continue
        measure = table.mean(start, start + window_sec)
        if measure + EPS >= MOTION_THRESHOLD:
            windows.append((start, measure, "motion"))

    if not windows:
        return [Candidate(0.0, 0.0, "none")]

    largest = max(measure for _, measure, _ in windows)
    scored = [
        Candidate(start, 0.0 if largest <= 0.0 else measure / largest, kind)
        for start, measure, kind in windows
    ]
    scored.sort(key=lambda c: (-c.score, c.start_sec))

    kept: list[Candidate] = []
    for candidate in scored:
        if len(kept) == MAX_CANDIDATES:
            break
        if any(_overlaps(candidate, other, window_sec) for other in kept):
            continue
        kept.append(candidate)
    return kept


def candidate_reason(kind: CandidateKind, start_sec: float) -> str:
    if kind == "scene_change":
        return f"Scene change at {start_sec:.1f} s"
    if kind == "motion":
        return f"Motion at {start_sec:.1f} s"
    return "No scene change or motion found"


def candidate_label(kind: CandidateKind) -> str:
    return "motion" if kind == "motion" else "scene_change"
