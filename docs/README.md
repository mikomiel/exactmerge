# Documents of ExactMerge

Start with the [README](../README.md) to see what ExactMerge does. Then choose your case.

## I install it

- [setup.md](setup.md) - every step of an install, and how to undo it.
- [cli.md](cli.md) - the contract: action inputs, command line, policy fields and output.
- [pin-bump.md](pin-bump.md) - move to a new release or roll back.

## Something does not work

- [troubleshooting.md](troubleshooting.md) - the cases that need more than one line.
- [reasons.md](reasons.md) - every reason code with its cause and your next action.
- [Switch the gate off](pin-bump.md#switch-the-gate-off) - also when the gate is broken.

## I build on it or maintain it

The `queue-*` documents describe a merge executor that no merge mode uses yet.

- [classifier-rules.md](classifier-rules.md) - how changed paths set the assurance a change needs.
- [ci-evidence.md](ci-evidence.md) - whether a workflow run proves a commit of a pull request.
- [git-proof.md](git-proof.md) - the proofs that come from commits in a local clone.
- [trusted-relay.md](trusted-relay.md) - how pull request events reach status writes safely.
- [reusable-workflows.md](reusable-workflows.md) - checks and the fork scan for public repositories.
- [release-actions.md](release-actions.md) - actions that publish releases and check Go programs.
- [executor-operations.md](executor-operations.md) - how a merge executor reaches the gate.
- [queue-rehearsal.md](queue-rehearsal.md) - see what a merge queue would do with recorded data.
- [queue-guard.md](queue-guard.md) - how a pass starts, and the guard before its writes.
- [queue-state.md](queue-state.md) - the state file of a merge queue.
- [queue-election.md](queue-election.md) - which pull request gets the free turn.
- [queue-active.md](queue-active.md) - how the active pull request is followed.
- [queue-batch.md](queue-batch.md) - how a batch lands through one staging pull request.
- [queue-order.md](queue-order.md) - the order in which a queue takes pull requests.
- [queue-holds.md](queue-holds.md) - how a label holds a pull request.
- [queue-parks.md](queue-parks.md) - why a queue parks a pull request, and what ends it.
- [queue-evidence.md](queue-evidence.md) - what a queue may do with the CI of a pull request.
- [queue-review.md](queue-review.md) - which waiting pull request can get a review early.
- [queue-status.md](queue-status.md) - the status line for each queued pull request.
- [maintaining.md](maintaining.md) - maintainer and release detail for this repository.
- [direction.md](direction.md) - where ExactMerge goes, and what it does not do.
- [mcp-server-rules.md](mcp-server-rules.md) - rules for the maintainer's MCP servers.
- [design](design) - design records: batch landing and the reviewed head.
- [decisions](decisions) - the choices that the project keeps, and what it will not do.
