"""Low ones in a batch, the early end of a park and the refresh ahead: no park ends without proof, and no turn refreshes twice."""

from __future__ import annotations

import logging

import pytest
import test_queue_before_mark as marking
from test_queue_coalesce import (
    BASE,
    HEAD,
    OTHER,
    PARK,
    UNREADY,
    logged,
    refused,
    turn_of,
)
from test_queue_split import CHANGES, FIVE, RED, scanned, splits

from merge_guard.operations import OperationRefused
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_state import QueueStateError

MOVED = {"row": {"parked": {"2": PARK}}, "head_shas": {"2": HEAD}}
OUTDATED, FIRST = {"claim_error": "PR_CLAIM_OUTDATED_HEAD"}, {"refresh_first": True}
STALE = {"blocking_reason": "CI_BASE_STALE", "ci_state": "pending"}
DONE = {"ok": True, "head_sha": OTHER}
UNAPPROVED = refused("PR_REVIEW_NOT_APPROVED", 1)


def refreshed(seen):
    return [event[1:] for event in seen.events if isinstance(event, tuple) and event[0] == "refresh"]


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
    seen = turn_of(**MOVED, reads={2: read}, refresh=[DONE])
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


@pytest.mark.usefixtures("unchecked_reads")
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


@pytest.mark.parametrize("read", [FIRST, OUTDATED, OUTDATED | {"mergeable": None}], ids=str)
def test_the_first_stale_one_is_refreshed_after_the_batch(caplog, read):
    caplog.set_level(logging.INFO)
    seen = turn_of(numbers=FIVE, reads={2: UNREADY, 3: read, 4: FIRST}, refresh=[DONE])
    assert (seen.asked, refreshed(seen), seen.stopped, seen.results) == ([[1, 5]], [(3, HEAD, BASE)], False, [])
    assert seen.events[-3:-1] == ["open", seen.row] and seen.turn.refreshed and seen.row["parked"] == {}
    assert logged(caplog)[-1] == {"event": "refresh_ahead", "repository": "example", "pr": 3, "point": "after_batch", "old_head": HEAD, "head": OTHER, "base_sha": BASE, "code": None}


@pytest.mark.parametrize("read", [
    {}, UNREADY, {"refresh_first": 1} | UNREADY, FIRST | {"queue_hold": True}, FIRST | {"ok": False, "code": "X"}, OUTDATED | {"mergeable": False},
    OUTDATED | CHANGES, {"claim_error": "PR_CLAIM_MISSING"}, OUTDATED | {"queue_hold": True}], ids=str)
def test_no_other_one_is_refreshed_ahead(read):
    assert refreshed(turn_of(reads={3: read})) == []


@pytest.mark.parametrize("options", [
    {"reads": {2: FIRST, 3: UNREADY}}, {"reads": {3: FIRST, 1: RED}, "high": (1,)}, {"reads": {3: FIRST}, "answers": [refused("EXAMPLE", 2)]},
    {"reads": {3: FIRST}, "answers": [refused("EXAMPLE")]}, {"reads": {3: FIRST}, "answers": [refused("GATE_LOCK_BUSY")]}, {"reads": {3: FIRST}, "answers": [OSError()]},
], ids=["too-few", "solo", "refused", "unnamed", "halt", "unknown"])
def test_without_a_batch_nothing_is_refreshed_ahead(options):
    seen = turn_of(*options.get("answers", ()), **{key: value for key, value in options.items() if key != "answers"})
    assert seen.batch is None and not seen.turn.refreshed


def test_a_parked_one_with_a_new_head_can_be_refreshed_ahead():
    seen = turn_of(**MOVED, reads={2: OUTDATED}, refresh=[DONE])
    assert (refreshed(seen), seen.row["parked"]) == ([(2, HEAD, BASE)], {"2": PARK})


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize(("answer", "read", "parked", "code"), [
    (refused("PR_EXAMPLE"), OUTDATED, False, "PR_EXAMPLE"), (OSError(), OUTDATED, False, "CANDIDATE_ERROR:OSError"), ({"ok": 1}, FIRST, False, "CANDIDATE_ERROR:Unusable"),
    *[(answer, read, read is OUTDATED, code) for code in ("PR_REFRESH_NOT_ELIGIBLE", "PR_CLAIM_UNAVAILABLE")
      for answer in (refused(code), OperationRefused(code)) for read in (OUTDATED, FIRST)],
    (DONE, OUTDATED | {"head_sha": None}, False, "CANDIDATE_ERROR:Unusable")], ids=str)
def test_a_failed_refresh_ahead_ends_nothing(caplog, answer, read, parked, code):
    caplog.set_level(logging.INFO)
    seen = turn_of(reads={3: read}, refresh=[answer])
    assert (seen.batch, seen.stopped, seen.raised, seen.results, seen.turn.refreshed) == ([1, 2], False, None, [], True)
    assert {key: (park["reason"], park["head"]) for key, park in seen.row["parked"].items()} == ({"3": ("claim_unavailable", HEAD)} if parked else {})
    assert logged(caplog)[-1]["code"] == code and [event for event in seen.events if isinstance(event, dict)][-1] == seen.row


