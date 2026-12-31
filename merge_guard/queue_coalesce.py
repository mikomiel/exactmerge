"""Open one batch of the pull requests that are ready, without those that the gate refuses.

``before_mark`` tries this for the active pull request before its own full CI run. ``overtake_row`` lets a larger
batch pass an active one that waits, or ends the turn of one that nobody reviews.

A group of a failed batch comes first, and alone. Then come those that the scan found ready, or the
turn of one that a batch does not help. After the open, or a refusal that a refresh can cure, one stale
pull request is refreshed ahead of its review. The gate checks each member again. After an open with an
unknown outcome the pass ends, so the queue never asks for a second batch. ``repair_row`` renews the claim of
one that waits behind the active one or a batch. ``docs/queue-batch.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from typing import Any

from .policy import Unusable
from .queue_batch import (
    CI_WAIT_SECONDS,
    _clear_linger,
    _drop_dead_due,
    _drop_due,
    _halt,
    _log,
    _release_park,
    _scan,
    _suspects,
)
from .queue_evidence import admit_evidence, approved, batch_ci_failed, refresh_eligible
from .queue_holds import queue_candidate_clear
from .queue_order import (
    PRIORITY_HIGH,
    ListingFacts,
    record_ticket_turn,
    restore_ticket_streak,
)
from .queue_parks import CLAIM_ERROR_CODES, classify_review_attempt, park_record
from .queue_scan import (
    SCAN_READS,
    Stale,
    fill_low,
    has_warm_pr,
    moved_parks,
    needs_refresh_ahead,
    no_scan,
    unready_reason,
)
from .queue_state import _BATCH, BATCH_MEMBERS, SHA, stall_since
from .queue_turn import STOP_CODES, RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)

#: How many others a batch needs to pass the active pull request, without the low ones.
MIN_PASSING = 3
#: How often the wait of the active one can cost a scan.
PASSING_SCAN_EVERY = 300
#: The forge, git or the lock failed for everybody, also when the gate names one member.
_SHARED_FAULTS = frozenset({
    "CI_API_UNAVAILABLE", "COMMAND_TIMEOUT", "COMMAND_UNAVAILABLE", "FORGE_UNAVAILABLE", "GATE_LOCK_BUSY",
    "ORIGIN_MAIN_INVALID", "REMOTE_HEAD_FAILED"})
#: After one of these no member is to blame, and the turn ends.
_NOBODY = STOP_CODES | _SHARED_FAULTS | {"EXPECTED_REFS_CHANGED"}
#: The gate cannot renew the claim, so its author must act.
_CLAIM_LOST = ("PR_REFRESH_NOT_ELIGIBLE", "PR_CLAIM_UNAVAILABLE")


def _record(turn: RepositoryTurn, answer: Mapping[str, Any], group: list[int], base: str,
            open_prs: Collection[int]) -> dict[str, Any]:
    """The record of the new batch. A batch can exist after a wrong answer, so that is no refusal."""
    batch = {"pr": answer.get("pr"), "branch": answer.get("branch"), "base": answer.get("base_sha"),
             "head": answer.get("head_sha"), "tree": answer.get("tree_sha"), "members": answer.get("members"),
             "run": [None, None], "wait_since": turn.now(), "rerun_used": False}
    if (not _BATCH(batch) or batch["base"] != base or batch["pr"] in open_prs
            or [member["pr"] for member in batch["members"]] != group):
        raise Unusable("operations_answer_unusable: batch_open")
    return batch


def _failed(read: Mapping[str, Any]) -> bool:
    """Whether the CI run failed, also on an old base. Only the election can rerun or park it."""
    return batch_ci_failed(read)


def _stops_at(turn: RepositoryTurn, pr: int, read: Mapping[str, Any]) -> bool:
    """Whether ``read`` has a stop code. The pass then ends."""
    if read.get("ok") is True or read.get("code") not in turn.rules.stop_codes:
        return False
    if turn.batch_decision is not None:  # a repair needs no scan
        turn.batch_decision["reason"] = read["code"]
    return _halt(turn, pr, read["code"])


def _eligible(row: Mapping[str, Any], facts: ListingFacts, numbers: Collection[int], pr: int,
              moved: Collection[int] = ()) -> bool:
    """Whether the listing and the row permit a turn of ``pr``, or a read when it is parked and in ``moved``."""
    return (pr in numbers and pr not in facts.drafts and pr not in facts.holds
            and (str(pr) not in row["parked"] or pr in moved))


def _goes_first(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts, numbers: list[int],
                pr: int, *, ready: bool = True) -> bool:
    """Whether the election can take ``pr`` before a batch. A stop code ends the search.

    A high one that is ``ready`` waits for nobody. Any other one waits for a high one that is ready, or that only
    waits for CI or a review. A hold that only this read shows does not count.
    """
    priorities = facts.priorities | turn.priorities  # an earlier refusal of this turn can give one the turn
    if ready and priorities[pr] == PRIORITY_HIGH:
        return True
    for other, rank in priorities.items():
        if rank != PRIORITY_HIGH or other == pr or not _eligible(row, facts, numbers, other):
            continue
        read = turn.inspect_candidate(other)
        if _stops_at(turn, other, read):
            return True
        if read.get("ok") is not True:
            continue
        try:
            stuck = (_failed(read) or read.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED"
                     or read.get("mergeable") is False or read.get("claim_error") in CLAIM_ERROR_CODES)
        except TypeError:  # a damaged value, as in the scan
            stuck = True
        if not stuck:
            return False
    return True


def _give_turn(turn: RepositoryTurn, numbers: list[int], pr: int) -> None:
    """Let the election read ``pr`` first. It wins against each one that is not more ready."""
    turn.priorities[pr] = PRIORITY_HIGH
    numbers.sort(key=lambda number: number != pr)


def _lands_now(turn: RepositoryTurn, read: Mapping[str, Any]) -> bool:
    """Whether the read permits a merge without a new CI run. Only ``inspect`` gives ``merge_eligible``."""
    try:
        return read.get("merge_eligible") is True and not admit_evidence(read, turn.rules.evidence).mark_needed
    except TypeError:  # a damaged value proves nothing
        return False


def _isolated_ready(read: Mapping[str, Any]) -> bool:
    """Whether an isolated pull request is approved and CI-ready to take a solo turn."""
    try:
        return (read.get("batch_isolated") is True and approved(read)
                and admit_evidence(read).batch_ci_ready)
    except TypeError:  # a damaged value proves nothing
        return False


def _solo_turn(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts, numbers: list[int],
               reads: Mapping[int, Mapping[str, Any]]) -> int | None:
    """The one that the election takes before a batch, because waiting cannot help it.

    It is the owed one or a high one, when its CI failed, it is isolated and ready, or it can merge now;
    or the owed one when no other is ready.
    """
    ready, due, suspects = turn.batch_decision["ready"], row.get("serial_due"), _suspects(row)
    high = [pr for pr in reads if facts.priorities[pr] == PRIORITY_HIGH]
    for pr, read in reads.items():
        if ((pr == due or pr in high) and pr not in suspects and _failed(read)
                and _eligible(row, facts, numbers, pr) and _goes_first(turn, row, facts, numbers, pr, ready=False)):
            return pr
    for pr in turn.batch_decision["left_out"].get("isolated", ()):
        if ((pr == due or pr in high) and pr not in suspects and _isolated_ready(reads[pr])
                and _eligible(row, facts, numbers, pr) and _goes_first(turn, row, facts, numbers, pr)):
            return pr
    if len(ready) < 2:
        return due if due and {due}.issuperset(ready) and _goes_first(turn, row, facts, numbers, due) else None
    first = next((pr for pr in ready if pr in high), None)
    for pr in dict.fromkeys((first, due)):
        # The scan shows already that an owed one needs a full run, so that costs no second read.
        if pr not in ready or pr != first and not _lands_now(turn, {**reads[pr], "merge_eligible": True}):
            continue
        read = turn.inspect(pr)
        if _stops_at(turn, pr, read) or _lands_now(turn, read):
            return pr
    return None


def coalesce(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], base: str | None,
             reads: Mapping[int, Mapping[str, Any]], stale: Stale | None, *, open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Open one batch of ``turn.batch_decision``, or leave the turn to the election. True for an integrity stop."""
    if (solo := _solo_turn(turn, row, facts, numbers, reads)) is not None:
        if turn.ended:
            return True
        _clear_linger(row, save)
        _give_turn(turn, numbers, solo)
        turn.batch_decision["reason"] = "solo_turn"
        return False
    if base is None:
        _clear_linger(row, save)
        return False
    ready, priorities = turn.batch_decision["ready"], facts.priorities | turn.priorities
    if (facts.rules.linger_seconds > 0 and 2 <= len(ready) < BATCH_MEMBERS
            and row.get("serial_due") not in ready
            and all(priorities.get(pr) != PRIORITY_HIGH for pr in ready)
            and has_warm_pr(turn.batch_decision, reads)):
        now, since = turn.now(), row.get("linger_since")
        if since is None:
            row["linger_since"] = since = now
            save()
        if 0 <= now - since < facts.rules.linger_seconds:
            turn.batch_decision["reason"], turn.ended = "linger_waiting", True
            return False
    _clear_linger(row, save)
    return _open_scanned(turn, row, facts, numbers, base, stale, open_prs=open_prs, save=save, reads=reads)


