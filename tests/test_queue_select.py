"""The election: what can never win it, the order, the slots, and staging pull requests."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.queue_active import active_row
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_select import elect_row, select_candidate
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

A, B = "a" * 40, "b" * 40
#: An answer that wins every election at once.
READY = {"ok": True, "head_sha": A, "base_sha": B, "pr_state": "open", "review_state": "approved",
         "ci_state": "green", "ci_run_conclusion": "success", "ci_run_id": 7, "ci_run_attempt": 1}
NEW = {"review_state": None}
CHANGE = {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}
COMMENTS = {**CHANGE, "agent_comments_pending": True, "agent_comment_review_base": B}
OPERATOR = {"ok": True, "recovery_action": "operator", "review_error": "TIMEOUT"}
PARK = {"reason": "changes_requested", "head": A, "base": B, "run": [7, 1], "review": [None, "none"], "claim_sha": None, "since": 1}
STAGING = "mq/main/staging-1"


def run(reads, refs=None, row=None, labels=None, attempt=None, steps=(prepare_row, elect_row), drafts=()):
    """Run the steps. ``reads`` has the changes to ``READY`` by number, or an error of the read."""
    calls, saved, marks = [], [], []

    def inspect(_, pr):
        calls.append(pr)
        if isinstance(reads[pr], Exception):
            raise reads[pr]
        return {**READY, **reads[pr]}

    def review_attempt(_, pr, inspected):
        assert inspected == {**READY, **reads[pr]}
        if isinstance(attempt, Exception):
            raise attempt
        return attempt

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect, gate.review_attempt = inspect, attempt and review_attempt
    gate.mark_candidate = lambda _, pr, candidate: marks.append((pr, candidate)) or {"ok": True}
    listed = {"head_refs": {str(n): "task/x" for n in reads} | (refs or {})} if refs != {} else {}
    listed["drafts"] = list(drafts)
    if labels:
        listed["labels"] = {str(n): labels.get(n, []) for n in reads}
        listed["queue_label_events"] = {str(n): {"queue/high": {"actor": "owner", "added": True}} for n in reads}
    facts = listing_facts(listed, sorted(reads), QueueRules("owner"))
    row = {"active": None, "parked": {}, **(row or {})}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 9, TurnRules(EvidenceRules(True)))
    numbers = sorted(reads, key=lambda n: (facts.priorities[n], n in facts.renovate))  # as a pass gives them
    stopped = any(step(turn, row, facts, numbers, open_prs=set(reads), save=lambda: saved.append(1)) for step in steps)
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    return SimpleNamespace(row=row, turn=turn, numbers=numbers, calls=calls, marks=marks, stopped=stopped, saved=len(saved),
                           pr=(row["active"] or {}).get("pr"), reasons=[r["reason"] for r in turn.summary["results"]])


@pytest.mark.parametrize(("read", "refs", "attempt", "park", "left", "reasons"), [
    ({"queue_hold": True}, None, None, "author_hold", True, ["PR_QUEUE_HOLD"]),
    ({"renovate_hold": "renovate_major"}, {"1": "renovate/x"}, None, "renovate_major", True, ["PR_RENOVATE_HOLD"]),
    ({"queue_hold": True, "renovate_hold": "renovate_major"}, {"1": "renovate/x"}, None, "author_hold", True, ["PR_QUEUE_HOLD"]),
    (CHANGE, None, None, "changes_requested", False, ["PR_REVIEW_CHANGES_REQUESTED"]),
    (COMMENTS, {"1": "renovate/x"}, OPERATOR, "renovate_changes_requested", False, ["PR_REVIEW_CHANGES_REQUESTED"]),
    (COMMENTS, None, OPERATOR, "review_execution_failed", False, ["REVIEW_EXECUTION_FAILED"]),
    (COMMENTS, None, {"ok": True, "recovery_action": "wait"}, None, True, []),
    (COMMENTS, None, {"ok": False, "code": "EXAMPLE", "recovery_action": "operator"}, None, True, []),
    (COMMENTS, None, OSError(), None, True, []),
    (COMMENTS, None, None, None, True, []),
    ({}, {"1": STAGING}, None, None, False, []),
    ({}, {}, None, None, True, []),
    *[({"pr_state": state}, None, None, None, False, []) for state in ("draft", "closed", "merged")],
    (OperationRefused("EXAMPLE"), None, None, None, False, ["EXAMPLE"]),
], ids=["hold", "renovate-hold", "both-holds", "change", "renovate-change", "review-failed", "comments", "receipt-refused", "receipt-raised",
        "no-receipts", "staging", "no-branches", "draft", "closed", "merged", "unread"])
def test_what_never_wins(read, refs, attempt, park, left, reasons):
    one = run({1: read}, refs, {"consented": {"1": [A, "renovate_major"]}} if park == "renovate_major" else None, attempt=attempt)
    assert one.pr is None and one.turn.election is None and "elected" not in one.turn.summary
    assert one.row["parked"].get("1", {}).get("reason") == park and (one.numbers == [1]) == left
    assert one.reasons == reasons and "consented" not in one.row and not one.stopped


@pytest.mark.parametrize("read", [{"queue_hold": True}, CHANGE], ids=["hold", "change"])
def test_the_mark_of_a_new_park_is_cleared_at_once(read):
    one = run({1: {**read, "merge_candidate": True}})
    assert one.marks == [(1, False)] and "clear_candidates" not in one.row


def test_only_a_label_hold_withdraws_the_consent():
    consented = {"1": [A, "renovate_major"]}
    one = run({1: {"renovate_hold": "renovate_consent_missing"}}, {"1": "renovate/x"}, {"consented": dict(consented)})
    assert one.row["parked"]["1"]["reason"] == "renovate_consent_missing" and one.row["consented"] == consented


def test_damaged_queue_state_ends_the_pass_also_from_the_receipt():
    with pytest.raises(QueueStateError):
        run({1: COMMENTS}, attempt=QueueStateError("AUTOMERGE_STATE_FULL"))


@pytest.mark.parametrize(("attempt", "park", "reasons", "stopped", "warn"), [
    ({"ok": True, "recovery_action": "operator", "review_error": "TIMEOUT", "private_flag": True},
     "review_execution_failed", ["REVIEW_EXECUTION_FAILED"], False, False),
    ({"ok": False, "code": "REVIEW_SUPERVISOR_UNAVAILABLE", "review_error": "DOWN", "private_flag": True},
     None, ["REVIEW_SUPERVISOR_UNAVAILABLE"], True, False),
    ({"ok": False, "code": "REVIEW_RESULT_INVALID"}, None, [], False, True),
    ({"ok": False, "code": "REVIEW_INCOMPLETE", "recovery_action": "operator"}, None, [], False, True),
    ({"ok": False, "code": "OPERATION_NOT_OFFERED"}, None, [], False, False),
    ({"ok": 1}, None, [], False, True),
], ids=["operator", "stop", "refused-invalid", "refused-incomplete", "unoffered", "non-bool-ok"])
def test_review_attempt_classification_in_selection(attempt, park, reasons, stopped, warn, caplog):
    caplog.set_level(logging.WARNING)
    one = run({1: COMMENTS}, attempt=attempt)
    assert one.stopped is stopped and one.turn.summary["authority_integrity_failed"] is stopped
    assert one.row["parked"].get("1", {}).get("reason") == park and one.reasons == reasons
    assert (one.numbers == [1]) is (park is None)
    assert ("review attempt not read" in caplog.text) is warn
    for result in one.turn.summary["results"]:
        assert "private_flag" not in result


@pytest.mark.parametrize(("attempt", "park", "reasons", "stopped"), [
    ({"ok": True, "recovery_action": "operator", "review_error": "TIMEOUT", "private_flag": True},
     "review_execution_failed", ["REVIEW_EXECUTION_FAILED"], False),
    ({"ok": False, "code": "REVIEW_SUPERVISOR_UNAVAILABLE", "review_error": "DOWN", "private_flag": True},
     None, ["REVIEW_SUPERVISOR_UNAVAILABLE"], True),
    ({"ok": False, "code": "REVIEW_RESULT_INVALID"}, None, [], False),
    ({"ok": False, "code": "REVIEW_INCOMPLETE", "recovery_action": "operator"}, None, [], False),
], ids=["operator", "stop", "refused-invalid", "refused-incomplete"])
def test_review_attempt_classification_in_active_row(attempt, park, reasons, stopped):
    active = {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": 1, "started": True}
    one = run({1: NEW}, row={"active": active}, attempt=attempt, steps=(prepare_row, active_row))
    assert one.stopped is stopped and one.turn.summary["authority_integrity_failed"] is stopped
    assert one.row["parked"].get("1", {}).get("reason") == park and one.reasons == reasons
    assert ((one.row["active"] or {}).get("pr") == 1) is (park is None)
    for result in one.turn.summary["results"]:
        assert "private_flag" not in result


@pytest.mark.parametrize(("park", "read", "pr", "calls"), [
    (PARK, {}, None, [1]), (PARK, {"head_sha": B}, 1, [1]),
    (PARK, {"head_sha": B, "queue_hold": True}, None, [1]),
    ({**PARK, "reason": "hold_labels_unknown"}, {"head_sha": B}, None, []),
], ids=["unchanged", "changed", "changed-and-held", "hold"])
def test_a_parked_one(park, read, pr, calls):
    one = run({1: read}, row={"parked": {"1": park}}, steps=[elect_row])
    assert (one.pr, one.calls, one.row["parked"]) == (pr, calls, {} if pr else {"1": park})


@pytest.mark.parametrize(("ended", "hold", "park", "consented"), [
    ("stuck", {"queue_hold": True}, "author_hold", True),
    ("gate_blocked", {"renovate_hold": "renovate_major"}, "renovate_major", False),
])
def test_a_hold_replaces_an_ended_park_before_the_election(ended, hold, park, consented):
    row = {"parked": {"1": {**PARK, "reason": ended}}, "consented": {"1": [A, "renovate_major"]}, "agent_streak": 2}
    one = run({1: {"head_sha": B, **hold}}, row=row, steps=[elect_row])
    assert (one.pr, one.row["parked"]["1"]["reason"], one.row["agent_streak"]) == (None, park, 2)
    assert ("1" in one.row.get("consented", {})) is consented


@pytest.mark.parametrize(("state", "drafts"), [("draft", ()), ("draft", (1,)), ("closed", ()), ("merged", ())])
def test_a_parked_one_that_left_loses_its_park_and_place(state, drafts):
    one = run({1: {"head_sha": B, "pr_state": state}}, row={"parked": {"1": PARK}}, drafts=drafts)
    assert (one.pr, one.calls, one.row["parked"], one.turn.queued) == (None, [1], {}, [])


@pytest.mark.parametrize("reason", ["changes_requested", "stuck"])
def test_a_draft_does_not_end_a_park_that_did_not_change(reason):
    park = {**PARK, "reason": reason}
    one = run({1: {**NEW, "pr_state": "draft"}}, row={"parked": {"1": park}})
    assert (one.pr, one.calls, one.row["parked"], one.turn.queued) == (None, [1], {"1": park}, [1])


def test_a_draft_of_the_listing_leaves_the_queue_with_no_read():
    one = run({1: DRAFT, 2: {}}, drafts=[1])
    assert (one.calls, one.turn.queued, one.numbers) == ([2], [2], [2])


def test_an_active_draft_of_the_listing_is_read_and_loses_its_turn_and_mark():
    def keep(*args, **options):
        select_candidate(*args, **options, kept_pr=1)

    active = {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": 1, "started": True}
    one = run({1: {"pr_state": "draft", "merge_candidate": True}}, row={"active": active}, drafts=[1],
              steps=(prepare_row, keep))
    assert (one.calls, one.pr, one.marks, one.turn.queued) == ([1], None, [(1, False)], [])


def test_an_active_draft_behind_the_renovate_cap_is_read():
    def keep(*args, **options):
        select_candidate(*args, **options, kept_pr=7)

    active = {"pr": 7, "head": A, "base": B, "run": [7, 1], "wait_since": 1, "started": True}
    one = run({**dict.fromkeys(range(1, 6), NEW), 6: {}, 7: {"pr_state": "draft", "merge_candidate": True}},
              BOTS | {"7": "task/x"}, row={"active": active, "agent_streak": 3}, drafts=[7], steps=(prepare_row, keep))
    assert (7 in one.calls, one.marks, 7 in one.turn.queued) == (True, [(7, False)], False)


def test_a_stop_code_ends_the_scan_with_no_election():
    one = run({1: NEW, 2: OperationRefused("INTERNAL_ERROR"), 3: {}}, steps=[elect_row])
    assert (one.stopped, one.pr, one.calls, one.saved) == (True, None, [1, 2], 0)


BOTS = {str(n): "renovate/x" for n in range(1, 8)}
CLOSED, HIGH = {"pr_state": "closed"}, ["queue/high"]
DRAFT, UNREAD = {"pr_state": "draft"}, OperationRefused("EXAMPLE")


@pytest.mark.parametrize(("reads", "options", "pr", "calls"), [
    ({1: {}, 2: NEW}, {"labels": {2: ["queue/high"]}}, 2, [2]),
    ({1: NEW, 2: {"ci_state": "pending"}, 3: {}, 4: {}}, {}, 3, [1, 2, 3]),
    ({1: NEW, 2: {**NEW, "refresh_first": 1}, 3: {**NEW, "refresh_first": True}}, {}, 3, [1, 2, 3]),
    ({1: {}, 2: {}}, {"refs": {"1": "renovate/x"}}, 2, [2]),
    ({1: {}, 2: {}}, {"refs": {"1": "renovate/x"}, "row": {"agent_streak": 3}}, 1, [1]),
    ({**dict.fromkeys(range(1, 8), NEW), 8: {}, 9: {}},
     {"refs": BOTS, "row": {"agent_streak": 3}}, 8, [1, 2, 3, 4, 5, 8, 9]),
    ({**dict.fromkeys(range(1, 11), NEW), 11: {}}, {}, 1, list(range(1, 11))),
    ({1: {}, 2: {}}, {"labels": {2: ["queue/low"]}, "row": {"normal_streak": 5}}, 2, [2]),
    ({**dict.fromkeys(range(1, 6), CLOSED), 6: {}, 7: {}},
     {"refs": BOTS | {"7": "task/x"}, "labels": dict.fromkeys(range(1, 6), HIGH),
      "row": {"agent_streak": 3}}, 6, [1, 2, 3, 4, 5, 6]),
    ({**dict.fromkeys(range(1, 11), DRAFT), 11: {}}, {"drafts": range(1, 11)}, 11, [11]),
    ({**dict.fromkeys(range(1, 6), NEW), 6: {}, 7: DRAFT},
     {"refs": BOTS | {"7": "task/x"}, "row": {"agent_streak": 3}, "drafts": [7]}, 6, [1, 2, 3, 4, 5, 6]),
    ({**dict.fromkeys(range(1, 11), UNREAD), 11: {}}, {}, 11, list(range(1, 12))),
    ({**dict.fromkeys(range(1, 6), UNREAD), 6: {}, 7: NEW},
     {"refs": BOTS | {"7": "task/x"}, "row": {"agent_streak": 3}}, 6, [1, 2, 3, 4, 5, 6]),
    ({**dict.fromkeys(range(1, 20), UNREAD), 20: {}}, {}, 20, list(range(1, 21))),
    ({**dict.fromkeys(range(1, 21), UNREAD), 21: {}}, {}, None, list(range(1, 21))),
    ({n: {} for n in range(1, 32)}, {"row": {"parked": {str(n): PARK for n in range(1, 31)}}},
     31, list(range(1, 32))),
], ids=["high-first", "ready-first", "refresh-first", "renovate-last", "renovate-slot", "renovate-cap", "read-limit",
        "low-slot", "cap-per-priority", "drafts-not-read", "draft-not-waiting-for-cap", "failed-not-counted",
        "failed-not-in-cap", "below-read-bound", "read-bound", "parked-not-in-bound"])
def test_the_order(reads, options, pr, calls):
    one = run(reads, **options)
    assert (one.pr, one.calls, one.saved) == (pr, calls, 2)


@pytest.mark.parametrize(("refs", "read", "low", "streaks", "slots"), [
    (None, {}, 2, (3, 3), (True, True)), (None, {}, None, (3, 2), (True, False)),
    (None, {}, 1, (3, 0), (True, False)), ({"1": "renovate/x"}, {}, None, (0, 2), (False, False)),
    ({"1": "renovate/x"}, {"ci_state": "red", "ci_run_conclusion": "failure"}, None, (2, 2), (False, False)),
], ids=["low-waits", "no-low", "low-wins", "renovate", "renovate-failed"])
def test_the_active_record_and_the_slots(refs, read, low, streaks, slots):
    reads = {1: read, 2: {"pr_state": "open"}} if low == 2 else {1: read}
    one = run(reads, refs, {"agent_streak": 2, "normal_streak": 2}, {low: ["queue/low"]})
    assert (one.row["agent_streak"], one.row["normal_streak"]) == streaks
    assert (one.turn.election.agent_slot, one.turn.election.normal_slot) == slots
    assert one.turn.election.inspected == {**READY, **read}
    assert one.row["active"] == {"pr": 1, "head": A, "base": B, "run": [7, 1], "wait_since": 9, "started": True}


@pytest.mark.parametrize(("labels", "parked"), [
    (["queue/low", "gate/hold"], {}), (["queue/low"], {"2": {**PARK, "reason": "hold_labels_unknown"}}),
], ids=["held", "parked"])
def test_a_low_one_that_cannot_flow_does_not_wait(labels, parked):
    one = run({1: {}, 2: {}}, row={"normal_streak": 2, "parked": parked}, labels={2: labels}, steps=[elect_row])
    assert (one.pr, one.row["normal_streak"], one.turn.election.normal_slot) == (1, 2, False)


@pytest.mark.parametrize(("blocking", "started"), [("CI_RUN_IN_PROGRESS", True), (None, False)])
def test_a_run_in_progress_has_started(blocking, started):
    one = run({1: {"ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": blocking}})
    assert one.row["active"]["started"] is started


BATCH = {"pr": 1, "branch": STAGING, "base": B, "head": A, "tree": A, "run": [None, None], "wait_since": 1, "rerun_used": False,
         "members": [{"pr": 3, "head": A, "base": B, "claim": "c" * 64, "review": "none"}]}


@pytest.mark.parametrize(("refs", "batch", "active", "pr", "queued"), [
    ({"1": STAGING}, None, 1, 2, [2]), ({"1": STAGING}, BATCH, 1, None, [2]), ({"1": STAGING}, BATCH, 2, 2, [2]),
    (None, None, 2, 2, [1, 2]), ({}, None, 1, 1, [1, 2]), ({}, None, None, None, [1, 2]), ({"9": None}, None, None, None, [1, 2]),
], ids=["staging", "batch", "batch-other", "active", "unread", "unread-none", "damaged"])
def test_a_staging_one_leaves_the_turn_before_the_row_changes(refs, batch, active, pr, queued):
    record = active and {"pr": active, "head": A, "base": B, "run": [7, 1], "wait_since": 1}
    one = run({1: {}, 2: {}}, refs, {"active": record, "batch": batch, "parked": {"1": PARK} if active is None else {}})
    assert (one.pr, one.turn.queued, one.calls) == (pr, queued, [2] if active == 1 and pr == 2 else [])
