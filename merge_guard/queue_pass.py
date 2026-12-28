"""One pass of a merge queue over several repositories under ``store.locked()``.

It enters the pass, lists every repository in rotated order, reruns lost CI on every base
branch, halts unreadable batch listings before preparing, runs turns and repairs, and
finishes with waiting mark clears and status texts only when no stop occurred.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .operations import CheckedOperations, GateOperations, OperationRefused
from .queue_batch import _halt
from .queue_coalesce import repair_row
from .queue_guard import Guard, GuardedOperations, check_guard, enter_pass
from .queue_order import ListingFacts, QueueRules, listing_facts, queue_row
from .queue_prepare import flush_candidate_clears, prepare_row
from .queue_rerun import rerun_base_row
from .queue_state import QueueStateError, QueueStore
from .queue_status import descriptions, publish
from .queue_turn import RepositoryTurn, TurnRules
from .queue_turns import run_turns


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


def run_pass(repositories: Sequence[PassRepository], store: QueueStore, *, now: Callable[[], float] = time.time,
             clock: Callable[[], float] = time.time, guard: Guard | None = None) -> list[dict[str, Any]]:
    """Run one merge-queue pass over ``repositories`` under ``store.locked()``."""
    summaries = {r.name: {"repository": r.name, "results": [], "authority_integrity_failed": False} for r in repositories}
    if len(summaries) != len(repositories):
        raise ValueError("repository names must be unique")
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
        if not _stopped(summaries):
            for turn, row, *_, open_prs in prepared:
                flush_candidate_clears(turn, row, open_prs=open_prs, save=save)
            for turn, row, *_ in prepared:
                publish(turn, row, descriptions(row, turn.queued or [], turn.active_reason), retain_published=turn.skipped)
        if listed_repos:
            state["last_pass"] = clock()
            save()
    return [summaries[repo.name] for repo in repositories]
