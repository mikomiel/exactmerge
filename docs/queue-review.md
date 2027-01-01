# Review before the turn

`exactmerge/queue_review.py` says which waiting pull request can get a review before its
turn, and over which base. It is a library with one read-only command. It starts no review,
and no merge mode uses it yet. A base permits no merge: the gate checks each pull request again.

## The order

`review_order(row, facts, numbers)` gives two lists. The caller reads the first one in its order.

1. The active pull request comes first. Without one, the owner of the owed turn (`serial_due`) does.
2. The others follow from just after the number in `review_ahead`, inside each
   [effective priority](queue-order.md#slots). The function reads that number and does not change it.

The second list has the low ones that a [deep queue](queue-order.md#pressure) withholds, in
the same order. Give them a review only when the first list needs none. The active one and the
owner of the owed turn are never withheld.

These are in no list: a staging pull request, a draft, one with a hold in the listing, and one
with a park that is a hold or that belongs to the `operator`
([owners](queue-state.md#owner-of-a-park)). When the listing cannot show which are staging,
both lists are empty.

## The base

`review_target(rules, row, facts, pr, inspected)` gives a base and no reason, or no base and a
reason. Call it only for one from the order, with a successful answer of `inspect`. A list or an
object where a text is expected can raise `TypeError`. The first row that fits wins.

| Reason, or the base | When |
| --- | --- |
| `pr_draft`, `pr_closed`, `pr_merged` | `pr_state` says so |
| `held` | `queue_hold`, or a known `renovate_hold` |
| `head_unknown` | `head_sha` is absent or no SHA |
| `consent_stale` | the recorded consent is for another head |
| `consent_missing` | no consent is recorded, and `label_history` has a hold label or is damaged. An absent one does not stop a review. It stops the [active one](queue-active.md#the-verdict) from Renovate |
| `claim_error:CODE` | the claim has one of the four [claim errors](queue-parks.md#early-release) |
| `approved` | the head has an exact-base approval, or an older-base delegated approval while a refresh or candidate mark is due |
| `not_mergeable` | `mergeable` is `false` |
| the base `agent_comment_review_base` | parked as `changes_requested`, with [comments due](#comments-due), and the `blocking_reason` is `PR_REVIEW_CHANGES_REQUESTED` or the head is still the parked one |
| `parked` | the [early release](queue-parks.md#early-release) does not prove that the park is over |
| the base `agent_comment_review_base` | `blocking_reason` is `PR_REVIEW_CHANGES_REQUESTED`, with comments due |
| `changes_requested` | `blocking_reason` is `PR_REVIEW_CHANGES_REQUESTED` |
| `refresh_first` | `refresh_first` is `true` |
| `PR_BASE_STALE`, `PR_BASE_UNVERIFIED` | `blocking_reason` says so: a refresh comes first |
| `needs_full_run` | the repository marks candidates, this one has no mark, `ci_required_profile` is the full profile, and no CI is accepted. Not for `CI_RUN_QUEUED` or `CI_RUN_IN_PROGRESS` |
| the `blocking_reason`, or `ci_not_green` | no CI is accepted, and no successful run is on an older base |
| `base_unknown` | the base of the next two rows is no SHA |
| the base `base_sha` | `ci_state` is `green` |
| the base `recorded_base_sha` | a review accepts CI that is not green, or a successful run is on an older base |

Only the `blocking_reason` shows a requested change here, as in the [turn](queue-active.md). `review_state` and
`latest_delegated_review_state` alone do not. So the gate must give `PR_REVIEW_CHANGES_REQUESTED` for each requested change.

When the gate could not decide the CI evidence, `ci_evidence_unknown:REASON` replaces
`needs_full_run`, the `blocking_reason` and `ci_not_green`.

The reasons are not refusal codes. `ci_required_profile` is the profile that the gate wants for
this head. The other keys are on the pages of the [CI evidence](queue-evidence.md#the-answer),
the [parks](queue-parks.md#more-keys-of-the-answer) and the [active pull request](queue-active.md).

### Comments due

New agent comments ask for another review of a requested change:

- `agent_comments_pending` is `true`, and `agent_comment_review_base` is a SHA;
- the pull request is not from Renovate;
- the head has no failed run, and its CI is green or a review accepts it.

The function does not compare this base with `refresh_first` or with the codes `PR_BASE_STALE`
and `PR_BASE_UNVERIFIED`. So the caller must give it only when the head contains it.

## The command

```sh
python3 -m exactmerge.queue_review --state PATH --repository NAME [...] --from NAME \
    --operator LOGIN --listing FILE --pr N --inspected FILE [--marks-candidates]
```

The files and names are those of [the queue order](queue-order.md#the-command) and
[the parks](queue-parks.md#the-command). Only one of the two files can be `-`.
The command takes the pull requests of the listing in the order of their numbers.
`--marks-candidates` says that CI runs in full only on a marked merge candidate.

The output is `{"from", "order", "withheld", "pr", "base", "reason"}`. The reason is
`not_in_order` when `N` is in no list. The command reads the state without a lock and writes nothing.

The exit code is 0. On a refusal it is 2, the output is `{"error": CODE}` and standard error
has `exactmerge_refused: CODE`. The codes are those of the [queue state](queue-state.md#error-codes),
`queue_listing_unusable` and `queue_inspection_unusable`
([reasons.md](reasons.md#merge-executor-operations)). A wrong argument also gives 2, with a
usage message and no JSON.
