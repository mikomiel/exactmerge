"""A batch passes an active pull request that waits: never one that must land first, and no scan that costs too much."""

from __future__ import annotations

import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_queue_before_mark import FULL, STALE, WAITS
from test_queue_before_mark import READY as SHOWN
from test_queue_coalesce import (
    ACTIVE,
    BASE,
    BRANCH,
    HIGH,
    OTHER,
    PARK,
    logged,
    opened,
    refused,
)

from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.policy import Unusable
from merge_guard.queue_active import _still_active, active_row
from merge_guard.queue_batch import batch_row
from merge_guard.queue_coalesce import overtake_row
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_rehearsal import STEPS
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

NOW, LATE = 10000, 10000 - 3600
READY = SHOWN | FULL
RUNS = {"ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS", "ci_reason": "CI_RUN_IN_PROGRESS"}
CHANGES = {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED", **WAITS}
RED = {"red": True, "labels": {"1": ["recovery"]}, "queue_label_events": {"1": {"recovery": {"actor": "owner", "added": True}}}}
MARKED = WAITS | {"merge_candidate": True}


def turn_of(*answers, read=WAITS, reads=None, row=None, since=NOW - 1, numbers=(1, 2, 3, 4), high=(), batching="coalesce", red=False, withheld=(),
            refresh=None, merge=None, save=None, clock=lambda events: NOW, ended=False, stop=False, free=False, **listed):
    """One turn of all steps, with number 1 active. ``read`` is its read, and ``reads`` has those of the others."""
    events, left, raised, stopped, past, before = [], list(answers), None, None, 0, None

    def inspect(kind):
        def answer(_, pr):
            events.append((kind, pr))
            given = read if pr == 1 else (reads or {}).get(pr, {})
            if isinstance(given, list):  # it has one value for each read
                given = given[min(events.count((kind, pr)), len(given)) - 1]
            return {**READY, **given}
        return answer

    def batch_open(_, prs, base):
        events.append(("open", prs, base))
        answer = left.pop(0) if left else opened(prs, base_sha=base)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def write(kind, answer):
        return lambda _, pr, *args: events.append((kind, pr, *args)) or answer

    gate = SimpleNamespace(**{**dict.fromkeys(_OPERATIONS, pytest.fail), "batch_open": batch_open, "batch_merge": pytest.fail, "batch_abort": pytest.fail,
                              "inspect": inspect("inspect"), "inspect_batch_candidate": inspect("scan"),
                              "merge": write("merge", merge or refused("PR_MERGE_FAILED")), "mark_candidate": write("mark", {"ok": True, "changed": True}),
                              "refresh": write("refresh", refresh or {"ok": True, "head_sha": OTHER})})
    listed = {"main_head_sha": BASE, "head_refs": {}, "labels": {str(pr): ["queue/high"] if pr in high else [] for pr in numbers},
              "queue_label_events": {str(pr): HIGH for pr in high}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label="recovery"))
    row = deepcopy({"active": {**ACTIVE, "run": [7, 1], "wait_since": since, **(row or {}).get("active", {})}, "parked": {}, **{k: v for k, v in (row or {}).items() if k != "active"}})
    if free:
        row["active"] = None
    order, saved = sorted(numbers, key=facts.priorities.get), []
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: clock(events), TurnRules(EvidenceRules(True), batching=batching),
                          queued=sorted(numbers, key=facts.priorities.get), base_red=red, base_head=listed["main_head_sha"], withheld={*withheld}, sleep=lambda seconds: None)
    given = {"open_prs": frozenset(numbers), "save": save or (lambda: saved.append(deepcopy(row)) or events.append("save"))}
    try:
        for step in (batch_row, elect_row, active_row):
            assert not step(turn, row, facts, order, **given)
        before, past, turn.ended = deepcopy(row), len(events), turn.ended or ended
        turn.summary["authority_integrity_failed"] = stop
        stopped = overtake_row(turn, row, facts, order, **given)
    except (Unusable, OSError, QueueStateError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    calls = [event for event in events[past:] if event != "save"]
    asked = [event[1] for event in calls if event[0] == "open"]
    assert all(1 not in group and len({*group} - {*withheld}) >= 3 for group in asked)  # the worst mistakes
    assert not {"merge", "mark"} & {event[0] for event in calls}
    return SimpleNamespace(row=row, before=before, calls=calls, events=events[past:], asked=asked, scanned=[event[1] for event in calls if event[0] == "scan"],
                           refreshed=[event[1] for event in calls if event[0] == "refresh"], active=(row["active"] or {}).get("pr"), saved=saved, turn=turn,
                           batch=[member["pr"] for member in (row.get("batch") or {"members": []})["members"]], raised=raised, stopped=stopped, order=order,
                           decision=(turn.batch_decision or {}).get("reason"), results=[(item["pr"], item.get("reason")) for item in turn.summary["results"]])


@pytest.mark.parametrize(("options", "reason"), [
    ({}, "waiting_review"), ({"read": RUNS}, "waiting_ci"), ({"read": {}}, "merging"),
    ({"read": WAITS | {"refresh_first": True}}, "waiting_review")], ids=str)
def test_a_batch_passes_one_that_waits(options, reason, caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of(**options, batching="off")
    assert (seen.turn.active_reason, seen.calls, seen.turn.batch_decision, seen.row) == (reason, [], None, seen.before)
    seen = turn_of(**options)
    assert (seen.asked, seen.batch, seen.row["serial_due"], seen.active) == ([[2, 3, 4]], [2, 3, 4], 1, None)
    assert (seen.decision, seen.turn.active_reason, seen.turn.ended, seen.stopped, seen.saved[-1]) == (None, "-", True, False, seen.row)
    assert logged(caplog)[-1]["passed"] == 1


@pytest.mark.parametrize(("options", "reason"), [
    ({"read": [STALE, {"head_sha": OTHER, **RUNS}]}, "refreshing"), ({"read": STALE, "refresh": refused("PR_REFRESH_X")}, "-"), ({"read": {}, "merge": {"ok": 1}}, "-"), ({"read": {"queue_hold": True}}, "-"), ({"read": {"ok": False, "code": "X"}}, "-")], ids=str)
def test_no_batch_passes_one_that_does_not_wait(options, reason):
    seen = turn_of(**options)
    assert (seen.turn.active_reason, seen.calls, seen.row) == (reason, [], seen.before)


def test_nothing_follows_a_failed_read_or_the_end_of_the_turn():
    seen = turn_of(read={"ok": False, "code": "X"})
    assert (seen.calls, seen.events, seen.decision, seen.active) == ([], [], "active_unreadable", 1)
    assert turn_of(ended=True).events == turn_of(stop=True).events == []
    assert STEPS.index(overtake_row) == STEPS.index(active_row) + 1


@pytest.mark.parametrize(("inspected", "reason"), [
    (READY, "-"), (READY | WAITS, "waiting_review"), (READY | WAITS | RUNS, "-"), (READY | WAITS | {"ci_state": "pending", "ci_review_accepted": True}, "waiting_review"),
    (READY | WAITS | {"ci_state": "red"}, "-")], ids=str)
def test_why_one_with_a_result_is_still_active(inspected, reason):
    assert _still_active(inspected, {"outcome": "retained"}, limited=False, refused=False) == reason


def test_the_turn_of_an_election_already_looked_for_a_batch():
    seen = turn_of(free=True, reads={pr: [WAITS, {}] for pr in (2, 3, 4)})
    assert (seen.active, seen.turn.active_reason, seen.calls, seen.decision) == (1, "waiting_review", [], "too_few_ready")


@pytest.mark.parametrize(("options", "reason"), [
    ({"main_head_sha": None}, "no_overtake"), ({"head_refs": {"99": BRANCH}}, "no_overtake"), (RED, "main_red"),
    ({"read": {"ci_accepted_profile": "checks/c2"}, "withheld": (1,)}, "candidate_marked"),
    ({"read": MARKED}, "full_run_active"), ({"row": {"active": {"scanned": NOW - 299}}}, "scan_throttled"), ({"row": {"active": {"scanned": NOW}}}, "scan_throttled"),
    ({"row": {"serial_due": 1}}, "active_owed"), ({"row": {"pending_splits": [[1]]}}, "active_suspect"),
], ids=str)
def test_what_keeps_the_batch_away(options, reason):
    seen = turn_of(**options)
    assert (seen.events, seen.active, seen.decision) == ([], 1, reason)


@pytest.mark.parametrize("last", [NOW - 300, NOW + 1], ids=["old", "from the future"])
def test_the_scan_is_recorded_before_the_first_read(last):
    seen = turn_of(row={"active": {"scanned": last}}, reads={2: WAITS})
    assert (seen.events[0], seen.scanned, seen.row["active"]["scanned"], seen.asked) == ("save", [2, 3, 4], NOW, [])
    assert all(row["active"]["scanned"] == NOW for row in seen.saved[-1:])
    owed = turn_of(row={"serial_due": 2, "active": {"scanned": last}})
    assert owed.events[:2] == ["save", ("scan", 2)]


def test_a_record_that_cannot_be_saved_ends_the_pass():
    saves = []

    def save():
        saves.append(1)
        if len(saves) > 1:  # the first one is of the step before
            raise QueueStateError("X")
    seen = turn_of(save=save)
    assert isinstance(seen.raised, QueueStateError) and seen.calls == []


@pytest.mark.parametrize(("options", "calls", "reason", "due"), [
    ({}, [("scan", 3)], "debt", 3), ({"reads": {3: {"ok": False, "code": "X"}}}, [("scan", 3)], "debt", 3),
    ({"reads": {3: {"ok": False, "code": "X", **CHANGES}}}, [("scan", 3)], "debt", 3),
], ids=str)
def test_a_debt_to_another_one_comes_first(options, calls, reason, due):
    seen = turn_of(row={"serial_due": 3}, **options)
    assert (seen.calls, seen.decision, seen.row["serial_due"], seen.active) == (calls, reason, due, 1)


def test_a_debt_that_nobody_can_pay_ends():
    seen = turn_of(row={"serial_due": 3}, reads={3: CHANGES}, numbers=(1, 2, 3, 4, 5))
    assert (seen.scanned, seen.asked, seen.row["serial_due"]) == ([3, 2, 3, 4, 5], [[2, 4, 5]], 1)
    parked = turn_of(row={"serial_due": 3, "parked": {"3": PARK}}, numbers=(1, 2, 3, 4, 5))
    assert (parked.scanned, parked.asked) == ([2, 4, 5], [[2, 4, 5]])


@pytest.mark.parametrize("options", [{"row": {"serial_due": 3}, "reads": {3: refused("INTERNAL_ERROR")}}, {"reads": {3: refused("INTERNAL_ERROR")}}], ids=str)
def test_a_stop_code_ends_the_turn(options):
    seen = turn_of(**options, since=LATE)
    assert seen.calls[-1] == ("scan", 3) and seen.scanned.count(3) == 1
    assert (seen.stopped, seen.turn.ended, seen.asked, seen.active, seen.results) == (True, True, [], 1, [(3, "INTERNAL_ERROR")])


def test_a_batch_that_passes_needs_three_others_that_are_not_low(caplog):
    caplog.set_level(logging.INFO)
    few = turn_of(reads={4: WAITS}, since=LATE + 1)
    assert (few.asked, few.active, few.decision, few.turn.priorities) == ([], 1, "too_few_ready", {})
    assert few.turn.batch_decision["left_out"] == {"not_approved": [4]}  # the active one is in no list
    assert {key: logged(caplog)[-1][key] for key in ("event", "head_pr", "reason", "dropped")} == {
        "event": "batch_skipped", "head_pr": 1, "reason": "insufficient_members", "dropped": []}
    low = turn_of(withheld=(4, 5), numbers=(1, 2, 3, 4, 5))
    assert (low.scanned, low.asked, low.active) == ([2, 3], [], 1)  # the low ones are not even read
    more = turn_of(withheld=(5,), numbers=(1, 2, 3, 4, 5))
    assert more.asked == [[2, 3, 4, 5]]


def test_a_refusal_gives_nobody_the_turn(caplog):
    caplog.set_level(logging.INFO)
    named = turn_of(refused("EXAMPLE", 2), numbers=(1, 2, 3, 4, 5))
    assert (named.asked, named.active, named.row["serial_due"]) == ([[2, 3, 4, 5], [3, 4, 5]], None, 1)
    few = turn_of(refused("EXAMPLE", 2))
    assert (few.asked, few.active, few.decision, few.turn.priorities, few.order) == ([[2, 3, 4]], 1, "too_few_ready", {}, [1, 2, 3, 4])
    unnamed = turn_of(refused("EXAMPLE"))
    assert (unnamed.active, unnamed.decision, unnamed.results, unnamed.turn.priorities) == (1, "EXAMPLE", [(1, "EXAMPLE")], {})
    assert (unnamed.turn.ended, unnamed.order) == (False, [1, 2, 3, 4])
    off = turn_of(refused("STAGING_BATCH_DISABLED"))
    assert (off.decision, logged(caplog)[-1]["event"], logged(caplog)[-1]["reason"]) == ("gate_refused", "batch_skipped", "disabled")
    halt = turn_of(refused("GATE_LOCK_BUSY"), since=LATE)
    assert (halt.turn.ended, halt.active, halt.results) == (True, 1, [(1, "GATE_LOCK_BUSY")])
    for answer in (OSError("lost"), QueueStateError("X"), {"ok": 1}):
        lost = turn_of(answer, since=LATE)
        assert lost.raised and lost.turn.ended and lost.active == 1 and lost.calls[-1][0] == "open"


@pytest.mark.parametrize("options", [{"numbers": (1, 2, 3)}, {"read": MARKED}, {"row": {"serial_due": 1}}, {"row": {"serial_due": 3}}, {"row": {"pending_splits": [[1]]}}], ids=str)
def test_one_that_nobody_reviews_keeps_the_turn(options):
    seen = turn_of(**options, since=LATE)
    assert (seen.active, seen.asked, seen.turn.ended, seen.row["parked"], seen.order[0]) == (1, [], False, {}, 1)


def test_a_scan_to_pass_ends_at_a_full_batch_or_after_a_minute(caplog):
    caplog.set_level(logging.INFO)
    many = tuple(range(1, 31))
    full = turn_of(numbers=many)
    assert (full.scanned, full.batch, full.turn.batch_decision["scan_cut"]) == ([*range(2, 10)], [*range(2, 10)], "batch_full")
    assert full.turn.batch_decision["left_out"]["not_read"] == [*range(10, 31)]
    waits = turn_of(numbers=many, reads=dict.fromkeys(many, WAITS))
    assert (waits.scanned, waits.turn.batch_decision["scan_cut"]) == ([*range(2, 18)], "inspection_limit")
    assert not [event for event in logged(caplog) if event["event"] == "batch_scan_cut"]
    slow = turn_of(numbers=many, reads={2: WAITS}, clock=lambda events: NOW + 15 * sum(event[0] == "scan" for event in events))
    assert (slow.scanned, slow.batch, slow.turn.batch_decision["scan_cut"]) == ([2, 3, 4, 5], [3, 4, 5], "clock")
    ticks = iter([NOW, NOW, NOW, NOW + 60])  # a clock that goes back does not start the scan again
    back = turn_of(numbers=many, row={"active": {"progress": ["CI_RUN_QUEUED", 1]}}, clock=lambda events: next(ticks, NOW) if ("scan", 3) in events else NOW)
    assert (back.scanned, back.turn.batch_decision["scan_cut"]) == ([2, 3, 4, 5, 6], "clock")
    assert next(event for event in logged(caplog) if event["event"] == "batch_scan_cut") == {
        "event": "batch_scan_cut", "repository": "example", "head_pr": 1, "inspected": 4, "ready": 3}


@pytest.mark.parametrize(("answers", "options", "point"), [
    ((), {"numbers": (1, 2, 3)}, "overtake"), ((), {}, "after_batch"), ((refused("EXAMPLE"),), {}, "overtake"),
    ((), {"numbers": (1, 2, 3), "reads": {}}, None)], ids=str)
def test_the_refresh_ahead_beside_a_batch_that_passes(answers, options, point, caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of(*answers, **{"reads": {9: {"refresh_first": True, **WAITS}}, **options, "numbers": (*options.get("numbers", (1, 2, 3, 4)), 9)})
    ahead = [(event["pr"], event["point"]) for event in logged(caplog) if event["event"] == "refresh_ahead"]
    assert ahead == ([(9, point)] if point else []) and seen.refreshed == [pr for pr, _ in ahead]
    assert 1 not in seen.refreshed


@pytest.mark.parametrize(("again", "refreshed"), [(STALE, 2), ({}, 9)], ids=["an older base", "nothing to refresh"])
def test_the_refresh_of_one_whose_approval_was_refused_comes_first(again, refreshed, caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of(refused("PR_REVIEW_NOT_APPROVED", 2), reads={2: [{}, again], 9: {"refresh_first": True, **WAITS}}, numbers=(1, 2, 3, 4, 9))
    assert (seen.asked, seen.active, seen.refreshed, logged(caplog)[-1]["point"]) == ([[2, 3, 4]], 1, [refreshed], "overtake")
