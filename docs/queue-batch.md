# The batch of the merge executor

A batch lands several pull requests together through one staging pull request.
`merge_guard/queue_batch.py` follows the `batch` that the [state](queue-state.md#batch-and-member)
of a repository records. Only the [rehearsal](queue-rehearsal.md) runs it, and the interface can
still change. The step merges or aborts a batch and says [who is ready](#the-scan) for the next one, but it opens none. The
[batch preview](cli.md#the-batch-preview) is another function.

**Do not use batching outside the rehearsal yet.** The rules that stop a member of a failed batch
from a merge on weak evidence are not here.

## The option

`TurnRules.batching` has one of these values. Any other value is refused at the start.

| Value | Meaning |
| --- | --- |
| `off` | The default. A recorded batch is followed |
| `drain` | Also, a staging pull request without a record stops the queue |
| `coalesce` | As `drain`. On a [red base branch](queue-election.md#a-red-base-branch) only a recovery gets a turn. In a free turn the [scan](#the-scan) runs. A later release then opens batches |

## The rules

The first rule that fits decides. "Halt" and "wait" keep the record and end the turn: no pull
request is elected, followed, refreshed, marked or merged. The status texts are still published.

| The step sees | Effect |
| --- | --- |
| `off` and no batch | Nothing but the [clean-up](#the-clean-up) |
| [branches](queue-order.md#the-listing) that the listing cannot show | Halt with `BATCH_LISTING_UNREADABLE`, on the staging pull request or on number 0 |
| no batch, and an active pull request | Nothing |
| a staging pull request that does not have the number and the branch of the record | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| no batch | The [clean-up](#the-clean-up), and with `coalesce` the [scan](#the-scan) |
| a failed `inspect` of the staging pull request | Halt with its code |
| `merged` | [Recover](#the-merge). With another head: halt with `BATCH_ORPHAN_UNTRUSTED` |
| `closed` | Abort, to remove what is left |
| a `pr_state` other than `open` and `draft`, or no place in the listing | Halt with `PR_STATE_UNKNOWN` |
| `queue_hold` | Halt with `BATCH_HELD` |
| a base branch that moved: its known head is not the recorded base | Abort |
| another head | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| another `base_sha` | Abort |
| all else | Note the [CI run](#the-ci-run-and-the-wait). Then [merge](#the-merge) when `ci_state` is `green`, else wait |

A batch thus comes before an active pull request in the same row. To end an orphan, a person closes
that pull request. "Wait" has the result `BATCH_WAIT`. The step does not act
on a run that failed or is too slow yet, so such a batch waits with no time limit.

A [red base branch](queue-election.md#a-red-base-branch) does not stop the merge: the CI of the batch
passed on this base, and the batch can be the repair.

## The merge

`batch_merge` gets the number, the head and the base of the record. Only `ci_state` `green` permits it. A
`merged` batch gets the same call, to finish what is left. Only `ok` `true` is a success:

- The members leave the queue, `suspects`, `consented` and `serial_due`, also one that the answer shows as
  not closed. Each one has a result with the outcome `merged` and `staging_pr`.
- The record is cleared and the turn ends. `origin_main_sha` is the known head of the base branch from then on.

A refusal keeps the record and halts with its code, but these codes can also [abort](#the-abort) the batch:

| Code | Effect |
| --- | --- |
| `EXPECTED_REFS_CHANGED`, `BATCH_MEMBER_CHANGED`, `BATCH_MEMBER_ISOLATED`, `PR_REVIEW_NOT_APPROVED`, `PR_HOLD_LABELS_UNREADABLE`, `PR_RENOVATE_HOLD`, `PR_DRAFT`, `PR_CLAIM_UNAVAILABLE`, `PR_SELECTION_MISMATCH` | Abort now: this batch can never merge |
| a [stop code](queue-rehearsal.md#result-records-and-stop-codes), `BATCH_HELD`, `BATCH_MERGE_FAILED`, `COMMAND_TIMEOUT`, `COMMAND_UNAVAILABLE`, `MAIN_HISTORY_REWRITTEN`, `ORIGIN_MAIN_INVALID`, `PR_MERGE_FAILED`, `OPERATION_NOT_OFFERED` | Never abort: the batch can be merged, a person holds it, or the gate has no abort |
| any other, also `PR_MERGE_REFUSED` | Try again in each run. Abort 3600 seconds after the first refusal |

`progress` holds the time from which the limit counts, with the state `CI_RUN_MISSING`. A new run, or another
[state of the same run](#the-ci-run-and-the-wait), starts the limit again. When the state `CI_RUN_MISSING` was
noted before the first refusal, and nothing started the limit again since, the limit counts from that time. So
the first refusal can abort at once.

`PR_MERGE_REFUSED` does not say that the batch is open: an earlier request can have merged it. Then the abort
is refused, the record stays, and the next run recovers the batch. A recovery never aborts.

## The CI run and the wait

The record keeps the time from which a later release counts the longest wait for CI. Two things move it:

- **A new run.** Another `ci_run_id` or `ci_run_attempt` replaces `run`, and `wait_since` is the time of
  the read. A read without the run is not a new run, as for the
  [active pull request](queue-active.md#what-it-reads).
- **Another run state** in `ci_reason`, or without it in `blocking_reason`: `CI_RUN_MISSING`,
  `CI_RUN_QUEUED` or `CI_RUN_IN_PROGRESS`. `progress` gets it with the time of the read. The first state gets the
  time of `wait_since`, so it does not move the start. A read that lost the recorded run notes no state.

`ci_state` `green` or `red`, or a failed `ci_run_conclusion`, is the end of the run, and no state is noted.

## The clean-up

It runs only in a free turn: no active pull request, and no batch or one that this run aborted.

- `serial_due` names a pull request that has the next turn alone. It goes when that one is not in the
  listing (`gone`), has a hold (`held`), is a draft (`draft`) or is parked (`parked`).
- `pending_splits` has the groups of a failed batch, and `suspects` the failures of each member. A pull request
  leaves both when it landed in this pass or is not in the listing. A draft, a hold or a park does not remove
  it: it can come back, and its own narrow run is weak evidence.
- With `off` and no batch, both are removed and `serial_due` stays.

## The scan

With `coalesce`, `merge_guard/queue_scan.py` runs after the clean-up. It says who is ready to land in one
batch, and gives each other one a reason. It writes nothing on the forge. "Ready" is no permission: when a
batch opens, the gate must check each member again.

It reads at most 16 pull requests with `inspect_batch_candidate`, or with
[`inspect`](executor-operations.md#what-each-operation-does) when the gate does not offer it. The one in
`serial_due` is first, then the order of the queue. The first reason that fits counts:

| Reason | The pull request |
| --- | --- |
| `suspect` | is in `pending_splits`. Only an owed one is read |
| `draft`, `held`, `low_withheld`, `parked` | is a draft, has a hold, is low in a [deep queue](queue-order.md#pressure), or is parked. It is not read |
| `not_read` | comes after the 16 reads |
| `unreadable` | has a failed read, or a list or an object as `renovate_hold` or `claim_error`. Another unknown value of the two is no obstacle |
| `not_open` | has a `pr_state` other than `open` |
| `held` | has `queue_hold` or a [`renovate_hold`](queue-evidence.md#the-answer) |
| `claim_invalid` | has one of the [four claim codes](queue-parks.md#early-release) |
| `conflict` | has `mergeable` `false` |
| `changes_requested` | has a requested change in `review_state`, `latest_delegated_review_state` or `blocking_reason` |
| `refresh_first` | needs a refresh before its review |
| `consent_stale` | has another head than its [consent](queue-holds.md#consent) |
| `labels_unknown` | has no consent and a damaged `label_history`, or none when it is from Renovate |
| `consent_missing` | has no consent, and `major` or `premerge` in `label_history` |
| `not_approved` | has no [approval](queue-evidence.md#functions) |
| `ci_not_green` | has no green CI. A successful run that is not `red` is enough, for example on an older base: the batch gets its own run |

A failed read adds no result record. A stop code ends the pass, and there is no decision.
`blocking_reason` `PR_REVIEW_CHANGES_REQUESTED` of the owed one removes `serial_due`. The election then
reads the pull requests again.

A pull request that the prepare step could not read has no turn and is not in the decision. Its result
record says why.

The [rehearsal](queue-rehearsal.md#the-output) shows the decision as `batch_decision`:

- `ready`: the numbers in the order of the scan. `null` when the scan did not run.
- `left_out`: each reason with its numbers.
- `scan_cut`: `inspection_limit` when one was not read, else `null`.
- `reason`: why no batch can open. `main_red`: on a red base branch no batch opens and nothing is read, also
  for a recovery. `too_few_ready`: less than two. `base_unknown`: the listing does not show the base, and
  the first base in the reads of the ready ones is absent or damaged. `null`: nothing here stops a batch.

## The abort

`batch_abort` gets the number, the branch and the head of the record, never a value of a read.
Only `ok` `true` clears the record. Then the turn goes on in the same run.

A refusal keeps the record and halts. The code of the halt is the code of the refusal, or
`BATCH_ORPHAN_UNTRUSTED` for `BATCH_OWNERSHIP_UNPROVEN`. One refusal is different: `BATCH_OWNERSHIP_UNPROVEN`
for a `closed` one does not halt. It clears the record and the turn goes on, because the branch belongs to another
writer. After any other error of `batch_abort` or `batch_merge` the outcome is unknown: the pass ends and
the record stays.

## Results and log

A code that a later pass cannot end alone is also in `error` of the summary. The log has
`batch_halted` with the code, `batch_ci_run` with a new run, `serial_due_dropped` with the reason (also
`changes_requested`), and `batch_aborted` with the reason `closed`, `main_moved`, `base_mismatch`,
`rebuild:CODE` or `merge_refused:CODE`. An abort that leaves the branch is a warning, because no later pass
removes it.

`batch_merged` has the lists of the answer. It is a warning with `tree_tested` `false`, and with
`cleanup_incomplete`: the answer skips a member, or does not show that each one is closed and its branch deleted.
