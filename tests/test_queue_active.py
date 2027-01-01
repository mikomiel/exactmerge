"""The active pull request: what stops it, in which order, how long it waits, and what a park changes."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from exactmerge import queue_active
from exactmerge.operations import _OPERATIONS, CheckedOperations, OperationRefused
from exactmerge.queue_active import active_row
from exactmerge.queue_evidence import EvidenceRules
from exactmerge.queue_order import QueueRules, listing_facts
from exactmerge.queue_select import elect_row
from exactmerge.queue_state import QueueStateError, validate
from exactmerge.queue_turn import RepositoryTurn, TurnRules
from exactmerge.queue_turns import run_turns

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
RED, NARROW_ONLY = {"ci_state": "red", "ci_run_conclusion": "failure"}, "CI_PROFILE_INSUFFICIENT"
STARTED = {"ok": True, "code": "RERUN_STARTED", "run_id": 7, "head_sha": A, "rerun_jobs": [3]}
MOVED, CALLED = {"ok": True, "code": "EXAMPLE", "head_sha": C}, ("refresh", 1, A, B)
MERGED, MERGE = {"ok": True, "code": "EXAMPLE"}, ("merge", 1, A, B)
NEW_MARK = {"ok": True, "changed": True}


def follow(*reads, ref="task/x", active=None, row=None, labels=None, attempt=None, cleared=True, steps=(active_row,), refs=True,
           rerun=None, stops=(), refresh=None, spent=False,
           merge=None, marked=NEW_MARK):
    """Run the steps for number 1. Each read is a change of ``READY`` or an error; the last one repeats."""
    calls, saved, sleeps = [], [], []

    def inspect(_, pr):
        read = reads[min(calls.count("inspect"), len(reads) - 1)] if pr == 1 else {}
        calls.append("inspect")
        if isinstance(read, Exception):
            raise read
        return {**READY, **read}

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, lambda *_: pytest.fail("not expected")))  # so an unexpected refresh or merge fails the test
    gate.inspect = inspect
    gate.review_attempt = lambda *_: calls.append("review") or attempt or {"ok": True, "recovery_action": "wait"}

    def rerun_lost(*_):
        calls.append("rerun")
        if isinstance(rerun, Exception):
            raise rerun
        return rerun

    if rerun is not None:
        gate.rerun_lost = rerun_lost

    def refreshing(_, *args):
        calls.append(("refresh", *args))
        stored.append(saved[-1]["active"].get("refreshed") if saved else None)
        if isinstance(refresh, Exception):
            raise refresh
        return refresh

    stored = []  # ``refreshed`` in the state file at the time of each refresh
    if refresh is not None:
        gate.refresh = refreshing

    def merging(_, *args):
        calls.append(("merge", *args))
        if isinstance(merge, Exception):
            raise merge
        return merge

    if merge is not None:
        gate.merge = merging

    def mark(_, pr, candidate):
        calls.append((pr, candidate))
        if isinstance(answer := marked if candidate else cleared, Exception):
            raise answer
        if candidate:
            return marked
        return {"ok": True} if cleared else {"ok": False, "code": "EXAMPLE"}

    gate.mark_candidate = mark
    listed = {"head_refs": {"1": ref, "2": "task/x"}} if refs else {}
    if labels:
        listed["labels"] = labels
    facts = listing_facts(listed, [1, 2], QueueRules("owner"))
    record = {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": NOW - 10, "started": True, **(active or {})}
    row = {"active": None if elect_row in steps else record, "parked": {}, "agent_streak": 2, "normal_streak": 2, **(row or {})}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: NOW, TurnRules(EvidenceRules(True), TurnRules().stop_codes | {*stops}), queued=[1, 2], refreshed=spent, sleep=sleeps.append)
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
    last = results[-1] if results else {}
    outcome = ("stops" if stopped else park["reason"] if park else "merged" if last.get("outcome") == "merged" else "left" if row["active"] is None
               else "refreshed" if last.get("outcome") == "refreshed"
               else "marked" if last.get("reason") == "PR_CANDIDATE_MARKED" else "waits" if results else "review" if "review" in calls else "goes on")
    return SimpleNamespace(row=row, active=row["active"], park=park, outcome=outcome, calls=calls, saved=len(saved),
                           stored=saved[-1] if saved else None, raised=raised,
                           numbers=numbers, turn=turn, reasons=[r["reason"] for r in results if "reason" in r], results=results,
                           refreshes=[call for call in calls if call[0] == "refresh"], known=stored,
                           merges=[call for call in calls if call[0] == "merge"], sleeps=sleeps)


def consent(head=A):
    return {"consented": {"1": [head, MAJOR]}}


def test_a_crash_after_a_new_mark_keeps_its_wait():
    read = {"blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": False}
    one = follow(read, active={"wait_since": NOW - 9000})
    assert one.outcome == "marked"
    assert (one.stored["active"]["wait_since"], one.stored["active"]["started"]) == (NOW, False)
    # A crash keeps only what was saved. The mark is there and its run is not there yet.
    two = follow({"blocking_reason": "CI_RUN_MISSING", "ci_state": "no_run", "merge_candidate": True}, active=one.stored["active"])
    assert (two.outcome, two.calls) == ("waits", ["inspect"])


@pytest.mark.parametrize(("read", "options", "outcome", "reason"), [
    ({}, {}, "merged", None),
    ({}, {"ref": BOT}, "merged", None),
    # One stop alone, with approval and green CI.
    ({"queue_hold": True}, {}, "author_hold", "PR_QUEUE_HOLD"),
    *[({"renovate_hold": hold}, {}, hold, "PR_RENOVATE_HOLD") for hold in (
        MAJOR, "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    ({}, {"ref": BOT, "row": consent(B)}, MAJOR, "RENOVATE_CONSENT_STALE"),
    *[({"label_history": history}, {"ref": BOT}, "renovate_consent_missing", "RENOVATE_CONSENT_MISSING")
      for history in (None, "major", ["x", 7], ["x", "major"], ["premerge"])],
    ({"label_history": None}, {"ref": BOT, "row": consent()}, "merged", None),
    ({"label_history": None}, {}, "merged", None),
    (CHANGE, {}, "changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
    (CHANGE, {"ref": BOT}, "renovate_changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
    (CONFLICT, {"active": SETTLED}, "conflict", "PR_NOT_MERGEABLE"),
    (FAILED, {}, "ci_failed", STALE),
    ({**FAILED, "blocking_reason": "PR_BASE_STALE"}, {}, "ci_failed", "PR_BASE_STALE"),
    ({"adds_nothing": True}, {}, "already_in_base", "PR_ALREADY_IN_BASE"),
    ({"adds_nothing": 1}, {}, "merged", None),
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
    ({"ci_state": "pending", "blocking_reason": STALE}, {}, "refreshed", None),
    (FAILED, {"ref": BOT}, "refreshed", None), (FAILED | RED, {"ref": BOT}, "refreshed", None),
    (FAILED, {"ref": BOT, "active": {"refreshed_head": C}}, "refreshed", None),
    (FAILED, {"ref": BOT, "active": {"refreshed_head": A}}, "renovate_ci_failed", STALE),
    (FAILED, {"labels": {"1": ["renovate"], "2": []}}, "renovate_ci_failed", STALE),
    # No CI verdict yet, and a verdict that another step handles.
    (PENDING, {}, "waits", "PR_CI_NOT_GREEN"),
    ({**PENDING, "blocking_reason": "CI_PROFILE_PENDING"}, {}, "waits", "CI_PROFILE_PENDING"),
    ({"ci_state": "pending", "ci_run_conclusion": "failure"}, {}, "waits", "PR_CI_NOT_GREEN"),
    ({"ci_state": "red", "ci_run_conclusion": None}, {}, "waits", "PR_CI_NOT_GREEN"),
    (RED, {}, "ci_failed", "PR_CI_NOT_GREEN"), (RED, {"ref": BOT}, "renovate_ci_failed", "PR_CI_NOT_GREEN"),
    ({**RED, "blocking_reason": "INTERNAL_ERROR"}, {}, "stops", "INTERNAL_ERROR"),
    ({"ci_state": "unavailable", "ci_run_conclusion": None}, {}, "waits", "PR_CI_NOT_GREEN"),
    *[({"ci_state": "unavailable", "blocking_reason": code}, {}, "waits", code) for code in ("CI_API_UNAVAILABLE", "CI_HEAD_STALE")],
    ({"ci_state": "unavailable", "ci_run_conclusion": "failure", "blocking_reason": "CI_HEAD_STALE"}, {}, "ci_failed", "CI_HEAD_STALE"),
    ({**PENDING, "blocking_reason": "INTERNAL_ERROR"}, {}, "stops", "INTERNAL_ERROR"),
])
def test_the_verdict(read, options, outcome, reason):
    one = follow(read, **options, refresh=MOVED if outcome == "refreshed" else None, merge=MERGED)
    assert (one.outcome, one.reasons, one.merges) == (outcome, [reason] if reason else [], [MERGE] * (outcome == "merged"))
    assert one.refreshes == [CALLED] * (outcome == "refreshed")
    assert outcome == "refreshed" or one.stored == one.row  # a park, a stop and a new time are all saved
    assert (one.active is None) == (one.park is not None or outcome == "merged") == (1 not in one.numbers)


NARROW = {**UNREVIEWED, "ci_state": "pending", "ci_review_accepted": True, "recorded_base_sha": C}


@pytest.mark.parametrize(("read", "outcome"), [
    ({**UNREVIEWED, "claim_error": "PR_CLAIM_MISSING"}, "claim_unavailable"), ({**UNREVIEWED, "claim_error": "OTHER"}, "review"),
    ({**UNREVIEWED, "latest_delegated_review_state": "APPROVED"}, "review"),
    ({**UNREVIEWED, "blocking_reason": STALE}, "refreshed"), ({**UNREVIEWED, **CHANGE}, "changes_requested"),
    ({**UNREVIEWED, **CONFLICT}, "waits"), (NARROW, "review"), ({**NARROW, "ci_run_conclusion": None}, "waits"),
    ({**NARROW, "ci_review_accepted": 1}, "waits"), ({**NARROW, "blocking_reason": STALE}, "review"),
    ({**NARROW, "blocking_reason": STALE, "claim_error": "PR_CLAIM_MISSING"}, "claim_unavailable"),
    ({**NARROW, "blocking_reason": STALE, "ci_run_conclusion": None}, "waits"),
    *[({**NARROW, "blocking_reason": STALE, **change}, "refreshed") for change in (
        {"recorded_base_sha": B}, {"recorded_base_sha": "x"}, {"mergeable": None}, {"mergeable": False}, {"refresh_first": True},
        {"ci_review_accepted": False}, {"latest_delegated_review_state": "APPROVED"}, {"blocking_reason": "PR_BASE_STALE"})],
])
def test_what_waits_for_a_review(monkeypatch, read, outcome):
    one = follow(read, refresh=MOVED if outcome == "refreshed" else None)
    assert (one.outcome, one.refreshes) == (outcome, [CALLED] * (outcome == "refreshed"))
    if outcome == "review":  # the place of a later write is never reached, and no wait or count changes
        monkeypatch.setattr(queue_active, "before_write", pytest.fail)
        one = follow(read, active={"retained": ["X", 9], "ci_missing": [A, 1], "wait_since": 1})
        assert (one.active["retained"], one.active["ci_missing"], one.active["wait_since"], one.results) == (["X", 9], [A, 1], 1, [])


@pytest.mark.parametrize(("read", "outcome", "reason"), [
    # Narrowed run accepted, approved on an older base, unmarked: must mark instead of waiting_review.
    ({**NARROW, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": False,
      "latest_delegated_review_state": "APPROVED"}, "marked", "PR_CANDIDATE_MARKED"),
    # Negative controls: unreviewed, already marked, or narrowed-only merge profile still wait for review.
    ({**NARROW, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": False}, "review", None),
    ({**NARROW, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": True,
      "latest_delegated_review_state": "APPROVED"}, "review", None),
    ({**NARROW, "blocking_reason": NARROW_ONLY, "ci_state": "pending", "merge_candidate": False,
      "ci_merge_profile": "checks/c2", "latest_delegated_review_state": "APPROVED"}, "review", None),
])
def test_profile_insufficient_with_older_base_approval_marks_candidate(read, outcome, reason):
    one = follow(read)
    assert (one.outcome, one.reasons) == (outcome, [reason] if reason else [])
    assert one.calls.count((1, True)) == (outcome == "marked")


def test_marked_candidate_with_older_base_approval_progresses_to_review_and_merge():
    from exactmerge import queue_review as qr

    rules = EvidenceRules(True)
    facts = listing_facts({}, [1], QueueRules("owner"))
    unmarked = {**READY, **NARROW, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable",
                "merge_candidate": False, "latest_delegated_review_state": "APPROVED"}
    marked_green = {**READY, **UNREVIEWED, "merge_candidate": True,
                    "latest_delegated_review_state": "APPROVED"}
    approved_exact = {**READY, "merge_candidate": True}

    def target(read):
        return qr.review_target(rules, {"active": {"pr": 1}, "parked": {}}, facts, 1, read)

    # Pass 1: active marks candidate; review skips while mark is due.
    pass1 = follow(unmarked)
    assert (pass1.outcome, pass1.reasons) == ("marked", ["PR_CANDIDATE_MARKED"])
    assert target(unmarked) == (None, "approved")
    # Pass 2: once marked and green on current base, active waits while review requests exact-base base B.
    pass2 = follow(marked_green, active=pass1.stored["active"])
    assert pass2.outcome == "review"
    assert target(marked_green) == (B, None)
    # Pass 2 edge: marked while still reading narrowed CI_PROFILE_INSUFFICIENT requests recorded base C.
    marked_narrow = {**unmarked, "merge_candidate": True}
    assert follow(marked_narrow, active=pass1.stored["active"]).outcome == "review"
    assert target(marked_narrow) == (C, None)
    # Pass 3: once exact-base approval lands, review skips and active merges.
    assert target(approved_exact) == (None, "approved")
    pass3 = follow(approved_exact, active=pass1.stored["active"], merge=MERGED)
    assert (pass3.outcome, pass3.merges) == ("merged", [MERGE])


@pytest.mark.parametrize(("code", "stops"), [
    ("INTERNAL_ERROR", ()),
    ("REVIEW_SUPERVISOR_UNAVAILABLE", ()),
    ("CUSTOM_STOP", ("CUSTOM_STOP",)),
])
def test_stop_code_never_marks_with_older_base_approval(code, stops):
    read = {**READY, **UNREVIEWED, "merge_candidate": False,
            "latest_delegated_review_state": "APPROVED", "blocking_reason": code}
    one = follow(read, stops=stops)
    assert (one.outcome, one.reasons) == ("stops", [code])
    assert not any(isinstance(call, tuple) and call == (1, True) for call in one.calls)
    assert queue_active.review_missing(read, EvidenceRules(True), stop_codes=stops or ("INTERNAL_ERROR", "REVIEW_SUPERVISOR_UNAVAILABLE")) is True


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


@pytest.mark.parametrize(("ref", "again", "clears"), [
    ("task/x", {"review_state": "approved"}, True),
    ("task/x", {"review_state": "approved", "merge_candidate": False}, False),
    (BOT, {"latest_delegated_review_state": "APPROVED", "latest_delegated_review_id": 5}, True),
])
def test_a_cleared_rejection_on_readback_releases_without_parking(ref, again, clears):
    one = follow({**CHANGE, "latest_delegated_review_id": 4}, again, ref=ref)
    assert (one.outcome, one.park, one.active, one.numbers) == ("left", None, None, [1, 2])
    assert one.saved >= 2 and one.stored == one.row and one.stored["active"] is None
    assert one.calls == (["inspect", "inspect", (1, False)] if clears else ["inspect", "inspect"])


def test_a_cleared_rejection_in_election_pass_gives_slots_back():
    rejected = {**CHANGE, "review_state": "changes_requested"}
    one = follow({}, rejected, {}, steps=(elect_row, active_row), labels={"1": [], "2": ["queue/low"]})
    assert (one.outcome, one.park, one.active, one.numbers) == ("left", None, None, [1, 2])
    assert (one.row["agent_streak"], one.row["normal_streak"]) == (2, 2)
    assert one.calls == ["inspect", "inspect", "inspect", (1, False)]


@pytest.mark.parametrize("ref", ["task/x", BOT])
@pytest.mark.parametrize("again", [
    {"review_state": "changes_requested"},
    {"latest_delegated_review_state": "REQUEST_CHANGES", "latest_delegated_review_id": 5},
    CHANGE,
])
def test_a_standing_rejection_on_readback_still_parks(ref, again):
    one = follow({**CHANGE, "latest_delegated_review_id": 4}, again, ref=ref)
    expected = "renovate_changes_requested" if ref == BOT else "changes_requested"
    assert (one.outcome, one.park["reason"], one.numbers) == (expected, expected, [2])


def test_run_turns_reevaluates_a_concurrently_approved_pull_request():
    reads = [
        {**READY, **CHANGE, "latest_delegated_review_id": 4},
        {**READY, "latest_delegated_review_state": "APPROVED", "latest_delegated_review_id": 5},
        {**READY, "merge_candidate": False},
    ]
    calls, saved = [], []

    def inspect(_, pr):
        assert pr == 1
        calls.append("inspect")
        return reads.pop(0)

    def mark(_, pr, candidate):
        calls.append((pr, candidate))
        return {"ok": True, "changed": True}

    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: pytest.fail("not expected")),
        "inspect": inspect,
        "mark_candidate": mark,
    })
    facts = listing_facts({"head_refs": {"1": "task/x"}}, [1], QueueRules("owner"))
    row = {"active": {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": NOW - 10, "started": True},
           "parked": {}, "agent_streak": 2, "normal_streak": 2}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: NOW, TurnRules(EvidenceRules(True)), queued=[1])
    numbers = [1]
    assert run_turns(turn, row, facts, numbers, open_prs={1}, save=lambda: saved.append(deepcopy(row))) is False
    assert (row["parked"], row["active"]["pr"], numbers) == ({}, 1, [1])
    assert calls == ["inspect", "inspect", (1, False), "inspect", (1, True)]
    assert turn.summary["elected"] == [{"pr": 1, "tier": 0}]
    assert turn.summary["results"] == [
        {"pr": 1, "outcome": "retained", "reason": "PR_REVIEW_CHANGES_REQUESTED"},
        {"pr": 1, "outcome": "retained", "reason": "PR_CANDIDATE_MARKED"},
    ]
    assert len(saved) == 4 and saved[1]["active"] is None and saved[1]["parked"] == {} and saved[2]["active"]["pr"] == 1
    assert row["active"]["started"] is False


def test_an_error_of_the_state_in_a_park_leaves_the_row_unchanged():
    one = follow({"adds_nothing": True}, cleared=QueueStateError("AUTOMERGE_STATE_INVALID"))
    assert one.raised is not None and one.calls[-1] == (1, False)
    assert (one.active["pr"], one.park, one.numbers) == (1, None, [1, 2])


def test_a_park_for_nothing_to_land_keeps_the_run_of_the_read():
    unread = {"ci_run_id": None, "ci_run_attempt": None}
    assert follow({"adds_nothing": True, **unread}).park["run"] == [None, None]
    # A refused refresh says the same, but no read proved it: the known run stays.
    refused = follow({**OLD, **unread}, refresh={"ok": False, "code": "PR_ALREADY_IN_BASE"})
    assert (refused.outcome, refused.park["run"]) == ("already_in_base", [7, 1])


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


@pytest.mark.parametrize("answer", [
    None, {"ok": False, "code": "RERUN_LIMIT_REACHED"}, {"ok": False, "code": "RERUN_STARTED"}, {"ok": True, "code": "EXAMPLE"},
    {"ok": True}, {"ok": 1, "code": "RERUN_STARTED"}, [], UNREAD, OSError()])
def test_only_a_proven_rerun_keeps_a_red_one(answer):
    one = follow(RED, rerun=answer)
    assert (one.outcome, one.reasons, one.calls.count("rerun")) == ("ci_failed", ["PR_CI_NOT_GREEN"], answer is not None)


def test_a_rerun_waits_like_ci_and_ends_when_the_gate_refuses_a_second_one():
    one = follow({**RED, "blocking_reason": "CI_EXAMPLE"}, rerun=STARTED, active={"wait_since": 1, "retained": ["X", 9]})
    assert one.results == [{"pr": 1, "outcome": "retained", "reason": "CI_RERUN_LOST", "run_id": 7, "head_sha": A, "rerun_jobs": [3]}]
    assert (one.active["wait_since"], one.active["started"], one.calls) == (NOW, False, ["inspect", "rerun"])
    assert (one.stored["active"]["wait_since"], one.stored["active"]["started"]) == (NOW, False)
    assert "retained" not in one.active
    two = follow(RED, active=one.active, rerun={"ok": False, "code": "RERUN_LIMIT_REACHED"})
    assert (two.outcome, two.calls.count("rerun")) == ("ci_failed", 1)
    assert follow(RED, rerun=STARTED, active=one.active, row={"active": None, "parked": {"1": two.park}}).calls == []
    failed = follow(RED, rerun=QueueStateError("AUTOMERGE_STATE_INVALID"))
    assert failed.raised is not None and failed.active is not None and failed.park is None


def test_a_stop_code_ends_the_turn_before_a_rerun():
    one = follow({**RED, "blocking_reason": "INTERNAL_ERROR"}, rerun=STARTED)
    assert (one.outcome, one.reasons, one.calls) == ("stops", ["INTERNAL_ERROR"], ["inspect"])


AUTHORITY = "EXAMPLE_AUTHORITY"  # a code that only the adapter adds
STOPPED = [(code, answer) for code in ("INTERNAL_ERROR", AUTHORITY)
           for answer in (OperationRefused(code), {"ok": False, "code": code})]


@pytest.mark.parametrize(("code", "answer"), STOPPED)
def test_a_stop_code_of_the_rerun_parks_nothing_and_keeps_the_wait(code, answer):
    one = follow(RED, rerun=answer, stops=[AUTHORITY])
    assert (one.outcome, one.calls) == ("stops", ["inspect", "rerun"])
    assert one.results == [{"pr": 1, "outcome": "retained", "reason": code, "authority_integrity_failed": True}]
    assert (one.active["wait_since"], one.active["started"], one.park) == (NOW - 10, True, None)
    assert one.turn.summary["authority_integrity_failed"] and one.stored == one.row


@pytest.mark.parametrize(("read", "options"), [
    ({}, {}), (FAILED, {}), (FAILED | RED, {"ref": BOT}), (CHANGE | RED, {}), ({**RED, "queue_hold": True}, {}), ({**RED, "adds_nothing": True}, {}),
    (RED, {"ref": BOT, "row": consent(B)}), ({**RED, "label_history": None}, {"ref": BOT}), ({**RED, "ci_state": "pending"}, {}),
    ({**RED, "ci_run_conclusion": None}, {}), ({"mergeable": None}, {}), (UNREAD, {}), (UNREVIEWED, {})])
def test_nothing_else_asks_for_a_rerun(read, options):
    one = follow(read, rerun=STARTED, refresh=MOVED, merge=MERGED, **options)
    assert "rerun" not in one.calls and one.refreshes == [CALLED] * (read == FAILED | RED)


MISSING = {**PENDING, "blocking_reason": "CI_RUN_MISSING", "recorded_base_sha": B}


@pytest.mark.parametrize(("read", "active", "age", "outcome"), [
    ({}, {}, 599, "waits"), ({}, {}, 600, "ci_run_missing"), ({"ci_head_sha": C}, {}, 599, "waits"), ({"ci_head_sha": C}, {}, 600, "pull_ref_stale"),
    ({"ci_head_sha": A}, {}, 600, "ci_run_missing"), ({"ci_head_sha": 7}, {}, 600, "ci_run_missing"), ({"recorded_base_sha": None}, {}, 600, "ci_run_missing"),
    # A refresh comes before the park, once for each head.
    ({"recorded_base_sha": C}, {}, 599, "waits"), ({"recorded_base_sha": C}, {}, 600, "refreshed"),
    ({"recorded_base_sha": C}, {"refreshed": B}, 600, "refreshed"), ({"recorded_base_sha": C, "ci_head_sha": C}, {}, 600, "refreshed"),
    ({"recorded_base_sha": C}, {"wait_since": NOW - 1200}, 1200, "refreshed"), ({"recorded_base_sha": C}, {"refreshed": A}, 600, "ci_run_missing"),
])
def test_a_head_without_a_run(read, active, age, outcome):
    one = follow({**MISSING, **read}, active={"started": False, "ci_missing": [A, NOW - age], **active},
                 refresh=MOVED if outcome == "refreshed" else None)
    assert one.outcome == outcome
    assert (one.refreshes, one.known) == (([CALLED], [A]) if outcome == "refreshed" else ([], []))
    assert one.reasons == ([] if outcome == "refreshed" else [
        {"waits": "CI_RUN_MISSING", "pull_ref_stale": "PULL_REF_STALE"}.get(outcome, "CI_RUN_MISSING_STALLED")])


def test_the_time_without_a_run_is_of_one_head():
    for known in ({}, {"ci_missing": [C, 1]}):
        assert follow(MISSING, active={"started": False, **known}).active["ci_missing"] == [A, NOW]
    for read, active in ((MISSING, {}), ({**MISSING, "blocking_reason": "CI_RUN_QUEUED"}, {"started": False})):
        one = follow(read, active={"ci_missing": [A, 1], **active})
        assert one.outcome == "waits" and "ci_missing" not in one.active


NO_RUN = {"ci_state": "no_run", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_MISSING"}
OUTDATED = {**UNREVIEWED, "claim_error": "PR_CLAIM_OUTDATED_HEAD"}
BLOCKED = {**NO_RUN, "blocking_reason": "PR_EXAMPLE"}
UNKNOWN = {"mergeable": None}


@pytest.mark.parametrize(("read", "active", "age", "outcome", "reason"), [
    (UNKNOWN, {}, 3599, "waits", "PR_MERGEABILITY_UNKNOWN"), (UNKNOWN, {}, 3600, "mergeability_unknown", "PR_STALLED"),
    ({**PENDING, "blocking_reason": "PR_MERGEABILITY_UNKNOWN"}, {"progress": ["CI_RUN_QUEUED", NOW]}, 3600, "mergeability_unknown", "PR_STALLED"),
    ({"mergeable": False}, SETTLED, 0, "conflict", "PR_NOT_MERGEABLE"), ({"mergeable": False}, {}, 0, "waits", "PR_NOT_MERGEABLE"),
    ({"renovate_hold": ["x"]}, {}, 3599, "waits", "CANDIDATE_ERROR:TypeError"), ({"renovate_hold": ["x"]}, {}, 3600, "gate_blocked", "CANDIDATE_STALLED"),
    ({"renovate_hold": {}, "blocking_reason": STALE}, {}, 0, "waits", "CANDIDATE_ERROR:TypeError"),
    (OUTDATED, {}, 9000, "refreshed", None), (OUTDATED, {"refreshed": C}, 0, "refreshed", None),
    (OUTDATED, {"refreshed": A}, 0, "claim_unavailable", "PR_CLAIM_UNAVAILABLE"),
    # A review accepts the narrowed run, so an invalid claim leads to no mark for a full run.
    ({**OUTDATED, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "ci_review_accepted": True,
      "merge_candidate": False}, {"refreshed": A}, 0, "claim_unavailable", "PR_CLAIM_UNAVAILABLE"),
    # The mark of now started a run that is not there yet.
    (NO_RUN, {}, 1199, "waits", "CI_RUN_MISSING"), (NO_RUN, {}, 1200, "evidence_unavailable", "CI_RUN_MISSING"),
    # This wait does not count for stuck, and a new run state does not start its limit again.
    ({**NO_RUN, "blocking_reason": "CI_EXAMPLE"}, {"retained": ["CI_EXAMPLE", 9]}, 100, "waits", "CI_EXAMPLE"),
    (NO_RUN, {"progress": ["CI_RUN_QUEUED", NOW]}, 1200, "evidence_unavailable", "CI_RUN_MISSING"),
    ({**NO_RUN, "merge_candidate": False}, {}, 0, "evidence_unavailable", "CI_RUN_MISSING"),
    ({**BLOCKED, "blocking_reason": NARROW_ONLY, **UNREVIEWED}, {}, 0, "waits", "REVIEW_BUDGET_EXHAUSTED"),
    ({"blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": False}, {}, 9000, "marked", "PR_CANDIDATE_MARKED"),
    (BLOCKED, {"retained": ["PR_EXAMPLE", 8]}, 0, "waits", "PR_EXAMPLE"), (BLOCKED, {"retained": ["X", 9]}, 0, "waits", "PR_EXAMPLE"),
    ({**UNREVIEWED, "blocking_reason": NARROW_ONLY, "ci_state": "unavailable", "merge_candidate": False}, {}, 9000, "marked", "PR_CANDIDATE_MARKED"),
    ({**RED, "blocking_reason": NARROW_ONLY}, {}, 0, "ci_failed", NARROW_ONLY),
    ({"mergeable": False}, {"retained": ["PR_NOT_MERGEABLE", 9]}, 0, "waits", "PR_NOT_MERGEABLE"),
    (BLOCKED, {"retained": ["PR_EXAMPLE", 9]}, 0, "stuck", "PR_STUCK"),
])
def test_what_stops_one_before_a_write(read, active, age, outcome, reason):
    one = follow(read, active={"wait_since": NOW - age, **active}, refresh=MOVED if outcome == "refreshed" else None)
    assert (one.outcome, one.reasons) == (outcome, [reason] if reason else [])
    assert (one.refreshes, one.known) == (([CALLED], [A]) if outcome == "refreshed" else ([], []))
    assert one.outcome != "stuck" or one.park["code"] == one.results[0]["code"] == "PR_EXAMPLE"
    assert one.outcome != "claim_unavailable" or one.results[0]["claim_error"] == "PR_CLAIM_OUTDATED_HEAD"
    assert one.park is None or one.stored == one.row


@pytest.mark.parametrize(("read", "code"), [(UNKNOWN, "PR_MERGEABILITY_UNKNOWN"), (NO_RUN, "CI_RUN_MISSING"), (BLOCKED, "PR_EXAMPLE")])
def test_a_stop_code_of_the_adapter_parks_nothing(read, code):
    one = follow(read, active={"wait_since": 1, "retained": [code, 9]}, stops=[code])
    assert (one.outcome, one.reasons, one.active["retained"]) == ("stops", [code], [code, 9])
    assert one.stored == one.row


@pytest.mark.parametrize("read", [
    PENDING, MISSING, {**MISSING, "recorded_base_sha": C}, UNKNOWN, NO_RUN, BLOCKED, CONFLICT, {"mergeable": False}, {"renovate_hold": []},
    {**PENDING, "blocking_reason": "CI_RUN_QUEUED"}, {**PENDING, "blocking_reason": STALE}, {**NO_RUN, "blocking_reason": "CI_API_UNAVAILABLE"}, UNREAD])
def test_every_wait_that_no_review_or_write_ends_has_an_end(read):
    active, passes = {"wait_since": NOW, "started": False}, 0
    while active is not None:
        # Time goes on, so each stored time moves 300 seconds into the past.
        active = {key: value - 300 if key == "wait_since" else [*value[:-1], value[-1] - 300] if key in ("progress", "ci_missing", "unmergeable")
                  else value for key, value in active.items()}
        one = follow(read, active=active, refresh=UNREAD)
        active, passes = one.active, passes + 1
        assert passes <= 12, one.reasons
        assert not one.refreshes or read.get("recorded_base_sha") == C
    assert one.park is not None


OLD, GONE = {"blocking_reason": STALE}, {**MISSING, "recorded_base_sha": C}
WITHOUT = {"started": False, "ci_missing": [A, NOW - 600]}
#: Each refresh: an older base, a failed run of a Renovate branch on one, an outdated claim, and a missing run.
POINTS = [(OLD, {}), (FAILED | RED, {}), (OUTDATED, {}), (GONE, WITHOUT)]


@pytest.mark.parametrize(("read", "active"), POINTS)
@pytest.mark.parametrize(("answer", "proven"), [
    (MOVED, True), ({"ok": True}, False), ({"ok": True, "head_sha": None}, False), ({"ok": True, "head_sha": "x"}, False),
    ({"ok": True, "head_sha": C.upper()}, False), ({"ok": True, "head_sha": [C]}, False), ({"ok": 1, "head_sha": C}, False),
    ({"ok": False, "code": "PR_EXAMPLE", "head_sha": C}, False), ({"head_sha": C}, False), (UNREAD, False), (STOP, False), ([], False)])
def test_only_a_proven_head_gets_the_consent(read, active, answer, proven):
    one = follow(read, ref=BOT, active=active, row=consent(), refresh=answer)
    assert (one.row["consented"], one.refreshes, one.turn.refreshed) == (consent(C if proven else A)["consented"], [CALLED], True)
    assert proven or "refreshed_head" not in (one.active or {})
    if proven:
        assert (one.outcome, one.active["refreshed_head"], one.active["head"]) == ("refreshed", C, A)
        assert one.results == [{"pr": 1, "outcome": "refreshed", "head_sha": C}]
        plain = follow(OUTDATED if read == FAILED | RED else read, active=active, refresh=answer)
        assert "refreshed_head" not in plain.active and "consented" not in plain.row  # only Renovate has them


@pytest.mark.parametrize(("read", "active"), POINTS)
def test_a_turn_refreshes_once_and_the_next_turn_goes_on(read, active):
    one = follow(read, ref=BOT, active=active, refresh=MOVED, spent=True)
    assert (one.outcome, one.refreshes, "refreshed" in one.active) == ("waits", [], False)
    assert read is not GONE or one.reasons == ["CI_RUN_MISSING"]
    assert follow(read, ref=BOT, active=one.active, refresh=MOVED).refreshes == [CALLED]


def test_a_spent_refresh_keeps_no_other_missing_run():
    assert follow(MISSING, active=WITHOUT, spent=True).outcome == "ci_run_missing"
    assert follow(GONE, active={**WITHOUT, "refreshed": A}, spent=True).outcome == "ci_run_missing"
    assert follow(GONE, active={**WITHOUT, "wait_since": NOW - 1200}, spent=True).outcome == "ci_stalled"  # a limit all the same


@pytest.mark.parametrize("read", [OLD, FAILED | RED, OUTDATED, GONE])
@pytest.mark.parametrize(("change", "options"), [
    ({"queue_hold": True}, {}), ({"renovate_hold": MAJOR}, {}), (CHANGE, {}), (CONFLICT, {}), ({"adds_nothing": True}, {}),
    ({}, {"row": consent(B)}), ({"label_history": None}, {}), ({"pr_state": "draft"}, {}), ({}, {"row": {"batch": {"pr": 2}}}),
    ({}, {"refs": False})])
def test_a_stop_comes_before_each_refresh(read, change, options):
    assert follow({**read, **change}, ref=BOT, active=WITHOUT, **options).refreshes == []


@pytest.mark.parametrize(("read", "active", "park", "reason"), [
    (OUTDATED, {}, "claim_unavailable", "PR_CLAIM_UNAVAILABLE"), (GONE, WITHOUT, "ci_run_missing", "CI_RUN_MISSING_STALLED")])
@pytest.mark.parametrize(("answer", "code"), [
    ({"ok": False, "code": "PR_EXAMPLE"}, "PR_EXAMPLE"), ({"ok": False}, "CANDIDATE_ERROR:Unusable"), (UNREAD, "EXAMPLE"),
    (OSError(), "CANDIDATE_ERROR:OSError")])
def test_a_repair_that_is_refused_parks_with_both_reasons(read, active, park, reason, answer, code):
    one = follow(read, active=active, refresh=answer)
    assert (one.outcome, one.reasons, one.results[0]["refresh_refused"], one.known) == (park, [reason], code, [A])


@pytest.mark.parametrize(("read", "active"), [(OUTDATED, {}), (GONE, WITHOUT)])
def test_a_repair_and_the_stop_codes(read, active):
    one = follow(read, active=active, refresh=STOP)
    assert (one.outcome, one.reasons, one.stored["active"]["refreshed"]) == ("stops", ["INTERNAL_ERROR"], A)
    code = "PR_CLAIM_UNAVAILABLE" if read is OUTDATED else "CI_RUN_MISSING_STALLED"
    assert follow(read, active=active, refresh=MOVED, stops=[code]).refreshes == []


@pytest.mark.parametrize(("answer", "age", "outcome", "reason"), [
    ({"ok": False, "code": "PR_REFRESH_CONFLICT"}, 0, "conflict", "PR_REFRESH_CONFLICT"),
    ({"ok": False, "code": "PR_ALREADY_IN_BASE"}, 0, "already_in_base", "PR_ALREADY_IN_BASE"),
    ({"ok": False, "code": "PR_REFRESH_X"}, 3599, "waits", "PR_REFRESH_X"), ({"ok": False, "code": "PR_REFRESH_X"}, 3600, "gate_blocked", "PR_STALLED"),
    ({"ok": False}, 3600, "gate_blocked", "CANDIDATE_STALLED"), (UNREAD, 3599, "waits", "EXAMPLE"), (UNREAD, 3600, "gate_blocked", "CANDIDATE_STALLED"),
    (STOP, 3600, "stops", "INTERNAL_ERROR"), ({"ok": False, "code": "INTERNAL_ERROR"}, 3600, "stops", "INTERNAL_ERROR"),
    ({"ok": False, "code": "PR_EXAMPLE"}, 0, "stuck", "PR_STUCK")])
@pytest.mark.parametrize("read", [OLD, FAILED | RED])
def test_a_refused_refresh(read, answer, age, outcome, reason):
    one = follow(read, ref=BOT, active={"wait_since": NOW - age, "retained": ["PR_EXAMPLE", 9]}, refresh=answer)
    assert (one.outcome, one.reasons, one.refreshes) == (outcome, [reason], [CALLED])
    assert "rerun" not in follow(read, ref=BOT, refresh=answer, rerun=STARTED).calls


def test_a_refresh_ends_the_retained_count():
    assert "retained" not in follow(OLD, active={"retained": ["PR_EXAMPLE", 9]}, refresh=MOVED).active


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize("change", [{"head_sha": None}, {"base_sha": "x"}, {"base_sha": B[1:]}])
def test_a_refresh_needs_the_head_and_the_base_of_the_read(monkeypatch, change):
    monkeypatch.setitem(globals(), "validate", lambda *_: None)  # the state file refuses such a head too
    one = follow({**OLD, **change}, refresh=MOVED)
    assert (one.outcome, one.reasons, one.refreshes) == ("waits", ["CANDIDATE_ERROR:Unusable"], [])
    assert follow({**OLD, "head_sha": C, "base_sha": A}, refresh=MOVED).refreshes == [("refresh", 1, C, A)]  # not the record


def test_a_failed_head_of_the_own_refresh_parks():
    one = follow(FAILED | RED, ref=BOT, refresh=MOVED)
    assert follow({**FAILED, **RED, "head_sha": C}, ref=BOT, active=one.active, refresh=MOVED).outcome == "renovate_ci_failed"


def test_an_error_of_the_state_in_a_refresh_ends_the_pass():
    for read, active in POINTS:
        one = follow(read, ref=BOT, active=active, refresh=QueueStateError("AUTOMERGE_STATE_INVALID"))
        assert (one.raised is not None, one.park) == (True, None)


@pytest.mark.parametrize("read", [OLD, FAILED | RED, OUTDATED, GONE])
@pytest.mark.parametrize("answer", [{"ok": False, "code": "PR_EXAMPLE"}, {"ok": False, "code": "PR_REFRESH_X"}, UNREAD])
def test_every_refresh_without_an_effect_has_an_end(read, answer):
    active, passes = {**WITHOUT, "wait_since": NOW}, 0
    while active is not None:
        active = {**active, "wait_since": active["wait_since"] - 300}
        one = follow(read, ref=BOT, active=active, refresh=answer)
        active, passes = one.active, passes + 1
        assert passes <= 12, one.reasons
    assert one.park is not None


@pytest.mark.parametrize(("read", "park"), [(OUTDATED, "claim_unavailable"), (GONE, "ci_run_missing")])
def test_a_repair_that_leaves_the_head_is_not_done_again(read, park):
    one = follow(read, active=WITHOUT, refresh={"ok": True})
    again = follow(read, active=one.active, refresh=MOVED)
    assert (one.outcome, again.outcome, again.refreshes) == ("refreshed", park, [])


NOT_MARKED = {"merge_candidate": False}
#: Each change of the second read alone that stops a merge. The first read permits it.
SECOND = [
    ({"head_sha": C}, MAJOR, "RENOVATE_CONSENT_STALE"), ({"head_sha": None}, MAJOR, "RENOVATE_CONSENT_STALE"),
    ({"queue_hold": True}, "author_hold", "PR_QUEUE_HOLD"),
    *[({"renovate_hold": hold}, hold, "PR_RENOVATE_HOLD") for hold in (
        MAJOR, "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    *[({"renovate_hold": hold}, "waits", "CANDIDATE_ERROR:TypeError") for hold in (["x"], {})],
    *[({"review_state": state}, "waits", "PR_REVIEW_NOT_APPROVED") for state in (None, "changes_requested", "APPROVED", True)],
    ({**UNREVIEWED, "latest_delegated_review_state": "APPROVED"}, "waits", "PR_REVIEW_NOT_APPROVED"),
    ({**UNREVIEWED, "blocking_reason": "PR_EXAMPLE"}, "waits", "PR_EXAMPLE"),
    ({"ok": False, "code": "EXAMPLE"}, "waits", "EXAMPLE"), ({"ok": 1}, "waits", "CANDIDATE_ERROR:Unusable"),
    (UNREAD, "waits", "EXAMPLE"), (OSError(), "waits", "CANDIDATE_ERROR:OSError"), (STOP, "stops", "INTERNAL_ERROR"),
    ({"ok": False, "code": "INTERNAL_ERROR"}, "stops", "INTERNAL_ERROR"),
    (NOT_MARKED, "marked", "PR_CANDIDATE_MARKED"), ({**NOT_MARKED, "mergeable": False}, "waits", "PR_CI_NOT_GREEN"),
    ({**NOT_MARKED, **CHANGE}, "renovate_changes_requested", "PR_REVIEW_CHANGES_REQUESTED"),
]


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize(("second", "outcome", "reason"), SECOND)
def test_the_second_read_alone_stops_a_merge(second, outcome, reason):
    assert follow({}, {}, ref=BOT, row=consent(), merge=MERGED).merges == [MERGE]
    one = follow({}, second, ref=BOT, row=consent(), merge=MERGED)
    assert (one.outcome, one.reasons, one.merges) == (outcome, [reason], [])
    assert one.calls.count((1, True)) == (outcome == "marked") and (one.active is None) == (one.park is not None)
    assert ("consented" in one.row) == (reason != "PR_RENOVATE_HOLD" or outcome not in (MAJOR, "renovate_premerge"))
    if reason == "RENOVATE_CONSENT_STALE":
        assert one.results[0]["code"] == "RENOVATE_MAJOR" and one.stored == one.row
    # An unread second answer has the limits of any other wait.
    if second is not UNREAD and outcome == "waits" and reason.startswith("CANDIDATE_ERROR"):
        assert follow({}, second, merge=MERGED, active={"wait_since": NOW - 3600}).reasons == ["CANDIDATE_STALLED"]


@pytest.mark.usefixtures("unchecked_reads")
def test_a_moved_head_without_a_consent_merges_as_the_second_read_shows_it():
    one = follow({}, {"head_sha": C, "base_sha": A}, merge=MERGED)
    assert (one.outcome, one.merges) == ("merged", [("merge", 1, C, A)])
    broken = follow({}, {"head_sha": None}, merge=MERGED)
    assert (broken.outcome, broken.reasons, broken.merges) == ("waits", ["CANDIDATE_ERROR:Unusable"], [])


@pytest.mark.parametrize("steps", [(active_row,), (elect_row, active_row)])
def test_a_merge_leaves_nothing_of_the_pull_request(steps):
    read = {"approval_basis": "clean_refresh", "reviewed_head_sha": C, "reviewed_base_sha": None}
    row = {"consented": {**consent()["consented"], "2": [B, MAJOR]}, "serial_due": 1}
    if elect_row in steps:
        row["parked"] = {"2": {"reason": "author_hold", "head": A, "run": [None, None], "review": [None, None]}}
    one = follow(read, ref=BOT, row=row, steps=steps, merge=MERGED)
    assert one.results == [{"pr": 1, "outcome": "merged", "approval_basis": "clean_refresh", "reviewed_head_sha": C}]
    assert (one.active, one.park, one.numbers, one.turn.queued) == (None, None, [2], [2])
    assert one.row["consented"] == {"2": [B, MAJOR]} and "serial_due" not in one.row and one.stored == one.row
    assert "consented" not in follow({}, ref=BOT, row=consent(), merge=MERGED).row
    assert follow({}, row={"serial_due": 2}, merge=MERGED).row["serial_due"] == 2


@pytest.mark.parametrize("hold", [MAJOR, "renovate_labels_unknown"])
def test_a_hold_of_the_second_read_gives_the_slots_of_the_election_back(hold):
    one = follow({}, {"renovate_hold": hold}, steps=(elect_row, active_row), labels={"1": [], "2": ["queue/low"]}, merge=MERGED)
    assert (one.outcome, one.merges, one.row["agent_streak"], one.row["normal_streak"]) == (hold, [], 2, 2)
    assert one.stored == one.row


def refused(code, **more):
    return {"ok": False, "code": code, **more}


@pytest.mark.parametrize(("answer", "age", "outcome", "reason"), [
    *[(answer, 3599, "waits", "CANDIDATE_ERROR:Unusable") for answer in ({"ok": 1}, {"ok": "true"}, {}, [], {"ok": False}, {"code": "MERGED"})],
    ({"ok": 1}, 3600, "gate_blocked", "CANDIDATE_STALLED"),
    (OSError(), 3599, "waits", "CANDIDATE_ERROR:OSError"), (OSError(), 3600, "gate_blocked", "CANDIDATE_STALLED"),
    (UNREAD, 3599, "waits", "EXAMPLE"), (UNREAD, 3600, "gate_blocked", "CANDIDATE_STALLED"), (STOP, 3600, "stops", "INTERNAL_ERROR"),
    (refused("INTERNAL_ERROR"), 3600, "stops", "INTERNAL_ERROR"), (refused("PR_X"), 3599, "waits", "PR_X"), (refused("PR_X"), 3600, "gate_blocked", "PR_STALLED"),
    (refused("PR_MERGEABILITY_UNKNOWN"), 3600, "gate_blocked", "PR_STALLED"), (refused("PR_EXAMPLE"), 0, "stuck", "PR_STUCK"),
    (refused("PR_QUEUE_HOLD"), 0, "author_hold", "PR_QUEUE_HOLD"), (refused("PR_RENOVATE_HOLD", hold_reason=MAJOR), 0, MAJOR, "PR_RENOVATE_HOLD"),
    *[(refused("PR_RENOVATE_HOLD", hold_reason=hold), 0, "renovate_labels_unknown", "PR_RENOVATE_HOLD") for hold in (["x"], "x", None)],
    (refused("RENOVATE_CONSENT_STALE"), 0, "waits", "RENOVATE_CONSENT_STALE"),
])
def test_only_a_proven_merge_is_a_success_and_no_answer_gives_a_second_call(answer, age, outcome, reason):
    one = follow({}, active={"wait_since": NOW - age, "retained": ["PR_EXAMPLE", 9]}, row={"serial_due": 1}, merge=answer)
    assert (one.outcome, one.reasons, one.merges) == (outcome, [reason], [MERGE])
    assert (one.active is None) == (one.park is not None) and one.row["serial_due"] == 1
    assert one.results[0].get("hold_reason") == (MAJOR if outcome == MAJOR else None)


def test_the_retained_count_is_of_passes_in_a_row():
    one = follow({}, active={"retained": ["PR_X", 8]}, merge=refused("PR_X"))
    assert one.active["retained"] == ["PR_X", 9] and follow({}, active=one.active, merge=refused("PR_X")).outcome == "stuck"
    assert follow({}, active=one.active, merge=refused("PR_Y")).active["retained"] == ["PR_Y", 1]
    assert "retained" not in follow(NOT_MARKED, active=one.active).active
    assert follow(NOT_MARKED, active=one.active, marked=refused("PR_X")).outcome == "stuck"  # a refused mark counts too


def test_an_outdated_claim_in_the_answer_of_a_merge_gets_the_repair():
    answer = OperationRefused("PR_CLAIM_UNAVAILABLE", claim_error="PR_CLAIM_OUTDATED_HEAD")
    one = follow({}, active={"wait_since": 1}, merge=answer, refresh=MOVED)
    assert (one.outcome, one.merges, one.refreshes) == ("refreshed", [MERGE], [CALLED])


@pytest.mark.parametrize(("answer", "outcome"), [(MOVED, "refreshed"), (UNREAD, "claim_unavailable")])
def test_a_repair_after_a_merge_uses_the_head_of_the_first_read(answer, outcome):
    outdated = OperationRefused("PR_CLAIM_UNAVAILABLE", claim_error="PR_CLAIM_OUTDATED_HEAD")
    first, second = {"merge_candidate": False, "ci_accepted_profile": "checks/c1"}, {"head_sha": C, "base_sha": A, "merge_candidate": True}
    one = follow(first, second, merge=outdated, refresh=answer)
    assert (one.outcome, one.merges, one.refreshes) == (outcome, [("merge", 1, C, A)], [CALLED])
    # Its park has the first head too, and does not clear the mark that only the second read shows.
    assert (one.park or one.active)["head"] == A and (1, False) not in one.calls


@pytest.mark.parametrize("reads", [[NOT_MARKED, {}], [{}, NOT_MARKED, {}]], ids=["first-read", "second-read"])
@pytest.mark.parametrize(("answer", "reason", "new"), [
    (NEW_MARK, "PR_CANDIDATE_MARKED", True),
    *[({"ok": True, **more}, "PR_CANDIDATE_MARKED", False) for more in ({"changed": False}, {}, {"changed": 1})],
    (refused("PR_X", changed=True), "PR_X", False), (UNREAD, "EXAMPLE", False), (OSError(), "CANDIDATE_ERROR:OSError", False),
    ({"ok": 1, "changed": True}, "CANDIDATE_ERROR:Unusable", False), (STOP, "INTERNAL_ERROR", False)])
def test_no_turn_that_asks_for_a_mark_merges(reads, answer, reason, new):
    one = follow(*reads, row={"serial_due": 1}, marked=answer, merge=MERGED)
    assert (one.reasons, one.merges, one.calls) == ([reason], [], ["inspect"] * (len(reads) - 1) + [(1, True)])
    assert (one.active["wait_since"], one.active["started"]) == ((NOW, False) if new else (NOW - 10, True))
    assert ("serial_due" in one.row) != new and (one.outcome == "stops") == (answer is STOP)


def test_a_mark_on_unknown_evidence_says_so():
    read = {**NOT_MARKED, "ci_evidence_answer": "unknown", "ci_evidence_reason": "example"}
    assert follow(read).results[0]["detail"] == "ci_evidence_unknown:example"


NEW_HEAD, NO_RUN_YET = {**NOT_MARKED, "head_sha": C}, {**NOT_MARKED, "head_sha": C, "ci_reason": "CI_RUN_MISSING"}


@pytest.mark.parametrize(("reads", "marks", "sleeps"), [
    ([NEW_HEAD], 1, 0), ([NO_RUN_YET, NO_RUN_YET, NEW_HEAD], 1, 2), ([NO_RUN_YET] * 5 + [NEW_HEAD], 1, 5), ([NO_RUN_YET] * 6 + [NEW_HEAD], 0, 5),
    ([{**NEW_HEAD, **UNREVIEWED}], 0, 0), ([{**NEW_HEAD, **UNREVIEWED, "latest_delegated_review_state": "APPROVED"}], 1, 0),
    ([{**NO_RUN_YET, "merge_candidate": True}], 0, 0), ([{**NEW_HEAD, "merge_candidate": True}], 0, 0), ([{**NEW_HEAD, "ci_state": "unavailable"}], 0, 0), ([UNREAD], 0, 0),
    ([NO_RUN_YET, UNREAD, NEW_HEAD], 0, 1)])
def test_the_head_of_a_refresh_is_marked_when_its_run_is_there(reads, marks, sleeps):
    one = follow(OLD, *reads, refresh=MOVED, merge=MERGED, row={"serial_due": 1})
    assert one.results == [{"pr": 1, "outcome": "refreshed", "head_sha": C}]
    assert (one.calls.count((1, True)), one.sleeps, one.merges) == (marks, [2.0] * sleeps, [])
    assert (one.active["wait_since"] == NOW, "serial_due" in one.row) == (marks == 1, marks == 0)


def test_ordinary_refresh_persists_consent_and_refreshed_head_immediately():
    for second, marked, expected_saves in ((NEW_HEAD, OSError("mark boom"), 2), (OSError("inspect boom"), NEW_MARK, 2)):
        one = follow(OLD, second, ref=BOT, row=consent(), refresh=MOVED, marked=marked)
        assert one.saved == expected_saves
        assert one.stored["consented"] == consent(C)["consented"]
        assert one.stored["active"]["refreshed_head"] == C
    # Also verify non-Renovate, unconsented ordinary refresh does not perform an extra save.
    plain = follow(OLD, NEW_HEAD, refresh=MOVED, marked=OSError("mark boom"))
    assert plain.saved == 1
    assert "refreshed_head" not in plain.stored["active"] and "consented" not in plain.stored


def test_ordinary_refresh_saves_before_post_refresh_inspect():
    calls, saved, seen_at_inspect = [], [], []
    reads = [{**READY, **OLD}, {**READY, **NEW_HEAD}]

    def inspect(_, pr):
        assert pr == 1
        calls.append("inspect")
        seen_at_inspect.append(deepcopy(saved[-1]) if saved else None)
        return reads.pop(0)

    def refresh(_, pr, head, base):
        calls.append(("refresh", pr, head, base))
        return MOVED

    def mark(_, pr, candidate):
        calls.append((pr, candidate))
        raise OSError("crash during mark")

    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: pytest.fail("not expected")),
        "inspect": inspect,
        "refresh": refresh,
        "mark_candidate": mark,
    })
    facts = listing_facts({"head_refs": {"1": BOT, "2": "task/x"}}, [1, 2], QueueRules("owner"))
    row = {"active": {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": NOW - 10, "started": True},
           "parked": {}, "agent_streak": 2, "normal_streak": 2, **consent()}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: NOW, TurnRules(EvidenceRules(True)), queued=[1, 2])
    active_row(turn, row, facts, [1, 2], open_prs={1, 2}, save=lambda: saved.append(deepcopy(row)))
    assert calls == ["inspect", CALLED, "inspect", (1, True)]
    assert len(saved) == 2
    assert seen_at_inspect[1]["consented"] == consent(C)["consented"]
    assert seen_at_inspect[1]["active"]["refreshed_head"] == C


@pytest.mark.parametrize(("answer", "reasons"), [(refused("PR_X"), []), (OSError(), []), (STOP, ["INTERNAL_ERROR"])])
def test_a_refused_mark_keeps_the_result_of_the_refresh(answer, reasons):
    one = follow(OLD, NEW_HEAD, ref=BOT, row=consent(), refresh=MOVED, marked=answer, merge=MERGED)
    assert (one.reasons, one.merges, one.results[0]["outcome"], one.outcome == "stops") == (reasons, [], "refreshed", bool(reasons))
    assert one.row["consented"] == consent(C)["consented"] and one.active["wait_since"] == NOW - 10


@pytest.mark.parametrize(("code", "answer"), STOPPED)
def test_a_stop_code_of_the_read_after_a_refresh_ends_the_turn(code, answer):
    one = follow(OLD, answer, ref=BOT, row=consent(), refresh=MOVED, stops=[AUTHORITY])
    assert (one.outcome, one.calls) == ("stops", ["inspect", CALLED, "inspect"])
    assert one.results == [{"pr": 1, "outcome": "refreshed", "head_sha": C, "reason": code, "authority_integrity_failed": True}]
    assert (one.active["refreshed_head"], one.park) == (C, None)
    assert one.row["consented"] == consent(C)["consented"] and one.stored == one.row


@pytest.mark.parametrize(("read", "active", "answer"), [(FAILED | RED, {}, MOVED), (OUTDATED, {}, MOVED), (OLD, {}, UNREAD)])
def test_no_other_refresh_has_a_mark_after_it(read, active, answer):
    one = follow(read, NEW_HEAD, ref=BOT, active=active, refresh=answer)
    assert (one.calls, one.sleeps) == (["inspect", CALLED], [])


def test_an_error_of_the_state_in_a_mark_or_a_merge_ends_the_pass():
    broken = QueueStateError("AUTOMERGE_STATE_INVALID")
    for reads, options in (([{}], {"merge": broken}), ([NOT_MARKED], {"marked": broken}), ([OLD, NEW_HEAD], {"marked": broken, "refresh": MOVED})):
        one = follow(*reads, **options)
        assert one.raised is broken and one.active["pr"] == 1


def test_damaged_renovate_hold_preserves_review_stop_and_stale_no_rerun():
    stopped = follow(
        {**UNREVIEWED, "renovate_hold": []},
        attempt={"ok": False, "code": "REVIEW_SUPERVISOR_UNAVAILABLE"},
        stops=["REVIEW_SUPERVISOR_UNAVAILABLE"],
    )
    assert stopped.outcome == "stops" and stopped.reasons == ["REVIEW_SUPERVISOR_UNAVAILABLE"]
    assert stopped.calls == ["inspect", "review"]
    stale = follow({**RED, "blocking_reason": STALE, "renovate_hold": []}, ref=BOT, rerun=STARTED)
    assert stale.outcome == "waits" and stale.reasons == ["CANDIDATE_ERROR:TypeError"]
    assert stale.calls == ["inspect"]
