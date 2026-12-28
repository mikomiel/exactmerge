"""Several turns of one repository in one pass of a merge queue.

Each round checks the guard, follows or opens a batch before following the active pull
request, elects when no pull request is active (or after preemption), follows the active
one, and lets a waiting one be passed or released. A stop code saves the row and ends the
loop with no further call. ``docs/queue-rehearsal.md`` has the steps.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

from .queue_active import active_row
from .queue_batch import batch_row
from .queue_coalesce import overtake_row
from .queue_holds import queue_candidate_clear
from .queue_order import PRIORITY_HIGH, PRIORITY_NORMAL, ListingFacts
from .queue_prepare import clear_candidate
from .queue_select import _election_facts, elect_active, elect_row, select_candidate
from .queue_turn import RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)


def _restore_kept(numbers: list[int], queued: list[int] | None, pr: int) -> None:
    if pr not in numbers:
        order = queued or ()
        before = set(order[:order.index(pr)]) if pr in order else set()
        numbers.insert(next((i for i, n in enumerate(numbers) if n not in before), len(numbers)), pr)


def run_turns(
    turn: RepositoryTurn,
    row: dict[str, Any],
    facts: ListingFacts,
    numbers: list[int],
    open_prs: Collection[int],
    save: Callable[[], None],
    guard: Callable[[], None] | None = None,
) -> bool:
    """Run the turns of one repository until it waits, ends or hits a stop code.

    ``guard`` is the checkpoint callable of ``check_guard`` (saving state before raising
    ``PassYield``), or ``None`` when no guard runs. Returns True for an integrity stop.
    """
    if turn.summary["authority_integrity_failed"]:
        save()
        return True
    if turn.ended:
        return False
    preempted: tuple[dict[str, Any], Mapping[str, Any]] | None = None
    reread: Mapping[str, Any] | None = None
    while True:
        if guard is not None:
            guard()
        turn.election = None
        turn.active_read = {}
        turn.active_reason = "-"
        turn.preempted = False
        if batch_row(turn, row, facts, numbers, open_prs=open_prs, save=save, preempted=preempted):
            save()
            return True
        if turn.ended:
            return False
        if preempted is not None:
            kept, kept_read = preempted
            pr, inspected, stop = select_candidate(
                turn, row, facts, numbers, open_prs=open_prs, save=save, kept_pr=kept["pr"])
            if str(kept["pr"]) in row["parked"]:
                row["active"] = preempted = None
            elif kept["pr"] not in turn.queued:
                if row["active"] is not None and row["active"]["pr"] == kept["pr"]:
                    row["active"] = None
                    queue_candidate_clear(turn, row, kept["pr"], kept_read)
                preempted = None
            if stop:
                save()
                return True
            if pr is None or inspected is None:
                save()
                return False
            blocking = inspected.get("blocking_reason")
            if isinstance(blocking, str) and blocking in turn.rules.stop_codes:
                turn.record({"pr": pr, "outcome": "retained", "reason": blocking})
                save()
                return True
            if preempted is not None:
                priorities = facts.priorities | turn.priorities
                if pr == kept["pr"] or priorities.get(pr, PRIORITY_NORMAL) != PRIORITY_HIGH:
                    preempted = None
                    _restore_kept(numbers, turn.queued, kept["pr"])
                    reread = inspected if pr == kept["pr"] else kept_read
                    continue
            if isinstance(inspected.get("renovate_hold"), (list, dict)):
                if turn.record(failure_record(pr, TypeError("damaged hold"))):
                    save()
                    return True
                if preempted is not None:
                    preempted = None
                    _restore_kept(numbers, turn.queued, kept["pr"])
                    reread = kept_read
                    continue
                save()
                return False
            if preempted is not None:
                preempted = None
                LOGGER.info("automerge: %s#%s preempted by a high-priority PR", turn.name, kept["pr"])
                clear_candidate(turn, kept["pr"], kept_read)
            election_facts = _election_facts(turn, row, facts, numbers) or replace(
                facts, priorities=facts.priorities | turn.priorities)
            elect_active(turn, row, election_facts, numbers, pr, inspected)
            save()
        elif row["active"] is None:
            if elect_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
                save()
                return True
            if turn.ended or row["active"] is None:
                return False
        selected, reread = reread, None
        if active_row(turn, row, facts, numbers, open_prs=open_prs, save=save, selected=selected, preempt=True):
            save()
            return True
        if turn.ended:
            return False
        if turn.preempted:
            preempted = (row["active"], turn.active_read)
            continue
        if row["active"] is None:
            continue
        if overtake_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
            save()
            return True
        if row["active"] is None and not turn.ended:
            continue
        return False
