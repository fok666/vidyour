"""Candidate placement, motion scoring and greedy selection on synthetic frame lists (no FFmpeg)."""

from collections.abc import Callable

import pytest

from app.providers.ai.candidates import (
    Candidate,
    candidate_label,
    candidate_reason,
    select_candidates,
)

FPS = 10
WINDOW_SEC = 2.0


def _frame_grid(duration_sec: float, value_at: Callable[[int], float]) -> list[tuple[float, float]]:
    """Frames at k / 10 s for every k in the video; value_at takes the frame index k."""
    return [(k / FPS, value_at(k)) for k in range(round(duration_sec * FPS))]


def _overlaps(first: Candidate, second: Candidate) -> bool:
    return first.start_sec < second.start_sec + WINDOW_SEC and second.start_sec < (
        first.start_sec + WINDOW_SEC
    )


def test_scene_change_windows_are_ranked_by_motion_and_non_overlapping() -> None:
    # GIVEN a 20.0 s video at 10 fps with cuts at 3, 6, 9, 12, 15 and 18 s
    cuts = {30: 10.0, 60: 20.0, 90: 30.0, 120: 40.0, 150: 50.0, 180: 60.0}

    def value_at(k: int) -> float:
        for cut_k, other in cuts.items():
            if k == cut_k:
                return 60.0
            if cut_k < k < cut_k + 20:
                return other
        return 0.0

    frames = _frame_grid(20.0, value_at)
    scene_changes = [3.0, 6.0, 9.0, 12.0, 15.0, 18.0]

    # WHEN
    result = select_candidates(frames, scene_changes, 20.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.kind) for c in result] == [
        (18.0, "scene_change"),
        (15.0, "scene_change"),
        (12.0, "scene_change"),
        (9.0, "scene_change"),
    ]
    assert [c.score for c in result] == pytest.approx([1.0, 50 / 60, 40 / 60, 30 / 60], abs=1e-6)
    for index, first in enumerate(result):
        for second in result[index + 1 :]:
            assert not _overlaps(first, second)


def test_motion_windows_are_ranked_by_score_when_no_scene_change() -> None:
    # GIVEN a 20.0 s video at 10 fps with no scene change and four motion blocks
    def value_at(k: int) -> float:
        if 90 <= k < 110:
            return 40.0
        if 10 <= k < 30:
            return 30.0
        if 130 <= k < 150:
            return 20.0
        if 50 <= k < 70:
            return 10.0
        return 0.0

    frames = _frame_grid(20.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 20.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.kind) for c in result] == [
        (9.0, "motion"),
        (1.0, "motion"),
        (13.0, "motion"),
        (5.0, "motion"),
    ]
    assert [c.score for c in result] == pytest.approx([1.0, 0.75, 0.5, 0.25], abs=1e-6)


def test_static_video_without_motion_or_scene_change_returns_none_candidate() -> None:
    # GIVEN a 10.0 s static video at 10 fps with no scene change and every frame at YDIF 0.5
    frames = _frame_grid(10.0, lambda _k: 0.5)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(0.0, 0.0, "none")]


def test_scene_change_past_the_video_end_is_kept_as_placed_with_zero_score() -> None:
    # GIVEN a 10.0 s video at 10 fps whose only scene change is at 9.0 s, all frames at YDIF 0
    frames = _frame_grid(10.0, lambda _k: 0.0)

    # WHEN
    result = select_candidates(frames, [9.0], 10.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(9.0, 0.0, "scene_change")]


def test_motion_window_containing_a_cut_is_excluded_and_touching_windows_are_kept() -> None:
    # GIVEN a 10.0 s video at 10 fps with a cut at 4.0 s (YDIF 80), YDIF 20 in [3.0, 6.0)
    def value_at(k: int) -> float:
        if k == 40:
            return 80.0
        if 30 <= k < 60:
            return 20.0
        return 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [4.0], 10.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.kind) for c in result] == [
        (4.0, "scene_change"),
        (2.0, "motion"),
    ]
    assert [c.score for c in result] == pytest.approx([1.0, 0.5], abs=1e-6)


def test_single_motion_peak_at_exact_threshold_is_selected() -> None:
    # GIVEN a 10.0 s video at 10 fps with no scene change, YDIF exactly 3.0 in [2.0, 4.0)
    def value_at(k: int) -> float:
        return 3.0 if 20 <= k < 40 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(2.0, 1.0, "motion")]


@pytest.mark.parametrize(
    ("kind", "start_sec", "expected"),
    [
        ("scene_change", 8.0, "Scene change at 8.0 s"),
        ("motion", 4.5, "Motion at 4.5 s"),
        ("none", 0.0, "No scene change or motion found"),
    ],
)
def test_candidate_reason_names_kind_and_start(kind: str, start_sec: float, expected: str) -> None:
    # GIVEN a candidate kind and start (parametrised)

    # WHEN
    reason = candidate_reason(kind, start_sec)  # type: ignore[arg-type]

    # THEN
    assert reason == expected


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("motion", "motion"),
        ("scene_change", "scene_change"),
        ("none", "scene_change"),
    ],
)
def test_candidate_label_is_motion_for_motion_and_scene_change_otherwise(
    kind: str, expected: str,
) -> None:
    # GIVEN a candidate kind (parametrised)

    # WHEN
    label = candidate_label(kind)  # type: ignore[arg-type]

    # THEN
    assert label == expected


