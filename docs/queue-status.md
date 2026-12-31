# Queue status

`merge_guard/queue_status.py` gives each pull request of a merge queue one line of text,
and publishes it with [`queue_status`](executor-operations.md#what-each-operation-does).
The text is information only. It permits no merge. No merge mode uses the queue yet, and
the interface can still change.

## The text

```text
queue=STATE reason=REASON owner=OWNER pos=N
```

| `queue` | `reason` | `owner` | `pos` | When |
| --- | --- | --- | --- | --- |
| `active` | why it is still active, or `-` | `queue` | `1` | it has the turn |
| `eligible` | a known reason, else `-` | `queue` | its place | it waits for a turn |
| `parked` | the park reason | [who must act](queue-state.md#owner-of-a-park) | `-` | it is parked |
| `held` | `deploy_in_progress` | `operator` | `-` | a deploy hold stops every pass |
| `done` | `-` | `-` | `-` | it left the queue |

`queue_status.py` has the fixed texts of the last two rows as `QUEUE_HELD` and
`QUEUE_DONE`. Only a multi-repository pass of the [rehearsal](queue-rehearsal.md#multi-repository-pass)
with `waiting_reasons` gives `held`. A member of an open [batch](queue-batch.md) gets
the eligible reason `batch_waiting` (`queue=eligible reason=batch_waiting owner=queue pos=N`);
other eligible pull requests get `-` unless a caller passes `eligible_reasons`.

A consent that was given for another head shows the reason `renovate_consent_stale`. The
text then ends with `consented=SHA hold=LABEL`.

A `ci_failed` park with a positive integer run ID ends with `run=ID`:
`queue=parked reason=ci_failed owner=author pos=- run=7`. Without such an ID the text has
no suffix.

## Deploy hold

A hold changes the text of an unparked pull request, and of a park that the queue owns, to
`QUEUE_HELD`. A `ci_failed` park with `run=ID` keeps its text and head and gets
`held=deploy_in_progress` after the run:
`queue=parked reason=ci_failed owner=author pos=- run=7 held=deploy_in_progress`.
Each other park of the author or the operator keeps its text.

Both `QUEUE_HELD` and a text with `held=deploy_in_progress` are held texts. A new hold, or one
with an unproven write, writes them again, also when `published` already has them. An unproven
write keeps their record, and the first later pass that releases the hold writes the normal
text over them.

## Positions

The active pull request is first. Eligible ones follow in the
[queue order](queue-order.md). A parked one has no position and takes none. A staging
pull request of a batch gets no new `held`, `eligible` or `active` text, in normal passes,
deploy holds and hold release. A record that it already has ends with `done`, as
[Publishing](#publishing) describes. Once a batch ends, a member that remains open and
unparked returns to `-`; one that left the queue gets `done`.

## Heads

Each text goes with a head or with none. A parked pull request has the head of its park:
the text is true for that head only. A [hold](queue-parks.md) stays on every head, so it
names none, as `active` and `eligible` do.

`queue_status` gets each new text as `(description, head)`, with `None` for no head. A
published pair has the other order: `[head, description]`.

## Publishing

The row keeps the proven `[head, text]` pairs in `published`, and each `queue=done` that is
not proven yet. `queue_status` gets them, so that the adapter can leave an unchanged text
alone. The list below names the exception.

A pull request with a record and no new text left the queue, unless the caller retains it.
It gets `queue=done` on the head of its record. The adapter writes to that head and does
not read the pull request again: a reused branch can have a newer one. The record is removed
when this write is proven. Until then each pass writes it again. A batch staging pull
request with a record follows the same rule.

A refused call, an error of the adapter and an unproven write are logged and do not end
the pass. Damaged queue state does. A successful answer must have `published` as an
object. The wrapper does not check this, and an answer without it ends the pass. The
rehearsal refuses such a recorded answer, so there it is only a failed call.

- A refused or failed call changes nothing else in the record.
- From the first try of `queue=done`, the record holds that text, and a retry does not name
  it to the adapter as published. A pull request that comes back then gets its text again.
- A write is unproven when the answer has `None` or nothing for the pull request.
- An unproven write of one pull request leaves no record, so the next pass writes it again.
- An unproven `queue=done` or an unproven write over a held text keeps the record. The
  next pass then knows what to finish or to release.

A caller that shows a hold again does not trust the recorded held pairs, because a
release may be lost.
