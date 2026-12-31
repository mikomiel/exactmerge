"""A batch passes an active pull request that waits, or ends its turn: never one that must land first, and no scan that costs too much."""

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
    HEAD,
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
NOT_OFFERED = object()


def turn_of(*answers, read=WAITS, reads=None, row=None, since=NOW - 1, numbers=(1, 2, 3, 4), high=(), batching="coalesce", red=False, withheld=(),
            attempt=NOT_OFFERED, refresh=None, merge=None, save=None, clock=lambda events: NOW, ended=False, full=None, reason=None, stop=False, free=False, missing=(), **listed):
    """One turn of all steps, with number 1 active. ``read`` is its read, ``reads`` has those of the others, and ``full`` what only ``inspect`` shows."""
    events, left, raised, stopped, past, before = [], list(answers), None, None, 0, None

    def inspect(kind):
        def answer(_, pr):
            events.append((kind, pr))
            given = read if pr == 1 else (reads or {}).get(pr, {})
            if isinstance(given, list):  # it has one value for each read
                given = given[min(events.count((kind, pr)), len(given)) - 1]
            return {**READY, **given, **((full or {}).get(pr, {}) if kind == "inspect" else {})}
        return answer

    def batch_open(_, prs, base):
        events.append(("open", prs, base))
        answer = left.pop(0) if left else opened(prs, base_sha=base)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def write(kind, answer):
        return lambda _, pr, *args: events.append((kind, pr, *args)) or answer

    def review_attempt(_, pr, inspected):
        assert (pr, inspected["head_sha"]) == (1, HEAD)
        events.append(("review", pr))
        answer = attempt[min(events.count(("review", pr)), len(attempt)) - 1] if isinstance(attempt, list) else attempt
        if isinstance(answer, Exception):
            raise answer
        return answer

    gate = SimpleNamespace(**{**dict.fromkeys(_OPERATIONS, pytest.fail), "batch_open": batch_open, "batch_merge": pytest.fail, "batch_abort": pytest.fail,
                              "inspect": inspect("inspect"), "inspect_batch_candidate": inspect("scan"),
                              "merge": write("merge", merge or refused("PR_MERGE_FAILED")), "mark_candidate": write("mark", {"ok": True, "changed": True}),
                              "refresh": write("refresh", refresh or {"ok": True, "head_sha": OTHER})})
    if attempt is not NOT_OFFERED:
        gate.review_attempt = review_attempt
    listed = {"main_head_sha": BASE, "head_refs": {}, "labels": {str(pr): ["queue/high"] if pr in high else [] for pr in numbers},
              "queue_label_events": {str(pr): HIGH for pr in high}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label="recovery"))
    row = deepcopy({"active": {**ACTIVE, "run": [7, 1], "wait_since": since, **(row or {}).get("active", {})}, "parked": {}, **{k: v for k, v in (row or {}).items() if k != "active"}})
    if free:
        row["active"] = None
    order, saved = sorted({*numbers} - {*missing}, key=facts.priorities.get), []
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: clock(events), TurnRules(EvidenceRules(True), batching=batching),
                          queued=sorted(numbers, key=facts.priorities.get), base_red=red, base_head=listed["main_head_sha"], withheld={*withheld}, sleep=lambda seconds: None)
    given = {"open_prs": frozenset(numbers), "save": save or (lambda: saved.append(deepcopy(row)) or events.append("save"))}
    try:
        for step in (batch_row, elect_row, active_row):
            assert not step(turn, row, facts, order, **given)
        before, past, turn.ended = deepcopy(row), len(events), turn.ended or ended
        turn.active_reason, turn.summary["authority_integrity_failed"] = reason or turn.active_reason, stop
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


