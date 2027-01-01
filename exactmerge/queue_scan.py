"""Which waiting pull requests are ready to land together, and why each other one is not.

The scan reads the queue in its order and opens nothing. Ready permits no merge: the gate
checks each pull request again. Low ones that a deep queue holds back can fill the free places.
``docs/queue-batch.md`` has the reasons.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from .queue_evidence import RENOVATE_HOLD_REASONS, admit_evidence, approved
from .queue_order import RENOVATE_HOLD_LABELS, ListingFacts
from .queue_parks import CLAIM_ERROR_CODES
from .queue_state import BATCH_MEMBERS, SHA
from .queue_turn import RepositoryTurn

Stale = tuple[int, Mapping[str, Any]]
#: How many pull requests one scan reads.
SCAN_READS = 16
#: How long a scan to pass the active pull request goes on.
PASSING_SECONDS = 60
#: The limits of ``fill_low``.
LOW_READS, LOW_SECONDS = 10, 30
_WARM_CI = frozenset({"CI_RUN_IN_PROGRESS", "CI_RUN_QUEUED"})


def has_warm_pr(decision: Mapping[str, Any], reads: Mapping[int, Mapping[str, Any]]) -> bool:
    """Whether ``decision["left_out"]`` holds a PR likely to become batch-ready soon."""
    left_out = decision.get("left_out", {})
    for key in ("not_approved", "ci_not_green"):
        for pr in left_out.get(key, ()):
            if (read := reads.get(pr)) is None:
                continue
            try:
                adm = admit_evidence(read)
                if (adm.batch_ci_ready if key == "not_approved" else (
                        not adm.failed_head and (read.get("ci_state") == "pending"
                        or read.get("ci_reason") in _WARM_CI or read.get("blocking_reason") in _WARM_CI))):
                    return True
            except TypeError:
                continue
    return False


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
    if read.get("batch_isolated") is True:
        return "isolated"
    if not approved(read):
        return "not_approved"
    # A successful run that is too narrow, or on an older base, is enough: the batch gets its own run.
    if not (adm := admit_evidence(read)).batch_ci_ready:
        return adm.batch_ci_reason
    return None


def moved_parks(row: Mapping[str, Any], facts: ListingFacts, numbers: Iterable[int]) -> set[int]:
    """The parked ones of ``numbers`` that the listing shows with another head. A new head ends no Renovate hold."""
    return {pr for pr in numbers if (park := row["parked"].get(str(pr))) is not None
            and park["reason"] not in RENOVATE_HOLD_REASONS and facts.heads.get(pr, park["head"]) != park["head"]}


def needs_refresh_ahead(read: Mapping[str, Any]) -> bool:
    """Whether no review can start before a refresh: the base changed a file of it, or its claim is for an older head."""
    return read.get("ok") is True and not read.get("queue_hold") and (read.get("refresh_first") is True or (
        read.get("claim_error") == "PR_CLAIM_OUTDATED_HEAD" and read.get("mergeable") is not False
        and read.get("blocking_reason") != "PR_REVIEW_CHANGES_REQUESTED"))


def no_scan(reason: str | None = None) -> dict[str, Any]:
    """A ``batch_decision`` without a scan."""
    return {"reason": reason, "ready": None, "left_out": {}, "scan_cut": None}


def _scan_end(turn: RepositoryTurn, passing: Mapping[str, Any] | None, inspected: int, ready: int) -> str | None:
    """Why the scan reads no more pull requests, or None. Only a scan to pass the active one has the last two limits."""
    if inspected >= SCAN_READS:
        return "inspection_limit"
    if passing is None:
        return None
    if ready >= BATCH_MEMBERS:
        return "batch_full"
    return "clock" if turn.now() - passing["scanned"] >= PASSING_SECONDS else None


def scan_ready(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts, suspects: Collection[int],
               drop_due: Callable[[], None], release: Callable[[int, Mapping[str, Any]], bool],
               reads: dict[int, Mapping[str, Any]]) -> tuple[tuple[int, str] | None, str | None, Stale | None]:
    """Fill ``turn.batch_decision``. The pull request and the code after a stop code, the base of the next batch,
    and the first one that needs a refresh ahead, with its read.

    Each is None when there is none. Only with a base can a batch open.

    Each of ``suspects`` runs only with its own group, so it is never ready here. ``drop_due`` ends
    the owed turn of one with a requested change. ``release`` ends the park of one with a new head when the
    read permits it, and says whether it did. ``reads`` gets each answer. One that it has at the
    start is ready and is not read again: the active pull request. An active one that ``reads`` does not have
    only waits. The scan is to pass it, so it leaves that one out.
    """
    if turn.recovery_only:  # no batch opens, and the election takes only a recovery
        turn.batch_decision = no_scan("main_red")
        return None, None, None
    due, cut, ready, stale = row.get("serial_due"), None, list(reads), None
    passing = active if (active := row.get("active")) is not None and active["pr"] not in reads else None
    moved = moved_parks(row, facts, turn.queued or ())
    base = turn.base_head or next((read.get("base_sha") for read in reads.values()), None)
    left_out: dict[str, list[int]] = {}
    for pr in sorted(turn.queued or (), key=lambda number: number != due):
        if pr in ready or passing is not None and pr == passing["pr"]:
            continue
        # A suspect with the owed turn is read, only to see a requested change.
        reason = ("suspect" if pr in suspects and pr != due else "draft" if pr in facts.drafts
                  else "held" if pr in facts.holds else "low_withheld" if pr in turn.withheld
                  else "parked" if str(pr) in row["parked"] and pr not in moved else None)
        if reason is None and (cut := cut or _scan_end(turn, passing, len(reads), len(ready))) is not None:
            reason = "not_read"
        if reason is None:
            reads[pr] = read = turn.inspect_candidate(pr)
            if read.get("ok") is not True and read.get("code") in turn.rules.stop_codes:
                return (pr, read["code"]), None, None
            parked = pr in moved and not release(pr, read)
            try:
                reason = "parked" if parked else "suspect" if pr in suspects else unready_reason(row, pr, read, renovate=pr in facts.renovate)
            except TypeError:  # a damaged value can hide a hold
                reason = "unreadable"
            if pr == due and read.get("ok") is True and read.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED":
                drop_due()
            if reason is None:
                ready.insert(0 if pr == due else len(ready), pr)
                base = read.get("base_sha") if base is None else base
                continue
            if (stale is None and needs_refresh_ahead(read)
                    and not (parked and read.get("head_sha") == row["parked"][str(pr)]["head"])):
                stale = pr, read
        left_out.setdefault(reason, []).append(pr)
    known = isinstance(base, str) and SHA.fullmatch(base) is not None
    reason = "too_few_ready" if len(ready) < 2 else None if known else "base_unknown"
    turn.batch_decision = {"reason": reason, "ready": ready, "left_out": left_out, "scan_cut": cut}
    return None, base if reason is None else None, stale


def fill_low(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts) -> tuple[tuple[int, str] | None, set[int]]:
    """Put low ones that are ready last in ``ready``, while places are free. What a stop code ended, and those that it put there."""
    decision, low, start = turn.batch_decision, set(), turn.now()
    ready, left_out = decision["ready"], decision["left_out"]
    waiting = left_out.pop("low_withheld", [])
    for pr in [pr for pr in waiting if str(pr) not in row["parked"]][:LOW_READS]:
        if len(ready) >= BATCH_MEMBERS or turn.now() - start >= LOW_SECONDS:
            break
        read = turn.inspect_candidate(pr)
        if read.get("ok") is not True and read.get("code") in turn.rules.stop_codes:
            turn.batch_decision = None
            return (pr, read["code"]), low
        try:
            if unready_reason(row, pr, read, renovate=pr in facts.renovate) is None:
                ready.append(pr)
                low.add(pr)
        except TypeError:  # a damaged value can hide a hold
            continue
    if left := [pr for pr in waiting if pr not in low]:
        left_out["low_withheld"] = left
    return None, low
