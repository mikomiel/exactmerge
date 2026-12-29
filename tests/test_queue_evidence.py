"""The CI evidence predicates over one inspect answer, and the command that shows them."""

from __future__ import annotations

import io
import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from merge_guard import operations
from merge_guard import queue_active as qa
from merge_guard import queue_evidence as qe
from merge_guard import queue_land as ql
from merge_guard import queue_order as qo
from merge_guard import queue_parks as qp
from merge_guard import queue_review as qr
from merge_guard import queue_turn as qt

SHA = "a" * 40
BASE_SHA = "b" * 40
HEAD_SHA = "c" * 40
MARKS = qe.EvidenceRules(marks_candidates=True)
STALE = {"blocking_reason": "CI_BASE_STALE", "ci_run_conclusion": "success"}
GREEN = {"ci_state": "green"}
NARROW = {"blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_run_conclusion": "success"}
ACCEPTED = {"ci_review_accepted": True, "ci_run_conclusion": "success", "recorded_base_sha": SHA}
FULL = {**GREEN, "ci_accepted_profile": "checks/c1"}
OPEN_PR = {
    "pr_state": "open", "head_sha": HEAD_SHA, "base_sha": BASE_SHA, "recorded_base_sha": SHA,
    "review_state": "not_approved", "mergeable": True,
}
STALE_HEAD = {
    **OPEN_PR, "ci_run_id": 10, "ci_run_attempt": 1, "ci_state": "unavailable",
    "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "success", "ci_review_accepted": True,
}
NARROW_HEAD = {
    **OPEN_PR, "ci_state": "pending", "ci_run_conclusion": "success", "ci_review_accepted": True,
    "ci_accepted_profile": "checks/c2", "ci_required_profile": "checks/c1",
}
REVIEW_NARROW = {**OPEN_PR, "ci_state": "pending", "ci_review_accepted": True, "ci_run_conclusion": "success"}
READY = {"pr_state": "open", "ci_state": "green", "review_state": "approved", "mergeable": True}
COALESCE_TURN = qt.RepositoryTurn(
    "repo", SimpleNamespace(), lambda: 0.0, qt.TurnRules(evidence=MARKS, batching="coalesce"))
ROW = {"active": {"pr": 1}, "parked": {}, "consented": {}, "pending_splits": [[1]]}
FACTS = qo.listing_facts({}, [1], qo.QueueRules("op"))


