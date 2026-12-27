"""Several turns of one repository in one pass of a merge queue.

Each round checks the guard, follows or opens a batch, elects when no pull request is
active, follows the active one, and lets a waiting one be passed or released. A stop code
saves the row and ends the loop with no further call. ``docs/queue-rehearsal.md`` has the steps.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from .queue_active import active_row
from .queue_batch import batch_row
from .queue_coalesce import overtake_row
from .queue_order import ListingFacts
from .queue_select import elect_row
from .queue_turn import RepositoryTurn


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
    while True:
        if guard is not None:
            guard()
        turn.election = None
        turn.active_read = {}
        turn.active_reason = "-"
        if batch_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
            save()
            return True
        if turn.ended:
            return False
        if row["active"] is None:
            if elect_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
                save()
                return True
            if turn.ended or row["active"] is None:
                return False
        if active_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
            save()
            return True
        if turn.ended:
            return False
        if row["active"] is None:
            continue
        if overtake_row(turn, row, facts, numbers, open_prs=open_prs, save=save):
            save()
            return True
        if row["active"] is None and not turn.ended:
            continue
        return False
