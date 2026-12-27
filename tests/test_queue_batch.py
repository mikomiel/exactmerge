"""A recorded batch: when it stays, when it is aborted, and that nothing gets a turn beside it."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_active import active_row
from merge_guard.queue_batch import _RETRYABLE, batch_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

BASE, HEAD, OTHER, BRANCH = "a" * 40, "b" * 40, "c" * 40, "mq/main/staging-1"
BATCH = {"pr": 9, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "run": [7, 1], "wait_since": 1, "rerun_used": False,
         "members": [{"pr": 1, "head": OTHER, "base": BASE, "claim": "d" * 64, "review": "none"}]}
OPEN = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green", "ci_run_id": 8}
ACTIVE = {"pr": 1, "head": OTHER, "base": BASE, "run": [None, None], "wait_since": 99990, "started": True}
MOVED, UNREAD, GONE = {"main": OTHER}, {"refs": None}, {"refs": {"1": "task/x"}, "pulls": [1]}
ORPHAN, UNPROVEN = "BATCH_ORPHAN_UNTRUSTED", {"ok": False, "code": "BATCH_OWNERSHIP_UNPROVEN"}
CLOSED, UNKNOWN = {"pr_state": "closed"}, "PR_STATE_UNKNOWN"


def turn_of(read=None, *, abort=None, batch=BATCH, active=None, batching="off", main=BASE, pulls=(1, 9),
            refs=(("1", "task/x"), ("9", BRANCH))):
    """One turn. Number 1 is ready, so it is elected or followed as soon as something lets it."""
    calls, saved, raised, stopped = [], [], None, False

    def answered(call, answer):
        assert call != 1 or saved[-1]["batch"] is None  # a cleared record is saved before the next read
        calls.append(call)
        if isinstance(answer, Exception):
            raise answer
        return answer

    reads = {1: {**OPEN, "head_sha": OTHER}, 9: read if isinstance(read, Exception) else {**OPEN, **(read or {})}}
    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect = lambda _, pr: answered(pr, reads[pr])
    gate.batch_abort = lambda *given: answered(given, abort or {"ok": True})
    listed, numbers = {"main_head_sha": main, "head_refs": refs and dict(refs)}, list(pulls)
    facts = listing_facts(listed, numbers, QueueRules("owner"))
    row = deepcopy({"active": active, "parked": {}, "batch": batch})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100000, TurnRules(batching=batching))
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


@pytest.mark.parametrize(("read", "options", "reason", "aborted"), [
    # One reason alone. No reason: the batch is cleared, and number 1 gets the turn.
    *[(read, {}, "BATCH_WAIT", False) for read in (
        {}, {"pr_state": "draft"}, {"ci_state": "red", "ci_run_conclusion": "failure"}, {"base_sha": None}, {"pr_state": "merged"})],
    ({}, {"main": None}, "BATCH_WAIT", False),
    (CLOSED, {}, None, True),
    ({"queue_hold": True}, {}, "BATCH_HELD", False),
    ({}, MOVED, None, True),
    ({"base_sha": OTHER}, {}, None, True),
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
    ({"pr_state": "merged", "queue_hold": True, "base_sha": OTHER}, {**MOVED, **GONE}, "BATCH_WAIT", False),
    ({"pr_state": "merged", "head_sha": OTHER}, MOVED, ORPHAN, False),
    ({**CLOSED, "head_sha": OTHER, "queue_hold": True}, GONE, None, True),
    ({"queue_hold": True}, {**MOVED, **GONE}, UNKNOWN, False),
    ({"pr_state": None, "queue_hold": True}, MOVED, UNKNOWN, False),
    ({"queue_hold": True, "head_sha": OTHER, "base_sha": OTHER}, MOVED, "BATCH_HELD", False),
    ({"head_sha": OTHER}, MOVED, None, True),
    ({"head_sha": OTHER, "base_sha": OTHER}, {}, ORPHAN, False),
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
