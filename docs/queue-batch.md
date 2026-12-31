# The batch of the merge executor

A batch lands several pull requests together through one staging pull request.
`merge_guard/queue_batch.py` follows the `batch` that the [state](queue-state.md#batch-and-member)
of a repository records. Only the [rehearsal](queue-rehearsal.md) runs it, and the interface can
still change. The step merges, splits or aborts a batch, [runs the groups](#the-groups-of-a-failed-batch) of a failed one, finds
[who is ready](#the-scan) for the next one and [opens](#the-open) it. The
[batch preview](cli.md#the-batch-preview) is another function.

With `coalesce`, the queue does not ask for the merge of one member of a failed batch when the read shows only its
[narrow CI run](queue-active.md#the-merge). A recovery on a red base branch is the exception. The gate decides each merge.

## The option

`TurnRules.batching` has one of these values. Any other value is refused at the start. For another value than
`off`, make the wrapper with `CheckedOperations(adapter, batching=True)`: it refuses an adapter without `batch_open`,
`batch_merge` and `batch_abort`. Without that argument `batch_open` is not offered when one of the three is absent.

| Value | Meaning |
| --- | --- |
| `off` | The default. A recorded batch is followed |
| `drain` | Also, a staging pull request without a record stops the queue |
| `coalesce` | As `drain`. On a [red base branch](queue-election.md#a-red-base-branch) only a recovery gets a turn. In a free turn the [groups](#the-groups-of-a-failed-batch) run, or else the [scan](#the-scan), and a batch can [open](#the-open). An active pull request tries a batch [before its mark](#before-a-mark). While it waits, a batch can [pass it](#the-overtake), or it can [lose the turn](#the-release). The claim of a [waiting one](#the-claim-of-a-waiting-one) can be renewed |

## The rules

The first rule that fits decides. "Halt" and "wait" keep the record and end the turn: no pull
request is elected, followed, marked or merged. The claim of a [waiting one](#the-claim-of-a-waiting-one) can still be renewed,
and the status texts are still published. A stop code ends the pass: then neither follows.

| The step sees | Effect |
| --- | --- |
| `preempted` is set | Nothing here (leaving `batch_checked` false), except off-policy [clean-up](#the-clean-up) when no batch is recorded |
| `off` and no batch | Nothing but the [clean-up](#the-clean-up) |
| [branches](queue-order.md#the-listing) that the listing cannot show | Halt with `BATCH_LISTING_UNREADABLE`, on the staging pull request or on number 0 |
| no batch, and an active pull request | Nothing here. A [later step](#the-overtake) can open a batch |
| a staging pull request that does not have the number and the branch of the record | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| no batch | The [clean-up](#the-clean-up), and with `coalesce` the [groups](#the-groups-of-a-failed-batch), the [scan](#the-scan) and the [open](#the-open) |
| a failed `inspect` of a listed staging pull request, [after the limit](#the-ci-run-and-the-wait) | [Split](#a-red-or-slow-batch). With a [stop code](queue-rehearsal.md#result-records-and-stop-codes), or after an error of the adapter without a code: halt |
| another failed `inspect` | Halt with its code |
| `merged` | [Recover](#the-merge). With another head: halt with `BATCH_ORPHAN_UNTRUSTED` |
| `closed` | Abort, to remove what is left |
| a `pr_state` other than `open` and `draft`, or no place in the listing | Halt with `PR_STATE_UNKNOWN` |
| `queue_hold` | Halt with `BATCH_HELD` |
| a base branch that moved: its known head is not the recorded base | Abort |
| another head | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| another `base_sha` | Abort |
| all else | Note the [CI run](#the-ci-run-and-the-wait). Then the next four rows decide |
| `ci_state` `green` | [Merge](#the-merge) |
| `ci_state` `red`, or a failed `ci_run_conclusion` | [Rerun or split](#a-red-or-slow-batch) |
| a wait that is over the limit | [Split](#a-red-or-slow-batch) |
| no result yet | Wait |

A batch thus comes before an active pull request in the same row. To end an orphan, a person closes
that pull request. "Wait" has the result `BATCH_WAIT`.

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
| a [stop code](queue-rehearsal.md#result-records-and-stop-codes), `BATCH_HELD`, `BATCH_MERGE_FAILED`, `COMMAND_TIMEOUT`, `COMMAND_UNAVAILABLE`, `MAIN_HISTORY_REWRITTEN`, `ORIGIN_MAIN_INVALID`, `PR_MERGE_FAILED`, `OPERATION_NOT_OFFERED` | This answer never leads to an abort: the batch can be merged, a person holds it, or the gate has no abort |
| any other, also `PR_MERGE_REFUSED` | Try again in each run. Abort 3600 seconds after the first refusal |

`progress` holds the time from which the limit counts, with the state `CI_RUN_MISSING`. A new run, or another
[state of the same run](#the-ci-run-and-the-wait), starts the limit again. When the state `CI_RUN_MISSING` was
noted before the first refusal, and nothing started the limit again since, the limit counts from that time. So
the first refusal can abort at once.

`PR_MERGE_REFUSED` does not say that the batch is open: an earlier request can have merged it. Then the abort
is refused, the record stays, and the next run recovers the batch. A recovery never aborts.

A [failed read after the limit](#a-red-or-slow-batch) is another rule, and it comes first. It can abort a batch that
was green or held in the last read, or that had a merge with an unknown result.

## A red or slow batch

A failed run does not say which member is bad. So the queue first asks one time for the
[rerun of lost CI](executor-operations.md#what-each-operation-does), with the number of the staging pull request:

| Answer of `rerun_lost` | Effect |
| --- | --- |
| `ok` `true` | Wait, with a new limit. `rerun_used` is `true` from now on, so the next red run splits with no question |
| `RERUN_NOT_LOST`, `RERUN_LIMIT_REACHED`, `RERUN_NOT_RED`, `OPERATION_NOT_OFFERED` | Split now: the red run counts |
| a stop code | Halt |
| any other code | Halt, and ask again in each run. Split 3600 seconds after the first refusal, but nothing counts. The limit works as [for a merge](#the-merge) |
| an error that is no `OperationRefused` | The outcome is unknown: the pass ends and the record stays |

A gate that offers no rerun thus splits a batch also after a failure by chance.

A split changes the row first and saves it. Then it [aborts](#the-abort) the batch. So a refused abort loses no
suspect. The next run reads the batch again and follows the rules from the start. It counts nothing twice.

- **Two or more members** become two groups at the start of `pending_splits`, in the order of the batch. The first
  has half of them, rounded down: 3 members give 1 and 2. They leave each other group. Nobody is blamed.
- **One member** goes to the end of `pending_splits` as its own group. `suspects` counts its red and slow runs, one for each
  staging pull request, and only for the same head. A new head starts again at 1. The second one
  parks it with [`stuck`](queue-parks.md#end-of-a-park) and the code `BATCH_CI_FAILED` or `BATCH_CI_STALLED`.

A failed read after the limit counts as a slow run, whatever the last read showed. So a forge that gives no
answer for a long time can count against a good member. The abort of a batch that landed is refused, and a
later run recovers it. That removes the count. The park has its usual end.

The state holds 16 groups. The last ones over this limit are dropped, with their `suspects`, and the log
names them. The queue then forgets that these failed.

## The CI run and the wait

The limit for a batch is 3600 seconds from the time that the record keeps. Two things move it:

- **A new run.** Another `ci_run_id` or `ci_run_attempt` replaces `run`, and `wait_since` is the time of
  the read. A read without the run is not a new run, as for the
  [active pull request](queue-active.md#what-it-reads).
- **Another run state** in `ci_reason`, or without it in `blocking_reason`: `CI_RUN_MISSING`,
  `CI_RUN_QUEUED` or `CI_RUN_IN_PROGRESS`. `progress` gets it with the time of the read. The first state gets the
  time of `wait_since`, so it does not move the start. A read that lost the recorded run notes no state.

`ci_state` `green` or `red`, or a failed `ci_run_conclusion`, is the end of the run, and no state is noted.

## The clean-up

It runs only in a free turn: no active pull request, and no batch or one that this run aborted. The rule for `serial_due`
also applies before the scan [before a mark](#before-a-mark) and the one of an [overtake](#the-overtake).

- `serial_due` names a pull request that has the next turn. It is the first in the next batch of the [scan](#the-scan), or
  gets the [turn alone](#the-turn-alone). The entry goes when that one is not in the listing (`gone`), has a
  hold (`held`), is a draft (`draft`) or is parked (`parked`).
- `pending_splits` has the groups of a failed batch, and `suspects` the failures of each member. A pull request
  leaves both when it landed in this pass or is not in the listing. A draft, a hold or a park does not remove
  it: it can come back, and its own narrow run is [no evidence](queue-active.md#the-merge).
- With `off` and no batch, only this: `pending_splits` and `suspects` are removed, and `serial_due` stays.

## The groups of a failed batch

With `coalesce` on a green base branch, `pending_splits` comes before the scan. A member of a group is a suspect: it can be in a
batch only with others of the same group. The queue reads the first group as in [the scan](#the-scan). It does not
read a member that is a draft, has a hold, is parked or had a failed read in this run. It reads a parked one only
when a new head can [end the park](#a-parked-one-with-a-new-head). When the park stays, the member takes no part.
The first row that fits decides:

| The group has | Effect |
| --- | --- |
| a read with a stop code | Halt. The groups stay |
| two or more ready members | [Open](#the-open) a batch of them |
| one ready member, and no high one goes [before it](#the-open) | Open a batch of this one |
| no ready member but one with [failed CI](#failed-ci), and no high one goes before it | The [election](queue-election.md) reads the first such member first, with the priority high. It can refresh it, ask for a rerun or park it |
| all else | It goes to the end of `pending_splits`, and the queue tries the next group |

- After a row that is not the last, no scan runs.
- A member leaves its group when it lands, closes, or was in a batch that failed: then it is in a
  [new group](#a-red-or-slow-batch). So one that is not ready, or that the gate refused, stays for a later batch.
- A group that goes to the end sets `serial_due` to its first member that was read, without `queue_hold` and without a
  requested change. An older `serial_due` stays.
- The groups of one run have 16 reads, and the scan has 16 more. A group counts with all its members. A search for a
  high one counts one read for each high pull request of the listing. It is never cut, so many high ones can take a run
  over 16. A group that is over the limit waits for the next
  run, where it is the first.
- The base is the one of the listing, or else the one in the read of the first ready member. When it is absent or damaged:
  halt with `PR_STATE_UNKNOWN`.

When no group runs, the scan and the open go on without the suspects. One that the election takes gets its own
batch [before its mark](#before-a-mark), or its full run.

### Failed CI

The CI of a pull request failed when its `ci_run_conclusion` is a failure, and `ci_state` is `red` or `unavailable` or
`blocking_reason` is `CI_BASE_STALE` or `PR_BASE_STALE`. One with the `blocking_reason` `PR_REVIEW_CHANGES_REQUESTED` does
not count: only its author can help it.

## The scan

With `coalesce`, `merge_guard/queue_scan.py` runs after the clean-up when no group ran. It says who is ready to land in one
batch, and gives each other one a reason. The scan itself writes nothing on the forge. "Ready" is no permission: when a
batch [opens](#the-open), the gate must check each member again.

It reads at most 16 pull requests with `inspect_batch_candidate`, or with
[`inspect`](executor-operations.md#what-each-operation-does) when the gate does not offer it. The one in
`serial_due` is first, then the order of the queue. The first reason that fits counts:

| Reason | The pull request |
| --- | --- |
| `suspect` | is in `pending_splits`. Only an owed one is read |
| `draft`, `held`, `low_withheld`, `parked` | is a draft, has a hold, is low in a [deep queue](queue-order.md#pressure), or is parked. It is not read, but see [a new head](#a-parked-one-with-a-new-head) and [the free places](#low-ones-in-the-free-places) |
| `not_read` | comes after the 16 reads, or after an earlier end of an [overtake](#the-overtake) |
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
| `isolated` | has `batch_isolated` `true` (a boolean): it can land only alone, not in a batch |
| `not_approved` | has no [approval](queue-evidence.md#functions) |
| `ci_not_green` | has no green CI. A successful run that is not `red` is enough, for example on an older base: the batch gets its own run |

A failed read adds no result record. A stop code ends the pass, and there is no decision.
The reads of the groups do not count here.
`blocking_reason` `PR_REVIEW_CHANGES_REQUESTED` of the owed one removes `serial_due`. The election then
reads the pull requests again.

A pull request that the prepare step could not read has no turn and is not in the decision. Its result
record says why.

The [rehearsal](queue-rehearsal.md#the-output) shows the decision as `batch_decision`:

- `ready`: the numbers in the order of the scan, then the low ones that fill free places, without those that the gate refused. `null` when the scan did
  not run, as in a turn of a [group](#the-groups-of-a-failed-batch). A batch takes the first eight.
- `left_out`: each reason with its numbers. The reason of one that the gate refused is the code.
- `scan_cut`: why the scan ended before all were read. `inspection_limit`: 16 reads. `batch_full` and `clock`: see [the overtake](#the-overtake). Else `null`.
- `reason`: why no batch opened. `main_red`: on a red base branch no batch opens and nothing is read, also
  for a recovery. `active_not_batchable`: see [before a mark](#before-a-mark). `too_few_ready`: less than two, or for an [overtake](#the-overtake) less than three. `base_unknown`: the listing does not show the base, and
  the first base in the reads of the ready ones is absent or damaged. `solo_turn`: one gets the
  [turn alone](#the-turn-alone). `linger_waiting`: see [the linger window](#linger). `split_suspect_alone`: the failed member of a group goes to the election.
  `gate_refused`: see [the open](#the-open). The [overtake](#the-overtake) has more reasons. A code: this code ended the pass, also after the open, or refused the batch. `null`: a batch opened.

### A parked one with a new head

The scan reads a parked pull request when the [listing](queue-order.md#the-listing) shows another head than the park. A
Renovate hold never counts, and a low one that a deep queue withholds is not read. The park ends only when the read shows this too:

- its `head_sha` is a full SHA and is not the head of the park,
- it has no reason of the table. But a missing CI result, a failed run that is not `red`, or `refresh_first` alone does not keep
  the park: the [election](queue-election.md) reads that one as each other one. With `ci_state` `red` the park stays.

The row is saved without the park, and the pull request is then judged as each other one. When the park stays, the reason is
`parked`, whatever the read shows.

### Low ones in the free places

A [deep queue](queue-order.md#pressure) holds back its low pull requests. When two or more others are ready, the base is known
and nobody gets the [turn alone](#the-turn-alone), low ones can fill the places that are free. The queue reads them in
its order until the group has eight, but at most 10, and no new one after 30 seconds. One that has no reason of the table goes to the end of
`ready`. Each other one stays `low_withheld`. A stop code ends the pass, and there is no decision.

Low ones never count for the two that a batch needs, or for the three of an [overtake](#the-overtake). With less than three, that one reads no low ones. One that the gate refuses leaves alone. When no batch opens, none of them gets the
turn. A group of a failed batch gets no low one.

### The refresh ahead

Some pull requests cannot get a review before a refresh: `refresh_first` is `true`, or the claim is for an older head
(`PR_CLAIM_OUTDATED_HEAD`) while `mergeable` is not `false` and `blocking_reason` is not `PR_REVIEW_CHANGES_REQUESTED`. The scan keeps the first of
these that is not ready and has no `queue_hold`. Nothing else in the read stops the refresh of one with `refresh_first`. A parked one counts
only when the read shows a new head or no head.

The first row that fits decides. After a halt or a [release](#the-release) none of them applies.

| After the [open](#the-open) | Effect |
| --- | --- |
| the gate refused the first one of the group that the queue asked for first, with `PR_REVIEW_NOT_APPROVED`, and one more read shows a [successful run on an older base](queue-evidence.md#functions) | [`refresh`](executor-operations.md#a-refresh) for this one: only a new base cures its approval |
| a batch opened, or an [overtake](#the-overtake) opened none in its last row | `refresh` for the one that the scan kept |
| no batch opened, no pull request is active, the one that was first has the priority high now, and the kept one is before it in the queue | The kept one gets the priority high too. The election still takes the one that is more ready |

One turn makes one refresh at most, together with the one of the [active pull request](queue-active.md#the-refresh) and of a [waiting claim](#the-claim-of-a-waiting-one). It counts
before the call, whatever comes of it. So the active one can wait for the next turn.

[Before a mark](#before-a-mark), the first one of the group is the owed one when it is ready, and else the active one. So with an owed one
that is ready, this refresh is never for the active one, although the active one has the turn. When the active one is refreshed and no batch
opens, its mark follows in the same turn. A refused refresh of an outdated claim can park it while it stays active, and the mark still follows.

A refusal or an error is only logged, except of a stop code, which ends the pass, and damaged queue state. The next scan
can ask again. For an outdated claim, `PR_REFRESH_NOT_ELIGIBLE` and `PR_CLAIM_UNAVAILABLE` park the pull request as
`claim_unavailable`: its author must renew the claim. An answer with `ok` `true` that changes nothing gives a new refresh in
each such turn. A `renovate_hold` in the read does not stop the refresh, and a [consent](queue-holds.md#consent) does not move
with it: the next run asks if it still covers the head.

### The claim of a waiting one

An active pull request or a batch can keep the turn for a long time. An outdated claim behind it would be found only
later. So with `coalesce`, `repair_row` in `merge_guard/queue_coalesce.py` runs after the step of the active pull request, also after a halt or a wait.
It reads one waiting pull request in each turn, as the scan does. The read is not done when one of these is true:

- there is no active pull request and no batch after the other steps. The next election or scan reads the queue,
- the refresh of the turn is used, or a stop code ended the pass,
- the listing cannot show the branches, or the turn is only for a [recovery](queue-election.md#a-red-base-branch),
- nobody waits. The active one, the staging pull request, a member of the batch, a number in `pending_splits`, a draft, one that is held, parked or `low_withheld`, and one with no turn in this run do not count.

The turns go round by number: the next one is the lowest number above `review_ahead` of the [state](queue-state.md), else the lowest
of all. `review_ahead` then gets this number, whatever the read shows. The priority does not count, because a high one that waits would
take each turn. The place is saved with a new park or with the texts, not before the read. A run that is cut off reads the same one
again. A caller must save the row also after a stop code.

A refresh follows only when the read has the claim error `PR_CLAIM_OUTDATED_HEAD` and no `queue_hold`. `refresh_first` alone is not enough.
Without `refresh_first`, `mergeable` `false` or the `blocking_reason` `PR_REVIEW_CHANGES_REQUESTED` stops it too. With `refresh_first` `true`
these two do not count, as in the scan: such a head needs a refresh before any review. No other value of the read stops it, also not
`pr_state` or `renovate_hold`. So the gate must refuse a pull request that is closed or merged. The park and the consent are as for the
[refresh ahead](#the-refresh-ahead). An answer with `ok` `true` that changes nothing gives a new refresh each time that the round comes
back to this pull request.

The refresh adds a [result record](queue-rehearsal.md#result-records-and-stop-codes), and an error is one too. The read adds a record only for a stop code. A
stop code ends the pass. The status texts of the same run show a new park.

## The turn alone

After the scan, one pull request can get the turn before a batch, because a batch does not help it. The election reads it
first, with the priority high, and no batch opens. The first row that fits decides:

| The pull request | More conditions |
| --- | --- |
| is high or in `serial_due`, and [its CI failed](#failed-ci) | It is no suspect and not parked, and no other high one goes [before it](#the-open) |
| is high or in `serial_due`, is `isolated`, and is approved with batch-ready CI | It is no suspect and not parked, and no other high one goes [before it](#the-open) |
| is in `serial_due`, and no other one is ready | It is high, or no high one goes before it |
| is the first high one of `ready` | Two or more are ready, and it can merge now |
| is in `serial_due` and in `ready` | Two or more are ready, and it can merge now |

"It can merge now" is one read with `inspect`: `merge_eligible` is `true`, and it needs no
[mark](queue-evidence.md#functions). An answer of `inspect_batch_candidate` never shows this. When the scan shows that the owed one
needs a mark, this read is not done, unless it is the first high one. A stop code halts.

This turn is no permission: the election and the merge step check the evidence as for each other one.

## Linger

With `QueueRules.linger_seconds > 0` (default `0`), `coalesce` only holds a ready batch when `2 <= len(ready) < 8`, `serial_due` is not in `ready`, no ready PR is `high`, and `left_out` has a warm PR (`not_approved` with batch-ready CI, or non-failed `ci_not_green` with `pending`, `CI_RUN_IN_PROGRESS` or `CI_RUN_QUEUED`; other reasons like `isolated` are excluded). `linger_since` is saved once without extending (`reason`: `linger_waiting`, turn ends while `0 <= now - linger_since < linger_seconds`) and cleared on expiry, `now < linger_since`, `solo_turn`, missing base, failed guard, `batching == "off"`, open batch, `recovery_only`, or `batch_open`.

## Before a mark

A mark starts a full CI run for one pull request. With `coalesce`, the queue first tries to put the active one in a batch
that opens now. It does this at each point of the [mark](queue-active.md#the-mark), and for a suspect that
[needs its full run](queue-active.md#the-merge). `before_mark` in `merge_guard/queue_coalesce.py` uses the read of that point. The
first row that fits decides:

| The active pull request | Effect |
| --- | --- |
| is on a [red base branch](queue-election.md#a-red-base-branch), where only a recovery is active | No batch: `main_red` |
| is not in the listing or could not be read, is a draft, has a hold, is parked or `low_withheld` (but not a suspect), or has a reason of the [scan](#the-scan) in this read | No batch: `active_not_batchable` |
| is there with a staging pull request that no record names | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| is a suspect | [Open](#the-open) a batch of this one alone, with no scan |
| is any other one | [Scan](#the-scan). It is ready and is not read again, but counts as one of the 16 reads. Nobody gets the [turn alone](#the-turn-alone). With two or more ready ones, open a batch, also with [low ones](#low-ones-in-the-free-places) and a [refresh ahead](#the-refresh-ahead) |

The active one has the turn, also when an owed one is first in the batch. So the [rows of a refusal](#the-open) for the first
member apply to the active one and to no other. The [refresh ahead](#the-refresh-ahead) has its own rule. When the batch opens, the active record ends. Then, and after a halt, nothing is marked or
merged in this turn. An unknown outcome ends the pass. In each other case the mark follows, or the record
`SUSPECT_NEEDS_FULL_RUN` for a suspect that needs no mark.

A batch that this turn aborted is still in the listing, so it counts as one that no record names. Then the turn halts, and the
next run goes on. No person must act.

In a turn that looked for a batch before the election, the first read does not look again.

## The overtake

An active pull request can wait a long time while others are ready. `overtake_row` in `merge_guard/queue_coalesce.py` runs after
the [active step](queue-active.md). With `coalesce` it can open a batch that passes the active one. It uses the read of that step.
It does nothing when no pull request is active, or after the end of the turn. The first row that fits decides. All but the last give the `reason`:

| The active pull request | Effect |
| --- | --- |
| could not be read | Nothing: `active_unreadable` |
| is on a [red base branch](queue-election.md#a-red-base-branch) | Nothing: `main_red` |
| does not wait for CI, for a review or after a refused merge; or the queue looked for a batch before the election of this turn; or the base in the listing is absent; or a staging pull request is there | Nothing: `no_overtake`, or the reason of the earlier try |
| got its mark in this turn | Nothing: `candidate_marked` |
| is a merge candidate: its full CI run would be lost | `full_run_active`. No batch, but see [the release](#the-release) |
| had such a scan less than 300 seconds ago | Nothing: `scan_throttled` |
| is in `serial_due`, or is a suspect | `active_owed` or `active_suspect`. No batch, but see [the release](#the-release) |
| waits while `serial_due` names another one | One read of that one. A `serial_due` that the [clean-up](#the-clean-up) would drop goes first and does not count. A requested change removes `serial_due`, and the queue goes on. Else `debt`: no batch, but see [the release](#the-release) |
| is any other one | [Scan](#the-scan), and [open](#the-open) a batch when three or more others are ready |

A try [before a mark](#before-a-mark) does not count: when the gate refused that mark and the pull request still waits, the queue scans again.

`scanned` in the [active record](queue-state.md#active) gets the time before the first read and is saved, so a run that stops in the scan
counts too. The active one is not read again and is in no list of the decision. The scan ends at 16 reads, at eight ready ones, or before the first read
that would start after 60 seconds. Nobody gets the [turn alone](#the-turn-alone).

When the batch opens, the active record ends and `serial_due` gets its number. So the active one is the first in the next batch when it is ready.
The refusals of [the open](#the-open) have these differences:

- Each member that a refusal names leaves the group. When less than three are left, no batch opens: `too_few_ready`.
- A refusal without a name does not end the turn of the active one. The result with the code is on it.
- No refusal gives another pull request the turn or the priority high. Only [the release](#the-release) can do this after it.

## The release

The queue starts no review. So a pull request that nobody reviews could keep the turn with no end. With `coalesce` it loses the turn
when all of these are true:

- It waits for a review, and 3600 seconds passed since the start of its CI wait or the last change of its run state.
- [The overtake](#the-overtake) got to its scan, no batch opened, and the turn did not end (an integrity stop, a shared fault or a moved base ends it; a nameless refusal at the open logs `batch_halted` but leaves the turn open). A row there with a link to this section scans
  too when the pull request waited so long.
- As a merge candidate it has `ci_state` `green` and the full profile in `ci_accepted_profile`.
- The scan found a ready one that is no suspect and not low, that the gate did not refuse in this turn, and that the prepare step could read.
  When the active one has the priority high, the ready one is high too, or one more read of it shows that it can [merge now](#the-turn-alone).
  The queue tries the ready ones in order. A stop code of such a read halts.
- [`review_attempt`](executor-operations.md#what-each-operation-does) does not show that a review runs. An absent operation counts as no
  review. A configured stop code halts the pass. After `recovery_action` `wait` or any other refusal or error, the pull request keeps the turn.

The release is no park. The active record ends, and the one that was found gets the priority high in `turn.priorities` and moves to the front of `numbers` for a caller that runs another election on the same turn. That priority boost is in memory only and is not saved in the state row. With `--marks-candidates`, the mark of a merge candidate waits in `clear_candidates`. `serial_due` stays. The [rehearsal](queue-rehearsal.md#the-steps) runs `run_turns` and re-elects within the same run using that in-memory priority boost, while a later separate run reads the listing priorities again and can re-elect the released pull request.

Known risk: an adapter without `review_attempt` cannot show that a review runs. Then a slow review does not stop the release.

## The open

`merge_guard/queue_coalesce.py` asks for one batch with `batch_open`, for a [group](#the-groups-of-a-failed-batch) or
when the scan gives no `reason` and nobody gets the turn alone. It sends the first eight ready ones, in their order, and
the base. The first of all has the turn. For an [overtake](#the-overtake) three must be ready, the active one keeps the turn, and other rules apply to a refusal. [Low ones](#low-ones-in-the-free-places) are the last, and "others" and "left" below do not count them.

After `ok` `true` the record is saved before anything else happens. The turn ends, with at most one [refresh ahead](#the-refresh-ahead). When the one with the
turn is not in the batch, `serial_due` gets its number, but an older `serial_due` stays. So it is the first in the
next batch. For a normal batch from a scan, when a ready `isolated` pull request stands ahead of the first member in
queue order, `serial_due` gets its number too (keeping any older `serial_due`), so it takes a solo turn next without starving.

The queue checks the answer first: the base and the members, in their order, are those that it asked for, `pr` is
not in the listing, and each value has the form of the [state](queue-state.md#batch-and-member). A wrong answer, or an
error that is not `OperationRefused`, is an unknown outcome: the batch can exist. The pass ends and the row stays as
it was. When the staging pull request is there, the next run halts with `BATCH_ORPHAN_UNTRUSTED` until a person
closes it. The queue never adopts it.

A refusal names a member in `conflicting_pr` for `BATCH_MERGE_CONFLICT`, and in `member_pr` for any other code. The
first row that fits decides:

| The refusal | Effect |
| --- | --- |
| a [stop code](queue-rehearsal.md#result-records-and-stop-codes), `EXPECTED_REFS_CHANGED`, `CI_API_UNAVAILABLE`, `COMMAND_TIMEOUT`, `COMMAND_UNAVAILABLE`, `FORGE_UNAVAILABLE`, `GATE_LOCK_BUSY`, `ORIGIN_MAIN_INVALID`, `REMOTE_HEAD_FAILED` | Halt with the code. No member leaves, also when the code has a name. After a code that is no stop code, a group goes to the end of `pending_splits` |
| `STAGING_BATCH_DISABLED` | The election |
| no name, or a name that is not in the group | A result with the code on the one with the turn. Then the election reads that one first, with the priority high |
| the first member of a [group](#the-groups-of-a-failed-batch) | The election reads it first, with the priority high |
| the first of another batch, but not with `PR_REVIEW_NOT_APPROVED`, when less than two others are left or `serial_due` is set, and no high one goes before it | The election reads it first, with the priority high |
| any other member, also each low one | It leaves the group, and the queue asks again. When less than two are left, the election reads the last one with the priority high. For a group, one that is left still gets its batch |

"It leaves the group" is only for this batch: `pending_splits` stays. When a group gets no batch and there
is no halt, the election reads its first ready member first, with the priority high, and `serial_due` gets that number. An
older `serial_due` stays.

A high one goes before another one when it can still land: it is ready, or waits for CI or a review. The
queue reads the high ones again for this, and a stop code of such a read halts. A ready or refused one that is high
itself waits for nobody.

A hold, a draft or a park counts when the listing or the row shows it. When only this new read shows a hold, or that the
pull request is a draft, closed or merged, that high one still goes first in this run. This changes only the order: the
election checks the same evidence, and no pull request merges by it.

Known risk: a refusal does not prove that nothing was written. After `PUBLISH_PUSH_FAILED` or `PR_CREATE_FAILED` a
branch or a staging pull request can stay, and the election can merge one pull request alone in the same turn. That
merge has its own evidence. The queue never merges the staging pull request that is left: the next run in a free
turn halts at it. It does not see a branch without a pull request.

## The abort

`batch_abort` gets the number, the branch and the head of the record, never a value of a read.
Only `ok` `true` clears the record. Then the turn goes on in the same run.

A refusal keeps the record and halts. The code of the halt is the code of the refusal, or
`BATCH_ORPHAN_UNTRUSTED` for `BATCH_OWNERSHIP_UNPROVEN`. One refusal is different: `BATCH_OWNERSHIP_UNPROVEN`
for a `closed` one does not halt. It clears the record and the turn goes on, because the branch belongs to another
writer. After any other error of `batch_abort` or `batch_merge` the outcome is unknown: the pass ends and
the record stays.

## Results and log

A code that a later pass cannot end alone is also in `error` of the summary, and so is a fault of the forge,
git or the lock at the [open](#the-open). The log has `batch_halted` with the code (and with
`http_status`, when the refused write or read of the staging pull request has one), `batch_ci_run` with a new
run, `serial_due_dropped` with the reason (also `changes_requested`), and `batch_aborted` with the reason
`closed`, `main_moved`, `base_mismatch`, `rebuild:CODE`, `merge_refused:CODE`, `red_ci`, `ci_stalled` or
`rerun_refused:CODE`. `batch_opened` has the members, and in `passed` the active one that it passed. `batch_fallback` says why the election got the turn: `disabled`, `head_pr_rejected` when the one
with the turn was refused last or left the group, else `insufficient_members`. For an [overtake](#the-overtake) it is `batch_skipped`, with `disabled` or `insufficient_members`. All three have the refused members
in `dropped`. `batch_scan_cut` says that a scan ended after 60 seconds, with the number of reads and of ready ones. A [release](#the-release) is a text line. A halt at the open has the name of the refusal. An abort that leaves the branch is a warning,
because no later pass removes it.

`park_released` has the reason and the two heads of a park that [ended early](#a-parked-one-with-a-new-head).
`refresh_ahead` has the `point` (`after_batch`, `refused`, `overtake` when no batch passed the active one, or `queued` for a [waiting claim](#the-claim-of-a-waiting-one)), the old head, the base, the `head` of the answer, and the `code` or `null`.

`batch_rerun` says that a rerun started. After the abort of a [red or slow batch](#a-red-or-slow-batch) comes one of these
warnings: `batch_bisected` with the two groups, `suspect_red` with the count, `batch_parked`, or `suspect_requeued` when
nothing counted. `split_dropped` names a group over the limit.

`batch_merged` has the lists of the answer. It is a warning with `tree_tested` `false`, and with
`cleanup_incomplete`: the answer skips a member, or does not show that each one is closed and its branch deleted.
