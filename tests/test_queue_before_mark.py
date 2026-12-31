"""The batch before a mark: one turn never opens a batch and marks, and no suspect merges on its narrowed run."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_queue_active import READY as SHOWN
from test_queue_coalesce import (
    ACTIVE,
    BASE,
    BRANCH,
    HEAD,
    HIGH,
    OTHER,
    PARK,
    opened,
    refused,
)

from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.policy import Unusable
from merge_guard.queue_active import active_row
from merge_guard.queue_batch import batch_row
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

READY = SHOWN | {"merge_candidate": False}
FULL = {"ci_accepted_profile": "checks/c1"}
NARROW = {"ci_accepted_profile": "checks/c2", "ci_merge_profile": "checks/c2"}
STALE = {"blocking_reason": "CI_BASE_STALE", "ci_state": "pending"}
WAITS = {"review_state": "not_approved"}
SUSPECT = {"pending_splits": [[1]]}
#: The first reads that lead to each point before a mark. After them every read needs one.
POINTS = {"first read": [{}], "second read": [FULL, {}], "after a refresh": [STALE, {"head_sha": OTHER}]}
MARK, RETRY = ("mark", 1, True), refused("GATE_LOCK_BUSY")


def turn_of(*answers, reads=None, row=None, active=ACTIVE, numbers=(1, 2, 3), high=(), batching="coalesce", marks=True, red=False,
            withheld=(), missing=(), save=None, **listed):
    """One turn of all steps. A list in ``reads`` has one change of ``READY`` for each read, and the last one repeats."""
    events, left, raised, stopped = [], list(answers), None, None

    def inspect(kind):
        def read(_, pr):
            events.append((kind, pr))
            given = (reads or {}).get(pr, {})
            seen = sum(event in (("inspect", pr), ("scan", pr)) for event in events) - 1
            return {**READY, **(given if isinstance(given, dict) else given[min(seen, len(given) - 1)])}
        return read

    def batch_open(_, prs, base):
        events.append(("open", prs, base))
        answer = left.pop(0) if left else opened(prs, base_sha=base)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def write(kind, answer):
        return lambda _, pr, *args: events.append((kind, pr, *args)) or answer

    gate = SimpleNamespace(**{**dict.fromkeys(_OPERATIONS, pytest.fail), "batch_open": batch_open, "batch_merge": pytest.fail,
                              "batch_abort": write("abort", {"ok": True}),
                              "inspect": inspect("inspect"), "inspect_batch_candidate": inspect("scan"), "merge": write("merge", {"ok": True}),
                              "mark_candidate": write("mark", {"ok": True, "changed": True}), "refresh": write("refresh", {"ok": True, "head_sha": OTHER})})
    listed = {"main_head_sha": BASE, "head_refs": {}, "labels": {str(pr): ["queue/high"] if pr in high else [] for pr in numbers},
              "queue_label_events": {str(pr): HIGH for pr in high}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label="recovery"))
    row = deepcopy({"active": active, "parked": {}, **(row or {})})
    before, order = deepcopy(row), sorted({*numbers} - {*missing}, key=facts.priorities.get)
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: 100, TurnRules(EvidenceRules(marks), batching=batching),
                          queued=sorted(numbers, key=facts.priorities.get), base_red=red, base_head=listed["main_head_sha"], withheld={*withheld}, sleep=pytest.fail)
    given = {"open_prs": frozenset(numbers), "save": save or (lambda: events.append(deepcopy(row)))}
    try:
        stopped = any(step(turn, row, facts, order, **given) for step in (batch_row, elect_row, active_row))
    except (Unusable, OSError, QueueStateError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    calls = [event for event in events if isinstance(event, tuple)]
    writes = [event for event in calls if event[0] in ("mark", "merge")]
    assert len(writes) <= 1 and not (writes and row.get("batch")), calls  # the worst mistakes
    return SimpleNamespace(row=row, before=before, events=events, calls=calls, writes=writes, asked=[event[1] for event in calls if event[0] == "open"],
                           scanned=[event[1] for event in calls if event[0] == "scan"], turn=turn, raised=raised, stopped=stopped, saved=events[-1] if events else None,
                           active=(row["active"] or {}).get("pr"), decision=(turn.batch_decision or {}).get("reason"),
                           results=[(item["pr"], item.get("reason", item["outcome"])) for item in turn.summary["results"]])


@pytest.mark.parametrize("answer", [refused("EXAMPLE", 1), refused("PR_REVIEW_NOT_APPROVED", 1), refused("EXAMPLE"), refused("STAGING_BATCH_DISABLED")], ids=str)
@pytest.mark.parametrize("change", [{}, {"marks": False}, {"reads": {1: NARROW | {"merge_candidate": True}}},
                                    {"reads": {1: NARROW | {"ci_accepted_profile": None}}}, {"row": {"pending_splits": [[2, 1], [3]]}}], ids=str)
def test_a_suspect_never_merges_on_its_narrowed_run(answer, change):
    options = {"row": SUSPECT, "reads": {1: NARROW}, **change}
    seen = turn_of(answer, **options)
    assert (seen.asked, seen.writes, seen.active, seen.results[-1]) == ([[1]], [], 1, (1, "SUSPECT_NEEDS_FULL_RUN"))
    assert seen.row["active"]["retained"] == ["SUSPECT_NEEDS_FULL_RUN", 1]  # so it cannot wait with no end
    assert seen.row["pending_splits"] == seen.before["pending_splits"] and seen.scanned == []
    full = turn_of(answer, **{**options, "reads": {1: options["reads"][1] | FULL}})
    assert (full.asked, full.writes) == ([], [("merge", 1, HEAD, BASE)])


@pytest.mark.parametrize("options", [
    {"batching": "drain"}, {"batching": "off"}, {"row": {"pending_splits": [[2]]}}, {"row": {}},
    {"red": True, "labels": {"1": ["recovery"]}, "queue_label_events": {"1": {"recovery": {"actor": "owner", "added": True}}}},
    {"reads": {1: NARROW | {"ci_merge_profile": None}}, "marks": False}], ids=str)
def test_only_a_suspect_needs_the_full_run(options):
    seen = turn_of(**{"row": SUSPECT, "reads": {1: NARROW}, **options})
    assert (seen.asked, seen.scanned, seen.writes) == ([], [], [("merge", 1, HEAD, BASE)])


@pytest.mark.parametrize("point", POINTS)
def test_a_batch_comes_before_each_mark(point):
    reads, moved = {1: POINTS[point]}, OTHER if point == "after a refresh" else HEAD
    seen = turn_of(reads=reads)
    assert (seen.asked, seen.scanned, seen.writes, seen.results, seen.stopped) == ([[1, 2, 3]], [2, 3], [], [], False)
    assert (seen.active, seen.turn.ended, seen.saved, seen.decision) == (None, True, seen.row, None)
    alone = turn_of(reads=reads, row=SUSPECT)
    assert (alone.asked, alone.scanned, alone.writes, alone.active, alone.turn.batch_decision["ready"]) == ([[1]], [], [], None, None)
    # Without a batch the mark follows, and the record says what the gate refused.
    for row, answer, results in (({}, refused("STAGING_BATCH_DISABLED"), []), (SUSPECT, refused("EXAMPLE", 1), []), ({}, refused("EXAMPLE"), [(1, "EXAMPLE")])):
        seen = turn_of(answer, reads=reads, row=row)
        assert (len(seen.asked), seen.writes, seen.calls[-1], seen.active) == (1, [MARK], MARK, 1)
        assert seen.results == [*results, (1, "refreshed" if moved == OTHER else "PR_CANDIDATE_MARKED")]
    for batching in ("off", "drain"):
        seen = turn_of(reads=reads, batching=batching)
        assert (seen.asked, seen.scanned, seen.writes, seen.turn.batch_decision) == ([], [], [MARK], None)


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("row", [{}, SUSPECT], ids=["other", "suspect"])
def test_a_halt_marks_nothing(point, row):
    reads = {1: POINTS[point]}
    seen = turn_of(RETRY, reads=reads, row=row)
    assert (len(seen.asked), seen.writes, seen.results, seen.active, seen.stopped, seen.saved) == (1, [], [(1, "GATE_LOCK_BUSY")], 1, False, seen.row)
    stop = turn_of(refused("INTERNAL_ERROR"), reads=reads, row=row)
    assert (stop.writes, stop.results, stop.active, stop.stopped) == ([], [(1, "INTERNAL_ERROR")], 1, True)
    orphan = turn_of(reads=reads, row=row, head_refs={"99": BRANCH})
    assert (orphan.asked, orphan.scanned, orphan.writes, orphan.results, orphan.decision) == ([], [], [], [(1, "BATCH_ORPHAN_UNTRUSTED")], "BATCH_ORPHAN_UNTRUSTED")
    unread = turn_of(reads=reads, row=row, head_refs=None)
    assert (unread.calls, unread.results, unread.row) == ([], [(0, "BATCH_LISTING_UNREADABLE")], unread.before)
    for answer in (OSError("lost"), {"ok": 1}, opened([1, 3, 2]), QueueStateError("X")):
        lost = turn_of(answer, reads=reads, row=row | {"consented": {"1": [HEAD, "renovate_major"]}})
        moved = OTHER if point == "after a refresh" else HEAD
        assert lost.raised and lost.calls[-1][0] == "open" and lost.row.get("batch") is None and lost.active == 1
        # The refresh was proven, so its head is saved before the pass ends.
        assert lost.row["consented"] == lost.saved["consented"] == {"1": [moved, "renovate_major"]}


def test_a_batch_that_the_turn_already_tried_is_not_tried_again_for_the_first_read():
    alone = {2: WAITS, 3: WAITS}
    seen = turn_of(active=None, reads=alone)
    assert (seen.scanned, seen.asked, seen.writes, seen.decision) == ([1, 2, 3], [], [MARK], "too_few_ready")
    later = turn_of(reads=alone)  # with an active record from an earlier turn nobody looked yet
    assert (later.scanned, later.asked, later.writes, later.decision) == ([2, 3], [], [MARK], "too_few_ready")
    unfit = turn_of(active=None, reads=alone | {1: [FULL, FULL, {"refresh_first": True}]})  # only the reason is new
    assert unfit.turn.batch_decision == {"reason": "active_not_batchable", "ready": [1], "left_out": {"not_approved": [2, 3]}, "scan_cut": None}
    # A second read or a refresh changed what is known, so the queue looks again.
    for reads in ([FULL, FULL, {}], [*[{"blocking_reason": "PR_BASE_STALE"}] * 2, {"head_sha": OTHER}]):
        seen = turn_of(active=None, reads={1: reads, 2: [WAITS, {}], 3: WAITS})
        assert (seen.scanned, seen.asked, seen.writes) == ([1, 2, 3, 2, 3], [[1, 2]], [])


def test_after_an_abort_the_first_read_is_marked_and_a_later_one_waits_for_a_new_listing():
    batch = {"pr": 9, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "members": opened([1, 2])["members"],
             "run": [None, None], "wait_since": 100, "rerun_used": False}
    options = {"active": None, "row": {"batch": batch}, "head_refs": {"9": BRANCH}}
    alone = {2: WAITS, 3: WAITS, 9: {"pr_state": "closed"}}
    seen = turn_of(reads=alone, **options)
    assert (seen.scanned, seen.asked, seen.writes, seen.decision) == ([1, 2, 3], [], [MARK], "too_few_ready")
    later = turn_of(reads=alone | {1: [FULL, FULL, {}]}, **options)  # the old listing still shows number 9
    assert (later.asked, later.writes, later.active, later.decision) == ([], [], 1, "BATCH_ORPHAN_UNTRUSTED")
    assert [event[0] for event in later.calls].count("abort") == 1


@pytest.mark.parametrize("options", [
    {"drafts": [1]}, {"labels": {"1": ["gate/hold"]}}, {"withheld": (1,)}, {"missing": (1,)}, {"row": {"parked": {"1": PARK}}},
    {"reads": {1: {"refresh_first": True}}}, {"reads": {1: {"claim_error": "PR_CLAIM_MISSING"}}},
    {"reads": {1: [FULL, {"label_history": None}]}, "head_refs": {"1": "renovate/x"}},
], ids=str)
def test_one_that_no_batch_can_take_is_marked_at_once(options):
    seen = turn_of(**options)
    assert (seen.asked, seen.scanned, seen.writes, seen.turn.batch_decision) == ([], [], [MARK], {"reason": "active_not_batchable", "ready": None, "left_out": {}, "scan_cut": None})


def test_a_refusal_without_a_name_is_of_the_one_with_the_turn():
    seen = turn_of(refused("EXAMPLE"), row={"serial_due": 3})
    assert (seen.asked, seen.results, seen.writes) == ([[3, 1, 2]], [(1, "EXAMPLE"), (1, "PR_CANDIDATE_MARKED")], [MARK])


def test_one_that_an_earlier_refusal_gave_the_turn_keeps_it():
    seen = turn_of(refused("EXAMPLE"), refused("EXAMPLE", 1), active=None, row={"serial_due": 1},
                   numbers=(1, 2, 3, 4), high=(4,), reads={1: [{}, FULL, {}], 4: WAITS})
    assert (seen.asked, seen.writes) == ([[1, 2, 3]] * 2, [MARK])


def test_a_deep_queue_keeps_no_suspect_from_its_batch():
    assert turn_of(row=SUSPECT, withheld=(1,)).asked == [[1]]


@pytest.mark.parametrize("row", [{}, SUSPECT], ids=["other", "suspect"])
def test_a_recovery_is_marked_on_a_red_base(row):
    seen = turn_of(row=row, red=True, labels={"1": ["recovery"]}, queue_label_events={"1": {"recovery": {"actor": "owner", "added": True}}})
    assert (seen.calls, seen.decision) == ([("inspect", 1), MARK], "main_red")


@pytest.mark.usefixtures("unchecked_reads")
def test_a_damaged_claim_marks_nothing():
    seen = turn_of(reads={1: [FULL, {"claim_error": []}]})
    assert (seen.calls, seen.results) == ([("inspect", 1)] * 2, [(1, "CANDIDATE_ERROR:TypeError")])


@pytest.mark.parametrize(("options", "asked", "due"), [
    ({"row": {"serial_due": 3}}, [3, 1, 2], 3), ({"row": {"serial_due": 1}}, [1, 2, 3], 1),
    ({"row": {"serial_due": 3}, "high": (1,)}, [3, 1, 2], 3),  # the debt goes before a high one
    ({"row": {"serial_due": 3, "parked": {"3": PARK}}}, [1, 2], None),  # a debt that nobody can pay
    ({"row": {"serial_due": 3}, "reads": {3: {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}}}, [1, 2], None),
    ({"row": {"pending_splits": [[2]]}}, [1, 3], None), ({"withheld": (2,)}, [1, 3, 2], None),  # a low one is last
    ({"numbers": tuple(range(1, 30))}, [*range(1, 9)], None),
], ids=str)
def test_who_is_in_the_batch_of_the_active_one(options, asked, due):
    seen = turn_of(**options)
    assert (seen.asked, seen.row.get("serial_due"), seen.active) == ([asked], due, None)
    assert len(seen.scanned) <= 15 and 1 not in seen.scanned  # its own read counts as one of the sixteen
    assert seen.turn.batch_decision["scan_cut"] == ("inspection_limit" if len(seen.scanned) == 15 else None)


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize("row", [{}, SUSPECT], ids=["other", "suspect"])
@pytest.mark.parametrize("base", [OTHER, None, "x", 7], ids=str)
def test_the_base_is_that_of_the_listing_or_of_the_active_one(row, base):
    known = turn_of(row=row, reads={1: [FULL, {"base_sha": base}]})
    assert [event[2] for event in known.calls if event[0] == "open"] == [BASE]
    seen = turn_of(row=row, reads={1: [FULL, {"base_sha": base}], 2: {"base_sha": BASE}}, main_head_sha=None)
    if row or base is not None:
        assert [event[2] for event in seen.calls if event[0] == "open"] == ([OTHER] if base == OTHER else [])
        assert (seen.writes, seen.decision) == (([], None) if base == OTHER else ([MARK], "base_unknown"))
    else:  # the next ready one shows it
        assert [event[2] for event in seen.calls if event[0] == "open"] == [BASE]


def test_a_stop_code_in_the_scan_marks_nothing():
    seen = turn_of(reads={3: {"ok": False, "code": "INTERNAL_ERROR"}})
    assert (seen.stopped, seen.asked, seen.writes, seen.results, seen.active) == (True, [], [], [(3, "INTERNAL_ERROR")], 1)
    assert seen.turn.batch_decision is None


@pytest.mark.parametrize(("answers", "options", "asked", "due"), [
    # The active one leaves the group, so it is owed the next turn.
    ([refused("EXAMPLE", 1)], {}, [[1, 2, 3], [2, 3]], 1),
    ([refused("PR_REVIEW_NOT_APPROVED", 1)], {"row": {"serial_due": 3}}, [[3, 1, 2], [3, 2]], 3),
    ([refused("EXAMPLE", 1)], {"row": {"serial_due": 3}, "high": (2,)}, [[3, 1, 2], [3, 2]], 3),  # a high one goes first
    # Another one that is first in the group has no turn of its own.
    ([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}}, [[3, 1, 2], [1, 2]], 3),
    # It goes alone: too few are left, or a debt waits already.
    ([refused("EXAMPLE", 1)], {"numbers": (1, 2)}, [[1, 2]], None),
    ([refused("EXAMPLE", 1)], {"row": {"serial_due": 3}}, [[3, 1, 2]], 3),
    ([refused("PR_REVIEW_NOT_APPROVED", 1)], {"numbers": (1, 2)}, [[1, 2]], None),
    ([refused("EXAMPLE", 2), refused("EXAMPLE", 3)], {}, [[1, 2, 3], [1, 3]], None),
], ids=str)
def test_a_refusal_of_a_member(answers, options, asked, due):
    seen = turn_of(*answers, **options)
    assert (seen.asked, seen.row.get("serial_due")) == (asked, due)
    batch = seen.row.get("batch")
    assert (seen.active, seen.writes) == ((None, []) if batch else (1, [MARK]))
    assert batch or seen.decision == "gate_refused"
