# Offline Queue Benchmark

`scripts/queue_benchmark.py` runs synthetic workloads W1-W5 over
`merge_guard.queue_pass.run_pass` (in-memory gate, virtual clock,
`tempfile.TemporaryDirectory()` only; no network or production edits). It
prepends the repo root to `sys.path` like `scripts/demo.py`.

```sh
python3 scripts/queue_benchmark.py [--workload W2] [--policy linger_0]
```

## Workloads & Presets

- `W1`: 9 PRs (waves 2-3/120s), 300s review, 180s narrow CI, 720s batch CI.
- `W2`: warm PRs at +20s/+45s; second cluster has only a `batch_isolated` PR.
- `W3`: two 4-PR batches; one PR fails until bisected and parked after solo reds.
- `W4`: `PRIORITY_HIGH` (`raised_priorities`) and `serial_due` during linger.
- `W5`: seeded `linger_since`/park at `t=100`; gap `t=500`, rollback `t=420`, exit `t=510`.

| Preset | `linger_seconds` | Mode |
| --- | --- | --- |
| `linger_0` | `0` | Unmodified `run_pass` |
| `linger_15`/`conditional_30`/`linger_60` | `15`/`30`/`60` | Unmodified `run_pass` (conditional; excludes `isolated`) |
| `unconditional_30` | `30` | Local `queue_coalesce.has_warm_pr -> True` override (`finally` restores) |

## Base-Bound Evidence

`SyntheticGate` tracks per-PR revision state (`rev`, `head`, `tb`, `ci`, `rv`,
`fail`) initialized to `base_sha` on arrival. Once a merge advances `base_sha`,
green PRs return `CI_BASE_STALE` (`ci_state="pending"`,
`ci_run_conclusion="success"`, `merge_eligible=False`), so batches may admit
them while solo turns call `refresh` (bumping `rev`/`head`, updating `tb`,
charging solo CI, preserving approval). `merge()` refuses stale heads/bases;
`batch_open()`/`batch_merge()` verify `base_sha`, head, CI done, and pass state.

## Metrics

Counts: `merged_prs`, `parked_prs`, `batches_opened`, `refreshes`,
`linger_passes`, `recovery_turns`. Derived: `throughput_per_hour`,
`latency_p50_s`/`latency_p95_s` (`merged_at - arrival`),
`ci_minutes_per_merged_pr`, `split_rate`, `priority_fairness_delay_s`
(max `first_scheduled - ready_at` for `high`/`serial_due`, else `null`), and W5
`recovery_checks` (`gap_rebased_*`, `rollback_*`, `parked_left_at`,
`parked_left_queue`).
