"""What one repository carries through one pass of a merge queue: its gate, rules and results.

A failed read of one pull request is a result, not the end of the pass. Two failures are
more: damaged queue state always goes to the caller, and a stop code marks the summary, so
the pass must do no more work. ``docs/queue-rehearsal.md`` shows the results.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .operations import NOT_OFFERED, GateOperations, OperationRefused, Record
from .policy import valid_sha
from .queue_evidence import EvidenceRules
from .queue_parks import CLAIM_ERROR_CODES, run_identity
from .queue_state import QueueStateError, storable_evidence

#: After one of these codes nothing about the gate is certain. An adapter adds its own.
STOP_CODES = frozenset({
    "INTERNAL_ERROR", "PR_MERGE_POSTCONDITION_FAILED", "PR_MERGE_POSTCONDITION_FETCH_FAILED",
    "REVIEW_SUPERVISOR_INVALID", "REVIEW_SUPERVISOR_UNAVAILABLE"})

BATCHING = ("off", "coalesce", "drain")
#: The keys of a read that the queue looks up in a set of texts.
_TEXT_KEYS = ("pr_state", "blocking_reason", "ci_run_conclusion", "ci_reason", "ci_state", "claim_error")


@dataclass(frozen=True)
class TurnRules:
    """What one repository expects. ``executor_login`` is the account that the queue merges with."""

    evidence: EvidenceRules = field(default_factory=EvidenceRules)
    stop_codes: frozenset[str] = STOP_CODES
    executor_login: str | None = None
    #: ``off``; ``drain``: follow a batch and open none; ``coalesce``: open batches too. A recorded batch is always followed.
    batching: str = "off"

    def __post_init__(self) -> None:
        if self.batching not in BATCHING:
            raise ValueError(f"batching must be one of {', '.join(BATCHING)}")


def _summary() -> dict[str, Any]:
    return {"results": [], "authority_integrity_failed": False}


def failure_record(pull_request: int, error: Exception) -> dict[str, Any]:
    """The result of a pull request whose operation raised ``error``."""
    if isinstance(error, QueueStateError):
        raise error
    refused = error if isinstance(error, OperationRefused) else None
    code = refused.code if refused else None  # an adapter can break the declared type here too
    record = {"pr": pull_request, "outcome": "retained",
              "reason": code if isinstance(code, str) and code else f"CANDIDATE_ERROR:{type(error).__name__}"}
    claim_error = refused.claim_error if refused else None
    # An adapter can break the declared type, and an unhashable value must not raise here.
    if isinstance(claim_error, str) and claim_error in CLAIM_ERROR_CODES:
        record["claim_error"] = claim_error
    return record


def usable_read(answer: Record) -> dict[str, Any]:
    """``answer`` of a read as a new dict, or a failed read when the queue cannot use it.

    A merged or closed pull request needs no head and no base here: a gate may not have them,
    and a merged batch must still recover.
    """
    read = dict(answer)
    if read.get("ok") is True and (
            any(isinstance(read.get(key), (list, dict)) for key in _TEXT_KEYS)
            or not storable_evidence(run_identity(read), read.get("latest_delegated_review_id"), read.get("claim_sha"))
            or (read.get("pr_state") not in ("merged", "closed")
                and not (valid_sha(read.get("head_sha")) and valid_sha(read.get("base_sha"))))):
        return {"ok": False, "code": "INSPECT_UNUSABLE"}
    return read


@dataclass(frozen=True)
class Election:
    """The read of the new active pull request, and the slots that it took."""

    inspected: Mapping[str, Any]
    agent_slot: bool
    normal_slot: bool
    ticket_streak: int | None = None


@dataclass
class RepositoryTurn:
    """One repository in one pass. ``summary`` holds the results in the order they came.

    ``queued`` is the order of the next selection, or None before the row is prepared.
    ``skipped`` are the pull requests with no turn in this pass, because no read proved their head.
    ``election`` is set only in the turn that made the active record.
    ``ended`` is set when a batch owns the turn, or a red base branch leaves nobody to elect:
    nothing is elected or followed, but the texts are still published. It is not an integrity stop.
    ``refreshed`` says that the one refresh of the turn was asked for, whatever came of it.
    ``base_red`` is set when the CI of the base branch is known to have failed.
    ``base_head`` is the head of the base branch, from the listing or from a later merge of the turn.
    None when it is not known, and before the row is prepared.
    ``withheld`` are the low pull requests that a deep queue holds back.
    ``batch_decision`` says who is ready for a batch, or why a group of suspects or the active one got the turn.
    None when nothing looked for a batch, and after a stop code of the scan.
    ``batch_halted`` is the code of the last batch halt in this pass, including a retryable one, or None.
    ``batch_checked`` says that the step of the batch looked for one in this turn, because no pull request was active.
    ``priorities`` replace those of the listing in the election of this turn.
    ``active_read`` is the read of the active pull request, also a failed one.
    ``active_reason`` says why it is still active: ``waiting_ci``, ``refreshing``, ``merging``, ``waiting_review`` or ``-``.
    ``preempted`` says that the active pull request yielded to a preemption election in this round.
    ``sleep`` waits some seconds, only for the first run of a head that a refresh made.
    """

    name: str
    gate: GateOperations
    now: Callable[[], float]
    rules: TurnRules = field(default_factory=TurnRules)
    summary: dict[str, Any] = field(default_factory=_summary)
    queued: list[int] | None = None
    skipped: set[int] = field(default_factory=set)
    election: Election | None = None
    ended: bool = False
    refreshed: bool = False
    base_red: bool = False
    base_head: str | None = None
    withheld: set[int] = field(default_factory=set)
    batch_decision: dict[str, Any] | None = None
    batch_halted: str | None = None
    batch_checked: bool = False
    priorities: dict[int, int] = field(default_factory=dict)
    active_read: Mapping[str, Any] = field(default_factory=dict)
    active_reason: str = "-"
    preempted: bool = False
    inspected: dict[int, Mapping[str, Any]] = field(default_factory=dict)
    sleep: Callable[[float], None] = time.sleep

    @property
    def recovery_only(self) -> bool:
        """Whether only a pull request that repairs the base branch can get a turn."""
        return self.base_red and self.rules.batching == "coalesce"

    def record_inspected(self, pull_request: int, read: dict[str, Any]) -> dict[str, Any]:
        """Record a successful read for tier reporting and return it."""
        if read.get("ok") is True:
            self.inspected[pull_request] = dict(read)
        return read

    def inspect(self, pull_request: int) -> dict[str, Any]:
        """The answer of ``inspect``. A read that raised or is unusable has ``ok`` false and its code."""
        return self.record_inspected(pull_request, usable_read(self._read(self.gate.inspect, pull_request)))

    def inspect_candidate(self, pull_request: int) -> dict[str, Any]:
        """The read for a batch, or ``inspect`` when the gate does not offer it."""
        read = usable_read(self._read(self.gate.inspect_batch_candidate, pull_request))
        return self.inspect(pull_request) if read.get("code") == NOT_OFFERED else self.record_inspected(pull_request, read)

    def review_attempt(self, pull_request: int, inspected: Mapping[str, Any]) -> dict[str, Any]:
        """What became of the last review of the head in ``inspected``. A failure has ``ok`` false and its code."""
        return self._read(lambda name, pr: self.gate.review_attempt(name, pr, inspected), pull_request)

    def _read(self, member: Callable[[str, int], Record], pull_request: int) -> dict[str, Any]:
        try:
            return dict(member(self.name, pull_request))
        except Exception as exc:  # noqa: BLE001 - any adapter error is one failed read
            return {"ok": False, "code": failure_record(pull_request, exc)["reason"]}

    def batch_write(self, write: Callable[..., Record], *arguments: Any) -> Record:
        """The answer of a batch write. A refusal that was raised is an answer too.

        Any other error passes and ends the pass, so no other write follows an unknown outcome.
        """
        try:
            return write(self.name, *arguments)
        except OperationRefused as exc:
            return {"ok": False, "code": exc.code}

    def record(self, result: dict[str, Any]) -> bool:
        """Add ``result`` to the summary. True for a code after which the pass must stop."""
        stop = result.get("reason") in self.rules.stop_codes
        if stop:
            result["authority_integrity_failed"] = self.summary["authority_integrity_failed"] = True
        self.summary["results"].append(result)
        return stop
