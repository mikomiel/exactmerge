"""What one "inspect" answer says about the CI and review evidence of a pull request.

The functions are pure. They read the answer of the ``inspect`` operation and say what a
merge queue may do next. The command only prints their results. Nothing here permits a
merge. ``docs/queue-evidence.md`` has the fields and the rules.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .operations import AnswerUnusable, read_answer
from .queue_order import RENOVATE_LABELS_UNKNOWN
from .queue_state import CONSENT_REASONS, SHA

#: Run conclusions that mean the run failed. ``evidence.FAILED_JOB_CONCLUSIONS`` differs:
#: it has two of these and selects job logs, so do not use it here. GitHub reports
#: ``startup_failure``; an adapter can report ``start_failure``, as in ``evidence``.
TERMINAL_FAILURE_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "start_failure"})
#: A ``renovate_hold`` that keeps a Renovate pull request out of the next landing.
RENOVATE_HOLD_REASONS = CONSENT_REASONS | {RENOVATE_LABELS_UNKNOWN, "renovate_consent_missing"}
CLAIM_ERROR_CODES = frozenset({
    "PR_CLAIM_MISSING", "PR_CLAIM_MALFORMED", "PR_CLAIM_OUTDATED_HEAD", "PR_CLAIM_OVERSIZED"})
_STALE_BASE = frozenset({"CI_BASE_STALE", "PR_BASE_STALE"})


def is_renovate_hold(hold: object) -> bool:
    """Whether ``hold`` is a text in ``RENOVATE_HOLD_REASONS``. A value of another type is not."""
    return isinstance(hold, str) and hold in RENOVATE_HOLD_REASONS


@dataclass(frozen=True)
class EvidenceRules:
    """What a repository expects of CI.

    ``marks_candidates`` says that CI runs in full only on a marked merge candidate.
    A run of ``full_profile`` is the full run, and ``narrowed_profile`` the smaller one.
    """

    marks_candidates: bool = False
    full_profile: str = "checks/c1"
    narrowed_profile: str = "checks/c2"


def refresh_eligible(inspected: Mapping[str, Any], *, red_renovate: bool = False) -> bool:
    """Whether a run on an older base is a reason to refresh the branch.

    The run must have succeeded. With ``red_renovate`` a failed run counts too.
    """
    conclusion = inspected.get("ci_run_conclusion")
    return (inspected.get("blocking_reason") in _STALE_BASE
            and (conclusion == "success"
                 or red_renovate and conclusion in TERMINAL_FAILURE_CONCLUSIONS))


def batch_ci_failed(inspected: Mapping[str, Any]) -> bool:
    """Whether the CI run failed, also on an old base. Only the election can rerun or park it."""
    end, blocker = inspected.get("ci_run_conclusion"), inspected.get("blocking_reason")
    return (isinstance(end, str) and end in TERMINAL_FAILURE_CONCLUSIONS
            and blocker != "PR_REVIEW_CHANGES_REQUESTED"
            and (inspected.get("ci_state") in {"red", "unavailable"} or blocker in _STALE_BASE))


def failed_run(inspected: Mapping[str, Any]) -> bool:
    """Whether the CI run of the head is confirmed as failed."""
    return (inspected.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS
            and inspected.get("ci_state") in {"red", "unavailable"})


def failed_head(inspected: Mapping[str, Any]) -> bool:
    """``failed_run``, or a run that failed on an older base and reads as pending."""
    return failed_run(inspected) or (
        inspected.get("ci_reason") == "CI_BASE_STALE"
        and inspected.get("ci_state") == "pending"
        and inspected.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS)


def lands_next(inspected: Mapping[str, Any]) -> bool:
    """Whether nothing holds the pull request and its CI succeeded.

    A successful run that is only too narrow counts: the full run comes later.
    """
    if (inspected.get("queue_hold")
            or inspected.get("renovate_hold") in RENOVATE_HOLD_REASONS
            or inspected.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED"
            or inspected.get("mergeable") is False):
        return False
    return (inspected.get("ci_state") == "green"
            or (inspected.get("blocking_reason") == "CI_PROFILE_INSUFFICIENT"
                and inspected.get("ci_run_conclusion") == "success"))


def approved(inspected: Mapping[str, Any]) -> bool:
    """Approved on this base, or by a delegated review of this head on an older one."""
    return (inspected.get("review_state") == "approved"
            or inspected.get("latest_delegated_review_state") == "APPROVED")


def full_run_due(inspected: Mapping[str, Any]) -> bool:
    """Whether the full run may start: the head is approved, or a review would refuse it.

    Only ``ci_review_accepted`` of ``true`` says that a review accepts the CI of the head.
    """
    return approved(inspected) or inspected.get("ci_review_accepted") is not True


def evidence_unknown(inspected: Mapping[str, Any]) -> str | None:
    """The reason to report when the gate could not decide the CI evidence, else ``None``."""
    if inspected.get("ci_evidence_answer") != "unknown":
        return None
    return f"ci_evidence_unknown:{inspected.get('ci_evidence_reason')}"


def mark_needed(inspected: Mapping[str, Any], rules: EvidenceRules) -> bool:
    """Whether a merge candidate needs the mark that starts a new full run.

    It needs none with a current full green run, or with a narrowed run that is enough to
    merge this change. A missing or unknown ``ci_merge_profile`` keeps the mark.
    """
    return (rules.marks_candidates
            and inspected.get("merge_candidate") is not True
            and not (inspected.get("ci_state") == "green"
                     and inspected.get("ci_accepted_profile") == rules.full_profile
                     and not refresh_eligible(inspected))
            and not (inspected.get("ci_state") in {"green", "pending"}
                     and inspected.get("ci_merge_profile") == rules.narrowed_profile))


def mark_due(inspected: Mapping[str, Any], rules: EvidenceRules, *,
             red_renovate: bool = False) -> bool:
    """Whether to set the mark now. A head that needs a refresh is marked after it."""
    return (not refresh_eligible(inspected, red_renovate=red_renovate)
            and lands_next(inspected)
            and full_run_due(inspected)
            and mark_needed(inspected, rules))


def narrowed_run_accepted(inspected: Mapping[str, Any]) -> bool:
    """Whether a head that is not green has CI that a review accepts."""
    return inspected.get("ci_review_accepted") is True and inspected.get("ci_state") != "green"


def review_ready(inspected: Mapping[str, Any]) -> bool:
    """Whether a review can start before its turn: accepted CI and a known base."""
    if (failed_head(inspected)
            or inspected.get("blocking_reason") in {"PR_BASE_STALE", "PR_BASE_UNVERIFIED"}):
        return False
    if inspected.get("ci_state") == "green":
        base = inspected.get("base_sha")
        return isinstance(base, str) and SHA.fullmatch(base) is not None
    recorded = inspected.get("recorded_base_sha")
    return (
        narrowed_run_accepted(inspected)
        and inspected.get("ci_run_conclusion") == "success"
        and isinstance(recorded, str)
        and SHA.fullmatch(recorded) is not None
    )


def review_before_refresh(inspected: Mapping[str, Any]) -> bool:
    """Whether a head without approval, with a successful run on an older base, gets its review before a refresh.

    The review then uses the recorded base, so that one must be known and differ.
    """
    recorded, mergeable = inspected.get("recorded_base_sha"), inspected.get("mergeable", True)
    return (inspected.get("blocking_reason") == "CI_BASE_STALE"
            and inspected.get("ci_run_conclusion") == "success"
            and not approved(inspected)
            and inspected.get("refresh_first") is not True
            and mergeable is not None and mergeable is not False
            and narrowed_run_accepted(inspected)
            and isinstance(recorded, str) and SHA.fullmatch(recorded) is not None
            and recorded != inspected.get("base_sha"))


@dataclass(frozen=True)
class EvidenceAdmission:
    """Named answers and negative reason codes for all evidence admission questions."""

    ci_accepted: bool
    review_ready: bool
    review_ready_reason: str | None
    review_before_refresh: bool
    review_before_refresh_reason: str | None
    reviewable_ahead: bool
    review_ahead_base: str | None
    review_ahead_reason: str | None
    batch_ci_ready: bool
    batch_ci_reason: str | None
    refresh: bool
    refresh_reason: str | None
    refresh_red_renovate: bool
    full_run_due: bool
    mark_needed: bool
    mark_due: bool
    mark_due_red_renovate: bool
    mark_reason: str | None
    narrowed_only: bool
    lands_next: bool
    mergeable_now: bool
    mergeable_now_reason: str | None
    failed_run: bool
    failed_head: bool
    park_ci_green: bool
    batch_ci_failed: bool
    evidence_unknown: str | None


def admit_evidence(inspected: Mapping[str, Any], rules: EvidenceRules | None = None) -> EvidenceAdmission:
    """Evaluate all CI and review evidence admission questions over one ``inspect`` answer."""
    if rules is None:
        rules = EvidenceRules()
    ci_state, blocker = inspected.get("ci_state"), inspected.get("blocking_reason")
    conclusion = inspected.get("ci_run_conclusion")
    base_sha, recorded = inspected.get("base_sha"), inspected.get("recorded_base_sha")
    green, succeeded = ci_state == "green", conclusion == "success"
    is_approved, narrowed, unknown = approved(inspected), narrowed_run_accepted(inspected), evidence_unknown(inspected)
    refresh, refresh_red = refresh_eligible(inspected), refresh_eligible(inspected, red_renovate=True)
    failed, head_failed, batch_failed = failed_run(inspected), failed_head(inspected), batch_ci_failed(inspected)
    mergeable, mergeable_def = inspected.get("mergeable"), inspected.get("mergeable", True)
    renovate_held = inspected.get("renovate_hold") in RENOVATE_HOLD_REASONS
    held = bool(inspected.get("queue_hold")) or renovate_held
    lands, full_due, needed = lands_next(inspected), full_run_due(inspected), mark_needed(inspected, rules)
    due, due_red = not refresh and lands and full_due and needed, not refresh_red and lands and full_due and needed
    base_ok = isinstance(base_sha, str) and SHA.fullmatch(base_sha) is not None
    rec_ok = isinstance(recorded, str) and SHA.fullmatch(recorded) is not None
    refresh_reason = (None if refresh
                      else "failed" if blocker in _STALE_BASE and conclusion in TERMINAL_FAILURE_CONCLUSIONS
                      else str(blocker or "ci_not_green"))
    mark_reason = (None if due else "refresh" if refresh else "held" if held
                   else "not_mergeable" if mergeable is False
                   else "changes_requested" if blocker == "PR_REVIEW_CHANGES_REQUESTED"
                   else "ci_not_green" if not lands
                   else "not_approved" if not full_due else "disabled" if not rules.marks_candidates
                   else "marked" if inspected.get("merge_candidate") is True
                   else "green" if (green and inspected.get("ci_accepted_profile") == rules.full_profile)
                   else "narrowed")
    if head_failed:
        ready, ready_reason = False, "failed"
    elif blocker in {"PR_BASE_STALE", "PR_BASE_UNVERIFIED"}:
        ready, ready_reason = False, blocker
    elif green:
        ready, ready_reason = base_ok, None if base_ok else "base_unknown"
    elif not (narrowed and succeeded):
        ready, ready_reason = False, "ci_not_green"
    else:
        ready, ready_reason = rec_ok, None if rec_ok else "base_unknown"
    rbr_reason = ("ci_not_green" if blocker != "CI_BASE_STALE" or not succeeded
                  else "approved" if is_approved
                  else "refresh_first" if inspected.get("refresh_first") is True
                  else "not_mergeable" if mergeable_def is None or mergeable_def is False
                  else "ci_not_green" if not narrowed
                  else "base_unknown" if not rec_ok or recorded == base_sha else None)
    if inspected.get("refresh_first") is True:
        ahead_base, ahead_reason = None, "refresh_first"
    elif blocker in {"PR_BASE_STALE", "PR_BASE_UNVERIFIED"}:
        ahead_base, ahead_reason = None, blocker
    elif (rules.marks_candidates and not green and not narrowed
          and blocker not in {"CI_RUN_QUEUED", "CI_RUN_IN_PROGRESS"}
          and inspected.get("merge_candidate") is not True
          and inspected.get("ci_required_profile") == rules.full_profile):
        ahead_base, ahead_reason = None, unknown or "needs_full_run"
    elif not green and not narrowed and not refresh:
        ahead_base, ahead_reason = None, unknown or str(blocker or "ci_not_green")
    else:
        target = base_sha if green else recorded
        ahead_base, ahead_reason = (target, None) if (base_ok if green else rec_ok) else (None, "base_unknown")
    batch_ready = green or (succeeded and ci_state != "red")
    if renovate_held:
        merge_now, merge_reason = False, "held"
    elif due:
        merge_now, merge_reason = False, "needs_full_run"
    elif "merge_eligible" in inspected:
        merge_now = inspected.get("merge_eligible") is True
        merge_reason = None if merge_now else str(blocker or "ci_not_green")
    elif inspected.get("pr_state", "open") != "open":
        merge_now, merge_reason = False, "not_open"
    elif inspected.get("queue_hold"):
        merge_now, merge_reason = False, "held"
    elif not ((green and not blocker) or (
            blocker == "CI_PROFILE_INSUFFICIENT" and ci_state not in {"pending", "red"} and not failed)):
        merge_now, merge_reason = False, str(blocker or "ci_not_green")
    elif inspected.get("review_state") != "approved":
        merge_now, merge_reason = False, "not_approved"
    elif inspected.get("claim_error") in CLAIM_ERROR_CODES:
        merge_now, merge_reason = False, "claim_invalid"
    elif mergeable_def is None:
        merge_now, merge_reason = False, "PR_MERGEABILITY_UNKNOWN"
    elif mergeable_def is False:
        merge_now, merge_reason = False, "not_mergeable"
    else:
        merge_now, merge_reason = True, None
    park_green = (green or (blocker == "CI_BASE_STALE" and succeeded)
                  or (blocker == "CI_PROFILE_INSUFFICIENT" and inspected.get("ci_review_accepted") is True and succeeded))
    narrowed_only = (inspected.get("ci_merge_profile") == rules.narrowed_profile
                     and inspected.get("ci_accepted_profile") != rules.full_profile)
    return EvidenceAdmission(
        ci_accepted=green or (narrowed and succeeded),
        review_ready=ready, review_ready_reason=ready_reason,
        review_before_refresh=rbr_reason is None, review_before_refresh_reason=rbr_reason,
        reviewable_ahead=ahead_reason is None, review_ahead_base=ahead_base, review_ahead_reason=ahead_reason,
        batch_ci_ready=batch_ready, batch_ci_reason=None if batch_ready else "ci_not_green",
        refresh=refresh, refresh_reason=refresh_reason, refresh_red_renovate=refresh_red,
        full_run_due=full_due, mark_needed=needed, mark_due=due, mark_due_red_renovate=due_red,
        mark_reason=mark_reason, narrowed_only=narrowed_only,
        lands_next=lands, mergeable_now=merge_now, mergeable_now_reason=merge_reason,
        failed_run=failed, failed_head=head_failed, park_ci_green=park_green,
        batch_ci_failed=batch_failed, evidence_unknown=unknown)


def _results(inspected: Mapping[str, Any], rules: EvidenceRules) -> dict[str, Any]:
    adm = admit_evidence(inspected, rules)
    return {
        "refresh_eligible": adm.refresh,
        "refresh_eligible_red_renovate": adm.refresh_red_renovate,
        "failed_run": adm.failed_run,
        "failed_head": adm.failed_head,
        "lands_next": adm.lands_next,
        "approved": approved(inspected),
        "full_run_due": adm.full_run_due,
        "evidence_unknown": adm.evidence_unknown,
        "mark_needed": adm.mark_needed,
        "mark_due": adm.mark_due,
        "mark_due_red_renovate": adm.mark_due_red_renovate,
        "narrowed_run_accepted": narrowed_run_accepted(inspected),
        "review_ready": adm.review_ready,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m merge_guard.queue_evidence",
                                     description="Show what an inspect answer allows. Writes nothing.")
    parser.add_argument("--inspected", required=True, metavar="FILE", help="'-' is standard input")
    parser.add_argument("--marks-candidates", action="store_true",
                        help="CI runs in full only on a marked merge candidate")
    args = parser.parse_args(argv)
    try:
        result = _results(read_answer(args.inspected), EvidenceRules(args.marks_candidates))
    except (AnswerUnusable, TypeError):  # TypeError: a value of a wrong type
        code = "queue_inspection_unusable"
        print(json.dumps({"error": code}))
        print(f"merge_guard_refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
