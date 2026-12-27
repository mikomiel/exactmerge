"""The step that follows a recorded batch: the batch stays, or it is aborted.

While a batch is open, no other pull request of the repository gets a turn. The abort is the
only write of the step, always with the values of the record. When the turn is free, the step
removes suspects that left the queue and an owed turn that nobody can take.
``docs/queue-batch.md`` has the rules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping
from typing import Any

from .operations import OperationRefused
from .queue_evidence import TERMINAL_FAILURE_CONCLUSIONS
from .queue_order import ListingFacts
from .queue_parks import observed_run
from .queue_state import note_progress
from .queue_turn import RepositoryTurn

LOGGER = logging.getLogger(__name__)

#: A later pass can end these alone. Every other code is the ``error`` of the repository.
_RETRYABLE = frozenset({
    "BATCH_HELD", "CI_API_UNAVAILABLE", "CI_RESULT_AMBIGUOUS", "EXPECTED_REFS_CHANGED", "FORGE_UNAVAILABLE",
    "PR_CI_NOT_GREEN", "PR_CLOSE_UNCONFIRMED", "PR_INSPECT_FAILED", "PR_MERGEABILITY_UNKNOWN",
    "PR_STATE_UNKNOWN", "REMOTE_HEAD_FAILED", "RERUN_RUN_ACTIVE"})
#: What the row keeps about the members of a failed batch.
_SPLIT_KEYS = ("pending_splits", "suspects")


def _log(turn: RepositoryTurn, event: str, level: int, **fields: Any) -> None:
    payload = {"event": event, "repository": turn.name, **fields}
    LOGGER.log(level, "automerge: batch_event %s", json.dumps(payload, separators=(",", ":"), sort_keys=True))


def _end(turn: RepositoryTurn, pr: int, reason: str) -> bool:
    """End the turn with a result. True for an integrity stop."""
    turn.ended = True
    return turn.record({"pr": pr, "outcome": "retained", "reason": reason})


def _halt(turn: RepositoryTurn, pr: int, code: str) -> bool:
    """``_end`` with a problem, for the log and the summary."""
    stop = _end(turn, pr, code)
    if not (retryable := code in _RETRYABLE):
        turn.summary["error"] = code
    _log(turn, "batch_halted", logging.WARNING, pr=pr, code=code, retryable=retryable)
    return stop


def _abort(turn: RepositoryTurn, row: dict[str, Any], save: Callable[[], None], reason: str) -> bool:
    """Abort the recorded batch. Only a proven abort clears the record. True for an integrity stop.

    A refusal keeps the record. So does any other error, which ends the pass: the outcome is unknown.
    """
    batch = row["batch"]
    try:
        answer = turn.gate.batch_abort(turn.name, batch["pr"], batch["branch"], batch["head"])
    except OperationRefused as exc:
        answer = {"ok": False, "code": exc.code}
    left: dict[str, Any] = {"branch_left": True} if answer.get("branch_left") is True else {}
    if answer.get("ok") is not True:
        code = str(answer.get("code") or "BATCH_ABORT_FAILED")
        unproven = code == "BATCH_OWNERSHIP_UNPROVEN"
        if not (unproven and reason == "closed"):
            return _halt(turn, batch["pr"], "BATCH_ORPHAN_UNTRUSTED" if unproven else code)
        left["code"] = code  # closed, and another writer moved the branch: it is not ours to delete
    # A branch that stays is a warning: no later pass removes it.
    _log(turn, "batch_aborted", logging.WARNING if left else logging.INFO,
         staging_pr=batch["pr"], branch=batch["branch"], reason=reason, **left)
    row["batch"] = None
    save()
    return False


def _note_run(turn: RepositoryTurn, batch: dict[str, Any], inspected: Mapping[str, Any],
              save: Callable[[], None]) -> None:
    """Bring the CI run of the record up to date. A new run starts the wait again."""
    before, run = dict(batch), observed_run(inspected, batch["run"])
    if new := run != batch["run"]:
        batch.update(run=run, wait_since=turn.now())
    # A read that lost the run says nothing about its state, so it must not move the wait.
    lost = run[0] is not None and inspected.get("ci_run_id") is None
    if (not lost and inspected.get("ci_state") not in ("green", "red")
            and inspected.get("ci_run_conclusion") not in TERMINAL_FAILURE_CONCLUSIONS):
        note_progress(batch, inspected, turn.now)
    if batch != before:
        save()
    if new:
        _log(turn, "batch_ci_run", logging.INFO, staging_pr=batch["pr"], ci_run_id=run[0], ci_run_attempt=run[1])


def _follow(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, open_prs: Collection[int],
            save: Callable[[], None]) -> bool:
    """Read the staging pull request. The first rule that fits wins. True for an integrity stop."""
    batch = row["batch"]
    pr = batch["pr"]
    inspected: Mapping[str, Any] = turn.inspect(pr)
    if inspected.get("ok") is not True:
        return _halt(turn, pr, str(inspected.get("code") or "PR_INSPECT_FAILED"))
    state, same_head = inspected.get("pr_state"), inspected.get("head_sha") == batch["head"]
    if state == "merged":  # it landed, so an abort is never right
        return _end(turn, pr, "BATCH_WAIT") if same_head else _halt(turn, pr, "BATCH_ORPHAN_UNTRUSTED")
    if state == "closed":  # a stop in the middle of an abort can leave the branch
        return _abort(turn, row, save, "closed")
    if state not in ("open", "draft") or pr not in open_prs:
        return _halt(turn, pr, "PR_STATE_UNKNOWN")
    if inspected.get("queue_hold"):
        return _halt(turn, pr, "BATCH_HELD")
    if facts.main_head_sha is not None and facts.main_head_sha != batch["base"]:
        return _abort(turn, row, save, "main_moved")
    if not same_head:
        return _halt(turn, pr, "BATCH_ORPHAN_UNTRUSTED")
    if (base := inspected.get("base_sha")) and base != batch["base"]:
        return _abort(turn, row, save, "base_mismatch")
    _note_run(turn, batch, inspected, save)
    return _end(turn, pr, "BATCH_WAIT")


def _suspects(row: Mapping[str, Any]) -> set[int]:
    """The pull requests of a failed batch. Each one can run only with its own group."""
    return {pr for group in row.get("pending_splits", ()) for pr in group}


def _set_splits(row: dict[str, Any], groups: list[list[int]]) -> None:
    """Store the groups that have a member, and only the ``suspects`` entries of their members."""
    row["pending_splits"] = [group for group in groups if group]
    kept = _suspects(row)
    row["suspects"] = {key: entry for key, entry in row.get("suspects", {}).items() if int(key) in kept}
    for key in _SPLIT_KEYS:
        if not row[key]:
            del row[key]


def _forget_suspects(row: dict[str, Any], gone: Collection[int]) -> bool:
    """Take ``gone`` out of the groups. True when the row changed."""
    if _suspects(row).isdisjoint(gone):
        return False
    _set_splits(row, [[pr for pr in group if pr not in gone] for group in row["pending_splits"]])
    return True


def _drop_due(turn: RepositoryTurn, row: dict[str, Any], save: Callable[[], None], reason: str) -> None:
    pr = row.pop("serial_due")
    save()
    _log(turn, "serial_due_dropped", logging.INFO, pr=pr, reason=reason)


def _drop_dead_due(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, open_prs: Collection[int],
                   save: Callable[[], None]) -> None:
    """Drop the owed turn of a pull request that cannot land."""
    if (due := row.get("serial_due")) is None:
        return
    # A held one is parked too: the log names the hold.
    reason = ("gone" if due not in open_prs else "held" if due in facts.holds
              else "draft" if due in facts.drafts else "parked" if str(due) in row["parked"] else None)
    if reason is not None:
        _drop_due(turn, row, save, reason)


def _clean_up(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, open_prs: Collection[int],
              save: Callable[[], None]) -> None:
    """Drop an owed turn that is dead, and the suspects that landed or are not open."""
    _drop_dead_due(turn, row, facts, open_prs, save)
    # ``open_prs`` still has one that landed in this pass.
    landed = {result["pr"] for result in turn.summary["results"] if result.get("outcome") == "merged"}
    if _forget_suspects(row, landed | {pr for pr in _suspects(row) if pr not in open_prs}):
        save()


def batch_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
              open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Follow the batch of ``row``, or clean up when the turn is free. True for an integrity stop.

    ``turn.ended`` is set when the batch stays, when a staging pull request is not the one of
    the record, and when the branches could not be read.
    """
    batch = row.get("batch")
    if batch is None and turn.rules.batching == "off":
        if row["active"] is None and not row.keys().isdisjoint(_SPLIT_KEYS):
            for key in _SPLIT_KEYS:
                row.pop(key, None)
            save()
        return False
    if facts.staging is None:
        return _halt(turn, batch["pr"] if batch else 0, "BATCH_LISTING_UNREADABLE")
    if batch is None and row["active"] is not None:
        return False
    recorded = (batch["pr"], batch["branch"]) if batch else None
    orphan = next((item[0] for item in facts.staging.items() if item != recorded), None)
    if orphan is not None:
        return _halt(turn, orphan, "BATCH_ORPHAN_UNTRUSTED")
    if batch is not None and _follow(turn, row, facts, open_prs, save):
        return True
    if not turn.ended and row["active"] is None:
        _clean_up(turn, row, facts, open_prs, save)
    return False
