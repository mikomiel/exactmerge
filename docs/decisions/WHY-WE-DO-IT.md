# Why we do it

This file records the choices that merge-guard keeps.
An agent proposes an entry and the maintainer decides.
An entry is never rewritten: a new entry supersedes it.

## WHY-001: Merge evidence is bound to the exact head and fails closed

- **Status:** active, 2026-11-13
- **Decision:** A merge needs an approving review and green CI for the exact commit
  being merged. Missing CI, an unreadable forge or an ambiguous verdict refuses with a
  stable code. The only reuse is an earlier approval, through an opt-in, git-proven
  clean refresh of the base branch.
- **Why:** A green run for another commit is not evidence for this one.
- **Rejected:** not recorded
- **Evidence:** [AGENTS.md](../../AGENTS.md), [direction](../direction.md), [clean refresh](../cli.md#clean-refresh)
- **Revisit when:** not recorded

## WHY-002: The reviewer states the reviewed head, and edited approvals are refused

- **Status:** active, 2026-11-18
- **Decision:** With `require_reviewed_head` on, each counted approval, maintainers
  included, ends with a `Reviewed-Head:` line, and an edited approval is refused.
- **Why:** The forge can move a review to another commit. A timestamp check only narrows
  that, because a committer date can be backdated.
- **Rejected:** A trusted review-event record, which needs a hosted webhook receiver and
  still trusts the forge's association. Only documenting the weaker guarantee, which
  leaves the attack open.
- **Evidence:** [design note](../design/reviewed-head.md), [what an approval proves](../trusted-relay.md#what-an-approval-proves),
  pull request #70
- **Revisit when:** not recorded

## WHY-003: The engine stays Python with the standard library

- **Status:** active, 2026-11-15
- **Decision:** The engine stays Python with the standard library. It was not rewritten
  in Go.
- **Why:** A spike with a threshold fixed in advance showed that Go was not cheaper to
  change with coding agents. It missed the required cost reduction on the change tasks.
- **Rejected:** A Go engine, because it failed that threshold.
- **Evidence:** [language decision and spike results](../direction.md#language), pull
  request #37
- **Revisit when:** not recorded
