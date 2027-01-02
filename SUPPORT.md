# Support

Thanks for using ExactMerge. This page explains where to look first and how to ask for help.

## Start with the existing guides

- For an overview of what ExactMerge does, see the [README](README.md).
- To set it up step by step, with a first test pull request, see the
  [setup guide](docs/setup.md).
- For common failures and how to diagnose them, see
  [Troubleshooting](docs/troubleshooting.md).
- For every reason code with its cause and next action, see
  [Reason codes](docs/reasons.md).
- To propose a change, read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull
  request.

## Before opening an issue

1. Confirm that the workflow is pinned to the ExactMerge commit SHA you intend to run.
2. Check whether the pull request head commit changed after the review or CI run.
   ExactMerge binds its decision to one exact head, so a new push makes earlier evidence
   stale unless clean refresh applies.
3. Remove tokens, private repository names, host names and other private details from
   logs and configuration snippets.
4. Search the open and closed issues to see whether the same problem has already been
   reported.

## Opening an issue

Use the issue forms in
[New issue](https://github.com/mikomiel/exactmerge/issues/new/choose):

- Use the [bug report form](https://github.com/mikomiel/exactmerge/issues/new?template=bug_report.yml)
  for a bug or a gate decision that looks wrong.
- Use the [question form](https://github.com/mikomiel/exactmerge/issues/new?template=question.yml)
  for a setup or usage question.

In addition to what the form asks for, include the pull request head commit SHA and the
reason code. From the root of your repository (with an ExactMerge checkout beside it, as
in [step 5 of the setup guide](docs/setup.md#5-open-a-test-pull-request)), run
`python3 ../exactmerge/scripts/exactmerge.py explain --pr NUMBER --text` (or pass
`--policy PATH/TO/.github/exactmerge.toml` from an ExactMerge checkout), and check
[docs/reasons.md](docs/reasons.md) for what the code means.

## Security reports

Do not put security details or credentials in a public issue. Follow
[SECURITY.md](SECURITY.md) instead.
