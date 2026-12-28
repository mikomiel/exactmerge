"""Raised priorities from another program and ticket-turn streak helpers."""

from __future__ import annotations

import io
import json
import os
from types import SimpleNamespace

import pytest

from merge_guard import queue_order as qo
from merge_guard import queue_pass as qp
from merge_guard.operations import _OPERATIONS
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_state import QueueStore
from merge_guard.queue_turn import TurnRules

RULES = qo.QueueRules("Operator")
ADDED = {"queue/high": {"actor": "operator", "added": True}}
HIGH, TICKET, NORMAL, LOW = qo.PRIORITY_HIGH, qo.PRIORITY_TICKET, qo.PRIORITY_NORMAL, qo.PRIORITY_LOW
BASE, HEAD = "a" * 40, "b" * 40
PARK = {"reason": "stuck", "head": HEAD, "run": [None, None], "review": [None, None]}


def _facts(numbers, *, raised=None, labels=None, refs=None, drafts=None, events=None, rules=RULES):
    listed = {"head_refs": {str(n): f"task/{n}" for n in numbers} if refs is None else refs}
    for key, value in (("raised_priorities", raised), ("labels", labels),
                       ("drafts", drafts), ("queue_label_events", events)):
        if value is not None:
            listed[key] = value
    return qo.listing_facts(listed, list(numbers), rules)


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
