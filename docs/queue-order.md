# Queue order of the merge executor

`merge_guard/queue_order.py` reads a listing of open pull requests and says in which order
a merge queue takes them. It is a library with one read-only command. No merge mode uses
it yet, and the interface can still change.

## The listing

The listing is the answer of the [`candidates` operation](executor-operations.md).

| Key | Meaning |
| --- | --- |
| `ok` | `true` for a successful listing |
| `pull_requests` | list of pull request numbers; an absent list is empty |
| `head_refs` | number to head branch |
| `labels` | number to list of label names, or `null` when they could not be read |
| `drafts` | list of the numbers that are drafts |
| `queue_label_events` | number to label name to the newest event, `{actor, added}` |
| `main_head_sha` | SHA of the head of the base branch, 40 lower-case hex digits. Any other value counts as absent |
| `head_shas` | number to the SHA of its head, in the same form. A [batch](queue-batch.md#a-parked-one-with-a-new-head) uses it to see a new head of a parked one. An absent or malformed entry shows no new head |
| `raised_priorities` | optional; number to `"high"` or `"ticket"` from another program |

A number is a text in the keys of an object. A Renovate pull request has a branch that
starts with `renovate/` or the label `renovate`. A staging pull request has a branch that
starts with `mq/main/staging-`; one malformed entry in `head_refs` means that none is known.
Then, and without `head_refs`, the queue [elects nothing](queue-election.md#staging). Give
the branch of each listed pull request: one with no entry counts as not staging. An entry in
`head_refs` counts also when `pull_requests` does not have its number: a
[batch](queue-batch.md#the-rules) stops at a staging pull request that it did not record.

## Priorities

A lower rank comes first.

| Rank | Priority | Comes from |
| --- | --- | --- |
| 0 | high | label `queue/high` that the operator added, or `raised_priorities` |
| 1 | ticket | another program raised the pull request in `raised_priorities`; no label gives it |
| 2 | normal | label `queue/normal`, or no priority label |
| 3 | low | label `queue/low` |

With several priority labels the lowest priority counts. The label `queue/high` counts only
when its newest event is an add by the operator; the case of the login does not matter.
Otherwise the pull request is normal, and it is listed as unverified (no usable event) or
untrusted (another account). A pull request that has `queue/normal` or `queue/low` too is
in neither list, because `queue/high` does not count there.

`raised_priorities` counts only for a pull request that has no priority label
(`queue/high`, `queue/normal` or `queue/low` by default, including an unverified or
untrusted `queue/high`), and is not Renovate, a draft, held or on a staging branch. Any
other value counts for nothing and puts the pull request number in
`priority_raised_ignored` (`ListingFacts.raised_ignored`). A `raised_priorities` value
that is not an object is ignored.

## The recovery label

The recovery label marks a pull request that repairs a [red base branch](queue-election.md#a-red-base-branch).
Its name is `recovery_label` of the queue rules. It has no default, and without a name no pull
request is a recovery. As for `queue/high`, the label counts only when its newest event is an add
by the operator, so `queue_label_events` must have the events of both labels. An absent or damaged
event is no proof. The label does not change the priority in this order.

## Batch linger

`QueueRules.linger_seconds` (default `0`, non-negative integer) configures the optional linger window for `coalesce` (schema and validation; behavior follows separately).

## Holds

| Reason | Cause |
| --- | --- |
| `author_hold` | label `gate/hold` |
| `hold_labels_unknown` | the labels could not be read |
| `renovate_major`, `renovate_premerge` | a Renovate pull request with label `major` or `premerge` |
| `renovate_labels_unknown` | the labels of a Renovate pull request could not be read |

A listing without the key `labels` has no label data and holds nothing.

## Slots

A slot gives a waiting group a turn. The counts are in the [queue state](queue-state.md).

- After 3 selections that are not Renovate (`agent_streak`), Renovate comes first inside
  each priority. Before that it comes after the others of its priority.
- After 5 normal selections (`normal_streak`), low comes before normal.
- After 3 ticket selections in a row (`ticket_streak`), ticket comes after normal. A turn
  with a normal pull request clears `ticket_streak`. A ticket turn adds 1 only while a
  normal pull request that is not held, a draft or parked waits. An opened
  [batch](queue-batch.md#the-open) counts as one turn across its members, replacing any
  election update from the same round. A park in the round of the election restores
  `ticket_streak` to its value before that election. A missing or damaged
  `ticket_streak` counts as 0.

## Pressure

The queue is deep with more than 15 flowing pull requests: not Renovate, staging, draft,
held or parked. A deep queue withholds the low pull requests. It does not withhold them
while the low slot is due, nor the one that `serial_due` names.

A withheld pull request gets no place for a new review, so that reviews go to the others first.
This is no hold and no park. It keeps its place in the order. It can still get its turn, and it
can merge when it is ready. A [batch](queue-batch.md#low-ones-in-the-free-places) can take it when a place is free.

## The command

```sh
python3 -m merge_guard.queue_order --state PATH --repository NAME [...] --from NAME \
    --operator LOGIN --listing FILE
```

`FILE` is the listing as JSON, at most 4 MiB; `-` is standard input. Name every repository
of the state file with `--repository`, and the one of the listing with `--from`.

The output has `from`, `deep`, `order`, `priority_unverified`, `priority_untrusted` and
`priority_raised_ignored`.
Each item of `order` has `pr`, `priority` (the rank), `effective` (the place of that rank
after the slots), `renovate`, `draft`, `hold`, `parked` (both a reason or `null`) and
`withheld`. The command selects nothing: a held, draft, parked or withheld pull request is
still in the list, with its mark. It reads the state without a lock and writes nothing.

The exit code is 0. On a refusal it is 2, the output is `{"error": CODE}` and standard
error has `merge_guard_refused: CODE`. The codes are those of the
[queue state](queue-state.md#error-codes) and `queue_listing_unusable`
([reasons.md](reasons.md#merge-executor-operations)). A wrong argument also gives 2, with a
usage message and no JSON.
