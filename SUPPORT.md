# Support

Thanks for using merge-guard. This page explains where to look first and what to include when you need help.

## Start with the existing guides

- For setup and configuration, see the [README](README.md).
- For common failures and how to diagnose them, see [Troubleshooting](docs/troubleshooting.md).
- For a walkthrough of the review and CI checks, see the [tutorial](docs/tutorial.md).
- To propose a change, read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Before opening an issue

1. Confirm that the workflow uses the version of merge-guard you intend to test.
2. Check whether the head commit changed after the review or CI run. merge-guard binds its decision to one exact head, so a new push can make earlier evidence stale.
3. Remove tokens, private repository names and other secrets from logs and configuration snippets.
4. Search the open and closed issues to see whether the same problem has already been reported.

## What to include in a report

- A short description of what you expected and what happened instead.
- The merge-guard version or commit, and the relevant workflow configuration with secrets removed.
- The pull request head commit, the review state and the CI conclusion for that same commit.
- The smallest log excerpt that shows the failure.
- Steps that another maintainer can follow to reproduce the problem.

## Security reports

Do not put security details or credentials in a public issue. Follow [SECURITY.md](SECURITY.md) instead.
