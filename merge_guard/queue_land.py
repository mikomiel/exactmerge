"""The mark and the merge of the active pull request, each from its own read.

Only ``land`` merges, one time, with the head and base of a second read. No turn that sets a
mark merges. The gate checks all evidence again and can refuse.
``docs/queue-active.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from .queue_coalesce import needs_full_run
from .queue_evidence import (
    RENOVATE_HOLD_REASONS,
    admit_evidence,
    approved,
    evidence_unknown,
)
from .queue_parks import inspection_hold
from .queue_turn import RepositoryTurn, failure_record, usable_read

LOGGER = logging.getLogger(__name__)

CANDIDATE_MARKED = "PR_CANDIDATE_MARKED"
#: How often, and with which pause, the head of a refresh is read again while it has no run.
#: The run of the mark can then replace the run that the refresh starts.
REFRESHED_RUN_POLLS = 5
REFRESHED_RUN_POLL_SECONDS = 2.0
_APPROVAL_KEYS = ("approval_basis", "reviewed_head_sha", "reviewed_base_sha")

#: A result record, whether a new mark was set, and whether the gate refused a merge.
Attempt = tuple[dict[str, Any], bool, bool]
#: Tries a batch before a mark. True when that ended the turn: the result then counts for nothing.
Stage = Callable[[Mapping[str, Any]], bool]
STAGED: Attempt = {}, False, False


def refuse_damaged_hold(inspected: Mapping[str, Any]) -> None:
    """A damaged hold can hide a real one."""
    if isinstance(inspected.get("renovate_hold"), (list, dict)):
        raise TypeError("damaged hold")


def set_mark(turn: RepositoryTurn, pr: int, inspected: Mapping[str, Any]) -> Attempt:
    """Set the candidate mark. After an error the next read shows whether it is there."""
    try:
        answer = turn.gate.mark_candidate(turn.name, pr, True)
    except Exception as exc:  # noqa: BLE001 - any adapter error: the mark is not proven
        return failure_record(pr, exc), False, False
    if answer.get("ok") is not True:
        return {"pr": pr, "outcome": "retained", "reason": str(answer["code"])}, False, False
    result = {"pr": pr, "outcome": "retained", "reason": CANDIDATE_MARKED}
    if (unknown := evidence_unknown(inspected)) is not None:
        result["detail"] = unknown
    return result, answer.get("changed") is True, False


def mark_refreshed(turn: RepositoryTurn, pr: int, result: dict[str, Any], stage: Stage) -> bool:
    """Mark the head that a refresh made, when a new read shows its approval. True for a new mark.

    ``result`` stays the one of the refresh. It gets the ``reason`` only of a stop code
    of a read or of the mark. A failed read marks nothing. Without a stop code it is only logged.
    """
    rules = turn.rules.evidence
    inspected = turn.inspect(pr)
    for _ in range(REFRESHED_RUN_POLLS):
        if not (inspected.get("ok") and approved(inspected) and admit_evidence(inspected, rules).mark_needed
                and inspected.get("ci_reason") == "CI_RUN_MISSING"):
            break
        turn.sleep(REFRESHED_RUN_POLL_SECONDS)
        inspected = turn.inspect(pr)
    if not inspected.get("ok") and inspected.get("code") in turn.rules.stop_codes:
        result["reason"] = inspected["code"]  # as for a failed mark below
        return False
    if not (inspected.get("ok") and approved(inspected)):
        LOGGER.info("automerge: %s#%s refreshed and not marked: no approved read of the refreshed head", turn.name, pr)
        return False
    if not admit_evidence(inspected, rules).mark_needed:
        return False
    if inspected.get("ci_reason") == "CI_RUN_MISSING" or inspected.get("ci_state") == "unavailable":
        LOGGER.info("automerge: %s#%s refreshed and not marked: %s", turn.name, pr,
                    inspected.get("ci_reason") or "ci_unavailable")
        return False
    if stage(inspected):
        return False
    marked, changed, _ = set_mark(turn, pr, inspected)
    if marked["reason"] in turn.rules.stop_codes:
        result["reason"] = marked["reason"]
    elif marked["reason"] != CANDIDATE_MARKED:
        LOGGER.warning("automerge: %s#%s refreshed but not marked: %s", turn.name, pr, marked["reason"])
    return changed


def land(turn: RepositoryTurn, row: Mapping[str, Any], stage: Stage) -> Attempt:
    """Read the active pull request again, and then mark it, merge it or keep it. An error passes.

    Without a consent a head that moved since the first read can merge: it is approved too.
    """
    pr = row["active"]["pr"]
    consent, current = row.get("consented", {}).get(str(pr)), turn.record_inspected(
        pr, usable_read(turn.gate.inspect(turn.name, pr)))

    def retained(reason: str, *, refused: bool = False, **more: str) -> Attempt:
        return {"pr": pr, "outcome": "retained", "reason": reason, **more}, False, refused

    if current.get("ok") is not True:
        return retained(str(current.get("code") or "INSPECT_FAILED"))
    if consent is not None and current.get("head_sha") != consent[0]:
        return retained("RENOVATE_CONSENT_STALE")
    if (held := inspection_hold(pr, current)) is not None:
        return held[0], False, False
    refuse_damaged_hold(current)
    if current.get("review_state") != "approved":
        return retained(str(current.get("blocking_reason") or "PR_REVIEW_NOT_APPROVED"))
    adm = admit_evidence(current, turn.rules.evidence)
    if adm.mark_needed:
        if not adm.lands_next:
            return retained(str(current.get("blocking_reason") or "PR_CI_NOT_GREEN"))
        return STAGED if stage(current) else set_mark(turn, pr, current)
    if needs_full_run(turn, row, current):
        return STAGED if stage(current) else retained("SUSPECT_NEEDS_FULL_RUN")
    answer = turn.gate.merge(turn.name, pr, current.get("head_sha"), current.get("base_sha"))
    if answer.get("ok") is True:
        return {"pr": pr, "outcome": "merged",
                **{key: current[key] for key in _APPROVAL_KEYS if current.get(key) is not None}}, False, False
    hold = answer.get("hold_reason")
    known = isinstance(hold, str) and hold in RENOVATE_HOLD_REASONS
    return retained(str(answer["code"]), refused=True, **({"hold_reason": hold} if known else {}))
