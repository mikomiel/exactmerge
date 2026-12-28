"""Raised priorities from another program and ticket-turn fairness."""

from __future__ import annotations

import io
import json
import os
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard import queue_active as qa
from merge_guard import queue_coalesce as qc
from merge_guard import queue_order as qo
from merge_guard import queue_pass as qp
from merge_guard import queue_select as qs
from merge_guard import queue_turns as qt
from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_state import QueueStore, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

RULES = qo.QueueRules("Operator")
ADDED = {"queue/high": {"actor": "operator", "added": True}}
HIGH, TICKET, NORMAL, LOW = qo.PRIORITY_HIGH, qo.PRIORITY_TICKET, qo.PRIORITY_NORMAL, qo.PRIORITY_LOW
BASE, HEAD, MOVED = "a" * 40, "b" * 40, "c" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": []}
PARK = {"reason": "stuck", "head": HEAD, "run": [None, None], "review": [None, None]}


def _facts(numbers, *, raised=None, labels=None, refs=None, drafts=None, events=None, rules=RULES):
    listed = {"head_refs": {str(n): f"task/{n}" for n in numbers} if refs is None else refs}
    for key, value in (("raised_priorities", raised), ("labels", labels),
                       ("drafts", drafts), ("queue_label_events", events)):
        if value is not None:
            listed[key] = value
    return qo.listing_facts(listed, list(numbers), rules)


def _batch_open(_, prs, base):
    members = [{"pr": pr, "head": f"{pr:040x}", "base": base, "claim": "e" * 64, "review": "none"}
               for pr in prs]
    return {"ok": True, "pr": 99, "branch": "mq/main/staging-1", "base_sha": base, "head_sha": MOVED,
            "tree_sha": "f" * 40, "members": members}


def _gate(extra):
    return SimpleNamespace(**{**dict.fromkeys(_OPERATIONS, pytest.fail),
                              "batch_merge": pytest.fail, "batch_abort": pytest.fail, **extra})


def _run_loop(numbers, reads, *, raised=None, row=None, priorities=None, now=10000):
    calls, saved = [], []

    def next_read(pr):
        given = reads.get(pr, READY)
        return given.pop(0) if isinstance(given, list) and len(given) > 1 else (
            given[0] if isinstance(given, list) else given)

    gate = _gate({"inspect": lambda _, pr: next_read(pr),
                  "merge": lambda _, pr, *a: calls.append(("merge", pr)) or {"ok": True}})
    listed = {"main_head_sha": BASE, "head_refs": {str(n): f"task/{n}" for n in numbers}}
    if raised is not None:
        listed["raised_priorities"] = raised
    facts = qo.listing_facts(listed, list(numbers), qo.QueueRules("owner"))
    row = deepcopy({"active": None, "parked": {}, **(row or {})})
    order = sorted(numbers, key=lambda n: (facts.priorities[n], n in facts.renovate))

    def save():
        validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
        saved.append(deepcopy(row))

    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: now,
                          TurnRules(EvidenceRules(False)), sleep=lambda _: None)
    if priorities:
        turn.priorities |= priorities
    assert not prepare_row(turn, row, facts, order, open_prs=frozenset(numbers), save=save)
    saved.clear()
    calls.clear()
    stopped = qt.run_turns(turn, row, facts, order, frozenset(numbers), save)
    return SimpleNamespace(stopped=stopped, row=row, calls=calls, saved=saved, order=order)


@pytest.mark.parametrize(("value", "rank"), [("high", HIGH), ("ticket", TICKET)])
def test_raised_priority_raises_eligible_pr(value, rank):
    facts = _facts([1, 2], raised={"1": value, "99": "ticket"})
    assert (facts.priorities, facts.unverified, facts.untrusted, facts.raised_ignored) == (
        {1: rank, 2: NORMAL}, [], [], [])


