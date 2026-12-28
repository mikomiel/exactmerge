"""Election with a kept active pull request and batch preemption skip."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard import queue_active as qa
from merge_guard import queue_batch as qb
from merge_guard import queue_select as qs
from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import (
    PRIORITY_HIGH,
    PRIORITY_NORMAL,
    QueueRules,
    listing_facts,
)
from merge_guard.queue_turn import RepositoryTurn, TurnRules

BASE, HEAD = "a" * 40, "b" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": [], "merge_candidate": True}
WAIT = {**READY, "ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS"}
ACTIVE = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 10000}
HIGH_ADD = {"actor": "owner", "added": True}


def setup(numbers, reads, *, row=None, labels=None, events=None, raised=None, batching="off", clears=None, head_refs=None,
          drafts=(), marks=True, base_red=False, recovery_label=None, merges=None):
    calls, saved = [], []
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, pytest.fail),
        "inspect": lambda _, pr: calls.append(("inspect", pr)) or reads.get(pr, READY),
        "merge": lambda _, pr, head, base: calls.append(("merge", pr)) or (merges or {}).get(pr, {"ok": True}),
        "mark_candidate": lambda _, pr, flag: calls.append(("mark", pr, flag)) or (clears or {}).get(pr, {"ok": True, "changed": True}),
        "batch_open": pytest.fail, "batch_merge": pytest.fail, "batch_abort": pytest.fail,
    })
    listed = {"main_head_sha": BASE, "head_refs": {} if head_refs is None else head_refs, "drafts": list(drafts),
              "labels": {str(k): list((labels or {}).get(k, ())) for k in numbers},
              "queue_label_events": {str(k): v for k, v in (events or {}).items()}}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label=recovery_label))
    row = deepcopy({"active": deepcopy(ACTIVE), "parked": {}, **(row or {})})
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=batching != "off"), lambda: 10000,
                          TurnRules(EvidenceRules(marks), batching=batching),
                          queued=list(numbers), base_head=BASE, base_red=base_red, priorities=dict(raised or {}))
    def save():
        saved.append(deepcopy(row))
    return turn, row, facts, list(numbers), calls, saved, save


def test_select_candidate_active_guard_and_kept_pr():
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: WAIT, 2: READY})
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save) == (None, None, False)
    assert calls == []
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1)[0] == 1


def test_high_label_and_raised_priority_beat_kept_pr_and_non_high_keeps():
    err = {"ok": False, "code": "TEMP_ERROR"}
    for kw in ({"labels": {2: ["queue/high"]}, "events": {2: {"queue/high": HIGH_ADD}}}, {"raised": {2: PRIORITY_HIGH}}):
        turn, row, facts, nums, _, _, save = setup((1, 2), {1: WAIT, 2: READY}, **kw)
        assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1)[:2] == (2, READY)
    turn, row, facts, nums, _, _, save = setup((2, 1, 3), {2: err, 1: err, 3: READY},
                                               labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1)[:2] == (3, READY)
    turn, row, facts, nums, _, _, save = setup((2, 1, 3), {2: err, 1: WAIT, 3: READY},
                                               labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1)[:2] == (1, WAIT)


@pytest.mark.parametrize("state", ["draft", "closed", "merged"])
def test_kept_pr_terminal_state_clears_active_and_mark(state):
    clears = {1: {"ok": False, "code": "TEMP"}} if state == "draft" else None
    turn, row, facts, nums, calls, _, save = setup((1,), {1: {**WAIT, "pr_state": state}}, clears=clears)
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1) == (None, None, False)
    assert row["active"] is None and nums == [] and turn.queued == [] and ("mark", 1, False) in calls
    assert (row.get("clear_candidates") == [1]) if state == "draft" else ("clear_candidates" not in row)
    assert (turn.base_head is None) is (state == "merged")


@pytest.mark.parametrize(("extra", "reason"), [
    ({"queue_hold": True}, "author_hold"),
    ({"renovate_hold": "renovate_major"}, "renovate_major"),
    ({"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, "changes_requested"),
])
def test_kept_pr_hold_and_change_request_clear_active_before_flush(extra, reason):
    turn, row, facts, nums, calls, _, save = setup((1,), {1: {**WAIT, **extra}})
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1) == (None, None, False)
    assert row["active"] is None and row["parked"]["1"]["reason"] == reason
    assert ("mark", 1, False) in calls and "clear_candidates" not in row


def test_rank_stop_does_not_flush_clears():
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: {"ok": False, "code": "INTERNAL_ERROR"}},
                                                   row={"clear_candidates": [2]})
    assert qs.select_candidate(turn, row, facts, nums, open_prs=frozenset(nums), save=save, kept_pr=1) == (None, None, True)
    assert row["clear_candidates"] == [2] and ("mark", 2, False) not in calls


def test_best_unparked_and_elect_active():
    ranked = [((0, False, 0), 3, READY), ((2, False, 1), 1, WAIT)]
    assert qs._best_unparked(ranked, {"parked": {}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 1
    assert qs._best_unparked(ranked, {"parked": {}}, kept_pr=1, priorities={1: 2, 3: PRIORITY_HIGH})[1] == 3
    assert qs._best_unparked(ranked[:1], {"parked": {}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 3
    assert qs._best_unparked(ranked, {"parked": {"1": {}}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 3
    turn, row, facts, nums, _, _, _ = setup((1, 2), {1: READY}, labels={2: ["queue/low"]})
    qs.elect_active(turn, row, facts, nums, 1, READY)
    assert row["active"]["pr"] == 1 and row["agent_streak"] == 1 and row["normal_streak"] == 1
    assert turn.election.agent_slot and turn.election.normal_slot and facts.priorities[1] == PRIORITY_NORMAL


def test_batch_row_preempted_behavior():
    turn, row, facts, nums, calls, saved, save = setup((1,), {}, batching="coalesce", head_refs="bad")
    turn.batch_checked = True
    assert not qb.batch_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempted=(ACTIVE, WAIT))
    assert not turn.batch_checked and not turn.ended and calls == [] and saved == []
    turn, row, facts, nums, _, saved, save = setup((1,), {}, row={"pending_splits": [[1]], "suspects": [1]})
    assert not qb.batch_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempted=(ACTIVE, WAIT))
    assert "pending_splits" not in row and "suspects" not in row and not turn.batch_checked and len(saved) == 1
    turn, row, facts, nums, _, saved, save = setup((1,), {}, row={"batch": {"pr": 9}, "pending_splits": [[1]], "suspects": [1]})
    assert not qb.batch_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempted=(ACTIVE, WAIT))
    assert row["pending_splits"] == [[1]] and row["suspects"] == [1] and not turn.batch_checked and saved == []


@pytest.mark.parametrize(("read", "rules", "expected"), [
    (READY, EvidenceRules(True), True), ({**READY, "merge_eligible": True}, EvidenceRules(True), True),
    ({**READY, "merge_eligible": False}, EvidenceRules(True), False),
    ({**READY, "merge_eligible": True, "renovate_hold": "renovate_major"}, EvidenceRules(True), False),
    ({**READY, "renovate_hold": ["bad"]}, EvidenceRules(True), False), ({**READY, "pr_state": "draft"}, EvidenceRules(True), False),
    ({**READY, "queue_hold": True}, EvidenceRules(True), False), ({**READY, "ci_state": "pending"}, EvidenceRules(True), False),
    ({**READY, "review_state": "not_approved"}, EvidenceRules(True), False), ({**READY, "blocking_reason": "PR_NOT_MERGEABLE"}, EvidenceRules(True), False),
    ({**READY, "claim_error": "PR_CLAIM_MISSING"}, EvidenceRules(True), False), ({**READY, "mergeable": False}, EvidenceRules(True), False),
    ({**READY, "mergeable": None}, EvidenceRules(True), False), ({k: v for k, v in READY.items() if k != "pr_state"}, EvidenceRules(True), True),
    ({**READY, "merge_candidate": False}, EvidenceRules(True), False),
    ({**READY, "merge_candidate": False, "merge_eligible": True}, EvidenceRules(True), False),
    ({**READY, "merge_candidate": False, "ci_accepted_profile": "checks/c1"}, EvidenceRules(True), True),
    ({**READY, "merge_candidate": False, "ci_merge_profile": "checks/c2"}, EvidenceRules(True), True),
    ({**READY, "merge_candidate": False}, EvidenceRules(False), True),
    ({**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "success"}, EvidenceRules(False), True),
    ({**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "success", "merge_candidate": False}, EvidenceRules(True), False),
    ({**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "success", "merge_candidate": False, "ci_merge_profile": "checks/c2"}, EvidenceRules(True), False),
    ({**READY, "ci_state": "pending", "blocking_reason": "CI_PROFILE_INSUFFICIENT"}, EvidenceRules(False), False),
    ({**READY, "ci_state": "red", "blocking_reason": "CI_PROFILE_INSUFFICIENT"}, EvidenceRules(False), False),
    ({**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "failure"}, EvidenceRules(False), False),
])
def test_ready_to_merge_now(read, rules, expected):
    assert qa._ready_to_merge_now(read, rules) is expected


def test_active_row_preemption_trigger_and_guards():
    hi = {"labels": {2: ["queue/high"]}, "events": {2: {"queue/high": HIGH_ADD}}}
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: WAIT}, **hi)
    assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save)
    assert not turn.preempted and turn.active_reason == "waiting_ci"
    assert any(r.get("reason") == "CI_RUN_IN_PROGRESS" for r in turn.summary["results"])
    for read, kw in (
        (WAIT, hi),
        (WAIT, {"raised": {2: PRIORITY_HIGH}}),
        ({**READY, "merge_candidate": False}, hi),
        ({**READY, "mergeable": None}, hi),
        ({**READY, "ci_merge_profile": "checks/c2"}, {**hi, "batching": "coalesce", "row": {"pending_splits": [[1]]}}),
    ):
        turn, row, facts, nums, calls, _, save = setup((1, 2), {1: read}, **kw)
        assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
        assert turn.preempted and row["active"]["pr"] == 1 and calls == [("inspect", 1)]
    narrow = {**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "success"}
    for read, kw in (
        (READY, {**hi, "merges": {1: {"ok": False, "code": "HOLD"}}}),
        ({**READY, "merge_eligible": True}, {**hi, "merges": {1: {"ok": False, "code": "HOLD"}}}),
        (narrow, {**hi, "marks": False, "merges": {1: {"ok": False, "code": "HOLD"}}}),
    ):
        turn, row, facts, nums, calls, _, save = setup((1, 2), {1: read}, **kw)
        assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
        assert not turn.preempted and ("merge", 1) in calls and ("inspect", 2) not in calls
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: WAIT}, **hi)
    assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, selected=WAIT, preempt=True)
    assert not turn.preempted and calls == []
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: {**WAIT, "adds_nothing": True}}, **hi)
    assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
    assert not turn.preempted and row["parked"]["1"]["reason"] == "already_in_base" and ("inspect", 2) not in calls
    for read, kw in (
        (WAIT, {"labels": {1: ["recovery"], 2: ["queue/high"]}, "events": {1: {"recovery": HIGH_ADD}, 2: {"queue/high": HIGH_ADD}},
                "batching": "coalesce", "base_red": True, "recovery_label": "recovery"}),
        (WAIT, {**hi, "drafts": (2,)}),
    ):
        turn, row, facts, nums, calls, _, save = setup((1, 2), {1: read}, **kw)
        assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
        assert not turn.preempted and ("inspect", 2) not in calls
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: {**READY, "renovate_hold": []}}, **hi)
    assert not qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
    assert not turn.preempted and ("inspect", 2) not in calls and ("mark", 1, False) not in calls
    assert any(r.get("reason") == "CANDIDATE_ERROR:TypeError" for r in turn.summary["results"])
    turn, row, facts, nums, calls, _, save = setup((1, 2), {1: {**WAIT, "blocking_reason": "INTERNAL_ERROR"}}, **hi)
    assert qa.active_row(turn, row, facts, nums, open_prs=frozenset(nums), save=save, preempt=True)
    assert turn.summary["authority_integrity_failed"] and not turn.preempted and ("inspect", 2) not in calls
