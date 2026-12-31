"""The queue benchmark: equal runs, no lost pull request, and metrics that a person can check."""

from __future__ import annotations

import json
import os
from dataclasses import replace

import pytest
import queue_benchmark
from queue_benchmark import (
    LINGER_SECONDS,
    WORKLOADS,
    Workload,
    nearest_rank,
    report,
    simulate,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
BURSTY, SPLIT, PRIORITY, RECOVERY = WORKLOADS[1:]


@pytest.fixture(autouse=True)
def quick_saves(monkeypatch):
    """A slow disk must not slow the tests down."""
    monkeypatch.setattr(os, "fsync", lambda _: None)


def test_two_runs_print_the_same_bytes_and_merge_everything():
    text = report()
    assert text == report()
    rows = [json.loads(line) for line in text.splitlines()]
    assert [(row["workload"], row["linger_seconds"], row["merged"]) for row in rows] == [
        (workload.name, linger, len(workload.arrivals) - len(workload.bad)) for workload in WORKLOADS for linger in LINGER_SECONDS]


def presets(**changes):
    return [simulate(replace(BURSTY, **changes), linger) | {"linger_seconds": None} for linger in LINGER_SECONDS]


def test_a_linger_puts_the_bursts_in_fewer_batches():
    """After a merge some are ready, and the review of the next one ends before the next pass: a linger takes it too.

    15, 30 and 60 all wait for one pass of 60 seconds. With shorter intervals they differ.
    """
    none, *some = presets()
    assert some == [some[0]] * 3 and some[0]["batches"] < none["batches"]
    assert (some[0]["latency_p50_s"], some[0]["latency_p95_s"]) == (855, 1185)  # the maximum is 1230
    assert len({str(row) for row in presets(interval=10)}) == 4


def metrics(**times):
    return tuple(simulate(Workload("tiny", 60, **times), 0).values())[2:]


def test_the_metrics_of_a_batch_and_of_one_that_lands_alone():
    """The first arrival is at 600, and all times here count from it.

    1 is ready at 100, and 2 at 120, when its narrow run ends. Their batch opens at 120 and merges at 420: 320 and 300 seconds.

    3 is ready at 230. The pass at 480 finds it alone on an old base: it refreshes the branch, and the mark replaces the
    new narrow run at once. The full run ends at 720, so 3 merges after 490 seconds.
    CI ran 60 + 120 + 60 + 300 + 240 = 780 seconds, so 4.333 minutes for each. 3 merges in 720 seconds are 15 per hour.
    """
    assert metrics(arrivals=(600, 600, 630), review=(100, 40, 200), narrow=(60, 120, 60), full=(300, 240)) == (
        3, 1, 15.0, 320, 490, 4.333, 0.0, None)


def test_the_metrics_of_a_split():
    """The run of the batch that opens at 120 is first read at 180, and 3600 seconds later it counts as stalled.

    The abort at 3780 ends 3660 seconds of CI. 1 lands in its own batch at 4080, and 2 at 4380 in one that opens at 4140.
    Both were ready at 100. CI ran 2 * 60 + 3660 + 300 + 240 = 4320 seconds, so 36 minutes for each.
    2 merges in 4380 seconds are 1.644 per hour, and 1 of 3 batches was aborted.
    """
    assert metrics(arrivals=(0, 0), review=(100,), narrow=(60,), full=(9000, 300, 240)) == (2, 3, 1.644, 3980, 4280, 36.0, 0.333, None)
    # 2 fails the batch at 420. 1 and 3 merge at 720 and 1380: 620 and 1280 s from ready, 6 and 17 passes from 420.
    # CI ran 3 * 60 + 4 * 300 = 1380 s.
    assert metrics(arrivals=(0, 0, 0), review=(100,), narrow=(60,), full=(300,), bad=(2,), high=(1, 3)) == (
        2, 4, 5.217, 620, 1280, 11.5, 0.5, 1280, 17)


def stored(monkeypatch, workload, linger):
    """The linger, batch wait and members kept after each pass, by virtual time."""
    rows, run_pass = {}, queue_benchmark.run_pass

    def seen(repositories, store, **clocks):
        summaries = run_pass(repositories, store, **clocks)
        with store.locked() as state:
            row = state["repositories"]["example"]
        batch = row.get("batch") or {}
        rows[repositories[0].gate.now] = (row.get("linger_since"), batch.get("wait_since"),
                                          [member["pr"] for member in batch.get("members", ())])
        return summaries

    monkeypatch.setattr(queue_benchmark, "run_pass", seen)
    simulate(workload, linger)
    return rows


def test_a_high_priority_pull_request_ends_the_linger_and_leads_the_batch(monkeypatch):
    """A linger starts at 1380. Number 9 is ready at 1440, and only in W4 it is high."""
    assert stored(monkeypatch, SPLIT, 600)[1440] == (1380, None, [])
    assert stored(monkeypatch, PRIORITY, 600)[1440] == (None, 1440, [9, 5, 6, 7, 8])


@pytest.mark.parametrize("changes, times", [
    # The clock of the queue goes back by 600 at 1440: a linger from its future ends.
    ({}, {1380: (1380, None), 1440: (None, 840)}),
    # A gap of 360 moves the linger of 1440 to 1800.
    ({}, {2040: (1440, None), 2400: (1800, None), 2460: (None, 1860)}),
    # A gap of 360 moves the batch wait of 1560 to 1920.
    ({"down": (2220, 300)}, {2160: (None, 1560), 2520: (None, 1920)}),
    # The clock goes back during a batch wait: the stored time stays.
    ({"back": (840, 600)}, {780: (None, 780), 840: (None, 780)}),
])
def test_a_clock_step_and_a_pause_leave_known_times(monkeypatch, changes, times):
    rows = stored(monkeypatch, replace(RECOVERY, **changes), 60)
    assert {time: rows[time][:2] for time in times} == times


def test_nearest_rank():
    assert [nearest_rank([*range(20, 0, -1)], percent) for percent in (50, 95, 100)] == [10, 19, 20]
