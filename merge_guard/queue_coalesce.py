"""Open one batch of the pull requests that the scan found ready, without those that the gate refuses.

The gate checks each member again. After an open with an unknown outcome the pass ends, so the
queue never asks for a second batch. ``docs/queue-batch.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from typing import Any

from .policy import Unusable
from .queue_batch import _halt, _log
from .queue_evidence import TERMINAL_FAILURE_CONCLUSIONS
from .queue_order import PRIORITY_HIGH, ListingFacts
from .queue_parks import CLAIM_ERROR_CODES
from .queue_state import _BATCH, BATCH_MEMBERS
from .queue_turn import STOP_CODES, RepositoryTurn

#: The forge, git or the lock failed for everybody, also when the gate names one member.
_SHARED_FAULTS = frozenset({
    "CI_API_UNAVAILABLE", "COMMAND_TIMEOUT", "COMMAND_UNAVAILABLE", "FORGE_UNAVAILABLE", "GATE_LOCK_BUSY",
    "ORIGIN_MAIN_INVALID", "REMOTE_HEAD_FAILED"})
#: After one of these no member is to blame, and the turn ends.
_NOBODY = STOP_CODES | _SHARED_FAULTS | {"EXPECTED_REFS_CHANGED"}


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
    return (read.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS
            and (read.get("ci_state") in ("red", "unavailable")
                 or read.get("blocking_reason") in ("CI_BASE_STALE", "PR_BASE_STALE")))


def _goes_first(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts, numbers: list[int],
                pr: int) -> bool:
    """Whether the election can take ``pr`` before a batch. A stop code ends the search.

    A high one waits for nobody. Any other one waits for a high one that is ready, or that only
    waits for CI or a review: the election would take that one.
    """
    if facts.priorities[pr] == PRIORITY_HIGH:
        return True
    for other, rank in facts.priorities.items():
        if (rank != PRIORITY_HIGH or other not in numbers or other in facts.drafts or other in facts.holds
                or str(other) in row["parked"]):
            continue
        read = turn.inspect_candidate(other)
        if read.get("ok") is not True:
            if read.get("code") in turn.rules.stop_codes:
                turn.batch_decision["reason"] = read["code"]
                return _halt(turn, other, read["code"])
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


def coalesce(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], base: str, *,
             open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Open one batch of ``turn.batch_decision``, or leave the turn to the election. True for an integrity stop.

    Each pull request that a refusal names leaves the group, and the queue asks again without it.
    """
    decision = turn.batch_decision
    ready = decision["ready"]
    first, dropped = ready[0], []
    while len(ready) > 1:
        group = ready[:BATCH_MEMBERS]
        answer = turn.batch_write(turn.gate.batch_open, group, base)
        if answer.get("ok") is True:
            row["batch"], turn.ended = _record(turn, answer, group, base, open_prs), True
            if first not in group:  # it goes first in the next batch
                row.setdefault("serial_due", first)
            save()
            _log(turn, "batch_opened", logging.INFO, staging_pr=answer["pr"], branch=answer["branch"],
                 base_sha=base, head_sha=answer["head_sha"], members=group, dropped=dropped)
            return False
        code = str(answer.get("code") or "BATCH_OPEN_FAILED")
        key = "conflicting_pr" if code == "BATCH_MERGE_CONFLICT" else "member_pr"
        named = {key: bad} if type(bad := answer.get(key)) is int else {}
        if code in _NOBODY or code in turn.rules.stop_codes:
            decision["reason"] = code
            stop = _halt(turn, first, code, **named)
            if code in _SHARED_FAULTS:  # a fault that stays must be seen
                turn.summary["error"] = code
            return stop
        if code == "STAGING_BATCH_DISABLED":
            reason = "disabled"
            break
        if not named or bad not in group:
            decision["reason"] = code
            _halt(turn, first, code, **named)
            turn.ended = False  # a later pass can meet the same refusal, so the election goes on
            _give_turn(turn, numbers, first)
            return False
        ready.remove(bad)
        decision["left_out"].setdefault(code, []).append(bad)
        dropped.append({"pr": bad, "code": code})
        # One that no batch can take goes alone, but not without its review.
        if (bad == group[0] and code != "PR_REVIEW_NOT_APPROVED" and ("serial_due" in row or len(ready) < 2)
                and _goes_first(turn, row, facts, numbers, bad)):
            if turn.ended:
                return True
            _give_turn(turn, numbers, bad)
            reason = "head_pr_rejected"
            break
    else:
        reason = "insufficient_members" if first in ready else "head_pr_rejected"
        turn.priorities |= dict.fromkeys(ready, PRIORITY_HIGH)
    decision["reason"] = "gate_refused"
    _log(turn, "batch_fallback", logging.INFO, head_pr=first, reason=reason, dropped=dropped)
    return False
