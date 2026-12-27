"""Several turns of one repository: rounds, stale-base clearing, stops, guard holds and active reasons."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from types import SimpleNamespace

import pytest
from test_queue_rehearsal import BATCH, run

from merge_guard import queue_guard as qg
from merge_guard import queue_turns as qt
from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_rehearsal import RecordedGate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

OLD_BASE, NEW_BASE, HEAD, MOVED = "a" * 40, "b" * 40, "c" * 40, "d" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": OLD_BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": []}
STALE = {**READY, "blocking_reason": "CI_BASE_STALE", "ci_state": "pending"}
WAITS = {**READY, "review_state": "not_approved"}
HOLD = ("EXAMPLE_WAITING", "paused")


def opened(prs, base_sha):
    members = [{"pr": pr, "head": f"{pr:040x}", "base": base_sha, "claim": "e" * 64, "review": "none"} for pr in prs]
    return {"ok": True, "pr": 9, "branch": BATCH["branch"], "base_sha": base_sha, "head_sha": MOVED,
            "tree_sha": "f" * 40, "members": members}


def loop(numbers, reads, *, row=None, batching="off", merges=None, refreshes=None, batch_opens=None,
         attempt=None, guard_answers=None, main_head=OLD_BASE, now=10000):
    calls, saved, opened_calls, left_open = [], [], [], list(batch_opens or [])

    def next_read(kind, pr, default=READY):
        calls.append((kind, pr))
        given = reads.get(pr, default)
        if isinstance(given, list):
            return given.pop(0) if len(given) > 1 else given[0]
        return given

    def merge(_, pr, head, base):
        calls.append(("merge", pr, base))
        return (merges or {}).get(pr, {"ok": True})

    def refresh(_, pr, head, base):
        calls.append(("refresh", pr, base))
        return (refreshes or {}).get(pr, {"ok": True, "head_sha": MOVED})

    def batch_open(_, prs, base):
        calls.append(("batch_open", list(prs), base))
        opened_calls.append((list(prs), base))
        return left_open.pop(0) if left_open else opened(prs, base)

    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, pytest.fail),
        "inspect": lambda _, pr: next_read("inspect", pr),
        "inspect_batch_candidate": lambda _, pr: next_read("scan", pr),
        "merge": merge, "refresh": refresh, "batch_open": batch_open,
        "batch_merge": pytest.fail, "batch_abort": pytest.fail,
        "mark_candidate": lambda _, pr, flag: calls.append(("mark", pr, flag)) or {"ok": True, "changed": True},
    })
    if attempt is not None:
        gate.review_attempt = lambda _, pr, _ins: calls.append(("review", pr)) or attempt
    facts = listing_facts({"main_head_sha": main_head, "head_refs": {}}, list(numbers), QueueRules("owner"))
    row = deepcopy({"active": None, "parked": {}, **(row or {})})
    state = {"version": 1, "cursor": 0, "last_pass": now, "repositories": {"example": row}}
    order = list(numbers)

    def save():
        saved.append(deepcopy(row))
        calls.append("save")

    turn = RepositoryTurn("example", CheckedOperations(gate, batching=batching != "off"), lambda: now,
                          TurnRules(EvidenceRules(False), batching=batching), sleep=lambda _: None)
    assert not prepare_row(turn, row, facts, order, open_prs=frozenset(numbers), save=save)
    saved.clear(), calls.clear()
    guard = None
    if guard_answers is not None:
        left = iter(guard_answers)
        guard = partial(qg.check_guard, lambda: next(left, None), state, save, lambda: now)
    stopped = qt.run_turns(turn, row, facts, order, frozenset(numbers), save, guard)
    return SimpleNamespace(stopped=stopped, row=row, turn=turn, calls=calls, saved=saved, opened=opened_calls, order=order)


def test_merges_three_pull_requests_across_three_rounds():
    seen = loop((1, 2, 3), {1: READY, 2: READY, 3: READY})
    assert not seen.stopped and seen.order == [] and seen.row["active"] is None
    assert seen.turn.base_head is None
    assert [c[1] for c in seen.calls if isinstance(c, tuple) and c[0] == "merge"] == [1, 2, 3]
    assert seen.turn.summary["elected"] == [{"pr": 1, "tier": 0}, {"pr": 2, "tier": 0}, {"pr": 3, "tier": 0}]


def test_park_then_elect_and_merge_in_next_round():
    seen = loop((1, 2), {1: {**READY, "adds_nothing": True}, 2: READY})
    assert not seen.stopped and "1" in seen.row["parked"] and seen.row["parked"]["1"]["reason"] == "already_in_base"
    assert [c[1] for c in seen.calls if isinstance(c, tuple) and c[0] == "merge"] == [2]
    assert seen.row["active"] is None


@pytest.mark.parametrize("first_read", [READY, {**READY, "pr_state": "merged"}])
def test_single_merge_clears_base_head_before_next_batch_open(first_read):
    post_merge = {**READY, "base_sha": NEW_BASE}
    merged_now = first_read.get("pr_state") == "merged"
    reads = {1: first_read, 2: post_merge if merged_now else [WAITS, post_merge],
             3: post_merge if merged_now else [WAITS, post_merge]}
    row = {"active": {"pr": 1, "head": HEAD, "base": OLD_BASE, "run": [None, None], "wait_since": 9999}} if merged_now else None
    seen = loop((1, 2, 3), reads, row=row, batching="coalesce")
    assert not seen.stopped and seen.opened == [([2, 3], NEW_BASE)]
    assert seen.row["batch"]["base"] == NEW_BASE


@pytest.mark.usefixtures("unchecked_reads")
def test_single_merge_never_opens_batch_on_old_base_when_new_base_unknown():
    no_base = {**READY, "base_sha": None}
    reads = {1: [READY], 2: [WAITS, no_base], 3: [WAITS, no_base]}
    seen = loop((1, 2, 3), reads, batching="coalesce", merges={2: {"ok": False, "code": "WAIT"}})
    assert seen.opened == [] and seen.turn.base_head is None
    assert seen.turn.batch_decision["reason"] == "base_unknown"


def test_batch_row_runs_before_active_row():
    active = {"pr": 1, "head": HEAD, "base": OLD_BASE, "run": [None, None], "wait_since": 9999}
    batch = {**deepcopy(BATCH), "wait_since": 9999}
    calls, saved = [], []

    def inspect(_, pr):
        if pr != batch["pr"]:
            pytest.fail(f"unexpected inspect of PR {pr}")
        calls.append(("inspect", pr))
        return {"ok": True, "pr_state": "open", "head_sha": batch["head"], "base_sha": batch["base"],
                "ci_state": "pending"}

    idle = dict.fromkeys((*_OPERATIONS, "batch_open", "batch_merge", "batch_abort"), pytest.fail)
    gate = SimpleNamespace(**{**idle, "inspect": inspect})
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: 10000,
                          TurnRules(batching="coalesce"), queued=[1], base_head=OLD_BASE)
    row = {"active": deepcopy(active), "parked": {}, "batch": batch}
    facts = listing_facts({"main_head_sha": OLD_BASE, "head_refs": {str(batch["pr"]): batch["branch"]}},
                          [1, batch["pr"]], QueueRules("owner"))
    assert qt.run_turns(turn, row, facts, [1], frozenset([1, batch["pr"]]), lambda: saved.append(True)) is False
    assert turn.ended and calls == [("inspect", batch["pr"])] and row["batch"] is not None
    assert turn.summary["results"] == [{"pr": batch["pr"], "outcome": "retained", "reason": "BATCH_WAIT"}]
    turn = RepositoryTurn("example", CheckedOperations(SimpleNamespace(**idle), batching=True), lambda: 10000,
                          TurnRules(batching="coalesce"), queued=[1], base_head=OLD_BASE)
    row, saved = {"active": deepcopy(active), "parked": {}}, []
    facts = listing_facts({"main_head_sha": OLD_BASE, "head_refs": None}, [1], QueueRules("owner"))
    assert qt.run_turns(turn, row, facts, [1], frozenset([1]), lambda: saved.append(True)) is False
    assert turn.ended and not saved and row["active"] == active
    assert turn.summary["error"] == "BATCH_LISTING_UNREADABLE"
    assert turn.summary["results"][-1]["reason"] == "BATCH_LISTING_UNREADABLE"


def test_release_by_overtake_then_elects_in_next_round():
    active = {"pr": 1, "head": HEAD, "base": OLD_BASE, "run": [7, 1], "wait_since": 10000 - 3600}
    seen = loop((1, 2), {1: WAITS, 2: READY}, row={"active": active, "serial_due": 1}, batching="coalesce",
                merges={2: {"ok": False, "code": "HOLD"}})
    assert not seen.stopped and seen.row["active"]["pr"] == 2 and seen.turn.active_reason == "merging"
    assert [e["pr"] for e in seen.turn.summary["elected"]] == [2]


def test_refresh_budget_is_not_refunded_in_round_two():
    seen = loop((1, 2), {1: STALE, 2: STALE},
                refreshes={1: {"ok": False, "code": "PR_REFRESH_CONFLICT"}})
    assert seen.turn.refreshed is True and "1" in seen.row["parked"]
    assert [c for c in seen.calls if isinstance(c, tuple) and c[0] == "refresh"] == [("refresh", 1, OLD_BASE)]
    assert seen.row["active"]["pr"] == 2


@pytest.mark.parametrize("step_name", ["batch_row", "elect_row", "active_row", "overtake_row"])
def test_stop_code_in_each_step_saves_and_makes_no_further_call(monkeypatch, step_name):
    called, saved = [], []
    row = {"active": None if step_name in ("batch_row", "elect_row") else {"pr": 1, "head": HEAD, "base": OLD_BASE, "run": [None, None], "wait_since": 1}, "parked": {}}
    turn = RepositoryTurn("example", SimpleNamespace(), lambda: 10000, queued=[1], base_head=OLD_BASE)
    facts = listing_facts({"main_head_sha": OLD_BASE, "head_refs": {}}, [1], QueueRules("owner"))

    def make(name, stops=False):
        def fn(*args, **kwargs):
            called.append(name)
            if stops:
                turn.record({"pr": 1, "outcome": "retained", "reason": "INTERNAL_ERROR"})
                return True
            return False
        return fn

    for name in ("batch_row", "elect_row", "active_row", "overtake_row"):
        monkeypatch.setattr(qt, name, make(name, name == step_name))
    assert qt.run_turns(turn, row, facts, [1], frozenset([1]), lambda: saved.append(deepcopy(row))) is True
    assert called[-1] == step_name and len(saved) == 1
    if step_name == "batch_row":
        assert "elect_row" not in called


def test_already_stopped_turn_saves_and_does_nothing():
    saved = []
    turn = RepositoryTurn("example", SimpleNamespace(), lambda: 10000)
    turn.record({"pr": 1, "outcome": "retained", "reason": "INTERNAL_ERROR"})
    facts = listing_facts({"main_head_sha": OLD_BASE, "head_refs": {}}, [1], QueueRules("owner"))
    assert qt.run_turns(turn, {"active": None, "parked": {}}, facts, [1], frozenset([1]), lambda: saved.append(True)) is True
    assert saved == [True]


def test_guard_hold_before_round_one_and_round_two_saves_and_raises():
    with pytest.raises(qg.PassYield, match="^EXAMPLE_WAITING$"):
        loop((1, 2), {1: READY, 2: READY}, guard_answers=[HOLD])
    seen_saved = []
    row = {"active": None, "parked": {}}
    state = {"version": 1, "cursor": 0, "last_pass": 10000, "repositories": {"example": row}}
    left = iter([None, HOLD])
    facts = listing_facts({"main_head_sha": OLD_BASE, "head_refs": {}}, [1, 2], QueueRules("owner"))
    calls = []
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, pytest.fail),
        "inspect": lambda _, pr: calls.append(("inspect", pr)) or READY,
        "merge": lambda _, pr, *args: calls.append(("merge", pr)) or {"ok": True},
    })
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 10000, TurnRules(EvidenceRules(False)))

    def save():
        seen_saved.append(deepcopy(row))
    assert not prepare_row(turn, row, facts, [1, 2], open_prs=frozenset([1, 2]), save=save)
    with pytest.raises(qg.PassYield, match="^EXAMPLE_WAITING$"):
        qt.run_turns(turn, row, facts, [1, 2], frozenset([1, 2]), save,
                     partial(qg.check_guard, lambda: next(left, None), state, save, lambda: 10000))
    assert calls == [("inspect", 1), ("inspect", 1), ("merge", 1)] and seen_saved[-1]["active"] is None


def test_failed_read_keeps_active_and_skips_overtake():
    active = {"pr": 1, "head": HEAD, "base": OLD_BASE, "run": [None, None], "wait_since": 9999}
    seen = loop((1, 2, 3, 4), {1: {"ok": False, "code": "TEMP_ERROR"}}, row={"active": active}, batching="coalesce")
    assert not seen.stopped and seen.row["active"]["pr"] == 1 and seen.opened == []
    assert seen.turn.batch_decision["reason"] == "active_unreadable"
    assert [c for c in seen.calls if isinstance(c, tuple)] == [("inspect", 1)]


@pytest.mark.parametrize(("read", "extra_answers", "reason"), [
    (WAITS, {}, "waiting_review"),
    ({**READY, "ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS"}, {}, "waiting_ci"),
    (STALE, {"refresh": {"1": {"ok": True, "head_sha": MOVED}}}, "refreshing"),
    (READY, {"merge": {"1": {"ok": False, "code": "PR_MERGE_FAILED"}}}, "merging"),
    ({**READY, "mergeable": None}, {}, "-"),
])
def test_rehearsal_publishes_active_reason(tmp_path, capsys, read, extra_answers, reason):
    listing = {"ok": True, "pull_requests": [1], "head_refs": {}}
    answers = {"ok": True, "inspect": {"1": read}, **extra_answers}
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}})[1]
    assert report["operations"][-1]["descriptions"]["1"][0] == f"queue=active reason={reason} owner=queue pos=1"


def test_rehearsal_consumes_list_answers_and_repeats_last(tmp_path, capsys):
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}}
    asked = {**WAITS, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED", "agent_comments_pending": True,
             "agent_comment_review_base": OLD_BASE}
    answers = {
        "ok": True,
        "inspect": {"1": [asked], "2": READY},
        "merge": {"2": {"ok": True}},
        "review_attempt": {"1": [{"ok": True, "recovery_action": "wait"}, {"ok": True, "recovery_action": "operator"}]},
    }
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}})[1]
    assert report["after"]["parked"]["1"]["reason"] == "review_execution_failed"
    assert [(item["pr"], item["outcome"]) for item in report["results"]] == [(2, "merged"), (1, "retained")]
    gate = RecordedGate({
        "inspect_batch_candidate": {"1": [WAITS, READY], "2": READY},
        "review_attempt": {"1": [{"ok": True, "recovery_action": "wait"}, {"ok": True, "recovery_action": "operator"}]},
    })
    assert [gate.inspect_batch_candidate("example", 1) for _ in range(3)] == [WAITS, READY, READY]
    assert gate.inspect_batch_candidate("example", 2) == READY
    assert [gate.review_attempt("example", 1, {})["recovery_action"] for _ in range(3)] == ["wait", "operator", "operator"]