@pytest.mark.parametrize(("since", "active"), [(LATE, None), (LATE + 1, 1)])
def test_one_that_nobody_reviews_loses_the_turn_after_an_hour(since, active, caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of(numbers=(1, 2, 3), reads={2: WAITS}, since=since)
    assert (seen.active, seen.row["parked"], seen.turn.ended, seen.stopped, seen.decision) == (active, {}, False, False, "too_few_ready")
    assert ("automerge: example#1 released after 3600s without a review, #3 can go" in caplog.messages) == (active is None)
    if active is None:
        assert (seen.turn.active_reason, seen.order[0], seen.saved[-1], "clear_candidates" in seen.row) == ("-", 3, seen.row, False)
    ahead = turn_of(numbers=(1, 2, 9), reads={9: {"refresh_first": True, **WAITS}}, since=since)
    assert (ahead.active, ahead.refreshed) == (active, [] if active is None else [9])
    assert turn_of(since=since).batch == [2, 3, 4]  # a batch comes first
    moved = turn_of(numbers=(1, 2), row={"active": {"progress": ["CI_RUN_QUEUED", NOW - 1]}}, since=since)
    assert moved.active == 1  # its CI did something in this hour


@pytest.mark.parametrize("reason", ["waiting_ci", "merging"])
def test_only_the_wait_for_a_review_can_end_so(reason):
    assert turn_of(numbers=(1, 2), since=LATE, reason=reason).active == 1


@pytest.mark.parametrize(("attempt", "active"), [
    ({"ok": True, "recovery_action": None}, None), ({"ok": True, "recovery_action": "none"}, None), ({"ok": True, "recovery_action": "wait"}, 1),
    ([{"ok": True, "recovery_action": "wait"}, {"ok": True, "recovery_action": "operator"}], None),
    ({"ok": False, "code": "OPERATION_NOT_OFFERED"}, None),
    ([{"ok": True, "recovery_action": "wait"}, {"ok": False, "code": "REVIEW_INCOMPLETE", "recovery_action": "operator"}], 1),
    ([{"ok": True, "recovery_action": "wait"}, {"ok": False, "code": "REVIEW_RESULT_INVALID"}], 1),
    (refused("REVIEW_RESULT_INVALID"), 1), (refused("X"), 1), (OSError("lost"), 1), (QueueStateError("X"), 1), ({"ok": 1}, 1)], ids=str)
def test_no_release_while_a_review_can_run(attempt, active):
    seen = turn_of(numbers=(1, 2), since=LATE, attempt=attempt)
    assert (seen.active, seen.calls[-1]) == (active, ("review", 1))
    assert (seen.raised, seen.turn.ended) == (attempt if isinstance(attempt, QueueStateError) else None, False)


def test_a_review_attempt_stop_code_ends_the_turn_without_releasing():
    attempt = [
        {"ok": True, "recovery_action": "wait"},
        {"ok": False, "code": "REVIEW_SUPERVISOR_UNAVAILABLE", "review_error": "DOWN", "private_flag": True},
    ]
    seen = turn_of(numbers=(1, 2), since=LATE, attempt=attempt)
    assert (seen.stopped, seen.turn.ended, seen.active) == (True, True, 1)
    assert (seen.turn.batch_halted, seen.decision) == ("REVIEW_SUPERVISOR_UNAVAILABLE", "REVIEW_SUPERVISOR_UNAVAILABLE")
    assert seen.turn.summary["authority_integrity_failed"] is True
    assert seen.results == [(1, "REVIEW_SUPERVISOR_UNAVAILABLE")]
    assert seen.turn.summary["results"][-1]["review_error"] == "DOWN"
    assert "private_flag" not in seen.turn.summary["results"][-1]


@pytest.mark.parametrize(("options", "reason", "due"), [
    ({"row": {"serial_due": 1}}, "active_owed", 1), ({"row": {"serial_due": 3}}, "debt", 3), ({"row": {"pending_splits": [[1]]}}, "active_suspect", None),
    ({"read": MARKED}, "full_run_active", None)], ids=str)
def test_a_release_for_what_no_batch_can_pass(options, reason, due):
    seen = turn_of(**options, since=LATE)
    assert (seen.asked, seen.active, seen.decision, seen.row.get("serial_due")) == ([], None, reason, due)
    assert seen.row.get("clear_candidates") == ([1] if reason == "full_run_active" else None)
    assert seen.scanned[-3:] == [2, 3, 4] or due
    for others in ({"missing": (2,)}, {"row": {"serial_due": 2, "pending_splits": [[2]]}}):  # with no turn, or never alone
        assert turn_of(numbers=(1, 2), since=LATE, **others).active == 1


@pytest.mark.parametrize("read", [{"ci_accepted_profile": "checks/c2"}, {"ci_state": "pending", "ci_review_accepted": True}], ids=str)
def test_a_full_run_that_is_not_proven_keeps_the_turn(read):
    seen = turn_of(read=MARKED | read, since=LATE)
    assert (seen.events, seen.active, seen.decision) == ([], 1, "full_run_active")


@pytest.mark.parametrize(("options", "active", "inspected"), [
    ({"high": (1,), "full": {2: {"merge_eligible": True}}}, None, [2]), ({"high": (1,)}, 1, [2]),  # it still needs its own full run
    ({"high": (1,), "row": {"serial_due": 1, "pending_splits": [[2]]}, "numbers": (1, 2, 3), "full": {3: {"merge_eligible": True}}}, None, [3]),
    ({"high": (1, 2)}, None, []), ({}, None, [])], ids=str)
def test_a_high_one_gives_the_turn_only_to_one_that_can_go(options, active, inspected):
    seen = turn_of(**{"numbers": (1, 2), "since": LATE, **options})
    assert (seen.active, [event[1] for event in seen.calls if event[0] == "inspect"]) == (active, inspected)


def test_a_stop_code_of_the_one_that_can_go_ends_the_turn():
    seen = turn_of(numbers=(1, 2), since=LATE, high=(1,), full={2: refused("INTERNAL_ERROR")})
    assert (seen.stopped, seen.turn.ended, seen.active, seen.results) == (True, True, 1, [(2, "INTERNAL_ERROR")])


def test_a_low_one_does_not_get_the_turn():
    low = turn_of(refused("EXAMPLE", 2), numbers=(1, 2, 3, 4, 5), high=(1,), withheld=(5,), full={5: {"merge_eligible": True}}, since=LATE)
    assert (low.asked, low.active, [event[1] for event in low.calls if event[0] == "inspect"]) == ([[2, 3, 4, 5]], 1, [3, 4])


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
    filled = turn_of(numbers=many, withheld=(30,), reads={2: WAITS}, clock=lambda events: NOW + 15 * sum(event[0] == "scan" for event in events))
    assert (filled.batch, filled.turn.batch_decision["scan_cut"]) == ([3, 4, 5, 30], "clock")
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