def _open_scanned(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], base: str,
                  stale: Stale | None, *, open_prs: Collection[int], save: Callable[[], None], late: bool = False,
                  reads: Mapping[int, Mapping[str, Any]] | None = None) -> bool:
    """Open a batch of the scan and of low ones, then perhaps refresh one ahead. True for an integrity stop.

    An active pull request that is not ready only waits, and a larger batch passes it. When none opens and it is
    ``late``, it can lose the turn.
    """
    decision, active = turn.batch_decision, row["active"]
    first, passing = next(iter(decision["ready"]), None), _passing(row, decision["ready"])
    stop, low = fill_low(turn, row, facts) if not passing or len(decision["ready"]) >= MIN_PASSING else (None, set())
    if stop is not None:
        return _halt(turn, *stop)
    stopped = _open(turn, row, facts, numbers, decision["ready"], base, open_prs=open_prs, save=save, low=low, reads=reads)
    opened = row.get("batch") is not None
    if turn.ended and not opened:
        return stopped
    if late and not opened:
        stopped = _release_unreviewed(turn, row, facts, numbers, [pr for pr in decision["ready"] if pr not in low], save)
        if stopped or row["active"] is None:
            return stopped
    point = "after_batch" if opened else "overtake" if passing else "refused"
    if first in decision["left_out"].get("PR_REVIEW_NOT_APPROVED", ()):
        read = turn.inspect_candidate(first)
        if _stops_at(turn, first, read):
            return True
        try:  # an approval on an older base reads as approved, so only a refresh cures it
            if read.get("ok") is True and refresh_eligible(read):
                return _refresh_ahead(turn, row, (first, read), point, save)
        except TypeError:  # a damaged value proves nothing
            pass
    if opened or passing:
        return _refresh_ahead(turn, row, stale, point, save)
    if (active is None and stale is not None and (facts.priorities | turn.priorities)[first] == PRIORITY_HIGH
            and turn.queued.index(stale[0]) < turn.queued.index(first)):
        turn.priorities[stale[0]] = PRIORITY_HIGH  # level with ``first``: one that is more ready still wins
    return False


