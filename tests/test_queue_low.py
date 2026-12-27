"""Low ones in a batch and the early end of a park: no park ends without proof."""

from __future__ import annotations

import logging

import pytest
import test_queue_before_mark as marking
from test_queue_coalesce import (
    HEAD,
    OTHER,
    PARK,
    UNREADY,
    logged,
    refused,
    turn_of,
)
from test_queue_split import CHANGES, FIVE, RED, scanned, splits

from merge_guard.queue_order import QueueRules, listing_facts

MOVED = {"row": {"parked": {"2": PARK}}, "head_shas": {"2": HEAD}}
FIRST = {"refresh_first": True}
UNAPPROVED = refused("PR_REVIEW_NOT_APPROVED", 1)


def test_a_new_head_ends_a_park_before_the_batch(caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of(**MOVED)
    assert (seen.asked, seen.row["parked"]) == ([[1, 2, 3]], {})
    assert seen.events[2:4] == [{**seen.before, "parked": {}}, ("scan", 3)]  # saved at once
    assert logged(caplog)[0] == {"event": "park_released", "repository": "example", "pr": 2, "reason": "ci_failed", "old_head": OTHER, "head": HEAD}


@pytest.mark.parametrize("options", [
    *[{"head_shas": shas} for shas in (None, [], "x", {}, {"1": HEAD}, *({"2": sha} for sha in (OTHER, None, 7, [], "x", HEAD.upper(), HEAD + "\n")))],
    *[{"row": {"parked": {"2": {**PARK, "reason": reason}}}} for reason in ("renovate_major", "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    {"drafts": [2]}, {"labels": {"1": [], "2": ["gate/hold"], "3": []}}, {"withheld": (2,)},
], ids=str)
def test_a_park_without_a_new_head_in_the_listing_is_not_read(options):
    seen = turn_of(**{**MOVED, **options})
    assert (seen.asked, seen.row["parked"]) == ([[1, 3]], seen.before["parked"])
    assert 2 not in scanned(seen)


@pytest.mark.parametrize("read", [
    {"head_sha": OTHER}, {"head_sha": None}, {"head_sha": "x"}, {"head_sha": []}, RED, {"ci_state": "red"}, UNREADY, CHANGES, {"queue_hold": True},
    {"renovate_hold": "renovate_major"}, {"renovate_hold": []}, {"claim_error": "PR_CLAIM_MISSING"}, {"claim_error": []}, {"mergeable": False},
    {"pr_state": "closed"}, {"ok": False, "code": "X"}, {"label_history": ["major"]}, {"head_sha": OTHER, **FIRST}], ids=str)
def test_a_read_that_proves_too_little_keeps_the_park(read):
    seen = turn_of(**MOVED, reads={2: read})
    assert (seen.asked, seen.row["parked"], seen.decision["left_out"]) == ([[1, 3]], seen.before["parked"], {"parked": [2]})
    group = turn_of(numbers=FIVE, row=splits([4, 5], parked={"4": PARK}), head_shas={"4": HEAD}, reads={4: read})
    assert (group.asked, group.row["parked"], scanned(group)) == ([[5]], group.before["parked"], [4, 5])


@pytest.mark.parametrize(("read", "reason"), [
    ({"ci_state": "pending", "ci_run_conclusion": None}, "ci_not_green"), ({"ci_state": "unavailable", "ci_run_conclusion": "failure"}, "ci_not_green"),
    (FIRST, "refresh_first")], ids=str)
def test_a_new_head_that_only_waits_is_no_longer_parked(read, reason):
    seen = turn_of(**MOVED, reads={2: read})
    assert (seen.asked, seen.row["parked"], seen.decision["left_out"]) == ([[1, 3]], {}, {reason: [2]})


def test_the_park_of_a_suspect_ends_and_its_group_stays():
    seen = turn_of(numbers=FIVE, row=splits([4, 5], parked={"4": PARK}), head_shas={"4": HEAD})
    assert (seen.asked, seen.row["parked"], seen.row["pending_splits"]) == ([[4, 5]], {}, [[4, 5]])


def test_a_park_stays_after_a_stop_code_and_gives_no_turn_alone():
    seen = turn_of(**MOVED, reads={2: refused("INTERNAL_ERROR")})
    assert (seen.stopped, seen.asked, seen.row) == (True, [], seen.before)
    failed = turn_of(**MOVED, reads={2: RED}, high=(2,))
    assert (failed.asked, failed.active, failed.row["parked"]) == ([[1, 3]], None, {"2": PARK})


@pytest.mark.parametrize(("options", "asked", "low"), [
    ({"numbers": FIVE, "withheld": (1, 4)}, [2, 3, 5, 1, 4], None),
    ({"numbers": FIVE, "withheld": (1, 4), "reads": {1: UNREADY}}, [2, 3, 5, 4], [1]),
    ({"numbers": FIVE, "withheld": (1, 4), "reads": {1: {"claim_error": []}}}, [2, 3, 5, 4], [1]),
    ({"numbers": FIVE, "withheld": (1, 4), "row": {"parked": {"1": PARK}}, "head_shas": {"1": HEAD}}, [2, 3, 5, 4], [1]),
    ({"numbers": range(1, 12), "withheld": (8, 9, 10, 11)}, [*range(1, 9)], [9, 10, 11]),  # one place is free
    ({"numbers": range(1, 12), "withheld": (9, 10, 11)}, [*range(1, 9)], [9, 10, 11]),
    ({"numbers": range(1, 15), "withheld": range(3, 15), "reads": dict.fromkeys(range(3, 13), UNREADY)}, [1, 2], [*range(3, 15)]),  # ten reads
    ({"numbers": FIVE, "withheld": (3, 4, 5), "clock": lambda events: 100 + 15 * max(0, len(events) - 2)}, [1, 2, 3, 4], [5]),  # 30 seconds
    ({"numbers": FIVE, "withheld": (3, 4, 5), "clock": lambda events: 100 + 14 * max(0, len(events) - 2)}, [1, 2, 3, 4, 5], None),
    ({"numbers": FIVE, "withheld": (1, 2, 3), "drafts": [1], "row": {"parked": {"2": PARK}, "pending_splits": [[3]]}, "reads": {3: [UNREADY, {}]}}, [4, 5], [2]),
    ({"numbers": FIVE, "withheld": (3,), "row": splits([4, 5])}, [4, 5], None),  # not in a group of a failed batch
])
def test_low_ones_fill_the_free_places(options, asked, low):
    seen = turn_of(**options)
    assert (seen.asked, seen.decision["left_out"].get("low_withheld")) == ([asked], low)
    assert seen.decision["ready"] == (None if seen.before.get("pending_splits") == [[4, 5]] else asked)
    if low:
        assert len([pr for pr in low if pr in scanned(seen)]) <= 10 and scanned(seen).count(low[-1]) == 0 or low == [1]


def test_a_renovate_one_without_its_labels_proves_nothing():
    low = turn_of(withheld=(3,), labels={"1": [], "2": [], "3": ["renovate"]})
    assert (low.asked, low.decision["left_out"]) == ([[1, 2]], {"low_withheld": [3]})
    parked = turn_of(**MOVED, labels={"1": [], "2": ["renovate"], "3": []})
    assert (parked.asked, parked.row["parked"], scanned(parked)) == ([[1, 3]], parked.before["parked"], [1, 2, 3])


@pytest.mark.parametrize("options", [{"numbers": (1, 2, 3), "withheld": (2, 3)}, {"withheld": (3,), "high": (1,), "reads": {1: RED}}], ids=["one", "solo"])
def test_low_ones_do_not_make_a_batch(options):
    seen = turn_of(**options)
    assert seen.asked == [] and 3 not in scanned(seen) and seen.active == 1
    no_base = marking.turn_of(withheld=(3,), main_head_sha=None, reads={1: [{"ci_accepted_profile": "checks/c1"}, {"base_sha": "x"}]})
    assert (no_base.asked, no_base.scanned, no_base.decision) == ([], [2], "base_unknown")


def test_a_stop_code_of_a_low_one_ends_the_pass():
    seen = turn_of(withheld=(3,), reads={3: refused("INTERNAL_ERROR")})
    assert (seen.stopped, seen.asked, seen.results, seen.decision, seen.row) == (True, [], [(3, "INTERNAL_ERROR")], {}, seen.before)


@pytest.mark.parametrize(("answers", "asked", "active"), [
    ([refused("EXAMPLE", 3)], [[1, 2, 3, 4], [1, 2, 4]], None), ([refused("PR_REVIEW_NOT_APPROVED", 4)], [[1, 2, 3, 4], [1, 2, 3]], None),
    ([refused("EXAMPLE", 2)], [[1, 2, 3, 4]], 1),  # the low ones do not count
    ([refused("EXAMPLE", 1)], [[1, 2, 3, 4]], 1), ([UNAPPROVED], [[1, 2, 3, 4]], 2)], ids=str)
def test_a_refused_low_one_leaves_alone_and_none_gets_the_turn(answers, asked, active):
    seen = turn_of(*answers, numbers=(1, 2, 3, 4), withheld=(3, 4))
    assert (seen.asked, seen.active, seen.turn.priorities) == (asked, active, {active: 0} if active else {})


def test_the_listing_gives_only_usable_heads():
    shas = {"1": HEAD, "2": "x", "3": None, "4": HEAD + "\n", "9": HEAD}
    assert listing_facts({"head_shas": shas}, [1, 2, 3, 4, 5], QueueRules("owner")).heads == {1: HEAD}
