"""The groups of a failed batch, and the turn alone: a suspect never lands with others or on weak evidence.

``turn_of`` checks after each turn that a batch with a suspect is a part of one group, and that each member was read as ready.
"""

from __future__ import annotations

import json
import logging

import pytest
from test_queue_coalesce import (
    ACTIVE,
    BRANCH,
    OTHER,
    PARK,
    UNREADY,
    logged,
    opened,
    refused,
    turn_of,
)

from merge_guard.operations import OperationRefused
from merge_guard.queue_coalesce import _SHARED_FAULTS
from merge_guard.queue_state import QueueStateError
from merge_guard.queue_turn import STOP_CODES

RED = {"ci_state": "red", "ci_run_conclusion": "failure"}
CHANGES = {"review_state": "changes_requested", "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}
STOP = refused("INTERNAL_ERROR")
FIVE, MANY = (1, 2, 3, 4, 5), tuple(range(1, 26))


def splits(*groups, **row):
    return {"pending_splits": [list(group) for group in groups], **row}


def scanned(seen, kind="scan"):
    return [event[1] for event in seen.events if isinstance(event, tuple) and event[0] == kind]


@pytest.mark.parametrize(("options", "asked", "groups", "due"), [
    ({"row": splits([4, 5], [1])}, [4, 5], [[4, 5], [1]], None),
    ({"row": splits([5])}, [5], [[5]], None),
    ({"row": splits([5], [1], serial_due=1)}, [5], [[5], [1]], 1),
    ({"row": splits([4, 9], [9])}, [4], [[4]], None),  # 9 is closed
    # The members that cannot run stay in the group. One that has no turn is not even read.
    ({"row": splits([4, 5]), "reads": {4: UNREADY}}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "reads": {4: {"claim_error": []}}}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "reads": {4: RED}}, [5], [[4, 5]], None),
    ({"row": splits([4, 5], parked={"4": PARK})}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "drafts": [4]}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "unread": [4]}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "labels": {"4": ["gate/hold"]}}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "renovate": [4]}, [5], [[4, 5]], None),
    # A group that cannot run goes last, and its first readable one is owed a turn.
    ({"row": splits([1, 2], [4, 5]), "reads": {1: STOP | {"code": "X"}, 2: UNREADY}}, [4, 5], [[4, 5], [1, 2]], 1),
    ({"row": splits([1, 2], [4, 5]), "reads": {1: CHANGES, 2: UNREADY}}, [4, 5], [[4, 5], [1, 2]], 2),
    ({"row": splits([1, 2], [4, 5]), "reads": {1: {"queue_hold": True}, 2: CHANGES | RED}}, [4, 5], [[4, 5], [1, 2]], None),
    ({"row": splits([1], [4, 5], serial_due=2), "reads": {1: UNREADY}}, [4, 5], [[4, 5], [1]], 2),
    ({"row": splits([1], [2], [4, 5], parked={"2": PARK}), "reads": {1: UNREADY}}, [4, 5], [[4, 5], [1], [2]], 1),
    # When each group waits, the scan goes on without them.
    ({"row": splits([1], [4]), "reads": {1: UNREADY, 4: UNREADY}}, [2, 3, 5], [[1], [4]], 1),
    # A high one goes before one that is alone, but not before two.
    ({"row": splits([5]), "high": (4,), "reads": {4: UNREADY}}, [1, 2, 3], [[5]], 5),
    ({"row": splits([4, 5]), "high": (3,)}, [4, 5], [[4, 5]], None),
    ({"row": splits([5]), "high": (5, 4)}, [5], [[5]], None),
    ({"row": splits([5]), "high": (4,), "reads": {4: RED}}, [5], [[5]], None),
    ({"row": splits([5]), "high": (4,), "reads": {4: {"ok": False, "code": "X"}}}, [5], [[5]], None),
    ({"row": splits([5]), "high": (4,), "reads": {4: RED | {"code": "INTERNAL_ERROR"}}}, [5], [[5]], None),  # it is `ok`
    ({"row": splits([5]), "reads": {5: RED}, "high": (4,)}, [4, 1, 2, 3], [[5]], 5),
    ({"row": splits([5]), "reads": {5: RED, 4: UNREADY}, "high": (5, 4)}, [1, 2, 3], [[5]], 5),
    # The listing does not show the base, so the first read does.
    ({"row": splits([4, 5]), "main_head_sha": None, "reads": {4: UNREADY}}, [5], [[4, 5]], None),
    ({"row": splits([4, 5]), "main_head_sha": None, "reads": {4: RED | {"base_sha": "x"}}}, [5], [[4, 5]], None),
    ({"row": splits([5]), "main_head_sha": OTHER}, [5], [[5]], None),
], ids=lambda value: json.dumps(value) if isinstance(value, dict) else "")
def test_the_first_group_that_can_run_gets_a_batch_alone(options, asked, groups, due):
    if "labels" in options:
        options = {**options, "labels": {**{str(pr): [] for pr in FIVE}, **options["labels"]}}
    if "renovate" in options:
        options = {key: value for key, value in options.items() if key != "renovate"} | {"head_refs": {"4": "renovate/x"}}
    seen = turn_of(numbers=FIVE, **options)
    assert (seen.asked, seen.batch, seen.row["pending_splits"], seen.row.get("serial_due")) == ([asked], asked, groups, due)
    assert seen.turn.ended and seen.active is None
    if any(asked[0] in group for group in seen.before["pending_splits"]):  # no scan ran
        assert seen.decision == {"reason": None, "ready": None, "left_out": {}, "scan_cut": None}