@pytest.mark.parametrize(("labels", "refs", "drafts", "events", "raised", "expected"), [
    ({"1": ["queue/high"]}, None, None, {"1": ADDED}, "ticket", HIGH),
    ({"1": ["queue/high"]}, None, None, None, "high", NORMAL),
    ({"1": ["queue/high"]}, None, None, {"1": {"queue/high": {"actor": "bot", "added": True}}}, "high", NORMAL),
    ({"1": ["queue/normal"]}, None, None, None, "high", NORMAL),
    ({"1": ["queue/low"]}, None, None, None, "ticket", LOW),
    ({"1": []}, {"1": "renovate/pkg"}, None, None, "high", NORMAL),
    ({"1": ["renovate"]}, None, None, None, "ticket", NORMAL),
    ({"1": []}, None, [1], None, "ticket", NORMAL),
    ({"1": ["gate/hold"]}, None, None, None, "high", NORMAL),
    ({"1": ["major"], "2": []}, {"1": "renovate/pkg", "2": "task/2"}, None, None, "ticket", NORMAL),
    ({"1": ["premerge"], "2": []}, {"1": "renovate/pkg", "2": "task/2"}, None, None, "high", NORMAL),
    ({"1": None}, None, None, None, "high", NORMAL),
    ({"1": None}, {"1": "renovate/pkg"}, None, None, "ticket", NORMAL),
    ({"1": []}, {"1": "mq/main/staging-1"}, None, None, "high", NORMAL),
    ({"1": []}, {"1": "mq/main/staging-1", "2": None}, None, None, "high", NORMAL),
], ids=[
    "op-high-label", "unverified-high-label", "untrusted-high-label", "normal-label", "low-label",
    "renovate-branch", "renovate-label", "draft", "author-hold", "renovate-major", "renovate-premerge",
    "unread-labels", "renovate-unread-labels", "staging", "staging-with-malformed-sibling",
])
def test_raised_priority_ignored_for_ineligible_pr(labels, refs, drafts, events, raised, expected):
    facts = _facts([1, 2], raised={"1": raised}, labels=labels, refs=refs, drafts=drafts, events=events)
    assert (facts.priorities[1], facts.raised_ignored) == (expected, [])


def test_raised_priority_respects_custom_priority_labels():
    rules = qo.QueueRules("owner", high_label="p/0", normal_label="p/2", low_label="p/3")
    facts = _facts([1, 2, 3], raised={"1": "ticket", "2": "high", "3": "high"},
                   labels={"1": ["p/0"], "2": ["p/2"], "3": ["p/3"]}, rules=rules)
    assert (facts.priorities, facts.unverified, facts.raised_ignored) == (
        {1: NORMAL, 2: NORMAL, 3: LOW}, [1], [])


@pytest.mark.parametrize("bad", ["urgent", "HIGH", "", True, False, 0, 1, {}, [], None])
def test_invalid_raised_priority_value_is_ignored_and_recorded(bad):
    facts = _facts([1, 2], raised={"1": bad, "2": "ticket"}, labels={"1": ["queue/low"], "2": []})
    assert (facts.priorities, facts.raised_ignored) == ({1: LOW, 2: TICKET}, [1])