def test_equal_scores_keep_the_earlier_start_first() -> None:
    # GIVEN a 20.0 s video at 10 fps: a motion block of YDIF 4.0 in [1.0, 3.0) and a cut at 9.0 s
    # followed by YDIF 4.0 in (9.0, 11.0), so the motion window at 1.0 and the cut both score 1.0
    def value_at(k: int) -> float:
        if 10 <= k < 30 or 91 <= k < 110:
            return 4.0
        return 0.0

    frames = _frame_grid(20.0, value_at)

    # WHEN
    result = select_candidates(frames, [9.0], 20.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.score, c.kind) for c in result] == [
        (1.0, 1.0, "motion"),
        (9.0, 1.0, "scene_change"),
    ]


def test_scene_change_touching_a_kept_window_is_kept() -> None:
    # GIVEN a 10.0 s video at 10 fps with cuts at 2.0 and 4.0 s; YDIF 2.0 in (2.0, 4.0)
    # and YDIF 1.0 in (4.0, 6.0), so the cut at 2.0 scores 1.0 and the cut at 4.0 scores 0.5
    def value_at(k: int) -> float:
        if 21 <= k < 40:
            return 2.0
        if 41 <= k < 60:
            return 1.0
        return 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [2.0, 4.0], 10.0, WINDOW_SEC)

    # THEN the window at 4.0 only touches the kept window at 2.0, so it is kept
    assert [(c.start_sec, c.score, c.kind) for c in result] == [
        (2.0, 1.0, "scene_change"),
        (4.0, 0.5, "scene_change"),
    ]


def test_scene_change_inside_a_kept_window_is_dropped() -> None:
    # GIVEN a 10.0 s video at 10 fps with cuts at 2.0 and 3.0 s; YDIF 2.0 in [2.0, 5.0)
    # so both windows measure 2.0 and the one at 3.0 overlaps the one at 2.0
    def value_at(k: int) -> float:
        return 2.0 if 21 <= k < 50 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [2.0, 3.0], 10.0, WINDOW_SEC)

    # THEN
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(2.0, 1.0, "scene_change")]


def test_frames_outside_the_video_are_ignored_when_measuring_a_window() -> None:
    # GIVEN a 10.0 s video at 10 fps with YDIF 0 on every in-video frame, plus two frames
    # past the end (10.0 s and 10.5 s) at YDIF 6.0 that must not count
    frames = _frame_grid(10.0, lambda _k: 0.0)
    frames += [(10.0, 6.0), (10.5, 6.0)]

    # WHEN a cut at 9.0 s would otherwise measure its window [9.0, 11.0) over those frames
    result = select_candidates(frames, [9.0], 10.0, WINDOW_SEC)

    # THEN only in-video frames count, so the window measures 0.0
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(9.0, 0.0, "scene_change")]


def test_window_with_no_in_video_frames_scores_zero() -> None:
    # GIVEN a 10.0 s video at 10 fps with a motion block of YDIF 4.0 in [1.0, 3.0)
    # and a cut at 9.9 s whose window (9.9, 11.9) holds no in-video frame
    def value_at(k: int) -> float:
        return 4.0 if 10 <= k < 30 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [9.9], 10.0, WINDOW_SEC)

    # THEN the empty window scores 0.0 against the motion window's 4.0
    assert [(c.start_sec, c.score, c.kind) for c in result] == [
        (1.0, 1.0, "motion"),
        (9.9, 0.0, "scene_change"),
    ]


def test_motion_window_at_zero_is_kept_on_the_grid() -> None:
    # GIVEN a 10.0 s video at 10 fps with YDIF 4.0 in [0.0, 2.0) and 0 elsewhere
    def value_at(k: int) -> float:
        return 4.0 if k < 20 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN the window starting at 0.0 is the best and is kept
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(0.0, 1.0, "motion")]


def test_motion_window_ending_exactly_at_the_video_end_is_kept() -> None:
    # GIVEN a 10.0 s video at 10 fps with YDIF 4.0 in [8.5, 10.0) and 0 elsewhere
    # so the window [8.0, 10.0), which ends exactly at the video end, measures 3.0
    def value_at(k: int) -> float:
        return 4.0 if k >= 85 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN only the real final window is considered; no window starts past the end
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(8.0, 1.0, "motion")]


def test_motion_peak_on_a_half_second_offset_is_found() -> None:
    # GIVEN a 10.0 s video at 10 fps with YDIF 4.0 in [0.5, 2.5) and 0 elsewhere;
    # a 1.0 s grid would only see windows at 0.0 and 1.0, each with 3.0
    def value_at(k: int) -> float:
        return 4.0 if 5 <= k < 25 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN the window at 0.5 measures 4.0 and wins
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(0.5, 1.0, "motion")]


@pytest.mark.parametrize("ydif", [2.5, 2.9])
def test_motion_window_below_threshold_is_rejected(ydif: float) -> None:
    # GIVEN a 10.0 s video at 10 fps with no scene change and YDIF {ydif} in [2.0, 4.0)
    def value_at(k: int) -> float:
        return ydif if 20 <= k < 40 else 0.0

    frames = _frame_grid(10.0, value_at)

    # WHEN
    result = select_candidates(frames, [], 10.0, WINDOW_SEC)

    # THEN no window reaches the 3.0 threshold, so the none candidate is returned
    assert [(c.start_sec, c.score, c.kind) for c in result] == [(0.0, 0.0, "none")]
