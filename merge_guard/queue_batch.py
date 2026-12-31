"""The step that follows a recorded batch: the batch stays, it is merged, split or aborted.

While a batch is open, no other pull request of the repository gets a turn. The merge, the
abort and the rerun of lost CI are the only writes to it, always with the values of the
record. A batch that failed is split into smaller groups, to find the bad member. When the turn is
free, the step removes suspects that left the queue and an owed turn that nobody can take. With
``coalesce`` a ready group of suspects then runs again, else a batch of others that are ready opens.
``docs/queue-batch.md`` has the rules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping
from typing import Any

from .operations import NOT_OFFERED
from .queue_evidence import TERMINAL_FAILURE_CONCLUSIONS
from .queue_holds import forget_consent
from .queue_order import ListingFacts
from .queue_parks import observed_run, park_record
from .queue_scan import Stale, scan_ready, unready_reason
from .queue_state import SHA, note_progress, stall_since
from .queue_turn import STOP_CODES, RepositoryTurn

LOGGER = logging.getLogger(__name__)

#: A later pass can end these alone. Every other code is the ``error`` of the repository.
_RETRYABLE = frozenset({
    "BATCH_HELD", "CI_API_UNAVAILABLE", "CI_RESULT_AMBIGUOUS", "EXPECTED_REFS_CHANGED", "FORGE_UNAVAILABLE",
    "PR_CI_NOT_GREEN", "PR_CLOSE_UNCONFIRMED", "PR_INSPECT_FAILED", "PR_MERGEABILITY_UNKNOWN",
    "PR_STATE_UNKNOWN", "REMOTE_HEAD_FAILED", "RERUN_RUN_ACTIVE"})
#: After one of these codes of ``batch_merge`` the batch can never merge as it is.
_REBUILD = frozenset({
    "BATCH_MEMBER_CHANGED", "BATCH_MEMBER_ISOLATED", "EXPECTED_REFS_CHANGED", "PR_CLAIM_UNAVAILABLE", "PR_DRAFT",
    "PR_HOLD_LABELS_UNREADABLE", "PR_RENOVATE_HOLD", "PR_REVIEW_NOT_APPROVED", "PR_SELECTION_MISMATCH"})
#: After one of these the batch can be merged already, a person holds it, or nobody can abort it.
#: The queue then never asks for an abort.
_KEEP = STOP_CODES | {
    "BATCH_HELD", "BATCH_MERGE_FAILED", "COMMAND_TIMEOUT", "COMMAND_UNAVAILABLE", "MAIN_HISTORY_REWRITTEN",
    "ORIGIN_MAIN_INVALID", "PR_MERGE_FAILED", NOT_OFFERED}
#: The gate runs no CI again, so the failed run is the result of the batch.
_NO_RERUN = frozenset({"RERUN_NOT_LOST", "RERUN_LIMIT_REACHED", "RERUN_NOT_RED", NOT_OFFERED})
CI_WAIT_SECONDS = 3600
#: One failed run of a batch with one member can come from the environment.
SOLO_RED_LIMIT = 2
#: As many groups as the state can hold.
MAX_SPLITS = 16
#: The CI run is over when a merge or a rerun is refused, so ``progress`` is free: it holds this
#: state and the time of the first refusal.
_MERGE_REFUSED = "CI_RUN_MISSING"
#: What the row keeps about the members of a failed batch.
_SPLIT_KEYS = ("pending_splits", "suspects")


def _log(turn: RepositoryTurn, event: str, level: int, **fields: Any) -> None:
    payload = {"event": event, "repository": turn.name, **fields}
    LOGGER.log(level, "automerge: batch_event %s", json.dumps(payload, separators=(",", ":"), sort_keys=True))


def _end(turn: RepositoryTurn, pr: int, reason: str) -> bool:
    """End the turn with a result. True for an integrity stop."""
    turn.ended = True
    return turn.record({"pr": pr, "outcome": "retained", "reason": reason})


def _halt(turn: RepositoryTurn, pr: int, code: str, answer: Mapping[str, Any] | None = None,
          **named: int) -> bool:
    """``_end`` with a problem, for the log and the summary. ``answer`` is the refusal, when there is one."""
    if type(status := (answer or {}).get("http_status")) is int:
        named["http_status"] = status
    turn.batch_halted = code
    stop = _end(turn, pr, code)
    if not (retryable := code in _RETRYABLE):
        turn.summary["error"] = code
    _log(turn, "batch_halted", logging.WARNING, pr=pr, code=code, retryable=retryable, **named)
    return stop


def _stops(turn: RepositoryTurn, code: str) -> bool:
    return code in STOP_CODES or code in turn.rules.stop_codes


def _abort(turn: RepositoryTurn, row: dict[str, Any], save: Callable[[], None], reason: str) -> bool:
    """Abort the recorded batch. Only a proven abort clears the record. True for an integrity stop.

    A refusal keeps the record. So does any other error, which ends the pass: the outcome is unknown.
    """
    batch = row["batch"]
    answer = turn.batch_write(turn.gate.batch_abort, batch["pr"], batch["branch"], batch["head"])
    left: dict[str, Any] = {"branch_left": True} if answer.get("branch_left") is True else {}
    if answer.get("ok") is not True:
        code = str(answer.get("code") or "BATCH_ABORT_FAILED")
        unproven = code == "BATCH_OWNERSHIP_UNPROVEN"
        if not (unproven and reason == "closed"):
            return _halt(turn, batch["pr"], "BATCH_ORPHAN_UNTRUSTED" if unproven else code, answer)
        left["code"] = code  # closed, and another writer moved the branch: it is not ours to delete
    # A branch that stays is a warning: no later pass removes it.
    _log(turn, "batch_aborted", logging.WARNING if left else logging.INFO,
         staging_pr=batch["pr"], branch=batch["branch"], reason=reason, **left)
    row["batch"] = None
    save()
    return False


def _landed(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], save: Callable[[], None],
            answer: Mapping[str, Any], *, recover: bool) -> None:
    """End the turn of a batch that is merged. Each member landed, also one that is still open."""
    batch = row["batch"]
    members = [member["pr"] for member in batch["members"]]
    for order in (numbers, turn.queued or []):
        order[:] = [pr for pr in order if pr not in members]
    if row.get("serial_due") in members:  # only a landing pays the owed turn
        del row["serial_due"]
    _forget_suspects(turn, row, members)
    for pr in members:
        forget_consent(row, str(pr))
        turn.record({"pr": pr, "outcome": "merged", "staging_pr": batch["pr"]})
    if isinstance(head := answer.get("origin_main_sha"), str) and SHA.fullmatch(head):
        turn.base_head = head
    row["batch"], turn.ended = None, True
    save()
    # An answer that leaves out a member does not prove that it is closed.
    left = {key: answer[key] if isinstance(answer.get(key), list) else []
            for key in ("members_closed", "member_branches_deleted", "members_skipped")}
    incomplete = (bool(left["members_skipped"]) or len(left["member_branches_deleted"]) < len(members)
                  or any(pr not in left["members_closed"] for pr in members))
    untested = {"tree_tested": False} if answer.get("tree_tested") is False else {}
    _log(turn, "batch_merged", logging.WARNING if incomplete or untested else logging.INFO,
         staging_pr=batch["pr"], members=members, recovered=recover or answer.get("recovered") is True,
         cleanup_incomplete=incomplete, **left, **untested)


def _refused_too_long(turn: RepositoryTurn, batch: dict[str, Any], save: Callable[[], None]) -> bool:
    """Keep the time of the first refused merge or rerun. True when the limit is over."""
    state, since = batch.get("progress") or (None, 0)
    if state != _MERGE_REFUSED or since < batch["wait_since"]:  # older than the run, so no refusal
        batch["progress"] = [_MERGE_REFUSED, turn.now()]
        save()
    return _waited_too_long(turn, batch)


def _waited_too_long(turn: RepositoryTurn, batch: Mapping[str, Any]) -> bool:
    return turn.now() - stall_since(batch) >= CI_WAIT_SECONDS


def _merge(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], save: Callable[[], None], *,
           recover: bool = False) -> bool:
    """Merge the recorded batch, or with ``recover`` finish one that is merged. True for an integrity stop.

    ``recover`` never aborts, and neither does a code that leaves the outcome unknown.
    """
    batch = row["batch"]
    answer = turn.batch_write(turn.gate.batch_merge, batch["pr"], batch["head"], batch["base"])
    if answer.get("ok") is True:
        _landed(turn, row, numbers, save, answer, recover=recover)
        return False
    code = str(answer.get("code") or "BATCH_MERGE_FAILED")
    if recover or code in _KEEP or _stops(turn, code):
        return _halt(turn, batch["pr"], code, answer)
    if code in _REBUILD:
        return _abort(turn, row, save, f"rebuild:{code}")
    if _refused_too_long(turn, batch, save):
        return _abort(turn, row, save, f"merge_refused:{code}")
    return _halt(turn, batch["pr"], code, answer)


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


def _solo_red(turn: RepositoryTurn, row: dict[str, Any], member: Mapping[str, Any],
              code: str) -> tuple[str, dict[str, Any]]:
    """Count a failed run of the only member, and park it at the limit. The event for the log."""
    batch, pr = row["batch"], member["pr"]
    head, counted, _, reds = row.get("suspects", {}).get(str(pr), (member["head"], None, None, 0))
    if counted != batch["pr"]:  # a refused abort repeats this call
        reds = reds + 1 if head == member["head"] else 1
        row.setdefault("suspects", {})[str(pr)] = [member["head"], batch["pr"], batch["run"][0], reds]
        if reds >= SOLO_RED_LIMIT:  # only a new head ends ``stuck``: its own narrow run is no proof
            row["parked"][str(pr)] = park_record(
                {}, "stuck", turn.now, code=code, head=member["head"], base=member["base"],
                run=list(batch["run"]), review=[None, None], claim_sha=member["claim"])
    if reds < SOLO_RED_LIMIT:
        return "suspect_red", {"pr": pr, "reds": reds, "code": code}
    return "batch_parked", {"pr": pr, "reason": "stuck", "code": code}


def _split(turn: RepositoryTurn, row: dict[str, Any], save: Callable[[], None], *, stalled: bool = False,
           refused: str | None = None) -> bool:
    """Record the suspects of a failed batch, then abort it. True for an integrity stop.

    The record comes first: a refused abort loses no suspect, and its repeat counts nothing. ``refused`` is
    the code of a rerun that was refused for too long. It proves nothing about a member, so nothing is counted.
    """
    batch = row["batch"]
    members = [member["pr"] for member in batch["members"]]
    others = [[pr for pr in group if pr not in members] for group in row.get("pending_splits", ())]
    if half := len(members) // 2:
        left, right = members[:half], members[half:]
        event, fields = "batch_bisected", {"left": left, "right": right}
        _set_splits(turn, row, [left, right, *others])
    else:
        event, fields = (("suspect_requeued", {"pr": members[0], "code": refused}) if refused else
                         _solo_red(turn, row, batch["members"][0], "BATCH_CI_STALLED" if stalled else "BATCH_CI_FAILED"))
        # After the count: the entry of a group over the limit goes with it.
        _set_splits(turn, row, [*others, members])
    save()
    stop = _abort(turn, row, save, f"rerun_refused:{refused}" if refused else "ci_stalled" if stalled else "red_ci")
    if row["batch"] is None:
        _log(turn, event, logging.WARNING, staging_pr=batch["pr"], **fields)
    return stop


def _failed(turn: RepositoryTurn, row: dict[str, Any], save: Callable[[], None]) -> bool:
    """Ask once for the rerun of lost CI, else split the batch. True for an integrity stop."""
    batch = row["batch"]
    if batch["rerun_used"]:
        return _split(turn, row, save)
    answer = turn.batch_write(turn.gate.rerun_lost, batch["pr"])
    if answer.get("ok") is True:
        batch.update(rerun_used=True, wait_since=turn.now())
        save()
        _log(turn, "batch_rerun", logging.INFO, staging_pr=batch["pr"], ci_run_id=batch["run"][0],
             ci_run_attempt=batch["run"][1])
        return _end(turn, batch["pr"], "BATCH_WAIT")
    code = str(answer.get("code") or "RERUN_FAILED")
    if code in _NO_RERUN:
        return _split(turn, row, save)
    if _stops(turn, code) or not _refused_too_long(turn, batch, save):
        return _halt(turn, batch["pr"], code, answer)
    return _split(turn, row, save, refused=code)


def _follow(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], open_prs: Collection[int],
            save: Callable[[], None]) -> bool:
    """Read the staging pull request. The first rule that fits wins. True for an integrity stop."""
    batch = row["batch"]
    pr = batch["pr"]
    inspected: Mapping[str, Any] = turn.inspect(pr)
    if inspected.get("ok") is not True:
        code = str(inspected.get("code") or "PR_INSPECT_FAILED")
        # A read that raised says nothing about the batch, so it never splits.
        if (pr in open_prs and not _stops(turn, code) and not code.startswith("CANDIDATE_ERROR:")
                and _waited_too_long(turn, batch)):
            return _split(turn, row, save, stalled=True)
        return _halt(turn, pr, code, inspected)
    state, same_head = inspected.get("pr_state"), inspected.get("head_sha") == batch["head"]
    if state == "merged":  # it landed, so an abort is never right
        return (_merge(turn, row, numbers, save, recover=True) if same_head
                else _halt(turn, pr, "BATCH_ORPHAN_UNTRUSTED"))
    if state == "closed":  # a stop in the middle of an abort can leave the branch
        return _abort(turn, row, save, "closed")
    if state not in ("open", "draft") or pr not in open_prs:
        return _halt(turn, pr, "PR_STATE_UNKNOWN")
    if inspected.get("queue_hold"):
        return _halt(turn, pr, "BATCH_HELD")
    if turn.base_head is not None and turn.base_head != batch["base"]:
        return _abort(turn, row, save, "main_moved")
    if not same_head:
        return _halt(turn, pr, "BATCH_ORPHAN_UNTRUSTED")
    if (base := inspected.get("base_sha")) and base != batch["base"]:
        return _abort(turn, row, save, "base_mismatch")
    _note_run(turn, batch, inspected, save)
    if inspected.get("ci_state") == "green":
        return _merge(turn, row, numbers, save)
    if inspected.get("ci_state") == "red" or inspected.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS:
        return _failed(turn, row, save)
    if _waited_too_long(turn, batch):
        return _split(turn, row, save, stalled=True)
    return _end(turn, pr, "BATCH_WAIT")


def _suspects(row: Mapping[str, Any]) -> set[int]:
    """The pull requests of a failed batch. Each one can run only with its own group."""
    return {pr for group in row.get("pending_splits", ()) for pr in group}


def _set_splits(turn: RepositoryTurn, row: dict[str, Any], groups: list[list[int]]) -> None:
    """Store the first groups that have a member, and only the ``suspects`` entries of their members."""
    groups = [group for group in groups if group]
    for dropped in groups[MAX_SPLITS:]:
        _log(turn, "split_dropped", logging.WARNING, members=dropped, reason="group_limit")
    row["pending_splits"] = groups[:MAX_SPLITS]
    kept = _suspects(row)
    row["suspects"] = {key: entry for key, entry in row.get("suspects", {}).items() if int(key) in kept}
    for key in _SPLIT_KEYS:
        if not row[key]:
            del row[key]


def _forget_suspects(turn: RepositoryTurn, row: dict[str, Any], gone: Collection[int]) -> bool:
    """Take ``gone`` out of the groups. True when the row changed."""
    if _suspects(row).isdisjoint(gone):
        return False
    _set_splits(turn, row, [[pr for pr in group if pr not in gone] for group in row["pending_splits"]])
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


def _release_park(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, save: Callable[[], None],
                  pr: int, read: Mapping[str, Any]) -> bool:
    """End the park of ``pr`` when ``read`` proves a new head that lacks at most CI or a refresh. A red one stays."""
    park, head = row["parked"][str(pr)], read.get("head_sha")
    try:
        if (SHA.fullmatch(head) is None or head == park["head"] or unready_reason(
                row, pr, {**read, "ci_run_conclusion": "success", "refresh_first": False}, renovate=pr in facts.renovate)):
            return False
    except TypeError:  # a damaged value can hide a hold
        return False
    del row["parked"][str(pr)]
    save()
    _log(turn, "park_released", logging.INFO, pr=pr, reason=park["reason"], old_head=park["head"], head=head)
    return True


def _scan(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, save: Callable[[], None],
          reads: dict[int, Mapping[str, Any]]) -> tuple[tuple[int, str] | None, str | None, Stale | None]:
    """``scan_ready`` with what it can change in the row."""
    return scan_ready(turn, row, facts, _suspects(row), lambda: _drop_due(turn, row, save, "changes_requested"),
                      lambda pr, read: _release_park(turn, row, facts, save, pr, read), reads)


def _clean_up(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, open_prs: Collection[int],
              save: Callable[[], None]) -> None:
    """Drop an owed turn that is dead, and the suspects that landed or are not open."""
    _drop_dead_due(turn, row, facts, open_prs, save)
    # ``open_prs`` still has one that landed in this pass.
    landed = {result["pr"] for result in turn.summary["results"] if result.get("outcome") == "merged"}
    if _forget_suspects(turn, row, landed | {pr for pr in _suspects(row) if pr not in open_prs}):
        save()


def _clear_linger(row: dict[str, Any], save: Callable[[], None]) -> None:
    if row.pop("linger_since", None) is not None:
        save()


def batch_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
              open_prs: Collection[int], save: Callable[[], None], preempted: object = None) -> bool:
    """Follow the batch of ``row``, or clean up and open one when the turn is free. True for an integrity stop.

    ``turn.ended`` is set when a batch stays, is merged or opens, when a staging pull request is not the one of
    the record, when the branches could not be read, and after a stop code. When ``preempted`` is not ``None``,
    no batch is checked and ``turn.batch_checked`` stays ``False``, while off-policy cleanup still runs.
    """
    batch = row.get("batch")
    turn.batch_checked = preempted is None and row["active"] is None
    if preempted is not None or batch is None and turn.rules.batching == "off":
        if batch is None and turn.rules.batching == "off":
            keys = (*(_SPLIT_KEYS if preempted is not None or row["active"] is None else ()), "linger_since")
            if not row.keys().isdisjoint(keys):
                for key in keys:
                    row.pop(key, None)
                save()
        return False
    if facts.staging is None:
        return _halt(turn, batch["pr"] if batch else 0, "BATCH_LISTING_UNREADABLE")
    if batch is None and row["active"] is not None:
        if turn.recovery_only:
            _clear_linger(row, save)
        return False
    recorded = (batch["pr"], batch["branch"]) if batch else None
    orphan = next((item[0] for item in facts.staging.items() if item != recorded), None)
    if orphan is not None:
        return _halt(turn, orphan, "BATCH_ORPHAN_UNTRUSTED")
    if batch is not None or turn.recovery_only:
        _clear_linger(row, save)
    if batch is not None:
        if _follow(turn, row, numbers, open_prs, save):
            return True
        if row["batch"] is None:  # landed or aborted: the listing need not have named its staging one
            for order in (numbers, turn.queued or []):
                order[:] = [pr for pr in order if pr != batch["pr"]]
    if turn.ended or row["active"] is not None:
        return False
    _clean_up(turn, row, facts, open_prs, save)
    if turn.rules.batching != "coalesce":
        return False
    # Not at the top: that module needs the helpers of this one.
    from .queue_coalesce import coalesce, run_split

    if not turn.recovery_only and _suspects(row):
        stopped = run_split(turn, row, facts, numbers, open_prs=open_prs, save=save)
        if stopped is not None:
            return stopped
    reads: dict[int, Mapping[str, Any]] = {}
    stop, base, stale = _scan(turn, row, facts, save, reads)
    if stop is not None:
        return _halt(turn, *stop)
    if turn.recovery_only:
        return False
    return coalesce(turn, row, facts, numbers, base, reads, stale, open_prs=open_prs, save=save)
