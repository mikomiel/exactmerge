# Install ExactMerge in a repository

This is the full guide. For what ExactMerge is and when you do not need it, read the
[README](../README.md). The commands use `OWNER/REPO` and `NUMBER` as placeholders.

## Before you start

You need:

- admin rights on the repository;
- squash merging allowed (for a merge commit instead, see
  [`merge_method`](cli.md#policy-schema));
- a CI workflow that runs on `pull_request`;
- the default branch as the base branch of your pull requests;
- a paid GitHub plan, if the repository is private, for branch protection;
- a reviewer: another person, or a GitHub App that submits approving reviews;
- `gh`, logged in. For the checks in step 5 also `git` and Python 3.13 or newer.

ExactMerge does not review. The pull request author never counts as the reviewer.
Another person with write access can turn `review` green, but only the configured
reviewer's approval merges.

## 1. Copy the files

Run this at the root of your repository. It takes the files of the latest release:

```sh
tag=$(gh api repos/mikomiel/exactmerge/releases/latest --jq .tag_name)
sha=$(gh api "repos/mikomiel/exactmerge/commits/$tag" --jq .sha)
echo "$tag $sha"
mkdir -p .github/workflows
get() {
  gh api "repos/mikomiel/exactmerge/contents/examples/$1?ref=$sha" \
    -H "Accept: application/vnd.github.raw" > "$2"
}
get exactmerge.toml .github/exactmerge.toml
get exactmerge.yml .github/workflows/exactmerge.yml
get review-relay.yml .github/workflows/review-relay.yml
```

## 2. Fill the policy

Replace every placeholder in `.github/exactmerge.toml`
([all fields](cli.md#policy-schema)).

- `base_branch` in `[repository]` is your default branch. Change `main` if it has
  another name.
- `reviewer_type` is `Bot` for a GitHub App and `User` for a person.
- `required_checks` are the exact names of your CI jobs.
- `ordinary` lists what the gate may merge. Keep workflows and the policy out of it.
- Keep `carry_unchanged_diff = false`. An older release reads an absent key as `true`.

Find `reviewer_id` with one of these commands. An App login ends in `[bot]`, and
the URL needs the brackets encoded.

```sh
gh api users/LOGIN --jq .id
gh api 'users/APP-NAME%5Bbot%5D' --jq .id
```

This command lists the jobs that ran for the head of a pull request. Use a recent
one, and take only jobs that run on every pull request:

```sh
gh api --paginate "repos/OWNER/REPO/commits/refs/pull/NUMBER/head/check-runs?per_page=100" \
  --jq '.check_runs[] | select(.app.slug == "github-actions") | .name' | sort -u
```

### A new head needs a new approval

By default, an approval counts only for its own head, also when the patch stays the
same. The key `carry_unchanged_diff` changed that in older releases. That rule is
removed: `true` has no effect in this release, and the key is `false` when you leave
it out ([docs/cli.md](cli.md#policy-schema)).

On GitHub, opt-in `[review] allow_clean_refresh` (default `false`, requires
`require_reviewed_head = true` and `carry_unchanged_diff = false`) lets an earlier
unedited approval from the configured reviewer count when git proves the new head
only merges the base branch ([clean refresh](cli.md#clean-refresh)).

## 3. Pin the action

- Replace the 40 zeros in `exactmerge.yml` with the SHA from step 1.
- In `exactmerge.yml`, replace `CI` with the `name:` of your CI workflow.
- In `review-relay.yml`, replace `main` with the same name as `base_branch`.
- In `exactmerge.yml`, the `release` and `advance` jobs are commented out. Turn
  `release` on only if your `.github/workflows/release-please.yml` declares
  `on: workflow_call`. Without that file GitHub rejects the whole workflow.

Keep each job's `permissions` block: the workflow starts with `permissions: {}`,
the `gate` job writes statuses, and the `merge` job writes contents, pull requests
and issues. You need no secret.

**A merge by the gate starts no `on: push` workflow.** The gate merges with the
workflow token, and GitHub starts no `push` run for what that token does. If a
deployment, a release or a check runs on a push to your base branch, call it from
`exactmerge.yml`, as the commented `release` job shows
([more](troubleshooting.md#a-workflow-did-not-run-after-a-merge)).

How events reach the gate:

- Your CI and `review-relay.yml` wake `exactmerge.yml`.
- Inside `exactmerge.yml`, `gate` runs first, then `merge`, and (when enabled)
  `release` and `advance`.

Its schedule is a fallback-only repair trigger, not the normal path. On an idle
repository, the hourly schedule runs about 24 times a day (about 720 runs a month)
instead of every five minutes. GitHub can start a scheduled run hours late on a
quiet repository. In a private repository you can slow down or remove the
`schedule:` lines to save minutes. Read
[docs/trusted-relay.md](trusted-relay.md) before you change a trigger.

## 4. Merge the files, then protect the branch

A person merges the pull request that adds these files, because the gate runs only
from the default branch. Until you protect the branch, a gate run fails with
`write_refused_outside_trusted_workflow`.

The second command below **replaces** the current protection of the branch. To keep a
record of the old settings, run this first. If GitHub answers 404, there was no classic
protection, and you can delete the file:

```sh
gh api repos/OWNER/REPO/branches/main/protection > ../protection-before.json
```

Then set the new protection. Use your repository and branch, and one `checks` entry for each of
`required_checks`. The number 15368 is GitHub Actions.

```sh
gh api -X PUT repos/OWNER/REPO/branches/main/protection --input - <<'JSON'
{
  "required_status_checks": {
    "strict": true,
    "checks": [
      {"context": "CHECKS", "app_id": 15368},
      {"context": "review", "app_id": 15368}
    ]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": null,
  "restrictions": null
}
JSON
```

To keep other rules, use the repository settings instead: require your checks and
`review`, require up-to-date branches, include administrators, and allow no bypass,
force push or deletion. GitHub may not offer `review` there yet, because a required check
must have succeeded in the repository in the past seven days. In that case:

1. Protect the branch with your CI checks only. Until `review` is required too, GitHub does
   not block a merge without it.
2. Open the test pull request of step 5 and let the reviewer approve it.
3. When `review` is green, add it as a required check with GitHub Actions as its source.

In a public repository, also hold the workflow runs of outside contributors: in **Settings >
Actions > General**, under "Approval for running fork pull request workflows from
contributors", choose "Require approval for all external contributors". The default holds
only first-time contributors. With this setting GitHub also holds the review relay run that
an approval of such a pull request starts, so `review` follows at the next scheduled review run, or
earlier when a maintainer approves that workflow run. To also ask a person for the last
approval of such a pull request, set [`human_approval_below`](cli.md#outside-authors).

To undo this step, or when the gate itself is broken, see
[How to undo](#how-to-undo).

## 5. Open a test pull request

1. With an account that is not the reviewer, open a pull request that changes only
   `README.md`. Its branch must be in this repository: the gate never merges a pull
   request from a fork.
2. `review` is `pending` with `current_head_approval_required`, and GitHub blocks
   the merge.
3. The reviewer approves. `review` turns green, and after green CI the merge run
   squash-merges the pull request.

If it stays open, the summary of the merge run gives the reason. To see every reason, run
this at the root of your repository, with the SHA from step 1 and the number of the pull
request. It needs Python 3.13 or later and a `gh` that is logged in, and it changes
nothing on GitHub:

```sh
git clone https://github.com/mikomiel/exactmerge ../exactmerge
git -C ../exactmerge checkout --detach SHA
python3 ../exactmerge/scripts/exactmerge.py doctor --text
python3 ../exactmerge/scripts/exactmerge.py explain --pr NUMBER --text
```

`doctor` [checks the setup](cli.md#the-setup-check), and `explain` says why the
pull request does not merge. An agent leaves out `--text` and gets JSON.
[docs/reasons.md](reasons.md) gives the next action for each code.

### Then test the cases that must not merge

Before trusting the gate on real work, open a pull request that must stay blocked and
confirm each case with `explain --pr NUMBER --text` ([reason codes](reasons.md)):

1. **A new commit after the approval:** push another commit to an approved pull request.
   `review` is `pending` (`current_head_approval_required`), and `explain` reports
   `current_head_approval_required` (with `allow_clean_refresh = true`, only a commit
   that merges the base branch keeps the approval).
2. **A force push after the approval:** amend and force-push an approved head (even with
   the same tree). `review` is `pending` (`current_head_approval_required`), and
   `explain` reports `current_head_approval_required`.
3. **A required check that fails:** fail one of `required_checks` on an approved head.
   `review` stays `success` because the check ran, while GitHub blocks the merge and
   `explain` reports `required_check_not_success (failed)`.
4. **An approval that is dismissed:** dismiss the reviewer's approval on the current
   head. `review` returns to `pending` (`current_head_approval_required`), and `explain`
   reports `current_head_approval_required`.

## Optional: update pull requests one at a time

The branch protection of step 4 requires up-to-date branches, so each merge puts the
other open pull requests behind. The `advance` mode updates one approved pull request
after each merge run, and the `merge` job in `exactmerge.yml` then merges it when its CI is green
([rules and reason codes](cli.md#serial-auto-advance)). It is off by default and works
only on GitHub.

It needs its own GitHub App. GitHub starts no CI for a commit that the workflow token
makes, so an update with that token would leave the pull request without its checks.

1. In the policy, set `allow_clean_refresh = true` with `require_reviewed_head = true`
   ([clean refresh](cli.md#clean-refresh)). Without it, each update needs a new approval.
2. Create a GitHub App without a webhook, only for your account. Give it these
   repository permissions and no other: Contents and Pull requests `write`; Actions,
   Checks, Commit statuses and Issues `read`. Install it only on this repository.
   Generate a private key.
3. Create the environment `exactmerge-advance`, allow only your base branch to use it,
   and store the client ID and the key in it. A workflow on another branch then cannot
   read the key:

   ```sh
   gh api -X PUT repos/OWNER/REPO/environments/exactmerge-advance --input - <<'JSON'
   {"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
   JSON
   gh api -X POST repos/OWNER/REPO/environments/exactmerge-advance/deployment-branch-policies \
     -f name=main
   gh variable set ADVANCE_APP_CLIENT_ID -R OWNER/REPO --env exactmerge-advance --body CLIENT_ID
   gh secret set ADVANCE_APP_PRIVATE_KEY -R OWNER/REPO --env exactmerge-advance < PRIVATE_KEY.pem
   ```

   Then delete the key file.
4. Try it without a write. Copy the policy to a file outside the repository, set
   `enabled = true` under `[advance]` in the copy, and run this with the clone of step 5.
   It lists the pull requests that can be updated. A real run updates only the first one:

   ```sh
   python3 ../exactmerge/scripts/exactmerge.py advance --policy ../advance-trial.toml \
     | jq '.result[] | select(.eligible)'
   ```

5. In one pull request, uncomment the `advance` job in
   `.github/workflows/exactmerge.yml` (see [`examples/exactmerge.yml`](../examples/exactmerge.yml)),
   replace the 40 zeros with your release SHA, and set `enabled = true` under
   `[advance]`. A person merges it. Pin every ExactMerge step to the same release first.

Set `include_sensitive = true` only if it must also update pull requests that a person
merges.

The App has no `Workflows` permission. When the update would bring a changed workflow
file into the pull request, GitHub refuses it with 403
([what to do](troubleshooting.md#advance-does-not-update-a-pull-request)).

To switch it off, set `enabled = false` and remove `include_sensitive`, because the gate
refuses a policy that has only the second one on. Then remove or comment out the
`advance` job in `.github/workflows/exactmerge.yml` (keep the workflow file itself,
because it also runs `gate` and `merge`) and uninstall the App.

## How to undo

Also use this when the gate itself is broken. While the branch requires the status
`review`, nothing merges without the gate, and deleting its workflows does not change
that.

**After the first command below no approval is needed.** With the protection from step 4,
only your other required checks still protect the branch: anyone with write access can
merge a green pull request, on every path. If no required check is left, they can also
push straight to the branch. To keep a review, first turn on "Require a pull request
before merging" with at least one approval, and dismiss stale approvals.

1. Remove the required status of the gate. Use your branch and status name if they are
   not `main` and `review`:

   ```sh
   gh api -X DELETE \
     repos/OWNER/REPO/branches/main/protection/required_status_checks/contexts \
     -f 'contexts[]=review'
   ```

   This does not bring back the protection that step 4 of the setup replaced. Set the old
   rules again in the repository settings, with `../protection-before.json` as your record.
   GitHub does not accept that file as it is.

2. Stop the workflow. If `exactmerge.yml` calls a release or a deployment, give that
   workflow another trigger first:

   ```sh
   gh workflow disable exactmerge.yml -R OWNER/REPO
   ```

3. To remove the gate for good, delete these three files in one pull request:
   `.github/workflows/exactmerge.yml`, `.github/workflows/review-relay.yml` and
   `.github/exactmerge.toml`. If you use serial auto-advance, also uninstall the App.

[Switch the gate off](pin-bump.md#switch-the-gate-off) covers rulesets, other file names
and how to switch the gate on again.
