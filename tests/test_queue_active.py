"""The active pull request: what stops it, in which order, how long it waits, and what a park changes."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.queue_active import active_row
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

A, B, C, NOW = "a" * 40, "b" * 40, "c" * 40, 10000
BOT, STALE = "renovate/x", "CI_BASE_STALE"
MAJOR = "renovate_major"
#: Nothing stops this answer: approved, green, no hold and no hold in the history.
READY = {"ok": True, "head_sha": A, "base_sha": B, "pr_state": "open", "review_state": "approved", "ci_state": "green",
         "ci_run_conclusion": "success", "ci_run_id": 7, "ci_run_attempt": 1, "mergeable": True, "merge_candidate": True,
         "label_history": ["queue/low"], "adds_nothing": False}
UNREAD, STOP = OperationRefused("EXAMPLE"), OperationRefused("INTERNAL_ERROR")
UNREVIEWED = {"review_state": None}
CHANGE, CONFLICT = {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, {"blocking_reason": "PR_NOT_MERGEABLE", "mergeable": False}
FAILED = {"blocking_reason": STALE, "ci_run_conclusion": "failure"}
PENDING = {"ci_state": "pending", "ci_run_conclusion": None}
OPERATOR = {"ok": True, "recovery_action": "operator"}
SETTLED = {"unmergeable": [A, B, NOW - 60]}


def follow(*reads, ref="task/x", active=None, row=None, labels=None, attempt=None, cleared=True, steps=(active_row,), refs=True):
    """Run the steps for number 1. Each read is a change of ``READY`` or an error; the last one repeats."""
    calls, saved = [], []

    def inspect(_, pr):
        read = reads[min(calls.count("inspect"), len(reads) - 1)] if pr == 1 else {}
        calls.append("inspect")
        if isinstance(read, Exception):
            raise read
        return {**READY, **read}

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))  # so a refresh or a merge fails the test
    gate.inspect = inspect
    gate.review_attempt = lambda *_: calls.append("review") or attempt or {"ok": True, "recovery_action": "wait"}

    def mark(_, pr, candidate):
        calls.append((pr, candidate))
        if isinstance(cleared, Exception):
            raise cleared
        return {"ok": True} if cleared else {"ok": False, "code": "EXAMPLE"}

    gate.mark_candidate = mark
    listed = {"head_refs": {"1": ref, "2": "task/x"}} if refs else {}
    if labels:
        listed["labels"] = labels
    facts = listing_facts(listed, [1, 2], QueueRules("owner"))
    record = {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": NOW - 10, "started": True, **(active or {})}
    row = {"active": None if elect_row in steps else record, "parked": {}, "agent_streak": 2, "normal_streak": 2, **(row or {})}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: NOW, TurnRules(EvidenceRules(True)), queued=[1, 2])
    numbers = [1, 2]
    raised = None
    try:
        stopped = any(step(turn, row, facts, numbers, open_prs={1, 2}, save=lambda: saved.append(deepcopy(row)))
                      for step in steps)
    except QueueStateError as exc:
        stopped, raised = False, exc
    if not row.get("batch"):
        validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    park, results = row["parked"].get("1"), turn.summary["results"]
    outcome = ("stops" if stopped else park["reason"] if park else "left" if row["active"] is None
               else "waits" if results else "review" if "review" in calls else "goes on")
    return SimpleNamespace(row=row, active=row["active"], park=park, outcome=outcome, calls=calls, saved=len(saved),
                           stored=saved[-1] if saved else None, raised=raised,
                           numbers=numbers, turn=turn, reasons=[r["reason"] for r in results], results=results)


def consent(head=A):
    return {"consented": {"1": [head, MAJOR]}}


@pytest.mark.parametrize(("read", "options", "outcome", "reason"), [
    ({}, {}, "goes on", None),
    ({}, {"ref": BOT}, "goes on", None),
    # One stop alone, with approval and green CI.
    ({"queue_hold": True}, {}, "author_hold", "PR_QUEUE_HOLD"),
    *[({"renovate_hold": hold}, {}, hold, "PR_RENOVATE_HOLD") for hold in (
        MAJOR, "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    ({}, {"ref": BOT, "row": consent(B)}, MAJOR, "RENOVATE_CONSENT_STALE"),
    *[({"label_history": history}, {"ref": BOT}, "renovate_consent_missing", "RENOVATE_CONSENT_MISSING")
      for history in (None, "major", ["x", 7], ["x", "major"], ["premerge"])],
    ({"label_history": None}, {"ref": BOT, "row": consent()}, "goes on", None),
    ({"label_history": None}, {}, "goes on", None),
    (CHANGE, {}, "changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
    (CHANGE, {"ref": BOT}, "renovate_changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
    (CONFLICT, {"active": SETTLED}, "conflict", "PR_NOT_MERGEABLE"),
    (FAILED, {}, "ci_failed", STALE),
    ({**FAILED, "blocking_reason": "PR_BASE_STALE"}, {}, "ci_failed", "PR_BASE_STALE"),
    ({"adds_nothing": True}, {}, "already_in_base", "PR_ALREADY_IN_BASE"),
    ({"adds_nothing": 1}, {}, "goes on", None),
    (UNREVIEWED, {}, "review", None),
    (UNREVIEWED, {"attempt": OPERATOR}, "review_execution_failed", "REVIEW_EXECUTION_FAILED"),
    # The order: the first of two stops wins.
    ({**UNREVIEWED, "adds_nothing": True}, {"attempt": OPERATOR}, "already_in_base", "PR_ALREADY_IN_BASE"),
    ({**UNREVIEWED, "queue_hold": True}, {}, "review", None),
    ({**CHANGE, "queue_hold": True}, {}, "author_hold", "PR_QUEUE_HOLD"),
    ({"queue_hold": True}, {"ref": BOT, "row": consent(B)}, "author_hold", "PR_QUEUE_HOLD"),
    ({"queue_hold": True, "label_history": None}, {"ref": BOT}, "author_hold", "PR_QUEUE_HOLD"),
    ({**CHANGE, "label_history": None}, {"ref": BOT}, "renovate_consent_missing", "RENOVATE_CONSENT_MISSING"),
    (CHANGE, {"ref": BOT, "row": consent(B)}, MAJOR, "RENOVATE_CONSENT_STALE"),
    ({**PENDING, "queue_hold": True}, {}, "author_hold", "PR_QUEUE_HOLD"),
    ({**PENDING, "label_history": None}, {"ref": BOT}, "renovate_consent_missing", "RENOVATE_CONSENT_MISSING"),
    (PENDING, {"ref": BOT, "row": consent(B)}, MAJOR, "RENOVATE_CONSENT_STALE"),
    ({**PENDING, **CHANGE}, {}, "changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
    ({**PENDING, **CONFLICT}, {"active": SETTLED}, "conflict", "PR_NOT_MERGEABLE"),
    ({**FAILED, "ci_state": "pending"}, {}, "ci_failed", STALE),
    # A refresh can repair a run on an older base, and one time a failed run of a Renovate branch.
    ({"ci_state": "pending", "blocking_reason": STALE}, {}, "goes on", None),
    (FAILED, {"ref": BOT}, "goes on", None),
    (FAILED, {"ref": BOT, "active": {"refreshed_head": C}}, "goes on", None),
    (FAILED, {"ref": BOT, "active": {"refreshed_head": A}}, "renovate_ci_failed", STALE),
    (FAILED, {"labels": {"1": ["renovate"], "2": []}}, "renovate_ci_failed", STALE),
    # No CI verdict yet, and a verdict that another step handles.
    (PENDING, {}, "waits", "PR_CI_NOT_GREEN"),
    ({**PENDING, "blocking_reason": "CI_PROFILE_PENDING"}, {}, "waits", "CI_PROFILE_PENDING"),
    ({"ci_state": "pending", "ci_run_conclusion": "failure"}, {}, "waits", "PR_CI_NOT_GREEN"),
    ({"ci_state": "red", "ci_run_conclusion": None}, {}, "waits", "PR_CI_NOT_GREEN"),
    ({"ci_state": "red", "ci_run_conclusion": "failure"}, {}, "goes on", None),
    ({"ci_state": "unavailable", "ci_run_conclusion": None}, {}, "goes on", None),
    *[({"ci_state": "unavailable", "blocking_reason": code}, {}, "waits", code) for code in ("CI_API_UNAVAILABLE", "CI_HEAD_STALE")],
    ({"ci_state": "unavailable", "ci_run_conclusion": "failure", "blocking_reason": "CI_HEAD_STALE"}, {}, "goes on", None),
    ({**PENDING, "blocking_reason": "INTERNAL_ERROR"}, {}, "stops", "INTERNAL_ERROR"),
])
def test_the_verdict(read, options, outcome, reason):
    one = follow(read, **options)
    assert (one.outcome, one.reasons) == (outcome, [reason] if reason else [])
    assert one.stored == one.row  # a park, a stop and a new time are all saved
    assert (one.active is None) == (one.park is not None) == (1 not in one.numbers)


NARROW = {**UNREVIEWED, "ci_state": "pending", "ci_review_accepted": True, "recorded_base_sha": C}


@pytest.mark.parametrize(("read", "outcome"), [
    ({**UNREVIEWED, "claim_error": "PR_CLAIM_MISSING"}, "goes on"), ({**UNREVIEWED, "claim_error": "OTHER"}, "review"),
    ({**UNREVIEWED, "latest_delegated_review_state": "APPROVED"}, "review"),
    ({**UNREVIEWED, "blocking_reason": STALE}, "goes on"), ({**UNREVIEWED, **CHANGE}, "changes_requested"),
    ({**UNREVIEWED, **CONFLICT}, "waits"), (NARROW, "review"), ({**NARROW, "ci_run_conclusion": None}, "waits"),
    ({**NARROW, "ci_review_accepted": 1}, "waits"), ({**NARROW, "blocking_reason": STALE}, "review"),
    ({**NARROW, "blocking_reason": STALE, "ci_run_conclusion": None}, "waits"),
    *[({**NARROW, "blocking_reason": STALE, **change}, "goes on") for change in (
        {"recorded_base_sha": B}, {"recorded_base_sha": "x"}, {"mergeable": None}, {"mergeable": False}, {"refresh_first": True},
        {"ci_review_accepted": False}, {"latest_delegated_review_state": "APPROVED"}, {"blocking_reason": "PR_BASE_STALE"})],
])
def test_what_waits_for_a_review(read, outcome):
    assert follow(read).outcome == outcome


@pytest.mark.parametrize(("code", "active", "age", "outcome"), [
    (None, {}, 3599, "waits"), (None, {}, 3600, "ci_stalled"),
    ("CI_RUN_MISSING", {"started": False}, 1199, "waits"), ("CI_RUN_MISSING", {"started": False}, 1200, "ci_stalled"),
    ("CI_RUN_QUEUED", {"started": False}, 1200, "ci_stalled"), ("CI_RUN_QUEUED", {}, 1200, "waits"),
    ("CI_PROFILE_PENDING", {"started": False}, 1200, "waits"), ("CI_RUN_IN_PROGRESS", {"started": False}, 1200, "waits"),
    ("CI_RUN_QUEUED", {"progress": ["CI_RUN_IN_PROGRESS", 1]}, 3600, "waits"),
    ("CI_RUN_QUEUED", {"progress": ["CI_RUN_QUEUED", 1]}, 3600, "ci_stalled"),
    (None, {"run": [6, 1]}, 3600, "waits"), (None, {"head": C}, 3600, "waits"), (None, {"base": C}, 3600, "ci_stalled"),
])
def test_the_limits_of_a_ci_wait(code, active, age, outcome):
    one = follow({**PENDING, "blocking_reason": code}, active={"wait_since": NOW - age, "retained": ["X", 9], **active})
    assert one.outcome == outcome and "retained" not in (one.active or {})
    if active.keys() & {"run", "head"}:
        assert (one.active["wait_since"], one.active["started"]) == (NOW, False)


def test_the_active_record_follows_the_read():
    read = {**PENDING, "head_sha": C, "base_sha": A, "ci_run_id": None, "blocking_reason": "CI_RUN_QUEUED"}
    one = follow(read, active=SETTLED)
    assert one.active == {"pr": 1, "head": C, "base": A, "run": [7, 1], "wait_since": NOW, "started": False,
                          "progress": ["CI_RUN_QUEUED", NOW]}
    one = follow({**PENDING, "blocking_reason": "CI_RUN_QUEUED"}, active={"progress": ["CI_RUN_MISSING", 1]})
    assert one.active["progress"] == ["CI_RUN_QUEUED", NOW]
    assert follow({**PENDING, "blocking_reason": "CI_RUN_IN_PROGRESS"}, active={"started": False}).active["started"]
    assert follow({}, active={"retained": ["X", 9]}).active["retained"] == ["X", 9]
    assert "unmergeable" not in follow({"mergeable": None}, active=SETTLED).active  # only ``False`` keeps the time


@pytest.mark.parametrize(("seen", "outcome", "since"), [
    (None, "waits", NOW), ([A, B, NOW - 59], "waits", NOW - 59), ([A, B, NOW - 60], "conflict", None),
    ([C, B, 1], "waits", NOW), ([A, C, 1], "waits", NOW),
])
def test_a_conflict_parks_only_after_it_settled(seen, outcome, since):
    one = follow(CONFLICT, active={"unmergeable": seen} if seen else {})
    assert one.outcome == outcome
    assert one.park["code"] == "PR_NOT_MERGEABLE" if since is None else one.active["unmergeable"] == [A, B, since]


@pytest.mark.parametrize(("read", "age", "outcome", "reason"), [
    (UNREAD, 3599, "waits", "EXAMPLE"), (UNREAD, 3600, "evidence_unavailable", "INSPECT_STALLED"),
    (STOP, 3600, "stops", "INTERNAL_ERROR"),
])
def test_an_unreadable_one(read, age, outcome, reason):
    one = follow(read, active={"wait_since": NOW - age, "progress": ["CI_RUN_QUEUED", NOW - 10]})  # no progress time
    assert (one.outcome, one.reasons, one.active is None) == (outcome, [reason], outcome == "evidence_unavailable")
    assert one.park is None or one.stored == one.row
    assert not one.park or one.park["review"] == [None, None] and one.park["head"] == A and one.calls[-1] == (1, False)


@pytest.mark.parametrize(("state", "calls"), [("draft", ["inspect", (1, False)]), ("closed", ["inspect"]), ("merged", ["inspect"])])
def test_one_that_left_the_queue(state, calls):
    one = follow({"pr_state": state})
    assert (one.outcome, one.calls, one.numbers, one.turn.queued, one.saved) == ("left", calls, [2], [2], 1)


def test_a_label_hold_withdraws_the_consent_and_its_mark_waits():
    one = follow({"renovate_hold": MAJOR}, ref=BOT, row=consent(), cleared=False)
    assert "consented" not in one.row and one.row["clear_candidates"] == [1] and one.calls[-1] == (1, False)
    assert one.stored == one.row  # saved also when the mark stays
    one = follow({"renovate_hold": "renovate_consent_missing"}, ref=BOT, row=consent(), cleared=False)
    assert one.row["consented"] == consent()["consented"] and "clear_candidates" not in one.row
    assert follow({"queue_hold": True, "merge_candidate": False}).calls == ["inspect"]


@pytest.mark.parametrize(("again", "outcome", "reasons", "review"), [
    ({**CHANGE, "latest_delegated_review_id": 5, "head_sha": C, "ci_run_id": 8}, "changes_requested", [], 5), (UNREAD, "changes_requested", ["EXAMPLE"], 4),
    (STOP, "stops", ["INTERNAL_ERROR"], None),
])
def test_a_requested_change_is_read_again_for_the_park(again, outcome, reasons, review):
    one = follow({**CHANGE, "latest_delegated_review_id": 4}, again)
    assert (one.outcome, one.reasons) == (outcome, ["PR_REVIEW_CHANGES_REQUESTED", *reasons])
    assert (one.park or {"review": [None]})["review"][0] == review
    assert one.park is None or (one.park["head"], one.park["run"]) == (A, [7, 1])  # what the verdict was for


def test_an_error_of_the_state_in_a_park_leaves_the_row_unchanged():
    one = follow({"adds_nothing": True}, cleared=QueueStateError("AUTOMERGE_STATE_INVALID"))
    assert one.raised is not None and one.calls[-1] == (1, False)
    assert (one.active["pr"], one.park, one.numbers) == (1, None, [1, 2])


def test_a_park_for_nothing_to_land_keeps_the_run_of_the_read():
    assert follow({"adds_nothing": True, "ci_run_id": None, "ci_run_attempt": None}).park["run"] == [None, None]


@pytest.mark.parametrize(("steps", "streaks"), [((elect_row, active_row), (2, 2)), ((active_row,), (2, 2)), ((elect_row,), (3, 3))])
def test_only_a_park_in_the_pass_of_the_election_gives_the_slots_back(steps, streaks):
    one = follow({"adds_nothing": True}, steps=steps, labels={"1": [], "2": ["queue/low"]})
    assert (one.row["agent_streak"], one.row["normal_streak"]) == streaks
    assert one.calls[:2] == (["inspect", (1, False)] if active_row in steps else ["inspect"])


def test_a_renovate_election_that_parks_took_no_slot():
    one = follow({"label_history": None}, ref=BOT, steps=(elect_row, active_row), row={"parked": {"2": {
        "reason": "author_hold", "head": A, "run": [None, None], "review": [None, None]}}})
    assert (one.outcome, one.row["agent_streak"], one.row["normal_streak"]) == ("renovate_consent_missing", 0, 2)


@pytest.mark.parametrize("options", [{"row": {"batch": {"pr": 2}}}, {"refs": False}], ids=["batch", "unread-branches"])
def test_nothing_happens_beside_a_batch_or_with_unread_branches(options):
    one = follow({"queue_hold": True}, **options)
    assert (one.outcome, one.calls, one.saved, one.active["wait_since"]) == ("goes on", [], 0, NOW - 10)
