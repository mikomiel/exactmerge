"""A read that the queue cannot use is a failed read, and a good one stays as it is."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from merge_guard.operations import OperationRefused
from merge_guard.queue_land import land
from merge_guard.queue_turn import RepositoryTurn, failure_record, usable_read

GOOD = {"ok": True, "pr_state": "open", "head_sha": "a" * 40, "base_sha": "b" * 40, "blocking_reason": None}
UNUSABLE = {"ok": False, "code": "INSPECT_UNUSABLE"}


@pytest.mark.parametrize("answer", [
    GOOD, {**GOOD, "pr_state": "draft"}, {**GOOD, "label_history": ["x"]},
    *[{"ok": True, "pr_state": state} for state in ("merged", "closed")],
    *[{**GOOD, "pr_state": state, "head_sha": None, "base_sha": None} for state in ("merged", "closed")],
    {**GOOD, "ci_run_id": 7, "ci_run_attempt": 2, "latest_delegated_review_id": 1, "claim_sha": "d" * 64},
    {**GOOD, "ci_run_id": 7, "ci_run_attempt": None, "latest_delegated_review_id": None, "claim_sha": None},
    {**GOOD, "ci_run_id": None, "ci_run_attempt": 1},
    {"ok": False, "code": "EXAMPLE", "ci_state": []}], ids=str)
def test_a_good_answer_stays_as_it_is(answer):
    assert usable_read(answer) == answer


@pytest.mark.parametrize("change", [
    *[{key: value} for key in ("head_sha", "base_sha") for value in (None, "", "x", "a" * 39, "A" * 40, 7, ["a" * 40])],
    {"pr_state": "draft", "head_sha": None}, {"pr_state": None, "base_sha": None},
    *[{key: value} for key in ("pr_state", "blocking_reason", "ci_run_conclusion", "ci_reason", "ci_state", "claim_error")
      for value in ([], {})],
    {"pr_state": "merged", "ci_state": []},
    *[{"ci_run_id": value} for value in ("7", 0, True, 1.0, [7])],
    {"ci_run_id": 7, "ci_run_attempt": "1"}, {"ci_run_id": 7, "ci_run_attempt": 0},
    *[{"latest_delegated_review_id": value} for value in ("5", 0, True, [5])],
    *[{"claim_sha": value} for value in ("", "d" * 63, "D" * 64, 7, ["d" * 64])],
    *[{"pr_state": state, key: "x"} for state in ("merged", "closed")
      for key in ("ci_run_id", "latest_delegated_review_id", "claim_sha")]], ids=str)
def test_a_damaged_answer_is_a_failed_read(change):
    assert usable_read({**GOOD, **change}) == UNUSABLE


def turn_that_reads(answer):
    gate = SimpleNamespace(inspect=lambda *_: answer, inspect_batch_candidate=lambda *_: answer)
    return RepositoryTurn("example", gate, lambda: 0)


def test_every_read_of_a_turn_is_checked():
    turn = turn_that_reads({**GOOD, "head_sha": None})
    assert turn.inspect(1) == turn.inspect_candidate(1) == UNUSABLE
    # ``land`` reads for itself. The gate offers no write, so any write would raise here.
    result, marked, refused = land(turn, {"active": {"pr": 1}}, lambda _: False)
    assert (result, marked, refused) == ({"pr": 1, "outcome": "retained", "reason": "INSPECT_UNUSABLE"}, False, False)


@pytest.mark.parametrize("code", [["x"], {"x": 1}, 7, None, ""], ids=str)
def test_a_refusal_code_that_is_no_text_is_not_a_reason(code):
    assert failure_record(1, OperationRefused(code))["reason"] == "CANDIDATE_ERROR:OperationRefused"
