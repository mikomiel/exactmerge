"""Deterministic offline benchmark driver over ``merge_guard.queue_pass.run_pass``.

Runs synthetic workloads W1-W5 across linger policy presets with an in-memory gate and
virtual clock, writing queue state only inside ``tempfile.TemporaryDirectory()``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Before scripts/, which has a merge_guard.py that would hide the package.
sys.path[:0] = [str(ROOT)]

from merge_guard import queue_coalesce as qc
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_guard import PASS_GAP_SECONDS
from merge_guard.queue_order import QueueRules
from merge_guard.queue_pass import PassRepository, run_pass
from merge_guard.queue_state import QueueStore
from merge_guard.queue_turn import TurnRules

REPO, STAGING_BASE_ID, MAX_PASSES, IDLE_STEP_S, SOLO_CI_S = "example", 9000, 400, 60.0, 180.0
def _sha(seed: int | str) -> str: return hashlib.sha1(str(seed).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Policy:
    name: str
    linger_seconds: int
    mode: str  # "off" | "shipped_conditional" | "modeled_unconditional"


@dataclass(frozen=True)
class PrSpec:
    pr: int
    arrival: float
    review_s: float = 0.0
    ci_s: float = 0.0
    high: bool = False
    isolated: bool = False
    batch_fail: bool = False
    leave_at: float | None = None
    serial_due: bool = False


@dataclass(frozen=True)
class Workload:
    name: str
    specs: tuple[PrSpec, ...]
    batch_ci_s: float
    initial_state: dict[str, Any] = field(default_factory=dict)
    forced_times: tuple[float, ...] = ()


POLICIES: tuple[Policy, ...] = (
    Policy("linger_0", 0, "off"), Policy("linger_15", 15, "shipped_conditional"),
    Policy("conditional_30", 30, "shipped_conditional"), Policy("linger_60", 60, "shipped_conditional"),
    Policy("unconditional_30", 30, "modeled_unconditional"),
)


def build_workloads() -> dict[str, Workload]:
    """Synthetic workloads W1-W5 using deterministic PR numbers and durations."""
    w1 = tuple(PrSpec(101 + i, float(w * 120), 300.0, 180.0) for i, w in enumerate((0, 0, 1, 1, 1, 2, 2, 3, 3)))
    w2 = (PrSpec(201, 0.0), PrSpec(202, 0.0), PrSpec(203, 0.0, 20.0), PrSpec(204, 0.0, 45.0),
          PrSpec(205, 200.0), PrSpec(206, 200.0), PrSpec(207, 200.0, isolated=True))
    w3 = (PrSpec(301, 0.0), PrSpec(302, 0.0, batch_fail=True), PrSpec(303, 0.0), PrSpec(304, 0.0),
          PrSpec(305, 120.0), PrSpec(306, 120.0), PrSpec(307, 120.0), PrSpec(308, 120.0))
    w4 = (PrSpec(401, 0.0), PrSpec(402, 0.0), PrSpec(403, 0.0, 50.0), PrSpec(404, 10.0, high=True),
          PrSpec(405, 0.0, 310.0, serial_due=True), PrSpec(406, 300.0), PrSpec(407, 300.0), PrSpec(408, 300.0, 50.0))
    park509 = {"reason": "ci_stalled", "head": _sha(509), "run": [None, None], "review": [None, "none"], "since": 100.0}
    w5 = (PrSpec(501, 0.0), PrSpec(502, 0.0), PrSpec(503, 0.0, 600.0), PrSpec(504, 520.0), PrSpec(509, 0.0, leave_at=510.0))
    return {
        "W1": Workload("W1", w1, 720.0),
        "W2": Workload("W2", w2, 300.0),
        "W3": Workload("W3", w3, 240.0),
        "W4": Workload("W4", w4, 240.0, {"version": 1, "cursor": 0, "repositories": {REPO: {"active": None, "parked": {}, "serial_due": 405}}}),
        "W5": Workload("W5", w5, 180.0, {"version": 1, "cursor": 0, "last_pass": 100.0, "repositories": {REPO: {"active": None, "linger_since": 100.0, "parked": {"509": park509}}}}, (500.0, 420.0)),
    }


@contextmanager
def _policy_scope(policy: Policy):
    """Override warm-PR gating locally for ``unconditional_30`` without editing production code."""
    if policy.mode != "modeled_unconditional":
        yield
        return
    original = qc.has_warm_pr
    qc.has_warm_pr = lambda _decision, _reads: True
    try:
        yield
    finally:
        qc.has_warm_pr = original


class SyntheticGate:
    """In-memory gate implementing ``run_pass`` operations deterministically."""

    def __init__(self, workload: Workload) -> None:
        self.workload, self.specs = workload, {s.pr: s for s in workload.specs}
        self.now, self.base_seq, self.base_sha = 0.0, 0, _sha("main-0")
        self.next_staging, self.batches_opened, self.split_count, self.ci_seconds = STAGING_BASE_ID, 0, 0, 0.0
        self.merged: dict[int, float] = {}
        self.first_scheduled: dict[int, float] = {}
        self.batches: dict[int, dict[str, Any]] = {}

    def open_prs(self) -> list[int]:
        prs = [s.pr for s in self.workload.specs if s.arrival <= self.now and s.pr not in self.merged
               and (s.leave_at is None or self.now < s.leave_at)]
        return sorted(prs + list(self.batches))

    def candidates(self, _repo: str) -> dict[str, Any]:
        prs = self.open_prs()
        return {"ok": True, "pull_requests": prs, "main_head_sha": self.base_sha,
                "head_refs": {str(sid): b["branch"] for sid, b in self.batches.items()},
                "raised_priorities": {str(p): "high" for p in prs if p in self.specs and self.specs[p].high},
                "drafts": []}

    def inspect_batch_candidate(self, repo: str, pr: int) -> dict[str, Any]: return self.inspect(repo, pr)

    def inspect(self, _repo: str, pr: int) -> dict[str, Any]:
        if pr in self.batches:
            b = self.batches[pr]
            done = self.now >= b["done_at"]
            state = ("red" if b["will_fail"] else "green") if done else "pending"
            end = ("failure" if b["will_fail"] else "success") if done else None
            return {"ok": True, "pr_state": "open", "head_sha": b["head"], "base_sha": b["base"],
                    "ci_state": state, "ci_run_id": b["run_id"], "ci_run_attempt": 1, "ci_run_conclusion": end,
                    "blocking_reason": None if state == "green" else "CI_RUN_IN_PROGRESS" if not done else "PR_CI_NOT_GREEN"}
        spec = self.specs.get(pr)
        if spec is None or pr in self.merged or (spec.leave_at is not None and self.now >= spec.leave_at):
            return {"ok": True, "pr_state": "merged" if pr in self.merged else "closed", "head_sha": _sha(pr), "base_sha": self.base_sha}
        rev_ok, ci_ok = self.now >= spec.arrival + spec.review_s, self.now >= spec.arrival + spec.ci_s
        blocker = None if (rev_ok and ci_ok) else ("CI_RUN_IN_PROGRESS" if not ci_ok else "PR_REVIEW_NOT_APPROVED")
        return {"ok": True, "pr_state": "open", "head_sha": _sha(pr), "base_sha": self.base_sha,
                "ci_state": "green" if ci_ok else "pending", "ci_run_conclusion": "success" if ci_ok else None,
                "ci_run_id": pr * 10, "ci_run_attempt": 1, "review_state": "approved" if rev_ok else "not_approved",
                "blocking_reason": blocker, "batch_isolated": spec.isolated, "label_history": [],
                "mergeable": True, "merge_eligible": rev_ok and ci_ok and not spec.batch_fail}

    def consent_preserved(self, *_args: Any) -> bool: return True
    def refresh(self, *_args: Any) -> dict[str, Any]: return {"ok": False, "code": "PR_REFRESH_NOT_NEEDED"}
    def mark_candidate(self, *_args: Any) -> dict[str, Any]: return {"ok": True}
    def review_attempt(self, *_args: Any) -> dict[str, Any]: return {"ok": True, "state": "none"}
    def rerun_lost(self, *_args: Any) -> dict[str, Any]: return {"ok": False, "code": "RERUN_NOT_LOST"}

    def queue_status(self, _repo: str, descs: dict[int, tuple[str, str | None]], _pub: dict[str, list[str]]) -> dict[str, Any]:
        return {"ok": True, "published": {str(k): [_sha(k), text] for k, (text, _) in descs.items()}}
    def _advance_base(self) -> str:
        self.base_seq += 1
        self.base_sha = _sha(f"main-{self.base_seq}")
        return self.base_sha

    def merge(self, _repo: str, pr: int, _head: str, _base: str) -> dict[str, Any]:
        spec = self.specs[pr]
        if self.now < spec.arrival + max(spec.review_s, spec.ci_s) or spec.batch_fail:
            return {"ok": False, "code": "PR_CI_NOT_GREEN"}
        self.first_scheduled.setdefault(pr, self.now)
        self.merged[pr] = self.now
        self.ci_seconds += SOLO_CI_S
        return {"ok": True, "origin_main_sha": self._advance_base()}

    def batch_open(self, _repo: str, prs: list[int], base: str) -> dict[str, Any]:
        self.next_staging += 1
        sid = self.next_staging
        branch, head, tree = f"mq/main/staging-{sid}", _sha(f"batch-{sid}"), _sha(f"tree-{sid}")
        members = [{"pr": p, "head": _sha(p), "base": base, "claim": hashlib.sha256(f"{p}:{base}".encode("ascii")).hexdigest(), "review": "none"} for p in prs]
        for p in prs:
            self.first_scheduled.setdefault(p, self.now)
        self.batches[sid] = {"branch": branch, "head": head, "base": base, "members": list(prs),
                             "done_at": self.now + self.workload.batch_ci_s,
                             "will_fail": any(self.specs[p].batch_fail for p in prs), "run_id": sid}
        self.batches_opened += 1
        self.ci_seconds += self.workload.batch_ci_s
        return {"ok": True, "pr": sid, "branch": branch, "base_sha": base, "head_sha": head, "tree_sha": tree, "members": members}

    def batch_merge(self, _repo: str, sid: int, _head: str, _base: str) -> dict[str, Any]:
        members = self.batches.pop(sid)["members"]
        for p in members:
            self.merged[p] = self.now
        return {"ok": True, "origin_main_sha": self._advance_base(), "members_closed": list(members),
                "member_branches_deleted": [f"synthetic/{p}" for p in members], "tree_tested": True}

    def batch_abort(self, _repo: str, sid: int, _branch: str, _head: str) -> dict[str, Any]:
        if self.batches.pop(sid, None) is not None:
            self.split_count += 1
        return {"ok": True}


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * pct / 100.0) - 1))], 2)


def _next_time(gate: SyntheticGate, row: dict[str, Any], linger_s: int, now: float) -> float | None:
    events = [t for s in gate.workload.specs if s.pr not in gate.merged and str(s.pr) not in row.get("parked", {})
              for t in (s.arrival, s.arrival + s.review_s, s.arrival + s.ci_s, s.leave_at) if t is not None and t > now]
    events.extend(b["done_at"] for b in gate.batches.values() if b["done_at"] > now)
    if (since := row.get("linger_since")) is not None and since + linger_s > now:
        events.append(since + linger_s)
    if not events:
        return None
    nxt = min(events)
    return min(nxt, now + IDLE_STEP_S) if nxt - now > PASS_GAP_SECONDS else nxt


def run_scenario(workload: Workload, policy: Policy) -> dict[str, Any]:
    """Execute one ``(workload, policy)`` pair via ``run_pass`` in a temp directory."""
    gate = SyntheticGate(workload)
    repo = PassRepository(REPO, gate, QueueRules("owner", linger_seconds=policy.linger_seconds),
                          TurnRules(EvidenceRules(False), batching="coalesce"), sleep=lambda _: None)
    linger_passes = recovery_turns = 0
    checks: dict[str, Any] = {}
    forced = list(workload.forced_times)
    start_t = t = forced[0] if forced else 0.0
    with tempfile.TemporaryDirectory() as tmp, _policy_scope(policy):
        store = QueueStore(Path(tmp) / "queue.json", repositories=[REPO])
        if workload.initial_state:
            store.path.write_text(json.dumps(workload.initial_state), encoding="utf-8")
            store.path.chmod(0o600)
        for _ in range(MAX_PASSES):
            gate.now = t
            prev = (len(gate.merged), gate.batches_opened, gate.split_count, len(gate.batches))
            if forced:
                forced.pop(0)
            [summary] = run_pass([repo], store, now=lambda t=t: t, clock=lambda t=t: t)
            row = store.read()["repositories"][REPO]
            linger_passes += int((summary.get("batch_decision") or {}).get("reason") == "linger_waiting")
            recovery_turns += int(bool(row.get("pending_splits")))
            if workload.name == "W5" and t == 500.0:
                checks.update(gap_rebased_linger_since=row.get("linger_since"), gap_rebased_park_since=row["parked"].get("509", {}).get("since"))
            elif workload.name == "W5" and t == 420.0:
                checks.update(rollback_linger_since=row.get("linger_since"), rollback_park_wait_s=summary["park_wait_s"], rollback_head_wait_s=summary["head_wait_s"])
            if forced:
                t = forced[0]
                continue
            parked_ids = {int(k) for k in row.get("parked", {})}
            active_open = any(p not in parked_ids for p in gate.open_prs())
            if not active_open and not gate.batches and all(s.arrival <= t for s in workload.specs):
                break
            nxt = _next_time(gate, row, policy.linger_seconds, t)
            if (len(gate.merged), gate.batches_opened, gate.split_count, len(gate.batches)) != prev:
                t = nxt if (nxt is not None and nxt <= t + 1.0) else t + 1.0
                continue
            if nxt is None:
                break
            t = nxt
        parked_count = sum(1 for k in store.read()["repositories"][REPO].get("parked", {}) if int(k) in gate.specs)
        if workload.name == "W5":
            checks["parked_left_queue"] = 509 not in gate.open_prs()
    latencies = [gate.merged[s.pr] - s.arrival for s in workload.specs if s.pr in gate.merged]
    p_delays = [gate.first_scheduled[s.pr] - (s.arrival + max(s.review_s, s.ci_s)) for s in workload.specs if (s.high or s.serial_due) and s.pr in gate.first_scheduled]
    merged, span_s = len(gate.merged), max(1.0, t - start_t) if t >= start_t else max(1.0, t)
    result: dict[str, Any] = {
        "linger_seconds": policy.linger_seconds, "policy_mode": policy.mode,
        "merged_prs": merged, "parked_prs": parked_count, "batches_opened": gate.batches_opened,
        "throughput_per_hour": round(merged * 3600.0 / span_s, 4),
        "latency_p50_s": _percentile(latencies, 50), "latency_p95_s": _percentile(latencies, 95),
        "ci_minutes_per_merged_pr": round((gate.ci_seconds / 60.0) / merged, 3) if merged else 0.0,
        "split_rate": round(gate.split_count / gate.batches_opened, 4) if gate.batches_opened else 0.0,
        "recovery_turns": recovery_turns, "priority_fairness_delay_s": round(max(p_delays), 2) if p_delays else None,
        "linger_passes": linger_passes,
    }
    if checks:
        result["recovery_checks"] = checks
    return result
def run_benchmark(workload_names: list[str] | None = None, policy_names: list[str] | None = None) -> dict[str, Any]:
    workloads, by_policy = build_workloads(), {p.name: p for p in POLICIES}
    return {"schema_version": 1, "workloads": {
        w.name: {p.name: run_scenario(w, p) for p in [by_policy[n] for n in (policy_names or list(by_policy))]}
        for w in [workloads[n] for n in (workload_names or list(workloads))]
    }}
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline merge-queue linger benchmark.")
    parser.add_argument("--workload", action="append", choices=sorted(build_workloads()))
    parser.add_argument("--policy", action="append", choices=[p.name for p in POLICIES])
    args = parser.parse_args(argv)
    print(json.dumps(run_benchmark(args.workload, args.policy), indent=2, sort_keys=True))
    return 0
if __name__ == "__main__":
    sys.exit(main())