def _refresh_ahead(turn: RepositoryTurn, row: dict[str, Any], stale: Stale | None, point: str,
                   save: Callable[[], None]) -> bool:
    """Refresh ``stale`` before its review, when the turn has its refresh left. True for an integrity stop."""
    if stale is None or turn.refreshed:
        return False
    code, *_ = _refresh_waiting(turn, row, *stale, point, save)
    if code not in turn.rules.stop_codes:
        return False
    turn.batch_decision["reason"] = code
    return _halt(turn, stale[0], code)


def _refresh_waiting(turn: RepositoryTurn, row: dict[str, Any], pr: int, read: Mapping[str, Any], point: str,
                     save: Callable[[], None]) -> tuple[str | None, Any, dict[str, Any]]:
    """Use the refresh of the turn for ``pr``. The code of a failure or None, the head of the answer, and the record of an error.

    A failure ends nothing here. Only an outdated claim that the gate cannot renew is parked: its author must act,
    and the queue would try it again.
    """
    turn.refreshed, failed = True, {}  # also for an error: it does not prove that nothing was written
    try:
        answer = turn.gate.refresh(turn.name, pr, read.get("head_sha"), read.get("base_sha"))
    except Exception as exc:  # noqa: BLE001 - the open batch or the election goes on
        failed = failure_record(pr, exc)
        answer = {"ok": False, "code": failed["reason"]}
    code = None if answer["ok"] else answer["code"]
    _log(turn, "refresh_ahead", logging.INFO, pr=pr, point=point, old_head=read.get("head_sha"),
         head=answer.get("head_sha"), base_sha=read.get("base_sha"), code=code)
    if read.get("claim_error") == "PR_CLAIM_OUTDATED_HEAD" and code in _CLAIM_LOST:
        row["parked"][str(pr)] = park_record(read, "claim_unavailable", turn.now)
        save()
    return code, answer.get("head_sha"), failed


