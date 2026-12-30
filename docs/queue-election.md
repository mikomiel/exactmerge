# Election of the merge executor

`merge_guard/queue_select.py` gives the free turn of a repository to one pull request. It is
a library, and the [rehearsal](queue-rehearsal.md) runs it after its prepare step. No merge
mode uses it yet, and the interface can still change. An election permits no merge.

It does nothing while the row has an active pull request (unless `select_candidate` runs with
`kept_pr` during preemption), or after a [batch](queue-batch.md#the-rules) or a red base branch ended the turn.

## What it reads

The keys of the [CI evidence](queue-evidence.md#the-answer), the
[parks](queue-parks.md#more-keys-of-the-answer), `pr_state` and `refresh_first`. Only `true`
in `refresh_first` counts: a refresh of the branch comes before its review.

It reads the pull requests in the [order of the queue](queue-order.md#slots), and at most 10
without a park. At most 5 of these in one priority are from Renovate, while others without a
park, that are not drafts in the listing, wait in that priority. A failed read does not count in
these numbers. But one election reads at most 20 without a park in all, also with the failed
ones; so 20 failed reads at the front hold back the pull requests behind them.

A draft of the [listing](queue-order.md#the-listing) that has no park and is not active is not
read and does not count: when the scan comes to it, it leaves the queue.

The scan ends before a lower priority when it has a candidate. After the gate
[refused a batch](queue-batch.md#the-open), or for a [turn alone](queue-batch.md#the-turn-alone) or a failed
[group](queue-batch.md#the-groups-of-a-failed-batch), one pull request can have the priority high for this election only.

## What cannot win

The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| a failure | A result record with the code. No turn in this pass. A stop code ends the pass |
| a stop code in `blocking_reason` | A result record with the code. Ends the pass at once without releasing any park or flushing candidate clears |
| a damaged `renovate_hold` (`list` or `dict`) | A `CANDIDATE_ERROR:TypeError` result record. No turn in this pass; keeps any existing park |
| a park that [did not change](queue-parks.md) | It stays parked and in the queue, also as a draft: a change to a draft and back must not end a park. A closed or merged one leaves with the next listing. A hold park is not read |
| `draft`, `closed` or `merged` | It leaves the queue, and its park is removed. If it is active, `active` is cleared and its mark clear is queued |
| `queue_hold` or a `renovate_hold` | Parked for the hold. A `renovate_major` or `renovate_premerge` hold withdraws the consent. A `changes_requested` park stays; otherwise it is parked, its mark clear is queued, and if it is active, `active` is cleared |
| `PR_REVIEW_CHANGES_REQUESTED` | See [Requested changes](#requested-changes) |

A label hold of the [listing](queue-holds.md) does not stop a pull request that has another
park: the prepare step keeps that park, and the election does not read the label holds. So
`inspect` must show the hold itself, with `queue_hold` or `renovate_hold`, also when the
listing could not read the labels. Else changed evidence can elect the pull request. The next
run then parks it for the hold.

## A red base branch

This section applies only with the [batch option](queue-batch.md#the-option) `coalesce`. The base
branch is red when [`rerun_lost_main`](executor-operations.md#what-each-operation-does) answers in
this run with `RERUN_NOT_LOST`, `RERUN_LIMIT_REACHED` or `RERUN_STARTED`. It is also red while
`main_rerun_checked` has `RERUN_LIMIT_REACHED` for the `main_head_sha` of the listing. An error, an
absent operation and any other code do not make it red: the queue then works as with a green one.

Only a pull request with a proven [recovery label](queue-order.md#the-recovery-label) can then get
the turn. It needs the same review, CI and holds as on a green base. Those that wait have the
priority high in this election, so their readiness decides.

The turn ends when none waits, and then the election reads no pull request. One that is a draft,
held or parked does not wait. So while no recovery without a park waits, the election does not
read a parked one again, also after a new commit. An [active pull request](queue-active.md)
without the proof loses the turn. The status texts are published in each case.

## Requested changes

The pull request is parked as `changes_requested`, one from Renovate as
`renovate_changes_requested`. When new agent comments ask for another review, one that is not
from Renovate waits with no new park and keeps the park that it has. The queue starts no
review itself. Then [`review_attempt`](executor-operations.md#what-each-operation-does)
decides: with `recovery_action` `operator` it is parked as `review_execution_failed`. A configured stop code
halts the pass instead. Any other refused answer or failed call counts as no review, whatever its code, and is only logged. An absent
operation also counts as no review, and logs nothing. If the parked pull request is active
(when `select_candidate` runs with `kept_pr`), `active` is cleared before its mark clear is flushed.

## Who wins

The first rule that differs decides:

1. The priority, after the slots.
2. The readiness, `tier` in the output. 0: approved with green CI. 1: approved, or
   `refresh_first`. 2: all others.
3. Renovate, while its slot is due.
4. The place in the order.

During preemption, when the best unparked winner is not high-priority (using raised priorities
from the turn), `select_candidate` returns the kept pull request instead if it is ranked; in
either case, a non-high winner does not displace the kept pull request in `run_turns`.

The new active record has the head, base and run of the read. A pull request that is not from
Renovate adds 1 to `agent_streak`. One from Renovate sets it to 0, but not with a failed run. A
normal one adds 1 to `normal_streak` while a low one waits. A low one sets it to 0. A normal
one clears `ticket_streak`. A ticket one adds 1 while a normal one that is not held, a draft
or parked waits (only among recovery pull requests when a red base limits the turn to them).
A park in the round of the election restores these counts. For `ticket_streak`, the listing
priority counts, before any temporary promotion to high during the turn.

## Staging

A staging pull request belongs to a batch. It leaves the turn before the row changes: it gets
no place and no election, and its park or active record is removed. The queue elects nothing
when the listing cannot show the [branches](queue-order.md#the-listing), or while the row has a
`batch`. Beside a `batch`, this staging rule removes only the record of a staging pull
request. With unread branches it removes none. The other
[prepare rules](queue-rehearsal.md#the-steps) still apply.
