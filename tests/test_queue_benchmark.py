"""Tests for the offline merge-queue benchmark driver (scripts/queue_benchmark.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import queue_benchmark as qb

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


def test_benchmark_deterministic_and_complete():
    first, second = qb.run_benchmark(), qb.run_benchmark()
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["schema_version"] == 1 and list(first["workloads"]) == ["W1", "W2", "W3", "W4", "W5"]
    presets = {"linger_0", "linger_15", "conditional_30", "linger_60", "unconditional_30"}
    metrics = {"linger_seconds", "policy_mode", "merged_prs", "parked_prs", "batches_opened",
               "throughput_per_hour", "latency_p50_s", "latency_p95_s", "ci_minutes_per_merged_pr",
               "split_rate", "recovery_turns", "priority_fairness_delay_s", "linger_passes"}
    for rows in first["workloads"].values():
        assert set(rows) == presets
        assert all(metrics <= set(m) for m in rows.values())


def test_w1_to_w4_behavior():
    out = qb.run_benchmark(["W1", "W2", "W3", "W4"])["workloads"]
    assert out["W1"]["linger_0"]["merged_prs"] == 9 and out["W1"]["linger_0"]["linger_passes"] == 0
    assert out["W1"]["conditional_30"]["merged_prs"] == 9 and out["W1"]["conditional_30"]["linger_passes"] > 0
    assert out["W2"]["conditional_30"]["merged_prs"] == 7
    assert out["W2"]["unconditional_30"]["linger_passes"] > out["W2"]["conditional_30"]["linger_passes"]
    w3 = out["W3"]["conditional_30"]
    assert w3["merged_prs"] == 7 and w3["parked_prs"] == 1 and w3["split_rate"] > 0 and w3["recovery_turns"] > 0
    w4 = out["W4"]["conditional_30"]
    assert w4["merged_prs"] == 8 and w4["priority_fairness_delay_s"] == 0.0


def test_w5_recovery_gap_rebase_rollback_and_departure():
    for name, row in qb.run_benchmark(["W5"])["workloads"]["W5"].items():
        c = row["recovery_checks"]
        assert c["gap_rebased_park_since"] == 500.0
        assert c["gap_rebased_linger_since"] == (500.0 if row["linger_seconds"] > 0 else None)
        assert c["rollback_linger_since"] is None
        assert (c["rollback_park_wait_s"], c["rollback_head_wait_s"]) == (0, 0)
        assert c["parked_left_queue"] is True and row["merged_prs"] == 4, name


def test_cli_standalone_no_shadowing():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "queue_benchmark.py"),
         "--workload", "W2", "--policy", "linger_0", "--policy", "conditional_30"],
        check=True, capture_output=True, text=True,
    )
    payload = json.loads(proc.stdout)
    assert list(payload["workloads"]) == ["W2"]
    assert set(payload["workloads"]["W2"]) == {"linger_0", "conditional_30"}
