# CI evidence of the merge executor

`merge_guard/queue_evidence.py` reads one answer of the
[`inspect` operation](executor-operations.md) and says what a merge queue may do with the
pull request. It is a library with one read-only command. No merge mode uses it yet, and
the interface can still change. Nothing here permits a merge.

## The answer

Each field can be absent. The functions compare the values and do not repair them. A list
or an object where a text is expected can raise `TypeError`.

| Key | Type | Meaning |
| --- | --- | --- |
| `head_sha`, `base_sha` | SHA | the head, and the base of this read. Only `base_sha` is used here |
| `recorded_base_sha` | SHA | the base that the forge recorded for the pull request |
| `blocking_reason` | text or `null` | the first reason that stops a merge. See the codes below |
| `ci_head_sha` | SHA | the head that the forge last gave to CI. Leave it out when it was not read. Only the [active one](queue-active.md#the-verdict) uses it, for a head without a run |
| `ci_state` | text | `green`, `red`, `pending`, `unavailable` or `no_run` |
| `ci_reason` | text or `null` | the reason of the CI verdict, also when another one blocks. These functions test only `CI_BASE_STALE`, and the [mark after a refresh](queue-active.md#the-mark) `CI_RUN_MISSING` |
| `ci_run_conclusion` | text or `null` | the conclusion of the CI run |
| `ci_accepted_profile` | text or `null` | the profile that the run of the head satisfied |
| `ci_merge_profile` | text | the profile that a merge of this change needs |
| `ci_required_profile` | text or `null` | the profile that the CI verdict requires for this change |
| `ci_review_accepted` | boolean | a review accepts the CI of this head |
| `ci_evidence_answer`, `ci_evidence_reason` | text | the state of that answer and why; `unknown` means not decided |
| `claim_error` | text or `null` | why the claim is not valid (`CLAIM_ERROR_CODES`) |
| `merge_candidate` | boolean | the candidate mark is set |
| `merge_eligible` | boolean | whether the gate reports the pull request as eligible to merge now |
| `pr_state` | text | the state of the pull request (`open`, `draft`, `closed` or `merged`) |
| `review_state` | text | `approved` for an approval of this head on this base, `changes_requested` for a requested change |
| `latest_delegated_review_state` | text | `APPROVED` for a delegated approval of this head, on any base, `REQUEST_CHANGES` for a delegated requested change |
| `refresh_first` | boolean | a refresh of the branch comes before its review. Only `true` counts |
| `mergeable` | boolean or `null` | what the forge says about conflicts |
| `queue_hold` | boolean | a hold label stops the queue |
| `renovate_hold` | text | a hold of a Renovate pull request: `renovate_major`, `renovate_premerge`, `renovate_labels_unknown` or `renovate_consent_missing`. Another value is not a hold |

The functions test `blocking_reason` for these codes: `CI_BASE_STALE`, `PR_BASE_STALE`,
`PR_BASE_UNVERIFIED`, `PR_REVIEW_CHANGES_REQUESTED` and `CI_PROFILE_INSUFFICIENT`.
[Queue parks](queue-parks.md#more-keys-of-the-answer) also tests for `CI_RUN_MISSING`.

## Functions

`EvidenceRules` says what the repository expects: `marks_candidates` (default `False`),
`full_profile` (`checks/c1`) and `narrowed_profile` (`checks/c2`).

A run has failed when its conclusion is `failure`, `cancelled`, `timed_out`,
`action_required`, `startup_failure` or `start_failure` (`TERMINAL_FAILURE_CONCLUSIONS`).

| Function | Result |
| --- | --- |
| `refresh_eligible` | `blocking_reason` is `CI_BASE_STALE` or `PR_BASE_STALE` and the run succeeded. With `red_renovate`, a failed run counts too |
| `failed_run` | The run has failed and `ci_state` is `red` or `unavailable` |
| `failed_head` | `failed_run`, or a failed run with `ci_reason` `CI_BASE_STALE` and `ci_state` `pending` |
| `lands_next` | No `queue_hold`, no `renovate_hold` from the four values, `blocking_reason` is not `PR_REVIEW_CHANGES_REQUESTED` and `mergeable` is not `false`. Then `ci_state` is `green`, or a successful run has `CI_PROFILE_INSUFFICIENT` |
| `approved` | The head has an approval, also a delegated one on an older base |
| `full_run_due` | `approved`, or `ci_review_accepted` is not `true` |
| `evidence_unknown` | `ci_evidence_unknown:<reason>` for an `unknown` answer, else `None` |
| `mark_needed` | The repository marks candidates, the mark is not set, and no run is enough yet |
| `mark_due` | No refresh comes first, and `lands_next`, `full_run_due` and `mark_needed` all hold |
| `narrowed_run_accepted` | A review accepts the CI, and `ci_state` is not `green` |
| `review_ready` | No failed head, and `blocking_reason` is not `PR_BASE_STALE` or `PR_BASE_UNVERIFIED`. Then either green CI with a `base_sha`, or CI that is not green but that a review accepts, with a successful run and a `recorded_base_sha` |
| `review_before_refresh` | A head without approval has a successful run that reads `CI_BASE_STALE`, and a review accepts that CI. `refresh_first` is not `true`, `mergeable` is absent or a value that is not `null` or `false`, and `recorded_base_sha` is a SHA other than `base_sha`. |
| `batch_ci_failed` | Failed conclusion, blocking reason not `PR_REVIEW_CHANGES_REQUESTED`, and `ci_state` in `red`/`unavailable` or stale base |
| `admit_evidence` | Returns frozen `EvidenceAdmission` with named verdicts and reason codes for every admission question (`ci_accepted`, `review_ready`, `review_before_refresh`, `reviewable_ahead`, `batch_ci_ready`, `refresh`, `full_run_due`, `mark_needed`, `mark_due`, `narrowed_only`, `lands_next`, `mergeable_now`, `failed_run`, `failed_head`, `park_ci_green`, `batch_ci_failed`, `evidence_unknown`) |

`CLAIM_ERROR_CODES` lives here and is re-exported by [queue parks](queue-parks.md).

`mark_needed` is false for a current green run of the full profile. It is also false for a
green or pending run when `ci_merge_profile` is the narrowed profile.

## The command

```sh
python3 -m merge_guard.queue_evidence --inspected FILE [--marks-candidates]
```

`FILE` is the answer as JSON, at most 4 MiB, with `ok` of `true`; `-` is standard input.
The command prints one JSON object with the result of each function under its name, but not
`review_before_refresh`.
`refresh_eligible_red_renovate` and `mark_due_red_renovate` are the results with
`red_renovate`. The command writes nothing.

The exit code is 0. On a refusal it is 2, the output is `{"error": CODE}` and standard
error has `merge_guard_refused: CODE`. The code is `queue_inspection_unusable`
([reasons.md](reasons.md#merge-executor-operations)). A wrong argument also gives 2, with a
usage message and no JSON.