def repair_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
               open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Renew the outdated claim of one that waits behind the active one or a batch. True for an integrity stop.

    Often no scan reads the queue then. So one read for each turn goes round it, and ``review_ahead`` keeps the place.
    It runs also when ``turn.ended`` is set. In a free turn the next election reads the queue.
    """
    batch = row.get("batch") or {}
    busy = {record["pr"] for record in (row["active"], batch, *batch.get("members", ())) if record}
    if (not busy or turn.rules.batching != "coalesce" or facts.staging is None or turn.recovery_only or turn.refreshed
            or turn.summary["authority_integrity_failed"]):
        return False
    queued, taken, last = turn.queued or [], busy | _suspects(row) | turn.withheld, row.get("review_ahead", 0)
    waiting = [pr for pr in queued if pr not in taken and _eligible(row, facts, queued, pr)]
    if not waiting:
        return False
    # By number and not by priority: with one read, a high one that waits would take each turn.
    pr = row["review_ahead"] = min(waiting, key=lambda number: (number <= last, number))
    read = turn.inspect_candidate(pr)
    if _stops_at(turn, pr, read):
        return True
    if read.get("claim_error") != "PR_CLAIM_OUTDATED_HEAD" or not needs_refresh_ahead(read):
        return False
    code, head, failed = _refresh_waiting(turn, row, pr, read, "queued", save)
    if code is None:
        return turn.record({"pr": pr, "outcome": "refreshed", **({"head_sha": str(head)} if head else {})})
    lost = {"reason": "PR_CLAIM_UNAVAILABLE", "claim_error": "PR_CLAIM_OUTDATED_HEAD", "refresh_refused": code}
    return turn.record({"pr": pr, "outcome": "retained", **failed, **(lost if code in _CLAIM_LOST else {"reason": code})})


def run_split(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
              open_prs: Collection[int], save: Callable[[], None]) -> bool | None:
    """Run the first group of ``pending_splits`` that can, without the members that are not ready.

    True for an integrity stop, and None when each group waits: the queue then goes on. A group that
    cannot run goes to the end. It keeps its members until they land, close or fail in a batch.
    """
    decision = turn.batch_decision = no_scan()
    left = SCAN_READS
    for group in list(row["pending_splits"]):
        if (left := left - len(group)) < 0:
            break  # those that waited are at the end now, so the next turn starts here
        turn.withheld.difference_update(group)  # a deep queue must not keep a suspect from its run
        reads: dict[int, Mapping[str, Any]] = {}
        ready: list[int] = []
        moved = moved_parks(row, facts, group)
        for pr in group:
            if not _eligible(row, facts, numbers, pr, moved):
                continue
            read = turn.inspect_candidate(pr)
            if _stops_at(turn, pr, read):
                return True
            if pr in moved and not _release_park(turn, row, facts, save, pr, read):
                continue
            reads[pr] = read
            try:
                if unready_reason(row, pr, read, renovate=pr in facts.renovate) is None:
                    ready.append(pr)
            except TypeError:  # a damaged value can hide a hold
                continue
        first = next(iter(ready), None) or next((pr for pr in reads if _failed(reads[pr])), None)
        if first is not None and len(ready) < 2:
            left -= sum(rank == PRIORITY_HIGH for rank in facts.priorities.values())  # the search can read these
            goes = _goes_first(turn, row, facts, numbers, first, ready=bool(ready))
            if turn.ended:
                return True
            first = first if goes else None
        if first is None:
            owed = next((pr for pr, read in reads.items() if not read.get("queue_hold")
                         and read.get("blocking_reason") != "PR_REVIEW_CHANGES_REQUESTED"), None)
            if owed is not None:
                row.setdefault("serial_due", owed)
            _rotate(row, group, save)
            continue
        if ready:
            base = turn.base_head or reads[first].get("base_sha")
            if not isinstance(base, str) or SHA.fullmatch(base) is None:
                decision["reason"] = "PR_STATE_UNKNOWN"
                return _halt(turn, first, "PR_STATE_UNKNOWN")
            stop = _open(turn, row, facts, numbers, ready, base, open_prs=open_prs, save=save, split=True)
            if turn.ended:
                if not stop and row.get("batch") is None:  # a fault that stays must not hold the other groups
                    _rotate(row, group, save)
                return stop
        else:
            decision["reason"] = "split_suspect_alone"
        row.setdefault("serial_due", first)
        save()
        _give_turn(turn, numbers, first)  # the election can refresh, rerun or park it
        return False
    turn.batch_decision = None
    return None


def needs_full_run(turn: RepositoryTurn, row: Mapping[str, Any], read: Mapping[str, Any]) -> bool:
    """Whether the active one is a suspect with only the narrowed run, which does not show the fault of its batch."""
    return (row["active"]["pr"] in _suspects(row) and turn.rules.batching == "coalesce" and not turn.recovery_only
            and admit_evidence(read, turn.rules.evidence).narrowed_only)


def before_mark(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
                read: Mapping[str, Any], *, open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Try a batch with the active pull request of ``read``, a suspect alone. True when that ended the turn.

    A damaged value of ``read`` raises ``TypeError``, so nothing is marked.
    """
    if turn.rules.batching != "coalesce":
        return False
    pr, suspects = row["active"]["pr"], _suspects(row)
    decision = turn.batch_decision = turn.batch_decision or no_scan()
    if (turn.recovery_only or pr in turn.withheld and pr not in suspects or not _eligible(row, facts, numbers, pr)
            or unready_reason(row, pr, read, renovate=pr in facts.renovate) is not None):
        decision["reason"] = "main_red" if turn.recovery_only else "active_not_batchable"
        return False
    if facts.staging:
        decision["reason"] = "BATCH_ORPHAN_UNTRUSTED"
        _halt(turn, pr, "BATCH_ORPHAN_UNTRUSTED")
        return True
    if pr in suspects:
        base = turn.base_head or read.get("base_sha")
        known = isinstance(base, str) and SHA.fullmatch(base) is not None
        decision["reason"] = None if known else "base_unknown"
        if known:
            _open(turn, row, facts, numbers, [pr], base, open_prs=open_prs, save=save, split=True)
    else:
        turn.batch_decision, reads = None, {pr: read}
        _drop_dead_due(turn, row, facts, open_prs, save)
        stop, base, stale = _scan(turn, row, facts, save, reads)
        if stop is not None:
            _halt(turn, *stop)
            return True
        if base is not None:
            _open_scanned(turn, row, facts, numbers, base, stale, open_prs=open_prs, save=save, reads=reads)
    return turn.ended


