# ExactMerge

[![checks](https://github.com/mikomiel/exactmerge/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/mikomiel/exactmerge/actions/workflows/checks.yml)
[![latest release](https://img.shields.io/github/v/release/mikomiel/exactmerge)](https://github.com/mikomiel/exactmerge/releases/latest)

**By default, ExactMerge merges a GitHub pull request without a person only when the approval and
the green CI are for its latest commit and every changed file is on your allowlist.** The allowlist
is the list of file paths that you say may merge this way.

It is for repositories where AI agents or people open many pull requests. What does not pass waits,
with a reason code. ExactMerge does not review code. You bring the reviewer: a person, or a GitHub
App that submits approving reviews. A review bot that only comments is not enough.

## What you see on a pull request

ExactMerge (the gate) adds a commit status named `review` to each pull request. The summary of
each merge run in GitHub Actions gives the reason.

| What you see on the pull request | What it means | Who acts next |
| --- | --- | --- |
| `review` is `pending`: `current_head_approval_required` | No approval at the latest commit yet | The reviewer approves the latest commit |
| After a new commit, `review` is `pending` again: `current_head_approval_required` | The approval is for an older commit | The reviewer reviews the new commit |
| `review` is `failure`: `changes_requested` | A reviewer or maintainer asks for changes | The author fixes it. The same person approves, or the review is dismissed |
| `review` is green, the pull request stays open, the merge run says `sensitive_paths` | A changed path is not on the allowlist | A person reviews and merges |
| A pull request from a fork has a green `review`, and the merge run says `pull_request_from_fork` | The gate never merges a fork | A person reviews and merges |
| `review` is green: `approved_at_head`, the merge run says `eligible` | Approval, checks and paths passed | Nobody. A merge run merges it, at most one pull request in each run |

## Try it without installing anything

**The demo** runs the real gate on made-up GitHub answers. It needs Python 3.13 or newer, and no
account or token:

```sh
git clone https://github.com/mikomiel/exactmerge
cd exactmerge
python3 scripts/demo.py
```

Two of its five cases:

```text
1. A commit was pushed after the approval, so the approval is for an older commit.
   Gate: review status is pending - current_head_approval_required
   Cause: No counted approval is at this head. An approval of an earlier head does not
     count
   Next: Request a review of this head from the configured reviewer. See troubleshooting
     (docs/troubleshooting.md#the-gate-says-pending-and-the-review-looks-approved)

4. Approved, but the pull request changes a script, outside the allowed paths.
   Gate: would NOT merge - sensitive_paths
   Cause: A changed path, old or new, is not in `[paths].ordinary`, and the opt-in
     `dependency_update_exemption` does not cover the change
   Next: A person reviews and merges. This is the rule, not a fault
```

The "head" is the latest commit of a pull request. With an older Python and
[uv](https://docs.astral.sh/uv/), run `uv run --no-project --python 3.13 scripts/demo.py`.

**Your own pull request.** `explain` only reads. It needs Python 3.13 or newer and `gh`, logged in
with an account that can write to your repository: the gate asks GitHub for the permission of each
person who approved or requested changes.

```sh
cp examples/exactmerge.toml ../trial.toml
# In ../trial.toml, fill in the repository name, base_branch, the reviewer id and login,
# the reviewer type, the required checks and the paths.
python3 scripts/exactmerge.py explain --pr NUMBER --policy ../trial.toml --text
```

Expect `review_status_not_success` while the gate is not installed.
[Fill the policy](docs/setup.md#2-fill-the-policy) shows how to find the values.

## Do you need it?

Maybe not. ExactMerge works on top of branch protection and does not replace it.

| You want | Use |
| --- | --- |
| Required reviews and checks, code owners, and no stale approval after a push | GitHub branch protection or rulesets, with auto-merge |
| Many merges a day into a busy branch | A GitHub merge queue, where GitHub offers it |
| A list of paths that may merge without a person, with all other paths kept for a person | ExactMerge |
| A stable code and a next step for each refusal, as JSON for an agent | ExactMerge |

Do not use ExactMerge if:

- you have no reviewer. The author never counts, also when your agent uses your account;
- your repository is private and on no paid GitHub plan, so it has no branch protection;
- you need many merges quickly. One run merges at most one pull request, and its branch must be up
  to date;
- most of your pull requests come from forks, or you want merges on another forge. It reads
  Forgejo but does not write to it ([more](docs/cli.md#forgejo)).

## What it can do in your repository

- It runs in your own GitHub Actions. There is no hosted service. The basic install needs no secret.
- `.github/workflows/exactmerge.yml` runs a `gate` job that can write commit statuses and a
  `merge` job that can write contents, pull requests and issues. Both check out your default
  branch, not the pull request.
- Cost in Actions minutes grows with activity: CI runs and reviews start gate runs. One hourly
  schedule also starts about 24 runs a day. In a private repository you can
  [slow it down](docs/setup.md#3-pin-the-action).
- [`advance`](docs/setup.md#optional-update-pull-requests-one-at-a-time), which updates pull
  requests that are behind, is optional. It needs its own GitHub App and App key.
- **A merge by the gate starts no `on: push` workflow.** If a deployment or a release runs on a
  push to your base branch,
  [call it from `exactmerge.yml`](docs/troubleshooting.md#a-workflow-did-not-run-after-a-merge).
- Any workflow in your repository with `statuses: write` can also post a green `review` status. The
  gate reads the approval and CI again before it merges, but a merge by hand relies on that status.
- You can [switch it off](docs/setup.md#how-to-undo). This does not bring back the branch
  protection that was there before the install.

## Install it

You need admin rights and a reviewer. A full install needs three files: the policy and two
workflows (`exactmerge.yml` and `review-relay.yml`). The [setup guide](docs/setup.md) has every command.

1. [Copy the three files](docs/setup.md#1-copy-the-files) from the latest release.
2. [Fill the policy](docs/setup.md#2-fill-the-policy): the reviewer, the required checks and the
   paths that may merge without a person.
3. [Pin the action](docs/setup.md#3-pin-the-action) to the release commit, and name your CI
   workflow and base branch.
4. [Have a person merge the files, then protect the branch](docs/setup.md#4-merge-the-files-then-protect-the-branch).
   The command there replaces the current protection.
5. [Open a test pull request](docs/setup.md#5-open-a-test-pull-request).

## Status and limits

ExactMerge is a 0.x project with one maintainer, who uses it on their own repositories. A new
release can change the policy file, the command line or the output. A published refusal code keeps
its meaning. Read [docs/pin-bump.md](docs/pin-bump.md) before you move to a new release.

AI coding agents write most of the code and documents. A change needs green CI and an approval at
its exact commit, or a clean refresh (below). The maintainer decides on every release. Read the code
before you give it write access to your repository.

Two exceptions are off by default. [Clean refresh](docs/cli.md#clean-refresh) keeps an approval
when git proves that the new commit only merges the base branch. This repository uses it.
`dependency_update_exemption` also admits a change of root dependency manifests alone.

## Help and links

- [Open an issue](https://github.com/mikomiel/exactmerge/issues/new/choose) for a question or a
  bug. Report a vulnerability [privately](SECURITY.md).
- Something does not work: [troubleshooting](docs/troubleshooting.md) and every
  [reason code](docs/reasons.md) with its next action.
- Use it: [setup](docs/setup.md), [command line and policy](docs/cli.md), [examples](examples),
  [all documents](docs/README.md).
- Contribute: [CONTRIBUTING.md](CONTRIBUTING.md), [code of conduct](CODE_OF_CONDUCT.md),
  [direction](docs/direction.md).

Apache-2.0. See [LICENSE](LICENSE).