@pytest.mark.parametrize("options", [
    {"row": splits([5], [1])}, {"row": splits([4, 5], [1]), "reads": {4: UNREADY, 5: RED}},
    {"row": splits([5], [1]), "high": (5,)}, {"row": splits([5], [1]), "high": (4,), "reads": {4: RED}}])
def test_a_failed_one_alone_goes_to_the_election(options):
    reads = {5: RED, **options.get("reads", {})}
    seen = turn_of(numbers=FIVE, **{**options, "reads": reads})
    assert (seen.asked, seen.active, seen.decision["reason"], seen.row["serial_due"]) == ([], 5, "split_suspect_alone", 5)
    assert seen.row["pending_splits"] == seen.before["pending_splits"]
    saved = next(event for event in seen.events if isinstance(event, dict))
    assert (saved["active"], saved["serial_due"], scanned(seen).count(5)) == (None, 5, 1)  # saved before the election
    owed = turn_of(numbers=FIVE, **{**options, "reads": reads, "row": {**options["row"], "serial_due": 2}})
    assert (owed.active, owed.row["serial_due"]) == (5, 2)


@pytest.mark.parametrize(("row", "options", "read", "groups"), [
    (splits(MANY[:8], MANY[8:16], [17]), {}, MANY[:16], [[17], [*MANY[:8]], [*MANY[8:16]]]),
    (splits(MANY[:8], MANY[8:15], [17], [18]), {}, (*MANY[:15], 17), [[18], [*MANY[:8]], [*MANY[8:15]], [17]]),
    # The search for a high one costs one read for each high one.
    (splits(MANY[:8], MANY[8:15], [17]), {"high": (24, 25), "ready": 1}, (*MANY[:8], 24), [[*MANY[8:15]], [17], [*MANY[:8]]]),
    (splits(MANY[:8], MANY[8:15], [17]), {"high": (25,), "ready": 1}, (*MANY[:8], 25, *MANY[8:15]), [[17], [*MANY[:8]], [*MANY[8:15]]]),
])
def test_the_groups_have_sixteen_reads(row, options, read, groups):
    ready = options.pop("ready", None)
    seen = turn_of(numbers=MANY, row=row, reads={pr: UNREADY for pr in MANY if pr != ready}, **options)
    assert (seen.asked, seen.row["pending_splits"]) == ([], groups)
    assert tuple(scanned(seen)[:len(read)]) == read
    assert [event for event in seen.events if isinstance(event, dict) and not event["active"]][-1]["pending_splits"] == groups
    assert not {*scanned(seen)[len(read):]} & {pr for group in groups for pr in group} - {seen.row["serial_due"]}


def test_a_waiting_suspect_of_a_deep_queue_is_owed_a_turn():
    seen = turn_of(numbers=FIVE, row=splits([4, 5]), reads={4: UNREADY, 5: UNREADY}, withheld=(4, 5, 3))
    assert (seen.batch, seen.decision["left_out"]) == ([1, 2, 3], {"suspect": [4, 5]})  # 3 fills a place
    stopped = turn_of(numbers=FIVE, row=splits([4]), reads={4: UNREADY, 1: refused("EXAMPLE_STOP")}, stops=["EXAMPLE_STOP"])
    assert (stopped.stopped, stopped.asked, stopped.decision, stopped.row["pending_splits"]) == (True, [], {}, [[4]])