@pytest.mark.parametrize(("function", "inspected", "expected"), [
    (qe.refresh_eligible, STALE, True),
    (qe.refresh_eligible, {**STALE, "blocking_reason": "PR_BASE_STALE"}, True),
    (qe.refresh_eligible, {**STALE, "blocking_reason": "PR_CI_NOT_GREEN"}, False),
    (qe.refresh_eligible, {**STALE, "ci_run_conclusion": "failure"}, False),
    *[(qe.failed_run, {"ci_state": "red", "ci_run_conclusion": c}, True)
      for c in ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "start_failure")],
    (qe.failed_run, {"ci_state": "unavailable", "ci_run_conclusion": "failure"}, True),
    (qe.failed_run, {"ci_state": "pending", "ci_run_conclusion": "failure"}, False),
    (qe.failed_run, {"ci_state": "red", "ci_run_conclusion": "success"}, False),
    (qe.failed_head, {"ci_state": "red", "ci_run_conclusion": "failure"}, True),
    (qe.failed_head, {"ci_state": "pending", "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "failure"}, True),
    (qe.failed_head, {"ci_state": "pending", "ci_run_conclusion": "failure"}, False),
    (qe.failed_head, {"ci_state": "green", "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "failure"}, False),
    (qe.failed_head, {"ci_state": "pending", "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "success"}, False),
    (qe.lands_next, GREEN, True),
    (qe.lands_next, NARROW, True),
    (qe.lands_next, {**NARROW, "ci_run_conclusion": "failure"}, False),
    (qe.lands_next, {"ci_state": "pending"}, False),
    (qe.lands_next, {**GREEN, "queue_hold": True}, False),
    *[(qe.lands_next, {**GREEN, "renovate_hold": reason}, False) for reason in (
        "renovate_major", "renovate_premerge", "renovate_labels_unknown", "renovate_consent_missing")],
    (qe.lands_next, {**GREEN, "renovate_hold": "other"}, True),
    (qe.lands_next, {**GREEN, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}, False),
    (qe.lands_next, {**GREEN, "mergeable": False}, False),
    (qe.lands_next, {**GREEN, "mergeable": None}, True),
    (qe.approved, {"review_state": "approved"}, True),
    (qe.approved, {"latest_delegated_review_state": "APPROVED"}, True),
    (qe.approved, {"review_state": "not_approved"}, False),
    (qe.full_run_due, {"review_state": "approved", "ci_review_accepted": True}, True),
    (qe.full_run_due, {"ci_review_accepted": True}, False),
    (qe.full_run_due, {"ci_review_accepted": "true"}, True),
    (qe.evidence_unknown, {"ci_evidence_answer": "unknown", "ci_evidence_reason": "X"}, "ci_evidence_unknown:X"),
    (qe.evidence_unknown, {"ci_evidence_answer": "refused"}, None),
    (qe.evidence_unknown, {}, None),
    (qe.narrowed_run_accepted, {"ci_review_accepted": True}, True),
    (qe.narrowed_run_accepted, {"ci_review_accepted": True, **GREEN}, False),
    (qe.narrowed_run_accepted, {"ci_review_accepted": 1}, False),
    (qe.review_ready, {**GREEN, "base_sha": SHA}, True),
    (qe.review_ready, {**GREEN, "base_sha": "A" * 40}, False),
    (qe.review_ready, {**GREEN, "base_sha": None}, False),
    (qe.review_ready, {**GREEN, "base_sha": SHA, "blocking_reason": "PR_BASE_STALE"}, False),
    (qe.review_ready, {**ACCEPTED, "blocking_reason": "PR_BASE_UNVERIFIED"}, False),
    (qe.review_ready, {**ACCEPTED, "ci_state": "red", "ci_run_conclusion": "failure"}, False),
    (qe.review_ready, ACCEPTED, True),
    (qe.review_ready, {**ACCEPTED, "ci_review_accepted": False}, False),
    (qe.review_ready, {**ACCEPTED, "ci_run_conclusion": None}, False),
    (qe.review_ready, {**ACCEPTED, "recorded_base_sha": SHA + "\n"}, False),
    (qe.review_ready, {**ACCEPTED, "recorded_base_sha": 1}, False),
    (qe.review_ready, {**ACCEPTED, "blocking_reason": "PR_BASE_STALE"}, False),
    # A full run on an older base counts too, when a review accepts it.
    (qe.review_ready, {**ACCEPTED, "ci_state": "pending", "blocking_reason": "CI_BASE_STALE",
                       "ci_reason": "CI_BASE_STALE", "ci_accepted_profile": "checks/c1"}, True),
])
def test_the_predicates(function, inspected, expected):
    assert function(inspected) == expected


@pytest.mark.parametrize(("conclusion", "red", "expected"), [
    ("failure", True, True), ("success", True, True), (None, True, False), ("failure", False, False),
])
def test_a_red_renovate_head_can_be_refreshed(conclusion, red, expected):
    inspected = {**STALE, "ci_run_conclusion": conclusion}
    assert qe.refresh_eligible(inspected, red_renovate=red) == expected


@pytest.mark.parametrize(("inspected", "rules", "expected"), [
    ({}, MARKS, True),
    ({}, qe.EvidenceRules(), False),
    ({"merge_candidate": True}, MARKS, False),
    (FULL, MARKS, False),
    ({**FULL, **STALE}, MARKS, True),
    ({**FULL, "ci_state": "pending"}, MARKS, True),
    (FULL, qe.EvidenceRules(True, full_profile="other"), True),
    ({**GREEN, "ci_merge_profile": "checks/c2"}, MARKS, False),
    ({"ci_state": "pending", "ci_merge_profile": "checks/c2"}, MARKS, False),
    ({"ci_state": "red", "ci_merge_profile": "checks/c2"}, MARKS, True),
    ({**GREEN, "ci_merge_profile": "checks/c2"}, qe.EvidenceRules(True, narrowed_profile="other"), True),
])
def test_mark_needed(inspected, rules, expected):
    assert qe.mark_needed(inspected, rules) is expected


@pytest.mark.parametrize(("inspected", "red", "expected"), [
    (NARROW, False, True),
    ({**NARROW, "queue_hold": True}, False, False),
    ({**NARROW, "ci_review_accepted": True}, False, False),
    ({**NARROW, "merge_candidate": True}, False, False),
    ({**GREEN, **STALE}, False, False),
    ({**GREEN, **STALE, "ci_run_conclusion": "failure"}, False, True),
    ({**GREEN, **STALE, "ci_run_conclusion": "failure"}, True, False),
])
def test_mark_due(inspected, red, expected):
    assert qe.mark_due(inspected, MARKS, red_renovate=red) is expected


def show(tmp_path, capsys, text, *extra, name="inspected.json"):
    if name != "-":
        (tmp_path / name).write_text(text, encoding="utf-8")
        name = str(tmp_path / name)
    code = qe.main(["--inspected", name, *extra])
    out, err = capsys.readouterr()
    return code, json.loads(out), err


@pytest.mark.parametrize(("extra", "marks"), [((), False), (("--marks-candidates",), True)])
def test_the_command(tmp_path, capsys, monkeypatch, extra, marks):
    text = json.dumps({"ok": True, **NARROW})
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(text.encode())))
    expected = {name: False for name in (
        "refresh_eligible", "refresh_eligible_red_renovate", "failed_run", "failed_head", "approved",
        "narrowed_run_accepted", "review_ready")}
    expected |= {"lands_next": True, "full_run_due": True, "evidence_unknown": None,
                 "mark_needed": marks, "mark_due": marks, "mark_due_red_renovate": marks}
    assert show(tmp_path, capsys, text, *extra, name="-") == (0, expected, "")


@pytest.mark.parametrize("text", [
    "{", "[]", '{"ok": false}', '{"ok": 1}', "[" * 200_000, " " * (operations.MAX_ANSWER_BYTES + 1),
    '{"ok": true, "blocking_reason": []}', '{"ok": true, "renovate_hold": {}}',
], ids=["not-json", "not-object", "not-ok", "ok-number", "too-deep", "too-large", "list", "object"])
def test_an_unusable_answer_is_refused(tmp_path, capsys, text):
    assert show(tmp_path, capsys, text) == (
        2, {"error": "queue_inspection_unusable"}, "merge_guard_refused: queue_inspection_unusable\n")


def test_another_wrong_type_is_compared_and_not_refused(tmp_path, capsys):
    text = json.dumps({"ok": True, "ci_state": 5, "mergeable": "false", "review_state": {}, "base_sha": 7})
    assert show(tmp_path, capsys, text)[0] == 0
    # Without --marks-candidates no function reads this list.
    text = json.dumps({"ok": True, "ci_state": [], "merge_candidate": False})
    assert show(tmp_path, capsys, text)[0] == 0
    assert show(tmp_path, capsys, text, "--marks-candidates")[0] == 2


def test_a_missing_file_is_refused(tmp_path, capsys):
    assert qe.main(["--inspected", str(tmp_path / "absent")]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "queue_inspection_unusable"}


def _park(reason: str) -> dict[str, object]:
    return {
        "reason": reason, "head": HEAD_SHA, "base": BASE_SHA,
        "run": [10, 1], "review": [None, "none"], "claim_sha": None,
    }


def test_terminal_failure_conclusions_pin():
    assert qe.TERMINAL_FAILURE_CONCLUSIONS == frozenset(
        {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "start_failure"})


@pytest.mark.parametrize(("blocker", "accepted", "expected"), [
    # Disagreement: PR_BASE_STALE refreshes and satisfies admit_evidence.refresh, not review_before_refresh or ci_failed.
    ("CI_BASE_STALE", True, (True, True, True, True, True, True, True)),
    ("PR_BASE_STALE", True, (True, True, False, True, False, True, True)),
    # Hidden blocker suppresses refresh/review_before_refresh/admit_evidence.refresh/ci_failed; review_ready still frees 2 parks.
    ("PR_REVIEW_NOT_APPROVED", True, (False, False, False, False, False, True, True)),
    ("PR_CLAIM_MISSING", True, (False, False, False, False, False, True, True)),
    ("CI_BASE_STALE", False, (True, True, False, True, True, True, True)),
    ("PR_BASE_STALE", False, (True, True, False, True, False, True, True)),
    ("PR_REVIEW_NOT_APPROVED", False, (False, False, False, False, False, False, False)),
    ("PR_CLAIM_MISSING", False, (False, False, False, False, False, False, False)),
])
def test_stale_base_admission_pins(blocker, accepted, expected):
    inspected = {**STALE_HEAD, "blocking_reason": blocker, "ci_review_accepted": accepted}
    got = (
        qe.refresh_eligible(inspected, red_renovate=False),
        qe.refresh_eligible(inspected, red_renovate=True),
        qe.review_before_refresh(inspected),
        qe.admit_evidence(inspected).refresh,
        qp.parked_changed(_park("ci_failed"), inspected),
        qp.parked_changed(_park("evidence_unavailable"), inspected),
        qp.parked_changed(_park("ci_stalled"), inspected),
    )
    assert got == expected


@pytest.mark.parametrize("conclusion", sorted(qe.TERMINAL_FAILURE_CONCLUSIONS))
@pytest.mark.parametrize(("blocker", "expected_red"), [
    ("CI_BASE_STALE", True),
    ("PR_BASE_STALE", True),
    ("PR_REVIEW_NOT_APPROVED", False),
])
def test_stale_base_red_renovate_failure_pins(conclusion, blocker, expected_red):
    inspected = {**STALE_HEAD, "blocking_reason": blocker, "ci_run_conclusion": conclusion}
    assert qe.refresh_eligible(inspected, red_renovate=False) is False
    assert qe.refresh_eligible(inspected, red_renovate=True) is expected_red


@pytest.mark.parametrize(("extra", "expected"), [
    ({"blocking_reason": "CI_PROFILE_INSUFFICIENT"}, (True, True, False, False, (SHA, None))),
    ({"blocking_reason": "PR_REVIEW_NOT_APPROVED"}, (False, True, False, False, (SHA, None))),
    ({"blocking_reason": "PR_CLAIM_MISSING"}, (False, True, False, False, (SHA, None))),
    ({"blocking_reason": "CI_PROFILE_INSUFFICIENT", "review_state": "approved"},
     (True, True, True, False, (None, "approved"))),
    ({"blocking_reason": "PR_REVIEW_NOT_APPROVED", "review_state": "approved"},
     (False, True, False, False, (None, "approved"))),
    ({"blocking_reason": "PR_CLAIM_MISSING", "review_state": "approved"},
     (False, True, False, False, (None, "approved"))),
    ({"blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_merge_profile": "checks/c2"},
     (True, False, False, True, (SHA, None))),
    ({"blocking_reason": "PR_CLAIM_MISSING", "ci_merge_profile": "checks/c2"},
     (False, False, False, True, (SHA, None))),
    ({"blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_review_accepted": False},
     (True, True, True, False, (None, "needs_full_run"))),
    ({"blocking_reason": "PR_REVIEW_NOT_APPROVED", "ci_review_accepted": False},
     (False, True, False, False, (None, "needs_full_run"))),
])
def test_narrowed_full_run_admission_pins(extra, expected):
    inspected = {**NARROW_HEAD, **extra}
    got = (
        qe.lands_next(inspected),
        qe.mark_needed(inspected, MARKS),
        qe.mark_due(inspected, MARKS),
        qa.needs_full_run(COALESCE_TURN, ROW, inspected),
        qr.review_target(MARKS, ROW, FACTS, 1, inspected),
    )
    assert got == expected


@pytest.mark.parametrize(("inspected", "expected"), [
    ({**OPEN_PR, "ci_state": "green"}, (True, False, (BASE_SHA, None))),
    (REVIEW_NARROW, (True, False, (SHA, None))),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE"}, (True, True, (SHA, None))),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE", "recorded_base_sha": None},
     (False, False, (None, "base_unknown"))),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE", "recorded_base_sha": "A" * 40},
     (False, False, (None, "base_unknown"))),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE", "recorded_base_sha": BASE_SHA},
     (True, False, (BASE_SHA, None))),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE", "refresh_first": True},
     (True, False, (None, "refresh_first"))),
    # Disagreement: review_target ignores failed_head when narrowed_run_accepted is True.
    ({**REVIEW_NARROW, "ci_reason": "CI_BASE_STALE", "ci_run_conclusion": "failure",
      "blocking_reason": "CI_BASE_STALE"}, (False, False, (SHA, None))),
    ({**OPEN_PR, "ci_state": "red", "ci_run_conclusion": "failure", "blocking_reason": "PR_CI_NOT_GREEN"},
     (False, False, (None, "PR_CI_NOT_GREEN"))),
    ({**REVIEW_NARROW, "blocking_reason": "PR_BASE_STALE"}, (False, False, (None, "PR_BASE_STALE"))),
    ({**OPEN_PR, "ci_state": "green", "blocking_reason": "PR_BASE_UNVERIFIED"},
     (False, False, (None, "PR_BASE_UNVERIFIED"))),
    ({**OPEN_PR, "ci_state": "unavailable", "blocking_reason": "CI_EVIDENCE_UNKNOWN",
      "ci_evidence_answer": "unknown", "ci_evidence_reason": "MISSING_JOB"},
     (False, False, (None, "ci_evidence_unknown:MISSING_JOB"))),
    ({**OPEN_PR, "ci_state": "green", "ci_evidence_answer": "unknown", "ci_evidence_reason": "MISSING_JOB"},
     (True, False, (BASE_SHA, None))),
])
def test_reviewable_admission_pins(inspected, expected):
    got = (
        qe.review_ready(inspected),
        qe.review_before_refresh(inspected),
        qr.review_target(MARKS, ROW, FACTS, 1, inspected),
    )
    assert got == expected