@pytest.mark.parametrize("bad", ["ticket", [], 1, True, None])
def test_non_dict_raised_priorities_is_ignored(bad):
    facts = _facts([1], raised=bad)
    assert (facts.priorities, facts.raised_ignored) == ({1: NORMAL}, [])


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_queue_order_cli_reports_priority_raised_ignored(tmp_path, capsys, monkeypatch):
    tmp_path.chmod(0o700)
    listing = json.dumps({"ok": True, "pull_requests": [1, 2, 3],
                          "head_refs": {"1": "task/1", "2": "task/2", "3": "task/3"},
                          "labels": {"1": [], "2": [], "3": []},
                          "raised_priorities": {"1": "ticket", "2": "bogus", "3": "high"}})
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(listing.encode())))
    code = qo.main(["--state", str(tmp_path / "queue.json"), "--repository", "example",
                    "--from", "example", "--operator", "owner", "--listing", "-"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and [i["pr"] for i in out["order"]] == [3, 1, 2]
    assert out["priority_raised_ignored"] == [2]


@pytest.mark.parametrize(("numbers", "labels", "drafts", "parked"), [
    ([1], {"1": []}, None, {}), ([1, 2], {"1": [], "2": ["gate/hold"]}, None, {}),
    ([1, 2], {"1": [], "2": []}, [2], {}), ([1, 2], {"1": [], "2": []}, None, {"2": PARK}),
], ids=["no-normal", "normal-held", "normal-draft", "normal-parked"])
def test_ticket_turn_does_not_increment_without_waiting_normal(numbers, labels, drafts, parked):
    row = {"active": None, "parked": dict(parked)}
    assert qo.record_ticket_turn(row, _facts(numbers, raised={"1": "ticket"}, labels=labels, drafts=drafts),
                                 numbers, [1]) == 0 and "ticket_streak" not in row


@pytest.mark.parametrize("damaged", ["3", True, False, -1, {}])
def test_damaged_ticket_streak_counts_as_zero(damaged):
    row = {"active": None, "parked": {}, "ticket_streak": damaged}
    assert qo.record_ticket_turn(row, _facts([1, 2], raised={"1": "ticket"}), [1, 2], [1]) == 0
    assert row["ticket_streak"] == 1


def test_record_and_restore_ticket_streak():
    facts = _facts([1, 2, 3], raised={"1": "ticket", "2": "high"})
    row = {"active": None, "parked": {}}
    assert qo.record_ticket_turn(row, facts, [1, 2, 3], [1]) == 0 and row["ticket_streak"] == 1
    assert qo.record_ticket_turn(row, facts, [1, 2, 3], [2]) == 1 and row["ticket_streak"] == 1
    assert qo.record_ticket_turn(row, facts, [1, 2, 3], [1, 3]) == 1 and "ticket_streak" not in row
    qo.restore_ticket_streak(row, 2)
    assert row["ticket_streak"] == 2
    qo.restore_ticket_streak(row, None)
    assert row["ticket_streak"] == 2
    qo.restore_ticket_streak(row, 0)
    assert "ticket_streak" not in row


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_run_pass_records_priority_raised_ignored(tmp_path):
    tmp_path.chmod(0o700)
    ready = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
             "ci_run_conclusion": "success", "review_state": "approved", "label_history": []}
    for raised, expected in (({"1": "bogus"}, [1]), ({"1": "ticket"}, None)):
        gate = SimpleNamespace(**{
            **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
            "candidates": lambda _, r=raised: {"ok": True, "pull_requests": [1], "head_refs": {"1": "task/1"},
                                               "labels": {"1": []}, "main_head_sha": BASE, "raised_priorities": r},
            "inspect": lambda *_: ready,
            "queue_status": lambda _, d, p: {"ok": True, "published": {str(k): [h or HEAD, t] for k, (t, h) in d.items()}},
        })
        store = QueueStore(tmp_path / f"q-{expected}.json", repositories=["example"])
        repo = qp.PassRepository("example", gate, qo.QueueRules("owner"), TurnRules(EvidenceRules(False)), sleep=lambda _: None)
        [summary] = qp.run_pass([repo], store, now=lambda: 100, clock=lambda: 100)
        assert summary.get("priority_raised_ignored") == expected


def test_starvation_protection_ten_tickets_and_one_normal():
    numbers = list(range(1, 12))
    seen = _run_loop(numbers, {n: READY for n in numbers}, raised={str(n): "ticket" for n in range(1, 11)})
    assert not seen.stopped and seen.order == [] and "ticket_streak" not in seen.row
    assert [c[1] for c in seen.calls if c[0] == "merge"] == [1, 2, 3, 11, 4, 5, 6, 7, 8, 9, 10]


@pytest.mark.parametrize(("start", "elected", "expected_saved", "expected_after"), [
    ({}, 1, 1, None), ({"ticket_streak": 2}, 1, 3, 2), ({"ticket_streak": 3}, 2, None, 3),
], ids=["ticket-from-zero", "ticket-from-two", "normal-from-three"])
def test_park_in_election_round_restores_ticket_streak(start, elected, expected_saved, expected_after):
    facts, row, saved = _facts([1, 2], raised={"1": "ticket"}), {"active": None, "parked": {}, **start}, []
    gate = _gate({"inspect": lambda _, pr: {**READY, "adds_nothing": True} if pr == elected else READY})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100,
                          TurnRules(EvidenceRules(False)), queued=[1, 2])
    def save():
        saved.append(deepcopy(row))
    assert not qs.elect_row(turn, row, facts, [1, 2], open_prs=frozenset([1, 2]), save=save)
    assert (row["active"]["pr"], turn.election.ticket_streak, saved[-1].get("ticket_streak")) == (
        elected, start.get("ticket_streak", 0), expected_saved)
    assert not qa.active_row(turn, row, facts, [1, 2], open_prs=frozenset([1, 2]), save=save)
    assert str(elected) in row["parked"]
    assert row.get("ticket_streak") == expected_after == saved[-1].get("ticket_streak")