@pytest.mark.parametrize(("answers", "asked", "batch", "active"), [
    ([refused("EXAMPLE", 2)], [[1, 2, 3], [1, 3]], [1, 3], None),
    ([refused("EXAMPLE", 3), refused("EXAMPLE", 2)], [[1, 2, 3], [1, 2], [1]], [1], None),
    # The first one goes alone after its refusal, also without its review.
    ([refused("EXAMPLE", 1)], [[1, 2, 3]], None, 1),
    ([refused("PR_REVIEW_NOT_APPROVED", 1)], [[1, 2, 3]], None, 1),
    ([refused("EXAMPLE", 3), refused("EXAMPLE", 2), refused("EXAMPLE", 1)], [[1, 2, 3], [1, 2], [1]], None, 1),
    ([refused("STAGING_BATCH_DISABLED")], [[1, 2, 3]], None, 1),
    ([refused("EXAMPLE")], [[1, 2, 3]], None, 1),
    ([refused("EXAMPLE", 4)], [[1, 2, 3]], None, 1),  # not in the group
    ([OperationRefused("OPERATION_NOT_OFFERED")], [[1, 2, 3]], None, 1),
], ids=str)
def test_a_refusal_never_changes_the_group(caplog, answers, asked, batch, active):
    caplog.set_level(logging.INFO)
    seen = turn_of(*answers, numbers=FIVE, row=splits([1, 2, 3], [4]))
    assert (seen.asked, seen.batch, seen.active, seen.stopped) == (asked, batch, active, False)
    assert (seen.row["pending_splits"], seen.row.get("serial_due")) == ([[1, 2, 3], [4]], active)
    assert seen.decision["left_out"] == {} and seen.decision["ready"] is None
    owed = turn_of(*answers, numbers=FIVE, row=splits([1, 2, 3], [4], serial_due=5))
    assert (owed.active, owed.row["serial_due"]) == (active, 5)  # an older debt stays
    if batch:
        assert [item["pr"] for item in logged(caplog)[0]["dropped"]] == [answer["member_pr"] for answer in answers]


@pytest.mark.parametrize("code", [*sorted(STOP_CODES), "EXAMPLE_STOP", *sorted(_SHARED_FAULTS), "EXPECTED_REFS_CHANGED"])
def test_a_fault_of_everybody_ends_the_turn_and_only_another_pass_can_help_the_group(code):
    seen, stop = turn_of(refused(code, 5), numbers=FIVE, row=splits([4, 5], [1]), stops=["EXAMPLE_STOP"]), code in STOP_CODES | {"EXAMPLE_STOP"}
    assert (seen.asked, seen.results, seen.stopped, seen.active, seen.decision["reason"]) == ([[4, 5]], [(4, code)], stop, None, code)
    assert seen.row == {**seen.before, "pending_splits": [[4, 5], [1]] if stop else [[1], [4, 5]]}


@pytest.mark.parametrize("answer", [OSError("lost"), QueueStateError("X"), {"ok": 1}, opened([4]), opened([4, 5, 1]), opened([4, 5], base_sha=OTHER)], ids=str)
def test_an_unknown_outcome_of_a_group_opens_no_second_batch(answer):
    seen = turn_of(answer, numbers=FIVE, row=splits([4, 5], [1]))
    assert seen.raised and (seen.asked, seen.row, seen.events[-1]) == ([[4, 5]], seen.before, "open")
    later = turn_of(numbers=FIVE, row=seen.row, head_refs={"99": BRANCH})
    assert (later.asked, later.results, later.row) == ([], [(99, "BATCH_ORPHAN_UNTRUSTED")], seen.before)


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize(("options", "read", "results"), [
    ({"row": splits([4, 5], [1], active=ACTIVE)}, [], []),
    ({"head_refs": {"99": BRANCH}}, [], [(99, "BATCH_ORPHAN_UNTRUSTED")]),
    ({"red": True}, [], []), ({"batching": "drain"}, [], []),
    ({"reads": {5: STOP}}, [4, 5], [(5, "INTERNAL_ERROR")]),
    ({"reads": {5: refused("EXAMPLE_STOP")}, "stops": ["EXAMPLE_STOP"]}, [4, 5], [(5, "EXAMPLE_STOP")]),
    ({"reads": {4: UNREADY, 3: STOP}, "high": (3,)}, [4, 5, 3], [(3, "INTERNAL_ERROR")]),
    *[({"main_head_sha": None, "reads": {4: {"base_sha": base}}}, [4, 5], [(4, "PR_STATE_UNKNOWN")]) for base in (None, "x", 7, OTHER + "\n")],
], ids=str)
def test_the_groups_stay_when_no_batch_can_open(options, read, results):
    seen = turn_of(numbers=FIVE, **{"row": splits([4, 5], [1]), **options})
    assert (seen.asked, scanned(seen), seen.results) == ([], read, results)
    assert seen.row["pending_splits"] == [[4, 5], [1]]
    if results:
        assert seen.row == seen.before and seen.turn.ended
        assert seen.decision.get("reason") == (results[0][1] if read else None)


LANDS, FULL = {"merge_eligible": True}, {"ci_accepted_profile": "checks/c1"}


