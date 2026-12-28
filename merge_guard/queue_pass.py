"""One pass of a merge queue over several repositories under ``store.locked()``.

It enters the pass, lists every repository in rotated order, reruns lost CI on every base
branch, halts unreadable batch listings before preparing, runs turns and repairs, and
finishes with waiting mark clears and status texts only when no stop occurred.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .operations import CheckedOperations, GateOperations, OperationRefused
from .queue_batch import _halt
from .queue_coalesce import repair_row
from .queue_guard import Guard, GuardedOperations, PassYield, check_guard, enter_pass
from .queue_order import ListingFacts, QueueRules, listing_facts, queue_row
from .queue_prepare import flush_candidate_clears, prepare_row
from .queue_rerun import rerun_base_row
from .queue_state import (
    CONSENT_REASONS,
    HOLD_ID,
    PARK_OWNERS,
    QueueStateError,
    QueueStore,
    parked_details,
)
from .queue_status import QUEUE_HELD, descriptions, publish
from .queue_turn import RepositoryTurn, TurnRules
from .queue_turns import run_turns

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PassRepository:
    """One repository of a pass, with its gate adapter and rules."""

    name: str
    gate: GateOperations
    queue_rules: QueueRules
    turn_rules: TurnRules = field(default_factory=TurnRules)
    sleep: Callable[[float], None] = time.sleep


def _stopped(summaries: dict[str, dict[str, Any]]) -> bool:
    return any(s["authority_integrity_failed"] for s in summaries.values())


def _list_repositories(ordered: Sequence[PassRepository], gates: dict[str, GateOperations], state: dict[str, Any],
                       summaries: dict[str, dict[str, Any]], now: Callable[[], float]
                       ) -> dict[str, tuple[RepositoryTurn, dict[str, Any], ListingFacts, list[int], frozenset[int]]]:
    found: dict[str, tuple[RepositoryTurn, dict[str, Any], ListingFacts, list[int], frozenset[int]]] = {}
    for repo in ordered:
        name, summary = repo.name, summaries[repo.name]
        try:
            listed: dict[str, Any] = dict(gates[name].candidates(name))
        except QueueStateError:
            raise
        except Exception as exc:  # noqa: BLE001 - any adapter error leaves the row unchanged
            code = exc.code if isinstance(exc, OperationRefused) and isinstance(exc.code, str) and exc.code else None
            listed = {"ok": False, "code": code or f"PR_LIST_ERROR:{type(exc).__name__}"}
        pulls = listed.get("pull_requests", [])
        if listed.get("ok") is True and (not isinstance(pulls, list) or not all(type(n) is int and n > 0 for n in pulls)):
            listed = {"ok": False, "code": "PR_LIST_FAILED"}
        if listed.get("ok") is True:
            numbers = sorted(set(pulls))
            facts = listing_facts(listed, numbers, repo.queue_rules)
            if facts.unverified:
                summary["priority_unverified"] = facts.unverified
            if facts.untrusted:
                summary["priority_untrusted"] = facts.untrusted
            if facts.raised_ignored:
                summary["priority_raised_ignored"] = facts.raised_ignored
            ordered_nums = sorted(numbers, key=lambda n: (facts.priorities[n], n in facts.renovate))
            turn = RepositoryTurn(name, gates[name], now, repo.turn_rules, summary=summary, sleep=repo.sleep)
            found[name] = (turn, queue_row(state, name), facts, ordered_nums, frozenset(numbers))
        else:
            raw = listed.get("code")
            code = raw if isinstance(raw, str) and raw else "PR_LIST_FAILED"
            summary["error"] = code
            if code in repo.turn_rules.stop_codes:
                summary["authority_integrity_failed"] = True
                break
    return found


def _publish_hold(repositories: Sequence[PassRepository], store: QueueStore, hold_id: str | None,
                  now: Callable[[], float]) -> None:
    """Publish ``QUEUE_HELD`` once per hold id after a waiting yield. Errors are logged per repository."""
    hold = hold_id if isinstance(hold_id, str) and HOLD_ID.fullmatch(hold_id) else "-"
    try:
        with store.locked() as state:
            for repo in repositories:
                if state["repositories"].get(repo.name, {}).get("held") == hold:
                    continue
                try:
                    gate: GateOperations = CheckedOperations(repo.gate, batching=repo.turn_rules.batching != "off")
                    listed = gate.candidates(repo.name)
                    if not isinstance(listed, dict) or listed.get("ok") is not True:
                        code = listed.get("code") if isinstance(listed, dict) else None
                        LOGGER.warning("automerge hold not published: %s %s", repo.name, code or "PR_LIST_FAILED")
                        continue
                    pulls = listed.get("pull_requests", [])
                    if not isinstance(pulls, list) or not all(type(n) is int and n > 0 for n in pulls):
                        LOGGER.warning("automerge hold not published: %s PR_LIST_FAILED", repo.name)
                        continue
                    queued = sorted(set(pulls))
                    row = queue_row(state, repo.name)
                    described = descriptions(row, queued, "-")
                    held_any = False
                    for pr in queued:
                        parked = row["parked"].get(str(pr))
                        if parked is None or PARK_OWNERS[parked["reason"]] == "queue":
                            described[pr] = (QUEUE_HELD, None)
                            held_any = True
                    turn = RepositoryTurn(repo.name, gate, now, repo.turn_rules, sleep=repo.sleep)
                    if publish(turn, row, described, reassert_held=True) and held_any:
                        row["held"] = hold
                        LOGGER.info("automerge hold published: %s plan %s", repo.name, hold)
                    store.save(state)
                except QueueStateError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one failing adapter must not starve others
                    LOGGER.warning("automerge hold not published: %s %s", repo.name, type(exc).__name__)
    except QueueStateError as exc:
        LOGGER.warning("automerge hold not published: %s", exc)
    except Exception as exc:  # noqa: BLE001 - metadata only: the hold itself must stand
        LOGGER.warning("automerge hold not published: %s", type(exc).__name__)


def _release_held_repositories(
    ordered: Sequence[PassRepository],
    listed_repos: dict[str, tuple[RepositoryTurn, dict[str, Any], ListingFacts, list[int], frozenset[int]]],
    summaries: dict[str, dict[str, Any]],
    save: Callable[[], None],
    step_guard: Callable[[], None] | None,
) -> None:
    if _stopped(summaries):
        return
    for repo in ordered:
        if (entry := listed_repos.get(repo.name)) is None or entry[0].queued is None:
            continue
        turn, row = entry[0], entry[1]
        if "held" not in row and not any(pair[1] == QUEUE_HELD for pair in row.get("published", {}).values()):
            continue
        if step_guard is not None:
            step_guard()
        row.pop("held", None)
        save()
        if step_guard is not None:
            step_guard()
        publish(turn, row, descriptions(row, turn.queued, "-"), retain_published=turn.skipped)
        save()


def _stop_code(summary: dict[str, Any]) -> str | None:
    if summary.get("authority_integrity_failed"):
        for result in reversed(summary.get("results", [])):
            if result.get("authority_integrity_failed"):
                return result.get("reason")
    return summary.get("error")


def _write_decision(turn: RepositoryTurn, row: dict[str, Any], summary: dict[str, Any],
                    batch_before: int | None) -> None:
    """Log one decision line for a repository with batching enabled or a recorded batch."""
    try:
        batch, active, decision = row.get("batch"), row.get("active"), turn.batch_decision
        if turn.rules.batching == "off" and batch is None and batch_before is None:
            return
        opened = isinstance(batch, dict) and batch.get("pr") != batch_before
        record, due = active if batch is None else batch, row.get("serial_due")
        stop = _stop_code(summary)
        if stop or summary.get("authority_integrity_failed") or turn.batch_halted is not None:
            action = "halted"
        elif batch is not None:
            action = "batch_opened" if opened else "batch_active"
        else:
            action = "idle" if active is None else "pr_active"
        scanned = decision is not None and decision.get("ready") is not None
        reason = stop or turn.batch_halted or (None if opened else (decision or {}).get("reason") or "not_reached")
        payload = {
            "repository": turn.name, "action": action, "reason": reason,
            "active_reason": None if turn.active_reason == "-" else turn.active_reason,
            "holder": due if record is None else record["pr"],
            "since": None if record is None else record.get("wait_since"),
            "serial_due": due, "ready": decision["ready"] if scanned else None,
            "left_out": {code: sorted(prs) for code, prs in decision["left_out"].items()} if scanned else None,
            "scan_cut": decision.get("scan_cut") if decision is not None else None,
            "low_withheld": len(turn.withheld),
            "queue_depth": summary.get("queue_depth"),
        }
        LOGGER.info("automerge: queue_decision %s", json.dumps(payload, separators=(",", ":"), sort_keys=True))
    except Exception as exc:  # noqa: BLE001 - a diagnostic must never stop a pass
        LOGGER.warning("automerge: queue_decision not written: %s", type(exc).__name__)


def _run_pass(repositories: Sequence[PassRepository], store: QueueStore, summaries: dict[str, dict[str, Any]],
              now: Callable[[], float], clock: Callable[[], float], guard: Guard | None) -> None:
    with store.locked() as state:
        save = partial(store.save, state)
        if guard is not None:
            check_guard(guard, state, save)
        step_guard = None if guard is None else partial(check_guard, guard, state, save, clock)
        gates: dict[str, GateOperations] = {}
        for repo in repositories:
            gate: GateOperations = CheckedOperations(repo.gate, batching=repo.turn_rules.batching != "off")
            gates[repo.name] = gate if step_guard is None else GuardedOperations(gate, step_guard)
        ordered = enter_pass(state, repositories, clock, now)
        listed_repos = _list_repositories(ordered, gates, state, summaries, now)
        if listed_repos:
            save()
        if not _stopped(summaries):
            for repo in ordered:
                if (e := listed_repos.get(repo.name)) is not None and rerun_base_row(e[0], e[1], e[2], e[3], open_prs=e[4], save=save):
                    break
        for repo in ordered:
            if _stopped(summaries):
                break
            if (e := listed_repos.get(repo.name)) is None:
                continue
            if step_guard is not None:
                step_guard()
            batch = e[1].get("batch")
            if (e[0].rules.batching != "off" or batch is not None) and e[2].staging is None:
                if _halt(e[0], batch["pr"] if isinstance(batch, dict) else 0, "BATCH_LISTING_UNREADABLE"):
                    break
                continue
            if prepare_row(e[0], e[1], e[2], e[3], open_prs=e[4], save=save):
                break
        _release_held_repositories(ordered, listed_repos, summaries, save, step_guard)
        batches_before = {name: e[1]["batch"]["pr"] if isinstance(e[1].get("batch"), dict) else None
                          for name, e in listed_repos.items()}
        for repo in ordered:
            if _stopped(summaries):
                break
            if (e := listed_repos.get(repo.name)) is None or e[0].queued is None:
                continue
            if step_guard is not None:
                step_guard()
            if run_turns(e[0], e[1], e[2], e[3], e[4], save, step_guard):
                break
            if repair_row(e[0], e[1], e[2], e[3], open_prs=e[4], save=save):
                save()
                break
        prepared = [e for e in listed_repos.values() if e[0].queued is not None]
        for turn, *_ in prepared:
            if turn.batch_decision is not None:
                turn.summary["batch_decision"] = turn.batch_decision
        stopped = _stopped(summaries)
        if not stopped:
            for turn, row, *_, open_prs in prepared:
                flush_candidate_clears(turn, row, open_prs=open_prs, save=save)
        for turn, row, *_ in prepared:
            summary, current = turn.summary, now()
            described = descriptions(row, turn.queued or [], turn.active_reason)
            summary["queue_depth"] = len(described)
            active_slot = row["active"] if row["active"] is not None else row.get("batch")
            summary["head_wait_s"] = round(current - active_slot["wait_since"]) if active_slot is not None else 0
            owners = {"operator"} if active_slot is not None else {"operator", "queue"}
            consents = row.get("consented", {})
            # CONSENT_REASONS matches the Renovate label hold reasons; stale consents report a different reason.
            summary["park_wait_s"] = round(max(
                (current - parked["since"] for key, parked in row["parked"].items()
                 if "since" in parked
                 and (details := parked_details(parked, consents.get(key)))["owner"] in owners
                 and details["reason"] not in CONSENT_REASONS), default=0))
            _write_decision(turn, row, summary, batches_before.get(turn.name))
            if not stopped:
                publish(turn, row, described, retain_published=turn.skipped)
        if listed_repos:
            state["last_pass"] = clock()
            save()


def run_pass(repositories: Sequence[PassRepository], store: QueueStore, *, now: Callable[[], float] = time.time,
             clock: Callable[[], float] = time.time, guard: Guard | None = None,
             waiting_reasons: Collection[str] | None = None, hold_id: str | None = None) -> list[dict[str, Any]]:
    """Run one merge-queue pass over ``repositories`` under ``store.locked()``."""
    summaries = {r.name: {"repository": r.name, "results": [], "authority_integrity_failed": False} for r in repositories}
    if len(summaries) != len(repositories):
        raise ValueError("repository names must be unique")
    waiting_set = None if waiting_reasons is None else frozenset(waiting_reasons)
    try:
        _run_pass(repositories, store, summaries, now, clock, guard)
    except PassYield as hold:
        if waiting_set is None:
            raise
        waiting = hold.reason in waiting_set
        if waiting:
            _publish_hold(repositories, store, hold_id, now)
        for summary in summaries.values():
            summary.update(ok=waiting, skipped=True, hold={"reason": hold.reason, "detail": hold.detail})
            if not waiting:
                summary["error"] = hold.reason
    return [summaries[repo.name] for repo in repositories]
