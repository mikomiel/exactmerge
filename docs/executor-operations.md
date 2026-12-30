# Operations of the merge executor

`merge_guard/operations.py` defines how a merge executor reaches the gate that does the
work. It is a library. Only the [rehearsal](queue-rehearsal.md) uses an adapter, with recorded
answers. The other queue commands read a stored answer with its `read_answer`. The interface can
still change, and later releases can add members.

You write an adapter with the members of `GateOperations` and wrap it in
`CheckedOperations`. The wrapper checks the input, passes the arguments on in the same
order, and checks the answer. It does not check the authority to write: the adapter does.
It tracks `phase` (default `"direct"`) and records operations and forge/git calls;
`io_summary()` returns a copy with `operations` (`operation`, `phase`, `status` in
`"ok"`, `"refused"`, `"unoffered"`, `"error"`, `duration_ms`), `operation_counts`,
`calls` (`kind` `"forge"`/`"git"`, `method`, `template` keeping only numeric `page`,
`status`, `duration_ms`), and `call_counts` (`{"forge": ..., "git": ...}`).

## What each operation does

| Operation | It must | Result keys beside `ok` and `code` |
| --- | --- | --- |
| `candidates(repository)` | List the pull requests to consider | `pull_requests`, and the keys of [the queue order](queue-order.md#the-listing) |
| `inspect(repository, pull_request)` | Read one pull request. After a write the read must be fresh | `pr_state`, `head_sha`, `base_sha`, and the keys of the [CI evidence](queue-evidence.md#the-answer), of [an election](queue-election.md#what-it-reads) and of [the active one](queue-active.md#what-it-reads). For [the turn alone](queue-batch.md#the-turn-alone) also `merge_eligible`: `true` when it can merge now |
| `consent_preserved(repository, pull_request, consented_head, expected_head, expected_base)` | Say whether the consent for `consented_head` still covers this head and base. It returns a `bool`, and only `True` counts | None |
| `merge(repository, pull_request, expected_head, expected_base)` | Merge only at this head and base, or refuse. See [below](#a-mark-and-a-merge) | On a refusal, `hold_reason` |
| `refresh(repository, pull_request, expected_head, expected_base)` | Add this base to the branch only at this head, or refuse. See [below](#a-refresh) | On success, `head_sha` |
| `mark_candidate(repository, pull_request, candidate)` | Set or clear the candidate mark | On success, `changed`: `true` only when this call changed the mark |
| `queue_status(repository, descriptions, published)` | Publish the descriptions ([queue status](queue-status.md)), which map a pull request number to `(description, head)`. The head is `None` for a text that is bound to no head | On success, `published` |

A gate can also offer the members of `OptionalOperations`. For an absent member the
wrapper answers `{"ok": false, "code": "OPERATION_NOT_OFFERED"}`.

| Optional operation | It must | Result keys beside `ok` and `code` |
| --- | --- | --- |
| `rerun_lost(repository, pull_request)` | Run the lost CI jobs of the pull request again, only for a proven loss on its head of now and within its own limit. Refuse a second rerun of the same run | For the result record and the log `run_id`, `head_sha`, `rerun_jobs` |
| `rerun_lost_main(repository)` | Run the CI of the base branch head again, only for a proven loss and within its own limit | `settled`, `rerun_started`, and for the log `run_id`, `head_sha`, `basis`, `rerun_jobs` |
| `review_attempt(repository, pull_request, inspected)` | Say what became of the last review of this pull request. `inspected` is the answer of `inspect`, unchanged. It starts no review | `recovery_action`, and for the log `review_error`, `review_error_detail` |
| `inspect_batch_candidate(repository, pull_request)` | Read one pull request for a [batch](queue-batch.md#the-scan), at less cost than `inspect`. Its answer can leave out only what the scan and a park do not read | The keys of `inspect` that the scan names, the keys for a [mark](queue-evidence.md#functions), `head_sha` and `base_sha`, and the evidence of a [park](queue-parks.md#end-of-a-park): `claim_sha`, `ci_run_id`, `ci_run_attempt`, `latest_delegated_review_id` |
| `batch_open(repository, pull_requests, expected_base)` | Open one [batch](queue-batch.md#the-open) of these 1 to 8 pull requests at this base. One alone is a member of a [failed batch](queue-batch.md#the-groups-of-a-failed-batch). See [below](#the-open-of-a-batch) | `pr`, `branch`, `base_sha`, `head_sha`, `tree_sha`, `members`. On a refusal, `member_pr` or `conflicting_pr` |
| `batch_abort(repository, pull_request, expected_branch, expected_head)` | Close the staging pull request of a [batch](queue-batch.md) and delete its branch, only at this branch and head. Prove that this queue made it. Refuse one that is merged | `branch_left`: `true` when the branch stays |
| `batch_merge(repository, pull_request, expected_head, expected_base)` | Merge the staging pull request of a batch only at this head and base. See [below](#the-merge-of-a-batch) | `origin_main_sha`, `members_closed`, `member_branches_deleted`, `members_skipped`, `recovered`, `tree_tested` |

In the answer of both reads, an absent `pr_state`, hold, `claim_error`, `mergeable`, `blocking_reason`,
`refresh_first` or `batch_isolated` counts as "no obstacle" for a batch. So give each obstacle that you know, and answer
`ok` `false` when you could not read one. On both `inspect` and `inspect_batch_candidate`, only boolean
`batch_isolated` `true` marks a pull request that must land alone before `batch_open` is called;
`batch_open` still refuses an isolated member with `BATCH_MEMBER_ISOLATED`. An absent review or CI result is never ready.

With `ok` `true`, `head_sha` and `base_sha` of both reads must be 40 lower-case hexadecimal digits. A `merged` or
`closed` pull request can leave them out. `pr_state`, `blocking_reason`, `ci_run_conclusion`, `ci_reason`, `ci_state`
and `claim_error` must not be a list or an object.

The queue state stores some values of a read, so each one must be absent, `null` or of the form that
[the state](queue-state.md) takes, also for a `merged` or `closed` pull request: `ci_run_id`, `ci_run_attempt` and
`latest_delegated_review_id` are integers of 1 or more, and `claim_sha` is 64 lower-case hexadecimal digits.
Without a `ci_run_id` the queue does not use `ci_run_attempt`. The queue takes another answer as a failed read with
`INSPECT_UNUSABLE`.

An adapter offers all three batch writes or none. With the [batch option](queue-batch.md#the-option) on, an adapter
without all three is refused at the start.

A refusal of `batch_abort` does not prove that nothing was written. The code says what is known:
`EXPECTED_REFS_CHANGED` only for a batch that is merged. `BATCH_OWNERSHIP_UNPROVEN` for one that
this queue did not make, or whose branch or head is not the expected one. This is also the code for
a closed one when another writer moved the branch. For one that is already closed, remove what is
left and answer `ok` `true`.

### The open of a batch

The queue gives no permission. Under your own lock, check each member again as for a merge of one: open and no draft, the
approval of its head, the claim, the holds and that it merges. Do not trust the scan: it lets an unknown value of
`renovate_hold` or `claim_error` pass, and a head can move after it. Refuse a base branch that is not at `expected_base`
with `EXPECTED_REFS_CHANGED`. Then make one branch and one staging pull request, with a full CI run.

| Key | Meaning |
| --- | --- |
| `pr`, `branch` | the staging pull request, and its branch with the prefix `mq/main/staging-` |
| `base_sha`, `head_sha`, `tree_sha` | the expected base, and the head and the tree of the branch |
| `members` | in the order of the request, each with `pr`, `head`, `base`, `claim` and `review` and no other key. `claim` is 64 hexadecimal digits, `review` digits or `none`. Compare all of them again at the merge |

When you refuse, leave nothing behind. A refusal does not prove that nothing was written. The code says what is known:

- When one member is the cause, name it: `BATCH_MERGE_CONFLICT` with `conflicting_pr`, any other code with
  `member_pr`. The queue asks again without it. An `OperationRefused` has no name, so answer `ok` `false` for this.
- Use the codes [of a fault that nobody caused](queue-batch.md#the-open) only for such a fault.
- When you do not know if the batch exists, raise an error that is not `OperationRefused`. After a refusal the queue
  can ask again, or go on with one pull request.

### The merge of a batch

Check again the head, the base, the holds, the CI, each member and the tree. Then merge, close the
members and delete their branches, but only a member whose head is still the one in the batch. When the
batch is merged already, prove that merge, do the rest and answer `ok` `true` with `recovered` `true`.

| Key | Meaning |
| --- | --- |
| `origin_main_sha` | the head of the base branch after the merge |
| `members_closed`, `members_skipped` | the numbers of the members that are closed, and of those that you left alone |
| `member_branches_deleted` | the names of the branches |
| `tree_tested` | `false` when the base moved during the merge, so the CI did not test the result |

A refusal does not prove that nothing was written. The code says what is known:

- For an unknown result use one of the codes [that never abort](queue-batch.md#the-merge), for example
  `PR_MERGE_FAILED`. After any other code the queue can ask for `batch_abort`. It can also ask after a later
  [failed read](queue-batch.md#a-red-or-slow-batch), so `batch_abort` must itself refuse a batch that landed.
- `PR_MERGE_REFUSED`: this request merged nothing. An earlier one can have merged the batch.

### A refresh

Give `head_sha` only when you proved that the new head is the expected head with the expected base
merged into it, and nothing else. The [consent](queue-holds.md#consent) moves to that head with no
other question. Without this proof, leave `head_sha` out. The queue also asks for a refresh when only the claim is outdated: then renew the
claim, also when the branch already has the base. Refuse a refresh that changes nothing.
A [refresh ahead](queue-batch.md#the-refresh-ahead) can be for the active pull request or for a waiting one, and a refresh for a
[waiting claim](queue-batch.md#the-claim-of-a-waiting-one) is never for the active one. Neither moves a consent, also when you give `head_sha`.
Refuse both for a pull request that is closed or merged: the queue does not check `pr_state` here. It can
also ask for one that became a draft after the listing.

A refresh writes to a branch. So no refusal and no error proves that the branch is unchanged. The
queue moves no consent then, and the next pass reads the head again.
The effects in this table are those for the active pull request. After the two others, the rules of [the refresh ahead](queue-batch.md#the-refresh-ahead) apply.

| Answer | It proves |
| --- | --- |
| `ok` `true` with `head_sha` | the new head is the refresh of the expected head and base |
| `ok` `true` without it | the refresh is done, but not what the head has now. A consent does not move |
| `PR_REFRESH_CONFLICT` | the base does not merge into this head. The pull request [is parked](queue-parks.md#result-of-a-pass-to-park-reason). Use this code, not `PR_NOT_MERGEABLE` |
| `PR_ALREADY_IN_BASE` | the head adds nothing to the base. The pull request is parked |
| another `PR_REFRESH_` code | only that the refresh is not proven. The queue [waits, with a limit](queue-active.md#before-a-write) |
| another code or an error | nothing about the branch |

### A mark and a merge

The queue gives no permission to merge. `merge` must check the approval, the CI, the holds, the head and the base again,
under its own lock. The queue read them before, and they can change. It must also refuse a pull request that is not
open or is a draft, and one that adds nothing to its base: the queue checks `pr_state` and `adds_nothing` only in its first read.

Answer `ok` `true` only for a merge that is proven. The queue then forgets the pull request. When the merge
[found a hold](queue-parks.md#result-of-a-pass-to-park-reason), answer `PR_QUEUE_HOLD`, or `PR_RENOVATE_HOLD` with its
`hold_reason`. After any other refusal or error, the queue reads the pull request again in a later pass. It can then call
`merge` again, so a second request must not merge a second time.

A mark starts a full CI run. Give `changed` for each successful mark: without it, the wait for that run does not start again.

The codes of both reruns are `RERUN_STARTED` (with `ok` `true`), `RERUN_NOT_RED`,
`RERUN_RUN_ACTIVE`, `RERUN_NOT_LOST` and `RERUN_LIMIT_REACHED`. For `rerun_lost` of one pull request, any answer but
`RERUN_STARTED` [parks it](queue-active.md#lost-ci). A stop code parks nothing and ends the pass. The queue also asks for the staging pull request of a batch: there the code
says [whether the red run counts](queue-batch.md#a-red-or-slow-batch). So give `RERUN_NOT_LOST`, `RERUN_LIMIT_REACHED` and
`RERUN_NOT_RED` only when you read the run, and another code when you could not. For `rerun_lost_main`, set `settled` to `true` only
for a refusal that stays true for this head. `rerun_started` and `rerun_jobs` are lists of
job numbers. `rerun_started` names the jobs of a rerun that started before a refusal.
`RERUN_STARTED`, `RERUN_NOT_LOST` and `RERUN_LIMIT_REACHED` say that the base branch is
[red](queue-election.md#a-red-base-branch): give them only for a run of its head that failed.

Set `recovery_action` to `operator` only for a review that ended without a result and that
only a person can start again. Any other value [parks nothing](queue-election.md#requested-changes). Set it to `wait` while a review of this head runs, also one that another
process started: only this value or a failed call stops the [release](queue-batch.md#the-release) of a pull request that waited too long.

In the answer of `queue_status`, `published` maps the pull request number as a string to a
`[head, description]` pair, or to `None` for a write that is not proven. An absent key
counts as `None`.

The repository key is a short name of the adapter, not `owner/name`. It has lower-case
letters and digits, with single dots or with hyphens between them. The wrapper checks the
key, each pull request number, each SHA argument and that a branch is not empty. In `queue_status` it checks only the
key and the numbers in `descriptions`: the adapter checks the heads, the texts and
`published`.

An answer of a record operation is a mapping. `ok` is always present and is a `bool`. When
`ok` is `False`, `code` is a text that is not empty. The wrapper returns a copy with all
other keys unchanged. The complete list of keys, and the set of codes with a special
effect, are not defined yet. They come with the executor.

Several threads can call the operations.

## Errors

| Error | Meaning |
| --- | --- |
| `operations_incomplete`, `operations_input_unusable` | The adapter was not called |
| `operations_answer_unusable`, or any exception of the adapter | The outcome is unknown. Read again before a second write |
| `OperationRefused(code, claim_error=None)` | The adapter raises it in place of an answer. The operation has the outcome `code`, as the [result record](queue-rehearsal.md#result-records-and-stop-codes) shows it. `claim_error` names an invalid claim |

[reasons.md](reasons.md#merge-executor-operations) has the cause of each code.

## Example

```python
from merge_guard.operations import CheckedOperations


class ExampleGate:
    """A synthetic adapter that knows no pull request and writes nothing."""

    def candidates(self, repository):
        return {"ok": True, "pull_requests": []}

    def consent_preserved(self, repository, pull_request, consented_head,
                          expected_head, expected_base):
        return False

    def refuse(self, *arguments):
        return {"ok": False, "code": "example_refused"}

    inspect = merge = refresh = mark_candidate = queue_status = refuse


gate = CheckedOperations(ExampleGate())
assert gate.candidates("example") == {"ok": True, "pull_requests": []}
```
