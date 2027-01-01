"""Who can get a review before its turn, over which base, and the command that shows it."""

from __future__ import annotations

import json
import os

import pytest

from exactmerge import queue_order as qo
from exactmerge import queue_parks as qp
from exactmerge import queue_review as qr
from exactmerge.queue_evidence import EvidenceRules

A, B, C, E = "a" * 40, "b" * 40, "c" * 40, "e" * 40
RULES, MARKS = qo.QueueRules("operator"), EvidenceRules(marks_candidates=True)
GREEN = {"ci_state": "green", "ci_run_conclusion": "success"}
PENDING = {"ci_state": "pending", "ci_run_conclusion": None}
STALE = {"ci_state": "pending", "blocking_reason": "CI_BASE_STALE"}
NARROW = {"ci_state": "pending", "blocking_reason": "CI_PROFILE_INSUFFICIENT", "ci_review_accepted": True}
REJECTED = {"blocking_reason": "PR_REVIEW_CHANGES_REQUESTED", "review_state": "changes_requested"}
COMMENTS = {"agent_comments_pending": True, "agent_comment_review_base": E}
FULL = {**PENDING, "ci_required_profile": "checks/c1"}
UNKNOWN = {"ci_evidence_answer": "unknown", "ci_evidence_reason": "X"}


def facts(numbers, *, low=(), renovate=(), **listed):
    labels = {str(n): ["queue/low"] if n in low else ["renovate"] if n in renovate else [] for n in numbers}
    return qo.listing_facts({"labels": labels, "head_refs": {}, **listed}, list(numbers), RULES)


def row(**changes):
    return {"active": None, "parked": {}, **changes}


def order(numbers, state, **listed):
    return qr.review_order(state, facts(numbers, **listed), list(numbers))


@pytest.mark.parametrize(("state", "expected"), [
    ({}, [1, 2, 3, 4]), ({"review_ahead": 2}, [3, 4, 1, 2]), ({"serial_due": 3}, [3, 1, 2, 4]),
    ({"serial_due": 9}, [1, 2, 3, 4]),
    ({"active": {"pr": 4}, "serial_due": 3, "review_ahead": 1}, [4, 2, 3, 1]),
    ({"parked": {"2": {"reason": "ci_failed"}, "3": {"reason": "stuck"}, "4": {"reason": "author_hold"}}}, [1, 2]),
])
def test_the_order(state, expected):
    assert order([1, 2, 3, 4], row(**state)) == (expected, [])


def test_a_draft_a_held_one_and_a_staging_one_are_in_no_list():
    listed = {"drafts": [1], "labels": {"1": [], "2": ["gate/hold"], "3": [], "4": ["queue/low"], "5": []},
              "head_refs": {"3": "mq/main/staging-1"}}
    assert order([1, 2, 3, 4, 5], row(review_ahead=4), **listed) == ([5, 4], [])
    assert order([1, 2, 3, 4, 5], row(), **{**listed, "head_refs": None}) == ([], [])


def test_a_deep_queue_withholds_the_low_ones_but_not_the_first():
    numbers, low = list(range(1, 17)), (3, 5, 7)
    rest = [n for n in numbers if n not in low]
    assert order(numbers, row(review_ahead=3), low=low) == (rest[2:] + rest[:2], [5, 7, 3])
    assert order(numbers, row(serial_due=5), low=low) == ([5, *rest], [3, 7])
    assert order(numbers, row(active={"pr": 5}, serial_due=3), low=low) == ([5, *rest, 3], [7])
    assert order(numbers, row(normal_streak=5), low=low) == ([*low, *rest], [])


def target(changes, *, rules=MARKS, renovate=False, **state):
    inspected = {"ok": True, "pr_state": "open", "head_sha": A, "base_sha": B, "recorded_base_sha": C, **GREEN,
                 "review_state": "not_approved", "mergeable": True, **changes}
    inspected = {key: value for key, value in inspected.items() if value is not ...}  # ... stands for an absent key
    return qr.review_target(rules, row(**state), facts([2], renovate=[2] if renovate else []), 2, inspected)


@pytest.mark.parametrize(("changes", "expected"), [
    ({}, B), (STALE, C), (NARROW, C), ({**NARROW, **GREEN}, B),
    ({**REJECTED, **COMMENTS}, E), ({**REJECTED, **COMMENTS, **NARROW, **REJECTED}, E), (COMMENTS, B),
    ({"label_history": ["other"]}, B), ({"claim_error": "OTHER"}, B), ({"mergeable": None}, B),
    ({"refresh_first": 1}, B), ({"renovate_hold": "other"}, B),
    ({**STALE, "ci_required_profile": "checks/c2"}, C),
    ({**FULL, **NARROW}, C), ({**GREEN, "ci_required_profile": "checks/c1"}, B),
])
def test_the_base(changes, expected):
    assert target(changes) == (expected, None)


