"""What a listing of open pull requests says, and in which order a queue takes them.

A listing is the answer of the ``candidates`` operation. Its labels and branches come
from the forge and can be damaged, so every doubt holds a pull request back or lowers
its priority. The functions are pure and the command selects and writes nothing.
``docs/queue-order.md`` has the rules.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Collection, Container, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from .operations import AnswerUnusable, read_answer
from .queue_state import (
    SHA,
    STAGING_BRANCH_PREFIX,
    QueueStateError,
    QueueStore,
    parked_details,
)

#: A lower rank is served first. No label of this module gives ``PRIORITY_TICKET``.
#: The optional listing key ``raised_priorities`` can raise an eligible pull request to high or ticket.
PRIORITY_HIGH, PRIORITY_TICKET, PRIORITY_NORMAL, PRIORITY_LOW = 0, 1, 2, 3
_RAISED_RANKS = {"high": PRIORITY_HIGH, "ticket": PRIORITY_TICKET}
#: A label that holds a Renovate pull request, and the park reason. The first one wins.
RENOVATE_HOLD_LABELS = {"major": "renovate_major", "premerge": "renovate_premerge"}
RENOVATE_LABELS_UNKNOWN = "renovate_labels_unknown"
AUTHOR_HOLD = "author_hold"
HOLD_LABELS_UNKNOWN = "hold_labels_unknown"


@dataclass(frozen=True)
class QueueRules:
    """The names and limits of one queue.

    ``operator_login`` may raise a priority to high, and mark what repairs a red base branch
    with ``recovery_label``. Without that label nothing is marked.
    """

    operator_login: str
    hold_label: str = "gate/hold"
    high_label: str = "queue/high"
    normal_label: str = "queue/normal"
    low_label: str = "queue/low"
    renovate_label: str = "renovate"
    renovate_branch_prefix: str = "renovate/"
    backpressure_threshold: int = 15
    renovate_slot_every: int = 3
    low_slot_every: int = 5
    ticket_slot_every: int = 3
    recovery_label: str | None = None
    linger_seconds: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.operator_login, str) or not self.operator_login:
            raise ValueError("operator_login must be a text that is not empty")
        if type(self.linger_seconds) is not int or self.linger_seconds < 0:
            raise ValueError("linger_seconds must be a non-negative integer")


@dataclass(frozen=True)
class ListingFacts:
    """One successful listing, parsed."""

    renovate: set[int]
    drafts: set[int]
    renovate_holds: dict[int, str]
    holds: dict[int, str]
    priorities: dict[int, int]
    unverified: list[int]
    untrusted: list[int]
    #: The rules of the listing, for the slots of ``slot_order``.
    rules: QueueRules
    #: The head of the base branch, when the listing has a usable one.
    main_head_sha: str | None = None
    #: The branch of each staging pull request, or None when the branches could not be read.
    staging: Mapping[int, str] | None = None
    #: Those of ``renovate`` whose head branch is from Renovate. The label alone is not enough.
    renovate_branches: Collection[int] = frozenset()
    #: Those that the operator marked with the recovery label.
    recovery: Collection[int] = frozenset()
    #: The head of each pull request that has a usable entry in ``head_shas``.
    heads: Mapping[int, str] = field(default_factory=dict)
    #: Those whose entry in ``raised_priorities`` was not ``"high"`` or ``"ticket"``.
    raised_ignored: list[int] = field(default_factory=list)


def _labels(listed: Mapping[str, Any], number: int) -> set[str]:
    labels = listed.get("labels")
    names = labels.get(str(number)) if isinstance(labels, dict) else None
    return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()


def _renovate_branches(listed: Mapping[str, Any], numbers: list[int], rules: QueueRules) -> set[int]:
    heads = listed.get("head_refs")
    heads = heads if isinstance(heads, dict) else {}
    return {number for number in numbers
            if isinstance(head := heads.get(str(number)), str)
            and head.startswith(rules.renovate_branch_prefix)}


def _unread_labels(listed: Mapping[str, Any], numbers: set[int]) -> set[int]:
    """The pull requests whose labels the listing could not read.

    A listing with no ``labels`` field carries no label data and marks none. Once the
    field is there, anything but a list of names can hide a hold label.
    """
    if "labels" not in listed:
        return set()
    labels = listed["labels"]
    if not isinstance(labels, dict):
        return set(numbers)
    return {number for number in numbers
            if not isinstance(names := labels.get(str(number)), list)
            or not all(isinstance(name, str) for name in names)}


def _added_by_operator(listed: Mapping[str, Any], number: int, label: str, rules: QueueRules) -> bool | None:
    """Whether the operator made the newest event of ``label``, an add. None without a usable add."""
    events = listed.get("queue_label_events")
    newest = events.get(str(number)) if isinstance(events, dict) else None
    event = newest.get(label) if isinstance(newest, dict) else None
    if (not isinstance(event, dict) or not isinstance(event.get("actor"), str)
            or event.get("added") is not True):
        return None
    return event["actor"].lower() == rules.operator_login.lower()


def _recovery(listed: Mapping[str, Any], numbers: list[int], rules: QueueRules) -> set[int]:
    label = rules.recovery_label
    return {number for number in numbers if label and label in _labels(listed, number)
            and _added_by_operator(listed, number, label, rules) is True}


def _priorities(listed: Mapping[str, Any], numbers: list[int],
                rules: QueueRules) -> tuple[dict[int, int], list[int], list[int]]:
    """Each rank, the high labels left unverified and those that another account added.

    The lowest of several priority labels counts. The high label counts only when its
    newest event is an add by the operator.
    """
    by_label = {rules.high_label: PRIORITY_HIGH, rules.normal_label: PRIORITY_NORMAL,
                rules.low_label: PRIORITY_LOW}
    ranks: dict[int, int] = {}
    unverified: list[int] = []
    untrusted: list[int] = []
    for number in numbers:
        rank = max((by_label[name] for name in _labels(listed, number) if name in by_label),
                   default=PRIORITY_NORMAL)
        if rank == PRIORITY_HIGH:
            proof = _added_by_operator(listed, number, rules.high_label, rules)
            if proof is not True:
                (unverified if proof is None else untrusted).append(number)
                rank = PRIORITY_NORMAL
        ranks[number] = rank
    return ranks, unverified, untrusted


def _apply_raised(
    listed: Mapping[str, Any], numbers: list[int], rules: QueueRules, *,
    renovate: Container[int], drafts: Container[int], holds: Container[int],
    staging: Mapping[int, str] | None, priorities: dict[int, int],
) -> list[int]:
    """Apply ``raised_priorities`` in place and return numbers with an invalid value."""
    raised = listed.get("raised_priorities")
    if not isinstance(raised, dict):
        return []
    priority_labels = {rules.high_label, rules.normal_label, rules.low_label}
    heads = listed.get("head_refs")
    heads = heads if isinstance(heads, dict) else {}
    ignored: list[int] = []
    for number in numbers:
        key = str(number)
        if key not in raised:
            continue
        value = raised[key]
        if not isinstance(value, str) or value not in _RAISED_RANKS:
            ignored.append(number)
            continue
        head = heads.get(key)
        is_staging = (number in staging if staging is not None
                      else isinstance(head, str) and head.startswith(STAGING_BRANCH_PREFIX))
        if (number in renovate or number in drafts or number in holds or is_staging
                or _labels(listed, number) & priority_labels):
            continue
        priorities[number] = _RAISED_RANKS[value]
    return ignored


def listing_facts(listed: Mapping[str, Any], numbers: list[int], rules: QueueRules) -> ListingFacts:
    """Parse a successful listing for the pull requests ``numbers``."""
    branches = _renovate_branches(listed, numbers, rules)
    # The head branch or the label marks a Renovate pull request: either is enough.
    renovate = branches | {number for number in numbers if rules.renovate_label in _labels(listed, number)}
    renovate_holds: dict[int, str] = {}
    for number in renovate:
        labels = _labels(listed, number)
        for label, reason in RENOVATE_HOLD_LABELS.items():
            if label in labels:
                renovate_holds[number] = reason
                break
    holds = {**renovate_holds, **dict.fromkeys(
        _unread_labels(listed, renovate) - renovate_holds.keys(), RENOVATE_LABELS_UNKNOWN)}
    # The hold label of an author wins. Unread labels of a Renovate pull request keep their reason.
    unread = _unread_labels(listed, set(numbers))
    for number in numbers:
        if rules.hold_label in _labels(listed, number):
            holds[number] = AUTHOR_HOLD
        elif number in unread and number not in renovate:
            holds[number] = HOLD_LABELS_UNKNOWN
    raw = listed.get("drafts")
    allowed = set(numbers)
    drafts = {item for item in (raw if isinstance(raw, list) else [])
              if type(item) is int and item in allowed}
    head, shas = listed.get("main_head_sha"), listed.get("head_shas")
    heads = {number: sha for number in numbers if isinstance(shas, dict)
             and isinstance(sha := shas.get(str(number)), str) and SHA.fullmatch(sha)}
    staging = _staging_branches(listed)
    priorities, unverified, untrusted = _priorities(listed, numbers, rules)
    raised_ignored = _apply_raised(
        listed, numbers, rules, renovate=renovate, drafts=drafts, holds=holds,
        staging=staging, priorities=priorities)
    return ListingFacts(renovate, drafts, renovate_holds, holds, priorities, unverified, untrusted, rules,
                        head if isinstance(head, str) and SHA.fullmatch(head) else None,
                        staging=staging, renovate_branches=branches,
                        recovery=_recovery(listed, numbers, rules), heads=heads,
                        raised_ignored=raised_ignored)


def _ticket_streak(row: Mapping[str, Any]) -> int:
    """Ticket turns in a row. A missing or damaged count is 0, so it cannot stop the queue."""
    streak = row.get("ticket_streak")
    return streak if type(streak) is int and streak > 0 else 0


def record_ticket_turn(row: dict[str, Any], facts: ListingFacts, numbers: Collection[int],
                       members: Sequence[int]) -> int:
    """Count ticket turns in a row for ``members`` and return the count before this turn.

    A turn with a normal pull request ends the count. A ticket turn adds one only while
    a normal pull request that is not held, a draft or parked could have taken it.
    """
    before = _ticket_streak(row)
    if any(facts.priorities.get(pr) == PRIORITY_NORMAL for pr in members):
        row.pop("ticket_streak", None)
    elif any(facts.priorities.get(pr) == PRIORITY_TICKET for pr in members) and any(
            facts.priorities.get(pr) == PRIORITY_NORMAL and pr not in facts.holds
            and pr not in facts.drafts and str(pr) not in row["parked"] for pr in numbers):
        row["ticket_streak"] = before + 1
    return before


def restore_ticket_streak(row: dict[str, Any], before: int | None) -> None:
    """Restore ``ticket_streak`` to ``before`` when a pull request parks in its election round."""
    if before is None:
        return
    row.pop("ticket_streak", None)
    if before:
        row["ticket_streak"] = before


def queue_row(state: dict[str, Any], name: str) -> dict[str, Any]:
    """The row of a repository in ``state``. An absent row is added."""
    return state["repositories"].setdefault(name, {"active": None, "parked": {}})


def turn_ranks(row: Mapping[str, Any], low_due: bool, rules: QueueRules) -> dict[int, int]:
    """The place of each priority in the next selection.

    Low moves ahead of normal while ``low_due``. The ticket rank moves behind normal
    after ``ticket_slot_every`` turns of it in a row. High is always first.
    """
    order = [PRIORITY_LOW, PRIORITY_NORMAL] if low_due else [PRIORITY_NORMAL, PRIORITY_LOW]
    due = _ticket_streak(row) >= rules.ticket_slot_every
    order.insert(order.index(PRIORITY_NORMAL) + 1 if due else 0, PRIORITY_TICKET)
    return {rank: place for place, rank in enumerate([PRIORITY_HIGH, *order])}


def effective_priorities(row: Mapping[str, Any], priorities: Mapping[int, int],
                         numbers: Collection[int], rules: QueueRules) -> dict[int, int]:
    """The place of each pull request in the next turn, with the low slot when it is due."""
    ranks = turn_ranks(row, row.get("normal_streak", 0) >= rules.low_slot_every, rules)
    return {number: ranks[priorities.get(number, PRIORITY_NORMAL)] for number in numbers}


def slot_order(numbers: list[int], renovate: Container[int], row: Mapping[str, Any],
               priorities: Mapping[int, int], rules: QueueRules) -> list[int]:
    """``numbers`` by effective priority. A due Renovate slot puts Renovate first in each."""
    due = row.get("agent_streak", 0) >= rules.renovate_slot_every
    effective = effective_priorities(row, priorities, numbers, rules)
    return sorted(numbers, key=lambda number: (effective[number], due and number not in renovate))


def rotating_order(numbers: list[int], cursor: int, priorities: Mapping[int, int]) -> list[int]:
    """``numbers`` from just after ``cursor``, wrapping, inside each priority."""
    start = numbers.index(cursor) + 1 if cursor in numbers else 0
    return sorted(numbers[start:] + numbers[:start],
                  key=lambda number: priorities.get(number, PRIORITY_NORMAL))


_Repository = TypeVar("_Repository")


def rotate_repositories(repositories: Sequence[_Repository],  # noqa: UP047 - queue_guard imports _Repository
                        cursor: int) -> tuple[list[_Repository], int]:
    """Start at ``cursor``, wrapping, and give the next cursor."""
    if not repositories:
        return [], cursor
    rotation = cursor % len(repositories)
    ordered = list(repositories[rotation:]) + list(repositories[:rotation])
    return ordered, (rotation + 1) % len(repositories)


def backpressure_withheld(
    numbers: Collection[int], *, renovate: Container[int], staging: Container[int],
    drafts: Container[int], holds: Container[int], parked: Container[str],
    priorities: Mapping[int, int], effective: Mapping[int, int], rules: QueueRules,
) -> tuple[bool, set[int]]:
    """Whether the queue is over the threshold, and the low pull requests it then withholds.

    Only flowing pull requests count. One whose low slot is due is not withheld.
    """
    deep = sum(number not in renovate and number not in staging and number not in drafts
               and number not in holds and str(number) not in parked
               for number in numbers) > rules.backpressure_threshold
    return deep, {n for n in numbers if deep and priorities[n] == effective[n] == PRIORITY_LOW}


def row_backpressure(row: Mapping[str, Any], facts: ListingFacts, numbers: Collection[int]) -> tuple[bool, set[int]]:
    """``backpressure_withheld`` for a row. The owner of an owed turn is not withheld."""
    deep, withheld = backpressure_withheld(
        numbers, renovate=facts.renovate, staging=facts.staging or (),
        drafts=facts.drafts, holds=facts.holds, parked=row["parked"], priorities=facts.priorities,
        effective=effective_priorities(row, facts.priorities, numbers, facts.rules), rules=facts.rules)
    withheld.discard(row.get("serial_due", 0))
    return deep, withheld


def _read_listing(source: str) -> tuple[dict[str, Any], list[int]]:
    """The listing in ``source`` and its pull request numbers."""
    listed = read_answer(source)
    pulls = listed.get("pull_requests", [])
    if not isinstance(pulls, list) or not all(type(n) is int and n > 0 for n in pulls):
        raise AnswerUnusable
    return listed, sorted(set(pulls))


def _staging_branches(listed: Mapping[str, Any]) -> dict[int, str] | None:
    """The staging pull requests, also one that ``pull_requests`` does not have.

    One malformed branch entry gives None: none is known.
    """
    refs = listed.get("head_refs")
    if not isinstance(refs, dict) or not all(
            isinstance(key, str) and key.isascii() and key.isdecimal() and not key.startswith("0")
            and isinstance(ref, str) and ref for key, ref in refs.items()):
        return None
    try:
        branches = {int(key): ref for key, ref in refs.items()}
    except ValueError:  # a key that is too long to convert
        return None
    return {number: ref for number, ref in branches.items() if ref.startswith(STAGING_BRANCH_PREFIX)}


def _order(row: Mapping[str, Any], listed: Mapping[str, Any], numbers: list[int],
           rules: QueueRules) -> dict[str, Any]:
    facts = listing_facts(listed, numbers, rules)
    # Before the slots, Renovate comes after the others inside each priority.
    queued = sorted(numbers, key=lambda n: (facts.priorities[n], n in facts.renovate))
    effective = effective_priorities(row, facts.priorities, numbers, rules)
    deep, withheld = row_backpressure(row, facts, numbers)
    consented = row.get("consented", {})
    order = []
    for n in slot_order(queued, facts.renovate, row, facts.priorities, rules):
        park = row["parked"].get(str(n))
        order.append({
            "pr": n, "priority": facts.priorities[n], "effective": effective[n],
            "renovate": n in facts.renovate, "draft": n in facts.drafts, "hold": facts.holds.get(n),
            "parked": None if park is None else parked_details(park, consented.get(str(n)))["reason"],
            "withheld": n in withheld})
    return {"deep": deep, "order": order, "priority_unverified": facts.unverified,
            "priority_untrusted": facts.untrusted, "priority_raised_ignored": facts.raised_ignored}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m merge_guard.queue_order",
                                     description="Show the order of a merge queue. Writes nothing.")
    parser.add_argument("--state", required=True, type=Path, metavar="PATH")
    parser.add_argument("--repository", required=True, action="append", metavar="NAME")
    parser.add_argument("--from", dest="source", required=True, metavar="NAME")
    parser.add_argument("--operator", required=True, metavar="LOGIN")
    parser.add_argument("--listing", required=True, metavar="FILE", help="'-' is standard input")
    args = parser.parse_args(argv)
    if args.source not in args.repository:
        parser.error("--from must be one of the --repository names")
    if not args.operator:
        parser.error("--operator must not be empty")
    try:
        listed, numbers = _read_listing(args.listing)
        state = QueueStore(args.state, repositories=args.repository).read()
        result = _order(queue_row(state, args.source), listed, numbers, QueueRules(args.operator))
    except (AnswerUnusable, QueueStateError, OSError, RecursionError) as exc:
        if isinstance(exc, AnswerUnusable):
            code = "queue_listing_unusable"
        elif isinstance(exc, QueueStateError):
            code = str(exc)
        else:  # as in queue_state: the system refused the read, or the JSON is too deep
            code = "AUTOMERGE_STATE_FILE_UNSAFE" if isinstance(exc, OSError) else "AUTOMERGE_STATE_INVALID"
        print(json.dumps({"error": code}))
        print(f"merge_guard_refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"from": args.source, **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
