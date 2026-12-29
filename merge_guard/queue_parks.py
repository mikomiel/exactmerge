"""Why a merge queue parks a pull request, and what ends the park.

The functions read one park record, one ``inspect`` answer or the result of one pass.
Only ``stuck`` changes its input: it counts in the active record. The command reads the
queue state and an ``inspect`` answer, and it writes nothing. Nothing here permits a
merge. ``docs/queue-parks.md`` has the rules.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Collection, Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .operations import NOT_OFFERED, AnswerUnusable, read_answer
from .queue_evidence import (
    RENOVATE_HOLD_REASONS,
    TERMINAL_FAILURE_CONCLUSIONS,
    failed_run,
    review_ready,
)
from .queue_order import AUTHOR_HOLD, RENOVATE_LABELS_UNKNOWN
from .queue_state import (
    DIGEST,
    QUEUE_CODE,
    SHA,
    QueueStateError,
    QueueStore,
    parked_details,
)

#: A review that could not run or whose result cannot be used.
REVIEW_EXECUTION_FAILURE_CODES = frozenset({
    "REVIEW_INCOMPLETE", "REVIEW_EXECUTION_UNCERTAIN", "REVIEW_CLEANUP_UNKNOWN",
    "REVIEW_PUBLICATION_UNCERTAIN", "REVIEW_SUPERVISOR_UNAVAILABLE", "REVIEW_SUPERVISOR_INVALID",
    "REVIEW_RESULT_INVALID", "DELEGATED_REVIEW_READBACK_FAILED", "REVIEW_EXECUTION_FAILED",
    "REVIEW_SNAPSHOT_UNSUPPORTED", "REVIEW_NATIVE_IDENTITY_UNVERIFIED", "REVIEW_RECEIPT_INVALID",
    "REVIEW_RECEIPT_WRITE_FAILED", "CURRENT_REVIEW_FINDINGS_TOO_LARGE", "REVIEW_DIFF_TOO_LARGE",
    "REVIEW_COMMENT_REREVIEWS_EXHAUSTED", "REVIEW_PRIVATE_FILTER_UNAVAILABLE"})
CLAIM_ERROR_CODES = frozenset({
    "PR_CLAIM_MISSING", "PR_CLAIM_MALFORMED", "PR_CLAIM_OUTDATED_HEAD", "PR_CLAIM_OVERSIZED"})
#: The result of a pass that read a hold from the pull request itself.
QUEUE_HOLD_RESULT = "PR_QUEUE_HOLD"
#: Pass as ``base`` or ``claim_sha`` to ``park_record`` to omit that key.
_OMIT: Any = object()
_UNSET: Any = object()
STUCK_PASS_LIMIT = 10
#: Waits with their own deadline, and refusals that say nothing about the pull request.
STUCK_EXEMPT = frozenset({
    "CI_RUN_IN_PROGRESS", "CI_RUN_QUEUED", "CI_RUN_MISSING", "CI_PROFILE_PENDING", "CI_BASE_STALE",
    "PR_BASE_STALE", "PR_CI_NOT_GREEN", "PR_MERGEABILITY_UNKNOWN", "PASS_DEADLINE", "GATE_LOCK_BUSY"})
_STALE_BASE = frozenset({"CI_BASE_STALE", "PR_BASE_STALE"})
_REVIEW_EVIDENCE_KEYS = ("review_error", "review_error_detail", "recovery_action")


@dataclass(frozen=True)
class ReviewClassification:
    """What one ``review_attempt`` answer means across selection, active polling, and overtake."""

    kind: str
    reason: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    park_reason: str | None = None
    waits: bool = False
    stop: bool = False
    warning_code: str | None = None


def review_failure_park(result: Mapping[str, Any]) -> str | None:
    """The park reason for a review failure code, or ``None`` if it should not park."""
    reason = result.get("reason")
    if (isinstance(reason, str) and reason in REVIEW_EXECUTION_FAILURE_CODES
            and (reason != "REVIEW_INCOMPLETE" or result.get("recovery_action") == "operator")):
        return "review_execution_failed"
    return None


def _review_evidence(attempt: Mapping[str, Any]) -> dict[str, Any]:
    return {key: attempt[key] for key in _REVIEW_EVIDENCE_KEYS if attempt.get(key) is not None}


def classify_review_attempt(
    attempt: Mapping[str, Any], *, stop_codes: Collection[str] = ()
) -> ReviewClassification:
    """Classify one ``review_attempt`` response into one shared outcome."""
    if attempt.get("ok") is True:
        action = attempt.get("recovery_action")
        if action == "operator":
            reason = "REVIEW_EXECUTION_FAILED"
            stop = reason in stop_codes
            return ReviewClassification(
                kind="failed", reason=reason, evidence=_review_evidence(attempt),
                park_reason=None if stop else "review_execution_failed", stop=stop,
            )
        if action == "wait":
            return ReviewClassification(kind="waiting", waits=True)
        return ReviewClassification(kind="none")
    raw_code = attempt.get("code")
    code = raw_code if isinstance(raw_code, str) and raw_code else None
    if code == NOT_OFFERED:
        return ReviewClassification(kind="unoffered")
    if code is not None and code in stop_codes:
        return ReviewClassification(kind="failed", reason=code, evidence=_review_evidence(attempt), stop=True)
    return ReviewClassification(kind="unreadable", waits=True, warning_code=code)


def run_identity(inspected: Mapping[str, Any]) -> list[int | None]:
    return [inspected.get("ci_run_id"), inspected.get("ci_run_attempt")]


def review_identity(inspected: Mapping[str, Any]) -> list[Any]:
    """The latest delegated review and the standing rejection. The delegated one wins."""
    delegated = inspected.get("latest_delegated_review_state")
    rejection = ("REQUEST_CHANGES" if delegated == "REQUEST_CHANGES"
                 else "human_changes_requested" if inspected.get("review_state") == "changes_requested"
                 else "none")
    return [inspected.get("latest_delegated_review_id"), rejection]


def park_record(inspected: Mapping[str, Any], reason: str, now: Callable[[], float], *,
                code: str | None = None, head: Any = _UNSET, base: Any = _UNSET,
                run: Any = _UNSET, review: Any = _UNSET, claim_sha: Any = _UNSET) -> dict[str, Any]:
    """The evidence at the time of the park. A later answer is compared with it.

    Give the ``code`` of the result for ``stuck``, and for a ``conflict`` that the forge
    reported (``PR_NOT_MERGEABLE``): only that conflict can end without a new head.
    Pass ``_OMIT`` for ``base`` or ``claim_sha`` to leave that key out of the record.
    """
    if reason not in PARK_REASON_TABLE:
        raise ValueError(f"unknown park reason: {reason!r}")
    record: dict[str, Any] = {
        "reason": reason,
        "head": str(inspected.get("head_sha") or "") if head is _UNSET else head,
        "run": run_identity(inspected) if run is _UNSET else run,
        "review": review_identity(inspected) if review is _UNSET else review,
        "since": now()}
    if base is not _OMIT:
        record["base"] = str(inspected.get("base_sha") or "") if base is _UNSET else base
    if claim_sha is not _OMIT:
        record["claim_sha"] = inspected.get("claim_sha") if claim_sha is _UNSET else claim_sha
    return record if code is None else {**record, "code": code}


def observed_run(inspected: Mapping[str, Any], previous: list[int | None]) -> list[int | None]:
    """The run of ``inspected``. A read without the run or its attempt is no new run."""
    observed = run_identity(inspected)
    unread = observed[0] is None or (observed[0] == previous[0] and observed[1] is None)
    return previous if unread else observed


def comment_rereview_due(inspected: Mapping[str, Any]) -> bool:
    """Whether new agent comments ask for another review of a standing change request."""
    base = inspected.get("agent_comment_review_base")
    return (inspected.get("agent_comments_pending") is True
            and isinstance(base, str) and SHA.fullmatch(base) is not None)


def run_regressed(parked: Mapping[str, Any], inspected: Mapping[str, Any]) -> bool:
    """Whether the answer names an older run of the parked head than the park did.

    A park clears the candidate mark, so an older, narrower run can answer again. It is
    no new evidence, and a release would only start the same full run again.
    """
    parked_id, observed_id = parked["run"][0], inspected.get("ci_run_id")
    return (parked["head"] == inspected.get("head_sha")
            and isinstance(parked_id, int) and isinstance(observed_id, int)
            and observed_id < parked_id)


def claim_valid(inspected: Mapping[str, Any]) -> bool:
    """Whether the answer proves a current claim. An answer without ``claim_error`` does not."""
    claim_sha = inspected.get("claim_sha")
    return (inspected.get("ok") is True and "claim_error" in inspected and inspected["claim_error"] is None
            and isinstance(claim_sha, str) and DIGEST.fullmatch(claim_sha) is not None)


def _stale_success(inspected: Mapping[str, Any]) -> bool:
    """A successful run on a stale base. Only two park reasons read it."""
    return (inspected.get("blocking_reason") in _STALE_BASE
            and inspected.get("ci_run_conclusion") == "success")


@dataclass(frozen=True)
class _Ctx:
    parked: Mapping[str, Any]
    inspected: Mapping[str, Any]
    same_head: bool
    regressed: bool
    run: list[int | None]
    blocking: Any
    green: bool

    @property
    def changed(self) -> bool:
        return (not self.same_head or self.parked.get("claim_sha") != self.inspected.get("claim_sha")
                or self.parked["run"] != self.run or self.parked["review"] != review_identity(self.inspected))


@dataclass(frozen=True)
class ParkReasonSpec:
    owner: str
    hold_only: bool
    park_wait: str
    changed: Callable[[_Ctx], bool] | None
    early: Callable[[Mapping[str, Any], Mapping[str, Any]], bool] | None


def _ctx(parked: Mapping[str, Any], inspected: Mapping[str, Any]) -> _Ctx:
    same_head = parked["head"] == inspected.get("head_sha")
    regressed = run_regressed(parked, inspected)
    run = parked["run"] if regressed else observed_run(inspected, parked["run"])
    blocking, succeeded = inspected.get("blocking_reason"), inspected.get("ci_run_conclusion") == "success"
    green = (same_head and not regressed and (
        inspected.get("ci_state") == "green" or (blocking == "CI_BASE_STALE" and succeeded)
        or (blocking == "CI_PROFILE_INSUFFICIENT" and inspected.get("ci_review_accepted") is True and succeeded)))
    return _Ctx(parked, inspected, same_head, regressed, run, blocking, green)


def _same(c: _Ctx) -> bool:
    return c.changed


def _evidence(c: _Ctx) -> bool:
    ins = c.inspected
    return c.changed or c.parked.get("base") != ins.get("base_sha") or (
        not c.regressed and (ins.get("ci_state") in {"green", "pending", "red"}
                             or review_ready(ins) or _stale_success(ins)))


def _stalled(c: _Ctx) -> bool:
    ins = c.inspected
    return c.changed or (not c.regressed and (
        ins.get("ci_state") == "green"
        or (ins.get("ci_state") == "red" and ins.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS)
        or review_ready(ins) or _stale_success(ins)))


def _ready(_p: Mapping[str, Any], _i: Mapping[str, Any]) -> bool:
    return True


_OP = ParkReasonSpec("operator", False, "always", _same, None)
_HOLD = ParkReasonSpec("operator", True, "always", None, None)
_STALE = ParkReasonSpec("operator", True, "stale", None, None)
#: Single table for every park reason's owner, hold class, wait rule, and release predicates.
PARK_REASON_TABLE: Mapping[str, ParkReasonSpec] = {
    "changes_requested": ParkReasonSpec(
        "author", False, "never",
        lambda c: (c.same_head and comment_rereview_due(c.inspected)) or c.changed,
        lambda p, i: p["head"] != i.get("head_sha") or p["review"] != review_identity(i)),
    "conflict": ParkReasonSpec(
        "author", False, "never",
        lambda c: c.changed or (c.parked.get("code") == "PR_NOT_MERGEABLE" and c.inspected.get("mergeable") is True),
        lambda p, i: i.get("mergeable") is True and (
            p.get("code") == "PR_NOT_MERGEABLE" or p["head"] != i.get("head_sha"))),
    "ci_failed": ParkReasonSpec("author", False, "never", lambda c: c.green or c.changed, _ready),
    "claim_unavailable": ParkReasonSpec(
        "author", False, "never", lambda c: claim_valid(c.inspected) or c.changed, lambda _p, i: claim_valid(i)),
    "author_hold": ParkReasonSpec("author", True, "never", None, None),
    "ci_stalled": ParkReasonSpec("queue", False, "idle", _stalled, _ready),
    "evidence_unavailable": ParkReasonSpec("queue", False, "idle", _evidence, _ready),
    "mergeability_unknown": ParkReasonSpec(
        "queue", False, "idle", lambda c: c.changed or c.inspected.get("mergeable") is True,
        lambda _p, i: i.get("mergeable") is True),
    "review_execution_failed": _OP, "gate_blocked": _OP, "already_in_base": _OP,
    "stuck": ParkReasonSpec("operator", False, "always", lambda c: not c.same_head, None),
    "ci_run_missing": ParkReasonSpec(
        "operator", False, "always", lambda c: c.changed or c.blocking != "CI_RUN_MISSING", None),
    "pull_ref_stale": ParkReasonSpec(
        "operator", False, "always",
        lambda c: c.changed or c.blocking != "CI_RUN_MISSING" or c.parked.get("base") != c.inspected.get("base_sha"),
        None),
    "renovate_ci_failed": ParkReasonSpec(
        "operator", False, "always", lambda c: not c.same_head or c.parked["run"] != c.run or c.green, None),
    "renovate_changes_requested": _OP, "renovate_major": _STALE, "renovate_premerge": _STALE,
    "renovate_labels_unknown": _HOLD, "renovate_consent_missing": _HOLD, "hold_labels_unknown": _HOLD,
    "batch_orphan_untrusted": _OP,
}
HOLD_PARK_REASONS = frozenset(r for r, s in PARK_REASON_TABLE.items() if s.hold_only)
REVIEW_AHEAD_RECOVERABLE_PARKS = frozenset(
    r for r, s in PARK_REASON_TABLE.items() if s.owner in {"author", "queue"} and not s.hold_only)


def counts_park_wait(parked: Mapping[str, Any], consent: list[str] | None = None, *,
                     active_slot: bool = False) -> bool:
    """Whether ``parked`` counts toward ``park_wait_s`` for the current slot state."""
    mode = PARK_REASON_TABLE[parked["reason"]].park_wait
    if mode == "always":
        return True
    if mode == "idle":
        return not active_slot
    return mode == "stale" and parked_details(parked, consent)["reason"] == "renovate_consent_stale"


def parked_changed(parked: Mapping[str, Any], inspected: Mapping[str, Any]) -> bool:
    """Whether the evidence of the park moved on, so the pull request can be selected again.

    Do not call it for a reason in ``HOLD_PARK_REASONS``. Only the end of the hold ends those.
    """
    ctx = _ctx(parked, inspected)
    pred = PARK_REASON_TABLE[parked["reason"]].changed
    return ctx.changed if pred is None else pred(ctx)


def stuck(active: MutableMapping[str, Any], result: Mapping[str, Any], ci_wait: bool) -> str | None:
    """Count in ``active`` one more pass that kept the active pull request.

    Return the code after ``STUCK_PASS_LIMIT`` passes in a row with it, else ``None``.
    """
    reason = result.get("reason")
    # A review has its own limits, so codes with these prefixes restart the count like a CI wait.
    if (ci_wait or result["outcome"] != "retained" or not isinstance(reason, str)
            or QUEUE_CODE.fullmatch(reason) is None or reason in STUCK_EXEMPT
            or reason.startswith(("REVIEW_", "PR_REVIEW_"))):
        active.pop("retained", None)
        return None
    previous = active.get("retained")
    passes = previous[1] + 1 if previous is not None and previous[0] == reason else 1
    active["retained"] = [reason, passes]
    return reason if passes >= STUCK_PASS_LIMIT else None


def park_reason(result: Mapping[str, Any], inspected: Mapping[str, Any]) -> str | None:
    """The reason to park after this result, else ``None``. The first rule that fits wins."""
    if result.get("outcome") != "retained":
        return None
    reason = result.get("reason")
    if reason == QUEUE_HOLD_RESULT:
        return AUTHOR_HOLD
    if reason == "PR_RENOVATE_HOLD":
        hold = result.get("hold_reason")
        # An unknown hold still holds.
        return hold if hold in RENOVATE_HOLD_REASONS else RENOVATE_LABELS_UNKNOWN
    if reason == "PR_CLAIM_UNAVAILABLE":
        return "claim_unavailable"
    if reason in {"PR_REVIEW_CHANGES_REQUESTED", "CHANGES_REQUIRED"}:
        return "changes_requested"
    if reason in {"PR_NOT_MERGEABLE", "PR_REFRESH_CONFLICT"}:
        return "conflict"
    if reason == "PR_ALREADY_IN_BASE":
        return "already_in_base"
    if failed_run(inspected):
        return "ci_failed"
    # The next pass reads the receipt of an incomplete review again, unless a person must act.
    if (review_park := review_failure_park(result)) is not None:
        return review_park
    # A stale base, a stale head or a silent CI service passes without a park.
    if (inspected.get("ci_state") in {"unavailable", "no_run"}
            and isinstance(reason, str) and reason.startswith("CI_")
            and reason not in {"CI_BASE_STALE", "PR_BASE_STALE", "CI_API_UNAVAILABLE", "CI_HEAD_STALE"}):
        return "evidence_unavailable"
    return None


def inspection_hold(pr: int, inspected: Mapping[str, Any]) -> tuple[dict[str, Any], str] | None:
    """The result and the park reason for a hold that the pull request itself shows."""
    if inspected.get("queue_hold"):
        return {"pr": pr, "outcome": "retained", "reason": QUEUE_HOLD_RESULT}, AUTHOR_HOLD
    if isinstance(hold := inspected.get("renovate_hold"), str) and hold in RENOVATE_HOLD_REASONS:
        return {"pr": pr, "outcome": "retained", "reason": "PR_RENOVATE_HOLD", "hold_reason": hold}, hold
    return None


def releases_early(parked: Mapping[str, Any], inspected: Mapping[str, Any]) -> bool:
    """Whether the cause of a park is proven gone, so the park can end before the turn.

    It ends the park and permits nothing more. The caller still checks that a review can
    start: the state, the holds, the consent and the CI.
    """
    reason = parked["reason"]
    predicate = PARK_REASON_TABLE[reason].early
    if predicate is None:
        return False
    if reason == "claim_unavailable":
        return predicate(parked, inspected)
    # A standing blocker would only park it again.
    if (inspected.get("pr_state") in {"draft", "closed", "merged"}
            or inspected.get("queue_hold")
            or inspected.get("renovate_hold") in RENOVATE_HOLD_REASONS
            or inspected.get("claim_error") in CLAIM_ERROR_CODES
            or inspected.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED"
            or review_identity(inspected)[1] != "none"
            or inspected.get("mergeable") is False
            or run_regressed(parked, inspected)
            or not review_ready(inspected)):
        return False
    return predicate(parked, inspected)


def _view(row: Mapping[str, Any], number: int, inspected: Mapping[str, Any]) -> dict[str, Any]:
    parked = row.get("parked", {}).get(str(number))
    if parked is None:
        return {"parked": None, "owner": None, "changed": False, "releases_early": False}
    details = parked_details(parked, row.get("consented", {}).get(str(number)))
    return {"parked": details["reason"], "owner": details["owner"],
            "changed": parked_changed(parked, inspected),
            "releases_early": releases_early(parked, inspected)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m merge_guard.queue_parks",
                                     description="Show whether a park can end. Writes nothing.")
    parser.add_argument("--state", required=True, type=Path, metavar="PATH")
    parser.add_argument("--repository", required=True, action="append", metavar="NAME")
    parser.add_argument("--from", dest="source", required=True, metavar="NAME")
    parser.add_argument("--pr", required=True, type=int, metavar="N")
    parser.add_argument("--inspected", required=True, metavar="FILE", help="'-' is standard input")
    args = parser.parse_args(argv)
    if args.source not in args.repository:
        parser.error("--from must be one of the --repository names")
    try:
        inspected = read_answer(args.inspected)
        try:
            rows = QueueStore(args.state, repositories=args.repository).read()["repositories"]
        except OSError as exc:
            raise QueueStateError("AUTOMERGE_STATE_FILE_UNSAFE") from exc
        except RecursionError as exc:
            raise QueueStateError("AUTOMERGE_STATE_INVALID") from exc
        result = _view(rows.get(args.source, {}), args.pr, inspected)
    except (AnswerUnusable, QueueStateError, TypeError) as exc:  # TypeError: a value of a wrong type
        code = str(exc) if isinstance(exc, QueueStateError) else "queue_inspection_unusable"
        print(json.dumps({"error": code}))
        print(f"merge_guard_refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"from": args.source, "pr": args.pr, **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