@pytest.mark.parametrize(("changes", "reason"), [
    *[({"pr_state": state}, f"pr_{state}") for state in ("draft", "closed", "merged")],
    ({"queue_hold": True}, "held"), ({"renovate_hold": "renovate_major"}, "held"),
    *[({"label_history": history}, "consent_missing") for history in (["major"], None, [7])],
    ({"claim_error": "PR_CLAIM_MISSING"}, "claim_error:PR_CLAIM_MISSING"),
    ({"review_state": "approved", **COMMENTS}, "approved"), ({"latest_delegated_review_state": "APPROVED"}, "approved"),
    ({**STALE, "ci_run_conclusion": "success", "latest_delegated_review_state": "APPROVED"}, "approved"),
    ({**REJECTED, **COMMENTS, "mergeable": False}, "not_mergeable"),
    (REJECTED, "changes_requested"), ({**REJECTED, **COMMENTS, **PENDING}, "changes_requested"),
    ({**REJECTED, **COMMENTS, **NARROW, **REJECTED, "ci_state": "red", "ci_run_conclusion": "failure"}, "changes_requested"),
    ({**REJECTED, "agent_comments_pending": True}, "changes_requested"),
    ({"refresh_first": True, "blocking_reason": "PR_BASE_STALE"}, "refresh_first"),
    *[({"blocking_reason": code}, code) for code in ("PR_BASE_STALE", "PR_BASE_UNVERIFIED")],
    ({**STALE, "ci_required_profile": "checks/c1"}, "needs_full_run"), ({**FULL, "merge_candidate": 1}, "needs_full_run"),
    ({**FULL, **UNKNOWN}, "ci_evidence_unknown:X"),
    *[({**FULL, "blocking_reason": code}, code) for code in ("CI_RUN_QUEUED", "CI_RUN_IN_PROGRESS")],
    ({**STALE, "ci_run_conclusion": "failure"}, "CI_BASE_STALE"), ({**FULL, "merge_candidate": True}, "ci_not_green"), (PENDING, "ci_not_green"),
    ({**PENDING, "blocking_reason": "CI_RUN_MISSING"}, "CI_RUN_MISSING"),
    ({**PENDING, **UNKNOWN, "blocking_reason": "CI_RUN_MISSING"}, "ci_evidence_unknown:X"),
    *[({"base_sha": base}, "base_unknown") for base in (None, "x", [B])],
    ({**NARROW, "recorded_base_sha": None}, "base_unknown"), ({**STALE, "recorded_base_sha": A[:39]}, "base_unknown"),
])
def test_why_there_is_no_base(changes, reason):
    assert target(changes) == (None, reason)


def test_the_first_reason_wins():
    changes = {"pr_state": "draft", "queue_hold": True, "label_history": ["major"], "claim_error": "PR_CLAIM_MISSING",
               "review_state": "approved", "mergeable": False, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED",
               "refresh_first": True}
    seen = []
    while changes:  # take away the cause of each reason
        seen.append(target(changes, **parked("stuck"))[1])
        del changes[next(iter(changes))]
    assert seen == ["pr_draft", "held", "consent_missing", "claim_error:PR_CLAIM_MISSING", "approved", "not_mergeable",
                    "parked", "parked"]
    assert target({**REJECTED, "refresh_first": True}) == (None, "changes_requested")


@pytest.mark.parametrize("head", [None, "x", [A], A + "\n", ...])
def test_a_head_that_is_not_known_ends_no_park_and_gets_no_base(head):
    for more, state in (({}, {}), ({**REJECTED, **COMMENTS}, parked("changes_requested")), ({}, parked("changes_requested")),
                        ({}, {"consented": {"2": [A, "renovate_major"]}})):
        assert target({**more, "head_sha": head}, **state) == (None, "head_unknown")
    assert target({"queue_hold": True, "head_sha": head}) == (None, "held")


def test_only_a_repository_that_marks_candidates_waits_for_the_full_run():
    changes = {**STALE, "ci_required_profile": "checks/c1"}
    assert target(changes, rules=EvidenceRules()) == (C, None)
    assert target({**changes, "merge_candidate": True}) == (C, None)


def test_the_consent_must_be_for_this_head():
    history = {"label_history": ["major"]}
    assert target(history, consented={"2": [A, "renovate_major"]}) == (B, None)
    assert target(history, consented={"2": [C, "renovate_major"]}) == (None, "consent_stale")
    assert target(history, consented={"3": [A, "renovate_major"]}) == (None, "consent_missing")


def parked(reason, **changes):
    return {"parked": {"2": {**qp.park_record({"head_sha": A, "base_sha": B, "ci_run_id": 7, "ci_run_attempt": 1}, reason,
                                                 lambda: 5), **changes}}}


