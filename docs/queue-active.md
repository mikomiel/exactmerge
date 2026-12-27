# The active pull request of the merge executor

`merge_guard/queue_active.py` follows the active pull request of a repository. It is a library,
and the [rehearsal](queue-rehearsal.md) runs it after the [election](queue-election.md). No merge
mode uses it yet, and the interface can still change. The step refreshes, marks and merges
nothing. When one of these is next, it keeps the active record and ends. It can ask the gate to
[run lost CI again](#lost-ci).

It does nothing while the row has a `batch`, or when the listing cannot show the
[branches](queue-order.md#the-listing). Then the active record stays as it is, and its times go
on. So no later refresh, mark or merge can follow in that pass.

## What it reads

The keys of the [CI evidence](queue-evidence.md#the-answer) and the
[parks](queue-parks.md#more-keys-of-the-answer), and these. In the pass of an election it uses
the read of the election.

| Key | Type | Meaning |
| --- | --- | --- |
| `adds_nothing` | boolean | The head changes nothing against its base. Give `true` only when this is proven |
| `label_history` | list of texts | Each label that was ever added to the pull request or removed from it |

[`ci_head_sha`](queue-evidence.md#the-answer) is also read, for a head without a run.

A new head or run starts the CI wait again. A read without the run is not a new run.

Give the `blocking_reason` `PR_NOT_MERGEABLE` only with `mergeable` `false`. With `null` or no
value, the pull request waits with no end.

Give a `ci_state` in each answer. With `unavailable` or `no_run`, give the `CI_` code of the cause as
`blocking_reason`, but not `CI_BASE_STALE`. Without such a code the wait can have no end.

## The verdict

The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| a failure | A result record with the code. From 3600 seconds after the start of the CI wait: `INSPECT_STALLED`, parked as `evidence_unavailable`. A stop code never parks |
| `draft`, `closed` or `merged` | It leaves the queue |
| `adds_nothing` `true` | Parked as `already_in_base` |
| CI that is ready for a review, and no approval. Not for `PR_REVIEW_CHANGES_REQUESTED`, `PR_NOT_MERGEABLE` or a `claim_error` of the [four claim codes](queue-parks.md#early-release) | It waits, with no result record. When [`review_attempt`](executor-operations.md#what-each-operation-does) says `operator`, it is parked as `review_execution_failed` |
| `queue_hold` or a `renovate_hold` | Parked for the hold. `renovate_major` and `renovate_premerge` withdraw the consent |
| another head than the one of the [consent](queue-holds.md#consent) | `RENOVATE_CONSENT_STALE`, parked with the reason of the consent |
| from Renovate with no consent, and `major` or `premerge` in `label_history` | Parked as `renovate_consent_missing`. An absent or damaged history has the same effect |
| `PR_REVIEW_CHANGES_REQUESTED` | Read again, then parked as `changes_requested`, from Renovate as `renovate_changes_requested` |
| `PR_NOT_MERGEABLE` | It waits. After 60 seconds with `mergeable` `false` and the same head and base, it is parked as `conflict`. Another value of `mergeable` starts the 60 seconds again |
| a successful run on an older base | It can go on, to a refresh, or to the next checks when a [review comes first](queue-evidence.md#functions) |
| a failed run on an older base | Parked as `ci_failed`, from Renovate as `renovate_ci_failed`. A Renovate branch can go on one time for each head, to a refresh. The label alone is not enough |
| `ci_state` `pending`; or no failed run, and `ci_state` `red`, `CI_API_UNAVAILABLE` or `CI_HEAD_STALE` | It waits, see below |
| all else | It can go on, to the [next checks](#before-a-write) |

A pull request that fits the fourth row thus waits also when it has a hold. The third and fourth rows
come before the holds, but they permit nothing. One that waits for a review never gets to the next
checks, so no refresh, mark or merge can follow.

The wait has a result record with the `blocking_reason`, or `PR_CI_NOT_GREEN`. After 3600 seconds
the record has `CI_STALLED`, and the pull request is parked as `ci_stalled`. The limit is 1200
seconds while no run started and the reason is `CI_RUN_MISSING` or `CI_RUN_QUEUED`. The time
starts again when the run state changes between `CI_RUN_MISSING`, `CI_RUN_QUEUED` and
`CI_RUN_IN_PROGRESS`. The election notes no run state. The first state that a later read shows
takes the start of the wait, so only the next change starts the time again.

A head can also have no run at all. This applies only to a read that waits, as with `ci_state` `pending`. With
`no_run` or `unavailable`, the read goes to the [checks before a write](#before-a-write). `ci_missing` in the active
record has the first read of the head with `CI_RUN_MISSING`, while no run started. After 600 seconds the pull request
is parked as `ci_run_missing`, with `CI_RUN_MISSING_STALLED` in the record. When `ci_head_sha` is another head, it is
parked as `pull_ref_stale`, with `PULL_REF_STALE`, and the log has both heads. When `recorded_base_sha` is a text
other than `base_sha`, a refresh can help, once for each head (`refreshed`). The step does not do that refresh yet, so
the pull request waits until the limit of 1200 seconds.

## Before a write

These checks are for a pull request that can go on. The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| `renovate_hold` that is a list or an object | `CANDIDATE_ERROR:TypeError`, as for each other error in these checks |
| a run on an older base that a refresh can repair, or a [mark that is due](queue-evidence.md#functions). Not for a run on an older base when a review comes before the refresh | The step ends: a refresh or a mark is next |
| `ci_state` not `green`. Not for `CI_PROFILE_INSUFFICIENT` without a failed run, or a review that comes before a refresh | A record with the `blocking_reason`, or `PR_CI_NOT_GREEN` |
| `mergeable` `false`, or `null` | `PR_NOT_MERGEABLE`, with the 60 seconds as above, or `PR_MERGEABILITY_UNKNOWN` |
| `review_state` `approved` | The step ends: a mark or a merge is next |
| `claim_error` `PR_CLAIM_OUTDATED_HEAD`, and `refreshed` is not this head | The step ends: a refresh is next |
| one of the [four claim codes](queue-parks.md#early-release) | `PR_CLAIM_UNAVAILABLE` |
| all else | `REVIEW_BUDGET_EXHAUSTED`. It waits for a review, because the queue starts none |

The [result gives the park](queue-parks.md#result-of-a-pass-to-park-reason), with these differences:

- `ci_failed` first asks for a [rerun](#lost-ci).
- `evidence_unavailable` waits for the first 1200 seconds of the CI wait when `merge_candidate` is
  `true`. The run of a new mark is not there at once, and a park would clear the mark. The step
  that sets a mark must start the CI wait again. This version sets no mark.
- `PR_MERGEABILITY_UNKNOWN` waits. After 3600 seconds of the CI wait it is parked as
  `mergeability_unknown`, with `PR_STALLED` in the record.
- An error in these checks waits too. After the same time it is parked as `gate_blocked`, with
  `CANDIDATE_STALLED`.
- Any other result without a park counts for [stuck](queue-parks.md#the-stuck-counter). After 10
  passes with the same code the record has `PR_STUCK` and that `code`.

The three time limits above all measure the CI wait, not the time since the condition was first read.
A new head, a new run or a [rerun](#lost-ci) starts the CI wait. The wait for a review does not. So a
pull request that waited longer than the limit for a review can be parked at the first such read. A
later run of the queue can take it again at the [end of the park](queue-parks.md#end-of-a-park).

A stop code ends the turn before a park and before the question for a [rerun](#lost-ci). The active record stays.

A step that ends before a refresh, a mark or a merge leaves the `retained` count as it is. So in this version the count
can include passes that are not in a row.

## Lost CI

Before a failed run parks a pull request in these checks, the step calls
[`rerun_lost`](executor-operations.md#what-each-operation-does) one time. Only `ok` `true` with
`RERUN_STARTED` prevents the park. Then the record has `CI_RERUN_LOST`, `run_id`, `head_sha` and
`rerun_jobs`, and the CI wait starts again. After any other answer, an error or an absent member, the
pull request is parked. The queue keeps no list of reruns: the gate must refuse a second one. A failed
run on an older base is not asked for.

## The park

A park tries one time to clear the candidate mark, and it ends the active record. A failed clear is
only logged: the mark can stay, and no later run tries that clear again. The same is true for a
draft that leaves the queue. Only a park that withdraws a consent keeps its clear in
`clear_candidates` for the next run. In the pass of the election, a park gives the [slots](queue-election.md#who-wins) back that the election counted. A later park does not.
