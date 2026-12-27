"""A recorded batch: when it stays or is aborted, how long it waits, and what is cleaned up after it."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from itertools import pairwise
from types import SimpleNamespace

import pytest

from merge_guard import queue_batch, queue_coalesce
from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_active import active_row
from merge_guard.queue_batch import _RETRYABLE, batch_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, stall_since, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

BASE, HEAD, OTHER, BRANCH = "a" * 40, "b" * 40, "c" * 40, "mq/main/staging-1"
BATCH = {"pr": 9, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "run": [7, 1], "wait_since": 1, "rerun_used": False,
         "members": [{"pr": 1, "head": OTHER, "base": BASE, "claim": "d" * 64, "review": "none"}]}
OPEN = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green", "ci_run_id": 7,
        "ci_run_attempt": 1}
ACTIVE = {"pr": 1, "head": OTHER, "base": BASE, "run": [None, None], "wait_since": 3590, "started": True}
MOVED, UNREAD, GONE = {"main": OTHER}, {"refs": None}, {"refs": {"1": "task/x"}, "pulls": [1]}
ORPHAN, UNPROVEN = "BATCH_ORPHAN_UNTRUSTED", {"ok": False, "code": "BATCH_OWNERSHIP_UNPROVEN"}
CLOSED, UNKNOWN, ABSENT = {"pr_state": "closed"}, "PR_STATE_UNKNOWN", "OPERATION_NOT_OFFERED"


def turn_of(read=None, *, abort=None, batch=BATCH, active=None, batching="off", main=BASE, pulls=(1, 9),
            refs=(("1", "task/x"), ("9", BRANCH))):
    """One turn. Number 1 is ready, so it is elected or followed as soon as something lets it.

    The adapter does not offer ``batch_merge``, so its code shows where the step asks for the merge.
    """
    calls, saved, raised, stopped = [], [], None, False

    def answered(call, answer):
        assert call != 1 or saved[-1]["batch"] is None  # a cleared record is saved before the next read
        calls.append(call)
        if isinstance(answer, Exception):
            raise answer
        return answer

    reads = {1: {**OPEN, "head_sha": OTHER}, 9: read if isinstance(read, Exception) else {**OPEN, "ci_state": "pending", **(read or {})}}
    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect = lambda _, pr: answered(pr, reads[pr])
    gate.batch_abort = lambda *given: answered(given, abort or {"ok": True})
    listed, numbers = {"main_head_sha": main, "head_refs": refs and dict(refs)}, list(pulls)
    facts = listing_facts(listed, numbers, QueueRules("owner"))
    row = deepcopy({"active": active, "parked": {}, "batch": batch})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 3600, TurnRules(batching=batching))
    try:
        stopped = any(step(turn, row, facts, numbers, open_prs=frozenset(pulls), save=lambda: saved.append(deepcopy(row)))
                      for step in (prepare_row, batch_row, elect_row, active_row))
    except (QueueStateError, Unusable, OSError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    aborts = [call for call in calls if isinstance(call, tuple)]
    assert aborts in ([], [("example", 9, BRANCH, HEAD)])  # the values of the record, never of the read
    if turn.ended or raised:  # the row is unchanged, and nothing else was read
        assert (row["batch"], row["active"], saved[-1]["batch"], 1 in calls) == (batch, active, batch, False)
    else:
        assert (row["batch"], row["active"]["pr"], saved[-1]["batch"]) == (None, 1, None)
    result = (turn.summary["results"] or [{"reason": None, "pr": None}])[0]
    return SimpleNamespace(reason=result["reason"], pr=result["pr"], aborted=bool(aborts), row=row, turn=turn,
                           raised=raised, stopped=stopped, calls=calls, error=turn.summary.get("error"))


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize(("read", "options", "reason", "aborted"), [
    # One reason alone. No reason: the batch is cleared, and number 1 gets the turn.
    *[(read, {}, "BATCH_WAIT", False) for read in (
        {}, {"pr_state": "draft"}, {"base_sha": None},
        {"ci_state": None, "ci_run_conclusion": "success"}, {"ci_state": "GREEN"}, {"ci_state": True})],
    *[(read, {}, ABSENT, False) for read in ({"ci_state": "green"}, {"ci_state": "green", "pr_state": "draft"}, {"pr_state": "merged"})],
    ({}, {"main": None}, "BATCH_WAIT", False),
    (CLOSED, {}, None, True),
    ({"queue_hold": True}, {}, "BATCH_HELD", False),
    ({}, MOVED, None, True),
    ({"base_sha": OTHER}, {}, None, True),
    ({"ci_state": "red", "ci_run_conclusion": "failure"}, {}, None, True),  # this gate offers no rerun
    ({"head_sha": OTHER}, {}, ORPHAN, False),
    ({"head_sha": None}, {}, ORPHAN, False),
    ({}, GONE, UNKNOWN, False),
    *[({"pr_state": state}, {}, UNKNOWN, False) for state in (None, "OPEN", ["open"])],
    ({"ok": False, "code": "EXAMPLE"}, {}, "EXAMPLE", False),
    (OSError(), {}, "CANDIDATE_ERROR:OSError", False),
    # The order: the first one decides.
    (CLOSED, UNREAD, "BATCH_LISTING_UNREADABLE", False),
    (CLOSED, {"refs": {"9": BRANCH + "2"}}, ORPHAN, False),
    (CLOSED, {"refs": {"9": BRANCH, "8": BRANCH}}, ORPHAN, False),
    ({"ok": False, "code": "EXAMPLE", **CLOSED}, MOVED, "EXAMPLE", False),
    ({"pr_state": "merged", "queue_hold": True, "base_sha": OTHER}, {**MOVED, **GONE}, ABSENT, False),
    ({"pr_state": "merged", "head_sha": OTHER}, MOVED, ORPHAN, False),
    ({**CLOSED, "head_sha": OTHER, "queue_hold": True}, GONE, None, True),
    ({"queue_hold": True}, {**MOVED, **GONE}, UNKNOWN, False),
    ({"pr_state": None, "queue_hold": True}, MOVED, UNKNOWN, False),
    ({"queue_hold": True, "head_sha": OTHER, "base_sha": OTHER}, MOVED, "BATCH_HELD", False),
    ({"head_sha": OTHER}, MOVED, None, True),
    ({"head_sha": OTHER, "base_sha": OTHER}, {}, ORPHAN, False),
    # A green one that an earlier rule stops is not merged.
    *[({"ci_state": "green", **read}, options, reason, aborted) for read, options, reason, aborted in (
        ({"queue_hold": True}, {}, "BATCH_HELD", False), ({"head_sha": OTHER}, {}, ORPHAN, False), ({}, GONE, UNKNOWN, False),
        ({}, MOVED, None, True), ({"base_sha": OTHER}, {}, None, True), ({"pr_state": None}, {}, UNKNOWN, False))],
])
@pytest.mark.parametrize("active", [None, ACTIVE], ids=["free", "beside-an-active-one"])
def test_the_first_rule_that_fits_decides(read, options, reason, aborted, active):
    seen = turn_of(read, active=active, **options)
    assert (seen.reason, seen.aborted, seen.stopped) == (reason, aborted, False)
    assert seen.error == (None if reason in {None, "BATCH_WAIT", *_RETRYABLE} else reason)
    assert seen.pr in (None, 8 if "8" in (options.get("refs") or ()) else 9)
    if read is CLOSED and options:
        assert seen.calls == []  # a listing that is not proven permits no read and no abort


@pytest.mark.parametrize("read", [CLOSED, {"base_sha": OTHER}], ids=["closed", "open"])
@pytest.mark.parametrize(("answer", "reason", "error"), [
    ({"ok": False, "code": "EXPECTED_REFS_CHANGED"}, "EXPECTED_REFS_CHANGED", False),
    (OperationRefused("EXPECTED_REFS_CHANGED"), "EXPECTED_REFS_CHANGED", False),
    (OperationRefused(None), "BATCH_ABORT_FAILED", True),
    ({"ok": False, "code": "OPERATION_NOT_OFFERED"}, "OPERATION_NOT_OFFERED", True),
    ({"ok": False, "code": "INTERNAL_ERROR"}, "INTERNAL_ERROR", True),
    (UNPROVEN, ORPHAN, True),
])
def test_a_refused_abort_keeps_the_record(caplog, read, answer, reason, error):
    seen = turn_of(read, abort=answer)
    if answer is UNPROVEN and read is CLOSED:  # not ours, and nothing is left to do
        assert (seen.reason, seen.row["batch"], caplog.records[-1].levelname) == (None, None, "WARNING")
        return
    assert (seen.aborted, seen.reason, seen.error) == (True, reason, reason if error else None)
    assert seen.stopped is (reason == "INTERNAL_ERROR") is seen.turn.summary["authority_integrity_failed"]


@pytest.mark.parametrize("error", [OSError("lost"), QueueStateError("X"), {"ok": 1}], ids=["os", "state", "unusable"])
def test_an_unknown_abort_ends_the_pass_with_the_record(error):
    seen = turn_of(CLOSED, abort=error)
    assert (seen.aborted, seen.raised is None, seen.reason) == (True, False, None)


@pytest.mark.parametrize("batching", ["off", "coalesce", "drain"])
@pytest.mark.parametrize("active", [None, ACTIVE], ids=["free", "active"])
def test_without_a_batch(batching, active):
    halted = turn_of(batch=None, batching=batching, active=active, pulls=(1,))  # number 9 has only a branch
    expected = (None, None) if batching == "off" or active else (ORPHAN, 9)
    assert (halted.reason, halted.pr, halted.aborted) == (*expected, False)
    assert turn_of(batch=None, batching=batching, active=active, **GONE).turn.ended is False
    if batching != "off":
        halted = turn_of(batch=None, batching=batching, active=active, refs=None)
        assert (halted.reason, halted.pr) == ("BATCH_LISTING_UNREADABLE", 0)


@pytest.mark.parametrize("step", [elect_row, active_row])
def test_an_ended_turn_reads_nothing(step):
    turn = RepositoryTurn("example", None, lambda: 5, queued=[1], ended=True)
    facts = listing_facts({"head_refs": {}}, [1], QueueRules("owner"))
    row = {"active": ACTIVE if step is active_row else None, "parked": {}}
    assert step(turn, row, facts, [1], open_prs=(1,), save=pytest.fail) is False
    assert turn.summary["results"] == []


@pytest.mark.parametrize("value", ["on", None, []])
def test_an_unknown_batching_is_refused(value):
    assert TurnRules().batching == "off"
    with pytest.raises(ValueError, match="batching"):
        TurnRules(batching=value)


@pytest.mark.parametrize(("left", "level"), [(True, "WARNING"), (1, "INFO")])
def test_the_log_names_a_branch_that_stays(caplog, left, level):
    caplog.set_level(logging.INFO)
    turn_of(main=OTHER, abort={"ok": True, "branch_left": left})
    event = json.loads(caplog.messages[-1].split("batch_event ")[1])
    assert (caplog.records[-1].levelname, "branch_left" in event) == (level, left is True)
    assert (event["event"], event["reason"], event["staging_pr"]) == ("batch_aborted", "main_moved", 9)


@pytest.mark.parametrize("refs", [{"1" * 5000: "x"}, {"08": "x"}, {"8": ""}])
def test_one_damaged_branch_entry_makes_all_unknown(refs):
    assert listing_facts({"head_refs": {"9": BRANCH, **refs}}, [9], QueueRules("owner")).staging is None


QUEUED, RUNNING, MISSING = "CI_RUN_QUEUED", "CI_RUN_IN_PROGRESS", "CI_RUN_MISSING"
LATE = {"run": [8, 1], "wait_since": 3600}  # what a new run at the time 3600 writes


def step_of(row, read=None, *, now=3600, batching="drain", pulls=(1, 2, 3, 9), results=(), abort=None, **listed):
    """Run only the step. Each save has a change, and each change is saved."""
    states = [deepcopy(row)]
    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect = lambda *_: {**OPEN, "ci_state": "pending", **read}
    gate.batch_abort = lambda *_: abort or {"ok": True}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: now, TurnRules(batching=batching))
    turn.summary["results"] += results
    refs = {"9": BRANCH} if row.get("batch") else {}
    facts = listing_facts({"main_head_sha": BASE, "head_refs": refs, **listed}, list(pulls), QueueRules("owner"))
    assert batch_row(turn, row, facts, list(pulls), open_prs=pulls, save=lambda: states.append(deepcopy(row))) is False
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    assert states[-1] == row and all(old != new for old, new in pairwise(states))
    return turn


def events(caplog):
    return [json.loads(text.split("batch_event ")[1]) for text in caplog.messages]


@pytest.mark.parametrize(("record", "read", "changed"), [
    # A new run or attempt starts the wait again, whatever its state is.
    ({}, {"ci_run_id": 8}, LATE),
    ({}, {"ci_run_attempt": 2}, {**LATE, "run": [7, 2]}),
    ({"run": [None, None]}, {}, {**LATE, "run": [7, 1]}),
    *[({}, {"ci_run_id": 8, "ci_reason": QUEUED, **done}, LATE) for done in (
        {"ci_state": "green"}, {"ci_state": "red"}, {"ci_run_conclusion": "failure"}, {"ci_run_conclusion": "startup_failure"})],
    # The same run, or a read without it, does not.
    ({}, {}, {}),
    ({}, {"ci_run_id": None, "ci_run_attempt": None}, {}),
    ({}, {"ci_run_attempt": None}, {}),
    ({"run": [None, None]}, {"ci_run_id": None, "ci_run_attempt": None}, {}),
    # The first state takes the start of the wait. Another one has the time of its read.
    ({}, {"ci_reason": QUEUED}, {"progress": [QUEUED, 1]}),
    ({}, {"blocking_reason": MISSING}, {"progress": [MISSING, 1]}),
    ({"progress": [QUEUED, 30]}, {"ci_reason": QUEUED}, {}),
    ({"progress": [QUEUED, 30]}, {"ci_reason": RUNNING, "blocking_reason": QUEUED}, {"progress": [RUNNING, 3600]}),
    ({"progress": [QUEUED, 30]}, {"ci_reason": "CI_API_UNAVAILABLE"}, {}),
    ({"progress": [QUEUED, 30]}, {"ci_run_id": 8, "ci_reason": QUEUED}, LATE),
    # A run that ended has no state to note.
    *[({"progress": [QUEUED, 30]}, {"ci_reason": RUNNING, **done}, {}) for done in (
        {"ci_state": "green"}, {"ci_state": "red"}, {"ci_run_conclusion": "timed_out"}, {"ci_run_conclusion": "startup_failure"})],
])
def test_only_a_new_run_or_state_moves_the_wait(caplog, monkeypatch, record, read, changed):
    # tests/test_queue_batch_red.py has what a failed run does after this.
    monkeypatch.setattr(queue_batch, "_failed", lambda turn, *_: queue_batch._end(turn, 9, "BATCH_WAIT"))
    caplog.set_level(logging.INFO)
    batch = {**BATCH, **record}
    row = {"active": None, "parked": {}, "batch": deepcopy(batch), "serial_due": 5, "pending_splits": [[5]]}
    turn = step_of(row, read)
    assert row == {"active": None, "parked": {}, "batch": {**batch, **changed}, "serial_due": 5, "pending_splits": [[5]]}
    reason = ABSENT if read.get("ci_state") == "green" else "BATCH_WAIT"  # a green run is noted before the merge
    assert (turn.ended, turn.summary["results"]) == (True, [{"pr": 9, "outcome": "retained", "reason": reason}])
    assert [event for event in events(caplog) if event["event"] != "batch_halted"] == ([] if "run" not in changed else [{
        "event": "batch_ci_run", "repository": "example", "staging_pr": 9,
        "ci_run_id": changed["run"][0], "ci_run_attempt": changed["run"][1]}])


def test_the_wait_grows_while_no_new_run_comes():
    row = {"active": None, "parked": {}, "batch": {**deepcopy(BATCH), "run": [None, None]}}
    lost = {"ci_run_id": None, "ci_run_attempt": None, "ci_reason": MISSING}
    for now, read in enumerate((lost, {}, lost, {}, {"ci_run_attempt": None}, {"ci_reason": RUNNING}, lost, {"ci_reason": RUNNING}), 100):
        step_of(row, read, now=now)
    assert (row["batch"]["run"], row["batch"]["progress"], stall_since(row["batch"])) == ([7, 1], [RUNNING, 105], 105)


@pytest.mark.parametrize("read", [
    {"pr_state": "merged"}, {"pr_state": "x"}, {"queue_hold": True}, {"head_sha": OTHER}, {"ok": False, "code": "EXAMPLE"},
    {"pr_state": "closed"}, {"base_sha": OTHER}])
def test_a_batch_that_an_earlier_rule_stops_gets_no_run(read):
    row = {"active": None, "parked": {}, "batch": deepcopy(BATCH), "serial_due": 5, "pending_splits": [[5]]}
    before = deepcopy(row)
    step_of(row, {"ci_run_id": 8, "ci_reason": QUEUED, **read}, abort={"ok": False, "code": "EXAMPLE"})
    assert row == before


NOTE = {"1": [OTHER, 9, None, 1], "2": [OTHER, 9, None, 0]}
SPLITS = {"pending_splits": [[1, 2], [3]], "suspects": NOTE}
LANDED, WAITS = {"pr": 1, "outcome": "merged"}, {"pr": 1, "outcome": "retained", "reason": "X"}


@pytest.mark.parametrize("batch", [None, BATCH], ids=["no-batch", "cleared"])
@pytest.mark.parametrize(("row", "options", "left"), [
    # Only one that landed or is not open is no suspect any more.
    (SPLITS, {}, SPLITS),
    (SPLITS, {"results": [WAITS]}, SPLITS),
    (SPLITS, {"drafts": [1], "labels": {"1": ["gate/hold"], "2": [], "3": []}}, SPLITS),
    ({**SPLITS, "parked": {"1": {"reason": "stuck", "head": OTHER, "run": [None, None], "review": [None, None]}}}, {}, None),
    (SPLITS, {"results": [LANDED]}, {"pending_splits": [[2], [3]], "suspects": {"2": NOTE["2"]}}),
    (SPLITS, {"pulls": (2, 3)}, {"pending_splits": [[2], [3]], "suspects": {"2": NOTE["2"]}}),
    (SPLITS, {"pulls": (1, 2)}, {"pending_splits": [[1, 2]], "suspects": NOTE}),
    (SPLITS, {"pulls": (3,)}, {"pending_splits": [[3]]}),
    (SPLITS, {"pulls": (2,), "results": [LANDED]}, {"pending_splits": [[2]], "suspects": {"2": NOTE["2"]}}),
    (SPLITS, {"pulls": ()}, {}),
    ({"suspects": NOTE}, {"pulls": ()}, {"suspects": NOTE}),  # no group, so nothing to compare
])
def test_a_free_turn_forgets_only_the_suspects_that_left(monkeypatch, batch, row, options, left):
    monkeypatch.setattr(queue_coalesce, "run_split", lambda *_, **__: None)  # the clean-up alone
    fixed = {"active": None, "parked": {}, "batch": None}
    options = {**options, "pulls": (*options.get("pulls", (1, 2, 3)), *((9,) if batch else ()))}
    for batching in ("drain", "coalesce", *(("off",) if batch else ())):
        now = {**fixed, **deepcopy(row), "batch": deepcopy(batch)}
        assert step_of(now, {"pr_state": "closed"}, batching=batching, **options).ended is False
        assert now == {**fixed, **(row if left is None else left)}


@pytest.mark.parametrize(("options", "reason"), [
    ({}, None), ({"pulls": (1, 3)}, "gone"), ({"drafts": [2]}, "draft"), ({"drafts": [1], "labels": {"2": []}}, None),
    ({"labels": {"2": ["gate/hold"]}, "drafts": [2]}, "held"), ({"parked": "2"}, "parked"), ({"parked": "1"}, None)])
def test_an_owed_turn_ends_when_its_owner_cannot_land(caplog, options, reason):
    caplog.set_level(logging.INFO)
    parked = {options.pop("parked", "3"): {"reason": "stuck", "head": OTHER, "run": [None, None], "review": [None, None]}}
    row = {"active": None, "parked": parked, "serial_due": 2, "pending_splits": [[1]]}
    step_of(row, **options)
    assert row == {"active": None, "parked": parked, "pending_splits": [[1]], **({} if reason else {"serial_due": 2})}
    assert events(caplog) == ([{"event": "serial_due_dropped", "repository": "example", "pr": 2, "reason": reason}] if reason else [])


def test_the_clean_up_waits_for_a_free_turn():
    row = {"active": ACTIVE, "parked": {}, **SPLITS, "serial_due": 5}
    for batching in ("off", "coalesce", "drain"):
        now = deepcopy(row)
        step_of(now, batching=batching, pulls=())
        assert now == row
        now["batch"] = deepcopy(BATCH)  # it is cleared, and the active one has the turn
        step_of(now, {"pr_state": "closed"}, batching=batching, pulls=(9,))
        assert now == {**row, "batch": None}


@pytest.mark.parametrize("row", [SPLITS, {"suspects": NOTE}, {"pending_splits": [[3]]}, {"pending_splits": []}, {}])
def test_without_batching_the_suspects_are_removed(row):
    now = {"active": None, "parked": {}, "serial_due": 5, **deepcopy(row)}
    step_of(now, batching="off")
    assert now == {"active": None, "parked": {}, "serial_due": 5}
