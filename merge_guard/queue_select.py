"""The step that elects the next active pull request of one repository.

It reads the queued pull requests in their order, parks what cannot land, and takes the one
that is most ready. An election permits no merge: it only gives a pull request the turn.
``docs/queue-election.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

from .queue_evidence import approved, failed_head
from .queue_holds import forget_consent, queue_candidate_clear
from .queue_order import (
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_NORMAL,
    ListingFacts,
    effective_priorities,
    record_ticket_turn,
    slot_order,
)
from .queue_parks import (
    HOLD_PARK_REASONS,
    classify_review_attempt,
    comment_rereview_due,
    inspection_hold,
    park_record,
    parked_changed,
    run_identity,
)
from .queue_prepare import flush_candidate_clears
from .queue_state import CONSENT_REASONS
from .queue_turn import Election, RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)
#: How many pull requests without a park one election reads. A parked one and a failed read do not count.
SELECTION_INSPECTIONS = 10
#: How many of those can be from Renovate while others wait in the same priority.
SELECTION_RENOVATE_CAP = 5
#: The hard limit on the reads of ones without a park, also of failed reads.
SELECTION_READS = 20

#: The readiness, the Renovate slot and the position. The lowest rank wins.
_Ranked = tuple[tuple[int, bool, int], int, dict[str, Any]]


def ci_started(inspected: Mapping[str, Any]) -> bool:
    return (inspected.get("blocking_reason") == "CI_RUN_IN_PROGRESS"
            or inspected.get("ci_run_conclusion") is not None)


def readiness(inspected: Mapping[str, Any]) -> int:
    """0: approved with green CI. 1: approved, or a refresh comes before the review. 2: the rest."""
    if not approved(inspected):
        return 1 if inspected.get("refresh_first") is True else 2
    return 0 if inspected.get("ci_state") == "green" else 1


def exhausted_review(turn: RepositoryTurn, pr: int, inspected: Mapping[str, Any]) -> dict[str, Any] | None:
    """The result for an operator-only review failure or stop code that ends waiting, else None.

    A failed read that is not a stop code proves nothing, so it is only logged.
    """
    classified = classify_review_attempt(
        turn.review_attempt(pr, inspected), stop_codes=turn.rules.stop_codes
    )
    if classified.kind == "unreadable":
        LOGGER.warning("automerge: %s#%s review attempt not read: %s", turn.name, pr, classified.warning_code)
        return None
    if classified.kind != "failed":
        return None
    return {"pr": pr, "outcome": "retained", "reason": classified.reason, **classified.evidence}


def _park_change_request(turn: RepositoryTurn, row: dict[str, Any], pr: int, inspected: dict[str, Any],
                         numbers: list[int], renovate: bool) -> bool:
    """Keep a pull request with a requested change out of the election. True for an integrity stop."""
    result = {"pr": pr, "outcome": "retained", "reason": "PR_REVIEW_CHANGES_REQUESTED"}
    # The bot that wrote it never answers a review, so the operator owns that park.
    park = "renovate_changes_requested" if renovate else "changes_requested"
    if comment_rereview_due(inspected) and not renovate:
        exhausted = exhausted_review(turn, pr, inspected)
        if exhausted is None:
            return False  # it waits, with no new park, for the review that its comments asked for
        result, park = {**exhausted, "comment_rereview": True}, "review_execution_failed"
    if turn.record(result):
        return True
    row["parked"][str(pr)] = park_record(inspected, park, turn.now)
    if (active := row["active"]) is not None and active["pr"] == pr:
        row["active"] = None
    queue_candidate_clear(turn, row, pr, inspected)
    numbers.remove(pr)
    return False


def _rank(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
          ranked: list[_Ranked]) -> bool:
    """Fill ``ranked`` with what can be elected. True for an integrity stop.

    All of them have the same priority: the scan ends before a lower one.
    """
    parks, rules = row["parked"], facts.rules
    allowed = [pr for pr in numbers if pr in facts.recovery] if turn.recovery_only else numbers
    order = slot_order(allowed, facts.renovate, row, facts.priorities, rules)
    effective = effective_priorities(row, facts.priorities, order, rules)
    slot_due = (row.get("agent_streak", 0) >= rules.renovate_slot_every
                and any(pr in facts.renovate and str(pr) not in parks for pr in order))
    # A draft of the listing costs no read. The active one is read: its turn and mark must end.
    unread = {pr for pr in facts.drafts if str(pr) not in parks and (row["active"] or {}).get("pr") != pr}
    group, scanned, renovate_scanned, reads = None, 0, 0, 0
    for position, pr in enumerate(order):
        renovate, parked = pr in facts.renovate, parks.get(str(pr))
        if effective[pr] != group:
            if ranked:
                break
            group, renovate_scanned = effective[pr], 0
        if parked is None:
            if pr in unread:
                numbers.remove(pr)
                turn.queued.remove(pr)
                continue
            if renovate and renovate_scanned >= SELECTION_RENOVATE_CAP and any(
                    later not in facts.renovate and later not in unread and str(later) not in parks
                    and effective[later] == group for later in order[position + 1:]):
                continue
            if scanned >= SELECTION_INSPECTIONS or reads >= SELECTION_READS:
                LOGGER.info("automerge: %s selection ranked %d PRs; %d later PRs wait",
                            turn.name, scanned, len(order) - position)
                break
            scanned += 1
            renovate_scanned += renovate
            reads += 1
        elif parked["reason"] in HOLD_PARK_REASONS:
            continue  # only the prepare step ends it
        inspected = turn.inspect(pr)
        if not inspected.get("ok"):
            if parked is None:  # it cannot win, so it must not hold back the ones behind it
                scanned -= 1
                renovate_scanned -= renovate
            if turn.record({"pr": pr, "outcome": "retained",
                            "reason": str(inspected.get("code") or "INSPECT_FAILED")}):
                return True
            numbers.remove(pr)
            continue
        blocking = inspected.get("blocking_reason")
        if isinstance(blocking, str) and blocking in turn.rules.stop_codes:
            turn.record({"pr": pr, "outcome": "retained", "reason": blocking})
            return True
        if isinstance(inspected.get("renovate_hold"), (list, dict)):
            if turn.record(failure_record(pr, TypeError("damaged hold"))):
                return True
            numbers.remove(pr)
            continue
        # Before the state: a change to a draft and back must not end a park.
        if parked is not None and not parked_changed(parked, inspected):
            continue
        if (state := inspected.get("pr_state")) in {"draft", "closed", "merged"}:
            parks.pop(str(pr), None)
            if state == "merged":
                turn.base_head = None
            if (active := row["active"]) is not None and active["pr"] == pr:
                row["active"] = None
                queue_candidate_clear(turn, row, pr, inspected)
            numbers.remove(pr)
            turn.queued.remove(pr)
            continue
        if (held := inspection_hold(pr, inspected)) is not None:
            result, reason = held
            if parked is not None and parked["reason"] == "changes_requested":
                continue  # the answer to the review is still due when the hold ends
            parks[str(pr)] = park_record(inspected, reason, turn.now, review=[None, None])
            if reason in CONSENT_REASONS:
                forget_consent(row, str(pr))
            if (active := row["active"]) is not None and active["pr"] == pr:
                row["active"] = None
            queue_candidate_clear(turn, row, pr, inspected)
            if turn.record(result):
                return True
            continue
        if inspected.get("blocking_reason") == "PR_REVIEW_CHANGES_REQUESTED":
            if _park_change_request(turn, row, pr, inspected, numbers, renovate):
                return True
            continue
        parks.pop(str(pr), None)
        rank = (readiness(inspected), slot_due and not renovate, position)
        ranked.append((rank, pr, inspected))
        if rank[:2] == (0, False):
            break  # nothing later can be before it
    return False


def _best_unparked(
    ranked: list[_Ranked],
    row: Mapping[str, Any],
    kept_pr: int | None = None,
    priorities: Mapping[int, int] | None = None,
) -> _Ranked | None:
    """Best ranked candidate not parked since it was inspected; a kept one wins over non-high."""
    best = min((item for item in ranked if str(item[1]) not in row["parked"]),
               key=lambda item: item[0], default=None)
    if (best is not None and kept_pr is not None and best[1] != kept_pr
            and str(kept_pr) not in row["parked"]
            and (priorities or {}).get(best[1], PRIORITY_NORMAL) != PRIORITY_HIGH):
        return next((item for item in ranked if item[1] == kept_pr), best)
    return best


def _election_facts(turn: RepositoryTurn, row: Mapping[str, Any], facts: ListingFacts,
                    numbers: list[int]) -> ListingFacts | None:
    """``facts`` with raised priorities, or None when a red base leaves no recovery waiting."""
    if not turn.recovery_only:
        return replace(facts, priorities=facts.priorities | turn.priorities)
    waiting = [pr for pr in numbers if pr in facts.recovery and pr not in facts.drafts
               and pr not in facts.holds and str(pr) not in row["parked"]]
    if not waiting:
        return None
    return replace(facts, priorities={**facts.priorities, **dict.fromkeys(waiting, PRIORITY_HIGH)})


def elect_active(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int],
                 pr: int, inspected: dict[str, Any], *, ticket_facts: ListingFacts | None = None) -> None:
    """Make ``pr`` the active pull request and count the slots that it takes."""
    turn.summary.setdefault("elected", []).append({"pr": pr, "tier": readiness(inspected)})
    row["active"] = {"pr": pr, "head": str(inspected.get("head_sha") or ""),
                     "base": str(inspected.get("base_sha") or ""), "run": run_identity(inspected),
                     "wait_since": turn.now(), "started": ci_started(inspected)}
    agent_slot = pr not in facts.renovate
    if agent_slot:
        row["agent_streak"] = row.get("agent_streak", 0) + 1
    elif not failed_head(inspected):  # with a failed run it merges nothing, so the slot stays due
        row["agent_streak"] = 0
    priority = facts.priorities[pr]
    normal_slot = priority == PRIORITY_NORMAL and any(
        facts.priorities[n] == PRIORITY_LOW and n not in facts.holds and str(n) not in row["parked"]
        for n in numbers)
    if normal_slot:
        row["normal_streak"] = row.get("normal_streak", 0) + 1
    elif priority == PRIORITY_LOW:
        row["normal_streak"] = 0
    source = ticket_facts or facts
    allowed = [n for n in numbers if n in source.recovery] if turn.recovery_only else numbers
    before_ticket = record_ticket_turn(row, source, allowed, [pr])
    turn.election = Election(inspected, agent_slot, normal_slot, before_ticket)


def select_candidate(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
                     open_prs: Collection[int], save: Callable[[], None],
                     kept_pr: int | None = None) -> tuple[int | None, dict[str, Any] | None, bool]:
    """Scan ``numbers`` for the best unparked winner: ``(pr, inspected, stop)``.

    With ``kept_pr`` set, the scan runs even while ``row["active"]`` is set, clears ``row["active"]``
    and queues the mark clear if the kept pull request is draft, closed, merged, held or has a
    requested change, and lets the kept one win over a non-high winner when it is ranked.
    """
    if (turn.ended or row["active"] is not None and kept_pr is None
            or row.get("batch") is not None or facts.staging is None):
        return None, None, False
    election_facts = _election_facts(turn, row, facts, numbers)
    if election_facts is None:
        turn.ended = True
        return None, None, False
    ranked: list[_Ranked] = []
    if _rank(turn, row, election_facts, numbers, ranked):
        return None, None, True
    flush_candidate_clears(turn, row, open_prs=open_prs, save=save)
    best = _best_unparked(ranked, row, kept_pr, election_facts.priorities)
    if best is None:
        return None, None, False
    return best[1], best[2], False


def elect_row(turn: RepositoryTurn, row: dict[str, Any], facts: ListingFacts, numbers: list[int], *,
              open_prs: Collection[int], save: Callable[[], None]) -> bool:
    """Give the free turn of ``row`` to one of ``numbers``. True for an integrity stop.

    It elects nothing beside a batch, after the turn ended, or when the listing cannot show
    which are staging. ``turn.recovery_only`` limits it to the recovery pull requests, and ends
    the turn when none waits.
    """
    if turn.ended or row["active"] is not None or row.get("batch") is not None or facts.staging is None:
        return False
    election_facts = _election_facts(turn, row, facts, numbers)
    if election_facts is None:
        turn.ended = True
        return False
    pr, inspected, stop = select_candidate(turn, row, facts, numbers, open_prs=open_prs, save=save)
    if stop:
        return True
    if pr is not None and inspected is not None:
        elect_active(turn, row, election_facts, numbers, pr, inspected, ticket_facts=facts)
    save()
    return False
