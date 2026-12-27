"""High-priority preemption of a waiting active pull request."""

from __future__ import annotations

import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard import queue_active as qa
from merge_guard import queue_batch as qb
from merge_guard import queue_select as qs
from merge_guard import queue_turns as qt
from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import PRIORITY_HIGH, QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_turn import RepositoryTurn, TurnRules

BASE, HEAD, ALT = "a" * 40, "b" * 40, "c" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": [], "merge_candidate": True}
WAIT = {**READY, "ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS"}
HIGH_ADD = {"actor": "owner", "added": True}
ACTIVE = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 10000}


def run_preempt(numbers, reads, *, row=None, labels=None, events=None, batching="off", marks=True, raised=None, merges=None, clears=None, drafts=(), head_refs=None, now=10000):
    calls, saved = [], []

    def next_read(kind, pr):
        calls.append((kind, pr))
        given = reads.get(pr, READY)
        return (given.pop(0) if len(given) > 1 else given[0]) if isinstance(given, list) else given

    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, pytest.fail),
        "inspect": lambda _, pr: next_read("inspect", pr),
        "inspect_batch_candidate": lambda _, pr: next_read("scan", pr),
        "merge": lambda _, pr, head, base: calls.append(("merge", pr)) or (merges or {}).get(pr, {"ok": True}),
        "mark_candidate": lambda _, pr, flag: calls.append(("mark", pr, flag)) or (clears or {}).get(pr, {"ok": True, "changed": True}),
        "batch_open": lambda _, prs, base: calls.append(("batch_open", list(prs))) or pytest.fail("batch opened"),
        "batch_merge": pytest.fail, "batch_abort": pytest.fail,
    })
    listed = {"main_head_sha": BASE, "head_refs": head_refs or {}, "drafts": list(drafts), "labels": {str(k): list((labels or {}).get(k, ())) for k in numbers}, "queue_label_events": {str(k): v for k, v in (events or {}).items()}}
    facts = listing_facts(listed, list(numbers), QueueRules("owner"))
    row = deepcopy({"active": deepcopy(ACTIVE), "parked": {}, **(row or {})})
    order = list(numbers)
    def save():
        saved.append(deepcopy(row))
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=batching != "off"), lambda: now,
                          TurnRules(EvidenceRules(marks), batching=batching), sleep=lambda _: None)
    assert not prepare_row(turn, row, facts, order, open_prs=frozenset(numbers), save=save)
    if raised:
        turn.priorities.update(raised)
    calls.clear(), saved.clear()
    stopped = qt.run_turns(turn, row, facts, order, frozenset(numbers), save)
    return SimpleNamespace(stopped=stopped, row=row, turn=turn, calls=calls, saved=saved, order=order)


@pytest.mark.parametrize(("read", "expected"), [
    (READY, True), ({**READY, "merge_eligible": True}, True), ({**READY, "merge_eligible": False}, False),
    ({**READY, "merge_eligible": True, "renovate_hold": "renovate_major"}, False),
    ({**READY, "renovate_hold": ["bad"]}, False), ({**READY, "pr_state": "draft"}, False),
    ({**READY, "queue_hold": True}, False), ({**READY, "ci_state": "pending"}, False),
    ({**READY, "review_state": "not_approved"}, False), ({**READY, "blocking_reason": "PR_NOT_MERGEABLE"}, False),
    ({**READY, "claim_error": "PR_CLAIM_MISSING"}, False), ({**READY, "mergeable": False}, False), ({**READY, "mergeable": None}, False),
    ({k: v for k, v in READY.items() if k != "pr_state"}, True),
])
def test_ready_to_merge_now(read, expected):
    assert qa._ready_to_merge_now(read) is expected


@pytest.mark.parametrize("read", [READY, {**READY, "merge_eligible": True}])
def test_ready_to_merge_now_is_never_preempted(read):
    seen = run_preempt((1, 2), {1: read, 2: READY}, labels={2: ["queue/high"]},
                       events={2: {"queue/high": HIGH_ADD}}, merges={1: {"ok": False, "code": "HOLD"}})
    assert not seen.stopped and ("inspect", 2) not in seen.calls and ("mark", 1, False) not in seen.calls
    assert not seen.turn.preempted


def test_adds_nothing_is_never_preempted():
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {}, "labels": {"2": ["queue/high"]},
                           "queue_label_events": {"2": {"queue/high": HIGH_ADD}}}, [1, 2], QueueRules("owner"))
    calls = []
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, pytest.fail),
        "inspect": lambda _, pr: calls.append(("inspect", pr)) or {**WAIT, "adds_nothing": True},
        "mark_candidate": lambda _, pr, flag: calls.append(("mark", pr, flag)) or {"ok": True, "changed": True},
    })
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 10000, TurnRules(EvidenceRules(True)), queued=[1, 2])
    row = {"active": deepcopy(ACTIVE), "parked": {}}
    assert not qa.active_row(turn, row, facts, [1, 2], open_prs=frozenset([1, 2]), save=lambda: None)
    assert not turn.preempted and row["parked"]["1"]["reason"] == "already_in_base" and ("inspect", 2) not in calls


