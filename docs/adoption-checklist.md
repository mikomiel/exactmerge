# Adoption checklist

Merge Guard binds a merge decision to the exact head that was reviewed and tested. Use this checklist when adding it to a repository so the new gate is strict where it matters and clear when it blocks a merge.

## Before enabling the gate

- Confirm which branches need protection and which review teams may approve changes to them.
- List the CI checks that must pass on the exact head before a merge is allowed.
- Decide how long a review and CI verdict remain valid after new commits are pushed.
- Agree the emergency route, who may use it and how the bypass is recorded.
- Test the workflow on a low risk repository or a trial branch first.

## Trial pull requests

Open test pull requests for the main cases: an approved head with passing CI, an approved head that receives a new commit, a failing check, a dismissed review and a force push. Confirm that the result and the message shown to the author match your policy in each case.

## After rollout

Review blocked merges during the first few weeks. Separate genuine stale approvals from unclear messages, slow CI and missing permissions. Update the repository guide when a case needs a manual step, and keep the emergency route narrow enough that it does not become the normal path.
