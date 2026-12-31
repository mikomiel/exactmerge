"""The hold rules: which hold parks what, when it ends, and how a consent moves or is lost."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from merge_guard import queue_holds as qh
from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_prepare import prepare_row
from merge_guard.queue_turn import RepositoryTurn, TurnRules

A, B, C = "a" * 40, "b" * 40, "c" * 40
STALE = "RENOVATE_CONSENT_STALE"
MAJOR, UNKNOWN = "renovate_major", "renovate_labels_unknown"
READ = {"ok": True, "head_sha": B, "base_sha": C, "ci_run_id": 5, "ci_run_attempt": 1}
FAILED = {"ok": False, "code": "EXAMPLE"}
ACTIVE = {"pr": 1, "head": A, "base": C, "run": [4, 1], "wait_since": 1}


def turn(read=READ, proof=False, marks=True):
    """A turn whose gate answers ``read`` and ``proof``, and the list of its calls."""
    calls = []

    def answer(name, value):
        def call(repository, *arguments):
            calls.append((name, *arguments))
            if isinstance(value, Exception):
                raise value
            return value
        return call

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail))
    gate.inspect, gate.consent_preserved = answer("inspect", read), answer("consent_preserved", proof)
    gate.mark_candidate = answer("mark_candidate", {"ok": True})
    return RepositoryTurn("example", CheckedOperations(gate), lambda: 9, TurnRules(EvidenceRules(marks))), calls


def park(reason, head=A, **extra):
    return {"reason": reason, "head": head, "run": [None, None], "review": [None, None], **extra}


def new_park(reason, head=B, run=(5, 1), **extra):
    return park(reason, head, base=C, since=9, **{"run": list(run), **extra})


def facts(labels, renovate=True):
    """What the listing says of one pull request. ``None`` is a label list that was not read."""
    listed = {"labels": {"1": labels}, "head_refs": {"1": "renovate/x" if renovate else "x"}}
    return listing_facts(listed, [1], QueueRules("owner"))


def apply(one, row, known):
    """Run the rules. Gives the stop, what still has a turn, and what was skipped."""
    left, queued, skipped = [1, 2], [2, 1], set()
    stop = qh.park_holds(one, row, left, queued, known, skipped=skipped)
    assert sorted(left) == sorted(queued)
    return stop, left, skipped


def row(parked=None, consent=None, active=None):
    made = {"active": copy.deepcopy(active), "parked": {} if parked is None else {"1": dict(parked)}}
    return {**made, "consented": {"1": list(consent)}} if consent else made


@pytest.mark.parametrize(("labels", "renovate", "before", "after", "reasons"), [
    # A hold with no park yet. The active one keeps its own evidence and needs no read.
    (["major"], True, row(), row(new_park(MAJOR)), ["RENOVATE_MAJOR"]),
    (["gate/hold"], False, row(), row(new_park("author_hold")), ["AUTHOR_HOLD"]),
    (None, False, row(), row(new_park("hold_labels_unknown")), ["HOLD_LABELS_UNKNOWN"]),
    (["premerge"], True, row(active=ACTIVE),
     {**row(new_park("renovate_premerge", A, (4, 1))), "clear_candidates": [1]}, ["RENOVATE_PREMERGE"]),
    # A hold on a parked one: only the reason of another hold changes.
    (["gate/hold"], True, row(park(MAJOR)), row(park("author_hold")), []),
    (["major"], True, row(park(UNKNOWN)), row(park(MAJOR)), []),
    (None, True, row(park(MAJOR)), row(park(MAJOR)), []),
    (None, False, row(park(MAJOR)), row(park(MAJOR)), []),
    (None, False, row(park("author_hold")), row(park("hold_labels_unknown")), []),
    (["major"], True, row(park("conflict")), row(park("conflict")), []),
    # Only a Renovate hold label withdraws a consent, also below the hold of the author.
    (["major"], True, row(park("conflict"), [A, MAJOR]), row(park("conflict")), []),
    (["major"], True, row(None, [A, MAJOR]), row(new_park(MAJOR)), ["RENOVATE_MAJOR"]),
    (["major", "gate/hold"], True, row(None, [A, MAJOR]), row(new_park("author_hold")), ["AUTHOR_HOLD"]),
    (["gate/hold"], True, row(None, [A, MAJOR]), row(new_park("author_hold"), [A, MAJOR]), ["AUTHOR_HOLD"]),
    (None, True, row(None, [A, MAJOR]), row(new_park(UNKNOWN), [A, MAJOR]), ["RENOVATE_LABELS_UNKNOWN"]),
    # The hold is gone. Only a removed Renovate label is a consent.
    ([], False, row(park("author_hold")), row(), []),
    ([], True, row(park("hold_labels_unknown")), row(), []),
    ([], True, row(park(UNKNOWN)), row(), []),
    ([], True, row(park("renovate_consent_missing")), row(park("renovate_consent_missing")), []),
    ([], False, row(park(MAJOR)), row(park(MAJOR)), []),
    ([], True, row(park("conflict")), row(park("conflict")), []),
    ([], True, row(park(MAJOR)), row(None, [B, MAJOR]), []),
    ([], True, row(park("renovate_premerge")), row(None, [B, "renovate_premerge"]), []),
    # The consent is for the head that the pull request still has.
    ([], True, row(park(UNKNOWN), [B, MAJOR]), row(None, [B, MAJOR]), []),
    ([], True, row(park("conflict"), [B, MAJOR]), row(park("conflict"), [B, MAJOR]), []),
])
def test_holds_and_consents(labels, renovate, before, after, reasons):
    one, _ = turn()
    assert apply(one, before, facts(labels, renovate)) == (False, [1, 2], set())
    assert before == after
    assert one.summary["results"] == [{"pr": 1, "outcome": "retained", "reason": r} for r in reasons]


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_one_that_left_the_queue_changes_nothing(state):
    for made in (lambda: row(park(MAJOR)), lambda: row(None, [A, MAJOR])):
        (one, calls), before = turn({**READ, "pr_state": state}), made()
        assert apply(one, before, facts([])) == (False, [1, 2], set())
        assert before == made() and calls == [("inspect", 1)]


@pytest.mark.parametrize("state", ["closed", "merged"])
@pytest.mark.parametrize("commits", [{}, {"head_sha": B}, {"base_sha": C}, {"head_sha": "short", "base_sha": C}], ids=str)
def test_a_held_one_that_left_the_queue_without_its_commits_gets_no_park(state, commits):
    for labels, before in ((["gate/hold"], row()), (["major"], row(None, [A, MAJOR]))):
        one, _ = turn({"ok": True, "pr_state": state, **commits})
        assert apply(one, before, facts(labels)) == (False, [2], set())
        assert before == row() and one.summary["results"] == []


@pytest.mark.parametrize(("parked", "proof", "after", "asked"), [
    (None, True, row(None, [B, MAJOR]), True),
    (park(MAJOR, code=STALE), True, row(None, [B, MAJOR]), True),
    (park("conflict"), True, row(park("conflict"), [B, MAJOR]), True),
    (None, False, None, True),
    (None, 1, None, True),
    (None, OperationRefused("EXAMPLE"), None, True),
    (park(MAJOR, B), False, None, True),  # a park without the code did not try yet
    (park(MAJOR, B, code=STALE), True, row(park(MAJOR, B, code=STALE), [A, MAJOR]), False),
    # The one try belongs to the reason of the consent.
    (park("renovate_premerge", B, code=STALE), True, row(None, [B, MAJOR]), True),
    (park("renovate_consent_missing"), True, row(None, [B, MAJOR]), True),
])
def test_another_head_needs_a_proof(caplog, parked, proof, after, asked):
    caplog.set_level("INFO")
    (one, calls), before = turn(proof=proof), row(parked, [A, MAJOR])
    assert apply(one, before, facts([])) == (False, [1, 2], set())
    assert before == (after or row(new_park(MAJOR, claim_sha=None, code=STALE), [A, MAJOR]))
    assert (("consent_preserved", 1, A, B, C) in calls) is asked
    assert one.summary["results"] == ([] if after else [
        {"pr": 1, "outcome": "retained", "reason": STALE, "code": "RENOVATE_MAJOR"}])
    text = f"automerge: renovate consent preserved example#1 {A} -> {B} basis=clean_refresh"
    if isinstance(proof, OperationRefused):
        text = "automerge: renovate consent not proven example#1 EXAMPLE"
    assert caplog.messages == ([text] if asked and (proof is True or isinstance(proof, OperationRefused)) else [])


@pytest.mark.parametrize("error", [OSError, ValueError, Unusable])
def test_an_unexpected_error_of_the_proof_ends_the_pass_and_leaves_the_try(error):
    before = row(None, [A, MAJOR])
    with pytest.raises(error):
        apply(turn(proof=error("example"))[0], before, facts([]))
    assert before == row(None, [A, MAJOR])


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize("sha", ["head_sha", "base_sha"])
@pytest.mark.parametrize("value", [None, "short", "B" * 40])
def test_no_proof_is_asked_for_a_malformed_sha(sha, value):
    (one, calls), before = turn({**READ, sha: value}, proof=True), row(None, [A, MAJOR])
    assert apply(one, before, facts([]))[0] is False
    assert (before["parked"]["1"]["code"], calls) == (STALE, [("inspect", 1)])


def test_a_new_consent_is_not_read_again():
    one, calls = turn()
    apply(one, row(park(MAJOR)), facts([]))
    assert calls == [("inspect", 1)]


def test_a_damaged_consent_fails_the_pass_also_without_a_turn():
    with pytest.raises(TypeError):
        apply(turn()[0], {"active": None, "parked": {}, "consented": {"1": None}}, facts([], renovate=False))


def test_the_consent_is_withdrawn_before_a_damaged_mark_list_fails():
    before = {**row(None, [A, MAJOR], ACTIVE), "clear_candidates": 7}
    with pytest.raises(TypeError):
        apply(turn()[0], before, facts(["premerge"]))
    assert "consented" not in before


@pytest.mark.usefixtures("unchecked_reads")
@pytest.mark.parametrize(("read", "clears"), [({**READ, "merge_candidate": True}, [1]), (READ, None)])
def test_a_malformed_head_proves_nothing_and_ends_the_active_turn(read, clears):
    one, calls = turn({**read, "head_sha": "short"}, proof=True)
    assert apply(one, before := row(None, [A, MAJOR], ACTIVE), facts([]))[0] is False
    assert (before["active"], before["parked"]["1"]["code"]) == (None, STALE)
    assert (before.get("clear_candidates"), calls) == (clears, [("inspect", 1)])


@pytest.mark.parametrize(("labels", "before", "after"), [
    ([], row(park(MAJOR)), row(park(MAJOR))),
    ([], row(None, [A, MAJOR], ACTIVE), row(None, [A, MAJOR])),
    (["gate/hold"], row(None, [A, MAJOR]), row(None, [A, MAJOR])),
    (["major"], row(None, [A, MAJOR]), row({**park(MAJOR), "since": 9})),
    (["major"], row(), row({**park(MAJOR, "0" * 40), "since": 9})),
])
def test_an_unread_pull_request_gets_no_turn(labels, before, after):
    one, stopped, unchanged = turn(FAILED)[0], copy.deepcopy(before), copy.deepcopy(before)
    assert apply(one, before, facts(labels)) == (False, [2], {1})
    assert before == after and one.summary["results"][0]["reason"] == "EXAMPLE"
    # After a stop code nothing more is changed.
    assert apply(turn({**FAILED, "code": "INTERNAL_ERROR"})[0], stopped, facts(labels)) == (True, [1, 2], set())
    assert stopped == unchanged


@pytest.mark.usefixtures("unchecked_reads")
def test_a_consent_needs_a_whole_head_and_a_renovate_listing(caplog):
    caplog.set_level("INFO")
    apply(turn({**READ, "hold_removed_by": "owner"})[0], row(park(MAJOR)), facts([]))
    assert caplog.messages == [f"automerge: renovate consent example#1 {MAJOR} on {B} removed_by=owner"]
    one = turn({"ok": True, "head_sha": "short"})[0]
    assert apply(one, before := row(park(MAJOR)), facts([])) == (False, [2], {1}) and before == row(park(MAJOR))
    assert one.summary["results"][0]["reason"] == "INSPECT_FAILED"
    one, calls = turn()
    before, left = row(None, [A, MAJOR]), [1, 2]
    assert qh.park_holds(one, before, left, [2, 1], facts([], renovate=False)) is False
    assert before == row(None, [A, MAJOR]) and (left, calls) == ([2], [])


def test_a_label_withdraws_the_consent_of_one_without_a_turn():
    for labels, kept in ((["major", "gate/hold"], False), (["gate/hold"], True)):
        before = row(None, [A, MAJOR])
        assert qh.park_holds(turn()[0], before, [2], [2], facts(labels)) is False
        assert ("consented" in before) is kept


def test_a_mark_is_noted_once_and_only_when_it_can_be_there():
    made = row()
    qh.queue_candidate_clear(turn(marks=False)[0], made, 1)
    qh.queue_candidate_clear(turn()[0], made, 1, {})
    assert made == row()
    for inspected in ({"merge_candidate": True}, None):
        qh.queue_candidate_clear(turn()[0], made, 1, inspected)
        assert made["clear_candidates"] == [1]  # the first call notes it, the second adds nothing


def test_the_steps_of_the_rules_run_in_a_fixed_order():
    """A removed label, an older consent with a new head and a new hold."""
    labels, heads = {"1": [], "2": [], "3": ["gate/hold"]}, {"1": "renovate/a", "2": "renovate/b", "3": "x"}
    known = listing_facts({"labels": labels, "head_refs": heads}, [1, 2, 3], QueueRules("owner"))
    one, calls = turn()
    before = {"active": None, "parked": {"1": park(MAJOR)}, "consented": {"2": [A, MAJOR]}}
    assert qh.park_holds(one, before, [1, 2, 3], [1, 2, 3], known) is False
    assert calls == [("inspect", 1), ("inspect", 2), ("consent_preserved", 2, A, B, C), ("inspect", 3)]
    assert one.summary["results"] == [
        {"pr": 2, "outcome": "retained", "reason": STALE, "code": "RENOVATE_MAJOR"},
        {"pr": 3, "outcome": "retained", "reason": "AUTHOR_HOLD"}]


def test_prepare_row_clears_the_mark_of_a_newly_held_active_one_in_the_same_run():
    one, calls = turn()
    assert prepare_row(one, before := row(active=ACTIVE), facts(["major"]), [1],
                       open_prs={1}, save=lambda: None) is False
    assert calls == [("mark_candidate", 1, False)]
    assert before == row(new_park(MAJOR, A, (4, 1)))


def test_prepare_row_drops_a_departed_park_before_the_holds_can_take_a_consent():
    # A draft is in the listing, so its labels are read, but it can get no turn.
    listed = {"labels": {"1": [], "9": []}, "head_refs": {"9": "renovate/x"}}
    known = listing_facts(listed, [1, 9], QueueRules("owner"))
    before = {"active": None, "parked": {"9": park(MAJOR)}}
    assert prepare_row(turn()[0], before, known, [1], open_prs={1, 9}, save=lambda: None) is False
    assert before == row()


def test_prepare_row_gives_the_order_and_what_was_skipped():
    listed = {"labels": {"1": [], "2": ["renovate", "major"], "3": ["renovate"]}}
    one, numbers, saved = turn(FAILED)[0], [1, 2, 3], []
    known = listing_facts(listed, numbers, QueueRules("owner"))
    assert prepare_row(one, {**row(), "agent_streak": 3}, known, numbers,
                       open_prs={1, 2, 3}, save=lambda: saved.append(1)) is False
    assert (one.queued, one.skipped, numbers, len(saved)) == ([3, 1], {2}, [1, 3], 1)
    one = turn({**FAILED, "code": "INTERNAL_ERROR"})[0]
    assert prepare_row(one, row(), facts(["major"]), [1], open_prs={1}, save=pytest.fail) is True