def _passing(row: Mapping[str, Any], ready: Collection[int]) -> bool:
    """Whether a batch of ``ready`` passes an active pull request that only waits."""
    return row["active"] is not None and row["active"]["pr"] not in ready


def overtake_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
                 open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Let one batch pass the active pull request while it waits. True for an integrity stop.

    One that waited too long for a review can lose the turn too. Then ``row`` has no active record,
    ``turn.ended`` stays false, and the chosen ready pull request gets ``PRIORITY_HIGH`` in ``turn.priorities``
    (in memory only, not persisted in ``row``) for a caller that runs another election on the same ``turn``,
    as ``run_turns`` (used by ``queue_rehearsal``) does. No batch passes one that must land first or alone:
    the base would move under it each time. ``scanned`` limits how often the wait costs a scan.
    """
    active, read = row["active"], turn.active_read
    if active is None or turn.ended or turn.rules.batching != "coalesce" or turn.summary["authority_integrity_failed"]:
        return False
    pr, decision = active["pr"], turn.batch_decision or no_scan()
    turn.batch_decision = decision
    if read.get("ok") is not True:
        decision["reason"] = "active_unreadable"
        return False
    if (turn.active_reason not in ("waiting_ci", "waiting_review", "merging") or turn.base_head is None
            or turn.batch_checked or turn.recovery_only or facts.staging):
        decision["reason"] = decision["reason"] or ("main_red" if turn.recovery_only else "no_overtake")
        return False
    if any(item["pr"] == pr and item.get("reason") == "PR_CANDIDATE_MARKED" for item in turn.summary["results"]):
        decision["reason"] = "candidate_marked"  # its full run has just started
        return False
    late = turn.active_reason == "waiting_review" and turn.now() - stall_since(active) >= CI_WAIT_SECONDS
    blocked = None
    if read.get("merge_candidate") is True:
        decision["reason"] = blocked = "full_run_active"
        # That run can come before the review. After it is green, the mark protects no run.
        if not (late and read.get("ci_state") == "green"
                and read.get("ci_accepted_profile") == turn.rules.evidence.full_profile):
            return False
    if (last := active.get("scanned")) is not None and 0 <= turn.now() - last < PASSING_SCAN_EVERY:
        decision["reason"] = "scan_throttled"
        return False
    _drop_dead_due(turn, row, facts, open_prs, save)
    due = row.get("serial_due")
    if due == pr or pr in _suspects(row):
        decision["reason"] = blocked = "active_owed" if due == pr else "active_suspect"
        if not late:
            return False
    active["scanned"] = turn.now()
    save()  # a scan that a crash ends counts too
    if due is not None and not blocked:  # nobody is elected now, so only this read can end the debt
        owed = turn.inspect_candidate(due)
        if _stops_at(turn, due, owed):
            return True
        if owed.get("ok") is True and owed.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED":
            _drop_due(turn, row, save, "changes_requested")
        else:
            decision["reason"] = blocked = "debt"
            if not late:
                return False
    turn.batch_decision, reads = None, {}
    stop, _, stale = _scan(turn, row, facts, save, reads)
    if stop is not None:
        return _halt(turn, *stop)
    decision = turn.batch_decision
    decision["reason"] = blocked
    if decision["scan_cut"] == "clock":
        _log(turn, "batch_scan_cut", logging.INFO, head_pr=pr, inspected=len(reads), ready=len(decision["ready"]))
    if blocked:
        return _release_unreviewed(turn, row, facts, numbers, decision["ready"], save)
    return _open_scanned(turn, row, facts, numbers, turn.base_head, stale, open_prs=open_prs, save=save, late=late)


def _release_unreviewed(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
                        ready: list[int], save: Callable[[], None]) -> bool:
    """End the turn of the active pull request for one of ``ready``. True for an integrity stop.

    It is no park, and ``serial_due`` stays. A high one gives the turn only to another high one, or to one that can
    merge now: the election would take the high one again. The priority boost lives only in ``turn.priorities``
    and ``numbers`` for a same-pass re-election by a multi-turn caller; it is not saved in ``row``.
    """
    active, priorities = row["active"], facts.priorities | turn.priorities
    high = priorities[active["pr"]] == PRIORITY_HIGH
    for pr in ready:
        if not _eligible(row, facts, numbers, pr):
            continue
        if not high or priorities[pr] == PRIORITY_HIGH:
            break
        read = turn.inspect(pr)
        if _stops_at(turn, pr, read):
            return True
        if _lands_now(turn, read):
            break
    else:
        return False
    classified = classify_review_attempt(
        turn.review_attempt(active["pr"], turn.active_read), stop_codes=turn.rules.stop_codes
    )
    if classified.stop and classified.reason is not None:
        if turn.batch_decision is not None:
            turn.batch_decision["reason"] = classified.reason
        stopped = _halt(turn, active["pr"], classified.reason)
        if classified.evidence:
            turn.summary["results"][-1].update(classified.evidence)
        return stopped
    # A review can run in another process. A question that failed does not show that none runs.
    if classified.waits:
        return False
    LOGGER.info("automerge: %s#%s released after %ds without a review, #%s can go",
                turn.name, active["pr"], turn.now() - stall_since(active), pr)
    queue_candidate_clear(turn, row, active["pr"], turn.active_read)
    row["active"], turn.active_reason = None, "-"
    _give_turn(turn, numbers, pr)
    save()
    return False


def _rotate(row: dict[str, Any], group: list[int], save: Callable[[], None]) -> None:
    row["pending_splits"].remove(group)
    row["pending_splits"].append(group)
    save()


def _open(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], ready: list[int],
          base: str, *, open_prs: Collection[int], save: Callable[[], None], split: bool = False,
          low: Collection[int] = (), reads: Mapping[int, Mapping[str, Any]] | None = None) -> bool:
    """Open one batch of ``ready``, or leave the turn to the election. True for an integrity stop.

    Each pull request that a refusal names leaves the group, and the queue asks again without it.
    Only a ``split`` group can have one member, and its first one goes alone after any refusal.
    An active pull request has the turn, and the batch ends its record. When it is not one of ``ready``, only a
    larger batch passes it, and a refusal gives nobody the turn.
    Those of ``low`` are the last of ``ready``. A batch must have enough others, and each one that is refused leaves alone.
    """
    decision, active, passing = turn.batch_decision, row["active"] and row["active"]["pr"], _passing(row, ready)
    least = 1 if split else MIN_PASSING if passing else 2
    first, dropped = active or ready[0], []
    own = [pr for pr in ready if pr not in low]
    while len(own) >= least:
        group, turn.ended = ready[:BATCH_MEMBERS], True  # nothing may follow while the outcome is unknown
        answer = turn.batch_write(turn.gate.batch_open, group, base)
        if answer.get("ok") is True:
            row["batch"], row["active"] = _record(turn, answer, group, base, open_prs), None
            row.pop("linger_since", None)
            turn.active_reason = "-"
            if first not in group:  # it goes first in the next batch
                row.setdefault("serial_due", first)
            elif not passing and not split and reads and turn.queued and group[0] in turn.queued:
                head = turn.queued.index(group[0])
                front = min(
                    (pr for pr in decision["left_out"].get("isolated", ())
                     if pr in reads and _isolated_ready(reads[pr]) and _eligible(row, facts, numbers, pr)
                     and pr in turn.queued and turn.queued.index(pr) < head),
                    key=turn.queued.index, default=None)
                if front is not None:
                    row.setdefault("serial_due", front)
            if turn.election is not None:
                restore_ticket_streak(row, turn.election.ticket_streak)
                turn.election = None
            record_ticket_turn(row, facts, numbers, [member["pr"] for member in row["batch"]["members"]])
            save()
            _log(turn, "batch_opened", logging.INFO, staging_pr=answer["pr"], branch=answer["branch"],
                 base_sha=base, head_sha=answer["head_sha"], members=group, dropped=dropped, **({"passed": first} if passing else {}))
            return False
        turn.ended = False
        code = str(answer.get("code") or "BATCH_OPEN_FAILED")
        key = "conflicting_pr" if code == "BATCH_MERGE_CONFLICT" else "member_pr"
        named = {key: bad} if type(bad := answer.get(key)) is int else {}
        if code in _NOBODY or code in turn.rules.stop_codes:
            decision["reason"] = code
            stop = _halt(turn, first, code, answer, **named)
            if code in _SHARED_FAULTS:  # a fault that stays must be seen
                turn.summary["error"] = code
            return stop
        if code == "STAGING_BATCH_DISABLED":
            reason = "disabled"
            break
        if not named or bad not in group:
            decision["reason"] = code
            _halt(turn, first, code, answer, **named)
            turn.ended = False  # a later pass can meet the same refusal, so the election goes on
            if not passing:
                _give_turn(turn, numbers, first)
            return False
        ready.remove(bad)
        own = [pr for pr in own if pr != bad]
        if not split:  # no scan ran
            decision["left_out"].setdefault(code, []).append(bad)
        dropped.append({"pr": bad, "code": code})
        # One that no batch can take goes alone, but not without its review.
        if bad == (active or group[0]) and (split or code != "PR_REVIEW_NOT_APPROVED" and ("serial_due" in row or len(own) < 2)
                                and _goes_first(turn, row, facts, numbers, bad)):
            if turn.ended:
                return True
            _give_turn(turn, numbers, bad)
            reason = "head_pr_rejected"
            break
    else:
        reason = "insufficient_members" if passing or first in ready else "head_pr_rejected"
        if not passing:
            turn.priorities |= dict.fromkeys(own, PRIORITY_HIGH)
    decision["reason"] = "too_few_ready" if passing and reason == "insufficient_members" else "gate_refused"
    _log(turn, "batch_skipped" if passing else "batch_fallback", logging.INFO, head_pr=first, reason=reason, dropped=dropped)
    return False
