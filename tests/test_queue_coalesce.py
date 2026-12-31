"""Opening a batch: never a second one, never a member that the scan did not find ready."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from merge_guard.operations import _OPERATIONS, CheckedOperations, OperationRefused
from merge_guard.policy import Unusable
from merge_guard.queue_batch import batch_row
from merge_guard.queue_coalesce import _SHARED_FAULTS
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_select import elect_row
from merge_guard.queue_state import QueueStateError, validate
from merge_guard.queue_turn import STOP_CODES, RepositoryTurn, TurnRules

HEAD, BASE, OTHER, BRANCH = "a" * 40, "b" * 40, "c" * 40, "mq/main/staging-1"
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "review_state": "approved", "ci_state": "green",
         "ci_run_conclusion": "success"}
UNREADY = {**READY, "review_state": "not_approved"}
PARK = {"reason": "ci_failed", "head": OTHER, "base": BASE, "run": [6, 1], "review": [None, None], "since": 1}
ACTIVE = {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 1, "started": True}
HIGH = {"queue/high": {"actor": "owner", "added": True}}


def opened(prs, **changes):
    members = [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "d" * 64, "review": "7"} for pr in prs]
    return {"ok": True, "pr": 99, "branch": BRANCH, "base_sha": BASE, "head_sha": HEAD, "tree_sha": OTHER, "members": members, **changes}


def refused(code, pr=None, key="member_pr"):
    return {"ok": False, "code": code, **({} if pr is None else {key: pr})}


def turn_of(*answers, numbers=(1, 2, 3), row=None, reads=None, later=None, high=(), batching="coalesce", red=False, stops=(), save=None,
            full=None, marks=False, withheld=(), unread=(), refresh=(), clock=lambda events: 100, linger=0, **listed):
    """One turn. ``answers`` are those of ``batch_open``; without one it opens what it is asked for. ``later`` changes the reads after it.

    A list in ``reads`` has one value for each read of a pull request, and ``full`` has the values that only ``inspect`` gives.
    The prepare step could not read those in ``unread``. ``refresh`` has the answers of that write, and without one it fails the test.
    """
    asked, events, left, raised, stopped, refreshes = [], [], list(answers), None, False, list(refresh)

    def batch_open(repository, prs, base):
        events.append("open")
        asked.append(prs)
        assert (repository, base) == ("example", listed["main_head_sha"] or BASE)
        answer = left.pop(0) if left else opened(prs, base_sha=base)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def refresh_branch(_, *arguments):
        events.append(("refresh", *arguments))
        answer = refreshes.pop(0) if refreshes else pytest.fail("a refresh that nobody expects")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def values(pr, past=None):
        given = (reads or {}).get(pr, {})
        return {**READY, **(given if isinstance(given, dict) else given[min(len(given) - 1, events.count(("scan", pr)) - 1 if past is None else past)])}

    def inspect(kind):
        return lambda _, pr: events.append((kind, pr)) or {
            **values(pr), **((full or {}).get(pr, {}) if kind == "elect" else {}), **((later or {}).get(pr, {}) if asked else {})}

    gate = SimpleNamespace(**dict.fromkeys(_OPERATIONS, pytest.fail), batch_open=batch_open, batch_merge=pytest.fail, batch_abort=pytest.fail,
                           inspect_batch_candidate=inspect("scan"))
    gate.inspect, gate.refresh = inspect("elect"), refresh_branch
    listed = {"main_head_sha": BASE, "head_refs": {}, "labels": {str(pr): ["queue/high"] if pr in high else [] for pr in numbers},
              "queue_label_events": {str(pr): HIGH for pr in high}, **listed}
    facts = listing_facts(listed, list(numbers), QueueRules("owner", linger_seconds=linger))
    row, order = {"active": None, "parked": {}, **deepcopy(row or {})}, sorted({*numbers} - {*unread}, key=facts.priorities.get)
    before = deepcopy(row)
    turn = RepositoryTurn("example", CheckedOperations(gate, batching=batching != "off"), lambda: clock(events),
                          TurnRules(EvidenceRules(marks), batching=batching, stop_codes=STOP_CODES | {*stops}), queued=list(order), base_red=red,
                          base_head=listed["main_head_sha"], withheld={*withheld})
    given = {"open_prs": frozenset(numbers), "save": save or (lambda: events.append(deepcopy(row)))}
    try:
        stopped = any(step(turn, row, facts, order, **given) for step in (batch_row, elect_row))
    except (Unusable, OSError, QueueStateError) as exc:
        raised = exc
    validate({"version": 1, "cursor": 0, "repositories": {"example": row}}, ["example"])
    decision = turn.batch_decision or {}
    for group in asked:  # the worst mistake: one that no read of this turn found ready, or a suspect with another one
        own = [split for split in before.get("pending_splits", ()) if {*split} & {*group}]
        assert (2 <= len(group) <= 8 if not own else len(own) == 1 and {*group} <= {*own[0]}) and len(set(group)) == len(group)
        assert all(READY in [values(pr, past) for past in range(events.count(("scan", pr)))] for pr in group)
    batch = row.get("batch")
    return SimpleNamespace(asked=asked, events=events, row=row, before=before, turn=turn, raised=raised, stopped=stopped, decision=decision,
                           active=(row["active"] or {}).get("pr"), batch=batch and [member["pr"] for member in batch["members"]],
                           results=[(item["pr"], item["reason"]) for item in turn.summary["results"]], error=turn.summary.get("error"))


def logged(caplog):
    return [json.loads(text.split("batch_event ")[1]) for text in caplog.messages if "batch_event" in text]


def test_the_record_is_saved_before_anything_else_happens(caplog):
    caplog.set_level(logging.INFO)
    seen = turn_of()
    batch = {"pr": 99, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "members": opened([1, 2, 3])["members"],
             "run": [None, None], "wait_since": 100, "rerun_used": False}
    assert seen.row == {**seen.before, "batch": batch}
    assert seen.events == [("scan", 1), ("scan", 2), ("scan", 3), "open", seen.row]
    assert (seen.turn.ended, seen.stopped, seen.results, seen.decision["reason"]) == (True, False, [], None)
    assert logged(caplog) == [{"event": "batch_opened", "repository": "example", "staging_pr": 99, "branch": BRANCH, "base_sha": BASE,
                               "head_sha": HEAD, "members": [1, 2, 3], "dropped": []}]
    caplog.clear()
    lost = turn_of(save=lambda: (_ for _ in ()).throw(QueueStateError("AUTOMERGE_STATE_WRITE_FAILED")))
    assert isinstance(lost.raised, QueueStateError) and lost.events[-1] == "open" and not logged(caplog)


@pytest.mark.parametrize("options", [
    {"row": {"active": ACTIVE}}, {"head_refs": {"99": BRANCH}}, {"head_refs": None}, {"red": True}, {"batching": "off"}, {"batching": "drain"},
    {"numbers": (1,)}, {"reads": {2: UNREADY, 3: UNREADY}}, {"reads": {2: refused("INTERNAL_ERROR")}},
    {"row": {"batch": {"pr": 99, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "members": opened([1])["members"],
                       "run": [None, None], "wait_since": 1, "rerun_used": False}}, "head_refs": {"99": BRANCH},
     "numbers": (1, 2, 3, 99), "reads": {99: {"ci_state": "pending", "ci_run_conclusion": None}}},
], ids=["active", "orphan", "unread-branches", "red", "off", "drain", "one", "one-ready", "stop", "batch"])
def test_no_batch_opens(options):
    assert turn_of(**options).asked == []


@pytest.mark.parametrize("answer", [
    OSError("lost"), QueueStateError("X"), {"ok": 1}, {"ok": False}, "no",
    *[opened([1, 2, 3], **change) for change in (
        {"pr": 0}, {"pr": True}, {"pr": "99"}, {"pr": 3}, {"branch": "task/x"}, {"branch": None}, {"base_sha": OTHER}, {"base_sha": None},
        {"head_sha": "x"}, {"tree_sha": None}, {"members": None}, {"members": []}, {"members": [1, 2, 3]})],
    opened([1, 2]), opened([1, 3, 2]), opened([1, 2, 4]), opened([1, 2, 3, 4]), opened([1, 2, 2]),
    *[opened([], members=[{**opened([1])["members"][0], **change}, *opened([2, 3])["members"]])
      for change in ({"head": "x"}, {"base": None}, {"claim": 7}, {"review": None}, {"head": f"{2:040x}"}, {"more": 1})],
], ids=str)
def test_an_unknown_outcome_ends_the_pass_and_a_later_one_opens_no_second(answer):
    for first in ([], [refused("PR_DRAFT", 4)]):
        seen = turn_of(*first, answer, numbers=(1, 2, 3, 4) if first else (1, 2, 3))
        assert seen.raised and len(seen.asked) == len(first) + 1 and seen.asked[-1] == [1, 2, 3]
        assert (seen.row, seen.results, seen.events[-1]) == (seen.before, [], "open")  # no write and no read after it
    later = turn_of(row=seen.row, head_refs={"99": BRANCH})
    assert (later.asked, later.results, later.row) == ([], [(99, "BATCH_ORPHAN_UNTRUSTED")], seen.before)


@pytest.mark.parametrize("raises", [False, True], ids=["answer", "raised"])
@pytest.mark.parametrize("code", [*sorted(STOP_CODES), "EXAMPLE_STOP", *sorted(_SHARED_FAULTS), "EXPECTED_REFS_CHANGED"])
def test_a_fault_of_everybody_removes_nobody_and_ends_the_turn(code, raises):
    seen = turn_of(OperationRefused(code) if raises else refused(code, 2), stops=["EXAMPLE_STOP"])
    assert (seen.asked, seen.row, seen.results, seen.turn.ended) == ([[1, 2, 3]], seen.before, [(1, code)], True)
    assert (seen.decision["ready"], seen.decision["left_out"], seen.decision["reason"]) == ([1, 2, 3], {}, code)
    assert seen.stopped is (code in STOP_CODES or code == "EXAMPLE_STOP")
    assert seen.error == (None if code == "EXPECTED_REFS_CHANGED" else code)


@pytest.mark.parametrize(("answer", "retryable", "more"), [
    (refused("FORGE_UNAVAILABLE"), True, {}),
    (refused("EXAMPLE"), False, {}),
    (refused("EXPECTED_REFS_CHANGED", 2), True, {"member_pr": 2}),
    ({**refused("FORGE_UNAVAILABLE"), "http_status": 500}, True, {"http_status": 500}),
    ({**refused("EXAMPLE"), "http_status": 409}, False, {"http_status": 409}),
    ({**refused("EXAMPLE"), "http_status": True}, False, {}),
    ({**refused("EXAMPLE"), "http_status": "409"}, False, {}),
], ids=str)
def test_the_whole_halt_event(caplog, answer, retryable, more):
    turn_of(answer)
    [record] = [item for item in caplog.records if "batch_halted" in item.getMessage()]
    assert (record.levelname, json.loads(record.getMessage().split("batch_event ")[1])) == ("WARNING", {
        "event": "batch_halted", "repository": "example", "pr": 1, "code": answer["code"], "retryable": retryable, **more})


@pytest.mark.parametrize("answer", [refused("PR_MERGE_FAILED", 2), refused("PR_REVIEW_NOT_APPROVED", 2),
                                    refused("BATCH_MERGE_CONFLICT", 2, "conflicting_pr"), refused("EXAMPLE", 2)])
def test_only_the_named_member_leaves_the_group(caplog, answer):
    caplog.set_level(logging.INFO)
    seen = turn_of(answer)
    assert (seen.asked, seen.batch, seen.results) == ([[1, 2, 3], [1, 3]], [1, 3], [])
    assert (seen.decision["ready"], seen.decision["left_out"], "serial_due" in seen.row) == ([1, 3], {answer["code"]: [2]}, False)
    assert logged(caplog)[0]["dropped"] == [{"pr": 2, "code": answer["code"]}]


@pytest.mark.parametrize("answer", [
    refused("PR_MERGE_FAILED"), refused("PR_CREATE_FAILED"), refused("PUBLISH_PUSH_FAILED"), refused("OPERATION_NOT_OFFERED"),
    OperationRefused("PR_DRAFT"), refused("PR_DRAFT", 9), refused("PR_DRAFT", "2"), refused("PR_DRAFT", True),
    refused("BATCH_MERGE_CONFLICT", 2), refused("EXAMPLE", 2, "conflicting_pr")], ids=str)
def test_a_refusal_without_a_name_of_the_group_gives_the_election(answer):
    code = answer.code if isinstance(answer, Exception) else answer["code"]
    seen = turn_of(answer, reads={1: UNREADY})
    # Number 2 had the turn. It wins with the priority that the refusal gives it.
    assert (seen.asked, seen.active, seen.batch, seen.results, seen.error) == ([[2, 3]], 2, None, [(2, code)], code)
    assert (seen.turn.priorities, seen.decision["reason"], seen.stopped) == ({2: 0}, code, False)


def test_true_is_not_number_one():
    assert turn_of(refused("EXAMPLE", True)).asked == [[1, 2, 3]]


def test_a_group_has_at_most_eight_and_the_next_one_fills_a_place():
    seen = turn_of(refused("EXAMPLE", 8), numbers=range(1, 13))
    assert (seen.asked, seen.batch) == ([[*range(1, 9)], [*range(1, 8), 9]], [*range(1, 8), 9])


@pytest.mark.parametrize(("row", "due"), [({}, 1), ({"serial_due": 3}, 3), ({"serial_due": 3, "parked": {"3": PARK}}, 1)])
def test_the_one_with_the_turn_that_is_left_out_goes_first_in_the_next_batch(row, due):
    first = 3 if due == 3 else 1
    seen = turn_of(refused("PR_REVIEW_NOT_APPROVED", first), numbers=(1, 2, 3, 4), row=row)
    assert seen.asked[0][0] == first and first not in seen.batch and seen.row["serial_due"] == due
    kept = turn_of(refused("PR_REVIEW_NOT_APPROVED", 1), numbers=(1, 2, 3, 4), row={"serial_due": 4}, reads={4: UNREADY})
    assert (kept.batch, kept.row["serial_due"]) == ([2, 3], 4)  # an older debt stays


def test_the_owed_one_goes_before_a_full_group_of_high_ones():
    seen = turn_of(numbers=range(1, 18), high=range(1, 17), row={"serial_due": 17})  # more highs than one scan reads
    assert (seen.decision["ready"], seen.asked) == ([17, *range(1, 16)], [[17, *range(1, 8)]])


@pytest.mark.parametrize(("answers", "options", "asked", "active"), [
    # No batch can open without the refused head, or it has the owed turn: it goes alone.
    ([refused("EXAMPLE", 1)], {"numbers": (1, 2)}, 1, 1),
    ([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}}, 1, 3),
    # Its own review is missing, so the other one goes.
    ([refused("PR_REVIEW_NOT_APPROVED", 1)], {"numbers": (1, 2)}, 1, 2),
    # The head of the turn is not to blame, or is refused last.
    ([refused("EXAMPLE", 2)], {"numbers": (1, 2)}, 1, 1),
    ([refused("EXAMPLE", 1), refused("EXAMPLE", 2)], {}, 2, 2),
    ([refused("STAGING_BATCH_DISABLED", 2)], {}, 1, 1),
    # A high one that is ready or only waits goes before the refused head, also when only the new read shows a hold or its end.
    *[([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}, "high": (4,), "numbers": (1, 2, 3, 4), "reads": {4: {**UNREADY, **seen}}}, 2, None)
      for seen in ({"queue_hold": True}, {"renovate_hold": "renovate_major"}, {"pr_state": "merged"})],
    ([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}, "high": (2,)}, 2, None),
    ([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}, "high": (4,), "numbers": (1, 2, 3, 4), "reads": {4: UNREADY}}, 2, None),
    ([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}, "high": (3, 2)}, 1, 3),
    *[([refused("EXAMPLE", 3)], {"row": {"serial_due": 3}, "high": (4,), "numbers": (1, 2, 3, 4), "reads": {4: UNREADY}, "later": {4: stuck}}, 1, 3)
      for stuck in ({"ok": False, "code": "X"}, {"mergeable": False}, {"claim_error": "PR_CLAIM_MISSING"}, {"claim_error": []},
                    {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, {"ci_state": "red", "ci_run_conclusion": "failure"},
                    {"ci_state": "unavailable", "ci_run_conclusion": "failure"},
                    *({"ci_state": "pending", "ci_run_conclusion": "failure", "blocking_reason": stale} for stale in ("CI_BASE_STALE", "PR_BASE_STALE")))],
    # One that cannot have the turn does not go before it.
    *[([refused("EXAMPLE", 3)], {"row": {"serial_due": 3, **parked}, "high": (4,), "numbers": (1, 2, 3, 4), "reads": {4: UNREADY}, **listed}, 1, 3)
      for parked, listed in (({"parked": {"4": PARK}}, {}), ({}, {"drafts": [4]}), ({}, {"labels": {"1": [], "2": [], "3": [], "4": ["queue/high", "gate/hold"]}}))],
])
def test_who_gets_the_turn_when_the_gate_refuses_the_head(answers, options, asked, active):
    seen = turn_of(*answers, **options)
    assert (len(seen.asked), seen.active, seen.batch is None) == (asked, active, active is not None)
    assert seen.results == [] and seen.decision["reason"] == ("gate_refused" if active else None)


@pytest.mark.parametrize(("answers", "reason"), [
    ([refused("STAGING_BATCH_DISABLED")], "disabled"), ([refused("EXAMPLE", 2)], "insufficient_members"),
    ([refused("EXAMPLE", 1)], "head_pr_rejected"), ([refused("PR_REVIEW_NOT_APPROVED", 1)], "head_pr_rejected")])
def test_the_log_says_why_the_election_got_the_turn(caplog, answers, reason):
    caplog.set_level(logging.INFO)
    turn_of(*answers, numbers=(1, 2))
    assert [(item["event"], item["head_pr"], item["reason"]) for item in logged(caplog)] == [("batch_fallback", 1, reason)]


def test_a_stop_code_in_the_search_for_a_high_one_ends_the_pass():
    reads = iter([UNREADY, refused("INTERNAL_ERROR")])  # the scan, and then the search

    class Changes(dict):
        def get(self, pr, default=None):
            return next(reads) if pr == 4 else default

    seen = turn_of(refused("EXAMPLE", 3), row={"serial_due": 3}, numbers=(1, 2, 3, 4), high=(4,), reads=Changes(x=1))
    assert (seen.stopped, len(seen.asked), seen.results, seen.row) == (True, 1, [(4, "INTERNAL_ERROR")], seen.before)
    assert seen.decision["reason"] == "INTERNAL_ERROR"


def test_batching_needs_all_three_writes():
    gate = SimpleNamespace(**dict.fromkeys([*_OPERATIONS, "batch_open", "batch_merge", "batch_abort"], lambda *_: opened([1, 2])))
    assert CheckedOperations(gate, batching=True).batch_open("example", [1, 2], BASE)["ok"] is True
    for name in ("batch_merge", "batch_abort", "batch_open"):
        some = SimpleNamespace(**{**vars(gate), name: None})
        with pytest.raises(Unusable, match=f"operations_incomplete: {name}$"):
            CheckedOperations(some, batching=True)
        assert CheckedOperations(some).batch_open("example", [1, 2], BASE) == refused("OPERATION_NOT_OFFERED")
    for bad in (("A", [1], BASE), ("example", [], BASE), ("example", (1, 2), BASE), ("example", [1, 1], BASE), ("example", [1, 0], BASE), ("example", [1], "x")):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            CheckedOperations(gate).batch_open(*bad)


@pytest.mark.parametrize(("options", "expected_active"), [
    ({"row": {"serial_due": 1}, "reads": {1: {"batch_isolated": True}}}, 1),
    ({"numbers": (1, 2), "row": {"serial_due": 1}, "reads": {1: {"batch_isolated": True}}}, 1),
    ({"numbers": (1, 2), "row": {"serial_due": 1}, "reads": {1: {"batch_isolated": True}, 2: UNREADY}}, 1),
    ({"high": (2,), "reads": {2: {"batch_isolated": True}}}, 2),
])
def test_isolated_due_or_high_takes_solo_turn_without_batch_open(options, expected_active):
    seen = turn_of(**options)
    assert (seen.asked, seen.active, seen.batch, seen.decision["reason"]) == ([], expected_active, None, "solo_turn")
    assert seen.decision["left_out"]["isolated"] == [expected_active]


@pytest.mark.parametrize("reads", [
    {1: {"batch_isolated": True, "review_state": "not_approved"}},
    {1: {"batch_isolated": True, "ci_state": "red", "ci_run_conclusion": None}},
    {1: {"batch_isolated": True, "ci_run_conclusion": []}},
])
def test_unready_isolated_does_not_preempt_or_set_serial_due(reads):
    seen = turn_of(row={"serial_due": 1}, reads=reads)
    assert (seen.asked, seen.batch) == ([[2, 3]], [2, 3])
    normal = turn_of(reads=reads)
    assert (normal.asked, normal.batch, "serial_due" in normal.row) == ([[2, 3]], [2, 3], False)


def test_isolated_normal_front_gets_serial_due_and_solo_turn_next():
    seen = turn_of(reads={1: {"batch_isolated": True}})
    assert (seen.asked, seen.batch, seen.row["serial_due"]) == ([[2, 3]], [2, 3], 1)
    assert seen.decision["left_out"] == {"isolated": [1]}
    next_pass = turn_of(numbers=(1, 4, 5), row={"serial_due": seen.row["serial_due"]}, reads={1: {"batch_isolated": True}})
    assert (next_pass.asked, next_pass.active, next_pass.decision["reason"]) == ([], 1, "solo_turn")
    # An older debt stays, an isolated PR behind the batch head does not set serial_due, and a ready high PR goes first.
    kept = turn_of(numbers=(1, 2, 3, 4), row={"serial_due": 4}, reads={1: {"batch_isolated": True}, 4: UNREADY})
    assert (kept.batch, kept.row["serial_due"]) == ([2, 3], 4)
    behind = turn_of(reads={2: {"batch_isolated": True}})
    assert (behind.batch, "serial_due" in behind.row) == ([1, 3], False)
    yields = turn_of(row={"serial_due": 1}, high=(2,), reads={1: {"batch_isolated": True}})
    assert (yields.asked, yields.batch, yields.row["serial_due"]) == ([[2, 3]], [2, 3], 1)
    # With fewer than two batchable PRs and no serial_due, no batch opens and the isolated front runs alone.
    pair = turn_of(numbers=(1, 2), reads={1: {"batch_isolated": True}})
    assert (pair.asked, pair.active, pair.decision["reason"]) == ([], 1, "too_few_ready")


def test_batch_member_isolated_refusal_remains_fail_closed():
    dropped = turn_of(refused("BATCH_MEMBER_ISOLATED", 2))
    assert (dropped.asked, dropped.batch) == ([[1, 2, 3], [1, 3]], [1, 3])
    assert dropped.decision["left_out"] == {"BATCH_MEMBER_ISOLATED": [2]}
    alone = turn_of(refused("BATCH_MEMBER_ISOLATED", 1), numbers=(1, 2))
    assert (alone.asked, alone.active, alone.decision["reason"]) == ([[1, 2]], 1, "gate_refused")


_PENDING = {"ci_state": "pending", "ci_run_conclusion": None}
_MISS = {"ci_state": "missing", "ci_run_conclusion": None}


@pytest.mark.parametrize("warm", [UNREADY, _PENDING, {**_MISS, "ci_reason": "CI_RUN_IN_PROGRESS"}, {**_MISS, "blocking_reason": "CI_RUN_QUEUED"}])
def test_linger_activation_no_extend_expiry(warm):
    assert turn_of(reads={3: warm}).batch == [1, 2]
    first = turn_of(linger=60, reads={3: warm})
    assert (first.asked, first.turn.ended, first.decision["reason"], first.row["linger_since"]) == ([], True, "linger_waiting", 100)
    held = turn_of(numbers=(1, 2, 3, 4), linger=60, row={"linger_since": 100}, reads={3: warm, 4: UNREADY}, clock=lambda _: 159)
    assert (held.asked, held.decision["reason"], held.row["linger_since"], any(isinstance(e, dict) for e in held.events)) == ([], "linger_waiting", 100, False)
    exp = turn_of(linger=60, row={"linger_since": 100}, reads={3: warm}, clock=lambda _: 160)
    assert (exp.batch, "linger_since" in exp.row) == ([1, 2], False)


@pytest.mark.parametrize("opts", [
    {"high": (1,), "reads": {3: UNREADY}}, {"row": {"serial_due": 1}, "reads": {3: UNREADY}},
    {"numbers": range(1, 10), "reads": {9: UNREADY}}, {"reads": {3: UNREADY}, "clock": lambda _: 50},
    *({"reads": {3: r}} for r in (
        {"ci_state": "red", "ci_run_conclusion": "failure"}, {**_MISS, "blocking_reason": "CI_RUN_MISSING"},
        {"batch_isolated": True}, {"ci_state": "pending", "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "failure"},
        {**_MISS, "ci_reason": [], "blocking_reason": {}})),
])
def test_linger_bypass_clears(opts):
    row, want = {"linger_since": 90, **opts.pop("row", {})}, [*range(1, 9)] if len(opts.get("numbers", (1, 2, 3))) > 8 else [1, 2]
    seen = turn_of(linger=60, row=row, **opts)
    assert (seen.batch, "linger_since" in seen.row) == (want, False)


@pytest.mark.parametrize("opts", [
    {"row": {"serial_due": 1}, "reads": {1: {"batch_isolated": True}, 3: UNREADY}},
    {"numbers": (1,), "reads": {1: UNREADY}}, {"batching": "off"}, {"batching": "off", "row": {"active": ACTIVE}},
    {"red": True}, {"red": True, "row": {"active": ACTIVE}},
    {"row": {"batch": {"pr": 99, "branch": BRANCH, "base": BASE, "head": HEAD, "tree": OTHER, "members": opened([1])["members"],
                       "run": [None, None], "wait_since": 1, "rerun_used": False}}, "head_refs": {"99": BRANCH},
     "numbers": (1, 2, 3, 99), "reads": {99: _PENDING}},
])
def test_linger_clears_on_transitions(opts):
    assert "linger_since" not in turn_of(linger=60, row={"linger_since": 90, **opts.pop("row", {})}, **opts).row


def test_open_clears_linger_since():
    from merge_guard.queue_coalesce import _open

    turn = turn_of(linger=60, row={"linger_since": 90}, reads={3: UNREADY}).turn
    turn.batch_decision, row, saved = {"ready": [1, 2], "left_out": {}}, {"active": ACTIVE, "parked": {}, "linger_since": 90}, []
    facts = listing_facts({"main_head_sha": BASE, "head_refs": {}, "labels": {}}, [1, 2], QueueRules("owner", linger_seconds=60))
    assert not _open(turn, row, facts, [1, 2], [1, 2], BASE, open_prs=frozenset([1, 2]), save=lambda: saved.append(dict(row)))
    assert "linger_since" not in row and "linger_since" not in saved[0]
