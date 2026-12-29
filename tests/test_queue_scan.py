"""Who is ready for a batch: every obstacle keeps a pull request out, and the scan only reads."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard import queue_coalesce
from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.queue_batch import batch_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import STOP_CODES, RepositoryTurn, TurnRules

HEAD, BASE, OLD = "a" * 40, "b" * 40, "c" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "queue_hold": False, "renovate_hold": None,
         "claim_error": None, "mergeable": True, "blocking_reason": None, "refresh_first": False, "label_history": [],
         "review_state": "approved", "ci_state": "green", "ci_run_conclusion": "success"}
PARK = {"reason": "ci_failed", "head": OLD, "base": BASE, "run": [6, 1], "review": [None, None], "since": 1}
ACTIVE = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 1, "started": True}
CHANGE = {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}


def scan(reads=None, *, row=None, numbers=(1, 2), batching="coalesce", offered=True, elect=False, red=False, **listed):
    """Prepare, scan and perhaps elect. No batch opens. Any write of the forge fails the test."""
    calls, gate = [], SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))

    def answered(kind):
        def read(_, pr):
            calls.append((kind, pr))
            answer = (reads or {}).get(pr, READY)
            answer = answer.get(kind, READY) if isinstance(answer, dict) and "candidate" in answer else answer
            if isinstance(answer, Exception):
                raise answer
            return answer
        return read

    gate.inspect = answered("inspect")
    if offered:
        gate.inspect_batch_candidate = answered("candidate")
    listed = {"main_head_sha": BASE, "head_refs": {}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label="example/repair"))
    row, order, saved = {"active": None, "parked": {}, **deepcopy(row or {})}, list(numbers), []
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100, TurnRules(batching=batching), base_red=red)
    given = {"open_prs": frozenset(numbers), "save": lambda: saved.append(deepcopy(row))}
    assert prepare_row(turn, row, facts, order, **given) is False
    before, prepared = len(calls), deepcopy(row)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(queue_coalesce, "coalesce", lambda *_, **__: False)
        patch.setattr(queue_coalesce, "run_split", lambda *_, **__: None)
        stopped = batch_row(turn, row, facts, order, **given)
    read = [pr for _, pr in calls[before:]]
    if elect and not stopped:
        elect_row(turn, row, facts, order, **given)
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    decision = turn.batch_decision or {}
    return SimpleNamespace(turn=turn, row=row, prepared=prepared, stopped=stopped, calls=calls[before:], read=read, saved=saved,
                           decision=turn.batch_decision, ready=decision.get("ready"), left=decision.get("left_out"))


def without(key):
    return {name: value for name, value in READY.items() if name != key}


@pytest.mark.parametrize(("read", "reason"), [
    # From a ready answer, one field at a time.
    ({**READY, "ok": False, "code": "EXAMPLE"}, "unreadable"), (OSError(), "unreadable"), ({}, "unreadable"), ([], "unreadable"),
    ({**READY, "ok": 1}, "unreadable"), (OperationRefused("EXAMPLE"), "unreadable"),
    *[({**READY, "pr_state": state}, "not_open") for state in ("draft", "closed", "merged", "OPEN", None)],
    ({**READY, "queue_hold": True}, "held"),
    *[({**READY, "renovate_hold": hold}, "held")
      for hold in ("renovate_major", "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    *[({**READY, "claim_error": f"PR_CLAIM_{code}"}, "claim_invalid") for code in ("MISSING", "MALFORMED", "OUTDATED_HEAD", "OVERSIZED")],
    ({**READY, "mergeable": False}, "conflict"),
    ({**READY, **CHANGE}, "changes_requested"), ({**READY, "review_state": "changes_requested"}, "changes_requested"),
    ({**READY, "latest_delegated_review_state": "REQUEST_CHANGES"}, "changes_requested"),
    ({**READY, "refresh_first": True}, "refresh_first"),
    *[({**READY, "label_history": history}, "labels_unknown") for history in ("major", {}, [7])],
    *[({**READY, "label_history": ["x", label]}, "consent_missing") for label in ("major", "premerge")],
    ({**READY, "batch_isolated": True}, "isolated"),
    *[({**READY, "review_state": state}, "not_approved") for state in ("not_approved", "APPROVED", None)], (without("review_state"), "not_approved"),
    *[({**READY, "ci_state": state, "ci_run_conclusion": end}, "ci_not_green") for state, end in (
        ("red", "success"), ("pending", None), ("pending", "failure"), ("unavailable", "startup_failure"), (None, None), ("no_run", "x"))],
    # A damaged value can hide a hold.
    ({**READY, "renovate_hold": ["renovate_major"]}, "unreadable"), ({**READY, "claim_error": {}}, "unreadable"),
    # No obstacle, or no answer to that question: the gate checks it again when the batch opens.
    *[(without(key), None) for key in ("pr_state", "queue_hold", "renovate_hold", "claim_error", "mergeable", "blocking_reason",
                                       "refresh_first", "label_history")],
    ({**READY, "mergeable": None}, None), ({**READY, "ci_state": "pending"}, None),
    ({**READY, "renovate_hold": True}, None), ({**READY, "claim_error": True}, None),  # an unknown value, not a damaged one
    ({**READY, "review_state": None, "latest_delegated_review_state": "APPROVED"}, None),
    *[({**READY, "batch_isolated": flag}, None) for flag in (False, None, 1, "true")],
])
@pytest.mark.parametrize("offered", [True, False], ids=["offered", "absent"])
def test_one_obstacle_is_enough(read, reason, offered):
    one = scan({1: read}, offered=offered)
    assert (one.ready, one.left) == (([2], {reason: [1]}) if reason else ([1, 2], {}))
    assert one.decision["reason"] == ("too_few_ready" if reason else None)
    assert {kind for kind, _ in one.calls} == {"candidate" if offered else "inspect"}
    assert (one.row, one.turn.summary["results"], one.turn.ended, one.stopped) == (one.prepared, [], False, False)


@pytest.mark.parametrize(("head", "history", "consented", "reason"), [
    (HEAD, ["major"], True, None), (OLD, [], True, "consent_stale"), (HEAD, None, False, "labels_unknown"), (HEAD, [], False, None)])
def test_a_renovate_one_needs_its_consent_on_this_head(head, history, consented, reason):
    row = {"consented": {"1": [HEAD, "renovate_major"]}} if consented else {}
    one = scan({1: {"candidate": {**READY, "head_sha": head, "label_history": history}}}, row=row, head_refs={"1": "renovate/x"})
    assert one.left == ({reason: [1]} if reason else {})


def test_what_the_queue_already_knows_is_not_read():
    labels = {**{str(n): [] for n in range(1, 23)}, "3": ["gate/hold"], "4": ["queue/low"], "6": ["queue/low"]}
    row = {"parked": {"5": PARK, "6": PARK}, "pending_splits": [[1, 2]], "serial_due": 2}
    one = scan(row=row, numbers=range(1, 23), labels=labels, drafts=[7])
    # The owed one is read first, but a suspect is never ready.
    assert one.left == {"suspect": [2, 1], "held": [3], "low_withheld": [4, 6], "parked": [5], "draft": [7]}
    assert one.read == [2, *range(8, 23)] and one.ready == list(range(8, 23))


def test_the_scan_stops_at_sixteen_reads():
    one = scan(numbers=range(1, 20), drafts=[2, 19])
    assert one.read == one.ready == [1, *range(3, 18)] and len(one.read) == 16
    assert (one.left, one.decision["scan_cut"]) == ({"draft": [2, 19], "not_read": [18]}, "inspection_limit")


def test_the_owed_one_is_first_and_not_withheld():
    labels = {str(n): ["queue/low"] if n > 17 else [] for n in range(1, 20)}
    assert scan(row={"serial_due": 19}, numbers=range(1, 20), labels=labels).ready == [19, *range(1, 16)]
    assert scan(row={"serial_due": 19, "parked": {"19": PARK}}, numbers=range(1, 20), labels=labels).left["parked"] == [19]
    for row in ({"serial_due": 2}, {"serial_due": 2, "pending_splits": [[2]]}):
        one = scan({2: {**READY, **CHANGE}}, row=row)
        assert "serial_due" not in one.row and one.saved[-1] == one.row and one.ready == [1]
        assert scan({2: {**READY, "ok": False, "code": "X", **CHANGE}}, row=row).row["serial_due"] == 2
    for change in ({"review_state": "changes_requested"}, {"latest_delegated_review_state": "REQUEST_CHANGES"}):
        one = scan({2: {**READY, **change}}, row={"serial_due": 2})
        assert (one.left, one.row["serial_due"]) == ({"changes_requested": [2]}, 2)


@pytest.mark.parametrize(("extra", "reason"), [
    ({"ok": False, "code": "EXAMPLE"}, "unreadable"),
    ({"pr_state": "closed"}, "not_open"),
    ({"queue_hold": True}, "held"),
    ({"renovate_hold": "renovate_major"}, "held"),
    ({"claim_error": "PR_CLAIM_MISSING"}, "claim_invalid"),
    ({"mergeable": False}, "conflict"),
    (CHANGE, "changes_requested"),
    ({"refresh_first": True}, "refresh_first"),
    ({"label_history": ["major"]}, "consent_missing"),
    ({"label_history": "major"}, "labels_unknown"),
    ({"review_state": "not_approved"}, "isolated"),
    ({"ci_state": "red", "ci_run_conclusion": "failure"}, "isolated"),
])
def test_batch_isolated_precedence(extra, reason):
    assert scan({1: {**READY, "batch_isolated": True, **extra}}).left == {reason: [1]}


def test_batch_isolated_consent_stale_and_serial_due():
    assert scan({1: {"candidate": {**READY, "batch_isolated": True, "head_sha": OLD, "label_history": ["major"]}}},
                row={"consented": {"1": [HEAD, "renovate_major"]}}, head_refs={"1": "renovate/x"}).left == {"consent_stale": [1]}
    owed = scan({2: {**READY, "batch_isolated": True}}, row={"serial_due": 2})
    assert (owed.left, owed.row["serial_due"]) == ({"isolated": [2]}, 2)


@pytest.mark.parametrize("code", sorted(STOP_CODES))
@pytest.mark.parametrize("raised", [False, True], ids=["answer", "raised"])
def test_a_stop_code_ends_the_pass(raised, code):
    error = OperationRefused(code) if raised else {"ok": False, "code": code}
    one = scan({2: error}, numbers=(1, 2, 3), elect=True)
    assert (one.stopped, one.turn.ended, one.read, one.decision, one.row) == (True, True, [1, 2], None, one.prepared)
    assert one.turn.summary["authority_integrity_failed"] and one.turn.summary["results"][0]["pr"] == 2
    with pytest.raises(QueueStateError):
        scan({2: QueueStateError("X")})


@pytest.mark.parametrize("options", [
    {"batching": "off"}, {"batching": "drain"}, {"row": {"active": ACTIVE}}, {"head_refs": {"9": "mq/main/staging-1"}}, {"head_refs": None}])
def test_only_a_free_turn_with_coalesce_scans(options):
    one = scan(**options)
    assert (one.read, one.decision, one.stopped) == ([], None, False)


def test_a_red_base_opens_no_batch():
    labels, event = {"1": [], "2": ["example/repair"]}, {"example/repair": {"actor": "owner", "added": True}}
    one = scan(red=True, elect=True, labels=labels, queue_label_events={"2": event})
    assert one.decision == {"reason": "main_red", "ready": None, "left_out": {}, "scan_cut": None}
    assert (one.read, one.row["active"]["pr"]) == ([], 2)  # only the recovery gets the turn, alone


@pytest.mark.usefixtures("unchecked_reads")
def test_a_batch_needs_a_known_base():
    unknown = {pr: {**READY, "base_sha": None} for pr in (1, 2)}
    assert scan(unknown, main_head_sha=None).decision["reason"] == "base_unknown"
    assert scan(unknown).decision["reason"] is None  # the listing shows it
    assert scan({1: {**READY, "base_sha": "x"}}, main_head_sha=None).decision["reason"] == "base_unknown"  # damaged
    assert scan({1: unknown[1]}, main_head_sha=None).decision["reason"] is None


@pytest.mark.parametrize("reads", [{}, {1: {**READY, "review_state": None}}, {1: {**READY, "queue_hold": True}}, {1: OSError()}, {2: {**READY, **CHANGE}}])
def test_the_scan_does_not_change_the_election(reads):
    with_scan, alone = scan(reads, elect=True), scan(reads, elect=True, batching="drain")
    assert (with_scan.row, with_scan.turn.summary, with_scan.turn.queued) == (alone.row, alone.turn.summary, alone.turn.queued)
    assert with_scan.calls[2:] == alone.calls and json.dumps(with_scan.decision)