def test_a_stop_code_and_a_damaged_state_of_a_refresh_ahead_end_the_pass():
    seen = turn_of(reads={3: FIRST}, refresh=[refused("INTERNAL_ERROR")])
    assert (seen.stopped, seen.results, seen.decision["reason"], seen.batch) == (True, [(3, "INTERNAL_ERROR")], "INTERNAL_ERROR", [1, 2])
    assert isinstance(turn_of(reads={3: FIRST}, refresh=[QueueStateError("X")]).raised, QueueStateError)


@pytest.mark.parametrize(("answers", "options", "refresh", "point"), [
    ([UNAPPROVED], {"reads": {1: [{}, STALE], 4: FIRST}}, 1, "after_batch"), ([UNAPPROVED], {"reads": {1: [{}, STALE]}, "numbers": (1, 2)}, 1, "refused"),
    ([UNAPPROVED], {"reads": {1: [{}, STALE | {"ci_run_conclusion": "failure"}], 4: FIRST}}, 4, "after_batch"),
    *[([UNAPPROVED], {"reads": {1: [{}, read], 4: FIRST}}, 4, "after_batch") for read in ({}, STALE | {"ok": False, "code": "X"}, {"blocking_reason": []})],
    ([UNAPPROVED], {"reads": {1: [{}, UNREADY]}, "numbers": (1, 2)}, None, None),
    ([refused("PR_REVIEW_NOT_APPROVED", 2)], {"reads": {1: [{}, STALE], 2: [{}, STALE], 4: FIRST}}, 4, "after_batch"),  # not the first one
    ([refused("PR_DRAFT", 1)], {"reads": {1: [{}, STALE], 4: FIRST}}, 4, "after_batch"),  # not for its review
])
def test_a_refresh_cures_the_first_one_that_was_refused_for_its_review(caplog, answers, options, refresh, point):
    caplog.set_level(logging.INFO)
    seen = turn_of(*answers, **{"numbers": (1, 2, 3, 4), **options}, refresh=[DONE])
    assert refreshed(seen) == ([(refresh, HEAD, BASE)] if refresh else [])
    assert [item["point"] for item in logged(caplog) if item["event"] == "refresh_ahead"] == ([point] if point else [])


def test_a_stop_code_of_the_read_for_a_cure_ends_the_pass():
    seen = turn_of(UNAPPROVED, reads={1: [{}, refused("INTERNAL_ERROR")]}, numbers=(1, 2))
    assert (seen.stopped, seen.active, seen.results, seen.decision["reason"]) == (True, None, [(1, "INTERNAL_ERROR")], "INTERNAL_ERROR")


@pytest.mark.parametrize(("answers", "reads", "raised"), [
    ([refused("EXAMPLE", 3)], {1: FIRST, 4: UNREADY}, {1, 2}), ([refused("EXAMPLE", 3)], {1: UNREADY, 4: FIRST}, {2}),  # 4 is after 2
    ([refused("PR_REVIEW_NOT_APPROVED", 2)], {1: FIRST, 4: UNREADY}, {3}),  # number 2 has no turn any more
])
def test_a_stale_one_before_the_first_stays_level_with_it(answers, reads, raised):
    seen = turn_of(*answers, numbers=(1, 2, 3, 4), reads=reads)
    assert seen.turn.priorities == dict.fromkeys(raised, 0) and seen.batch is None


def test_the_refresh_of_a_turn_is_shared_with_the_active_one():
    after = marking.turn_of(reads={1: marking.POINTS["after a refresh"], 3: FIRST})
    assert [call[:2] for call in after.calls if call[0] == "refresh"] == [("refresh", 1)] and after.asked == [[1, 2]]
    ahead = marking.turn_of(UNAPPROVED, active=None, numbers=(1, 2), reads={1: [{}, STALE], 2: [{}, STALE]})
    assert [call[:2] for call in ahead.calls if call[0] == "refresh"] == [("refresh", 1)] and ahead.active == 2
    level = marking.turn_of(UNAPPROVED, row={"serial_due": 3}, reads={2: FIRST})
    assert (level.asked, level.turn.priorities, level.active) == ([[3, 1]], {3: 0}, 1)  # an active one has the turn already


def test_the_active_one_can_be_refreshed_ahead_and_is_then_marked():
    consent = {"1": [HEAD, "renovate_major"]}
    seen = marking.turn_of(UNAPPROVED, numbers=(1, 2), reads={1: [{}, STALE]}, row={"consented": consent})
    assert (seen.calls[-2:], seen.active) == ([("refresh", 1, HEAD, BASE), marking.MARK], 1)
    assert seen.row["consented"] == consent  # it does not move, also with a head in the answer


def test_the_listing_gives_only_usable_heads():
    shas = {"1": HEAD, "2": "x", "3": None, "4": HEAD + "\n", "9": HEAD}
    assert listing_facts({"head_shas": shas}, [1, 2, 3, 4, 5], QueueRules("owner")).heads == {1: HEAD}
