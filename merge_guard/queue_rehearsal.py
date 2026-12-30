"""Show what a merge queue would do with recorded data. The command writes nothing.

It reads a queue state, a listing and recorded answers of the gate, and runs the steps of
the queue on a copy of one row. ``docs/queue-rehearsal.md`` has the files and the output.
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import math
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from .operations import (
    NOT_OFFERED,
    AnswerUnusable,
    CheckedOperations,
    OperationRefused,
    read_answer,
)
from .policy import Unusable
from .queue_active import active_row
from .queue_batch import batch_row
from .queue_coalesce import overtake_row, repair_row
from .queue_evidence import EvidenceRules
from .queue_guard import GuardedOperations, PassYield, check_guard, enter_pass
from .queue_order import QueueRules, _read_listing, listing_facts, queue_row
from .queue_pass import PassRepository, run_pass
from .queue_prepare import prepare_row
from .queue_rerun import rerun_base_row
from .queue_select import elect_row
from .queue_state import SHA, QueueStateError, QueueStore, encoded_state, write_private
from .queue_status import descriptions, publish, staging_prs
from .queue_turn import BATCHING, RepositoryTurn, TurnRules
from .queue_turns import run_turns

_SECTIONS = ("inspect", "consent_preserved", "mark_candidate", "merge", "queue_status", "refresh", "rerun_lost",
             "rerun_lost_main", "review_attempt", "inspect_batch_candidate", "batch_abort", "batch_merge")


def publish_row(turn, row, facts, numbers, *, open_prs, save) -> bool:
    """Publish the descriptions of the queued order. It never stops the turn."""
    # ``turn.queued`` is the order from before the prepare step changed the row. One with no
    # turn is still open, so it must not get the text of one that left.
    publish(turn, row, descriptions(row, turn.queued, turn.active_reason), retain_published=turn.skipped,
            drop_published=staging_prs(row, facts.staging))
    save()
    return False


#: The steps of one round, in order. ``_rehearse`` calls ``run_turns`` for ``batch_row`` through ``overtake_row`` (steps 3 to 5 in docs/queue-rehearsal.md).
#: True stops the turn.
STEPS = (rerun_base_row, prepare_row, batch_row, elect_row, active_row, overtake_row, repair_row, publish_row)


class RecordedGate:
    """``GateOperations`` from an answers file. A write is only noted in ``operations``."""

    def __init__(self, answers: dict[str, Any], listing: dict[str, Any] | None = None) -> None:
        self.answers = answers
        self.listing = listing
        self.operations: list[dict[str, Any]] = []

    def _read(self, operation: str, pull_request: int) -> Any:
        try:
            return self.answers.get(operation, {})[str(pull_request)]
        except KeyError:
            raise OperationRefused("REHEARSAL_ANSWER_MISSING") from None

    def candidates(self, repository):
        if self.listing is not None:
            return self.listing
        raise OperationRefused("REHEARSAL_ANSWER_MISSING")  # the listing is a file of its own

    def rerun_lost(self, repository, pull_request):
        answer = self.answers.get("rerun_lost", {}).get(str(pull_request))
        if answer is None:
            return {"ok": False, "code": NOT_OFFERED}
        self.operations.append({"operation": "rerun_lost", "pr": pull_request})
        return answer

    def rerun_lost_main(self, repository):
        answer = self.answers.get("rerun_lost_main")
        if answer is None:
            return {"ok": False, "code": NOT_OFFERED}
        self.operations.append({"operation": "rerun_lost_main"})
        return answer

    @staticmethod
    def _next(answer: Any) -> Any:
        if isinstance(answer, list) and answer:  # one answer for each read, and the last one repeats
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer

    def inspect(self, repository, pull_request):
        return self._next(self._read("inspect", pull_request))

    def review_attempt(self, repository, pull_request, inspected):
        return self._next(self.answers.get("review_attempt", {}).get(
            str(pull_request), {"ok": False, "code": NOT_OFFERED}))

    def inspect_batch_candidate(self, repository, pull_request):
        return self._next(self.answers.get("inspect_batch_candidate", {}).get(
            str(pull_request), {"ok": False, "code": NOT_OFFERED}))

    def consent_preserved(self, repository, pull_request, consented_head, expected_head, expected_base):
        return self._read("consent_preserved", pull_request)

    def mark_candidate(self, repository, pull_request, candidate):
        self.operations.append({"operation": "mark_candidate", "pr": pull_request, "candidate": candidate})
        return self.answers.get("mark_candidate", {}).get(str(pull_request), {"ok": True, "changed": True})

    def batch_open(self, repository, pull_requests, expected_base):
        self.operations.append({"operation": "batch_open", "pull_requests": pull_requests,
                                "expected_base": expected_base})
        left = self.answers.get("batch_open")  # one answer for each call, in order
        return left.pop(0) if left else {"ok": False, "code": "REHEARSAL_WRITE_REFUSED"}

    def batch_abort(self, repository, pull_request, expected_branch, expected_head):
        self.operations.append({"operation": "batch_abort", "pr": pull_request,
                                "branch": expected_branch, "head": expected_head})
        return self.answers.get("batch_abort", {}).get(
            str(pull_request), {"ok": False, "code": "REHEARSAL_WRITE_REFUSED"})

    def batch_merge(self, repository, pull_request, expected_head, expected_base):
        self.operations.append({"operation": "batch_merge", "pr": pull_request,
                                "expected_head": expected_head, "expected_base": expected_base})
        return self.answers.get("batch_merge", {}).get(
            str(pull_request), {"ok": False, "code": "REHEARSAL_WRITE_REFUSED"})

    def queue_status(self, repository, descriptions, published):
        self.operations.append({"operation": "queue_status", "descriptions": dict(descriptions),
                                "published": dict(published)})
        answer = self.answers.get("queue_status")
        if answer is None:  # every write is proven
            return {"ok": True, "published": {str(number): [self._head(number, head), text]
                                              for number, (text, head) in descriptions.items()}}
        # The wrapper leaves ``published`` to the adapter. A damaged one is refused here,
        # so that it is not blamed on the state file after it reaches the row.
        written = answer.get("published")
        if answer.get("ok") is True and not (isinstance(written, dict) and all(
                key in map(str, descriptions) and (pair is None or self._is_pair(pair))
                for key, pair in written.items())):
            raise AnswerUnusable
        return answer

    @staticmethod
    def _is_pair(pair: Any) -> bool:
        """Whether ``pair`` is a ``[head, description]`` that the state can hold."""
        return (isinstance(pair, list) and len(pair) == 2 and all(isinstance(part, str) for part in pair)
                and SHA.fullmatch(pair[0]) is not None)

    def _head(self, number: int, head: str | None) -> str:
        recorded = self.answers.get("inspect", {}).get(str(number))
        if isinstance(recorded, list) and recorded:
            recorded = recorded[0]  # what the next read would show
        if head is None and isinstance(recorded, dict):
            head = recorded.get("head_sha")
        return head if isinstance(head, str) and SHA.fullmatch(head) else "0" * 40

    def _write(self, operation: str, pull_request: int, expected_head: str, expected_base: str) -> Any:
        self.operations.append({"operation": operation, "pr": pull_request,
                                "expected_head": expected_head, "expected_base": expected_base})
        answer = self.answers.get(operation, {}).get(str(pull_request))
        if answer is None:
            raise OperationRefused("REHEARSAL_WRITE_REFUSED")
        return answer

    def merge(self, repository, pull_request, expected_head, expected_base):
        return self._write("merge", pull_request, expected_head, expected_base)

    def refresh(self, repository, pull_request, expected_head, expected_base):
        return self._write("refresh", pull_request, expected_head, expected_base)


@contextmanager
def _captured_log() -> Iterator[list[str]]:
    """The log lines of this package, as an operator would read them."""
    lines: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    logger = logging.getLogger(__package__)
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


def _validate_answers(answers: Any) -> dict[str, Any]:
    if not isinstance(answers, dict) or answers.get("ok") is not True:
        raise AnswerUnusable
    if not all(isinstance(answers.get(section, {}), dict) for section in _SECTIONS) or not isinstance(
            answers.get("batch_open", []), list):
        raise AnswerUnusable
    guard = answers.get("guard", [])
    if not (isinstance(guard, list) and all(hold is None or isinstance(hold, list) and len(hold) == 2 and all(
            isinstance(text, str) for text in hold) for hold in guard)):
        raise AnswerUnusable
    return answers


def _read_answers(source: str) -> dict[str, Any]:
    return _validate_answers(read_answer(source))


def _rehearse_pass(args: argparse.Namespace, state: dict[str, Any], before: dict[str, Any],
                   source: str) -> dict[str, Any]:
    data = read_answer(source)
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise AnswerUnusable
    entries = data.get("repositories")
    if not isinstance(entries, dict) or set(entries) != set(args.repository):
        raise AnswerUnusable
    gates = {}
    for name in args.repository:
        item = entries[name]
        if (not isinstance(item, dict) or not isinstance(listing := item.get("listing"), dict)
                or not isinstance(listing.get("ok"), bool)
                or "guard" in (answers := _validate_answers(item.get("answers", {"ok": True})))):
            raise AnswerUnusable
        gates[name] = RecordedGate(answers, listing)
    guard_answers = _validate_answers({"ok": True, "guard": data["guard"]})["guard"] if "guard" in data else None
    waiting = data.get("waiting_reasons")
    if waiting is not None and not (isinstance(waiting, list) and all(isinstance(r, str) for r in waiting)):
        raise AnswerUnusable
    hold_id = data.get("hold_id")
    if hold_id is not None and not isinstance(hold_id, str):
        raise AnswerUnusable
    now = time.time if args.now is None else lambda: args.now
    qrules = QueueRules(args.operator, recovery_label=args.recovery_label)
    trules = TurnRules(EvidenceRules(args.marks_candidates), executor_login=args.executor, batching=args.batching)
    repos = [PassRepository(name, gates[name], qrules, trules, sleep=lambda _: None) for name in args.repository]
    guard_iter = None if guard_answers is None else iter(guard_answers)
    guard = None if guard_iter is None else lambda: None if (item := next(guard_iter, None)) is None else (item[0], item[1])
    hold_info: dict[str, str] | None = None
    with tempfile.TemporaryDirectory() as directory:
        os.chmod(directory, 0o700)
        store = QueueStore(Path(directory) / "queue.json", repositories=args.repository)
        if args.state.exists():
            write_private(store.path, encoded_state(state, args.repository))
        with _captured_log() as messages:
            try:
                summaries = run_pass(repos, store, now=now, clock=now, guard=guard,
                                     waiting_reasons=waiting, hold_id=hold_id)
            except PassYield as hold:
                summaries, hold_info = [], {"reason": hold.reason, "detail": hold.detail}
        after = store.read()
    extra = {"hold": hold_info} if hold_info is not None else {}
    return {"repositories": summaries, **extra, "operations": {n: g.operations for n, g in gates.items()},
            "messages": messages, "before": before, "after": after}


def _rehearse(args: argparse.Namespace, state: dict[str, Any], before: dict[str, Any],
              listed: dict[str, Any], numbers: list[int], answers: dict[str, Any]) -> dict[str, Any]:
    facts = listing_facts(listed, numbers, QueueRules(args.operator, recovery_label=args.recovery_label))
    row = queue_row(state, args.source)
    gate = RecordedGate(answers)
    now = time.time if args.now is None else lambda: args.now
    turn = RepositoryTurn(
        args.source, CheckedOperations(gate, batching=args.batching != "off"), now,
        TurnRules(EvidenceRules(args.marks_candidates), executor_login=args.executor, batching=args.batching),
        sleep=lambda _: None)
    # Renovate comes after the others inside each priority.
    ordered = sorted(numbers, key=lambda n: (facts.priorities[n], n in facts.renovate))

    def save() -> None:  # a state that a real queue could not write is a refusal here too
        encoded_state(state, args.repository)

    extra: dict[str, Any] = {}
    with _captured_log() as messages:
        try:
            guard = None
            if "guard" in answers:  # also start a pass; only the row of --from gets its steps
                left = iter(answers["guard"])
                check = partial(check_guard, lambda: next(left, None), state, save)
                guard = partial(check, now)
                turn.gate = GuardedOperations(turn.gate, guard)
                check()
                extra["order"] = enter_pass(state, args.repository, now, now)
            given = {"open_prs": frozenset(numbers), "save": save}
            stopped = (rerun_base_row(turn, row, facts, ordered, **given)
                       or prepare_row(turn, row, facts, ordered, **given)
                       or run_turns(turn, row, facts, ordered, frozenset(numbers), save, guard)
                       or repair_row(turn, row, facts, ordered, **given)
                       or publish_row(turn, row, facts, ordered, **given))
        except PassYield as hold:
            stopped, extra["hold"] = False, {"reason": hold.reason, "detail": hold.detail}
    if "guard" in answers:
        extra |= {"cursor": state["cursor"], "last_pass": state.get("last_pass")}
    extra |= {key: turn.summary[key] for key in ("elected", "error") if key in turn.summary}
    if turn.batch_decision is not None:
        extra["batch_decision"] = turn.batch_decision
    return {"from": args.source, "stopped": stopped, "results": turn.summary["results"], **extra,
            "operations": gate.operations, "messages": messages, "before": before, "after": row}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m merge_guard.queue_rehearsal",
                                     description="Show what a merge queue would do. Writes nothing.")
    parser.add_argument("--state", required=True, type=Path, metavar="PATH")
    parser.add_argument("--repository", required=True, action="append", metavar="NAME")
    parser.add_argument("--from", dest="source", metavar="NAME")
    parser.add_argument("--operator", required=True, metavar="LOGIN")
    parser.add_argument("--executor", required=True, metavar="LOGIN", help="the account that merges")
    parser.add_argument("--listing", metavar="FILE", help="'-' is standard input")
    parser.add_argument("--answers", metavar="FILE")
    parser.add_argument("--pass-file", metavar="FILE",
                        help="run a multi-repository pass on a copy of the state")
    parser.add_argument("--marks-candidates", action="store_true",
                        help="CI runs in full only on a marked merge candidate")
    parser.add_argument("--batching", choices=BATCHING, default="off",
                        help="each value follows a recorded batch; see docs/queue-batch.md (default: off)")
    parser.add_argument("--recovery-label", metavar="NAME",
                        help="marks what can merge into a red base branch (default: none)")
    parser.add_argument("--now", type=float, metavar="SECONDS", help="default: the clock")
    args = parser.parse_args(argv)
    if args.pass_file is not None:
        if args.source is not None or args.listing is not None or args.answers is not None:
            parser.error("--pass-file cannot be combined with --from, --listing, or --answers")
        if len(set(args.repository)) != len(args.repository):
            parser.error("--repository names must be unique with --pass-file")
    elif args.source is None or args.listing is None or args.answers is None:
        parser.error("--from, --listing, and --answers are required without --pass-file")
    elif args.source not in args.repository:
        parser.error("--from must be one of the --repository names")
    if not args.operator or not args.executor:
        parser.error("--operator and --executor must not be empty")
    if args.now is not None and not 0 <= args.now < math.inf:
        parser.error("--now must be a time of 0 or more")
    unusable = "queue_listing_unusable"
    try:
        if args.pass_file is not None:
            unusable = "queue_answers_unusable"
            state = QueueStore(args.state, repositories=args.repository).read()
            # Outside the next ``try``: state too deep to copy is damaged state, not a damaged answer.
            before = copy.deepcopy(state)
            try:
                report = _rehearse_pass(args, state, before, args.pass_file)
            except (RecursionError, Unusable) as exc:
                raise AnswerUnusable from exc
        else:
            listed, numbers = _read_listing(args.listing)
            unusable = "queue_answers_unusable"
            answers = _read_answers(args.answers)
            state = QueueStore(args.state, repositories=args.repository).read()
            # Outside the next ``try``: a row too deep to copy is damaged state, not a damaged answer.
            before = copy.deepcopy(queue_row(state, args.source))
            try:
                report = _rehearse(args, state, before, listed, numbers, answers)
            # An answer value that is too deep to log, or a batch write with no usable answer.
            except (RecursionError, Unusable) as exc:
                raise AnswerUnusable from exc
    except (AnswerUnusable, QueueStateError, OSError, RecursionError) as exc:
        if isinstance(exc, AnswerUnusable):
            code = unusable
        elif isinstance(exc, QueueStateError):
            code = str(exc)
        else:  # as in queue_state: the system refused the read, or the JSON is too deep
            code = "AUTOMERGE_STATE_FILE_UNSAFE" if isinstance(exc, OSError) else "AUTOMERGE_STATE_INVALID"
        print(json.dumps({"error": code}))
        print(f"merge_guard_refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