@pytest.mark.parametrize(("inspected", "expected_unmarked", "expected_marked"), [
    (READY, True, False),
    ({**READY, "ci_accepted_profile": "checks/c1"}, True, True),
    ({**READY, "ci_merge_profile": "checks/c2"}, True, True),
    ({**READY, "ci_state": "unavailable", "blocking_reason": "CI_PROFILE_INSUFFICIENT",
      "ci_run_conclusion": "success", "ci_merge_profile": "checks/c2"}, True, False),
    ({**READY, "ci_state": "pending", "blocking_reason": "CI_PROFILE_INSUFFICIENT",
      "ci_run_conclusion": "success", "ci_merge_profile": "checks/c2"}, False, False),
    ({**READY, "ci_accepted_profile": "checks/c1", "blocking_reason": "CI_BASE_STALE",
      "ci_run_conclusion": "success"}, False, False),
    ({**READY, "ci_accepted_profile": "checks/c1", "review_state": "not_approved"}, False, False),
    ({**READY, "ci_accepted_profile": "checks/c1", "mergeable": False}, False, False),
    ({**READY, "ci_accepted_profile": "checks/c1", "mergeable": None}, False, False),
    ({**READY, "ci_accepted_profile": "checks/c1", "mergeable": True}, True, True),
])
def test_ready_to_merge_now_pins(inspected, expected_unmarked, expected_marked):
    assert qa._ready_to_merge_now(inspected, qe.EvidenceRules(marks_candidates=False)) is expected_unmarked
    assert qa._ready_to_merge_now(inspected, MARKS) is expected_marked


