# Queue rehearsal

`merge_guard/queue_rehearsal.py` is a command that shows what a merge queue would do with
recorded data. Use it to test a queue before it may write. It calls no forge and writes
nothing. No merge mode uses the queue yet, and the interface can still change.

## The command

```sh
python3 -m merge_guard.queue_rehearsal --state PATH --repository NAME [...] --from NAME \
    --operator LOGIN --executor LOGIN --listing FILE --answers FILE \
    [--marks-candidates] [--batching off|coalesce|drain] \
    [--recovery-label NAME] [--now SECONDS]
```

Name every repository of the [state file](queue-state.md) with `--repository`, and the row
to rehearse with `--from`. That name is the repository key of
[the operations](executor-operations.md#what-each-operation-does). `--operator` is as for
the [queue order](queue-order.md), and `--executor` is the account that the queue merges
with. The listing is the answer of [`candidates`](queue-order.md#the-listing); `-` is
standard input. `--marks-candidates` says that CI runs in full only on a marked merge
candidate. `--batching` is the [batch option](queue-batch.md#the-option), `off` by default.
`--recovery-label` names the [recovery label](queue-order.md#the-recovery-label); without it there
is none. `--now` is the time of the run; without it the clock gives it.

## The answers file

```json
{"ok": true,
 "inspect": {"7": {"ok": true, "pr_state": "merged", "merged_by": "example"}},
 "consent_preserved": {"7": true},
 "mark_candidate": {"7": {"ok": false, "code": "EXAMPLE_REFUSED"}}}
```

Each section is optional. Most have the pull request number, as a text, as their key.

- A read with no recorded answer is refused with `REHEARSAL_ANSWER_MISSING`.
- An `inspect`, `inspect_batch_candidate` or `review_attempt` value can also be a list that is not
  empty. Each read takes the next answer, and the last one repeats. Use it to show a pull request
  that changed between two reads.
- A write is noted in `operations`. It succeeds unless the file has its answer. The section
  `queue_status` is one answer for the repository and not an object by number.
- The section `rerun_lost_main` is one answer for the repository too. Without it the
  [optional member](executor-operations.md#what-each-operation-does) is not offered, and
  `operations` has no entry for it.
- `rerun_lost` and `review_attempt` are [optional](executor-operations.md#what-each-operation-does). A number
  without an answer has the answer of an absent member. An offered `rerun_lost` is noted in
  `operations`.
- `inspect_batch_candidate` is optional in the same way: a number without an answer is read from `inspect`.
- Without the answer of `queue_status`, every status write is proven. Its head is the one of the
  description, else the `head_sha` that the next `inspect` would show, else 40 zeros.
- A recorded `queue_status` answer with `"ok": true` needs `published`. Its keys are numbers
  of the descriptions, as text, and each value is `[SHA, text]` or `null`. Any other form
  counts as a failed call.
- `batch_abort` and `batch_merge` have their answers by the number of the staging pull request. Each call is
  noted in `operations`, but without an answer it is refused with `REHEARSAL_WRITE_REFUSED`.
- `batch_open` is a list: each call takes the next answer. Each call is noted in `operations` with `pull_requests` and
  `expected_base`. Without an answer it is refused with `REHEARSAL_WRITE_REFUSED`.
- `merge` and `refresh` without an answer in the section of that name are refused with
  `REHEARSAL_WRITE_REFUSED`. Each call is noted in `operations`, with its `expected_head` and
  `expected_base`. A merge in the output is thus only the recorded answer, and no proof that a gate would merge.
- `guard` is a list with the answers of the [guard](queue-guard.md), one for each check in order. Each is `null` or
  `[reason, detail]`. After the last one, the guard does not hold. With this section, also an empty one, the run
  also [starts a pass](queue-guard.md#the-start-of-a-pass): a gap of more than 300 seconds after `last_pass` changes the
  waits. Only the row of `--from` gets its steps. Without this section there is no guard and no start of a pass.

The answers pass the same [checks](executor-operations.md#errors) as those of an adapter.

## The output

One JSON object.

| Key | Meaning |
| --- | --- |
| `from` | the row |
| `stopped` | `true` after an integrity stop |
| `results` | the result records, in the order they came |
| `elected` | only after an election: a list with `{pr, tier}` ([readiness](queue-election.md#who-wins)) |
| `error` | only after a [batch](queue-batch.md#results-and-log) step halted with a code that it does not try again by itself, or met a fault at the open, or after the read of step 6 gave a stop code. Such a code can need a person. After an abort in the same turn, `BATCH_ORPHAN_UNTRUSTED` is here too, but it needs no person: the listing is older than the abort, and the next pass goes on |
| `batch_decision` | only when the [batch scan](queue-batch.md#the-scan), a [group](queue-batch.md#the-groups-of-a-failed-batch), the try [before a mark](queue-batch.md#before-a-mark) or the [overtake](queue-batch.md#the-overtake) made a decision: who is ready, why each other one is not, and why no batch opened |
| `operations` | the writes, each with `operation` and its arguments. `pr` is there for a write to one pull request |
| `hold` | only when the guard held: `{reason, detail}`. `operations` then ends there, and `after` is the row that was saved. `results` has no record of the held write |
| `order` | only after the start of a pass: the names of `--repository` in the order of their turns |
| `cursor`, `last_pass` | only with a `guard`: these fields of the state after the run |
| `messages` | the log lines of the run, in order |
| `before`, `after` | the row before and after the run |

The exit code is 0, also when `stopped` is `true`. On a refusal it is 2, the output is
`{"error": CODE}` and standard error has `merge_guard_refused: CODE`. The codes are those
of the [queue state](queue-state.md#error-codes), `queue_listing_unusable` and
`queue_answers_unusable` ([reasons.md](reasons.md#merge-executor-operations)). The new
state must pass the same checks and size limit as a real write. A wrong argument also exits 2,
with the usage message of `argparse` and no JSON.

## The steps

1. **Rerun** the lost CI of the base branch, with
   [`rerun_lost_main`](executor-operations.md#what-each-operation-does). It runs first, before
   anything can move the base. It does not run after an integrity stop, or when
   `main_rerun_checked` in the row has `RERUN_NOT_RED` for the `main_head_sha` of the
   listing. A refusal with `settled` `true`, no `rerun_started` and the code `RERUN_NOT_RED`
   or `RERUN_LIMIT_REACHED` is stored there with the head. Any other usable answer for a new
   head removes an old entry. An error or an absent member changes nothing. Only
   `RERUN_NOT_RED` stops the next question. Without a usable `main_head_sha`, the step asks
   and stores nothing. Each answer and each error is only logged: the step adds no result
   record and does not stop the turn. An absent member is silent. An answer can show a
   [red base branch](queue-election.md#a-red-base-branch), which limits steps 3 to 6.

2. **Prepare** the row from the listing. The [staging](queue-election.md#staging) pull
   requests leave the turn first. Then, in this order:
   1. Warn when a held or consented Renovate pull request left the listing and was merged
      outside the queue. Its consent is removed.
   2. Drop the parks of pull requests that left the listing.
   3. Give a park without `since` the time of the run.
   4. Change `ci_failed` to `renovate_ci_failed` for a Renovate pull request.
   5. Remove an active record whose pull request left the listing.
   6. Apply the [holds and consents](queue-holds.md). This step can add result records.
      After a stop code, step 2.7 and the next steps do not run.
   7. With `--marks-candidates`, clear the candidate marks that wait in `clear_candidates`.
      A failed clear stays in the list. When the election runs, it tries that clear once
      more in the same run. Then the clear waits for the next run. A closed or active pull
      request is only removed from the list. Without the option, the list is emptied with no
      write.

Steps 3 to 5 run in the round loop of `merge_guard/queue_turns.py` (`run_turns`). Each round
starts with a guard check (when `guard` is present) and resets `election`, `active_read`, `active_reason` and `preempted`.
`refreshed`, `base_red`, `base_head`, `withheld`, `priorities`, `queued`,
`skipped` and `ended` last for the whole run. After a stop code, the row is saved and the loop
ends with no further call.

3. **Follow the batch** that the row records. The [step](queue-batch.md) keeps it, merges it, splits it, aborts it or
   halts. In a free turn it [cleans up](queue-batch.md#the-clean-up), and with `coalesce` it
   runs the [groups](queue-batch.md#the-groups-of-a-failed-batch) of a failed batch or [scans](queue-batch.md#the-scan), and can
   [open](queue-batch.md#the-open) a batch. The listing key `head_shas` can [end a park](queue-batch.md#a-parked-one-with-a-new-head) here, and one
   [refresh ahead](queue-batch.md#the-refresh-ahead) can follow the open or its refusal. During preemption it skips batch checks (`batch_checked` stays false) and runs only off-policy cleanup. When it keeps, merges or opens a batch or halts,
   the loop ends, and step 6 can run unless a stop code halted the turn. After a refusal of an open that [names no member](queue-batch.md#the-open), the log has
   `batch_halted` too, but steps 4 and 5 run. Step 5 can also open a batch, [before a mark](queue-batch.md#before-a-mark) or to
   [pass](queue-batch.md#the-overtake) the active pull request.

4. **Elect** the next active pull request, when the row has none or after preemption. The
   [election](queue-election.md) reads the candidates (stop codes and damaged `renovate_hold` run before park release), so the answers file needs their
   `inspect` answers. It can park, add result records and clear marks. It flushes any queued
   candidate clears and saves the row before the active step runs. On preemption it clears `active`
   if the kept PR is parked or left `queued` (queueing its mark clear if still active), saves and ends on a
   stop code or no winner, restores the kept PR in `queued` order and reuses the read (no second
   preemption) for a kept or non-high winner, or else clears the kept mark once, elects and saves.

5. **Follow** the active pull request, also one that step 4 elected. The step
   [reads it](queue-active.md) and stops, waits or parks (`run_turns` passes `preempt=True`). For a failed run it can ask for a
   [rerun of lost CI](queue-active.md#lost-ci), and it can [refresh](queue-active.md#the-refresh)
   the branch, [mark](queue-active.md#the-mark) it or [merge](queue-active.md#the-merge) it. The
   rehearsal does not wait between the reads after a refresh. A merge clears `base_head`, so a
   later round does not open a batch on the base from before that merge. When no pull request is
   active afterward and the turn did not end (merged, parked, draft, closed or lost on a red base), the loop starts another
   round. Otherwise, with `coalesce`, a batch can [pass](queue-batch.md#the-overtake) one that
   still waits, or it can [lose the turn](queue-batch.md#the-release); a release starts another
   round, and any other outcome ends the loop.

6. **Renew** the outdated claim of a pull request that [waits](queue-batch.md#the-claim-of-a-waiting-one) behind an active one or
   a batch, with `coalesce` only. One run makes one read here, and one refresh at most in all steps.

7. **Publish** the [queue status](queue-status.md) of the queued order, with the active
   reason of the turn (`waiting_ci`, `refreshing`, `merging`, `waiting_review` or `-`) and no
   eligible reasons. The order is made when step 2 starts. A pull request
   that step 2 gave no turn is not in it and keeps its published record. One that the
   election could not read stays in the published order. One that step 4 or 5 found draft,
   closed or merged leaves it, but not one with a park that did not change. An integrity stop
   in step 2, 3, 4, 5 or 6 skips this step. It adds no result record.

## Result records and stop codes

A result record is `{pr, outcome, reason, code, claim_error, authority_integrity_failed}`.
The last three are present only when they apply. Steps 4 and 5 can add `hold_reason`,
`comment_rereview` and the keys of `review_attempt` and `rerun_lost`, step 5 `refresh_refused` and `detail`, and step 6 `refresh_refused`. After a refresh the `outcome` is
`refreshed`, with the `head_sha` of the answer. It has a `reason` only for a stop code of a read or of the mark after it.
When the try of a batch before that mark opened a batch or halted, there is no record of the refresh. After a merge it is
`merged`, with the [approval keys](queue-active.md#what-it-reads) of the read. A member of a merged
[batch](queue-batch.md#the-merge) has the `outcome` `merged` and `staging_pr`. `code` is in a
`RENOVATE_CONSENT_STALE` record, as the hold reason in upper case, and in a `PR_STUCK` record. A failed operation gives the `outcome`
`retained`. Its `reason` is the code of an
[`OperationRefused`](executor-operations.md#errors), else `CANDIDATE_ERROR:` and the type
of the error. Damaged queue state is not a record: it ends the run.

After a result record with a stop code the turn does no more work: `INTERNAL_ERROR`,
`PR_MERGE_POSTCONDITION_FAILED`, `PR_MERGE_POSTCONDITION_FETCH_FAILED`,
`REVIEW_SUPERVISOR_INVALID` and `REVIEW_SUPERVISOR_UNAVAILABLE`. The record and the
summary then have `authority_integrity_failed` `true`. A failed read of a departed pull
request and a failed clear of a mark add no record. They are only logged, whatever the code. A failed
[read after a refresh](queue-active.md#the-mark) marks nothing. It is only logged too, except of a stop code.

An adapter adds its own codes of this kind in `TurnRules.stop_codes`, and gives
`TurnRules.executor_login`. It raises `OperationRefused` with a code, and with
`claim_error` when the claim is the cause. The command uses the default stop codes.

## Multi-repository pass

`merge_guard/queue_pass.py` runs one pass with `run_pass(repositories, store, *, now=..., clock=..., guard=None,
waiting_reasons=None, hold_id=None)`.
Each `PassRepository(name, gate, queue_rules, turn_rules, sleep)` is wrapped with
`CheckedOperations(gate, batching=turn_rules.batching != "off")`, plus `GuardedOperations` when `guard` is set.
Order: (1) `store.locked()` (`AUTOMERGE_PASS_BUSY` if held); (2) guard check without `clock`, then `enter_pass`;
(3) `candidates` in rotated order (errors set `error` to code, `PR_LIST_ERROR:<type>`, or `PR_LIST_FAILED`; a stop
code sets `authority_integrity_failed` and stops listing further repositories; unread rows stay unchanged;
`QueueStateError` propagates); (4) save if any listing was read; (5) if no stop, `rerun_base_row` for all listed
repositories; (6) for each listed repository: stop check, guard check, halt with `BATCH_LISTING_UNREADABLE` before
`prepare_row` (no turn, no text) when batching is not `off` or a row has a batch and `head_refs` is unreadable,
else `prepare_row`; (7) release held status texts for prepared rows with `held` or any [held text](queue-status.md#deploy-hold) in
`published` (skip on stop; guard check, remove `held`, save, guard check, publish with `-`, save);
(8) for each prepared repository: stop check, guard check, `run_turns`, `repair_row`;
(9) attach `batch_decision` when present, run `flush_candidate_clears` when no stop occurred, record
`queue_depth`, `head_wait_s` (from `active` else `batch`, or `0`), `park_wait_s` (operator parks, plus
queue parks when neither `active` nor `batch` is set, excluding Renovate label holds and parks without `since`),
and two additive report keys: `io` (`phase_ms` over
`enter`, `listing`, `rerun`, `prepare`, `release`, `turns`, `repair`, `clears`, `publish`, plus
`hold` after a waiting yield, alongside `operations`, `operation_counts`, `calls`, and `call_counts`
from `CheckedOperations.io_summary()`) and `inspected_tiers` (mapping each inspected PR number string
to its `readiness` tier `0`, `1`, or `2`, or `{}` when the repository was not listed),
log one `automerge: queue_decision` JSON line for each repository with batching enabled or a recorded batch
(actions `halted`, `batch_opened`, `batch_active`, `idle`, `pr_active`; reason `not_reached` when the pass
stopped earlier; formatting or logging errors are only logged), and with no stop publish the texts (with
`active_reason` and `retain_published=turn.skipped`); (10) if any listing was read, set `last_pass` and save.
When `waiting_reasons` is omitted (`None`), `PassYield` propagates unchanged. When given, `PassYield` is caught
after `store.locked()` unwinds: if `hold.reason` is in `waiting_reasons`, held status texts (`QUEUE_HELD` for
unparked or queue-owned PRs and the suffix of a [`ci_failed` park](queue-status.md#deploy-hold), with
`CheckedOperations`, per-repository error isolation, `reassert_held=True`, skipping rows whose `held` matches
`hold_id` or `"-"` when invalid, and setting `held` only when there is at least one held text and every write is
proven) are published under a fresh lock; busy-lock and outer errors are only logged. PRs
opened mid-hold wait for a new `hold_id` or the next normal pass. Summaries set `ok` (`hold.reason in
waiting_reasons`), `skipped: true`, `hold: {"reason": ..., "detail": ...}`, and `error` when not waiting.
An unhandled exception (such as an unknown batch-write outcome) exits without finishing or publishing, leaving
state at the last save. With `--pass-file FILE` (instead of `--from`, `--listing`, `--answers`, and with unique
`--repository` names), `queue_rehearsal` runs `run_pass` on a temporary copy of `--state` and
prints `{"repositories": [...], "operations": {NAME: [...]}, "messages": [...], "before": STATE,
"after": STATE}` (plus `"hold"` on an uncaught `PassYield`). The file holds `{"ok": true, "repositories":
{NAME: {"listing": ..., "answers": ...}}, "guard": [...], "waiting_reasons": [...], "hold_id": "..."}`
(`answers`, `guard`, `waiting_reasons` and `hold_id` optional; per-repository `guard` keys are refused).
Single-repository output is unchanged. No merge mode uses `run_pass` yet; `hold_id` is caller-supplied
(defaulting to `"-"` when missing or invalid).

## The benchmark

`python3 -m tests.queue_benchmark`, from the root of the repository, compares `linger_seconds` 0, 15, 30 and 60 with
`coalesce`. It runs `run_pass` with a synthetic forge and a virtual clock until each pull request that is not bad is
merged. It prints one JSON object for each workload and preset, the same in each run. `W1` is a steady stream and `W2`
has bursts. `W3` is `W2` with a bad pull request in every other burst. `W4` is `W3` with 3 of its pull requests at
high priority. In `W5`, which is `W2`, the clock of the queue goes back once by 600 s, and once 360 s pass between two
passes.

| Key | Meaning |
| --- | --- |
| `batches` | the opened batches |
| `throughput_per_hour` | `merged`, divided by the time from the first arrival to the last merge |
| `latency_p50_s`, `latency_p95_s` | the time from ready (approved, and the first narrow CI run succeeded) to merged, by nearest rank |
| `ci_minutes_per_merged` | the time of all CI runs, also of cancelled ones, divided by `merged` |
| `split_rate` | the aborted batches, divided by `batches`. An abort follows a failed or stalled CI run |
| `split_recovery_passes` | only `W3` and `W4`: the most passes from the end of a failed batch run until a good member of it is merged |
| `priority_fairness_delay_s` | the longest time from ready to merged of a high-priority pull request. `null`: the workload has none |

The numbers do not predict a real queue:

- A pass is every 60 seconds and takes no time. So 15, 30 and 60 all wait for one more pass and give equal results. With a
  timer that is a little early, 60 waits for two.
- The queue lingers only when no pull request is active. In `W1` such a turn always has a full batch or nobody
  to wait for. In `W4` a linger ends at the next pass with or without a high-priority one, so the numbers show only the
  order of the turns.
- The workloads are short, so one batch more or less changes each number. The times of `W2` let a linger have an effect.
- A run fails only for a bad pull request, and each time. Nothing conflicts, no runner is busy, and a refresh keeps the
  approval. A run counts as one runner.
