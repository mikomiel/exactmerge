"""A red base branch: only a proven recovery pull request gets a turn, and it needs its own evidence."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_rehearsal import STEPS
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

HEAD, BASE, OLD, LABEL = "a" * 40, "b" * 40, "c" * 40, "example/repair"
READY = {"ok": True, "head_sha": HEAD, "base_sha": BASE, "pr_state": "open", "review_state": "approved", "label_history": [],
         "ci_state": "green", "ci_run_conclusion": "success", "ci_run_id": 7, "ci_run_attempt": 1}
ACTIVE = {"head": HEAD, "base": BASE, "run": [7, 1], "wait_since": 1, "started": True}
PARK = {"reason": "ci_failed", "head": OLD, "base": BASE, "run": [6, 1], "review": [None, None], "since": 1}
ADDED = {"actor": "Owner", "added": True}
RED, LIMIT = {"ok": False, "code": "RERUN_NOT_LOST"}, "RERUN_LIMIT_REACHED"


def run(answer=RED, *, events=None, labels=None, label=LABEL, batching="coalesce", row=None, reads=None,
        head=BASE, numbers=(1, 2, 3), marks=False, merge=None, **listed):
    """One turn of all steps. Number 1 is ready and high. ``events`` are those of the recovery label."""
    calls, saved = [], []

    def called(name, result):
        def operation(_, *given):
            calls.append((name, *given))
            if isinstance(result, Exception):
                raise result
            return result
        return operation

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, lambda *_: pytest.fail("not expected")))  # a refresh fails the test
    gate.rerun_lost_main = None if answer is None else called("rerun_lost_main", answer)
    gate.inspect = lambda _, pr: calls.append(("inspect", pr)) or {**READY, **(reads or {}).get(pr, {})}
    gate.mark_candidate = called("mark_candidate", {"ok": True})
    gate.merge = called("merge", merge or {"ok": False, "code": "EXAMPLE"})  # refused, so the elected one stays
    gate.queue_status = lambda _, texts, published: calls.append(("queue_status", sorted(texts))) or {"ok": True, "published": {}}
    events = {2: ADDED} if events is None else events
    names = {n: [LABEL] for n in events} | {1: ["queue/high"]} | (labels or {})
    listed = {"main_head_sha": head, "head_refs": {str(n): "task/x" for n in numbers},
              "labels": {str(n): names.get(n, []) for n in numbers},
              "queue_label_events": {"1": {"queue/high": ADDED}, **{str(n): {LABEL: event} for n, event in events.items()}}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", recovery_label=label))
    row = {"active": None, "parked": {}, **deepcopy(row or {})}
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100, TurnRules(EvidenceRules(marks), batching=batching))
    order = sorted(numbers, key=facts.priorities.get)
    stopped = any(step(turn, row, facts, order, open_prs=frozenset(numbers), save=lambda: saved.append(deepcopy(row)))
                  for step in STEPS)
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    assert stopped or not turn.queued or calls[-1][0] == "queue_status"  # the texts are published in each case
    return SimpleNamespace(row=row, turn=turn, facts=facts, calls=calls, saved=saved, pr=(row["active"] or {}).get("pr"),
                           read=[call[1] for call in calls if call[0] == "inspect"], texts=calls[-1][1])


def test_only_the_proven_recovery_is_read_and_elected():
    one = run()
    assert (one.pr, one.read, one.texts, one.turn.ended) == (2, [2, 2], [1, 2, 3], False)
    assert [call for call in one.calls if call[0] == "merge"] == [("merge", 2, HEAD, BASE)]
    assert run(RED, events={2: ADDED, 3: ADDED}, reads={2: {"review_state": None}}, labels={3: [LABEL, "queue/low"]}).pr == 3
    assert "normal_streak" not in one.row  # it takes no slot of a normal one


NOT_PROVEN = {
    "no-event": None, "removed": {**ADDED, "added": False}, "not-true": {**ADDED, "added": 1}, "no-added": {"actor": "owner"},
    "other-account": {**ADDED, "actor": "bot"}, "longer-name": {**ADDED, "actor": "owner2"}, "no-actor": {"added": True},
    "actor-type": {**ADDED, "actor": ["owner"]}, "text": "owner", "list": [ADDED], "true": True}


@pytest.mark.parametrize("active", [None, 2], ids=["free", "active"])
@pytest.mark.parametrize("options", [
    *[pytest.param({"events": {2: event}}, id=name) for name, event in NOT_PROVEN.items()],
    pytest.param({"events": {}, "labels": {2: [LABEL]}}, id="no-events-of-it"),
    pytest.param({"queue_label_events": None}, id="events-absent"),
    pytest.param({"queue_label_events": [ADDED]}, id="events-damaged"),
    pytest.param({"queue_label_events": {"2": {"queue/high": ADDED}}}, id="event-of-another-label"),
    pytest.param({"labels": {2: []}}, id="label-gone"),
    pytest.param({"labels": {2: ["queue/high"]}}, id="another-label"),
    *[pytest.param({"label": label}, id=f"label-{label!r}") for label in (None, "")],
])
def test_without_a_proof_nobody_gets_the_turn(options, active):
    one = run(row={"active": active and {"pr": active, **ACTIVE}}, **options)
    assert (one.facts.recovery, one.pr, one.read, one.turn.election) == (set(), None, [], None)
    assert one.turn.ended is (active is None) and one.texts == [1, 2, 3]
    assert (one.turn.summary["results"], one.row["parked"]) == ([], {})


@pytest.mark.parametrize("options", [
    {"drafts": [2]}, {"labels": {2: [LABEL, "gate/hold"]}}, {"row": {"parked": {"2": PARK}}}, {"numbers": (1, 3)},
], ids=["draft", "held", "parked", "closed"])
def test_a_recovery_that_cannot_wait_ends_the_turn(options):
    one = run(**options)
    assert (one.pr, one.turn.ended, one.turn.election) == (None, True, None) and 1 not in one.read


def test_the_election_alone_does_not_count_a_held_one():
    facts = listing_facts({"head_refs": {}, "labels": {"2": [LABEL, "gate/hold"]}, "queue_label_events": {"2": {LABEL: ADDED}}},
                          [2], QueueRules("owner", recovery_label=LABEL))
    turn = RepositoryTurn("example", None, lambda: 5, TurnRules(batching="coalesce"), base_red=True)
    assert elect_row(turn, {"active": None, "parked": {}}, facts, [2], open_prs=(2,), save=pytest.fail) is False
    assert turn.ended and facts.recovery == {2}


def test_a_parked_recovery_is_read_only_beside_a_waiting_one():
    one = run(events={2: ADDED, 3: ADDED}, row={"parked": {"3": PARK}}, reads={2: {"review_state": None}})
    assert (one.pr, one.read) == (2, [2])  # the waiting one goes first, whatever its evidence


@pytest.mark.parametrize("read", [
    {}, {"review_state": None}, {"ci_state": "pending", "ci_run_conclusion": None}, {"ci_state": "red", "ci_run_conclusion": "failure"},
    {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, {"queue_hold": True}, {"pr_state": "closed"},
    {"ci_state": "pending", "ci_run_conclusion": "failure", "blocking_reason": "CI_BASE_STALE"},
    {"mergeable": False, "blocking_reason": "PR_NOT_MERGEABLE"}, {"ok": False, "code": "EXAMPLE"}, {"ok": False, "code": "INTERNAL_ERROR"},
], ids=["ready", "no-review", "ci-pending", "ci-failed", "change", "hold", "closed", "stale-failed", "conflict", "unread", "stop"])
@pytest.mark.parametrize("active", [None, {"pr": 2, **ACTIVE}], ids=["free", "active"])
def test_a_recovery_needs_the_same_evidence_as_on_a_green_base(read, active):
    # On a green base 'coalesce' also scans for a batch, so the green side runs 'drain': the same election, no scan.
    red, green = (run(answer, reads={2: read}, row={"active": active}, numbers=(2,), batching=batching)
                  for answer, batching in ((RED, "coalesce"), ({"ok": False, "code": "RERUN_NOT_RED"}, "drain")))
    assert (red.turn.base_red, green.turn.base_red) == (True, False)
    for one in (red, green):
        one.row.pop("normal_streak", None)
        one.row.pop("agent_streak", None)
    assert (red.row, red.turn.summary, red.calls) == (green.row, green.turn.summary, green.calls)


@pytest.mark.parametrize("marks", [True, False])
def test_another_active_one_loses_the_turn_unread_and_keeps_its_place(marks):
    one = run(row={"active": {"pr": 1, **ACTIVE}}, marks=marks, merge={"ok": True})
    assert "merge" not in [call[0] for call in one.calls]
    assert (one.pr, one.read, one.texts, one.row["parked"]) == (None, [], [1, 2, 3], {})
    assert (("mark_candidate", 1, False) in one.calls) is marks
    assert [saved["active"] is None for saved in one.saved] == [False, True, True]  # before the texts are written
    assert run(row=one.row).pr == 2  # the next run gives the turn to the recovery


@pytest.mark.parametrize("batching", ["off", "drain", "coalesce"])
def test_only_coalesce_obeys_a_red_base(batching):
    one, kept = run(batching=batching), run(batching=batching, row={"active": {"pr": 1, **ACTIVE}})
    assert one.turn.base_red and (one.pr, kept.pr) == ((2, None) if batching == "coalesce" else (1, 1))


STORED = {"main_rerun_checked": [BASE, LIMIT]}


@pytest.mark.parametrize(("answer", "row", "head", "red"), [
    *[({"ok": False, "code": code}, {}, BASE, True) for code in ("RERUN_NOT_LOST", LIMIT)],
    ({"ok": True, "code": "RERUN_STARTED"}, {}, BASE, True), (RED, {}, None, True), (RED, STORED, OLD, True),
    # A stored limit of this head stays until a green answer.
    *[(answer, STORED, BASE, True) for answer in (None, OSError(), {"ok": 1}, {"ok": False, "code": "RERUN_RUN_ACTIVE"})],
    ({"ok": False, "code": "RERUN_NOT_RED", "settled": True}, STORED, BASE, False),
    # An unknown answer is not red.
    *[(answer, {}, BASE, False) for answer in (
        None, OSError(), [], {"ok": 1}, {"ok": False, "code": "RERUN_RUN_ACTIVE"}, {"ok": False, "code": "EXAMPLE"},
        {"ok": True}, {"ok": True, "code": ["RERUN_STARTED"]})],
    *[(OSError(), STORED, head, False) for head in (OLD, None, "x")],
    (RED, {"main_rerun_checked": [BASE, "RERUN_NOT_RED"]}, BASE, False),
])
def test_when_the_base_is_red(answer, row, head, red):
    one = run(answer, row=row, head=head)
    assert (one.turn.base_red, one.pr) == (red, 2 if red else 1)
