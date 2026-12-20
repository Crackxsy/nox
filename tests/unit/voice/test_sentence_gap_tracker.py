"""What the sentence-gap verdict is judged on: recent gaps whose sentence was meant to be ready."""

from __future__ import annotations

from nox.voice.latency import GAP_MAX_AGE_S, GAP_WINDOW, LatencyTracker


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def tracker(clock: Clock) -> LatencyTracker:
    return LatencyTracker(clock=clock)


def test_a_withheld_gap_is_reported_but_not_judged() -> None:
    gaps = tracker(Clock())
    gaps.record_gap(0.0, 0.9, withheld=True)
    gaps.record_gap(0.0, 0.05)

    summary = gaps.summary()

    assert summary.sentence_gaps == 2 and summary.sentence_gaps_withheld == 1
    assert summary.sentence_gap_ms is not None and summary.sentence_gap_ms.p95 == 900.0
    assert summary.judged_gaps == 1
    assert summary.judged_gap_ms is not None and summary.judged_gap_ms.p95 == 50.0
    assert summary.sentence_gap_ok is True


def test_old_gaps_no_longer_count_towards_the_verdict() -> None:
    clock = Clock()
    gaps = tracker(clock)
    for _ in range(10):
        gaps.record_gap(0.0, 0.5)  # a bad stretch

    clock.now += GAP_MAX_AGE_S - 1.0
    assert gaps.summary().judged_gaps == 10 and gaps.summary().sentence_gap_ok is False

    clock.now += 2.0
    summary = gaps.summary()
    assert summary.judged_gaps == 0 and summary.sentence_gap_ok is None
    assert summary.sentence_gaps == 10  # still shown, no longer held against the machine


def test_only_the_newest_gaps_are_kept() -> None:
    gaps = tracker(Clock())
    for index in range(GAP_WINDOW + 20):
        gaps.record_gap(0.0, 0.001 * index)

    assert gaps.summary().sentence_gaps == GAP_WINDOW


def test_the_age_limit_is_ten_minutes() -> None:
    assert GAP_MAX_AGE_S == 600.0
