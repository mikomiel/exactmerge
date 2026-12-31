# Why we won't do it

This file records what merge-guard deliberately does not do.
An agent proposes an entry and the maintainer decides.
An entry is never rewritten: a new entry supersedes it.

## WONT-001: No hosted or multi-tenant service

- **Status:** active, 2026-11-14
- **Decision:** merge-guard offers no hosted, multi-tenant service and no installable
  public App. One installation serves one owner's repositories.
- **Why:** The maintainer does not want the right to merge in other people's
  repositories.
- **Rejected:** A hosted service and an installable public App.
- **Evidence:** [direction: operation](../direction.md#operation), pull request #36
- **Revisit when:** not recorded

## WONT-002: No agent-initiated merge operation

- **Status:** active, 2026-11-14
- **Decision:** Agents get no operation that merges. An explicit request only asks the
  gate to merge one named pull request at a named base and head, and the gate still
  decides.
- **Why:** The author of a change must not decide alone on merging it.
- **Rejected:** An agent-initiated merge operation.
- **Evidence:** [direction: not planned](../direction.md#not-planned), [explicit requests](../trusted-relay.md#explicit-requests),
  pull requests #36 and #188
- **Revisit when:** not recorded

## WONT-003: No automatic merge of paths that the policy does not admit

- **Status:** active, 2026-12-31
- **Decision:** The gate merges only paths on the policy allowlist, and never a pull
  request from a fork. The one exception is opt-in and off in this repository:
  `dependency_update_exemption` admits a change of root dependency manifests alone. The
  core, policy, workflows and release files of this repository stay off the list. The
  maintainer merges those, or an agent session that the maintainer told directly to do
  it. Only the maintainer merges a release or a pull request from outside the project.
- **Why:** Automation must not approve changes that weaken its own control.
- **Rejected:** not recorded
- **Evidence:** [maintaining](../maintaining.md),
  [policy](../../.github/merge-guard.toml), [AGENTS.md](../../AGENTS.md)
- **Revisit when:** not recorded
