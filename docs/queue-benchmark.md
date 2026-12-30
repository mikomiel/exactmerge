# Offline Queue Benchmark

`scripts/queue_benchmark.py` runs synthetic workloads W1-W5 through
`merge_guard.queue_pass.run_pass` with an in-memory gate and virtual clock. It
writes queue state only inside `tempfile.TemporaryDirectory()`, uses no network,
and leaves production queue behavior unchanged. It prepends the repository root
to `sys.path` (matching `scripts/demo.py`) so `scripts/merge_guard.py` does not
shadow the `merge_guard` package.

```sh
python3 scripts/queue_benchmark.py
python3 scripts/queue_benchmark.py --workload W2 --policy linger_0 --policy conditional_30
```

## Workloads

| ID | Shape |
| --- | --- |
| `W1` | Steady: 9 PRs in groups of 2-3 every 120s, 300s review, 180s narrow CI, 720s batch CI. |
| `W2` | Bursty: cluster 1 has warm PRs ready at +20s/+45s; cluster 2 has only a `batch_isolated` PR waiting. |
| `W3` | Split: two batches of 4; one PR fails batch CI until bisected and parked after solo failures. |
| `W4` | Priority: `PRIORITY_HIGH` (`raised_priorities`) and `serial_due` become ready during linger. |
| `W5` | Recovery: `linger_since` and parked PR at `t=100`; >300s gap at `t=500`, rollback to `t=420`, parked PR exits at `t=510`. |

## Policy Presets

| Preset | `linger_seconds` | Configuration over `run_pass` |
| --- | --- | --- |
| `linger_0` | `0` | Unmodified `run_pass` (`QueueRules(linger_seconds=0)`). |
| `linger_15` | `15` | Unmodified `run_pass` (shipped conditional linger). |
| `conditional_30` | `30` | Unmodified `run_pass` (shipped conditional linger; excludes `isolated` PRs). |
| `linger_60` | `60` | Unmodified `run_pass` (shipped conditional linger). |
| `unconditional_30` | `30` | Local `queue_coalesce.has_warm_pr` override returning `True` (restored in `finally`) to compare unconditional 30s waiting against `conditional_30`. |

## Metrics

- `merged_prs`, `parked_prs`, `batches_opened`, `linger_passes`, `recovery_turns`: counts.
- `throughput_per_hour`: `merged_prs * 3600 / span_s`.
- `latency_p50_s`, `latency_p95_s`: nearest-rank percentiles of `merged_at - arrival`.
- `ci_minutes_per_merged_pr`: batch CI + solo-merge CI minutes divided by `merged_prs`.
- `split_rate`: `aborted_red_batches / batches_opened`.
- `priority_fairness_delay_s`: max `first_scheduled_at - ready_at` for `high`/`serial_due` PRs (`null` when none exist).
- `recovery_checks` (`W5` only): gap-rebased clocks, rollback wait clamps, and parked PR departure.
