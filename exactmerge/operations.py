"""How a merge executor reaches the gate that does the work.

:class:`GateOperations` is what an adapter offers. :class:`CheckedOperations` wraps
one adapter, checks what goes into it and what comes back, and adds nothing else.
It reads no forge and does not check the authority to write: the adapter does.
``docs/executor-operations.md`` has the contract. Only the queue rehearsal uses an
adapter, with recorded answers. The queue commands read a stored answer with :func:`read_answer`.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from .forge import IoRecorder, record_io
from .policy import Unusable, valid_sha

Record = Mapping[str, Any]
#: The largest stored answer that a command reads.
MAX_ANSWER_BYTES = 4 * 1024 * 1024

_REPOSITORY = re.compile(r"[a-z0-9]+(?:(?:-+|[.])[a-z0-9]+)*")


class OperationRefused(Exception):
    """An adapter can raise this in place of an answer. The operation has the outcome ``code``.

    ``claim_error`` says why the claim of the pull request is not valid, when that is the cause.
    """

    def __init__(self, code: str, *, claim_error: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.claim_error = claim_error


class AnswerUnusable(Exception):
    """A file holds no answer of a successful operation. The command names its own code."""


def read_answer(source: str) -> dict[str, Any]:
    """The answer of a successful operation in the file ``source``. ``-`` is standard input."""
    try:
        if source == "-":
            data = sys.stdin.buffer.read(MAX_ANSWER_BYTES + 1)
        else:
            with Path(source).open("rb") as handle:
                data = handle.read(MAX_ANSWER_BYTES + 1)
        answer = json.loads(data.decode("utf-8")) if len(data) <= MAX_ANSWER_BYTES else None
    except (OSError, ValueError, RecursionError) as exc:  # RecursionError: nested too deeply
        raise AnswerUnusable from exc
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise AnswerUnusable
    return answer


class GateOperations(Protocol):
    """The operations of one gate. ``repository`` is the key that the adapter knows."""

    def candidates(self, repository: str) -> Record: ...

    def inspect(self, repository: str, pull_request: int) -> Record: ...

    def consent_preserved(self, repository: str, pull_request: int, consented_head: str,
                          expected_head: str, expected_base: str) -> bool: ...

    def merge(self, repository: str, pull_request: int, expected_head: str,
              expected_base: str) -> Record: ...

    def refresh(self, repository: str, pull_request: int, expected_head: str,
                expected_base: str) -> Record: ...

    def mark_candidate(self, repository: str, pull_request: int, candidate: bool) -> Record: ...

    def queue_status(self, repository: str, descriptions: dict[int, tuple[str, str | None]],
                     published: dict[str, list[str]]) -> Record: ...


class OptionalOperations(Protocol):
    """What a gate may offer too. For an absent member the answer is ``NOT_OFFERED``."""

    def rerun_lost(self, repository: str, pull_request: int) -> Record: ...

    def rerun_lost_main(self, repository: str) -> Record: ...

    def review_attempt(self, repository: str, pull_request: int, inspected: Record) -> Record: ...

    def inspect_batch_candidate(self, repository: str, pull_request: int) -> Record: ...

    def batch_open(self, repository: str, pull_requests: list[int], expected_base: str) -> Record: ...

    def batch_abort(self, repository: str, pull_request: int, expected_branch: str,
                    expected_head: str) -> Record: ...

    def batch_merge(self, repository: str, pull_request: int, expected_head: str,
                    expected_base: str) -> Record: ...


NOT_OFFERED = "OPERATION_NOT_OFFERED"


def _declared(protocol: type) -> list[str]:
    return sorted(name for name, member in vars(protocol).items()
                  if not name.startswith("_") and callable(member))


_OPERATIONS, _OPTIONAL = _declared(GateOperations), _declared(OptionalOperations)
_BATCH_WRITES = ("batch_abort", "batch_merge", "batch_open")


def _unusable_input(label: str) -> Unusable:
    # The value stays out of the text: it can come from an untrusted source.
    return Unusable(f"operations_input_unusable: {label}")


def _repository(value: Any) -> str:
    if not isinstance(value, str) or not _REPOSITORY.fullmatch(value):
        raise _unusable_input("repository")
    return value


def _number(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise _unusable_input("pull request")
    return value


def _sha(label: str, value: Any) -> str:
    if not isinstance(value, str) or not valid_sha(value.lower()):
        raise _unusable_input(label)
    return value.lower()


def _op_status(declared: Callable[..., Any], answer: Any) -> str:
    if declared is GateOperations.consent_preserved:
        return "ok"
    if isinstance(answer, Mapping):
        if answer.get("ok") is True:
            return "ok"
        if answer.get("ok") is False and isinstance(code := answer.get("code"), str) and code:
            return "unoffered" if code == NOT_OFFERED else "refused"
    return "error"


class CheckedOperations:
    """One adapter behind the input and answer checks. An adapter exception passes through.

    With ``batching`` an adapter without all batch writes is refused.
    """

    def __init__(self, operations: GateOperations, *, batching: bool = False) -> None:
        self._members = {name: getattr(operations, name, None) for name in _OPERATIONS}
        absent = [name for name, member in self._members.items() if not callable(member)]
        if absent:
            raise Unusable(f"operations_incomplete: {', '.join(absent)}")
        self._members |= {name: getattr(operations, name, None) for name in _OPTIONAL}
        absent = [name for name in _BATCH_WRITES if not callable(self._members[name])]
        if absent and batching:
            raise Unusable(f"operations_incomplete: {', '.join(absent)}")
        if absent:  # never open a batch that this adapter cannot finish
            self._members["batch_open"] = None
        self._io = IoRecorder()
        self._operations: list[dict[str, Any]] = []
        self.phase: str = "direct"

    def io_summary(self) -> dict[str, Any]:
        """Snapshot of recorded operations and forge/git calls."""
        ops, counts = [dict(e) for e in self._operations], {}
        for e in ops:
            counts[e["operation"]] = counts.get(e["operation"], 0) + 1
        calls, call_counts = self._io.snapshot()
        return {"operations": ops, "operation_counts": counts, "calls": calls, "call_counts": call_counts}

    def candidates(self, repository: str) -> Record:
        return self._record(GateOperations.candidates, _repository(repository))

    def inspect(self, repository: str, pull_request: int) -> Record:
        return self._record(GateOperations.inspect, _repository(repository), _number(pull_request))

    def consent_preserved(self, repository: str, pull_request: int, consented_head: str,
                          expected_head: str, expected_base: str) -> bool:
        answer = self._call(GateOperations.consent_preserved,
                            _repository(repository), _number(pull_request),
                            _sha("consented head", consented_head),
                            _sha("expected head", expected_head),
                            _sha("expected base", expected_base))
        return answer is True

    def merge(self, repository: str, pull_request: int, expected_head: str,
              expected_base: str) -> Record:
        return self._record(GateOperations.merge,
                            _repository(repository), _number(pull_request),
                            _sha("expected head", expected_head),
                            _sha("expected base", expected_base))

    def refresh(self, repository: str, pull_request: int, expected_head: str,
                expected_base: str) -> Record:
        return self._record(GateOperations.refresh,
                            _repository(repository), _number(pull_request),
                            _sha("expected head", expected_head),
                            _sha("expected base", expected_base))

    def mark_candidate(self, repository: str, pull_request: int, candidate: bool) -> Record:
        key, number = _repository(repository), _number(pull_request)
        if type(candidate) is not bool:
            raise _unusable_input("candidate")
        return self._record(GateOperations.mark_candidate, key, number, candidate)

    def queue_status(self, repository: str, descriptions: dict[int, tuple[str, str | None]],
                     published: dict[str, list[str]]) -> Record:
        key = _repository(repository)
        if not isinstance(descriptions, Mapping):
            raise _unusable_input("descriptions")
        for number in descriptions:
            _number(number)
        return self._record(GateOperations.queue_status, key, descriptions, published)

    def rerun_lost(self, repository: str, pull_request: int) -> Record:
        return self._record(OptionalOperations.rerun_lost, _repository(repository), _number(pull_request))

    def rerun_lost_main(self, repository: str) -> Record:
        return self._record(OptionalOperations.rerun_lost_main, _repository(repository))

    def review_attempt(self, repository: str, pull_request: int, inspected: Record) -> Record:
        key, number = _repository(repository), _number(pull_request)
        if not isinstance(inspected, Mapping):
            raise _unusable_input("inspected")
        return self._record(OptionalOperations.review_attempt, key, number, inspected)

    def inspect_batch_candidate(self, repository: str, pull_request: int) -> Record:
        return self._record(OptionalOperations.inspect_batch_candidate, _repository(repository), _number(pull_request))

    def batch_open(self, repository: str, pull_requests: list[int], expected_base: str) -> Record:
        key = _repository(repository)
        if not isinstance(pull_requests, list) or not pull_requests:
            raise _unusable_input("pull requests")
        numbers = [_number(number) for number in pull_requests]
        if len(set(numbers)) != len(numbers):
            raise _unusable_input("pull requests")
        return self._record(OptionalOperations.batch_open, key, numbers, _sha("expected base", expected_base))

    def batch_abort(self, repository: str, pull_request: int, expected_branch: str,
                    expected_head: str) -> Record:
        key, number = _repository(repository), _number(pull_request)
        if not isinstance(expected_branch, str) or not expected_branch:
            raise _unusable_input("expected branch")
        return self._record(OptionalOperations.batch_abort, key, number, expected_branch,
                            _sha("expected head", expected_head))

    def batch_merge(self, repository: str, pull_request: int, expected_head: str,
                    expected_base: str) -> Record:
        return self._record(OptionalOperations.batch_merge,
                            _repository(repository), _number(pull_request),
                            _sha("expected head", expected_head),
                            _sha("expected base", expected_base))

    def _call(self, declared: Callable[..., Any], *arguments: Any) -> Any:
        name, phase, member = declared.__name__, self.phase, self._members[declared.__name__]
        started = time.perf_counter()
        status = "error"
        try:
            if not callable(member):
                status = "unoffered"
                return {"ok": False, "code": NOT_OFFERED}
            with record_io(self._io):
                answer = member(*arguments)
            status = _op_status(declared, answer)
            return answer
        except OperationRefused as exc:
            status = "unoffered" if exc.code == NOT_OFFERED else "refused"
            raise
        finally:
            self._operations.append({"operation": name, "phase": phase, "status": status,
                                     "duration_ms": round((time.perf_counter() - started) * 1000.0, 3)})

    def _record(self, declared: Callable[..., Any], *arguments: Any) -> Record:
        """The answer as a new dict. It has a real ``ok``, and a ``code`` when that is false.

        A write with an unreadable answer may have landed, so it is not a refusal.
        """
        answer = self._call(declared, *arguments)
        if isinstance(answer, Mapping):
            record = dict(answer)
            ok, code = record.get("ok"), record.get("code")
            if ok is True or (ok is False and isinstance(code, str) and code):
                return record
        raise Unusable(f"operations_answer_unusable: {declared.__name__}")
