"""The guard of a merge queue: it can hold a pass before each write but the status texts.

A guard is a function of the caller. It answers None, or why the queue must wait now. When it
holds, the state is saved and :class:`PassYield` ends the pass, so no write follows. The start
of a pass takes the time without a pass out of each wait, and gives the next repository the
first turn. ``docs/queue-guard.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from .operations import GateOperations
from .queue_order import _Repository, rotate_repositories
from .queue_state import QueueStateError

LOGGER = logging.getLogger(__name__)

#: None, or the reason, which is a code, and a detail for a person.
Guard = Callable[[], tuple[str, str] | None]

#: A longer time between two passes is no waiting: no queue was running.
PASS_GAP_SECONDS = 300
#: The guard is not asked before these. A new member is guarded until it has a place here.
_UNGUARDED = frozenset({"candidates", "inspect", "consent_preserved", "review_attempt", "queue_status"})


class PassYield(QueueStateError):
    """The guard holds. A step that catches errors lets this one pass, as each error of the state."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def check_guard(guard: Guard, state: dict[str, Any], save: Callable[[], None],
                clock: Callable[[], float] | None = None) -> None:
    """Return when the guard does not hold. Else save the state as it is, and raise.

    Give ``clock`` only after ``enter_pass``. Without it ``last_pass`` stays, so the next pass
    still sees the whole gap.
    """
    if (hold := guard()) is None:
        return
    if clock is not None:
        state["last_pass"] = clock()
    save()
    raise PassYield(*hold)


class GuardedOperations:
    """``gate`` with a call of ``check`` before each write but the status texts, and each read for a batch."""

    def __init__(self, gate: GateOperations, check: Callable[[], None]) -> None:
        self._gate, self._check = gate, check

    def __getattr__(self, name: str) -> Any:
        member = getattr(self._gate, name)
        if name in _UNGUARDED:
            return member

        def guarded(*arguments: Any, **named: Any) -> Any:
            self._check()
            return member(*arguments, **named)

        return guarded


def _wait_clocks(state: dict[str, Any]) -> Iterator[tuple[Any, Any]]:
    """Each stored time that a wait counts from, as its container and its key."""
    for row in state["repositories"].values():
        for record in filter(None, (row["active"], row.get("batch"))):
            yield from ((record, key) for key in record.keys() & {"wait_since", "scanned"})
            yield from ((record[key], place) for key, place in {"ci_missing": 1, "unmergeable": 2, "progress": 1}.items()
                        if key in record)
        yield from ((park, "since") for park in row["parked"].values() if "since" in park)
        if "linger_since" in row:
            yield row, "linger_since"


def enter_pass(state: dict[str, Any], repositories: Sequence[_Repository], clock: Callable[[], float],
               now: Callable[[], float]) -> list[_Repository]:
    """Start a pass in ``state`` and give the repositories in the order of their turns.

    ``clock`` is the clock of the host, which measures the gap. ``now`` is the one that the
    waits are read with: no time moves past it, and one that is later already stays.
    """
    started, last = clock(), state.get("last_pass")
    if last is not None and (gap := started - last) > PASS_GAP_SECONDS:
        ceiling, clocks = now(), list(_wait_clocks(state))
        for record, key in clocks:
            record[key] = min(record[key] + gap, max(record[key], ceiling))
        LOGGER.info("automerge: pass gap %d s; re-based %d wait timestamps", round(gap), len(clocks))
    state["last_pass"] = started
    ordered, state["cursor"] = rotate_repositories(repositories, state["cursor"])
    return ordered