@pytest.mark.parametrize(("changes", "park", "expected"), [
    ({}, parked("ci_failed"), (B, None)), (PENDING, parked("ci_failed"), (None, "parked")),
    ({}, parked("changes_requested", head=C), (B, None)), ({}, parked("changes_requested", review=[None, "none"]), (None, "parked")),
    ({**REJECTED, **COMMENTS}, parked("changes_requested"), (E, None)),
    ({**REJECTED, **COMMENTS}, parked("changes_requested", head=C), (E, None)),
    # The rejection is gone, but the comments are for the parked head. On another one the park ends as usual.
    (COMMENTS, parked("changes_requested"), (E, None)), (COMMENTS, parked("changes_requested", head=C), (B, None)),
    # Comments answer only the park of a requested change.
    ({**REJECTED, **COMMENTS}, parked("ci_failed"), (None, "parked")),
    (COMMENTS, parked("ci_failed"), (B, None)),
    ({"review_state": "approved"}, parked("stuck"), (None, "approved")),
])
def test_a_park(changes, park, expected):
    assert target(changes, **park) == expected


def test_comments_do_not_ask_for_a_review_of_a_renovate_pull_request():
    assert target({**REJECTED, **COMMENTS}, renovate=True) == (None, "changes_requested")
    assert target({**REJECTED, **COMMENTS}, renovate=True, **parked("changes_requested")) == (None, "parked")


LISTING = {"ok": True, "pull_requests": [4, 2, 3], "head_refs": {}}


def run(tmp_path, capsys, number, *options, listing=LISTING, **changes):
    tmp_path.chmod(0o700)
    paths = {name: tmp_path / name for name in ("state", "listing", "inspected")}
    paths["state"].write_text(json.dumps({"version": 1, "cursor": 0, "repositories": {
        "example": row(review_ahead=2, **parked("stuck")) if number == 2 else row(review_ahead=2)}}))
    paths["state"].chmod(0o600)
    paths["listing"].write_text(json.dumps(listing))
    paths["inspected"].write_text(json.dumps(
        {"ok": True, "head_sha": A, "base_sha": B, "recorded_base_sha": C, **GREEN, **changes}))
    code = qr.main(["--repository", "example", "--from", "example", "--operator", "x", "--pr", str(number),
                    *(word for name, path in paths.items() for word in (f"--{name}", str(path))), *options])
    assert sorted(path.name for path in tmp_path.iterdir()) == ["inspected", "listing", "state"]
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_command_shows_the_order_and_one_target(tmp_path, capsys):
    shown = {"from": "example", "order": [3, 4, 2], "withheld": [], "pr": 3, "base": B, "reason": None}
    assert run(tmp_path, capsys, 3) == (0, shown)
    full = {**STALE, "ci_required_profile": "checks/c1"}
    assert run(tmp_path, capsys, 3, **full) == (0, {**shown, "base": C})
    assert run(tmp_path, capsys, 3, "--marks-candidates", **full) == (0, {**shown, "base": None, "reason": "needs_full_run"})
    # It would have a base, but its park keeps it out of the order.
    assert run(tmp_path, capsys, 2) == (0, {**shown, "order": [3, 4], "pr": 2, "base": None, "reason": "not_in_order"})
    # A deep queue withholds 3, and it still has a base.
    deep = {**LISTING, "pull_requests": list(range(2, 18)), "labels": {str(n): ["queue/low"] * (n == 3) for n in range(2, 18)}}
    assert run(tmp_path, capsys, 3, listing=deep) == (0, {**shown, "order": [*range(4, 18), 2], "withheld": [3]})


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_command_refuses_unusable_files(tmp_path, tmp_path_factory, capsys):
    assert run(tmp_path, capsys, 3, listing=[]) == (2, {"error": "queue_listing_unusable"})
    for changes in ({"ok": False}, {"blocking_reason": []}):
        assert run(tmp_path, capsys, 3, **changes) == (2, {"error": "queue_inspection_unusable"})
    for name, code in (("absent", "DIRECTORY_UNAVAILABLE"), ("x" * 300, "FILE_UNSAFE")):  # the last --state counts
        assert run(tmp_path, capsys, 3, "--state", str(tmp_path / name / "state")) == (2, {"error": f"AUTOMERGE_STATE_{code}"})
    deep = tmp_path_factory.mktemp("deep") / "state"
    deep.write_text("[" * 100_000 + "]" * 100_000)
    deep.chmod(0o600)
    assert run(tmp_path, capsys, 3, "--state", str(deep)) == (2, {"error": "AUTOMERGE_STATE_INVALID"})


@pytest.mark.parametrize("wrong", [("--from", "other"), ("--operator", "")])
def test_the_command_refuses_wrong_arguments(tmp_path, capsys, wrong):
    with pytest.raises(SystemExit):
        run(tmp_path, capsys, 3, *wrong)