def test_renovate_second_read_hold_restores_ticket_streak():
    ticket_facts = qo.ListingFacts({1}, set(), {}, {}, {1: TICKET, 2: NORMAL}, [], [], RULES, staging={})
    row, saved, reads = {"active": None, "parked": {}, "ticket_streak": 2}, [], iter(
        [READY, {**READY, "renovate_hold": "renovate_major"}])
    gate = _gate({"inspect": lambda _, pr: next(reads, READY),
                  "merge": lambda _, *a: {"ok": False, "code": "PR_RENOVATE_HOLD"},
                  "consent_preserved": lambda _, *a: False})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100,
                          TurnRules(EvidenceRules(False)), queued=[1, 2])
    def save():
        saved.append(deepcopy(row))
    assert not qs.elect_row(turn, row, ticket_facts, [1, 2], open_prs=frozenset([1, 2]), save=save)
    assert row["ticket_streak"] == 3
    assert not qa.active_row(turn, row, ticket_facts, [1, 2], open_prs=frozenset([1, 2]), save=save)
    assert (row["parked"]["1"]["reason"], row["ticket_streak"], saved[-1]["ticket_streak"]) == (
        "renovate_major", 2, 2)


def test_park_of_previous_pass_active_pr_does_not_restore_ticket_streak():
    row = {"active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 10},
           "parked": {}, "ticket_streak": 3}
    gate = _gate({"inspect": lambda _, pr: {**READY, "adds_nothing": True}})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100,
                          TurnRules(EvidenceRules(False)), queued=[1, 2])
    assert not qa.active_row(turn, row, _facts([1, 2], raised={"1": "ticket"}), [1, 2],
                             open_prs=frozenset([1, 2]), save=lambda: None)
    assert "1" in row["parked"] and row["ticket_streak"] == 3


def test_temporary_promotion_uses_listing_priority_for_ticket_streak():
    seen = _run_loop([1, 2], {1: READY, 2: READY}, raised={"1": "ticket"},
                     row={"ticket_streak": 2}, priorities={2: HIGH})
    assert not seen.stopped and "ticket_streak" not in seen.row
    assert [c[1] for c in seen.calls if c[0] == "merge"] == [2, 1]
    active = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 9999}
    preempted = _run_loop([1, 2, 3], {1: [{**READY, "review_state": "not_approved"}, READY], 2: READY, 3: READY},
                          raised={"2": "ticket"}, row={"active": active, "ticket_streak": 1}, priorities={2: HIGH})
    assert not preempted.stopped and preempted.saved[1]["active"]["pr"] == 2
    assert preempted.saved[1]["ticket_streak"] == 2


@pytest.mark.parametrize(("group", "raised", "labels", "start", "expected"), [
    ([1, 2], {"1": "ticket", "2": "ticket"}, {"1": [], "2": [], "3": []}, {}, 1),
    ([1, 2], {"1": "ticket", "2": "ticket"}, {"1": [], "2": [], "3": ["gate/hold"]}, {}, None),
    ([1, 2], {"1": "ticket"}, {"1": [], "2": [], "3": []}, {"ticket_streak": 2}, None),
    ([1, 2], {"1": "ticket", "2": "high"}, {"1": [], "2": [], "3": []}, {"ticket_streak": 1}, 2),
    ([1, 2], {"1": "ticket"}, {"1": [], "2": ["queue/low"], "3": []}, {"ticket_streak": 1}, 2),
    ([1, 2], {"1": "high"}, {"1": [], "2": ["queue/low"], "3": []}, {"ticket_streak": 2}, 2),
], ids=["two-tickets-normal-waits", "two-tickets-no-normal", "mixed-ticket-normal",
        "ticket-and-high", "ticket-and-low", "high-and-low"])