@pytest.mark.parametrize(("inspected", "rules", "checks"), [
    ({**OPEN_PR, "ci_state": "green", "review_state": "approved"}, qe.EvidenceRules(), {
        "ci_accepted": True, "review_ready": True, "review_ready_reason": None,
        "review_before_refresh": False, "review_before_refresh_reason": "ci_not_green",
        "reviewable_ahead": True, "review_ahead_base": BASE_SHA, "review_ahead_reason": None,
        "batch_ci_ready": True, "batch_ci_reason": None, "refresh": False, "mark_reason": "disabled",
        "lands_next": True, "mergeable_now": True, "mergeable_now_reason": None, "park_ci_green": True}),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE", "refresh_first": True}, MARKS, {
        "review_ready": True, "review_before_refresh": False, "review_before_refresh_reason": "refresh_first",
        "reviewable_ahead": False, "review_ahead_base": None, "review_ahead_reason": "refresh_first",
        "refresh": True, "refresh_reason": None, "mark_due": False, "mark_reason": "refresh"}),
    ({**REVIEW_NARROW, "blocking_reason": "CI_BASE_STALE"}, MARKS, {
        "review_before_refresh": True, "review_before_refresh_reason": None,
        "reviewable_ahead": True, "review_ahead_base": SHA, "review_ahead_reason": None}),
    ({**NARROW_HEAD, "blocking_reason": "PR_REVIEW_NOT_APPROVED", "ci_review_accepted": False,
      "ci_merge_profile": "checks/c2"}, MARKS, {
        "reviewable_ahead": False, "review_ahead_reason": "needs_full_run",
        "narrowed_only": True, "batch_ci_ready": True, "mergeable_now_reason": "PR_REVIEW_NOT_APPROVED"}),
    ({**OPEN_PR, "ci_state": "red", "ci_run_conclusion": "failure", "blocking_reason": "CI_BASE_STALE"}, MARKS, {
        "failed_run": True, "failed_head": True, "batch_ci_failed": True, "refresh": False,
        "refresh_reason": "failed", "refresh_red_renovate": True, "batch_ci_ready": False,
        "batch_ci_reason": "ci_not_green", "review_ready": False, "review_ready_reason": "failed"}),
    ({**READY, "queue_hold": True}, MARKS, {
        "lands_next": False, "mark_reason": "held", "mergeable_now": False, "mergeable_now_reason": "held"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "merge_eligible": False, "claim_error": "PR_CLAIM_MISSING"}, MARKS, {
        "mark_reason": "green", "mergeable_now": False, "mergeable_now_reason": "ci_not_green"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "claim_error": "PR_CLAIM_MISSING"}, MARKS, {
        "mergeable_now": False, "mergeable_now_reason": "claim_invalid"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "pr_state": "draft"}, MARKS, {
        "mergeable_now": False, "mergeable_now_reason": "not_open"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "mergeable": None}, MARKS, {
        "mergeable_now": False, "mergeable_now_reason": "PR_MERGEABILITY_UNKNOWN"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "review_state": "not_approved"}, MARKS, {
        "mergeable_now": False, "mergeable_now_reason": "not_approved"}),
    ({**READY, "ci_accepted_profile": "checks/c1", "merge_candidate": True}, MARKS, {
        "mark_needed": False, "mark_reason": "marked", "mergeable_now": True}),
])
def test_admit_evidence_questions_and_reasons(inspected, rules, checks):
    adm = qe.admit_evidence(inspected, rules)
    for field, value in checks.items():
        assert getattr(adm, field) == value
    with pytest.raises(FrozenInstanceError):
        adm.ci_accepted = False  # type: ignore[misc]


