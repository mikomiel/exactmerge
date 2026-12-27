"""The step that follows the active pull request: it goes on, waits, or is parked.

This is the last check before a refresh, a mark or a merge, and it does none of them. When
nothing stops the pull request, the step keeps the active record and ends.
``docs/queue-active.md`` has the rules.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from .queue_evidence import (
    TERMINAL_FAILURE_CONCLUSIONS,
    narrowed_run_accepted,
    refresh_eligible,
    review_before_refresh,
)
from .queue_holds import observe_hold
from .queue_order import RENOVATE_HOLD_LABELS, ListingFacts
from .queue_parks import (
    CLAIM_ERROR_CODES,
    inspection_hold,
    observed_run,
    park_record,
    stuck,
)
from .queue_prepare import clear_candidate, flush_candidate_clears
from .queue_select import ci_started, exhausted_review
from .queue_state import CONSENT_REASONS, note_progress, stall_since
from .queue_turn import RepositoryTurn

#: How long the queue waits for a CI verdict, or for an active pull request that it cannot read.
CI_WAIT_SECONDS = 3600
#: The shorter wait while no run started.
CI_START_WAIT_SECONDS = 1200
#: A forge can report a conflict for a short time while it checks again after a merge.
MERGEABLE_SETTLE_SECONDS = 60
_NOT_STARTED = frozenset({"CI_RUN_MISSING", "CI_RUN_QUEUED"})

#: A result record, and the reason to park or None to wait.
_Verdict = tuple[dict[str, Any], str | None]


def consent_missing(inspected: Mapping[str, Any]) -> bool:
    """Whether a Renovate pull request with no recorded consent still needs one.

    A hold label in the history needs one, also when it is gone. A history that is absent
    or damaged can hide such a label.
    """
    history = inspected.get("label_history")
    return (not isinstance(history, list) or not all(isinstance(name, str) for name in history)
            or not RENOVATE_HOLD_LABELS.keys().isdisjoint(history))


def review_missing(inspected: Mapping[str, Any]) -> bool:
    """Whether the pull request is ready for a review and has no approval on this base."""
    ready = (inspected.get("ci_state") == "green"
             or narrowed_run_accepted(inspected) and inspected.get("ci_run_conclusion") == "success")
    return ((ready and not refresh_eligible(inspected) or review_before_refresh(inspected))
            and inspected.get("blocking_reason") not in {"PR_REVIEW_CHANGES_REQUESTED", "PR_NOT_MERGEABLE"}
            and inspected.get("claim_error") not in CLAIM_ERROR_CODES
            and inspected.get("review_state") != "approved")


def verdict(active: Mapping[str, Any], inspected: Mapping[str, Any], now: Callable[[], float], *,
            consent: list[str] | None, renovate: bool, red_renovate: bool) -> _Verdict | None:
    """What stops the active pull request, or None when it can go on. The first rule wins.

    With ``red_renovate`` a refresh can still repair a failed run on an older base.
    """
    pr, blocking = active["pr"], inspected.get("blocking_reason")

    def retained(reason: str, park: str | None, **more: str) -> _Verdict:
        return {"pr": pr, "outcome": "retained", "reason": reason, **more}, park

    if (held := inspection_hold(pr, inspected)) is not None:
        return held
    if consent is not None and inspected.get("head_sha") != consent[0]:
        return retained("RENOVATE_CONSENT_STALE", consent[1], code=consent[1].upper())
    if consent is None and renovate and consent_missing(inspected):
        return retained("RENOVATE_CONSENT_MISSING", "renovate_consent_missing")
    if blocking == "PR_REVIEW_CHANGES_REQUESTED":
        return retained(blocking, "changes_requested")
    if blocking == "PR_NOT_MERGEABLE":  # before CI: a conflict can hide a green run
        return retained(blocking, "conflict")
    if refresh_eligible(inspected, red_renovate=red_renovate):
        return None
    if refresh_eligible(inspected, red_renovate=True):  # it failed on an older base: no wait repairs that
        return retained(str(blocking), "ci_failed")
    failed = inspected.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS
    if inspected.get("ci_state") != "pending" and (failed or (
            inspected.get("ci_state") != "red" and blocking not in {"CI_API_UNAVAILABLE", "CI_HEAD_STALE"})):
        return None
    limit = CI_START_WAIT_SECONDS if not active["started"] and blocking in _NOT_STARTED else CI_WAIT_SECONDS
    if now() - stall_since(active) >= limit:
        return retained("CI_STALLED", "ci_stalled")
    return retained(str(blocking or "PR_CI_NOT_GREEN"), None)


def _settling(active: dict[str, Any], inspected: Mapping[str, Any], now: Callable[[], float]) -> bool:
    """Whether a reported conflict is still new. Another head or base starts the time again."""
    key = [str(inspected.get("head_sha") or ""), str(inspected.get("base_sha") or "")]
    seen, current = active.get("unmergeable"), now()
    if seen is None or seen[:2] != key:
        active["unmergeable"] = [*key, current]
        return True
    return current - seen[2] < MERGEABLE_SETTLE_SECONDS


def _update(active: dict[str, Any], inspected: Mapping[str, Any], now: Callable[[], float]) -> None:
    """Bring the active record up to date. A new head or run starts the CI wait again."""
    head, run = str(inspected.get("head_sha") or ""), observed_run(inspected, active["run"])
    if active["head"] != head or active["run"] != run:
        active.update(wait_since=now(), started=False)
    if inspected.get("mergeable") is not False:
        active.pop("unmergeable", None)
    active.update(head=head, base=str(inspected.get("base_sha") or ""), run=run,
                  started=active.get("started", False) or ci_started(inspected))
    note_progress(active, inspected, now)


def _give_slots_back(turn: RepositoryTurn, row: dict[str, Any]) -> None:
    """A park in the pass of the election returns the slots that it took."""
    if turn.election is not None and turn.election.agent_slot:
        row["agent_streak"] -= 1
    if turn.election is not None and turn.election.normal_slot:
        row["normal_streak"] -= 1


def _release(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], record: dict[str, Any],
             inspected: Mapping[str, Any] | None = None) -> None:
    """Park the active pull request with ``record``."""
    pr = row["active"]["pr"]
    clear_candidate(turn, pr, inspected)  # first: an error of the state leaves the row unchanged
    row["parked"][str(pr)] = record
    row["active"] = None
    numbers.remove(pr)
    _give_slots_back(turn, row)


def _unread(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], inspected: Mapping[str, Any],
            save: Callable[[], None]) -> bool:
    """Record a failed read. After the CI wait it parks, but never for a stop code."""
    active, code = row["active"], str(inspected.get("code") or "INSPECT_FAILED")
    stalled = (turn.now() - active["wait_since"] >= CI_WAIT_SECONDS
               and code not in turn.rules.stop_codes)
    stop = turn.record({"pr": active["pr"], "outcome": "retained",
                        "reason": "INSPECT_STALLED" if stalled else code})
    if stalled:
        _release(turn, row, numbers, {
            "reason": "evidence_unavailable", "head": active["head"], "base": active["base"],
            "run": active["run"], "review": [None, None], "since": turn.now()})
        save()
    return stop


def _park(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
          inspected: Mapping[str, Any], reason: str, park: str, *, open_prs: Collection[int],
          save: Callable[[], None]) -> bool:
    """Park the active pull request after a result with ``reason``. True for an integrity stop."""
    active = row["active"]
    pr = active["pr"]
    if park == "ci_failed" and pr in facts.renovate:
        park = "renovate_ci_failed"
    if park == "changes_requested":
        # The park needs the review of now, or an unchanged rejection reads as a new one.
        observed = turn.inspect(pr)
        if observed.get("ok"):
            inspected = observed
        elif turn.record({"pr": pr, "outcome": "retained",
                          "reason": str(observed.get("code") or "INSPECT_FAILED")}):
            return True
        if pr in facts.renovate:
            park = "renovate_changes_requested"
    record = park_record(inspected, park, turn.now, code=reason if reason == "PR_NOT_MERGEABLE" else None)
    if park != "already_in_base":  # that park keeps the run of the read, also when it shows none
        record |= {key: active[key] for key in ("head", "base", "run")}
    if reason == "PR_RENOVATE_HOLD" and park in CONSENT_REASONS:  # its label withdraws the consent
        observe_hold(turn, row, pr, record, inspected)
        save()
        flush_candidate_clears(turn, row, open_prs=open_prs, save=save)
        numbers.remove(pr)
        return False
    _release(turn, row, numbers, record, inspected)
    save()
    return False


def active_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
               open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Read the active pull request and stop, park or keep it. True for an integrity stop.

    Beside a batch, or when the listing cannot show which are staging, it does nothing.
    """
    active = row["active"]
    if active is None or row.get("batch") is not None or facts.staging is None:
        return False
    pr = active["pr"]
    if turn.election is not None:
        inspected = turn.election.inspected  # the record is from this read
    else:
        inspected = turn.inspect(pr)
        if not inspected.get("ok"):
            return _unread(turn, row, numbers, inspected, save)
        if (state := inspected.get("pr_state")) in {"draft", "closed", "merged"}:
            if state == "draft":
                clear_candidate(turn, pr, inspected)
            row["active"] = None
            numbers.remove(pr)
            turn.queued.remove(pr)
            save()
            return False
        _update(active, inspected, turn.now)
        save()
    if inspected.get("adds_nothing") is True:
        found = {"pr": pr, "outcome": "retained", "reason": "PR_ALREADY_IN_BASE"}, "already_in_base"
    elif review_missing(inspected):
        exhausted = exhausted_review(turn, pr, inspected)
        found = exhausted and (exhausted, "review_execution_failed")
    else:
        found = verdict(active, inspected, turn.now, consent=row.get("consented", {}).get(str(pr)),
                        renovate=pr in facts.renovate,
                        # One refresh for each red head, and only for a branch of Renovate.
                        red_renovate=(pr in facts.renovate_branches
                                      and active.get("refreshed_head") != inspected.get("head_sha")))
    if found is None:
        return False
    result, park = found
    if park == "conflict" and _settling(active, inspected, turn.now):
        park = None
    if turn.record(result):
        save()
        return True
    if park is None:
        stuck(active, result, True)  # a wait has its own limit, so it ends the count
        return False
    return _park(turn, row, facts, numbers, inspected, result["reason"], park, open_prs=open_prs, save=save)
