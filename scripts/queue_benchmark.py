"""Deterministic offline benchmark driver over ``merge_guard.queue_pass.run_pass``.

Runs synthetic workloads W1-W5 across linger presets with an in-memory gate and virtual
clock, writing state only inside ``tempfile.TemporaryDirectory()``.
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

REPO, STAGING_BASE, MAX_PASSES, IDLE_STEP, SOLO_CI = "example", 9000, 400, 60.0, 180.0
def _sha(s: int | str) -> str: return hashlib.sha1(str(s).encode()).hexdigest()
def _err(code: str) -> dict[str, Any]: return {"ok": False, "code": code}
@dataclass(frozen=True)
class Policy:
    name: str
    linger_seconds: int
    mode: str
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
POLICIES = (
    Policy("linger_0", 0, "off"), Policy("linger_15", 15, "shipped_conditional"),
    Policy("conditional_30", 30, "shipped_conditional"), Policy("linger_60", 60, "shipped_conditional"),
    Policy("unconditional_30", 30, "modeled_unconditional"),
)
def build_workloads() -> dict[str, Workload]:
    """Synthetic workloads W1-W5 with deterministic PR IDs and timings."""
    w1 = tuple(PrSpec(101 + i, float(w * 120), 300.0, 180.0) for i, w in enumerate((0, 0, 1, 1, 1, 2, 2, 3, 3)))
    w2 = (PrSpec(201, 0.0), PrSpec(202, 0.0), PrSpec(203, 0.0, 20.0), PrSpec(204, 0.0, 45.0),
          PrSpec(205, 200.0), PrSpec(206, 200.0), PrSpec(207, 200.0, isolated=True))
    w3 = (PrSpec(301, 0.0), PrSpec(302, 0.0, batch_fail=True), PrSpec(303, 0.0), PrSpec(304, 0.0),
          PrSpec(305, 120.0), PrSpec(306, 120.0), PrSpec(307, 120.0), PrSpec(308, 120.0))
    w4 = (PrSpec(401, 0.0), PrSpec(402, 0.0), PrSpec(403, 0.0, 50.0), PrSpec(404, 10.0, high=True),
          PrSpec(405, 0.0, 310.0, serial_due=True), PrSpec(406, 300.0), PrSpec(407, 300.0), PrSpec(408, 300.0, 50.0))
    pk = {"reason": "ci_stalled", "head": _sha(509), "run": [None, None], "review": [None, "none"], "since": 100.0}
    w5 = (PrSpec(501, 0.0), PrSpec(502, 0.0), PrSpec(503, 0.0, 600.0), PrSpec(504, 520.0), PrSpec(509, 0.0, leave_at=510.0))
    return {
        "W1": Workload("W1", w1, 720.0), "W2": Workload("W2", w2, 300.0), "W3": Workload("W3", w3, 240.0),
        "W4": Workload("W4", w4, 240.0, {"version": 1, "cursor": 0, "repositories": {REPO: {"active": None, "parked": {}, "serial_due": 405}}}),
        "W5": Workload("W5", w5, 180.0, {"version": 1, "cursor": 0, "last_pass": 100.0, "repositories": {REPO: {"active": None, "linger_since": 100.0, "parked": {"509": pk}}}}, (500.0, 420.0)),
    }
@contextmanager
def _policy_scope(policy: Policy):
    if policy.mode != "modeled_unconditional":
        yield
        return
    orig, qc.has_warm_pr = qc.has_warm_pr, (lambda _d, _r: True)
    try: yield
    finally: qc.has_warm_pr = orig
class SyntheticGate:
    """In-memory gate with base-bound evidence and deterministic ``run_pass`` ops."""
    def __init__(self, wl: Workload) -> None:
        self.wl, self.specs = wl, {s.pr: s for s in wl.specs}
        self.now, self.bseq, self.base_sha = 0.0, 0, _sha("main-0")
        self.sid, self.n_batch, self.splits, self.refreshes, self.ci_s = STAGING_BASE, 0, 0, 0, 0.0
        self.merged: dict[int, float] = {}
        self.sched: dict[int, float] = {}
        self.batches: dict[int, dict[str, Any]] = {}
        self.revs: dict[int, dict[str, Any]] = {}
    def _rev(self, pr: int) -> dict[str, Any]:
        if (st := self.revs.get(pr)) is None:
            s = self.specs[pr]
            st = self.revs[pr] = {"rev": 0, "head": _sha(pr), "tb": self.base_sha, "ci": s.arrival + s.ci_s, "rv": s.arrival + s.review_s, "fail": s.batch_fail}
        return st
    def _head(self, pr: int) -> str: return self.revs[pr]["head"] if pr in self.revs else _sha(pr)
    def open_prs(self) -> list[int]:
        prs = [s.pr for s in self.wl.specs if s.arrival <= self.now and s.pr not in self.merged and (s.leave_at is None or self.now < s.leave_at)]
        for p in prs: self._rev(p)
        return sorted(prs + list(self.batches))
    def candidates(self, _r: str) -> dict[str, Any]:
        prs = self.open_prs()
        return {"ok": True, "pull_requests": prs, "main_head_sha": self.base_sha,
                "head_refs": {str(k): b["br"] for k, b in self.batches.items()},
                "raised_priorities": {str(p): "high" for p in prs if p in self.specs and self.specs[p].high}, "drafts": []}
    def inspect_batch_candidate(self, r: str, pr: int) -> dict[str, Any]: return self.inspect(r, pr)
    def inspect(self, _r: str, pr: int) -> dict[str, Any]:
        if pr in self.batches:
            b, done = self.batches[pr], self.now >= self.batches[pr]["done"]
            cs = ("red" if b["fail"] else "green") if done else "pending"
            return {"ok": True, "pr_state": "open", "head_sha": b["head"], "base_sha": b["base"], "ci_state": cs,
                    "ci_run_id": pr, "ci_run_attempt": 1, "ci_run_conclusion": (("failure" if b["fail"] else "success") if done else None),
                    "blocking_reason": None if cs == "green" else "CI_RUN_IN_PROGRESS" if not done else "PR_CI_NOT_GREEN"}
        s = self.specs.get(pr)
        if s is None or pr in self.merged or self.now < s.arrival or (s.leave_at is not None and self.now >= s.leave_at):
            return {"ok": True, "pr_state": "merged" if pr in self.merged else "closed", "head_sha": self._head(pr), "base_sha": self.base_sha}
        st = self._rev(pr)
        rv_ok, ci_ok = self.now >= st["rv"], self.now >= st["ci"]
        stale = ci_ok and st["tb"] != self.base_sha
        blk = "CI_BASE_STALE" if stale else (None if (rv_ok and ci_ok) else ("CI_RUN_IN_PROGRESS" if not ci_ok else "PR_REVIEW_NOT_APPROVED"))
        return {"ok": True, "pr_state": "open", "head_sha": st["head"], "base_sha": self.base_sha,
                "ci_state": "green" if (ci_ok and not stale) else "pending", "ci_run_conclusion": "success" if ci_ok else None,
                "ci_run_id": pr * 100 + st["rev"], "ci_run_attempt": 1, "review_state": "approved" if rv_ok else "not_approved",
                "blocking_reason": blk, "batch_isolated": s.isolated, "label_history": [], "mergeable": True,
                "merge_eligible": rv_ok and ci_ok and not stale and not st["fail"]}
    def consent_preserved(self, *_a: Any) -> bool: return True
    def mark_candidate(self, *_a: Any) -> dict[str, Any]: return {"ok": True}
    def review_attempt(self, *_a: Any) -> dict[str, Any]: return {"ok": True, "state": "none"}
    def rerun_lost(self, *_a: Any) -> dict[str, Any]: return _err("RERUN_NOT_LOST")
    def refresh(self, _r: str, pr: int, eh: str, eb: str) -> dict[str, Any]:
        st = self._rev(pr)
        if eh != st["head"]: return _err("PR_HEAD_CHANGED")
        if eb != self.base_sha: return _err("BASE_CHANGED")
        if st["tb"] == self.base_sha: return _err("PR_REFRESH_NOT_NEEDED")
        st["rev"] += 1
        st.update(head=_sha(f"{pr}-r{st['rev']}"), tb=self.base_sha, ci=self.now + SOLO_CI)
        # Clean refresh preserves prior approval (rv unchanged).
        self.ci_s += SOLO_CI
        self.sched.setdefault(pr, self.now)
        self.refreshes += 1
        return {"ok": True, "head_sha": st["head"]}
    def queue_status(self, _r: str, descs: dict[int, tuple[str, str | None]], _p: dict[str, list[str]]) -> dict[str, Any]:
        return {"ok": True, "published": {str(k): [self._head(k), t] for k, (t, _) in descs.items()}}
    def _advance_base(self) -> str:
        self.bseq += 1
        self.base_sha = _sha(f"main-{self.bseq}")
        return self.base_sha
    def merge(self, _r: str, pr: int, eh: str, eb: str) -> dict[str, Any]:
        st = self._rev(pr)
        if eh != st["head"]: return _err("PR_HEAD_CHANGED")
        if eb != self.base_sha or st["tb"] != self.base_sha: return _err("CI_BASE_STALE")
        if self.now < st["ci"] or st["fail"]: return _err("PR_CI_NOT_GREEN")
        if self.now < st["rv"]: return _err("PR_REVIEW_NOT_APPROVED")
        self.sched.setdefault(pr, self.now)
        self.merged[pr] = self.now
        if st["rev"] == 0: self.ci_s += SOLO_CI
        return {"ok": True, "origin_main_sha": self._advance_base()}
    def batch_open(self, _r: str, prs: list[int], base: str) -> dict[str, Any]:
        if base != self.base_sha: return _err("EXPECTED_REFS_CHANGED")
        self.sid += 1
        sid, br, head = self.sid, f"mq/main/staging-{self.sid}", _sha(f"batch-{self.sid}")
        members = [{"pr": p, "head": self._rev(p)["head"], "base": base, "claim": hashlib.sha256(f"{p}:{base}".encode()).hexdigest(), "review": "none"} for p in prs]
        for p in prs: self.sched.setdefault(p, self.now)
        self.batches[sid] = {"br": br, "head": head, "base": base, "members": list(prs), "done": self.now + self.wl.batch_ci_s, "fail": any(self._rev(p)["fail"] for p in prs)}
        self.n_batch += 1
        self.ci_s += self.wl.batch_ci_s
        return {"ok": True, "pr": sid, "branch": br, "base_sha": base, "head_sha": head, "tree_sha": _sha(f"tree-{sid}"), "members": members}
    def batch_merge(self, _r: str, sid: int, eh: str, eb: str) -> dict[str, Any]:
        if (b := self.batches.get(sid)) is None: return _err("BATCH_MISSING")
        if eh != b["head"] or eb != b["base"] or b["base"] != self.base_sha: return _err("EXPECTED_REFS_CHANGED")
        if self.now < b["done"] or b["fail"]: return _err("PR_CI_NOT_GREEN")
        ms = self.batches.pop(sid)["members"]
        for p in ms: self.merged[p] = self.now
        return {"ok": True, "origin_main_sha": self._advance_base(), "members_closed": list(ms), "member_branches_deleted": [f"synthetic/{p}" for p in ms], "tree_tested": True}
    def batch_abort(self, _r: str, sid: int, _br: str, _hd: str) -> dict[str, Any]:
        if self.batches.pop(sid, None) is not None: self.splits += 1
        return {"ok": True}
def _pct(vals: list[float], p: float) -> float:
    if not vals: return 0.0
    o = sorted(vals)
    return round(o[min(len(o) - 1, max(0, math.ceil(len(o) * p / 100.0) - 1))], 2)
def _next_time(g: SyntheticGate, row: dict[str, Any], linger_s: int, now: float) -> float | None:
    evs, parked = [], row.get("parked", {})
    for s in g.wl.specs:
        if s.pr in g.merged: continue
        if s.leave_at is not None and s.leave_at > now: evs.append(s.leave_at)
        if str(s.pr) in parked: continue
        if (st := g.revs.get(s.pr)) is not None: evs.extend(t for t in (st["rv"], st["ci"]) if t > now)
        elif s.arrival > now: evs.append(s.arrival)
    evs.extend(b["done"] for b in g.batches.values() if b["done"] > now)
    if (since := row.get("linger_since")) is not None and since + linger_s > now: evs.append(since + linger_s)
    if not evs: return None
    nxt = min(evs)
    return min(nxt, now + IDLE_STEP) if nxt - now > PASS_GAP_SECONDS else nxt
def run_scenario(wl: Workload, policy: Policy) -> dict[str, Any]:
    g, checks, forced = SyntheticGate(wl), {}, list(wl.forced_times)
    repo = PassRepository(REPO, g, QueueRules("owner", linger_seconds=policy.linger_seconds), TurnRules(EvidenceRules(False), batching="coalesce"), sleep=lambda _: None)
    linger_p, rec_t, start_t = 0, 0, (t := forced[0] if forced else 0.0)
    snap = lambda: (len(g.merged), g.n_batch, g.splits, len(g.batches), g.refreshes)
    with tempfile.TemporaryDirectory() as tmp, _policy_scope(policy):
        store = QueueStore(Path(tmp) / "queue.json", repositories=[REPO])
        if wl.initial_state:
            store.path.write_text(json.dumps(wl.initial_state), encoding="utf-8")
            store.path.chmod(0o600)
        for _ in range(MAX_PASSES):
            g.now, prev = t, snap()
            if forced: forced.pop(0)
            [sm] = run_pass([repo], store, now=lambda t=t: t, clock=lambda t=t: t)
            row = store.read()["repositories"][REPO]
            linger_p += int((sm.get("batch_decision") or {}).get("reason") == "linger_waiting")
            rec_t += int(bool(row.get("pending_splits")))
            if wl.name == "W5":
                if t == 500.0: checks.update(gap_rebased_linger_since=row.get("linger_since"), gap_rebased_park_since=row["parked"].get("509", {}).get("since"))
                elif t == 420.0: checks.update(rollback_linger_since=row.get("linger_since"), rollback_park_wait_s=sm["park_wait_s"], rollback_head_wait_s=sm["head_wait_s"])
                if t >= 500.0 and "parked_left_at" not in checks and 509 not in g.open_prs(): checks["parked_left_at"] = t
            if forced:
                t = forced[0]
                continue
            pk = {int(k) for k in row.get("parked", {})}
            if not any(p not in pk for p in g.open_prs()) and not g.batches and all(s.arrival <= t for s in wl.specs): break
            nxt = _next_time(g, row, policy.linger_seconds, t)
            if snap() != prev:
                t = nxt if (nxt is not None and nxt <= t + 1.0) else t + 1.0
                continue
            if nxt is None: break
            t = nxt
        parked_n = sum(1 for k in store.read()["repositories"][REPO].get("parked", {}) if int(k) in g.specs)
        if wl.name == "W5": checks["parked_left_queue"] = 509 not in g.open_prs()
    lat = [g.merged[s.pr] - s.arrival for s in wl.specs if s.pr in g.merged]
    pd = [g.sched[s.pr] - (s.arrival + max(s.review_s, s.ci_s)) for s in wl.specs if (s.high or s.serial_due) and s.pr in g.sched]
    m, span = len(g.merged), max(1.0, t - start_t) if t >= start_t else max(1.0, t)
    res: dict[str, Any] = {
        "linger_seconds": policy.linger_seconds, "policy_mode": policy.mode, "merged_prs": m, "parked_prs": parked_n,
        "batches_opened": g.n_batch, "refreshes": g.refreshes, "throughput_per_hour": round(m * 3600.0 / span, 4),
        "latency_p50_s": _pct(lat, 50), "latency_p95_s": _pct(lat, 95),
        "ci_minutes_per_merged_pr": round((g.ci_s / 60.0) / m, 3) if m else 0.0,
        "split_rate": round(g.splits / g.n_batch, 4) if g.n_batch else 0.0,
        "recovery_turns": rec_t, "priority_fairness_delay_s": round(max(pd), 2) if pd else None, "linger_passes": linger_p,
    }
    if checks: res["recovery_checks"] = checks
    return res
def run_benchmark(workload_names: list[str] | None = None, policy_names: list[str] | None = None) -> dict[str, Any]:
    wls, bp = build_workloads(), {p.name: p for p in POLICIES}
    return {"schema_version": 1, "workloads": {w.name: {p.name: run_scenario(w, p) for p in [bp[n] for n in (policy_names or list(bp))]} for w in [wls[n] for n in (workload_names or list(wls))]}}
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline merge-queue linger benchmark.")
    ap.add_argument("--workload", action="append", choices=sorted(build_workloads()))
    ap.add_argument("--policy", action="append", choices=[p.name for p in POLICIES])
    a = ap.parse_args(argv)
    print(json.dumps(run_benchmark(a.workload, a.policy), indent=2, sort_keys=True))
    return 0
if __name__ == "__main__": sys.exit(main())
