# Holds of the merge executor

`merge_guard/queue_holds.py` parks the pull requests that a label holds. It is a library,
and the [rehearsal](queue-rehearsal.md) runs it in its prepare step. No merge mode uses it
yet, and the interface can still change. Nothing here permits a merge.

The [queue order](queue-order.md#holds) says which label gives which hold. The parks and
the consents are in the [queue state](queue-state.md#repository-row).

## What a hold parks

Each listed pull request with a hold is parked with the reason of the hold.

- The active pull request loses its place. The park keeps its head, base and run. With
  marked candidates, its mark waits in `clear_candidates`.
- Any other one is read first, and the park has the head of that read.
- A new park adds a result record. Its `reason` is the hold in upper case.
- A park for another hold takes the new reason. But unread labels do not replace a Renovate
  hold. A park that is no hold, for example `conflict`, keeps its reason.

## When a hold ends

| Park reason | It ends when the listing shows |
| --- | --- |
| `author_hold`, `hold_labels_unknown` | no hold |
| `renovate_labels_unknown` | a Renovate pull request with no hold. No consent is recorded |
| `renovate_major`, `renovate_premerge` | a Renovate pull request with no hold. This is a consent |
| `renovate_consent_missing` | never by itself: add `major` or `premerge` and remove it again. An [author hold](#consent) replaces this reason too |

For the `renovate_` reasons the table is for a pull request with no recorded consent. With
one, the rules of [Consent](#consent) decide.

The listing can miss that a pull request is from Renovate. Then its Renovate hold stays.

## Consent

To remove the label `major` or `premerge` is to consent to one head: the head at the first
pass without the label. The log line names `hold_removed_by` of the `inspect` answer.

This is a consent only when the park still has the reason `renovate_major` or
`renovate_premerge`. An author hold replaces that reason, also the reason
`renovate_consent_missing`. When the Renovate label and the author hold are both gone, the
park ends and no consent is recorded. To consent, remove the author hold first. A pass must
then see `major` or `premerge` before you remove it.

Each later pass compares the head of a consent:

- **Same head**: the consent stays, and a Renovate hold park ends.
- **The head of a [refresh](queue-active.md#the-refresh) of the active one** by the queue: the consent moved to it with
  the refresh, when the gate proved that head. This is then the same head.
- **Another head**: `consent_preserved` of [the gate](executor-operations.md) decides. With
  `True`, the consent moves to the new head. Else the pull request is parked again with the
  hold reason and the code `RENOVATE_CONSENT_STALE`, and a result record says so. Each head
  gets one try. An unpark allows one more try, and so does an author hold that ends, but
  neither is a consent.

A malformed SHA, or a refusal of the gate with `OperationRefused`, whatever its code, proves
nothing and counts as `False`. Another error of the adapter ends the pass.

A new `major` or `premerge` label withdraws the consent. This is also true when the pull
request has an author hold too, or has no turn in this pass. To consent to a new head, add
the label and remove it again. An author hold alone does not withdraw a consent.

## What could not be read

- **Unread labels** hold the pull request. They do not withdraw a consent.
- **An unread pull request** adds a result record with the code of the read, or
  `INSPECT_FAILED`. It gets no turn in this pass, and it loses the active place. A park and
  a consent stay as they are. If it has a new `major` or `premerge` label, it is parked all
  the same, with the head of the last consent or 40 zeros.
- **A held pull request that reads as `merged` or `closed`** without a valid head and base gets
  no park and no turn. A `major` or `premerge` label still withdraws a consent.
- **A consent whose pull request does not show as Renovate** stays, but the pull request
  gets no turn in this pass.

A [stop code](queue-rehearsal.md#result-records-and-stop-codes) of a read ends the step at
once.

After a step that did not stop, `RepositoryTurn.queued` has the order of the next selection,
and `RepositoryTurn.skipped` the pull requests with no turn in this pass.
