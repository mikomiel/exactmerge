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
starts with a guard check (when `guard` is present) and resets `election`, `active_read`,
`active_reason` and `preempted`. `refreshed`, `base_red`, `base_head`, `withheld`, `priorities`,
`queued`, `skipped` and `ended` last for the whole run. After a stop code, the row is saved and
the loop ends with no further call.

3. **Follow the batch** that the row records. The [step](queue-batch.md) keeps it, merges it, splits it, aborts it or
   halts. In a free turn it [cleans up](queue-batch.md#the-clean-up), and with `coalesce` it
   runs the [groups](queue-batch.md#the-groups-of-a-failed-batch) of a failed batch or [scans](queue-batch.md#the-scan), and can
   [open](queue-batch.md#the-open) a batch. The listing key `head_shas` can [end a park](queue-batch.md#a-parked-one-with-a-new-head) here, and one
   [refresh ahead](queue-batch.md#the-refresh-ahead) can follow the open or its refusal. During a preemption round it looks for no batch and leaves `batch_checked` false, while still clearing `pending_splits` and `suspects` when batching is `off` and no batch is recorded. When it keeps, merges or opens a batch or halts,
   the loop ends, and step 6 can run unless a stop code halted the turn. After a refusal of an open that [names no member](queue-batch.md#the-open), the log has
   `batch_halted` too, but steps 4 and 5 run. Step 5 can also open a batch, [before a mark](queue-batch.md#before-a-mark) or to
   [pass](queue-batch.md#the-overtake) the active pull request.

4. **Elect** the next active pull request, when the row has none or after preemption was signaled. The
   [election](queue-election.md) reads the candidates, so the answers file needs their
   `inspect` answers. It can park, add result records and clear marks. It flushes any queued
   candidate clears and saves the row before the active step runs. After a preemption election, the
   loop handles the result in order:
   1. Kept pull request parked: clears `active`.
   2. Kept pull request absent from `queued`: clears `active` (and queues its mark clear if `active` was not already cleared).
   3. Stop code from selection: saves and ends.
   4. Nobody selected: saves and ends.
   5. Winner's `blocking_reason` is a stop code: records the stop, saves and ends without clearing the kept mark or electing.
   6. Kept pull request still active and winner is the kept pull request or not high-priority: restores the kept number to `numbers` in `queued` order, keeps `active`, and reuses that read with no second preemption on that reused read.
   7. Winner has a damaged `renovate_hold` (`list` or `dict`): records `CANDIDATE_ERROR:TypeError` (stopping if it is a stop code) without clearing the kept mark or electing, restoring the kept pull request to `numbers` in `queued` order and continuing with its previous read when it is still active (otherwise saving and ending).
   8. Otherwise: if the kept pull request is still active, logs preemption and tries one time to clear its mark; then elects the winner and saves before the active step runs.
   After a stop code, or when nobody is elected or the turn ended, the loop ends.

5. **Follow** the active pull request, also one that step 4 elected. The step
   [reads it](queue-active.md) and stops, waits or parks. `run_turns` calls `active_row` with
   `preempt=True`, so on a fresh read while `recovery_only` is false it first yields to a
   preemption round when a lower-priority pull request cannot merge now (or needs a full run as a
   batch suspect), does not add nothing, and an unheld, unparked, non-draft high-priority one
   waits. For a failed run it can ask for a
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
