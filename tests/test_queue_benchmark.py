"""The queue benchmark: equal runs, no lost pull request, and metrics that a person can check."""

from __future__ import annotations

import json
import os
from dataclasses import replace

import pytest
from queue_benchmark import (
    LINGER_SECONDS,
    WORKLOADS,
    Workload,
    nearest_rank,
    report,
    simulate,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
BURSTY = WORKLOADS[1]


@pytest.fixture(autouse=True)
def quick_saves(monkeypatch):
    """A slow disk must not slow the tests down."""
    monkeypatch.setattr(os, "fsync", lambda _: None)


def test_two_runs_print_the_same_bytes_and_merge_everything():
    text = report()
    assert text == report()
    rows = [json.loads(line) for line in text.splitlines()]
    assert [(row["workload"], row["linger_seconds"], row["merged"]) for row in rows] == [
        (workload.name, linger, len(workload.arrivals)) for workload in WORKLOADS for linger in LINGER_SECONDS]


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


def test_nearest_rank():
    assert [nearest_rank([*range(20, 0, -1)], percent) for percent in (50, 95, 100)] == [10, 19, 20]
