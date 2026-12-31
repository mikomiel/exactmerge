"""Compare the linger presets of the merge queue on synthetic pull requests and a virtual clock.

Run ``python3 -m tests.queue_benchmark`` from the root of the repository. It uses no network, no
randomness and no time of the host. ``docs/queue-rehearsal.md`` says what the numbers mean.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from itertools import count, cycle
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules
from merge_guard.queue_pass import PassRepository, run_pass
from merge_guard.queue_state import QueueStore
from merge_guard.queue_turn import TurnRules

LINGER_SECONDS = (0, 15, 30, 60)
NAME = "example"


@dataclass(frozen=True)
class Workload:
    """All times are in seconds. A list of durations starts again at its end.

    ``interval`` is between two passes. ``review`` and ``narrow`` (CI) start at the arrival of each pull request.
    ``full`` has the full CI runs, of a batch or of a marked pull request, in the order they start.
    ``bad`` pull requests, by the number of arrival, fail each full run that holds them. ``high`` ones have the high
    priority. ``back``: from a time, the clock of the queue is behind by some seconds. ``down``: from a time, no pass
    runs for some seconds.
    """

    name: str
    interval: int
    arrivals: tuple[int, ...]
    review: tuple[int, ...]
    narrow: tuple[int, ...]
    full: tuple[int, ...]
    bad: tuple[int, ...] = ()
    high: tuple[int, ...] = ()
    back: tuple[int, int] | None = None
    down: tuple[int, int] | None = None


WORKLOADS = (
    # 2 or 3 pull requests every 2 minutes.
    Workload("W1", 60, tuple(120 * wave for wave in range(10) for _ in range(2 + wave % 2)), (300,), (180,), (720,)),
    # 4 pull requests within 45 seconds, every 10 minutes. The review of the last one is slower.
    Workload("W2", 60, tuple(600 * burst + 15 * place for burst in range(6) for place in range(4)),
             (240, 270, 300, 330, 240, 300, 270, 600), (180, 150, 210), (480, 600, 540)),
)
_BAD = (6, 14, 22)  # one pull request in every other burst
WORKLOADS += (
    replace(WORKLOADS[1], name="W3", bad=_BAD),
    replace(WORKLOADS[1], name="W4", bad=_BAD, high=(9, 11, 19)),
    replace(WORKLOADS[1], name="W5", back=(1440, 600), down=(2100, 300)),
)


@dataclass
class Run:
    number: int
    start: int
    end: int
    full: bool
    failed: bool = False


@dataclass
class Pull:
    arrived: int
    reviewed: int
    head: str
    base: str
    run: Run
    narrow: int = 0
    marked: bool = False
    merged: int | None = None
    members: tuple[int, ...] = ()
    bad: bool = False
    high: bool = False
    red: int | None = None  # the end of the first failed batch run that held it


REFUSED = {"ok": False, "code": "PR_MERGE_REFUSED"}


class Forge:
    """The operations of one gate. Only a full run with a bad pull request fails. A merge makes each run on an older base stale.

    An approval on an older base shows only as a delegated one, until a refresh carries it. No pass is interrupted, so
    a repeated write has no recovery.
    """

    def __init__(self, workload: Workload) -> None:
        self.now, self.pulls, self.runs, self.batches, self.aborted = 0, {}, [], 0, 0
        self.workload, self.passes, self.wall = workload, [], 0  # ``wall`` is the clock of the queue
        self._ids, self._full = count(1), cycle(workload.full)
        self._waiting = [*enumerate(zip(workload.arrivals, cycle(workload.review), cycle(workload.narrow)), 1)]
        self.main = self._sha()

    def _sha(self) -> str:
        return f"{next(self._ids):040x}"

    def _run(self, start: int, duration: int, *, full: bool, failed: bool = False) -> Run:
        self.runs.append(Run(next(self._ids), start, start + duration, full, failed))
        return self.runs[-1]

    def _restart(self, pull: Pull) -> None:
        pull.run.end = min(pull.run.end, self.now)
        pull.run = self._run(self.now, next(self._full) if pull.marked else pull.narrow, full=pull.marked, failed=pull.marked and pull.bad)

    def advance(self, now: int) -> None:
        back = self.workload.back
        self.now, self.wall = now, now - (back[1] if back and now >= back[0] else 0)
        self.passes.append(now)
        while self._waiting and self._waiting[0][1][0] <= now:
            number, (arrived, review, narrow) = self._waiting.pop(0)
            self.pulls[number] = Pull(arrived, arrived + review, self._sha(), self.main,
                                       self._run(arrived, narrow, full=False), narrow,
                                       bad=number in self.workload.bad, high=number in self.workload.high)

    def candidates(self, _: str) -> dict[str, Any]:
        shown = [number for number, pull in self.pulls.items() if pull.merged is None]
        names = {str(number): ["queue/high"] if self.pulls[number].high else [] for number in shown}
        added = {"queue/high": {"actor": "operator", "added": True}}
        return {"ok": True, "pull_requests": shown, "main_head_sha": self.main,
                "head_refs": {str(number): self._branch(number) for number in shown},
                "labels": names, "queue_label_events": dict.fromkeys((n for n in names if names[n]), added)}

    def _branch(self, number: int) -> str:
        return f"mq/main/staging-{number}" if self.pulls[number].members else f"task/{number}"

    def inspect(self, _: str, number: int) -> dict[str, Any]:
        pull = self.pulls[number]
        run, approved, done = pull.run, pull.reviewed <= self.now, pull.run.end <= self.now
        state, reason = (("pending", "CI_RUN_IN_PROGRESS") if not done else ("pending", "CI_BASE_STALE") if pull.base != self.main
                         else ("red", "CI_RUN_FAILED") if run.failed else ("green", None) if run.full
                         else ("unavailable", "CI_PROFILE_INSUFFICIENT"))
        conclusion = None if not done else "failure" if run.failed else "success"
        passed = conclusion == "success"
        return {"ok": True, "pr_state": "open" if pull.merged is None else "merged", "head_sha": pull.head, "base_sha": self.main,
                "recorded_base_sha": pull.base, "review_state": "approved" if approved and pull.base == self.main else "not_approved",
                "latest_delegated_review_state": "APPROVED" if approved else None,
                "merge_candidate": pull.marked, "merge_eligible": approved and state == "green",
                "blocking_reason": reason, "ci_state": state, "ci_reason": reason, "ci_run_id": run.number, "ci_run_attempt": 1,
                "ci_run_conclusion": conclusion, "ci_review_accepted": passed, "ci_merge_profile": "checks/c1",
                "ci_accepted_profile": None if not passed else "checks/c1" if run.full else "checks/c2"}

    def rerun_lost(self, *_: Any) -> dict[str, Any]:
        return {"ok": False, "code": "RERUN_NOT_LOST"}

    def consent_preserved(self, *_: Any) -> bool:
        return False

    def queue_status(self, _: str, descriptions: dict[int, tuple[str, str | None]], published: Any) -> dict[str, Any]:
        return {"ok": True, "published": {str(number): [head or self.pulls[number].head, text]
                                          for number, (text, head) in descriptions.items()}}

    def mark_candidate(self, _: str, number: int, candidate: bool) -> dict[str, Any]:
        pull = self.pulls[number]
        changed, pull.marked = pull.marked is not candidate, candidate
        if changed and candidate:  # the full run replaces the narrow one
            self._restart(pull)
        return {"ok": True, "changed": changed}

    def refresh(self, _: str, number: int, head: str, base: str) -> dict[str, Any]:
        pull = self.pulls[number]
        if (pull.head, self.main) != (head, base) or pull.base == base:
            return {"ok": False, "code": "PR_REFRESH_NOT_ELIGIBLE"}
        pull.head, pull.base = self._sha(), base
        self._restart(pull)
        return {"ok": True, "head_sha": pull.head}

    def merge(self, name: str, number: int, head: str, base: str) -> dict[str, Any]:
        pull = self.pulls[number]
        if (pull.head, self.main) != (head, base) or pull.merged is not None or not self.inspect(name, number)["merge_eligible"]:
            return REFUSED
        self.main = self._sha()
        for landed in (pull, *(self.pulls[member] for member in pull.members)):
            landed.merged = self.now
        return {"ok": True}

    def batch_open(self, _: str, numbers: list[int], base: str) -> dict[str, Any]:
        if base != self.main:
            return {"ok": False, "code": "EXPECTED_REFS_CHANGED"}
        for number in numbers:  # an approval on an older base is enough here, as in the scan of the queue
            pull = self.pulls[number]
            if pull.merged is not None or max(pull.reviewed, pull.run.end) > self.now:
                return {**REFUSED, "member_pr": number}
        self.batches += 1
        number = 1000 + self.batches
        run = self._run(self.now, next(self._full), full=True, failed=any(self.pulls[pr].bad for pr in numbers))
        staging = self.pulls[number] = Pull(self.now, self.now, self._sha(), base, run, members=tuple(numbers))
        for pull in (self.pulls[pr] for pr in numbers if run.failed):
            pull.red = pull.red or run.end
        members = [{"pr": pr, "head": self.pulls[pr].head, "base": base, "claim": "0" * 64, "review": "none"} for pr in numbers]
        return {"ok": True, "pr": number, "branch": self._branch(number), "base_sha": base, "head_sha": staging.head,
                "tree_sha": self._sha(), "members": members}

    def batch_abort(self, _: str, number: int, branch: str, head: str) -> dict[str, Any]:
        if self.pulls[number].merged is not None or (self._branch(number), self.pulls[number].head) != (branch, head):
            return {"ok": False, "code": "BATCH_OWNERSHIP_UNPROVEN"}
        run = self.pulls.pop(number).run
        run.end = min(run.end, self.now)
        self.aborted += 1
        return {"ok": True}

    def batch_merge(self, name: str, number: int, head: str, base: str) -> dict[str, Any]:
        members = self.pulls[number].members
        return self.merge(name, number, head, base) | {
            "origin_main_sha": self.main, "members_closed": [*members], "members_skipped": [],
            "member_branches_deleted": [self._branch(member) for member in members]}


def nearest_rank(values: list[int], percent: int) -> int:
    return sorted(values)[-(-percent * len(values) // 100) - 1]


def simulate(workload: Workload, linger: int) -> dict[str, Any]:
    """Run passes until each pull request that is not bad is merged, and give the metrics."""
    forge = Forge(workload)
    repository = PassRepository(NAME, forge, QueueRules("operator", linger_seconds=linger),
                                TurnRules(EvidenceRules(marks_candidates=True), batching="coalesce"))
    with TemporaryDirectory() as folder:
        store = QueueStore(Path(folder) / "queue.json", repositories=[NAME])
        for step in range(1000):
            now = workload.arrivals[0] + step * workload.interval
            if workload.down and 0 <= now - workload.down[0] < workload.down[1]:
                continue
            forge.advance(now)
            summary = run_pass([repository], store, now=lambda: forge.wall, clock=lambda: forge.wall)[0]
            if "error" in summary or "CANDIDATE_ERROR" in str(summary["results"]):
                raise RuntimeError(f"{workload.name}: the pass at {forge.now} failed: {summary}")
            landed = [pull for pull in forge.pulls.values() if pull.merged is not None and not pull.members]
            if len(landed) == len(workload.arrivals) - len(workload.bad):
                return {"workload": workload.name, "linger_seconds": linger, **metrics(forge, landed)}
    raise RuntimeError(f"{workload.name} does not end")


def metrics(forge: Forge, landed: list[Pull]) -> dict[str, Any]:
    latencies = [pull.merged - max(pull.reviewed, pull.arrived + pull.narrow) for pull in landed]
    hours = (max(pull.merged for pull in landed) - min(pull.arrived for pull in landed)) / 3600
    recovery = [sum(pull.red <= now <= pull.merged for now in forge.passes) for pull in landed if pull.red is not None]
    return {"merged": len(landed), "batches": forge.batches, "throughput_per_hour": round(len(landed) / hours, 3),
            "latency_p50_s": nearest_rank(latencies, 50), "latency_p95_s": nearest_rank(latencies, 95),
            "ci_minutes_per_merged": round(sum(run.end - run.start for run in forge.runs) / 60 / len(landed), 3),
            "split_rate": round(forge.aborted / forge.batches, 3) if forge.batches else None,
            "priority_fairness_delay_s": max((wait for pull, wait in zip(landed, latencies, strict=True) if pull.high),
                                             default=None)} | ({"split_recovery_passes": max(recovery)} if recovery else {})


def report() -> str:
    return "".join(json.dumps(simulate(workload, linger)) + "\n" for workload in WORKLOADS for linger in LINGER_SECONDS)


if __name__ == "__main__":
    os.fsync = lambda _: None  # the state is thrown away
    print(report(), end="")
