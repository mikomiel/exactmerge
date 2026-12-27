"""The rerun of the lost CI of the base branch: what is asked, stored and left alone."""

from __future__ import annotations

import logging

import pytest

from merge_guard.operations import CheckedOperations, OperationRefused
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_rehearsal import RecordedGate
from merge_guard.queue_rerun import rerun_base_row
from merge_guard.queue_state import QueueStateError, encoded_state
from merge_guard.queue_turn import RepositoryTurn

HEAD, OLD = "a" * 40, "c" * 40
NOT_RED = {"ok": False, "code": "RERUN_NOT_RED", "settled": True}


def step(answer, row=None, head=HEAD, stopped=False):
    """One run of the step: the row, the number of questions and of saves."""
    row = {"active": None, "parked": {}} if row is None else row
    asked, saved = [], []

    class Gate(RecordedGate):
        def rerun_lost_main(self, repository):
            asked.append(repository)
            if isinstance(answer, BaseException):
                raise answer
            return answer

    turn = RepositoryTurn("example", CheckedOperations(Gate({})), lambda: 5)
    turn.summary["authority_integrity_failed"] = stopped
    facts = listing_facts({"main_head_sha": head}, [], QueueRules("owner"))
    assert rerun_base_row(turn, row, facts, [], open_prs=(), save=lambda: saved.append(1)) is stopped
    assert turn.summary["results"] == []
    encoded_state({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    return row, len(asked), len(saved)


@pytest.mark.parametrize("code", ["RERUN_NOT_RED", "RERUN_LIMIT_REACHED"])
def test_a_settled_refusal_is_stored_once(code):
    answer = {**NOT_RED, "code": code}
    row, asked, saved = step(answer)
    assert (row["main_rerun_checked"], asked, saved) == ([HEAD, code], 1, 1)
    # Only a green head is not asked again.
    assert step(answer, row)[1:] == (0 if code == "RERUN_NOT_RED" else 1, 0)


@pytest.mark.parametrize("answer", [
    {"ok": False, "code": "RERUN_NOT_RED"}, {**NOT_RED, "settled": 1},
    {**NOT_RED, "rerun_started": [7]}, {**NOT_RED, "code": "RERUN_RUN_ACTIVE"},
    {**NOT_RED, "ok": True}, {**NOT_RED, "ok": None}, OSError(), OperationRefused("EXAMPLE"),
], ids=["no-settled", "not-true", "started", "other-code", "ok", "no-ok", "error", "refused"])
def test_every_other_answer_stores_nothing(answer):
    assert step(answer) == ({"active": None, "parked": {}}, 1, 0)


def test_a_new_head_removes_the_old_entry():
    row = {"active": None, "parked": {}, "main_rerun_checked": [OLD, "RERUN_NOT_RED"]}
    assert step({"ok": True, "code": "RERUN_STARTED"}, row) == ({"active": None, "parked": {}}, 1, 1)


def test_a_repeated_limit_keeps_the_entry_of_the_head_and_is_a_debug_line(caplog):
    caplog.set_level(logging.DEBUG, "merge_guard")
    row = {"active": None, "parked": {}, "main_rerun_checked": [HEAD, "RERUN_LIMIT_REACHED"]}
    assert step({"ok": False, "code": "RERUN_LIMIT_REACHED"}, dict(row)) == (row, 1, 0)
    assert [record.levelname for record in caplog.records] == ["DEBUG"]


@pytest.mark.parametrize("head", [None, HEAD.upper(), HEAD[1:], 7, [HEAD]])
def test_an_unusable_head_is_asked_and_stores_nothing(head):
    row = {"active": None, "parked": {}, "main_rerun_checked": [OLD, "RERUN_NOT_RED"]}
    assert step(NOT_RED, dict(row), head) == (row, 1, 0)


def test_damaged_state_and_an_earlier_stop_end_the_turn():
    with pytest.raises(QueueStateError):
        step(QueueStateError("AUTOMERGE_STATE_INVALID"))
    assert step(NOT_RED, stopped=True)[1:] == (0, 0)


@pytest.mark.parametrize(("answer", "level", "text"), [
    ({"ok": True, "code": "RERUN_STARTED", "rerun_jobs": [3, {"id": 4}, 5]}, "INFO", "jobs 3, 5)"),
    ({**NOT_RED, "rerun_started": [7]}, "WARNING", "started jobs 7"),
    (NOT_RED, "DEBUG", "RERUN_NOT_RED"),
    ({"ok": False, "code": "RERUN_NOT_LOST"}, "INFO", "RERUN_NOT_LOST"),
    ({"ok": False, "code": "EXAMPLE"}, "WARNING", "refused: EXAMPLE"),
    ([], "WARNING", "not asked: Unusable"),
])
def test_each_answer_is_logged(caplog, answer, level, text):
    caplog.set_level(logging.DEBUG, "merge_guard")
    step(answer)
    [record] = caplog.records
    assert record.levelname == level and text in record.getMessage()


def test_an_absent_member_is_not_offered_and_silent(caplog):
    gate = RecordedGate({})
    gate.rerun_lost_main = None
    checked = CheckedOperations(gate)
    assert checked.rerun_lost_main("example") == {"ok": False, "code": "OPERATION_NOT_OFFERED"}
    caplog.set_level(logging.DEBUG, "merge_guard")
    row = {"active": None, "parked": {}, "main_rerun_checked": [OLD, "RERUN_NOT_RED"]}
    rerun_base_row(RepositoryTurn("example", checked, lambda: 5), row,
                   listing_facts({"main_head_sha": HEAD}, [], QueueRules("owner")), [], open_prs=(), save=pytest.fail)
    assert row["main_rerun_checked"] == [OLD, "RERUN_NOT_RED"] and caplog.records == []


def test_the_rehearsal_notes_only_an_offered_rerun():
    for answers, noted in (({}, []), ({"rerun_lost_main": NOT_RED}, [{"operation": "rerun_lost_main"}])):
        gate = RecordedGate(answers)
        CheckedOperations(gate).rerun_lost_main("example")
        assert gate.operations == noted
