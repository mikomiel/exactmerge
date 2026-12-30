# The guard and the start of a pass

A pass is one run of a merge queue over its repositories. `merge_guard/queue_guard.py` can hold a
pass before each write but the status texts. It also starts a pass.
Only the [rehearsal](queue-rehearsal.md#the-answers-file) runs it, and the interface can still change.

## The guard

The guard is a function without arguments that the caller gives. There is none by default. It returns
`None`, or `(reason, detail)` when the queue must wait. The reason is a code of the caller, and
the detail is a text for a person. The queue does not know what the caller waits for.

`check_guard(guard, state, save, clock)` asks it once. When the guard holds:

1. After the start of the pass, `last_pass` gets the time of the host.
2. The [state](queue-state.md) is saved as it is, with each change from before the hold.
   One change comes before its write: `refreshed` of a [repair](queue-active.md#the-refresh). A hold before that
   refresh uses the one repair of this head, and the next pass parks the pull request.
3. `PassYield` ends the pass, with `reason` and `detail`.

Ask the guard before the start of the pass too, and then without `clock`: `last_pass` stays, so the next
pass still finds the whole gap.

`GuardedOperations(gate, check)` calls `check` before each of these [operations](executor-operations.md):
`refresh`, `merge`, `mark_candidate`, `rerun_lost`, `rerun_lost_main`, `batch_open`, `batch_merge`,
`batch_abort` and `inspect_batch_candidate`. The last one is a read, but a batch can need many of them, and
the caller must not wait for all. An operation that this page does not name is guarded too. These are not:
`candidates`, `inspect`, `consent_preserved`, `review_attempt` and `queue_status`. The first four write nothing.
The last one publishes only texts.

Give it the [checked wrapper](executor-operations.md) as `gate`. The check comes first, so the guard is also asked
before an operation that the adapter does not offer.

`PassYield` is a `QueueStateError`. Each step of the queue lets that error pass, so no operation follows a hold, and
no text is published. A state that cannot be saved raises its own [code](queue-state.md#error-codes), which ends the
pass in the same way.

An error of the guard itself is no hold. The write before which it came is not made, and the step treats the error as
an error of that operation. Before a batch write, or a rerun for a batch, it ends the pass. Before any other operation
the pass goes on, and the guard is asked again before the next one. The error can have an effect: a pull request whose
rerun was not asked for is parked. So catch each error in the guard, and return a reason when the queue must wait.

## The start of a pass

`enter_pass(state, repositories, clock, now)` changes the state and returns the repositories in the order of
their turns. It saves nothing: the first save of the pass, or a hold, does.

1. **The gap** is the time of the host (`clock`) minus `last_pass`. A gap of more than 300 seconds says that no queue was
   running. That time is no waiting, so each stored time from which a wait counts moves forward by the gap:
   `wait_since`, `scanned`, and the time in `ci_missing`, `unmergeable` and `progress`, for the active pull request
   and the batch, `since` of each park, and `linger_since` of each repository row. No time moves past `now`, the clock that the waits are read with. A
   time that is later already stays. Without `last_pass`, or when the clock went back, nothing moves.
   So start each pass at most 300 seconds after `last_pass`. When each gap is longer, only the time in a pass counts
   as waiting, and a wait limit, such as the one for CI, can expire very late or never.
2. **`last_pass`** gets the time of the host. The end of a pass that read a listing
   writes it again, and so does a hold in a pass.
3. **The order** starts at `cursor`, and `cursor` moves to the next repository. So each one is first in its turn.
