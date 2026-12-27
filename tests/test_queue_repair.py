"""The repair of a waiting claim: one read and one refresh for each turn, and never one that a person or a batch owns."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_queue_rehearsal as rehearsal
from test_queue_coalesce import (
    ACTIVE,
    BASE,
    BRANCH,
    HEAD,
    OTHER,
    PARK,
    UNREADY,
    logged,
    opened,
    refused,
)
from test_queue_low import DONE, OUTDATED

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.queue_coalesce import repair_row
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import RepositoryTurn, TurnRules

CLAIM = {**UNREADY, **OUTDATED}
BATCH = {"pr": 99, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "members": opened([1, 2])["members"],
         "run": [None, None], "wait_since": 1, "rerun_used": False}
LOST = {"outcome": "retained", "reason": "PR_CLAIM_UNAVAILABLE", "claim_error": "PR_CLAIM_OUTDATED_HEAD"}


def repair(answer=DONE, *, reads=None, row=None, active=ACTIVE, numbers=(1, 2, 3), batching="coalesce", withheld=(), stop=False, decision=None,
           turn=None, **listed):
    """The step alone, after the others. Each waiting pull request has an outdated claim, unless ``reads`` has its answer."""
    calls, saved = [], []

    def refresh(*arguments):
        calls.append(("refresh", *arguments[1:]))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def read(_, pr):
        calls.append(pr)
        return (reads or {}).get(pr, CLAIM)

    gate = SimpleNamespace(**{**dict.fromkeys(_OPERATIONS, pytest.fail), "refresh": refresh, "inspect_batch_candidate": read})
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {}, **listed}, list(numbers), QueueRules("owner"))
    row = deepcopy({"active": active, "parked": {}, **(row or {})})
    turn = RepositoryTurn("example", CheckedOperations(gate), lambda: 100, TurnRules(batching=batching), queued=list(numbers), withheld={*withheld},
                          batch_decision=decision, **(turn or {}))
    turn.summary["authority_integrity_failed"] = stop
    stopped = repair_row(turn, row, facts, [], open_prs=frozenset(numbers), save=lambda: saved.append(deepcopy(row)))
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    return SimpleNamespace(calls=calls, row=row, saved=saved, turn=turn, stopped=stopped, results=turn.summary["results"], error=turn.summary.get("error"))


@pytest.mark.parametrize(("options", "pr"), [({}, 2), ({"active": None, "row": {"batch": BATCH}}, 3), ({"turn": {"ended": True}}, 2)], ids=["active", "batch", "ended"])
def test_a_claim_is_renewed_behind_the_one_with_the_turn(caplog, options, pr):
    caplog.set_level(logging.INFO)
    seen = repair(**options)
    assert seen.calls == [pr, ("refresh", pr, HEAD, BASE)] and seen.turn.refreshed and not seen.stopped
    assert (seen.results, seen.row["review_ahead"], seen.row["parked"]) == ([{"pr": pr, "outcome": "refreshed", "head_sha": OTHER}], pr, {})
    assert logged(caplog) == [{"event": "refresh_ahead", "repository": "example", "pr": pr, "point": "queued", "old_head": HEAD, "head": OTHER, "base_sha": BASE, "code": None}]
    assert repair({"ok": True}, **options).results == [{"pr": pr, "outcome": "refreshed"}]


@pytest.mark.parametrize("options", [
    {"active": None}, {"batching": "off"}, {"batching": "drain"}, {"head_refs": None}, {"turn": {"base_red": True}}, {"turn": {"refreshed": True}}, {"stop": True},
    {"numbers": (1,)}, {"active": None, "row": {"batch": BATCH}, "numbers": (1, 2)}, {"active": None, "row": {"batch": BATCH}, "numbers": (1, 99)}, {"row": {"pending_splits": [[2], [3]]}}, {"drafts": [2, 3]},
    {"labels": {"1": [], "2": ["gate/hold"], "3": ["gate/hold"]}}, {"withheld": (2, 3)}, {"row": {"parked": {"2": PARK, "3": PARK}}, "head_shas": {"2": HEAD}},
], ids=["free-turn", "off", "drain", "unread-branches", "red-base", "refresh-used", "stopped", "active", "members", "staging", "suspects", "drafts", "holds", "low", "parked"])
def test_nothing_is_read_when_the_queue_must_not_act(options):
    seen = repair(**options)
    assert (seen.calls, seen.saved, seen.results, seen.stopped, "review_ahead" in seen.row) == ([], [], [], False, False)


@pytest.mark.parametrize("read", [
    UNREADY, {**UNREADY, "refresh_first": True}, {**CLAIM, "queue_hold": True}, {**CLAIM, "mergeable": False}, {**CLAIM, "claim_error": "PR_CLAIM_MISSING"},
    {**CLAIM, "claim_error": []}, {**CLAIM, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, {**CLAIM, **refused("X")}], ids=str)
def test_a_read_that_shows_no_claim_to_renew_costs_only_the_read(read):
    seen = repair(reads={2: read})
    assert (seen.calls, seen.results, seen.row["review_ahead"], seen.turn.refreshed) == ([2], [], 2, False)


@pytest.mark.parametrize("more", [{"mergeable": False}, {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}], ids=str)
def test_an_outdated_claim_with_refresh_first_is_renewed_also_with_an_obstacle(more):
    seen = repair(reads={2: {**CLAIM, "refresh_first": True, **more}})
    assert (seen.calls[0], len(seen.calls), seen.turn.refreshed) == (2, 2, True)


def test_one_read_for_each_turn_goes_round_by_number():
    place, asked = {}, []
    for _ in range(5):  # number 9 is first in the queue, and 5 is the active one
        seen = repair(refused("EXAMPLE"), row=place, numbers=(9, 3, 5, 7), active={**ACTIVE, "pr": 5})
        asked += seen.calls[:1]
        assert len(seen.calls) == 2 and seen.results == [{"pr": asked[-1], "outcome": "retained", "reason": "EXAMPLE"}]
        place = {"review_ahead": seen.row["review_ahead"]}
    assert asked == [3, 7, 9, 3, 7]


@pytest.mark.parametrize("raises", [False, True], ids=["answer", "raised"])
@pytest.mark.parametrize("code", ["PR_REFRESH_NOT_ELIGIBLE", "PR_CLAIM_UNAVAILABLE", "PR_REFRESH_CONFLICT", "GATE_LOCK_BUSY"])
def test_only_a_claim_that_the_gate_cannot_renew_is_parked(code, raises):
    seen, lost = repair(OperationRefused(code) if raises else refused(code)), code in ("PR_REFRESH_NOT_ELIGIBLE", "PR_CLAIM_UNAVAILABLE")
    assert seen.results == [{"pr": 2, **({**LOST, "refresh_refused": code} if lost else {"outcome": "retained", "reason": code})}]
    assert {pr: (park["reason"], park["head"]) for pr, park in seen.row["parked"].items()} == ({"2": ("claim_unavailable", HEAD)} if lost else {})
    assert (seen.saved, seen.stopped, seen.error) == ([seen.row] if lost else [], False, None)


def test_a_raised_refusal_keeps_its_claim_error():
    raised = {code: repair(OperationRefused(code, claim_error="PR_CLAIM_MISSING")).results for code in ("EXAMPLE", "PR_CLAIM_UNAVAILABLE")}
    assert raised["EXAMPLE"] == [{"pr": 2, "outcome": "retained", "reason": "EXAMPLE", "claim_error": "PR_CLAIM_MISSING"}]
    assert raised["PR_CLAIM_UNAVAILABLE"] == [{"pr": 2, **LOST, "refresh_refused": "PR_CLAIM_UNAVAILABLE"}]
    assert "claim_error" not in repair({**refused("EXAMPLE"), "claim_error": "PR_CLAIM_MISSING"}).results[0]


@pytest.mark.parametrize(("answer", "read", "reason"), [
    (OSError("lost"), CLAIM, "CANDIDATE_ERROR:OSError"), ({"ok": 1}, CLAIM, "CANDIDATE_ERROR:Unusable"), (DONE, {**CLAIM, "head_sha": None}, "CANDIDATE_ERROR:Unusable")], ids=str)
@pytest.mark.usefixtures("unchecked_reads")
def test_an_error_is_only_a_result(answer, read, reason):
    seen = repair(answer, reads={2: read})
    assert (seen.results, seen.row["parked"], seen.stopped, seen.turn.refreshed) == ([{"pr": 2, "outcome": "retained", "reason": reason}], {}, False, True)


@pytest.mark.parametrize("decision", [None, {"reason": None}])
def test_a_stop_code_ends_the_pass_and_parks_nothing(decision):
    read = repair(reads={2: refused("INTERNAL_ERROR")}, decision=deepcopy(decision))
    assert (read.calls, read.stopped, read.error) == ([2], True, "INTERNAL_ERROR")
    assert read.turn.batch_decision == (decision and {"reason": "INTERNAL_ERROR"})
    write = repair(refused("INTERNAL_ERROR"), decision=deepcopy(decision))
    assert (write.stopped, write.row["parked"], write.turn.batch_decision) == (True, {}, decision)
    for seen in (read, write):
        assert seen.results == [{"pr": 2, "outcome": "retained", "reason": "INTERNAL_ERROR", "authority_integrity_failed": True}]
    with pytest.raises(QueueStateError):
        repair(QueueStateError("X"))


@pytest.mark.skipif(rehearsal.os.name != "posix", reason="POSIX file modes")
@pytest.mark.parametrize(("code", "text"), [
    ("PR_REFRESH_NOT_ELIGIBLE", "queue=parked reason=claim_unavailable owner=author pos=-"), ("EXAMPLE", "queue=eligible reason=- owner=queue pos=2"), ("INTERNAL_ERROR", None)])
def test_a_batch_that_waits_and_the_text_of_the_same_run(tmp_path, capsys, code, text):
    """The whole command: the batch ends the turn, then comes one read, one refresh and the texts."""
    listing = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": "a" * 40}
    waits = {"ok": True, "pr_state": "open", "head_sha": "b" * 40, "base_sha": "a" * 40, "ci_state": "pending"}
    answers = {"ok": True, "inspect": {"9": waits, "2": CLAIM}, "refresh": {"2": refused(code)}}
    row = {"active": None, "parked": {}, "batch": rehearsal.BATCH}
    report = rehearsal.run(tmp_path, capsys, answers, listing, row, ("--batching", "coalesce"))[1]
    assert [item["reason"] for item in report["results"]] == ["BATCH_WAIT", {"PR_REFRESH_NOT_ELIGIBLE": "PR_CLAIM_UNAVAILABLE"}.get(code, code)]
    write, *status = report["operations"]
    assert write == {"operation": "refresh", "pr": 2, "expected_head": HEAD, "expected_base": BASE}
    assert [item["descriptions"]["2"][0] for item in status] == ([text] if text else [])
    assert (report["stopped"], json.loads(report["messages"][-1].split("batch_event ")[1])["point"]) == (text is None, "queued")
    assert rehearsal.run(tmp_path, capsys, answers, listing, row)[1]["operations"][0]["operation"] == "queue_status"


@pytest.mark.skipif(rehearsal.os.name != "posix", reason="POSIX file modes")
def test_the_active_one_gets_the_refresh_first(tmp_path, capsys):
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "main_head_sha": BASE}
    answers = {"ok": True, "inspect": {"1": CLAIM, "2": CLAIM}, "refresh": {"1": DONE, "2": DONE}}
    report = rehearsal.run(tmp_path, capsys, answers, listing, {"active": ACTIVE, "parked": {}}, ("--batching", "coalesce"))[1]
    assert [item["pr"] for item in report["operations"] if item["operation"] == "refresh"] == [1]
    assert "review_ahead" not in report["after"]