def test_opened_batch_counts_as_one_ticket_turn(group, raised, labels, start, expected):
    facts, row, saved = _facts([1, 2, 3], raised=raised, labels=labels), {"active": None, "parked": {}, **start}, []
    gate = _gate({"batch_open": _batch_open})
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: 100,
                          TurnRules(EvidenceRules(False), batching="coalesce"), queued=[1, 2, 3])
    assert not qc._open(turn, row, facts, [1, 2, 3], list(group), BASE, open_prs=frozenset([1, 2, 3]),
                        save=lambda: saved.append(deepcopy(row)))
    assert row.get("ticket_streak") == expected == saved[-1].get("ticket_streak")


def test_raised_high_priority_preempts_active_normal_pr():
    active = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 9999}
    seen = _run_loop([1, 2], {1: {**READY, "review_state": "not_approved"}, 2: READY},
                     raised={"2": "high"}, row={"active": active})
    assert not seen.stopped and [c[1] for c in seen.calls if c[0] == "merge"] == [2]


@pytest.mark.parametrize(("recovery", "expected"), [({1}, None), ({1, 2}, 1)],
                         ids=["non-recovery-normal-ignored", "recovery-normal-counted"])
def test_recovery_only_ticket_streak_counts_only_eligible_normal(recovery, expected):
    facts = qo.ListingFacts(set(), set(), {}, {}, {1: TICKET, 2: NORMAL}, [], [], RULES,
                            staging={}, recovery=recovery)
    row = {"active": None, "parked": {}}
    turn = RepositoryTurn("example", CheckedOperations(_gate({"inspect": lambda _, pr: READY})),
                          lambda: 100, TurnRules(EvidenceRules(False), batching="coalesce"),
                          base_red=True, queued=[1, 2])
    assert not qs.elect_row(turn, row, facts, [1, 2], open_prs=frozenset([1, 2]), save=lambda: None)
    assert row["active"]["pr"] == 1 and row.get("ticket_streak") == expected


@pytest.mark.parametrize(("raised", "group", "start", "elect", "expected"), [
    ({"1": "ticket", "2": "ticket"}, [1, 2], 0, True, 1),
    ({"2": "ticket", "3": "ticket"}, [2, 3], 2, True, 3),
    ({"1": "ticket", "2": "ticket"}, [1, 2], 1, False, 2),
], ids=["ticket", "normal", "prior"])
def test_opened_batch_replaces_same_round_election_ticket_streak(raised, group, start, elect, expected):
    facts, open_prs = _facts([1, 2, 3], raised=raised), frozenset([1, 2, 3])
    row = {"active": None, "parked": {}, **({"ticket_streak": start} if start else {})}
    turn = RepositoryTurn("example", CheckedOperations(_gate({"inspect": lambda *_: READY, "batch_open": _batch_open}), batching=True),
                          lambda: 100, TurnRules(EvidenceRules(False), batching="coalesce"), queued=[1, 2, 3])
    if elect:
        assert not qs.elect_row(turn, row, facts, [1, 2, 3], open_prs=open_prs, save=lambda: None)
    else:
        row["active"] = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 10}
    assert not qc._open(turn, row, facts, [1, 2, 3], group, BASE, open_prs=open_prs, save=lambda: None)
    assert turn.election is None and row.get("ticket_streak") == expected


def test_preemption_election_then_before_mark_batch_counts_once():
    reads = {1: {**READY, "review_state": "not_approved"}, 2: READY, 3: READY, 4: {**READY, "refresh_first": True}}
    facts, gate = _facts([1, 2, 3, 4], raised={"2": "ticket", "3": "ticket"}), _gate(
        {"inspect": lambda _, pr: reads[pr], "inspect_batch_candidate": lambda _, pr: reads[pr], "batch_open": _batch_open})
    row = {"active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 9999}, "parked": {}}
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=True), lambda: 10000,
                          TurnRules(EvidenceRules(True), batching="coalesce"), queued=[1, 2, 3, 4], base_head=BASE, priorities={2: HIGH})
    assert not qt.run_turns(turn, row, facts, [1, 2, 3, 4], frozenset(reads), lambda: None)
    assert [m["pr"] for m in row["batch"]["members"]] == [2, 3] and turn.election is None and row.get("ticket_streak") == 1