def test_admit_evidence_type_errors_and_fresh_land_read():
    assert qe.admit_evidence({"ci_state": [], "merge_candidate": False}, qe.EvidenceRules(False)).mark_needed is False
    with pytest.raises(TypeError):
        qe.admit_evidence({"ci_state": [], "merge_candidate": False}, MARKS)
    for bad in ({"blocking_reason": []}, {"renovate_hold": {}}):
        with pytest.raises(TypeError):
            qe.admit_evidence(bad)
    assert qe.batch_ci_failed({"renovate_hold": {}}) is False
    calls = []
    fresh = {"ok": True, **READY, "head_sha": HEAD_SHA, "base_sha": BASE_SHA,
             "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_state": "pending", "ci_run_conclusion": "success"}
    gate = SimpleNamespace(
        inspect=lambda repo, pr: calls.append(("inspect", pr)) or fresh,
        mark_candidate=lambda repo, pr, on: calls.append(("mark", pr, on)) or {"ok": True, "changed": True},
        merge=lambda *a: calls.append(("merge", a)) or {"ok": True})
    turn = qt.RepositoryTurn("repo", gate, lambda: 0.0, qt.TurnRules(evidence=MARKS))
    result, marked, refused = ql.land(turn, {"active": {"pr": 1}}, lambda _r: False)
    assert (result["reason"], marked, refused) == (ql.CANDIDATE_MARKED, True, False)
    assert [c[0] for c in calls] == ["inspect", "mark"]
