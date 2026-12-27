"""Which waiting pull requests are ready to land together, and why each other one is not.

The scan reads the queue in its order and opens nothing. Ready permits no merge: the gate
checks each pull request again. ``docs/queue-batch.md`` has the reasons.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from .queue_evidence import RENOVATE_HOLD_REASONS, approved
from .queue_order import RENOVATE_HOLD_LABELS, ListingFacts
from .queue_parks import CLAIM_ERROR_CODES
from .queue_state import SHA
from .queue_turn import RepositoryTurn

#: How many pull requests one scan reads.
SCAN_READS = 16


def unready_reason(row: Mapping[str, Any], pr: int, read: Mapping[str, Any], *, renovate: bool) -> str | None:
    """Why no batch can take ``pr`` after ``read``, or None when it is ready. The first reason wins.

    A value that cannot be looked up in a set of texts raises ``TypeError``.
    """
    if read.get("ok") is not True:
        return "unreadable"
    if read.get("pr_state", "open") != "open":
        return "not_open"
    if read.get("queue_hold") or read.get("renovate_hold") in RENOVATE_HOLD_REASONS:
        return "held"
    if read.get("claim_error") in CLAIM_ERROR_CODES:
        return "claim_invalid"
    if read.get("mergeable") is False:
        return "conflict"
    if (read.get("review_state") == "changes_requested"
            or read.get("latest_delegated_review_state") == "REQUEST_CHANGES"
            or read.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED"):
        return "changes_requested"
    if read.get("refresh_first") is True:
        return "refresh_first"
    consent, history = row.get("consented", {}).get(str(pr)), read.get("label_history")
    if consent is not None:
        if read.get("head_sha") != consent[0]:
            return "consent_stale"
    elif history is not None or renovate:
        if not isinstance(history, list) or not all(isinstance(name, str) for name in history):
            return "labels_unknown"
        if not RENOVATE_HOLD_LABELS.keys().isdisjoint(history):
            return "consent_missing"
    if not approved(read):
        return "not_approved"
    # A successful run that is too narrow, or on an older base, is enough: the batch gets its own run.
    if read.get("ci_state") != "green" and (
            read.get("ci_run_conclusion") != "success" or read.get("ci_state") == "red"):
        return "ci_not_green"
    return None


def no_scan(reason: str | None = None) -> dict[str, Any]:
    """A ``batch_decision`` without a scan."""
    return {"reason": reason, "ready": None, "left_out": {}, "scan_cut": None}


def scan_ready(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts, suspects: Collection[int],
               drop_due: Callable[[], None], reads: dict[int, Mapping[str, Any]]) -> tuple[tuple[int, str] | None, str | None]:
    """Fill ``turn.batch_decision``. The pull request and the code after a stop code, and the base of the next batch.

    Each is None when there is none. Only with a base can a batch open.

    Each of ``suspects`` runs only with its own group, so it is never ready here. ``drop_due`` ends
    the owed turn of one with a requested change. ``reads`` gets each answer. One that it has at the
    start is ready and is not read again: the active pull request.
    """
    if turn.recovery_only:  # no batch opens, and the election takes only a recovery
        turn.batch_decision = no_scan("main_red")
        return None, None
    due, cut, ready = row.get("serial_due"), None, list(reads)
    base = facts.main_head_sha or next((read.get("base_sha") for read in reads.values()), None)
    left_out: dict[str, list[int]] = {}
    for pr in sorted(turn.queued or (), key=lambda number: number != due):
        if pr in ready:
            continue
        # A suspect with the owed turn is read, only to see a requested change.
        reason = ("suspect" if pr in suspects and pr != due else "draft" if pr in facts.drafts
                  else "held" if pr in facts.holds else "low_withheld" if pr in turn.withheld
                  else "parked" if str(pr) in row["parked"] else None)
        if reason is None and len(reads) >= SCAN_READS:
            reason, cut = "not_read", "inspection_limit"
        if reason is None:
            reads[pr] = read = turn.inspect_candidate(pr)
            if read.get("ok") is not True and read.get("code") in turn.rules.stop_codes:
                return (pr, read["code"]), None
            try:
                reason = "suspect" if pr in suspects else unready_reason(row, pr, read, renovate=pr in facts.renovate)
            except TypeError:  # a damaged value can hide a hold
                reason = "unreadable"
            if pr == due and read.get("ok") is True and read.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED":
                drop_due()
            if reason is None:
                ready.insert(0 if pr == due else len(ready), pr)
                base = read.get("base_sha") if base is None else base
                continue
        left_out.setdefault(reason, []).append(pr)
    known = isinstance(base, str) and SHA.fullmatch(base) is not None
    reason = "too_few_ready" if len(ready) < 2 else None if known else "base_unknown"
    turn.batch_decision = {"reason": reason, "ready": ready, "left_out": left_out, "scan_cut": cut}
    return None, base if reason is None else None
