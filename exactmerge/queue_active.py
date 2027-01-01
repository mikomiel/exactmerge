"""The step that follows the active pull request: refresh, mark, merge, wait or park.

This is the last check before a refresh or a mark. ``queue_land`` reads again before a merge.
The step can ask for a rerun of lost CI.
``docs/queue-active.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from functools import partial
from typing import Any

from .queue_coalesce import before_mark, needs_full_run
from .queue_evidence import (
    TERMINAL_FAILURE_CONCLUSIONS,
    EvidenceAdmission,
    EvidenceRules,
    admit_evidence,
    approved,
)
from .queue_holds import forget_consent, observe_hold
from .queue_land import (
    CANDIDATE_MARKED,
    STAGED,
    Attempt,
    Stage,
    land,
    mark_refreshed,
    refuse_damaged_hold,
    set_mark,
)
from .queue_order import (
    PRIORITY_HIGH,
    PRIORITY_NORMAL,
    RENOVATE_HOLD_LABELS,
    ListingFacts,
    restore_ticket_streak,
)
from .queue_parks import (
    _OMIT,
    CLAIM_ERROR_CODES,
    inspection_hold,
    observed_run,
    park_reason,
    park_record,
    review_identity,
    stuck,
)
from .queue_prepare import clear_candidate, flush_candidate_clears
from .queue_rerun import rerun_lost
from .queue_select import ci_started, exhausted_review
from .queue_state import CONSENT_REASONS, SHA, note_progress, stall_since
from .queue_turn import RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)

#: How long the queue waits for a CI verdict, for an answer about conflicts, or for an active
#: pull request that it cannot read or judge.
CI_WAIT_SECONDS = 3600
#: The shorter wait while no run started.
CI_START_WAIT_SECONDS = 1200
#: How long the head of an active pull request can be without any run.
CI_MISSING_SECONDS = 600
#: A forge can report a conflict for a short time while it checks again after a merge.
MERGEABLE_SETTLE_SECONDS = 60
_NOT_STARTED = frozenset({"CI_RUN_MISSING", "CI_RUN_QUEUED"})
#: The write that is next for one that nothing stops.
REFRESH, MARK, MERGE = "refresh", "mark", "merge"

#: A result record, the reason to park or None to wait, and whether that wait has its own limit.
_Verdict = tuple[dict[str, Any], str | None, bool]


def consent_missing(inspected: Mapping[str, Any]) -> bool:
    """Whether a Renovate pull request with no recorded consent still needs one.

    A hold label in the history needs one, also when it is gone. A history that is absent
    or damaged can hide such a label.
    """
    history = inspected.get("label_history")
    return (not isinstance(history, list) or not all(isinstance(name, str) for name in history)
            or not RENOVATE_HOLD_LABELS.keys().isdisjoint(history))


def _admit_ignoring_damaged_hold(
    inspected: Mapping[str, Any], rules: EvidenceRules | None = None,
) -> EvidenceAdmission:
    """Evaluate CI admission fields that ignore holds without crashing on a damaged ``renovate_hold``."""
    if isinstance(inspected.get("renovate_hold"), (list, dict)):
        inspected = {**inspected, "renovate_hold": None}
    return admit_evidence(inspected, rules)


def review_missing(
    inspected: Mapping[str, Any], rules: EvidenceRules | None = None,
    *, stop_codes: Collection[str] = (),
) -> bool:
    """Whether the pull request is ready for a review and has no approval on this base."""
    adm = _admit_ignoring_damaged_hold(inspected, rules)
    blocking = inspected.get("blocking_reason")
    mark_exempt = (approved(inspected) and adm.mark_due
                   and not (isinstance(blocking, str) and blocking in stop_codes))
    return ((adm.ci_accepted and not adm.refresh or adm.review_before_refresh)
            and not mark_exempt
            and blocking not in {"PR_REVIEW_CHANGES_REQUESTED", "PR_NOT_MERGEABLE"}
            and inspected.get("claim_error") not in CLAIM_ERROR_CODES
            and inspected.get("review_state") != "approved")


def _still_active(inspected: Mapping[str, Any], result: Mapping[str, Any], *, limited: bool, refused: bool) -> str:
    """Why the pull request is still active after ``result``."""
    if limited:
        return "waiting_ci"
    if result["outcome"] == "refreshed":
        return "refreshing"
    if refused:
        return "merging"
    return "waiting_review" if _admit_ignoring_damaged_hold(inspected).ci_accepted and inspected.get("review_state") != "approved" else "-"


def _base_moved(inspected: Mapping[str, Any]) -> bool:
    recorded = inspected.get("recorded_base_sha")
    return isinstance(recorded, str) and recorded != inspected.get("base_sha")


def verdict(active: Mapping[str, Any], inspected: Mapping[str, Any], now: Callable[[], float], *,
            consent: list[str] | None, renovate: bool, red_renovate: bool,
            missing_since: float | None, refreshed: bool = False) -> _Verdict | None:
    """What stops the active pull request, or None when it can go on. The first rule wins.

    With ``red_renovate`` a refresh can still repair a failed run on an older base.
    ``refreshed`` says that this turn has no refresh left.
    """
    pr, blocking = active["pr"], inspected.get("blocking_reason")

    def retained(reason: str, park: str | None, **more: str) -> _Verdict:
        return {"pr": pr, "outcome": "retained", "reason": reason, **more}, park, park is None

    if (held := inspection_hold(pr, inspected)) is not None:
        return *held, False
    if consent is not None and inspected.get("head_sha") != consent[0]:
        return retained("RENOVATE_CONSENT_STALE", consent[1], code=consent[1].upper())
    if consent is None and renovate and consent_missing(inspected):
        return retained("RENOVATE_CONSENT_MISSING", "renovate_consent_missing")
    if blocking == "PR_REVIEW_CHANGES_REQUESTED":
        return retained(blocking, "changes_requested")
    if blocking == "PR_NOT_MERGEABLE":  # before CI: a conflict can hide a green run
        return retained(blocking, "conflict")
    adm = _admit_ignoring_damaged_hold(inspected)
    if adm.refresh_red_renovate if red_renovate else adm.refresh:
        return None
    if adm.refresh_red_renovate:  # it failed on an older base: no wait repairs that
        return retained(str(blocking), "ci_failed")
    failed = inspected.get("ci_run_conclusion") in TERMINAL_FAILURE_CONCLUSIONS
    if inspected.get("ci_state") != "pending" and (failed or (
            inspected.get("ci_state") != "red" and blocking not in {"CI_API_UNAVAILABLE", "CI_HEAD_STALE"})):
        return None
    # ``_repaired`` can refresh in place of this park. With no refresh left, that waits for the next turn.
    later = refreshed and _base_moved(inspected) and active.get("refreshed") != active["head"]
    if missing_since is not None and now() - missing_since >= CI_MISSING_SECONDS and not later:
        if isinstance(seen := inspected.get("ci_head_sha"), str) and seen != inspected.get("head_sha"):
            return retained("PULL_REF_STALE", "pull_ref_stale")
        return retained("CI_RUN_MISSING_STALLED", "ci_run_missing")
    limit = CI_START_WAIT_SECONDS if not active["started"] and blocking in _NOT_STARTED else CI_WAIT_SECONDS
    if now() - stall_since(active) >= limit:
        return retained("CI_STALLED", "ci_stalled")
    return retained(str(blocking or "PR_CI_NOT_GREEN"), None)


def before_write(active: Mapping[str, Any], inspected: Mapping[str, Any], rules: EvidenceRules, *,
                 red_renovate: bool) -> dict[str, Any] | str:
    """The result for one that ``verdict`` lets go on, or the write that is next.

    Do not call it for one that only waits for a review.
    """
    blocking = inspected.get("blocking_reason")
    mergeable, claim = inspected.get("mergeable", True), inspected.get("claim_error")
    refuse_damaged_hold(inspected)
    adm = admit_evidence(inspected, rules)
    if (adm.refresh_red_renovate if red_renovate else adm.refresh) and not adm.review_before_refresh:
        return REFRESH
    if adm.mark_due:
        return MARK
    result = {"pr": active["pr"], "outcome": "retained", "reason": "REVIEW_BUDGET_EXHAUSTED"}  # the queue starts no review
    if (inspected.get("ci_state") != "green" and not adm.review_before_refresh
            and (blocking != "CI_PROFILE_INSUFFICIENT" or adm.failed_run)):
        result["reason"] = str(blocking or "PR_CI_NOT_GREEN")
    elif mergeable is False or mergeable is None:
        result["reason"] = "PR_MERGEABILITY_UNKNOWN" if mergeable is None else "PR_NOT_MERGEABLE"
    elif inspected.get("review_state") == "approved":
        return MERGE  # or a mark, as the read right before it says
    elif claim in CLAIM_ERROR_CODES:
        result.update(reason="PR_CLAIM_UNAVAILABLE", claim_error=claim)
    return result


def _refresh(turn: RepositoryTurn, row: dict[str, Any], inspected: Mapping[str, Any], *,
             renovate: bool, save: Callable[[], None]) -> dict[str, Any]:
    """Refresh the active pull request from the head and base of ``inspected``, once for each turn.

    The consent moves only to a head that the gate gives: that head adds the base and nothing else.
    """
    active = row["active"]
    pr = active["pr"]
    if turn.refreshed:
        return {"pr": pr, "outcome": "retained", "reason": str(inspected.get("blocking_reason"))}
    turn.refreshed = True  # also for an error: it does not prove that nothing was written
    answer = turn.gate.refresh(turn.name, pr, inspected.get("head_sha"), inspected.get("base_sha"))
    if answer.get("ok") is not True:
        return {"pr": pr, "outcome": "retained", "reason": str(answer["code"])}
    result = {"pr": pr, "outcome": "refreshed"}
    if answer.get("head_sha"):
        result["head_sha"] = head = str(answer["head_sha"])
        if SHA.fullmatch(head):
            changed = False
            if (consent := row.get("consented", {}).get(str(pr))) is not None:
                consent[0] = head
                changed = True
            if renovate:
                active["refreshed_head"] = head  # when this head fails too, it parks
                changed = True
            if changed:
                save()
    return result


def _repaired(turn: RepositoryTurn, row: dict[str, Any], inspected: Mapping[str, Any], found: _Verdict, *,
              renovate: bool, save: Callable[[], None]) -> _Verdict:
    """The verdict after a refresh in place of a park for an outdated claim or a missing run.

    Each head gets one. ``refreshed`` is saved before the call, so an unknown outcome gives no second one.
    """
    (result, park, limited), active = found, row["active"]
    repairs = (result.get("claim_error") == "PR_CLAIM_OUTDATED_HEAD" if park == "claim_unavailable"
               else park in {"ci_run_missing", "pull_ref_stale"} and _base_moved(inspected))
    if not repairs or active.get("refreshed") == active["head"] or result["reason"] in turn.rules.stop_codes:
        return found
    if turn.refreshed:
        return result, None, limited  # the next turn does it
    active["refreshed"] = active["head"]
    save()
    try:
        repair = _refresh(turn, row, inspected, renovate=renovate, save=save)
    except Exception as exc:  # noqa: BLE001 - the head of the next read decides
        repair = failure_record(active["pr"], exc)
    if repair["outcome"] == "refreshed" or repair["reason"] in turn.rules.stop_codes:
        return repair, None, False
    return {**result, "refresh_refused": repair["reason"]}, park, limited


def _attempt(turn: RepositoryTurn, row: dict[str, Any], inspected: Mapping[str, Any], stage: Stage, *,
             renovate: bool, red_renovate: bool, save: Callable[[], None]) -> Attempt:
    """Do the one write that is next, if any. Only a refresh of a green head can have a mark after it.

    ``stage`` comes before each mark, but not before that of the first read when the same turn looked for a batch.
    """
    pr = row["active"]["pr"]
    step = before_write(row["active"], inspected, turn.rules.evidence, red_renovate=red_renovate)
    if step == MARK:
        return STAGED if not turn.batch_checked and stage(inspected) else set_mark(turn, pr, inspected)
    if step == MERGE:
        return land(turn, row, stage)
    if step != REFRESH:
        return step, False, False
    result = _refresh(turn, row, inspected, renovate=renovate, save=save)
    marked = (result["outcome"] == "refreshed" and admit_evidence(inspected).refresh
              and mark_refreshed(turn, pr, result, stage))
    return result, marked, False


def _judged(turn: RepositoryTurn, row: dict[str, Any], inspected: Mapping[str, Any],
            result: dict[str, Any], *, red_renovate: bool, save: Callable[[], None]) -> _Verdict:
    """The verdict for a result of ``_attempt``. Lost CI runs again in place of its park."""
    active, park = row["active"], park_reason(result, inspected)
    consent = row.get("consented", {}).get(str(active["pr"]))
    if result.get("reason") == "RENOVATE_CONSENT_STALE" and consent is not None:
        park, result["code"] = consent[1], consent[1].upper()
    if result.get("reason") in turn.rules.stop_codes:
        return result, park, False  # it ends the turn, so nothing is asked for
    if park == "ci_failed":
        adm = _admit_ignoring_damaged_hold(inspected)
        if adm.refresh_red_renovate if red_renovate else adm.refresh:
            return result, None, False  # its refresh did not happen: the next turn tries again
    if park == "ci_failed" and (rerun := rerun_lost(turn, active["pr"])) is not None:
        if rerun["reason"] not in turn.rules.stop_codes:  # a stop code is no started rerun: the wait stands
            active.update(wait_since=turn.now(), started=False)
            save()  # at once, as for a new mark
        return rerun, None, True
    # A new mark starts a run that the forge does not show at once, and a park would clear the mark.
    # The step that sets the mark must start this wait again.
    if (park == "evidence_unavailable" and inspected.get("merge_candidate") is True
            and turn.now() - active["wait_since"] < CI_START_WAIT_SECONDS):
        return result, None, True
    return result, park, result.get("reason") == CANDIDATE_MARKED  # the wait for the run of the mark


def _missing_since(active: dict[str, Any], inspected: Mapping[str, Any], now: Callable[[], float]) -> float | None:
    """When this head was first read without a run, or None. A run or another head starts it again."""
    if inspected.get("blocking_reason") != "CI_RUN_MISSING" or active["started"]:
        active.pop("ci_missing", None)
        return None
    if active.get("ci_missing", [None])[0] != active["head"]:
        active["ci_missing"] = [active["head"], now()]
    return active["ci_missing"][1]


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
    if turn.election is None:
        return
    if turn.election.agent_slot:
        row["agent_streak"] -= 1
    if turn.election.normal_slot:
        row["normal_streak"] -= 1
    restore_ticket_streak(row, turn.election.ticket_streak)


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
        _release(turn, row, numbers, park_record(
            {}, "evidence_unavailable", turn.now, head=active["head"], base=active["base"],
            run=active["run"], review=[None, None], claim_sha=_OMIT))
        save()
    return stop


def _park(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
          inspected: Mapping[str, Any], result: Mapping[str, Any], park: str, *, open_prs: Collection[int],
          save: Callable[[], None]) -> bool:
    """Park the active pull request after ``result``. True for an integrity stop."""
    active, reason = row["active"], result["reason"]
    pr, nothing_to_land = active["pr"], inspected.get("adds_nothing") is True
    if park == "ci_failed" and pr in facts.renovate:
        park = "renovate_ci_failed"
    if park == "changes_requested":
        # The park needs the review of now, or an unchanged rejection reads as a new one.
        observed = turn.inspect(pr)
        if observed.get("ok"):
            if (review_identity(observed)[1] == "none"
                    and observed.get("blocking_reason") != "PR_REVIEW_CHANGES_REQUESTED"):
                clear_candidate(turn, pr, observed)
                row["active"] = None
                _give_slots_back(turn, row)
                save()
                return False
            inspected = observed
        elif turn.record({"pr": pr, "outcome": "retained",
                          "reason": str(observed.get("code") or "INSPECT_FAILED")}):
            return True
        if pr in facts.renovate:
            park = "renovate_changes_requested"
    code = result["code"] if park == "stuck" else reason if reason == "PR_NOT_MERGEABLE" else None
    keep = {} if nothing_to_land else {key: active[key] for key in ("head", "base", "run")}
    record = park_record(inspected, park, turn.now, code=code, **keep)
    if reason == "PR_RENOVATE_HOLD" and park in CONSENT_REASONS:  # its label withdraws the consent
        observe_hold(turn, row, pr, record, inspected)
        _give_slots_back(turn, row)  # the second read can find the hold in the pass of the election
        save()
        flush_candidate_clears(turn, row, open_prs=open_prs, save=save)
        numbers.remove(pr)
        return False
    _release(turn, row, numbers, record, inspected)
    save()
    return False


def _ready_to_merge_now(inspected: Mapping[str, Any], rules: EvidenceRules) -> bool:
    """Whether the active pull request can merge on this pass with no further wait."""
    if isinstance(inspected.get("renovate_hold"), (list, dict)):
        return False
    return admit_evidence(inspected, rules).mergeable_now


def _has_preempting_high(
    numbers: Collection[int],
    active_pr: int,
    priorities: Mapping[int, int],
    row: Mapping[str, Any],
    holds: Mapping[int, str],
    drafts: Collection[int] = (),
) -> bool:
    """Whether an unheld, unparked, non-draft high-priority pull request waits behind a lower-priority active one."""
    if priorities.get(active_pr, PRIORITY_NORMAL) <= PRIORITY_HIGH:
        return False
    return any(
        candidate != active_pr
        and priorities.get(candidate, PRIORITY_NORMAL) == PRIORITY_HIGH
        and candidate not in holds
        and candidate not in drafts
        and str(candidate) not in row["parked"]
        for candidate in numbers
    )


def active_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
               open_prs: Collection[int], save: Callable[[], None],
               selected: Mapping[str, Any] | None = None, preempt: bool = False) -> bool:
    """Read the active pull request and stop, park, refresh, mark, merge or keep it. True for an integrity stop.

    Before a mark it tries a batch. When one opens, the turn ends.

    Beside a batch, after the turn ended, or when the listing cannot show which are staging,
    it does nothing. With ``turn.recovery_only`` a pull request that is no recovery loses the turn.
    With ``preempt`` true on a fresh read (neither ``turn.election`` nor ``selected``) while
    ``turn.recovery_only`` is false, a waiting lower-priority active pull request sets
    ``turn.preempted`` when an unheld, unparked, non-draft high-priority one waits.
    """
    active = row["active"]
    if turn.ended or active is None or row.get("batch") is not None or facts.staging is None:
        return False
    pr = active["pr"]
    if turn.recovery_only and pr not in facts.recovery:  # it keeps its place in the queue
        clear_candidate(turn, pr)
        row["active"] = None
        save()
        return False
    if turn.election is not None:
        inspected = turn.active_read = turn.election.inspected  # the record is from this read
    else:
        fresh = selected is None
        inspected = turn.active_read = turn.inspect(pr) if fresh else selected
        if not inspected.get("ok"):
            return _unread(turn, row, numbers, inspected, save)
        if (state := inspected.get("pr_state")) in {"draft", "closed", "merged"}:
            if state == "draft":
                clear_candidate(turn, pr, inspected)
            if state == "merged":
                turn.base_head = None
            row["active"] = None
            numbers.remove(pr)
            turn.queued.remove(pr)
            save()
            return False
        _update(active, inspected, turn.now)
        save()
        blocking = inspected.get("blocking_reason")
        if (preempt and fresh and not turn.recovery_only
                and not isinstance(inspected.get("renovate_hold"), (list, dict))
                and not (isinstance(blocking, str) and blocking in turn.rules.stop_codes)
                and (not _ready_to_merge_now(inspected, turn.rules.evidence)
                     or needs_full_run(turn, row, inspected))
                and inspected.get("adds_nothing") is not True
                and _has_preempting_high(numbers, pr, facts.priorities | turn.priorities, row, facts.holds, facts.drafts)):
            turn.preempted = True
            return False
    failed = refused = False
    blocking = inspected.get("blocking_reason")
    if inspected.get("adds_nothing") is True:
        found = {"pr": pr, "outcome": "retained", "reason": "PR_ALREADY_IN_BASE"}, "already_in_base", False
    elif isinstance(blocking, str) and blocking in turn.rules.stop_codes:
        found = {"pr": pr, "outcome": "retained", "reason": blocking}, None, False
    elif review_missing(inspected, turn.rules.evidence, stop_codes=turn.rules.stop_codes):
        exhausted = exhausted_review(turn, pr, inspected)
        if exhausted is None:
            turn.active_reason = "waiting_review"
            return False  # it only waits for a review: no refresh, mark or merge may follow
        park = None if exhausted.get("reason") in turn.rules.stop_codes else "review_execution_failed"
        found = exhausted, park, False
    else:
        # A red head can be refreshed only when it is a branch of Renovate and no refresh made it.
        renovate = pr in facts.renovate
        red_renovate = (pr in facts.renovate_branches
                        and active.get("refreshed_head") != inspected.get("head_sha"))
        found = verdict(active, inspected, turn.now, consent=row.get("consented", {}).get(str(pr)),
                        renovate=renovate, red_renovate=red_renovate,
                        missing_since=_missing_since(active, inspected, turn.now), refreshed=turn.refreshed)
        if found is None:
            try:
                stage = partial(before_mark, turn, row, facts, numbers, open_prs=open_prs, save=save)
                result, marked, refused = _attempt(turn, row, inspected, stage, renovate=renovate,
                                                   red_renovate=red_renovate, save=save)
            except Exception as exc:  # one damaged answer must not end the pass
                if turn.ended:  # but an open with an unknown outcome must
                    save()  # a refresh before it moved the consent
                    raise
                result, marked, failed = failure_record(pr, exc), False, True
            if turn.ended:  # a batch opened, or the try halted
                save()
                return turn.summary["authority_integrity_failed"]
            if marked:  # its run is not there at once
                active.update(wait_since=turn.now(), started=False)
            if row.get("serial_due") == pr and (marked or result["outcome"] == "merged"):
                del row["serial_due"]
            if marked:  # at once: a crash must not leave a new mark with the old wait
                save()
            found = _judged(turn, row, inspected, result, red_renovate=red_renovate, save=save)
        if found[1] == "pull_ref_stale":
            LOGGER.warning("automerge: %s#%s CI last got the head %s and not %s", turn.name, pr,
                           inspected["ci_head_sha"], inspected.get("head_sha"))
        found = _repaired(turn, row, inspected, found, renovate=renovate, save=save)
    result, park, limited = found
    reason = str(result.get("reason"))  # a refreshed one has none
    if park == "conflict" and reason == "PR_NOT_MERGEABLE" and _settling(active, inspected, turn.now):
        park, limited = None, True
    merge_refused = refused
    refused |= reason.startswith("PR_REFRESH_")
    unknown = reason == "PR_MERGEABILITY_UNKNOWN" and not refused
    failed &= result["outcome"] == "retained"  # a repair can refresh after an error
    if (park is None and (unknown or refused or failed) and reason not in turn.rules.stop_codes
            and turn.now() - active["wait_since"] >= CI_WAIT_SECONDS):
        park = "mergeability_unknown" if unknown else "gate_blocked"
        result["reason"] = "PR_STALLED" if unknown or refused else "CANDIDATE_STALLED"
    if turn.record(result):
        save()
        return True
    if result["outcome"] == "merged":
        row["active"] = None
        turn.base_head = None
        numbers.remove(pr)
        turn.queued.remove(pr)
        forget_consent(row, str(pr))
        save()
        return False
    if park is None and (code := stuck(active, result, limited)) is not None:
        park = "stuck"
        result.update(reason="PR_STUCK", code=code)
    if park is None:
        turn.active_reason = _still_active(inspected, result, limited=limited, refused=merge_refused)
        return False
    return _park(turn, row, facts, numbers, inspected, result, park, open_prs=open_prs, save=save)
