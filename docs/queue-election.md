# Election of the merge executor

`merge_guard/queue_select.py` gives the free turn of a repository to one pull request. It is
a library, and the [rehearsal](queue-rehearsal.md) runs it after its prepare step. No merge
mode uses it yet, and the interface can still change. An election permits no merge.

It does nothing while the row has an active pull request, or after a [batch](queue-batch.md#the-rules)
ended the turn.

## What it reads

The keys of the [CI evidence](queue-evidence.md#the-answer), the
[parks](queue-parks.md#more-keys-of-the-answer), `pr_state` and `refresh_first`. Only `true`
in `refresh_first` counts: a refresh of the branch comes before its review.

It reads the pull requests in the [order of the queue](queue-order.md#slots), and at most 10
without a park. At most 5 of these in one priority are from Renovate, while others without a
park wait in that priority. The scan ends before a lower priority when it has a candidate.

## What cannot win

The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| a failure | A result record with the code. No turn in this pass. A stop code ends the pass |
| a park that [did not change](queue-parks.md) | It stays parked and in the queue, also as a draft: a change to a draft and back must not end a park. A closed or merged one leaves with the next listing. A hold park is not read |
| `draft`, `closed` or `merged` | It leaves the queue, and its park is removed |
| `queue_hold` or a `renovate_hold` | Parked for the hold. A `renovate_major` or `renovate_premerge` hold withdraws the consent. A `changes_requested` park stays |
| `PR_REVIEW_CHANGES_REQUESTED` | See [Requested changes](#requested-changes) |

A label hold of the [listing](queue-holds.md) does not stop a pull request that has another
park: the prepare step keeps that park, and the election does not read the label holds. So
`inspect` must show the hold itself, with `queue_hold` or `renovate_hold`, also when the
listing could not read the labels. Else changed evidence can elect the pull request. The next
run then parks it for the hold.

## Requested changes

The pull request is parked as `changes_requested`, one from Renovate as
`renovate_changes_requested`. When new agent comments ask for another review, one that is not
from Renovate waits with no new park and keeps the park that it has. The queue starts no
review itself. Then [`review_attempt`](executor-operations.md#what-each-operation-does)
decides: with `recovery_action` `operator` it is parked as `review_execution_failed`. A refused answer and
a failed call count as no review, whatever their code, and are only logged. An absent
operation also counts as no review, and logs nothing.

## Who wins

The first rule that differs decides:

1. The priority, after the slots.
2. The readiness, `tier` in the output. 0: approved with green CI. 1: approved, or
   `refresh_first`. 2: all others.
3. Renovate, while its slot is due.
4. The place in the order.

The new active record has the head, base and run of the read. A pull request that is not from
Renovate adds 1 to `agent_streak`. One from Renovate sets it to 0, but not with a failed run. A
normal one adds 1 to `normal_streak` while a low one waits. A low one sets it to 0.

## Staging

A staging pull request belongs to a batch. It leaves the turn before the row changes: it gets
no place and no election, and its park or active record is removed. The queue elects nothing
when the listing cannot show the [branches](queue-order.md#the-listing), or while the row has a
`batch`. Beside a `batch`, this staging rule removes only the record of a staging pull
request. With unread branches it removes none. The other
[prepare rules](queue-rehearsal.md#the-steps) still apply.
