"""The merge of a recorded batch: what permits it, and that no batch that can be merged is aborted."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard import queue_batch
from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_active import active_row
from merge_guard.queue_batch import batch_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import STOP_CODES, RepositoryTurn, TurnRules

BASE, HEAD, OTHER, NEW, BRANCH = "a" * 40, "b" * 40, "c" * 40, "e" * 40, "mq/main/staging-1"
NOW, LIMIT = 100000, 3600
BATCH = {"pr": 9, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "run": [7, 1], "wait_since": 5, "rerun_used": False,
         "members": [{"pr": pr, "head": str(pr) * 40, "base": BASE, "claim": "d" * 64, "review": "none"} for pr in (1, 2)]}
NOTE = {str(pr): [OTHER, 8, None, 1] for pr in (1, 2, 3)}
ROW = {"active": None, "parked": {}, "batch": BATCH, "serial_due": 2, "pending_splits": [[1, 3], [2]], "suspects": NOTE,
       "consented": {str(pr): [OTHER, "renovate_major"] for pr in (1, 2, 3)}}
GREEN = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green", "ci_run_id": 7, "ci_run_attempt": 1}
MERGED = {**GREEN, "pr_state": "merged"}
DONE = {"ok": True, "origin_main_sha": NEW, "members_closed": [1, 2], "member_branches_deleted": ["task/1", "task/2"], "tree_tested": True}
MERGE, ABORT = ("merge", "example", 9, HEAD, BASE), ("abort", "example", 9, BRANCH, HEAD)
REBUILD = ["EXPECTED_REFS_CHANGED", "BATCH_MEMBER_CHANGED", "BATCH_MEMBER_ISOLATED", "PR_REVIEW_NOT_APPROVED", "PR_HOLD_LABELS_UNREADABLE",
           "PR_RENOVATE_HOLD", "PR_DRAFT", "PR_CLAIM_UNAVAILABLE", "PR_SELECTION_MISMATCH"]
KEEP = [*sorted(STOP_CODES), "EXAMPLE_STOP", "BATCH_HELD", "BATCH_MERGE_FAILED", "COMMAND_TIMEOUT", "COMMAND_UNAVAILABLE",
        "MAIN_HISTORY_REWRITTEN", "ORIGIN_MAIN_INVALID", "PR_MERGE_FAILED", "OPERATION_NOT_OFFERED"]
REFUSED = ["PR_MERGE_REFUSED", "PR_CI_NOT_GREEN", "BATCH_TREE_MISMATCH", "BATCH_MANIFEST_INVALID", "FORGE_UNAVAILABLE", "EXAMPLE"]


def turn_of(row, read=GREEN, merge=None, abort=None, *, now=NOW, main=BASE, batching="off", base_red=False, stop_codes=STOP_CODES | {"EXAMPLE_STOP"}):
    """One turn on ``row``. Number 3 waits too, and it is elected as soon as something lets it."""
    calls, saved, raised = [], [], None

    def write(name, answer):
        def member(*given):
            calls.append((name, *given))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return member

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect = lambda _, pr: read if pr == 9 else {**GREEN, "head_sha": OTHER}
    gate.batch_merge, gate.batch_abort = (answer and write(name, answer) for name, answer in (("merge", merge), ("abort", abort)))
    numbers, ordered = [1, 2, 3, 9], [1, 2, 3]
    facts = listing_facts({"main_head_sha": main, "head_refs": {"9": BRANCH}}, numbers, QueueRules("owner"))
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: now, TurnRules(batching=batching, stop_codes=stop_codes),
                          queued=[1, 2, 3], base_head=main, base_red=base_red)
    stopped, before = False, deepcopy(row)
    try:
        stopped = any(step(turn, row, facts, ordered, open_prs=frozenset(numbers), save=lambda: saved.append(deepcopy(row)))
                      for step in (batch_row, elect_row, active_row))
    except (QueueStateError, Unusable, OSError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    assert [before, *saved][-1] == row
    results = turn.summary["results"]
    return SimpleNamespace(calls=calls, turn=turn, raised=raised, stopped=stopped, ordered=ordered, saved=saved, results=results,
                           reason=results[0].get("reason") if results else None, error=turn.summary.get("error"))


def refused_since(age, code="CI_RUN_MISSING"):
    return {**deepcopy(ROW), "batch": {**deepcopy(BATCH), **({} if age is None else {"progress": [code, NOW - age]})}}


def events(caplog):
    return [json.loads(text.split("batch_event ")[1]) for text in caplog.messages if "batch_event" in text]


def test_the_table_has_every_code():
    assert set(REBUILD) == queue_batch._REBUILD and set(KEEP) == queue_batch._KEEP | {"EXAMPLE_STOP"}
    assert not {*REBUILD, *REFUSED} & {*KEEP}


@pytest.mark.parametrize("raises", [False, True], ids=["answer", "raised"])
@pytest.mark.parametrize("age", [None, LIMIT - 1, LIMIT, 9000])
@pytest.mark.parametrize("read", [GREEN, MERGED], ids=["open", "recovery"])
@pytest.mark.parametrize("code", [*REBUILD, *KEEP, *REFUSED])
def test_when_a_refused_merge_asks_for_an_abort(code, read, age, raises):
    row, answer = refused_since(age), OperationRefused(code) if raises else {"ok": False, "code": code}
    before = deepcopy(row)
    aborts = read is GREEN and (code in REBUILD or code in REFUSED and age in (LIMIT, 9000))
    seen = turn_of(row, read, answer, {"ok": True})
    assert seen.calls == ([MERGE, ABORT] if aborts else [MERGE])
    assert (row["batch"] is None, seen.turn.ended) == (aborts, not aborts)
    if aborts:  # the members keep their place, their debts and their consents
        assert next(state for state in seen.saved if state["batch"] is None) == {**before, "batch": None}
        assert seen.ordered == [1, 2, 3] and all(result["outcome"] != "merged" for result in seen.results)
        return
    if age is None and read is GREEN and code in REFUSED:
        before["batch"]["progress"] = ["CI_RUN_MISSING", NOW]  # the first refusal starts the limit
    assert (row, seen.reason, len(seen.results)) == (before, code, 1)
    assert seen.error == (None if code in queue_batch._RETRYABLE else code)
    assert seen.stopped is (code in STOP_CODES or code == "EXAMPLE_STOP") is seen.turn.summary["authority_integrity_failed"]


@pytest.mark.parametrize(("site", "code"), [("read", "EXAMPLE_STOP"), ("merge", "BATCH_HELD"), ("merge", "EXAMPLE"), ("abort", "EXAMPLE")])
def test_the_halt_event_has_the_status_of_each_refusal(caplog, site, code):
    answer = {"ok": False, "code": code, "http_status": 409}
    read = {"read": answer, "merge": GREEN, "abort": {**GREEN, "pr_state": "closed"}}[site]
    turn_of(refused_since(None), read, answer if site == "merge" else None, answer if site == "abort" else None)
    assert events(caplog) == [{"event": "batch_halted", "repository": "example", "pr": 9, "code": code,
                               "retryable": code == "BATCH_HELD", "http_status": 409}]


@pytest.mark.parametrize("read", [GREEN, MERGED], ids=["open", "recovery"])
@pytest.mark.parametrize("answer", [OSError("lost"), QueueStateError("X"), {"ok": 1}, {"ok": False}, {"ok": None, "code": "EXAMPLE"}, "no"], ids=str)
def test_an_unknown_merge_ends_the_pass_with_the_record(read, answer):
    row = refused_since(9000)
    before = deepcopy(row)
    seen = turn_of(row, read, answer, {"ok": True})
    assert (seen.calls, row, seen.results, seen.raised is None) == ([MERGE], before, [], False)


def test_a_refusal_without_a_code_and_the_default_stop_codes_never_abort():
    for answer, reason in ((OperationRefused(None), "BATCH_MERGE_FAILED"), (OperationRefused("INTERNAL_ERROR"), "INTERNAL_ERROR")):
        seen = turn_of(refused_since(9000), GREEN, answer, {"ok": True}, stop_codes=frozenset())
        assert (seen.calls, seen.reason) == ([MERGE], reason)


@pytest.mark.parametrize(("read", "main"), [
    (GREEN, BASE), (MERGED, BASE), ({**GREEN, "pr_state": "closed"}, BASE), (GREEN, OTHER), ({**GREEN, "base_sha": OTHER}, BASE)],
    ids=["green", "merged", "closed", "main-moved", "base-moved"])
def test_an_adapter_without_the_writes_halts_at_once(read, main):
    for age in (None, 9000):
        row = refused_since(age)
        before = deepcopy(row)
        seen = turn_of(row, read, main=main)
        assert (row, seen.reason, seen.error, seen.turn.ended) == (before, *["OPERATION_NOT_OFFERED"] * 2, True)


@pytest.mark.parametrize("read", [GREEN, MERGED], ids=["open", "recovery"])
@pytest.mark.parametrize(("answer", "level"), [
    (DONE, "INFO"), ({**DONE, "tree_tested": False}, "WARNING"), ({**DONE, "members_skipped": [2]}, "WARNING"),
    ({**DONE, "members_closed": [1]}, "WARNING"), ({**DONE, "members_closed": [1, 3]}, "WARNING"),
    ({**DONE, "members_closed": None}, "WARNING"), ({**DONE, "member_branches_deleted": ["task/1"]}, "WARNING"),
    ({"ok": True}, "WARNING"), ({**DONE, "members_skipped": "x", "recovered": 1}, "INFO")])
def test_after_a_merge_the_members_are_gone(caplog, read, answer, level):
    caplog.set_level(logging.INFO)
    row = refused_since(None)
    seen = turn_of(row, read, answer, batching="drain")
    assert row == {"active": None, "parked": {}, "batch": None, "pending_splits": [[3]], "suspects": {"3": NOTE["3"]},
                   "consented": {"3": [OTHER, "renovate_major"]}}
    assert (seen.calls, seen.ordered, seen.turn.queued) == ([MERGE], [3], [3])
    assert seen.results == [{"pr": pr, "outcome": "merged", "staging_pr": 9} for pr in (1, 2)]
    assert (seen.turn.ended, seen.stopped, seen.error) == (True, False, None)
    assert seen.turn.base_head == answer.get("origin_main_sha", BASE)
    [event] = events(caplog)
    assert (event["event"], event["members"], event["recovered"], caplog.records[-1].levelname) == ("batch_merged", [1, 2], read is MERGED, level)
    assert event["cleanup_incomplete"] is (level == "WARNING" and answer.get("tree_tested") is not False)


@pytest.mark.parametrize(("read", "merge", "gone"), [
    (GREEN, DONE, {1, 2, 9}), (MERGED, DONE, {1, 2, 9}), ({**GREEN, "pr_state": "closed"}, None, {9}),
    ({**GREEN, "base_sha": OTHER}, None, {9}), ({**GREEN, "ci_state": "pending"}, None, set())],
    ids=["merged", "recovered", "closed", "base-moved", "waits"])
def test_a_staging_one_that_the_listing_did_not_name_leaves_the_orders(read, merge, gone):
    row = {"active": None, "parked": {}, "batch": {**deepcopy(BATCH), "wait_since": NOW}}
    gate = SimpleNamespace(inspect=lambda *_: read, batch_merge=lambda *_: merge, batch_abort=lambda *_: {"ok": True})
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {}}, [1, 2, 9, 3], QueueRules("owner"))
    turn = RepositoryTurn("example", gate, lambda: NOW, TurnRules(batching="off"), queued=[1, 2, 9, 3], base_head=BASE)
    numbers = [1, 2, 9, 3]
    assert batch_row(turn, row, facts, numbers, open_prs={1, 2, 9, 3}, save=lambda: None) is False
    assert numbers == turn.queued == [pr for pr in (1, 2, 9, 3) if pr not in gone]


@pytest.mark.parametrize("head", [None, "x", NEW.upper(), 5, [NEW]])
def test_a_damaged_new_head_and_the_owed_turn_of_another_one_change_nothing(head):
    row = {"active": None, "parked": {}, "batch": deepcopy(BATCH), "serial_due": 3}
    assert turn_of(row, GREEN, {**DONE, "origin_main_sha": head}).turn.base_head == BASE
    assert row == {"active": None, "parked": {}, "batch": None, "serial_due": 3}


@pytest.mark.parametrize(("progress", "run", "asks"), [
    (["CI_RUN_QUEUED", NOW - 9000], 7, False), (["CI_RUN_MISSING", 4], 7, False), (["CI_RUN_MISSING", 5], 7, True),
    (["CI_RUN_MISSING", 5], 8, False)])
def test_only_a_refusal_of_this_run_starts_the_limit(progress, run, asks):
    row = {**deepcopy(ROW), "batch": {**deepcopy(BATCH), "progress": progress}}
    seen = turn_of(row, {**GREEN, "ci_run_id": run}, {"ok": False, "code": "PR_MERGE_REFUSED"}, {"ok": True})
    assert (ABORT in seen.calls) is asks and (asks or row["batch"]["progress"] == ["CI_RUN_MISSING", NOW])


def test_a_batch_that_an_earlier_request_merged_is_recovered():
    """The refusal comes back until the limit is over, the abort is refused, and the next merge recovers it."""
    row, refused, landed = refused_since(None), {"ok": False, "code": "PR_MERGE_REFUSED"}, {"ok": False, "code": "EXPECTED_REFS_CHANGED"}
    assert turn_of(row, GREEN, {"ok": False, "code": "PR_MERGE_FAILED"}).reason == "PR_MERGE_FAILED"
    for now in (NOW, NOW + 60, NOW + LIMIT - 1):
        assert turn_of(row, GREEN, refused, landed, now=now).calls == [MERGE]
    seen = turn_of(row, GREEN, refused, landed, now=NOW + LIMIT)
    assert (seen.calls, seen.reason, row["batch"]["pr"]) == ([MERGE, ABORT], "EXPECTED_REFS_CHANGED", 9)
    seen = turn_of(row, MERGED, {**DONE, "recovered": True}, landed, now=NOW + LIMIT + 60)
    assert (seen.calls, row["batch"], [item["outcome"] for item in seen.results]) == ([MERGE], None, ["merged"] * 2)


def test_a_red_base_branch_does_not_stop_a_batch_that_passed_on_it():
    row = {**refused_since(None), "main_rerun_checked": [BASE, "RERUN_LIMIT_REACHED"]}
    seen = turn_of(row, GREEN, DONE, batching="coalesce", base_red=True)
    assert (seen.turn.recovery_only, seen.calls, row["batch"]) == (True, [MERGE], None)


@pytest.mark.parametrize(("read", "merge", "scans"), [
    (GREEN, DONE, False), (MERGED, DONE, False), ({**GREEN, "ci_state": "pending"}, None, False),
    (GREEN, {"ok": False, "code": "PR_MERGE_REFUSED"}, False), (GREEN, {"ok": False, "code": "PR_DRAFT"}, True)],
    ids=["merged", "recovered", "waits", "refused", "aborted"])
def test_only_an_abort_leaves_a_turn_that_scans_for_the_next_batch(read, merge, scans):
    row = {"active": None, "parked": {}, "batch": deepcopy(BATCH), "serial_due": 2}
    seen = turn_of(row, read, merge, {"ok": True}, batching="coalesce", now=LIMIT)
    decision = {"reason": "solo_turn", "ready": [], "left_out": {"not_approved": [2, 1, 3]}, "scan_cut": None}
    assert (seen.turn.batch_decision, seen.turn.ended) == (decision if scans else None, not scans)


def test_a_recovery_sends_the_base_of_the_record_after_the_base_branch_moved():
    row = refused_since(None)
    assert turn_of(row, MERGED, DONE, main=OTHER).calls == [MERGE]
    assert row["batch"] is None


def test_the_log_has_the_reason_of_an_abort_and_what_a_merge_left(caplog):
    caplog.set_level(logging.INFO)
    turn_of(refused_since(None), GREEN, {"ok": False, "code": "PR_DRAFT"}, {"ok": True})
    turn_of(refused_since(LIMIT), GREEN, {"ok": False, "code": "PR_MERGE_REFUSED"}, {"ok": True})
    reasons = [event["reason"] for event in events(caplog) if event["event"] == "batch_aborted"]
    assert reasons == ["rebuild:PR_DRAFT", "merge_refused:PR_MERGE_REFUSED"]
    caplog.clear()
    turn_of(refused_since(None), GREEN, {**DONE, "recovered": True, "tree_tested": False, "members_skipped": []})
    assert events(caplog) == [{
        "event": "batch_merged", "repository": "example", "staging_pr": 9, "members": [1, 2], "recovered": True,
        "cleanup_incomplete": False, "members_closed": [1, 2], "member_branches_deleted": ["task/1", "task/2"],
        "members_skipped": [], "tree_tested": False}]


def test_a_later_step_of_the_turn_sees_the_new_base():
    row = {"active": None, "parked": {}, "batch": deepcopy(BATCH)}
    turn = turn_of(row, GREEN, DONE).turn
    turn.ended, row["batch"], aborts = False, deepcopy(BATCH), []
    turn.gate = SimpleNamespace(inspect=lambda *_: GREEN, batch_abort=lambda *given: aborts.append(given) or {"ok": True})
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {"9": BRANCH}}, [9], QueueRules("owner"))
    assert batch_row(turn, row, facts, [], open_prs={9}, save=lambda: None) is False
    assert aborts == [ABORT[1:]]  # the base of the record is old now