def test_outcome_6_high_winner_logs_clears_mark_and_elects(caplog):
    with caplog.at_level(logging.INFO, logger=qt.__name__):
        seen = run_preempt((1, 2), {1: WAIT, 2: READY}, labels={2: ["queue/high"]},
                           events={2: {"queue/high": HIGH_ADD}}, merges={2: {"ok": False, "code": "HOLD"}})
    assert not seen.stopped and seen.row["active"]["pr"] == 2 and ("mark", 1, False) in seen.calls
    assert "automerge: example#1 preempted by a high-priority PR" in caplog.text and not seen.turn.batch_checked


def test_raised_turn_priorities_triggers_preemption_and_wins():
    seen = run_preempt((1, 2), {1: WAIT, 2: READY}, raised={2: PRIORITY_HIGH}, merges={2: {"ok": False, "code": "HOLD"}})
    assert not seen.stopped and seen.row["active"]["pr"] == 2 and ("mark", 1, False) in seen.calls


def test_off_policy_cleanup_runs_during_preemption_and_coalesce_skips_batch():
    off = run_preempt((1, 2), {1: WAIT, 2: READY}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}},
                      row={"pending_splits": [[1]], "suspects": [1]}, merges={2: {"ok": False, "code": "HOLD"}})
    assert "pending_splits" not in off.row and "suspects" not in off.row and not off.turn.batch_checked
    seen = run_preempt((1, 2, 3), {1: WAIT, 2: READY, 3: READY}, labels={2: ["queue/high"]},
                       events={2: {"queue/high": HIGH_ADD}}, batching="coalesce", merges={2: {"ok": False, "code": "HOLD"}})
    assert seen.row["active"]["pr"] == 2 and not seen.turn.batch_checked
    assert not any(c[0] in ("scan", "batch_open") for c in seen.calls)


