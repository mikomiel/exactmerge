# The batch of the merge executor

A batch lands several pull requests together through one staging pull request.
`merge_guard/queue_batch.py` follows the `batch` that the [state](queue-state.md#batch-and-member)
of a repository records. Only the [rehearsal](queue-rehearsal.md) runs it, and the interface can
still change. The step opens and merges no batch. The
[batch preview](cli.md#the-batch-preview) is another function.

**Do not use batching outside the rehearsal yet.** The rules that stop a member of a failed batch
from a merge on weak evidence are not here.

## The option

`TurnRules.batching` has one of these values. Any other value is refused at the start.

| Value | Meaning |
| --- | --- |
| `off` | The default. A recorded batch is followed |
| `drain` | Also, a staging pull request without a record stops the queue |
| `coalesce` | As `drain`. A later release then opens batches |

## The rules

The first rule that fits decides. "Halt" and "wait" keep the record and end the turn: no pull
request is elected, followed, refreshed, marked or merged. The status texts are still published.

| The step sees | Effect |
| --- | --- |
| `off` and no batch | Nothing |
| [branches](queue-order.md#the-listing) that the listing cannot show | Halt with `BATCH_LISTING_UNREADABLE`, on the staging pull request or on number 0 |
| no batch, and an active pull request | Nothing |
| a staging pull request that does not have the number and the branch of the record | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| no batch | Nothing |
| a failed `inspect` of the staging pull request | Halt with its code |
| `merged` | Wait. With another head: halt with `BATCH_ORPHAN_UNTRUSTED` |
| `closed` | Abort, to remove what is left |
| a `pr_state` other than `open` and `draft`, or no place in the listing | Halt with `PR_STATE_UNKNOWN` |
| `queue_hold` | Halt with `BATCH_HELD` |
| a base branch that moved: `main_head_sha` is not the recorded base | Abort |
| another head | Halt with `BATCH_ORPHAN_UNTRUSTED` |
| another `base_sha` | Abort |
| all else | Wait |

A batch thus comes before an active pull request in the same row. To end an orphan, a person closes
that pull request. "Wait" has the result `BATCH_WAIT`. The step does not read the CI run yet, so a
batch that is green, red, too slow or merged waits with no time limit.

## The abort

`batch_abort` is the only write. It gets the number, the branch and the head of the record, never a
value of a read. Only `ok` `true` clears the record. Then the turn goes on in the same run.

A refusal keeps the record and halts with its code. `BATCH_OWNERSHIP_UNPROVEN` halts with
`BATCH_ORPHAN_UNTRUSTED`, but it clears the record of a `closed` one: the branch belongs to another
writer. After any other error the outcome is unknown: the pass ends and the record stays.

## Results and log

A code that a later pass cannot end alone is also in `error` of the summary. The log has
`batch_halted` with the code, and `batch_aborted` with the reason `closed`, `main_moved` or
`base_mismatch`. An abort that leaves the branch is a warning, because no later pass removes it.
