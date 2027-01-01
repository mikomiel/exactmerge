# The active pull request of the merge executor

`exactmerge/queue_active.py` follows the active pull request of a repository. It is a library,
and the [rehearsal](queue-rehearsal.md) runs it after the [election](queue-election.md). No merge
mode uses it yet, and the interface can still change. The step can [refresh](#the-refresh) the
branch, [mark](#the-mark) or [merge](#the-merge) the pull request, and ask the gate to
[run lost CI again](#lost-ci).

It does nothing after an earlier step ended the turn, while the row has a `batch`, or when the listing cannot show the
[branches](queue-order.md#the-listing). Then the active record stays as it is, and its times go
on. So no later refresh, mark or merge of it can follow in that pass.

While only a [recovery](queue-election.md#a-red-base-branch) can have the turn, any other active
pull request loses it without a read. The step tries one time to clear the candidate mark, and a
failed clear is only logged. The pull request keeps its place in the queue with no park and no
result record. The loop starts another round and can elect a recovery in the same run.

When called with `preempt=True` on a fresh read (not reusing the read of the election or a `selected` read) while `recovery_only`
is false, after the active record is updated and saved and before the verdict, the step signals
preemption (`turn.preempted = True`) and returns early when the read has neither a damaged
`renovate_hold` (`list` or `dict`) nor a stop code in `blocking_reason`, and all three hold: the
active pull request cannot merge now (or `needs_full_run` is true for a batch suspect),
`adds_nothing` is not `true`, and an unheld, unparked, non-draft high-priority pull request waits
while the active one is lower in priority (using raised priorities from the turn). It can merge
now only when `renovate_hold` is neither damaged nor a hold reason, `mark_due` is false, and
when `merge_eligible` is present it is `true`, or when it is absent the pull request is open with no `queue_hold`,
green CI with no `blocking_reason` (or `CI_PROFILE_INSUFFICIENT` with `ci_state` neither `pending`
nor `red` and no failed run), `review_state` `approved`, no claim error code and `mergeable` not
`false` or `null`. The active record and its mark stay unchanged. Without `preempt=True` (the
default), the step runs the normal verdict and never sets `turn.preempted`.

## What it reads

The keys of the [CI evidence](queue-evidence.md#the-answer) and the
[parks](queue-parks.md#more-keys-of-the-answer), and these. In the pass of an election it uses
the read of the election.

| Key | Type | Meaning |
| --- | --- | --- |
| `adds_nothing` | boolean | The head changes nothing against its base. Give `true` only when this is proven |
| `label_history` | list of texts | Each label that was ever added to the pull request or removed from it |
| `approval_basis`, `reviewed_head_sha`, `reviewed_base_sha` | text | Why an approval of another head or base counts, and that head and base. They are only copied to the record of a merge |

[`ci_head_sha`](queue-evidence.md#the-answer) is also read, for a head without a run.

A new head or run starts the CI wait again. A read without the run is not a new run.

Give the `blocking_reason` `PR_NOT_MERGEABLE` only with `mergeable` `false`. With `null` or no
value, the pull request waits with no end.

With a requested change or a conflict, give `PR_REVIEW_CHANGES_REQUESTED` or `PR_NOT_MERGEABLE` as
`blocking_reason`, also when the base moved. Do not give `CI_BASE_STALE` or `PR_BASE_STALE` then,
because the queue can [refresh](#the-refresh) such a branch.

Give a `ci_state` in each answer. With `unavailable` or `no_run`, give the `CI_` code of the cause as
`blocking_reason`, but not `CI_BASE_STALE`. Without such a code the wait can have no end.

## The verdict

The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| a failure | A result record with the code. From 3600 seconds after the start of the CI wait: `INSPECT_STALLED`, parked as `evidence_unavailable`. A stop code never parks |
| `draft`, `closed` or `merged` | It leaves the queue |
| `adds_nothing` `true` | Parked as `already_in_base` |
| CI that is ready for a review, and no exact-base approval. Not for `PR_REVIEW_CHANGES_REQUESTED`, `PR_NOT_MERGEABLE`, a `claim_error` of the [four claim codes](queue-parks.md#early-release), a stop code, or an older-base delegated approval while a candidate mark is due | It waits, with no result record. When [`review_attempt`](executor-operations.md#what-each-operation-does) says `operator`, it is parked as `review_execution_failed`. With an older-base delegated approval and a mark due, it continues to the mark instead of waiting |
| `queue_hold` or a `renovate_hold` | Parked for the hold. `renovate_major` and `renovate_premerge` withdraw the consent |
| another head than the one of the [consent](queue-holds.md#consent) | `RENOVATE_CONSENT_STALE`, parked with the reason of the consent |
| from Renovate with no consent, and `major` or `premerge` in `label_history` | Parked as `renovate_consent_missing`. An absent or damaged history has the same effect |
| `PR_REVIEW_CHANGES_REQUESTED` | Read again, then parked as `changes_requested`, from Renovate as `renovate_changes_requested`, unless the readback clears it ([the park](#the-park)) |
| `PR_NOT_MERGEABLE` | It waits. After 60 seconds with `mergeable` `false` and the same head and base, it is parked as `conflict`. Another value of `mergeable` starts the 60 seconds again |
| a successful run on an older base | It can go on, to a refresh, or to the next checks when a [review comes first](queue-evidence.md#functions) |
| a failed run on an older base | Parked as `ci_failed`, from Renovate as `renovate_ci_failed`. A Renovate branch can go on one time for each head, to a refresh. The label alone is not enough |
| `ci_state` `pending`; or no failed run, and `ci_state` `red`, `CI_API_UNAVAILABLE` or `CI_HEAD_STALE` | It waits, see below |
| all else | It can go on, to the [next checks](#before-a-write) |

A pull request that fits the fourth row thus waits also when it has a hold. The third and fourth rows
come before the holds, but they permit nothing. One that waits for a review never gets to the next
checks, so no refresh, mark or merge can follow. A later step can [end its turn](queue-batch.md#the-release).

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
other than `base_sha`, a [refresh](#the-refresh) comes before that park, once for each head.

## Before a write

These checks are for a pull request that can go on. The first row that fits wins.

| The read shows | Effect |
| --- | --- |
| `renovate_hold` that is a list or an object | `CANDIDATE_ERROR:TypeError`, as for each other error in these checks |
| a run on an older base that a refresh can repair. Not when a review comes before the refresh | The [refresh](#the-refresh) |
| a [mark that is due](queue-evidence.md#functions) | The [mark](#the-mark) |
| `ci_state` not `green`. Not for `CI_PROFILE_INSUFFICIENT` without a failed run, or a review that comes before a refresh | A record with the `blocking_reason`, or `PR_CI_NOT_GREEN` |
| `mergeable` `false`, or `null` | `PR_NOT_MERGEABLE`, with the 60 seconds as above, or `PR_MERGEABILITY_UNKNOWN` |
| `review_state` `approved` | A second read, and then a [mark](#the-mark) or the [merge](#the-merge) |
| one of the [four claim codes](queue-parks.md#early-release) | `PR_CLAIM_UNAVAILABLE`. For `PR_CLAIM_OUTDATED_HEAD`, a [refresh](#the-refresh) comes before the park |
| all else | `REVIEW_BUDGET_EXHAUSTED`. It waits for a review, because the queue starts none |

The [result gives the park](queue-parks.md#result-of-a-pass-to-park-reason), with these differences:

- `ci_failed` first asks for a [rerun](#lost-ci).
- `evidence_unavailable` waits for the first 1200 seconds of the CI wait when `merge_candidate` is
  `true`. The run of a new mark is not there at once, and a park would clear the mark. A new
  mark starts the CI wait again.
- `PR_MERGEABILITY_UNKNOWN` waits. After 3600 seconds of the CI wait it is parked as
  `mergeability_unknown`, with `PR_STALLED` in the record.
- A raised error in these checks, in their refresh, in the second read or in the merge waits too. After the same time it is parked as
  `gate_blocked`, with `CANDIDATE_STALLED`. An error of the mark does not have this limit. For a refresh, this rule
  and the next one are for an ordinary one: a refused [repair](#the-refresh) parks at once.
- A code that starts with `PR_REFRESH_` waits in the same way, and is parked as `gate_blocked` with
  `PR_STALLED`. `PR_REFRESH_CONFLICT` is parked as `conflict` at once, and `PR_ALREADY_IN_BASE` as
  `already_in_base`.
- A refusal of the merge without a park of its own waits in the same way too, also with
  `PR_MERGEABILITY_UNKNOWN`. After the same time it is parked as `gate_blocked` with `PR_STALLED`.
- `RENOVATE_CONSENT_STALE` is parked with the reason of the consent, as in the verdict.
- A result without a park also counts for [stuck](queue-parks.md#the-stuck-counter). This includes a
  `PR_REFRESH_` code and the code of an error that is an `OperationRefused`. After 10 passes in a row
  with the same code it is parked as `stuck`, and the record has `PR_STUCK` and that `code`.

A code can thus have both limits. The first one that is reached decides: 10 passes with the same
code (`stuck`), or 3600 seconds of the CI wait (`gate_blocked`). A `stuck` park ends only with
another head.

The time limits above all measure the CI wait, not the time since the condition was first read.
A new head, a new run or a [rerun](#lost-ci) starts the CI wait. The wait for a review does not. So a
pull request that waited longer than the limit for a review can be parked at the first such read. A
later run of the queue can take it again at the [end of the park](queue-parks.md#end-of-a-park).

A second read that answers `ok` `false`, and a refused mark, have no 3600-second limit: only the `stuck` counter applies,
unless their code has its own rule above. The counter does not count some codes, such as `GATE_LOCK_BUSY`. With such a code
the wait has no end.

A stop code ends the turn before a park and before the question for a [rerun](#lost-ci). The active record stays.

A refresh and a mark end the `retained` count. A refused refresh, mark or merge counts, as each other
result with its code. A pass that a stop code ends, or that makes no such result, leaves the count as it is: for example one
that cannot read the pull request at its start, or finds that it waits for a review.

## The refresh

The step calls [`refresh`](executor-operations.md#a-refresh) with the head and base of its read. One turn makes one call
at most, also when the call fails. A [refresh ahead](queue-batch.md#the-refresh-ahead) counts too. When this step makes no call, the claim of a [waiting one](queue-batch.md#the-claim-of-a-waiting-one)
can get the refresh. There are two kinds.

| Kind | When | Limit |
| --- | --- | --- |
| ordinary | a successful run on an older base, or a failed one of a Renovate branch | Each turn can try again. `refreshed_head` has the head that a refresh made for Renovate: when CI fails on it too, the pull request is parked |
| repair | in place of a park for `PR_CLAIM_OUTDATED_HEAD`, also when the base did not move, or for a head without a run, only when it moved | Once for each head. `refreshed` has that head and is saved before the call |

No refresh is made for one that is held, adds nothing, or waits for a review. None is made when the
`blocking_reason` is `PR_REVIEW_CHANGES_REQUESTED` or `PR_NOT_MERGEABLE`. `mergeable` or
`review_state` alone does not stop a refresh.

After success, the record has the outcome `refreshed` and the `head_sha` of the answer. The active record keeps the old
head until the next read. The [consent](queue-holds.md#consent) and `refreshed_head` change only when `head_sha` is a
full lower-case SHA, and the state is saved immediately after either changes. An answer with `ok` `true` that leaves the same head on an older base gives a new refresh in each
pass, with no end.

A refused ordinary refresh gives a record with its code, and the next checks apply to it. A failed run is not parked and
gets no [rerun](#lost-ci) for its CI then: the next turn tries the refresh again. A refused repair parks the pull request as without
the repair, and `refresh_refused` in the record has the code. A stop code parks nothing. When the refresh of the turn is
already used, the pull request waits for the next turn.

## The mark

[`mark_candidate`](executor-operations.md#a-mark-and-a-merge) with `true` starts the full CI run. With the option `coalesce`, the step first tries [a batch](queue-batch.md#before-a-mark). When one
opens, or the try halts, there is no mark and no merge in this turn. The step calls it at three points:

- **The first read** has a mark that is due. When the step of the batch already looked in this turn, there is no second try.
- **The second read** needs a mark, and `lands_next` is true for it. When `lands_next` is false, the pull request
  gets a record with the `blocking_reason`, or `PR_CI_NOT_GREEN`, and that [result can park it](queue-parks.md#result-of-a-pass-to-park-reason).
- **After an ordinary refresh of a head with a successful run**, a new read is `approved` and needs a mark. With `ci_reason`
  `CI_RUN_MISSING` it reads again, 5 times at most and each time after 2 seconds: the run of the mark must come
  after the run of the refresh. When there is still no run, or `ci_state` is `unavailable`, nothing is marked now.
  The wait looks only at this `ci_reason`. An adapter that shows a missing run in another way gets the mark
  at once, except with `ci_state` `unavailable`.

A turn that asks for a mark never merges. The record has `PR_CANDIDATE_MARKED`, and `detail` when the
[CI evidence is unknown](queue-evidence.md#functions). It waits like CI. Only a new mark (`changed` `true`) starts the
CI wait again and removes `serial_due` of this pull request. A refused mark or an error gives a record with its code. An
error without a code gives `CANDIDATE_ERROR:`. The mark has no 3600-second limit: when the code gives no park, only the
[stuck counter](queue-parks.md#the-stuck-counter) can park the pull request. It does not count `GATE_LOCK_BUSY` or a
`CANDIDATE_ERROR:` code, so these wait with no end.

After a refresh, the record stays the one of the refresh. It gets a `reason` only for a stop code of a read after the
refresh or of the mark. Then the pull request stays active. Each other refusal is only logged. When the try of a batch
opens one or halts, there is no record of the refresh.

The read after the refresh gives no record of its own. When it fails, nothing is marked. A stop code then ends the turn. Any
other failure is only logged, the turn goes on, and the next turn reads the pull request again. This read does not look at a new
[hold](queue-holds.md) before the mark. The mark merges nothing, and the first read of the next turn finds the hold.

## The merge

The step reads the pull request a second time. The first row that fits wins.

| The second read shows | Effect |
| --- | --- |
| a failure | A record with the code |
| another head than the one of the [consent](queue-holds.md#consent) | `RENOVATE_CONSENT_STALE` |
| `queue_hold` or a `renovate_hold` | Parked for the hold |
| `review_state` not `approved` | A record with the `blocking_reason`, or `PR_REVIEW_NOT_APPROVED`. That [result can park](queue-parks.md#result-of-a-pass-to-park-reason) the pull request |
| a mark that is needed | The [mark](#the-mark) |
| only a narrowed run of a member of a [failed batch](queue-batch.md#the-groups-of-a-failed-batch), with `coalesce` | A [batch](queue-batch.md#before-a-mark) of this one, or else a record with `SUSPECT_NEEDS_FULL_RUN` |
| all else | One call of [`merge`](executor-operations.md#a-mark-and-a-merge), with the head and base of this read |

Without a consent, a head that moved since the first read is not a stop. The second read must show its approval. The
queue does not look at the CI of the second read when no mark is needed: the gate refuses a merge without the CI evidence.

The result comes from the second read or from the merge, but the verdict on it, the [repair](#the-refresh) of the claim and the
[park](#the-park) still use the first read. So when the head moved between the two reads:

- The repair is asked for with the head and base of the first read, and the gate can refuse it.
- The park record has the head of the first read. A park does not clear a mark that only the second read shows. The
  exception is a park for a requested change, because it reads the pull request again first.

Nothing merges on the first read: the merge uses the head and the base of the second one. The next read of the pull request
finds the new head.

`SUSPECT_NEEDS_FULL_RUN` is for a `ci_merge_profile` of the narrowed profile, when `ci_accepted_profile` is not the full one. The
narrowed run does not show the fault that the batch had. The full run of a batch, or its own, permits the merge. The queue starts no
own run here: the [stuck counter](queue-parks.md#the-stuck-counter) counts this record and ends the wait. It does not count a halt of the
try, so a code that stays in each turn, for example `GATE_LOCK_BUSY`, has no limit. On a red base branch a recovery does not need it.

Only `ok` `true` is a merge. Then the active record, the consent and the `serial_due` of this pull request go, and it leaves
the queue with the outcome `merged`. After an error, or a refusal that does not park, the active record stays, and no turn calls `merge`
two times. The next pass reads the pull request first, and `merged` there ends its place in the queue.

## Lost CI

Before a failed run parks a pull request in these checks, the step calls
[`rerun_lost`](executor-operations.md#what-each-operation-does) one time. Only `ok` `true` with
`RERUN_STARTED` prevents the park. Then the record has `CI_RERUN_LOST`, `run_id`, `head_sha` and
`rerun_jobs`, and the CI wait starts again. A [stop code](queue-rehearsal.md#result-records-and-stop-codes), returned or
raised, gives a record with that code: nothing is parked, the CI wait does not start again, and the turn ends. After
any other answer, another error or an absent member, the pull request is parked. The queue keeps no list of reruns: the gate must refuse a second one. A failed
run on an older base is not asked for.

## The park

A park tries one time to clear the candidate mark, and it ends the active record. A failed clear is
only logged: the mark can stay, and no later run tries that clear again. The same is true for a
draft that leaves the queue. Only a park that withdraws a consent keeps its clear in
`clear_candidates` for the next run. In the pass of the election, a park gives the [slots](queue-election.md#who-wins) back that the election counted. A later park does not. If the readback before a `changes_requested` park shows no standing rejection, the queue releases the active slot without parking the pull request.