@pytest.mark.parametrize(("options", "solo", "full_reads"), [
    # A failed one that is owed or high: no wait helps it.
    ({"row": {"serial_due": 3}, "reads": {3: RED}}, 3, []),
    ({"high": (3,), "reads": {3: RED}}, 3, []),
    ({"high": (3, 4), "reads": {3: RED, 4: UNREADY}}, None, []),
    ({"row": {"serial_due": 3}, "reads": {3: {"ci_state": "pending", "ci_run_conclusion": "failure"}}}, None, []),
    ({"reads": {3: RED}}, None, []),
    ({"row": {"serial_due": 3}, "reads": {3: RED | CHANGES}}, None, []),
    ({"row": {"serial_due": 3}, "reads": {3: {**RED, "ci_run_conclusion": []}}}, None, []),
    ({"row": {"serial_due": 3}, "reads": {3: RED, 4: UNREADY}, "high": (4,)}, None, []),
    ({"row": splits([3], serial_due=3), "reads": {3: [UNREADY, RED]}}, None, []),  # a suspect fails after its own step
    # The owed one, when nobody else is ready.
    ({"row": {"serial_due": 3}, "reads": {1: UNREADY, 2: UNREADY, 4: UNREADY, 5: UNREADY}}, 3, []),
    ({"row": {"serial_due": 3}, "reads": dict.fromkeys(FIVE, UNREADY)}, 3, []),
    ({"row": {"serial_due": 3}, "reads": {1: UNREADY, 2: UNREADY, 3: UNREADY, 4: UNREADY}}, None, []),
    ({"row": {"serial_due": 3}, "reads": dict.fromkeys(FIVE, UNREADY), "high": (1,)}, None, []),
    ({"row": {"serial_due": 3}, "reads": dict.fromkeys(FIVE, UNREADY), "high": (1, 3)}, 3, []),  # it is high itself
    # One that is ready and can land now. Only the full read says so.
    ({"high": (3,), "full": {3: LANDS}}, 3, [3]),
    ({"row": {"serial_due": 3}, "full": {3: LANDS}}, 3, [3]),
    ({"row": {"serial_due": 3}, "high": (4,), "full": {3: LANDS, 4: LANDS}}, 4, [4]),
    ({"row": {"serial_due": 3}, "high": (4,), "full": {3: LANDS}}, 3, [4, 3]),
    ({"high": (3, 4), "full": {4: LANDS}}, None, [3]),  # only the first high one
    ({"high": (3, 4), "reads": {3: UNREADY}, "full": {4: LANDS}}, 4, [4]),
    ({"full": dict.fromkeys(FIVE, LANDS)}, None, []),
    ({"high": (3,)}, None, [3]),
    ({"high": (3,), "full": {3: {"merge_eligible": 1}}}, None, [3]),
    ({"high": (3,), "full": {3: {**LANDS, "ok": False, "code": "X", "merge_eligible": None}}}, None, [3]),
    ({"row": {"serial_due": 3}, "reads": {3: UNREADY}, "full": {3: LANDS}}, None, []),
    # A full run that is still to come takes as long as a batch.
    ({"high": (3,), "full": {3: LANDS}, "marks": True}, None, [3]),
    ({"high": (3,), "full": {3: LANDS | FULL}, "marks": True}, 3, [3]),
    ({"high": (3,), "full": {3: {**LANDS, "blocking_reason": []}}, "marks": True, "ci": FULL}, None, [3]),
    ({"row": {"serial_due": 3}, "full": {3: LANDS | FULL}, "marks": True}, None, []),  # the scan shows it already
], ids=lambda value: json.dumps(value) if isinstance(value, dict) else "")
def test_one_that_no_wait_helps_gets_the_turn_alone(options, solo, full_reads):
    if ci := options.get("ci"):
        options = {**{key: value for key, value in options.items() if key != "ci"}, "full": {3: options["full"][3] | ci}}
    seen = turn_of(numbers=FIVE, **options)
    if solo is None:
        assert seen.decision["reason"] == (None if seen.asked else "too_few_ready")
        assert not seen.asked or scanned(seen, "elect") == full_reads
    else:
        assert scanned(seen, "elect")[:len(full_reads)] == full_reads and scanned(seen, "elect").count(solo) == 1 + (solo in full_reads)
        assert (seen.asked, seen.active, seen.decision["reason"], seen.turn.priorities) == ([], solo, "solo_turn", {solo: 0})


@pytest.mark.parametrize("options", [
    {"high": (3,), "full": {3: STOP}}, {"row": {"serial_due": 3}, "reads": {3: RED, 4: [UNREADY, STOP]}, "high": (4,)}])
def test_a_stop_code_ends_the_choice_of_a_turn(options):
    seen = turn_of(numbers=FIVE, **options)
    assert (seen.stopped, seen.asked, seen.active, seen.row, seen.turn.priorities) == (True, [], None, seen.before, {})
    assert [code for _, code in seen.results] == [seen.decision["reason"]] == ["INTERNAL_ERROR"]
