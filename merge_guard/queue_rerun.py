"""Ask the gate to run lost CI again: the step for the base branch, and one pull request.

The gate reads the head, proves the loss and owns the limit. The queue remembers in the row
that a head of the base branch needs no more asking, and in the turn that this branch is red.
``docs/queue-rehearsal.md`` and ``docs/queue-active.md`` have the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from typing import Any

from .operations import NOT_OFFERED
from .queue_order import ListingFacts
from .queue_state import MAIN_RERUN_SETTLED, QueueStateError
from .queue_turn import RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)

#: Refusals that are normal: a debug line, or an info line, and no warning.
_QUIET = frozenset({"RERUN_NOT_RED", "RERUN_RUN_ACTIVE"})
_DECLINED = frozenset({"RERUN_NOT_LOST", "RERUN_LIMIT_REACHED"})
#: The CI of the base branch failed. ``RERUN_STARTED`` too: the new run has no result yet.
_RED = _DECLINED | {"RERUN_STARTED"}


def _job_ids(jobs: Any) -> str:
    if not isinstance(jobs, list):
        return "-"
    return ", ".join(str(job) for job in jobs if type(job) is int) or "-"


def rerun_lost(turn: RepositoryTurn, pr: int) -> dict[str, Any] | None:
    """Ask once for the rerun of a pull request. Its result when the rerun started or met a stop code, else None.

    Any other answer and each other error proves no rerun, so the caller parks as without the question.
    A stop code, returned or raised, says nothing about the pull request: its result ends the pass.
    """
    try:
        answer = turn.gate.rerun_lost(turn.name, pr)
    except Exception as exc:  # noqa: BLE001 - any adapter error: read below as a refusal with its code
        answer = {"ok": False, "code": failure_record(pr, exc)["reason"]}  # damaged queue state passes
    code = answer.get("code") if isinstance(answer.get("code"), str) else "-"
    if code in turn.rules.stop_codes:
        return {"pr": pr, "outcome": "retained", "reason": code}
    if answer.get("ok") is not True or code != "RERUN_STARTED":
        if code != NOT_OFFERED:
            LOGGER.info("automerge: %s#%s no lost-job rerun: %s", turn.name, pr, code)
        return None
    LOGGER.info("automerge: %s#%s reran the CI job lost to infrastructure (run %s)", turn.name, pr, answer.get("run_id"))
    return {"pr": pr, "outcome": "retained", "reason": "CI_RERUN_LOST",
            **{key: answer.get(key) for key in ("run_id", "head_sha", "rerun_jobs")}}


def rerun_base_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
                   open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Ask once for the rerun. No answer and no error stops the turn. True for an integrity stop."""
    if turn.summary["authority_integrity_failed"]:
        return True
    head, checked = facts.main_head_sha, row.get("main_rerun_checked")
    turn.base_red = head is not None and checked == [head, "RERUN_LIMIT_REACHED"]
    # A green head stays green. A head at the rerun limit is asked again: a person can repair it.
    if head is not None and checked == [head, "RERUN_NOT_RED"]:
        LOGGER.debug("automerge: %s main lost-job rerun skipped (green on %s)", turn.name, head[:12])
        return False
    try:
        answer = turn.gate.rerun_lost_main(turn.name)
    except QueueStateError:
        raise
    except Exception as exc:  # noqa: BLE001 - any adapter error: the turn goes on
        LOGGER.warning("automerge: %s main lost-job rerun not asked: %s", turn.name, type(exc).__name__)
        return False
    code = answer.get("code") if isinstance(answer.get("code"), str) else "-"
    if code == NOT_OFFERED:
        return False
    turn.base_red |= code in _RED
    refused = answer.get("ok") is not True
    if not refused and code == "RERUN_STARTED":
        basis = answer.get("basis") if isinstance(answer.get("basis"), str) else "-"
        LOGGER.info("automerge: %s main reran failed CI jobs (basis %s, run %s, head %s, jobs %s)",
                    turn.name, basis, answer.get("run_id"), answer.get("head_sha"),
                    _job_ids(answer.get("rerun_jobs")))
    elif answer.get("rerun_started"):
        LOGGER.warning("automerge: %s main lost-job rerun stopped by %s after it started jobs %s",
                       turn.name, code, _job_ids(answer["rerun_started"]))
    elif refused and (code in _QUIET or checked == [head, code]):  # the same answer as before
        LOGGER.debug("automerge: %s main no lost-job rerun: %s", turn.name, code)
    elif refused and code in _DECLINED:
        LOGGER.info("automerge: %s main no lost-job rerun: %s", turn.name, code)
    else:
        LOGGER.warning("automerge: %s main lost-job rerun refused: %s", turn.name, code)
    if head is None:
        return False
    if (refused and not answer.get("rerun_started") and answer.get("settled") is True
            and code in MAIN_RERUN_SETTLED):
        turn.base_red = code in _RED  # a proven green answer ends a stored limit
        if checked != [head, code]:
            row["main_rerun_checked"] = [head, code]
            save()
    elif checked is not None and checked[0] != head:
        del row["main_rerun_checked"]
        save()
    return False
