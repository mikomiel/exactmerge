"""A batch that failed or is too slow: no good pull request is blamed, and no suspect is forgotten."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_batch import batch_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_parks import parked_changed
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import STOP_CODES, RepositoryTurn, TurnRules

BASE, HEAD, NEW, BRANCH = "a" * 40, "b" * 40, "f" * 40, "mq/main/staging-1"
NOW, LIMIT = 100000, 3600
RED = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "red", "ci_run_id": 7, "ci_run_attempt": 1}
SLOW, UNREAD = {**RED, "ci_state": "pending"}, {"ok": False, "code": "FORGE_UNAVAILABLE"}
NOT_LOST, LANDED = {"ok": False, "code": "RERUN_NOT_LOST"}, {"ok": False, "code": "EXPECTED_REFS_CHANGED"}


def head_of(pr):
    return f"{pr:040x}"


def row_of(*members, staging=9, age=10, splits=None, suspects=None, parked=None, **batch):
    record = {"pr": staging, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": BASE, "run": [7, 1], "wait_since": NOW - age, "rerun_used": False,
              "members": [{"pr": pr, "head": head_of(pr), "base": BASE, "claim": "d" * 64, "review": "none"} for pr in members], **batch}
    return {"active": None, "parked": parked or {}, "batch": record, **({"pending_splits": splits} if splits else {}),
            **({"suspects": suspects} if suspects else {})}


def step(row, read=RED, rerun=None, abort=None, *, now=NOW, batching="drain", listed=True, stop_codes=STOP_CODES):
    """One batch step. ``rerun`` None: the gate does not offer it. ``at_abort`` is the saved row at the abort."""
    calls, saved, raised, stopped = [], [deepcopy(row)], None, False

    def answered(call, answer):
        calls.append(call)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def aborted(*given):
        seen.at_abort = saved[-1]
        assert given == ("example", staging, BRANCH, HEAD) and row == saved[-1]
        return answered("abort", abort or {"ok": True})

    staging, seen = row["batch"]["pr"], SimpleNamespace(at_abort=None)
    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail), batch_abort=aborted)
    gate.inspect = lambda *_: answered("read", read) if isinstance(read, Exception) else read
    if rerun is not None:
        gate.rerun_lost = lambda _, pr: answered("rerun", rerun) if pr == staging else pytest.fail()
    numbers = [*range(1, 9), *range(20, 60), *([staging] if listed else [])]
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {str(staging): BRANCH}}, numbers, QueueRules("owner"))
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: now, TurnRules(batching=batching, stop_codes=stop_codes),
                          queued=[1, 2, 3], base_head=BASE)
    try:
        stopped = batch_row(turn, row, facts, numbers, open_prs=frozenset(numbers), save=lambda: saved.append(deepcopy(row)))
    except (QueueStateError, Unusable, OSError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    assert saved[-1] == row and (raised or turn.ended is (row["batch"] is not None))
    seen.__dict__.update(calls=calls, raised=raised, stopped=stopped, turn=turn, reason=(turn.summary["results"] or [{}])[0].get("reason"))
    return seen


def events(caplog):
    return [json.loads(text.split("batch_event ")[1]) for text in caplog.messages if "batch_event" in text]


@pytest.mark.parametrize(("size", "left"), [(2, 1), (3, 1), (4, 2), (5, 2), (6, 3), (7, 3), (8, 4)])
@pytest.mark.parametrize(("read", "reason", "age"), [(RED, "red_ci", 10), (SLOW, "ci_stalled", LIMIT)], ids=["red", "stalled"])
def test_a_failed_group_is_split_and_saved_before_the_abort(caplog, size, left, read, reason, age):
    members = list(range(size, 0, -1))  # the order of the batch, not of the numbers
    note = {str(size): [HEAD, 8, None, 1], "20": [HEAD, 8, None, 1]}
    row = row_of(*members, age=age, splits=[[20, size], [21]], suspects=deepcopy(note))
    seen = step(row, read, NOT_LOST)
    after = {"active": None, "parked": {}, "pending_splits": [members[:left], members[left:], [20], [21]], "suspects": note}
    assert row == {**after, "batch": None}
    assert {**seen.at_abort, "batch": None} == row and seen.at_abort["batch"]["pr"] == 9
    assert (seen.calls, seen.turn.summary["results"]) == ((["rerun"] if read is RED else []) + ["abort"], [])
    assert events(caplog) == [{"event": "batch_bisected", "repository": "example", "staging_pr": 9, "left": members[:left], "right": members[left:]}]


@pytest.mark.parametrize("raises", [False, True], ids=["answer", "raised"])
@pytest.mark.parametrize("members", [(1,), (1, 2)], ids=["solo", "group"])
@pytest.mark.parametrize("age", [None, LIMIT - 1, LIMIT, 9000])
@pytest.mark.parametrize("code", ["RERUN_NOT_LOST", "RERUN_LIMIT_REACHED", "RERUN_NOT_RED", "OPERATION_NOT_OFFERED", "RERUN_RUN_ACTIVE",
                                  "FORGE_UNAVAILABLE", "COMMAND_TIMEOUT", "EXAMPLE", None, "EXAMPLE_STOP", *sorted(STOP_CODES)])
def test_what_a_refused_rerun_does(caplog, code, age, members, raises):
    declined, stop = code in ("RERUN_NOT_LOST", "RERUN_LIMIT_REACHED", "RERUN_NOT_RED", "OPERATION_NOT_OFFERED"), code in STOP_CODES | {"EXAMPLE_STOP"}
    reds = {"1": [head_of(1), 8, None, 1]}  # one more red run would park number 1
    row = row_of(*members, age=9500, splits=[[1]], suspects=deepcopy(reds), **({"progress": ["CI_RUN_MISSING", NOW - age]} if age is not None else {}))
    before = deepcopy(row)
    status = None if raises or code is None else 500
    seen = step(row, RED, OperationRefused(code) if status is None else {"ok": False, "code": code, "http_status": status}, stop_codes=STOP_CODES | {"EXAMPLE_STOP"})
    if not declined and (stop or age in (None, LIMIT - 1)):
        if age is None and not stop:
            before["batch"]["progress"] = ["CI_RUN_MISSING", NOW]  # the first refusal starts the limit
        assert (row, seen.calls, seen.reason, seen.stopped) == (before, ["rerun"], code or "RERUN_FAILED", stop)
        assert events(caplog)[-1].get("http_status") == status
        return
    counted = declined and members == (1,)
    assert (row["batch"], seen.calls, "1" in row["parked"]) == (None, ["rerun", "abort"], counted)
    assert row["suspects"] == ({"1": [head_of(1), 9, 7, 2]} if counted else reds)
    assert row["pending_splits"] == [[pr] for pr in members]
    if not declined and members == (1,):
        assert events(caplog)[-1] == {"event": "suspect_requeued", "repository": "example", "staging_pr": 9, "pr": 1, "code": code or "RERUN_FAILED"}


@pytest.mark.parametrize("error", [OSError("lost"), QueueStateError("X"), {"ok": 1}, {"ok": False}, "no"], ids=str)
def test_an_unknown_rerun_ends_the_pass_and_changes_nothing(error):
    for members in ((1,), (1, 2)):
        row = row_of(*members, age=9000, progress=["CI_RUN_MISSING", 5], suspects={"1": [head_of(1), 8, None, 1]}, splits=[[1]])
        before = deepcopy(row)
        seen = step(row, RED, error)
        assert (row, seen.calls, seen.raised is None) == (before, ["rerun"], False)


def test_a_rerun_starts_the_wait_again_and_is_asked_once(caplog):
    caplog.set_level(logging.INFO)
    row = row_of(1, age=9000, progress=["CI_RUN_MISSING", 5])
    before = deepcopy(row)
    seen = step(row, RED, {"ok": True, "code": "RERUN_STARTED"})
    assert row == {**before, "batch": {**before["batch"], "rerun_used": True, "wait_since": NOW}}
    assert (seen.calls, seen.reason, events(caplog)) == (["rerun"], "BATCH_WAIT", [
        {"event": "batch_rerun", "repository": "example", "staging_pr": 9, "ci_run_id": 7, "ci_run_attempt": 1}])
    assert step(row, SLOW, now=NOW + LIMIT - 1).calls == []
    assert step(row, {**RED, "ci_run_attempt": 2}, {"ok": True}, now=NOW + LIMIT).calls == ["abort"]
    assert (row["suspects"], row["parked"]) == ({"1": [head_of(1), 9, 7, 1]}, {})


@pytest.mark.parametrize(("read", "age", "code"), [(RED, 10, "BATCH_CI_FAILED"), (SLOW, LIMIT, "BATCH_CI_STALLED"), (UNREAD, LIMIT, "BATCH_CI_STALLED")])
def test_only_the_second_red_run_of_the_same_head_parks(caplog, read, age, code):
    row = row_of(1, age=age)
    step(row, read)
    assert (row["suspects"], row["parked"], row["pending_splits"]) == ({"1": [head_of(1), 9, 7, 1]}, {}, [[1]])
    assert events(caplog)[-1] == {"event": "suspect_red", "repository": "example", "staging_pr": 9, "pr": 1, "reds": 1, "code": code}
    note = row["suspects"]
    # A new head starts again.
    row = row_of(1, staging=10, age=age, suspects=deepcopy(note), splits=[[1]])
    row["batch"]["members"][0]["head"] = NEW
    step(row, read)
    assert (row["suspects"], row["parked"]) == ({"1": [NEW, 10, 7, 1]}, {})
    row = row_of(1, staging=10, age=age, suspects=note, splits=[[1]])
    step(row, read)
    assert row["suspects"] == {"1": [head_of(1), 10, 7, 2]} and row["pending_splits"] == [[1]]
    park = {"reason": "stuck", "code": code, "head": head_of(1), "base": BASE, "run": [7, 1], "review": [None, None], "claim_sha": "d" * 64, "since": NOW}
    assert row["parked"] == {"1": park}
    assert events(caplog)[-1] == {"event": "batch_parked", "repository": "example", "staging_pr": 10, "pr": 1, "reason": "stuck", "code": code}
    green = {**RED, "ci_state": "green", "ci_run_conclusion": "success", "ci_run_id": 11}
    assert not parked_changed(park, {**green, "head_sha": head_of(1)}) and parked_changed(park, {**green, "head_sha": NEW})


@pytest.mark.parametrize("answer", [LANDED, {"ok": False, "code": "OPERATION_NOT_OFFERED"}, {"ok": False, "code": "INTERNAL_ERROR"}, OSError("lost")], ids=str)
@pytest.mark.parametrize("members", [(1,), (1, 2, 3)], ids=["solo", "group"])
@pytest.mark.parametrize("read", [RED, SLOW, UNREAD], ids=["red", "stalled", "unread"])
def test_a_repeat_after_a_refused_abort_changes_nothing(answer, members, read):
    for before in (None, {"1": [head_of(1), 8, None, 1]}):
        row = row_of(*members, age=9000, splits=[[20, 1], [21]], suspects=before)
        seen = step(row, read, NOT_LOST, answer)
        first = deepcopy(row)
        assert first["batch"]["pr"] == 9 and seen.at_abort == first and seen.calls[-1] == "abort"
        assert (seen.stopped, seen.raised is None) == (answer == {"ok": False, "code": "INTERNAL_ERROR"}, not isinstance(answer, OSError))
        assert first.get("suspects") == ({"1": [head_of(1), 9, 7, 2 if before else 1]} if members == (1,) else before)
        for later in (60, 9000):
            step(row, read, NOT_LOST, answer, now=NOW + later)
            assert row == first
        step(row, read, NOT_LOST, now=NOW + 9060)
        assert row == {**first, "batch": None}


def test_a_group_over_the_limit_is_logged(caplog):
    others = [[pr] for pr in range(20, 36)]
    note = {str(pr): [HEAD, 8, None, 1] for pr in (20, 33, 34, 35)}
    row = row_of(1, 2, 3, splits=deepcopy(others), suspects=deepcopy(note))
    step(row)
    assert row["pending_splits"] == [[1], [2, 3], *others[:14]] and row["suspects"] == {key: note[key] for key in ("20", "33")}
    dropped = [event for event in events(caplog) if event["event"] == "split_dropped"]
    assert dropped == [{"event": "split_dropped", "repository": "example", "members": [pr], "reason": "group_limit"} for pr in (34, 35)]
    caplog.clear()
    row = row_of(1, splits=deepcopy(others))  # a single one goes last, and its count goes with it
    step(row)
    assert (row["pending_splits"], "suspects" in row, [event.get("members") for event in events(caplog)]) == (others, False, [[1], None])
    row = row_of(1, splits=[*others[:15], [1]])  # one that has a group keeps it
    step(row)
    assert row["pending_splits"] == [*others[:15], [1]] and row["suspects"]["1"][3] == 1


@pytest.mark.parametrize(("read", "options", "reason", "calls"), [
    (SLOW, {"age": LIMIT - 1}, "BATCH_WAIT", []),
    (SLOW, {"age": LIMIT}, None, ["abort"]),
    (SLOW, {"age": LIMIT, "rerun_used": True}, None, ["abort"]),
    (SLOW, {"age": 9000, "progress": ["CI_RUN_QUEUED", NOW - LIMIT + 1]}, "BATCH_WAIT", []),
    ({**SLOW, "ci_run_id": 8}, {"age": 9000}, "BATCH_WAIT", []),
    ({**SLOW, "ci_run_id": None, "ci_run_attempt": None}, {"age": 9000}, None, ["abort"]),
    (UNREAD, {"age": LIMIT - 1}, "FORGE_UNAVAILABLE", []),
    (UNREAD, {"age": LIMIT}, None, ["abort"]),
    (UNREAD, {"age": 9000, "listed": False}, "FORGE_UNAVAILABLE", []),
    ({"ok": False, "code": "INTERNAL_ERROR"}, {"age": 9000}, "INTERNAL_ERROR", []),
    ({"ok": False, "code": "EXAMPLE_STOP"}, {"age": 9000}, "EXAMPLE_STOP", []),
    (OperationRefused("EXAMPLE"), {"age": 9000}, None, ["read", "abort"]),
    (OSError(), {"age": 9000}, "CANDIDATE_ERROR:OSError", ["read"]),
    ({"ok": 1}, {"age": 9000}, "CANDIDATE_ERROR:Unusable", []),
    ({**SLOW, "pr_state": None}, {"age": 9000}, "PR_STATE_UNKNOWN", []),
    # An earlier rule wins, and a failed conclusion alone is a red run too.
    *[({**RED, **read}, {"age": 9000}, reason, []) for read, reason in (({"queue_hold": True}, "BATCH_HELD"), ({"head_sha": NEW}, "BATCH_ORPHAN_UNTRUSTED"))],
    *[({**SLOW, "ci_run_conclusion": end}, {}, None, ["rerun", "abort"]) for end in ("failure", "timed_out", "startup_failure")],
    (SLOW, {}, "BATCH_WAIT", []), ({**SLOW, "ci_run_conclusion": "success"}, {}, "BATCH_WAIT", []),
])
def test_when_a_batch_is_too_slow_or_red(read, options, reason, calls):
    listed = options.get("listed", True)
    row = row_of(1, 2, **{key: value for key, value in options.items() if key != "listed"})
    seen = step(row, read, NOT_LOST, listed=listed, stop_codes=STOP_CODES | {"EXAMPLE_STOP"})
    assert (seen.reason, seen.calls, "pending_splits" in row) == (reason, calls, "abort" in calls)


def test_after_a_split_the_turn_is_free_and_no_suspect_is_ready(caplog):
    row = {**row_of(1, 2), "serial_due": 3}
    assert step(row, batching="coalesce", abort=LANDED).turn.batch_decision is None and [event["event"] for event in events(caplog)] == ["batch_halted"]
    seen = step(row, batching="coalesce")
    assert seen.turn.batch_decision["left_out"]["suspect"] == [1, 2] and row["serial_due"] == 3
    row = {**row_of(1, suspects={"1": [head_of(1), 8, None, 1]}, splits=[[1]]), "serial_due": 1}
    step(row)
    assert "serial_due" not in row and "1" in row["parked"]  # a parked one does not hold the owed turn
