"""Which waiting pull request can get a review before its turn, and over which base.

The functions are pure. The command prints their answers and starts no review. A base
permits no merge. ``docs/queue-review.md`` has the rules.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .operations import AnswerUnusable, read_answer
from .queue_active import consent_missing
from .queue_evidence import (
    RENOVATE_HOLD_REASONS,
    EvidenceRules,
    approved,
    evidence_unknown,
    failed_head,
    narrowed_run_accepted,
    refresh_eligible,
)
from .queue_order import (
    ListingFacts,
    QueueRules,
    _read_listing,
    effective_priorities,
    listing_facts,
    queue_row,
    rotating_order,
    row_backpressure,
)
from .queue_parks import (
    CLAIM_ERROR_CODES,
    REVIEW_AHEAD_RECOVERABLE_PARKS,
    comment_rereview_due,
    releases_early,
)
from .queue_state import SHA, QueueStateError, QueueStore


def review_order(row: Mapping[str, Any], facts: ListingFacts, numbers: list[int]) -> tuple[list[int], list[int]]:
    """The pull requests to read for a review, in order, and the low ones that a deep queue withholds.

    The active one is first, or without one the owner of an owed turn: neither is withheld.
    """
    if facts.staging is None:  # a staging pull request never gets a review of its own
        return [], []
    numbers = [pr for pr in numbers if pr not in facts.staging]
    first = row.get("serial_due") if row["active"] is None else row["active"]["pr"]
    withheld = row_backpressure(row, facts, numbers)[1] - {first}
    effective = effective_priorities(row, facts.priorities, numbers, facts.rules)
    order = [pr for pr in rotating_order(numbers, row.get("review_ahead", 0), effective)
             if pr not in facts.drafts and pr not in facts.holds
             and (str(pr) not in row["parked"] or row["parked"][str(pr)]["reason"] in REVIEW_AHEAD_RECOVERABLE_PARKS)]
    order.sort(key=lambda pr: pr != first)
    return [pr for pr in order if pr not in withheld], [pr for pr in order if pr in withheld]


def review_target(rules: EvidenceRules, row: Mapping[str, Any], facts: ListingFacts, pr: int,
                  inspected: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The base for a review of ``pr``, or None and the reason. The first reason wins.

    ``inspected`` is a successful read. A value that cannot be looked up in a set of texts
    raises ``TypeError``.
    """
    state, head = inspected.get("pr_state"), inspected.get("head_sha")
    if state in {"draft", "closed", "merged"}:
        return None, f"pr_{state}"
    if inspected.get("queue_hold") or inspected.get("renovate_hold") in RENOVATE_HOLD_REASONS:
        return None, "held"
    if not isinstance(head, str) or not SHA.fullmatch(head):  # an unread head must not end a park
        return None, "head_unknown"
    consent = row.get("consented", {}).get(str(pr))
    if consent is not None and head != consent[0]:
        return None, "consent_stale"
    if consent is None and "label_history" in inspected and consent_missing(inspected):
        return None, "consent_missing"
    if (error := inspected.get("claim_error")) in CLAIM_ERROR_CODES:
        return None, f"claim_error:{error}"
    if approved(inspected):
        return None, "approved"
    if inspected.get("mergeable") is False:
        return None, "not_mergeable"
    blocker, green = inspected.get("blocking_reason"), inspected.get("ci_state") == "green"
    narrowed, rejected = narrowed_run_accepted(inspected), blocker == "PR_REVIEW_CHANGES_REQUESTED"
    comments_due = (pr not in facts.renovate and comment_rereview_due(inspected)
                    and not failed_head(inspected) and (green or narrowed))
    parked = row["parked"].get(str(pr))
    if (comments_due and parked is not None and parked["reason"] == "changes_requested"
            and (rejected or parked["head"] == head)):
        return inspected["agent_comment_review_base"], None
    if parked is not None and not releases_early(parked, inspected):
        return None, "parked"
    if rejected:
        return (inspected["agent_comment_review_base"], None) if comments_due else (None, "changes_requested")
    # A refresh comes first: the head does not contain a base that a review can use.
    if inspected.get("refresh_first") is True:
        return None, "refresh_first"
    if blocker in {"PR_BASE_STALE", "PR_BASE_UNVERIFIED"}:
        return None, blocker
    # A run in progress is the better reason. Else the review waits for the full run of the marked head.
    if (rules.marks_candidates and not green and not narrowed
            and blocker not in {"CI_RUN_QUEUED", "CI_RUN_IN_PROGRESS"}
            and inspected.get("merge_candidate") is not True
            and inspected.get("ci_required_profile") == rules.full_profile):
        return None, evidence_unknown(inspected) or "needs_full_run"
    if not green and not narrowed and not refresh_eligible(inspected):
        return None, evidence_unknown(inspected) or str(blocker or "ci_not_green")
    # Only a green run is on the base of now. Any other one ran on the recorded base.
    base = inspected.get("base_sha" if green else "recorded_base_sha")
    return (base, None) if isinstance(base, str) and SHA.fullmatch(base) else (None, "base_unknown")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m merge_guard.queue_review",
                                     description="Show who can get a review before its turn. Writes nothing.")
    parser.add_argument("--state", required=True, type=Path, metavar="PATH")
    parser.add_argument("--repository", required=True, action="append", metavar="NAME")
    parser.add_argument("--from", dest="source", required=True, metavar="NAME")
    parser.add_argument("--operator", required=True, metavar="LOGIN")
    parser.add_argument("--listing", required=True, metavar="FILE", help="'-' is standard input")
    parser.add_argument("--pr", required=True, type=int, metavar="N")
    parser.add_argument("--inspected", required=True, metavar="FILE")
    parser.add_argument("--marks-candidates", action="store_true",
                        help="CI runs in full only on a marked merge candidate")
    args = parser.parse_args(argv)
    if args.source not in args.repository:
        parser.error("--from must be one of the --repository names")
    if not args.operator:
        parser.error("--operator must not be empty")
    unusable = "queue_listing_unusable"
    try:
        listed, numbers = _read_listing(args.listing)
        unusable = "queue_inspection_unusable"
        inspected = read_answer(args.inspected)
        row = queue_row(QueueStore(args.state, repositories=args.repository).read(), args.source)
        facts = listing_facts(listed, numbers, QueueRules(args.operator))
        order, withheld = review_order(row, facts, numbers)
        base, reason = None, "not_in_order"
        if args.pr in order + withheld:
            base, reason = review_target(EvidenceRules(args.marks_candidates), row, facts, args.pr, inspected)
    except (AnswerUnusable, TypeError, QueueStateError, OSError, RecursionError) as exc:
        if isinstance(exc, (AnswerUnusable, TypeError)):  # TypeError: a value of a wrong type
            code = unusable
        elif isinstance(exc, QueueStateError):
            code = str(exc)
        else:  # as in queue_state: the system refused the read, or the JSON is too deep
            code = "AUTOMERGE_STATE_FILE_UNSAFE" if isinstance(exc, OSError) else "AUTOMERGE_STATE_INVALID"
        print(json.dumps({"error": code}))
        print(f"merge_guard_refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"from": args.source, "order": order, "withheld": withheld, "pr": args.pr,
                      "base": base, "reason": reason}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