def test_outcome_5_failed_high_read_and_non_high_and_kept_winner():
    err = {"ok": False, "code": "TEMP_ERROR"}
    failed = run_preempt((1, 2), {1: WAIT, 2: err}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not failed.stopped and failed.row["active"]["pr"] == 1 and ("mark", 1, False) not in failed.calls
    assert "clear_candidates" not in failed.row and failed.calls.count(("inspect", 1)) == 2 and failed.order == [1]
    other = run_preempt((1, 2, 3), {1: [WAIT, err], 2: err, 3: READY},
                        labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not other.stopped and other.row["active"]["pr"] == 1 and other.order == [1, 3]
    assert ("mark", 1, False) not in other.calls and ("merge", 3) not in other.calls and other.calls.count(("inspect", 1)) == 2
    refreshed = {**WAIT, "head_sha": ALT}
    kept = run_preempt((1, 2), {1: [WAIT, refreshed], 2: err}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not kept.stopped and kept.row["active"]["pr"] == 1 and kept.row["active"]["head"] == ALT
    assert kept.calls.count(("inspect", 1)) == 2 and ("mark", 1, False) not in kept.calls
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {}, "labels": {"2": ["queue/high"]},
                           "queue_label_events": {"2": {"queue/high": HIGH_ADD}}}, [1, 2], QueueRules("owner"))
    turn = RepositoryTurn("example", SimpleNamespace(), lambda: 10000, queued=[1, 2])
    assert not qa.active_row(turn, {"active": deepcopy(ACTIVE), "parked": {}}, facts, [1, 2],
                             open_prs=frozenset([1, 2]), save=lambda: None, selected=WAIT)
    assert not turn.preempted


def test_outcomes_3_and_4_stop_and_nobody_selected():
    stop = run_preempt((1, 2), {1: WAIT, 2: {"ok": False, "code": "INTERNAL_ERROR"}},
                       labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert stop.stopped and stop.row["active"]["pr"] == 1 and stop.saved
    assert ("mark", 1, False) not in stop.calls and stop.turn.summary["authority_integrity_failed"]
    err = {"ok": False, "code": "TEMP_ERROR"}
    none = run_preempt((1, 2), {1: [WAIT, err], 2: err}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not none.stopped and none.row["active"]["pr"] == 1 and none.saved
    assert ("mark", 1, False) not in none.calls and "clear_candidates" not in none.row


def test_outcomes_1_and_2_parked_and_gone_from_queued(monkeypatch):
    held, err = {**WAIT, "queue_hold": True}, {"ok": False, "code": "TEMP_ERROR"}
    seen = run_preempt((1, 2, 3), {1: [WAIT, held], 2: err, 3: READY}, labels={2: ["queue/high"]},
                       events={2: {"queue/high": HIGH_ADD}}, merges={3: {"ok": False, "code": "HOLD"}})
    assert not seen.stopped and seen.row["parked"]["1"]["reason"] == "author_hold"
    assert seen.row["active"]["pr"] == 3 and ("mark", 1, False) in seen.calls
    alone = run_preempt((1, 2), {1: [WAIT, held], 2: err}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not alone.stopped and alone.row["active"] is None and alone.row["parked"]["1"]["reason"] == "author_hold"
    gone = run_preempt((1, 2), {1: [WAIT, {**WAIT, "pr_state": "draft"}], 2: err}, labels={2: ["queue/high"]},
                       events={2: {"queue/high": HIGH_ADD}}, clears={1: {"ok": False, "code": "TEMP"}})
    assert not gone.stopped and gone.row["active"] is None and gone.row["clear_candidates"] == [1]
    assert 1 not in gone.turn.queued and ("mark", 1, False) in gone.calls
    cleared = run_preempt((1, 2), {1: [WAIT, {**WAIT, "pr_state": "draft"}], 2: err},
                          labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not cleared.stopped and cleared.row["active"] is None and "clear_candidates" not in cleared.row
    assert ("mark", 1, False) in cleared.calls
    chg = run_preempt((1, 2), {1: [WAIT, {**WAIT, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}], 2: err},
                      labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not chg.stopped and chg.row["active"] is None and chg.row["parked"]["1"]["reason"] == "changes_requested"
    assert ("mark", 1, False) in chg.calls and "clear_candidates" not in chg.row
    def drop(turn, row, facts, numbers, *, open_prs, save, kept_pr=None):
        turn.queued.remove(kept_pr)
        return None, None, False
    monkeypatch.setattr(qt, "select_candidate", drop)
    direct = run_preempt((1, 2), {1: WAIT, 2: READY}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}})
    assert not direct.stopped and direct.row["active"] is None and direct.row["clear_candidates"] == [1]


def test_best_unparked_and_batch_row_preempted():
    ranked = [((0, False, 0), 3, READY), ((2, False, 1), 1, WAIT)]
    assert qs._best_unparked(ranked, {"parked": {}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 1
    assert qs._best_unparked(ranked, {"parked": {}}, kept_pr=1, priorities={1: 2, 3: PRIORITY_HIGH})[1] == 3
    assert qs._best_unparked(ranked[:1], {"parked": {}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 3
    assert qs._best_unparked(ranked, {"parked": {"1": {}}}, kept_pr=1, priorities={1: 2, 3: 2})[1] == 3
    facts = listing_facts({"main_head_sha": BASE, "head_refs": "bad"}, [1], QueueRules("owner"))
    turn = RepositoryTurn("example", SimpleNamespace(), lambda: 10000, TurnRules(batching="coalesce"), batch_checked=True)
    assert not qb.batch_row(turn, {"active": deepcopy(ACTIVE), "parked": {}}, facts, [1],
                            open_prs=frozenset([1]), save=pytest.fail, preempted=(ACTIVE, WAIT))
    assert not turn.batch_checked and not turn.ended


def test_mergeable_none_allows_preemption_and_draft_high_does_not():
    seen = run_preempt((1, 2), {1: {**READY, "mergeable": None}, 2: READY}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}}, merges={2: {"ok": False, "code": "HOLD"}})
    assert seen.row["active"]["pr"] == 2 and ("mark", 1, False) in seen.calls
    draft = run_preempt((1, 2), {1: WAIT, 2: READY}, labels={2: ["queue/high"]}, events={2: {"queue/high": HIGH_ADD}}, drafts=(2,))
    assert not draft.stopped and not draft.turn.preempted and ("inspect", 2) not in draft.calls


def test_outcome_5_restores_kept_without_moving_renovate_ahead():
    err = {"ok": False, "code": "TEMP_ERROR"}
    seen = run_preempt((3, 4, 5, 1), {4: [WAIT, err], 3: err, 5: READY, 1: READY}, labels={3: ["queue/high"]}, events={3: {"queue/high": HIGH_ADD}}, head_refs={"1": "renovate/a"}, row={"active": {**ACTIVE, "pr": 4}, "agent_streak": 0})
    assert not seen.stopped and seen.order == [4, 5, 1] and seen.row["active"]["pr"] == 4
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {"1": "renovate/a"}}, [5, 1], QueueRules("owner"))
    assert not qs.elect_row(seen.turn, {**seen.row, "active": None}, facts, seen.order[1:], open_prs=frozenset([5, 1]), save=lambda: None)
    assert seen.turn.summary["elected"][-1]["pr"] == 5
