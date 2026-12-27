"""The mark of the active pull request, from the first read or from a read after a refresh.

``docs/queue-active.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .queue_evidence import approved, evidence_unknown, mark_needed
from .queue_turn import RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)

CANDIDATE_MARKED = "PR_CANDIDATE_MARKED"
#: How often, and with which pause, the head of a refresh is read again while it has no run.
#: The run of the mark can then replace the run that the refresh starts.
REFRESHED_RUN_POLLS = 5
REFRESHED_RUN_POLL_SECONDS = 2.0

#: A result record, and whether a new mark was set.
Attempt = tuple[dict[str, Any], bool]


def set_mark(turn: RepositoryTurn, pr: int, inspected: Mapping[str, Any]) -> Attempt:
    """Set the candidate mark. After an error the next read shows whether it is there."""
    try:
        answer = turn.gate.mark_candidate(turn.name, pr, True)
    except Exception as exc:  # noqa: BLE001 - any adapter error: the mark is not proven
        return failure_record(pr, exc), False
    if answer.get("ok") is not True:
        return {"pr": pr, "outcome": "retained", "reason": str(answer["code"])}, False
    result = {"pr": pr, "outcome": "retained", "reason": CANDIDATE_MARKED}
    if (unknown := evidence_unknown(inspected)) is not None:
        result["detail"] = unknown
    return result, answer.get("changed") is True


def mark_refreshed(turn: RepositoryTurn, pr: int, result: dict[str, Any]) -> bool:
    """Mark the head that a refresh made, when a new read shows its approval. True for a new mark.

    ``result`` stays the one of the refresh. It gets the ``reason`` only of a stop code
    of the mark. A failed read marks nothing and is only logged, also for a stop code.
    """
    rules = turn.rules.evidence
    inspected = turn.inspect(pr)
    for _ in range(REFRESHED_RUN_POLLS):
        if not (inspected.get("ok") and approved(inspected) and mark_needed(inspected, rules)
                and inspected.get("ci_reason") == "CI_RUN_MISSING"):
            break
        turn.sleep(REFRESHED_RUN_POLL_SECONDS)
        inspected = turn.inspect(pr)
    if not (inspected.get("ok") and approved(inspected)):
        LOGGER.info("automerge: %s#%s refreshed and not marked: no approved read of the refreshed head", turn.name, pr)
        return False
    if not mark_needed(inspected, rules):
        return False
    if inspected.get("ci_reason") == "CI_RUN_MISSING" or inspected.get("ci_state") == "unavailable":
        LOGGER.info("automerge: %s#%s refreshed and not marked: %s", turn.name, pr,
                    inspected.get("ci_reason") or "ci_unavailable")
        return False
    marked, changed = set_mark(turn, pr, inspected)
    if marked["reason"] in turn.rules.stop_codes:
        result["reason"] = marked["reason"]
    elif marked["reason"] != CANDIDATE_MARKED:
        LOGGER.warning("automerge: %s#%s refreshed but not marked: %s", turn.name, pr, marked["reason"])
    return changed
