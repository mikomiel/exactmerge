"""Run merge-guard for one repository: publish the review status, or merge.

Ported from mikomiel/ci-burst `scripts/github_pr_automation.py` at main
31a0fefe: the same trusted-context guard, listing/deep-collection split,
revocation ordering, unchanged-status dedup, merge postcondition and
one-merge-per-run, with the repository constants replaced by the consumer's
policy file.

The engine reads the forge only through the port in ``forge.py``; the GitHub
and Forgejo adapters answer it.

Local execution is a dry run. Writes need `--apply` *and* a trusted workflow
context bound to the default branch, so a pull-request run cannot publish or
merge.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import combinations
from typing import Any

from . import batch, dispatch, reasons
from . import policy as mg
from .forge import ApiError, Forge, MergeLanded
from .github import GitHub  # noqa: F401 -- importable from here, as before the port

#: GitHub puts "_" in the login of an enterprise managed user, between the name
#: and the short code of the enterprise.
SAFE_LOGIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
MAINTAINER_PERMISSIONS = {"write", "maintain", "admin"}
#: A Forgejo login can also hold ".", and Forgejo reports the
#: permission of a repository owner as "owner". These apply on Forgejo only.
FORGEJO_SAFE_LOGIN = SAFE_LOGIN | {"."}
FORGEJO_MAINTAINER_PERMISSIONS = MAINTAINER_PERMISSIONS | {"owner"}


def _forge_name(api: Forge) -> str:
    """The adapter's forge. An object without a name is read as GitHub, as before the port."""
    return getattr(api, "name", "github")


def _reaches(permission: dict[str, Any], level: str) -> bool:
    """Whether the answer gives ``level`` or more. A custom role counts as its legacy permission."""
    role = permission.get("role_name")
    held = role if role in mg.PERMISSION_LEVELS else permission["permission"]
    return held in mg.PERMISSION_LEVELS[mg.PERMISSION_LEVELS.index(level):]


def maintainer_ids(api: Forge, reviews: Any, author: str, level: str | None = None) -> set[int]:
    """Numeric ids the API confirms have write, maintain or admin permission.

    With ``level``, only those at or above it.

    Reviews are pre-filtered before the API call: human identity, not the
    author, a decisive state and a login usable as an API path segment. The
    permission payload must name the same user id, and each user is asked once.
    On Forgejo a login can also hold ".", and "owner" also counts.
    """
    if not isinstance(reviews, list):
        raise ApiError("reviews_unusable")
    forgejo = _forge_name(api) == "forgejo"
    alphabet = FORGEJO_SAFE_LOGIN if forgejo else SAFE_LOGIN
    granted = FORGEJO_MAINTAINER_PERMISSIONS if forgejo else MAINTAINER_PERMISSIONS
    ids: set[int] = set()
    seen: set[int] = set()
    for item in reviews:
        if not isinstance(item, dict):
            raise ApiError("review_unusable")
        user = item.get("user")
        if not isinstance(user, dict):
            raise mg.Unusable("review_user_unusable")
        if not isinstance(item.get("state"), str):
            raise mg.Unusable("unknown_review_state")
        login = user.get("login")
        if (user.get("type") != "User" or login == author
                or item.get("state") not in mg.DECISIVE):
            continue
        if (not isinstance(login, str) or not login
                or any(char not in alphabet for char in login)
                # On Forgejo, a leading "." or a ".." could name another path.
                or (forgejo and (login.startswith(".") or ".." in login))):
            raise ApiError("maintainer_identity_unusable")
        if type(user.get("id")) is not int:
            raise mg.Unusable("invalid_review_identity")
        if user["id"] in seen:
            continue
        seen.add(user["id"])
        permission = api.request(f"collaborators/{login}/permission")
        named = permission.get("user") if isinstance(permission, dict) else None
        if (not isinstance(named, dict) or named.get("id") != user["id"]
                or not isinstance(permission.get("permission"), str)):
            raise ApiError("maintainer_permission_unproven")
        if permission["permission"] in granted and (level is None or _reaches(permission, level)):
            ids.add(user["id"])
    return ids


def _outside(api: Forge, pr: dict[str, Any], policy: mg.Policy) -> bool:
    """Whether ``human_approval_below`` asks a person to approve this pull request last.

    Only a push to the repository itself, which needs write, exempts a bot. A person needs
    the level, and a head in the repository or in a fork of their own. An answer that does
    not prove the level means outside. Any other failed read is a failure, as for a reviewer.
    """
    user, repo = pr["user"], pr["head"].get("repo")
    if mg.head_in_repository(pr, policy):
        if user.get("type") == "Bot":
            return False
    else:
        owner = repo.get("owner") if isinstance(repo, dict) else None
        if not isinstance(owner, dict) or owner.get("id") != user.get("id"):
            return True
    try:
        # The author, checked like a reviewer: a person, by numeric id.
        return not maintainer_ids(api, [{"user": user, "state": "APPROVED"}], "",
                                  policy.human_approval_below)
    except ApiError as exc:
        if exc.status == 404 or str(exc) in {"maintainer_identity_unusable",
                                             "maintainer_permission_unproven"}:
            return True
        raise


def _final_approvers(api: Forge, pr: dict[str, Any], reviews: list[Any],
                     policy: mg.Policy) -> list[int] | None:
    """Who may approve last under ``human_approval_below``; None when the author is not outside."""
    if not _outside(api, pr, policy):
        return None
    return sorted(maintainer_ids(api, reviews, pr["user"]["login"], policy.human_approval_below))


def with_edit_state(api: Forge, pr: dict[str, Any], reviews: list[Any],
                    maintainers: set[int], policy: mg.Policy) -> list[Any]:
    """The reviews, with ``edit_state`` on each approval that the verdict counts.

    Only a policy with ``require_reviewed_head`` reads it: any other gets
    ``reviews`` back, and the forge is not asked. The line is never read from the
    REST body. ``edit_state`` is built here from one answer of the forge, and a
    key of that name that a review already carried is dropped, so nothing else
    can supply it.

    The approvals are those of ``mg.approvals_at_head`` for these maintainers,
    joined to the answer by review id. One that the answer lacks, and a record
    that is not usable, are refused: a review is never read as unedited because
    the forge was silent. A pull request with no such approval has nothing to
    read, so the forge is not asked.
    """
    if not policy.require_reviewed_head:
        return reviews
    if policy.human_approval_below:
        # The approval of a person can be needed as well, also with `require_app_approval`.
        policy = replace(policy, require_app_approval=False)
    counted = {item["id"] for item in mg.approvals_at_head(
        reviews, pr["head"]["sha"], pr["user"]["login"], maintainers, policy)}
    states = api.review_edit_state(pr["number"]) if counted else {}
    attached: list[Any] = []
    for item in reviews:
        review = {key: value for key, value in item.items() if key != "edit_state"}
        if item["id"] in counted:
            state = states.get(item["id"]) if isinstance(states, dict) else None
            if not mg.edit_state_usable(state):
                raise ApiError("review_edit_state_unusable")
            review["edit_state"] = {"body": state["body"],
                                    "last_edited_at": state["last_edited_at"]}
        attached.append(review)
    return attached


#: How long the reads of one run may wait for a forge that does not answer. The job
#: has ten minutes, and it still has to write the pending statuses after the reads.
MAX_SILENCE_SECONDS = 120.0
#: Wall-clock budget across all clean-refresh git proofs in one run. Once reached,
#: remaining proofs return False instead of aborting the run, so statuses still publish.
MAX_CLEAN_REFRESH_SECONDS = 120.0


class Silence:
    """Refuses further reads once the forge left too many of them without an answer.

    A call that ended without an answer counts with its whole time, so also with the
    answered requests before the failed one. A call that ended in any other way does
    not count, so a long list of pull requests alone does not use the time up.
    ``proof_seconds`` tracks clean-refresh git proof time separately so exhausting it
    skips further proofs without aborting ordinary reads or status publication.
    ``proven_refreshes`` caches successful clean-refresh git proofs by immutable
    ``(reviewed_base, reviewed_head, base_sha, head)`` tuple within one run.
    """

    def __init__(self) -> None:
        self.seconds = 0.0
        self.proof_seconds = 0.0
        self.proven_refreshes: set[tuple[str, str, str, str]] = set()

    def read(self, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if self.seconds >= MAX_SILENCE_SECONDS:
            raise ApiError("forge_read_time_exhausted")
        started = time.perf_counter()
        proof_before = self.proof_seconds
        try:
            return call(*args, **kwargs)
        except ApiError as exc:
            if exc.error_class in ("timeout", "no_status"):
                proof_elapsed = self.proof_seconds - proof_before
                self.seconds += max(0.0, (time.perf_counter() - started) - proof_elapsed)
            raise


def _detail(exc: ApiError | mg.Unusable) -> dict[str, Any]:
    return exc.detail if isinstance(exc, ApiError) else {}


@dataclass(frozen=True)
class Unread:
    """An open pull request that could not be read, and the heads seen on it, newest last."""

    number: Any
    heads: list[str]
    error: ApiError | mg.Unusable


def _read_pull(api: Forge, number: Any, mismatch: str | None = None) -> dict[str, Any]:
    """One pull request, read now. ``mismatch`` replaces the code for a wrong number."""
    pr = api.pull(number)
    if not isinstance(pr, dict):
        raise ApiError(f"{_forge_name(api)}_pull_unreadable")
    # Without a number the answer proves nothing. Each caller refuses it, with its own code.
    if pr.get("number") not in (None, number):
        raise ApiError(mismatch or f"{_forge_name(api)}_pull_number_mismatch")
    return pr


def _named_head(pr: Any, policy: mg.Policy) -> str | None:
    """The head that an answer names for an open pull request, usable or not.

    An answer that fails the scope check can still name a head that another pull
    request carries. A readable other base branch left the scope.
    """
    if not isinstance(pr, dict) or pr.get("state") == "closed":
        return None
    now, base = pr.get("head"), pr.get("base")
    head = now.get("sha") if isinstance(now, dict) else None
    ref = base.get("ref") if isinstance(base, dict) else None
    in_scope = not isinstance(ref, str) or ref == policy.base_branch
    return head if in_scope and mg.valid_sha(head) else None


CleanRefreshProof = tuple[int, tuple[str, str]]


def _verify_clean_refresh_still_valid(
    api: Forge,
    pr: dict[str, Any],
    policy: mg.Policy,
    proof: CleanRefreshProof,
    *,
    require_live_base: bool = True,
) -> bool:
    """Revalidate that the proven approval is still unedited, unrevoked, and on the live base."""
    candidate_id, target = proof
    head, author, base_sha = pr["head"]["sha"], pr["user"]["login"], pr["base"]["sha"]
    fresh_reviews = api.reviews(pr["number"])
    fresh_maintainers = maintainer_ids(api, fresh_reviews, author)
    fresh_candidate = mg.clean_refresh_candidate(
        fresh_reviews, head, author, fresh_maintainers, policy)
    if fresh_candidate is None or fresh_candidate["id"] != candidate_id:
        return False
    fresh_states = api.review_edit_state(pr["number"])
    fresh_state = fresh_states.get(candidate_id) if isinstance(fresh_states, dict) else None
    if not mg.edit_state_usable(fresh_state):
        raise ApiError("review_edit_state_unusable")
    fresh_attached = {**fresh_candidate, "edit_state": {
        "body": fresh_state["body"], "last_edited_at": fresh_state["last_edited_at"]}}
    fresh_base_changed_at = api.base_changed_at(pr["number"])
    if mg.clean_refresh_target(fresh_attached, fresh_base_changed_at, head=head) != target:
        return False
    if policy.human_approval_below and _outside(api, pr, policy):
        return False  # The author lost the permission after the proof.
    return not require_live_base or api.branch_head(policy.base_branch) == base_sha


def _prove_clean_refresh(
    api: Forge,
    pr: dict[str, Any],
    reviews: list[Any],
    maintainers: set[int],
    policy: mg.Policy,
    *,
    base_changed_read: bool,
    base_changed_at: str | None,
    silence: Silence | None = None,
    base_override: str | None = None,
) -> CleanRefreshProof | None:
    """Return ``(candidate_id, target)`` when an earlier approval proves a clean refresh."""
    head, base_sha = pr["head"]["sha"], base_override or pr["base"]["sha"]
    candidate = mg.clean_refresh_candidate(
        reviews, head, pr["user"]["login"], maintainers, policy)
    if candidate is None:
        return None
    if (silence is not None and silence.proof_seconds >= MAX_CLEAN_REFRESH_SECONDS
            and not any(k[2] == base_sha and k[3] == head for k in silence.proven_refreshes)):
        return None
    attached = candidate
    if "edit_state" not in attached:
        states = api.review_edit_state(pr["number"])
        state = states.get(candidate["id"]) if isinstance(states, dict) else None
        if not mg.edit_state_usable(state):
            raise ApiError("review_edit_state_unusable")
        attached = {**candidate, "edit_state": {
            "body": state["body"], "last_edited_at": state["last_edited_at"]}}
    if mg.clean_refresh_target(attached, None, head=head) is None:
        return None
    if not base_changed_read:
        base_changed_at = api.base_changed_at(pr["number"])
    target = mg.clean_refresh_target(attached, base_changed_at, head=head)
    if target is None:
        return None
    if base_override is None and api.branch_head(policy.base_branch) != base_sha:
        return None
    if policy.human_approval_below and _outside(api, pr, policy):
        return None  # A person approves each head of an outside pull request.
    reviewed_base, reviewed_head = target
    key = (reviewed_base, reviewed_head, base_sha, head)
    if silence is None or key not in silence.proven_refreshes:
        if silence is not None and silence.proof_seconds >= MAX_CLEAN_REFRESH_SECONDS:
            return None
        started = time.perf_counter()
        proven = api.prove_clean_refresh(reviewed_base, reviewed_head, base_sha, head) is True
        if silence is not None:
            silence.proof_seconds += max(0.0, time.perf_counter() - started)
        if not proven:
            return None
        if silence is not None:
            silence.proven_refreshes.add(key)
    # Re-read mutable review, base-change, and base-tip state after the git fetch (TOCTOU guard).
    fresh_pr = _read_pull(api, pr["number"])
    if not mg.same_refs(pr, fresh_pr, policy):
        return None
    author = pr["user"]["login"]
    if not isinstance(fresh_pr.get("user"), dict) or fresh_pr["user"].get("login") != author:
        return None
    proof: CleanRefreshProof = (candidate["id"], target)
    if not _verify_clean_refresh_still_valid(
            api, pr, policy, proof, require_live_base=base_override is None):
        return None
    return proof


def _prove_behind_clean_refresh(api: Forge, pr: dict[str, Any], comp_base: str,
                                policy: mg.Policy, silence: Silence) -> CleanRefreshProof | None:
    """Prove a behind pull request previously clean-refreshed onto ``comp_base``."""
    return silence.read(
        _prove_clean_refresh, api, pr, pr["reviews"], set(pr["maintainers"]), policy,
        base_changed_read=False, base_changed_at=None,
        silence=silence, base_override=comp_base)


def _start_of(comparison: Any) -> Any:
    """The merge base that a comparison names: the base commit that the head started from."""
    ancestor = comparison.get("merge_base_commit") if isinstance(comparison, dict) else None
    return ancestor.get("sha") if isinstance(ancestor, dict) else None


def _prove_stale_clean_refresh(api: Forge, pr: dict[str, Any], policy: mg.Policy,
                               silence: Silence) -> CleanRefreshProof | None:
    """``_prove_behind_clean_refresh`` for the preview, when ``pr`` is behind the live tip."""
    if mg.clean_refresh_candidate(pr["reviews"], pr["head"]["sha"], pr["user"]["login"],
                                  set(pr["maintainers"]), policy) is None:
        return None  # No approval to prove: nothing to read, and no read that can fail.
    if (silence.proof_seconds >= MAX_CLEAN_REFRESH_SECONDS
            and not any(k[3] == pr["head"]["sha"] for k in silence.proven_refreshes)):
        return None  # No time for a new proof. The base of a cached one is known only after the reads.
    tip = silence.read(api.branch_head, policy.base_branch)
    if not mg.valid_sha(tip):
        return None
    start = _start_of(silence.read(api.compare, tip, pr["head"]["sha"]))
    if not mg.valid_sha(start) or start == tip:
        return None
    return _prove_behind_clean_refresh(api, pr, start, policy, silence)


def _clean_refresh_proven(
    api: Forge,
    pr: dict[str, Any],
    reviews: list[Any],
    maintainers: set[int],
    policy: mg.Policy,
    *,
    base_changed_read: bool,
    base_changed_at: str | None,
    silence: Silence | None = None,
) -> bool:
    """Whether an earlier configured-reviewer approval proves ``pr`` is a clean refresh."""
    return _prove_clean_refresh(
        api, pr, reviews, maintainers, policy,
        base_changed_read=base_changed_read, base_changed_at=base_changed_at, silence=silence,
    ) is not None


def _plan_with_clean_refresh(snapshot: list[dict[str, Any]], policy: mg.Policy,
                             approved_refresh: dict[int, CleanRefreshProof] | set[int]
                             ) -> dict[str, tuple[str, str]]:
    """``mg.review_plan`` with proven clean-refresh pull requests promoted to success."""
    if not approved_refresh:
        return mg.review_plan(snapshot, policy)
    result: dict[str, tuple[str, str]] = {}
    for pr in snapshot:
        head = pr["head"]["sha"]
        verdict = mg.review_plan([pr], policy)[head]
        if (pr["number"] in approved_refresh and not pr["draft"]
                and verdict in mg.CLEAN_REFRESH_VERDICTS):
            verdict = ("success", "approved_clean_refresh")
        if head not in result or mg.SEVERITY[verdict[0]] > mg.SEVERITY[result[head][0]]:
            result[head] = verdict
    return result


def _deep_read(api: Forge, number: Any, heads: list[str], policy: mg.Policy,
               request: dispatch.Request | None,
               approved_refresh: dict[int, CleanRefreshProof] | set[int] | None = None,
               silence: Silence | None = None,
               own: set[str] | None = None) -> dict[str, Any] | None:
    """One pull request with its review evidence, or None when it closed meanwhile.

    None also when it is from a fork and moved to a head in ``own``. The head it
    carries now is added to ``heads`` before anything else is read.
    """
    pr = _read_pull(api, number, "request_target_changed" if request else None)
    if request and not request.matches(pr, policy):
        raise ApiError("request_target_changed")
    if pr.get("state") == "closed" and pr.get("number") is not None:
        return None
    head = _named_head(pr, policy)
    if own and head in own and not mg.head_in_repository(pr, policy):
        return None
    if head is not None:
        heads.append(head)
    if not mg.pull_scope(pr, policy):
        raise ApiError(f"{_forge_name(api)}_pull_scope_unusable")
    pr["reviews"] = api.reviews(pr["number"])
    pr["head_committed_at"] = api.commit_time(pr["head"]["sha"])
    pr["maintainers"] = sorted(maintainer_ids(api, pr["reviews"], pr["user"]["login"]))
    pr["reviews"] = with_edit_state(api, pr, pr["reviews"], set(pr["maintainers"]), policy)
    pr["base_changed_at"] = None
    # Evidence that the verdict cannot use is a failure of this pull request.
    ordinary = replace(policy, human_approval_below=None)
    verdict = mg.review_plan([pr], ordinary)[pr["head"]["sha"]]
    if verdict[0] == "success":
        # Only an approval that would count is worth the read.
        pr["base_changed_at"] = api.base_changed_at(number)
        verdict = mg.review_plan([pr], ordinary)[pr["head"]["sha"]]
        if policy.human_approval_below and verdict[0] == "success":
            pr["final_approvers"] = _final_approvers(api, pr, pr["reviews"], policy)
            # Raise here on an unusable approval, so it does not stop the plan of every pull request.
            mg.review_plan([pr], policy)
    elif (approved_refresh is not None and not pr["draft"] and policy.allow_clean_refresh
          and verdict in mg.CLEAN_REFRESH_VERDICTS):
        proof = _prove_clean_refresh(api, pr, pr["reviews"], set(pr["maintainers"]), policy,
                                     base_changed_read=False, base_changed_at=None,
                                     silence=silence)
        if proof is not None:
            if isinstance(approved_refresh, dict):
                approved_refresh[pr["number"]] = proof
            else:
                approved_refresh.add(pr["number"])
    return pr


def collect_reviews(api: Forge, known_heads: set[str] | Counter[str], policy: mg.Policy,
                    request: dispatch.Request | None = None,
                    unread: list[Unread] | None = None,
                    silence: Silence | None = None,
                    only: int | None = None,
                    approved_refresh: dict[int, CleanRefreshProof] | set[int] | None = None
                    ) -> list[dict[str, Any]]:
    """List first (recording every head), then deep-read each open pull, oldest first.

    A pull request that cannot be read goes to ``unread`` and the others are
    still read. Without that list, the first failure ends the collection. A
    listing that is not usable always does.

    ``known_heads`` gets every head once for each listed pull request that
    carries it, as listed or as read, so a ``Counter`` sees a shared head even
    when one of its pull requests cannot be read. With ``only``, the listing still
    gives every head, and that pull request alone is read.

    A pull request from a fork is left out when one of this repository has the same
    head, because a status belongs to the commit. ``only`` still finds it.

    The four refusal codes for a listing and a pull request name the forge:
    ``github_...`` is unchanged on GitHub, and Forgejo gets ``forgejo_...``.
    """
    forge = _forge_name(api)
    silence = silence or Silence()
    listing = api.pulls()
    if not isinstance(listing, list):
        raise ApiError(f"{forge}_pull_listing_unusable")
    listed = [entry.get("head") if isinstance(entry, dict) else None for entry in listing]
    usable = [head["sha"] for head in listed
              if isinstance(head, dict) and mg.valid_sha(head.get("sha"))]
    if len(usable) != len(listing):
        known_heads.update(usable)
        raise ApiError(f"{forge}_pull_listing_head_unusable")
    own = {entry["head"]["sha"] for entry in listing if mg.head_in_repository(entry, policy)}
    listing = [entry for entry in listing if entry["head"]["sha"] not in own
               or mg.head_in_repository(entry, policy) or only is not None and entry.get("number") == only]
    known_heads.update(entry["head"]["sha"] for entry in listing)
    # The adapters read every page first, so this is the order of the whole list.
    listing = sorted(listing, key=lambda entry: (
        entry["number"] if type(entry.get("number")) is int else float("inf")))
    if request:
        # Preserve the shared-head refusal without deep-reading unrelated pulls.
        listing = [entry for entry in listing if entry["head"]["sha"] == request.head]
        if len(listing) != 1 or listing[0].get("number") != request.number:
            raise ApiError("request_target_not_unique")
    if only is not None:
        listing = [entry for entry in listing if entry.get("number") == only]
    snapshot: list[dict[str, Any]] = []
    for entry in listing:
        number, heads = entry.get("number"), [entry["head"]["sha"]]
        pr = None
        try:
            pr = silence.read(_deep_read, api, number, heads, policy, request,
                              approved_refresh, silence, own if only is None else None)
        except (ApiError, mg.Unusable) as exc:
            if unread is None:
                raise
            unread.append(Unread(number, heads, exc))
        known_heads.update(set(heads[1:]) - {heads[0]})
        if pr is not None:
            snapshot.append(pr)
    return snapshot


def run_review(api: Forge, policy: mg.Policy, apply: bool, event_head: str | None) -> dict[str, Any]:
    known = {event_head} if mg.valid_sha(event_head) else set()
    unread: list[Unread] = []
    silence = Silence()
    try:
        approved_refresh: dict[int, CleanRefreshProof] = {}
        snapshot = collect_reviews(api, known, policy, unread=unread, silence=silence,
                                   approved_refresh=approved_refresh)
        plan = _plan_with_clean_refresh(snapshot, policy, approved_refresh)
        set_aside: dict[str, str] = {}
        own = {pr["head"]["sha"] for pr in snapshot if mg.head_in_repository(pr, policy)}
        for pr in snapshot:
            head = pr["head"]["sha"]
            try:
                current = silence.read(_read_pull, api, pr["number"])
            except ApiError as exc:
                unread.append(Unread(pr["number"], [head], exc))
                continue
            if not mg.same_refs(pr, current, policy):
                # A normal race. The head it moved to can belong to another pull
                # request in this run, so that one is no longer decided either,
                # unless a fork moved to the head of a pull request of this repository.
                now = current.get("head")
                moved = now.get("sha") if isinstance(now, dict) else None
                holds = mg.valid_sha(moved) and (
                    moved not in own or mg.head_in_repository(current, policy))
                for sha in {head, moved} if holds else {head}:
                    set_aside[sha] = "review_snapshot_refs_changed"
        for item in unread:
            set_aside.update(dict.fromkeys(item.heads, "review_snapshot_unavailable"))
        # Only for a head this run knows, and never over a stricter verdict.
        for head in known & set_aside.keys():
            if plan.get(head, ("success",))[0] == "success":
                plan[head] = ("pending", set_aside[head])
        # A head whose review verdict is a success can still be blocked by a
        # required check that never ran. The roll-up then simply lacks the
        # context, so the status has to name it (#14); a present-but-red run
        # stays the checks context's signal, not this one.
        approved = sorted({pr["head"]["sha"] for pr in snapshot
                           if plan[pr["head"]["sha"]][0] == "success"})
        for head in approved:
            try:
                missing = mg.missing_required_check(
                    silence.read(api.check_runs, head), head, policy)
            except (mg.Unusable, ApiError) as exc:
                # A check snapshot that cannot be read for this head is local to
                # it: the other heads still get their status, and this one names
                # the reason instead of aborting the whole run. ApiError covers
                # transport failures and incomplete pagination as well.
                plan[head] = ("pending", f"required_check_unknown: {exc}")
                continue
            if missing is not None:
                plan[head] = ("pending", f"required_check_missing: {missing}")
        if any(verdict == ("success", "approved_clean_refresh") for verdict in plan.values()):
            for pr in snapshot:
                head = pr["head"]["sha"]
                if plan.get(head) != ("success", "approved_clean_refresh"):
                    continue
                proof = approved_refresh.get(pr["number"])
                if proof is None:
                    continue
                try:
                    fresh_pr = silence.read(_read_pull, api, pr["number"])
                    if (not mg.same_refs(pr, fresh_pr, policy)
                            or not isinstance(fresh_pr.get("user"), dict)
                            or fresh_pr["user"].get("login") != pr["user"]["login"]):
                        plan[head] = ("pending", "review_snapshot_refs_changed")
                        continue
                    valid = silence.read(_verify_clean_refresh_still_valid, api, pr, policy, proof)
                except (ApiError, mg.Unusable) as exc:
                    unread.append(Unread(pr["number"], [head], exc))
                    plan[head] = ("pending", "review_snapshot_unavailable")
                    continue
                if not valid:
                    plan[head] = ("pending", "review_snapshot_refs_changed")
    except (ApiError, mg.Unusable):
        if apply:
            for head in sorted(known):
                try:
                    api.publish(head, "pending", "review_snapshot_unavailable")
                except ApiError:
                    pass
        raise
    for head in known - plan.keys():
        plan[head] = ("pending", "no_open_pull_carries_head")
    if apply:
        # Every non-success verdict first. A failed revocation aborts before any
        # success is published, so a broken context cannot leave an old green.
        failed: ApiError | None = None
        for head, (state, reason) in sorted(plan.items()):
            if state == "success":
                continue
            try:
                api.publish(head, state, reason)
            except ApiError as exc:
                failed = failed or exc
        if failed:
            raise ApiError("review_publication_incomplete", failed.status,
                           failed.error_class) from failed
        for head, (state, reason) in sorted(plan.items()):
            if state == "success":
                api.publish(head, state, reason)
    if unread:
        # Every other head has its verdict; the run still fails, so that an
        # operator sees the pull request that could not be read.
        raise unread[0].error
    return {"heads": {head: verdict for head, verdict in plan.items()}}


#: Cleanup is best effort and must never threaten the report of a proven merge:
#: the job that merges has ten minutes, so the close attempt is bounded in both
#: requests and wall-clock time, and whatever is left is reported as unclosed.
MAX_CLOSES = 3
CLOSING_DEADLINE_SECONDS = 20.0


def close_referenced_issues(api: Forge, pull_number: int) -> tuple[list[int], list[int], bool]:
    """Close the issues the forge itself says this merge closes, if still open.

    The forge parses the body; the engine never does. GitHub skips its own
    auto-close when the identity that performs the merge lacks `issues: write`,
    so this repeats the same authoritative list (`closingIssuesReferences`)
    instead of reimplementing the parser.
    """
    closed: list[int] = []
    refused: list[int] = []
    unread = False
    # The budget starts before the list read: the read is cleanup traffic too.
    deadline = time.monotonic() + CLOSING_DEADLINE_SECONDS
    try:
        numbers = api.closing_issues(pull_number)
    except (ApiError, mg.Unusable):
        # The merge is proven; a cleanup that could not be evaluated is reported
        # as unread rather than as "this merge names no issues".
        return closed, refused, True
    for index, number in enumerate(numbers):
        if index >= MAX_CLOSES or time.monotonic() >= deadline:
            # Named but not attempted: reported, never silently dropped.
            refused.extend(numbers[index:])
            break
        if number == pull_number:
            continue
        try:
            issue = api.request(f"issues/{number}")
            if (not isinstance(issue, dict) or issue.get("pull_request")
                    or issue.get("state") != "open"):
                continue
            api.close_issue(number)
            closed.append(number)
        except (ApiError, mg.Unusable):
            refused.append(number)
    return closed, refused, unread


def _evidence(api: Forge, current: dict[str, Any], policy: mg.Policy,
              comparison: Any = None) -> tuple[Any, ...]:
    """Everything that the merge decision for one pull request needs, read now."""
    head, author = current["head"]["sha"], current["user"]["login"]
    reviews = api.reviews(current["number"])
    maintainers = maintainer_ids(api, reviews, author)
    reviews = with_edit_state(api, current, reviews, maintainers, policy)
    comparison = comparison or api.compare(current["base"]["sha"], head)
    approved = mg.approvals_at_head(reviews, head, author, maintainers, policy)
    base_changed_at = api.base_changed_at(current["number"]) if approved else None
    if policy.human_approval_below and approved:
        current = {**current, "final_approvers": _final_approvers(api, current, reviews, policy)}
    return (current, reviews, api.check_runs(head), api.statuses(head), comparison,
            maintainers, policy, base_changed_at)


def _refresh_still_allowed(evidence: tuple[Any, ...]) -> bool:
    current, reviews, _runs, _statuses, comparison, maintainers, policy, base_changed_at = evidence
    if not policy.allow_clean_refresh or current.get("draft"):
        return False
    head, author = current["head"]["sha"], current["user"]["login"]
    try:
        head_committed_at = mg._comparison_head_commit_time(comparison, head)
    except mg.Unusable:
        return False
    return mg.review_verdict(
        reviews, head, author, maintainers, policy, head_committed_at, base_changed_at
    ) in mg.CLEAN_REFRESH_VERDICTS


def _refresh_for_evidence(api: Forge, evidence: tuple[Any, ...],
                          silence: Silence | None = None) -> CleanRefreshProof | None:
    if not _refresh_still_allowed(evidence):
        return None
    current, reviews, _runs, _statuses, _comparison, maintainers, policy, base_changed_at = evidence
    head, author = current["head"]["sha"], current["user"]["login"]
    approved = bool(mg.approvals_at_head(reviews, head, author, maintainers, policy))
    return _prove_clean_refresh(api, current, reviews, maintainers, policy,
                                base_changed_read=approved, base_changed_at=base_changed_at,
                                silence=silence)


def _evidence_with_refresh(api: Forge, current: dict[str, Any], policy: mg.Policy,
                           comparison: Any = None,
                           silence: Silence | None = None
                           ) -> tuple[tuple[Any, ...], CleanRefreshProof | None]:
    evidence = _evidence(api, current, policy, comparison)
    proof = _refresh_for_evidence(api, evidence, silence=silence)
    if proof is not None:
        evidence = _evidence(api, current, policy, None)
        if (not _refresh_still_allowed(evidence)
                or not _verify_clean_refresh_still_valid(api, current, policy, proof)):
            proof = None
    return evidence, proof


def _decide_with_refresh(api: Forge, current: dict[str, Any], policy: mg.Policy,
                         comparison: Any = None,
                         silence: Silence | None = None
                         ) -> tuple[bool, str, CleanRefreshProof | None]:
    evidence, proof = _evidence_with_refresh(api, current, policy, comparison, silence=silence)
    eligible, reason = mg.merge_decision(*evidence, clean_refresh_proven=proof is not None)
    return eligible, reason, proof


def _decide(api: Forge, current: dict[str, Any], policy: mg.Policy,
            comparison: Any = None, silence: Silence | None = None) -> tuple[bool, str]:
    eligible, reason, _refresh = _decide_with_refresh(
        api, current, policy, comparison, silence=silence)
    return eligible, reason


class MergeRunFailed(ApiError):
    """The first error of a merge run that landed nothing, or of a preview of one.

    ``decisions`` is what the run would have returned.
    """

    def __init__(self, error: ApiError | mg.Unusable, decisions: Any) -> None:
        super().__init__(str(error), getattr(error, "status", None),
                         getattr(error, "error_class", None))
        self.decisions = decisions


#: GitHub computes the mergeability in the background, and the first read of a pull
#: request starts that. One run waits this long, for this many pull requests.
MERGEABILITY_WAIT_SECONDS = 5.0
MAX_MERGEABILITY_WAITS = 3
MERGEABILITY = {"behind": "behind", "dirty": "conflict", "blocked": "blocked",
                "unstable": "unstable"}


def _mergeability(pr: dict[str, Any]) -> str:
    """The state behind ``mergeability_not_clean``, as one of our own words."""
    state = pr.get("mergeable_state")
    if pr.get("mergeable") is None or state == "unknown":
        return "not_computed"
    known = MERGEABILITY.get(state) if isinstance(state, str) else None
    return known or ("conflict" if pr["mergeable"] is False else "other")


def _count_move(counts: Counter[str], pr: Any, head: str, policy: mg.Policy) -> None:
    """Count the head a pull request moved to, so that a later one is refused as shared.

    The move of a fork holds nothing: the gate never merges it.
    """
    now = _named_head(pr, policy)
    if now is not None and now != head and mg.head_in_repository(pr, policy):
        counts[now] += 1


def _landed(api: Forge, number: int, head: str, policy: mg.Policy,
            counts: Counter[str]) -> bool | None:
    """Whether this head is merged into the base branch, or None when that is unknown."""
    try:
        pr = _read_pull(api, number)
    except (ApiError, mg.Unusable):
        return None
    _count_move(counts, pr, head, policy)
    if pr.get("number") is None:
        return None
    if pr.get("merged") is False:
        return False
    now, base = pr.get("head"), pr.get("base")
    return True if (pr.get("merged") is True and pr.get("state") == "closed"
                    and isinstance(now, dict) and now.get("sha") == head
                    and isinstance(base, dict) and base.get("ref") == policy.base_branch) else None


def _merge(api: Forge, decision: dict[str, Any], current: dict[str, Any], policy: mg.Policy,
           counts: Counter[str]) -> ApiError | None:
    """Merge, and record what is proven. The error comes back unless the merge landed.

    The text of the commit comes from ``current``, the read that the decision used.

    Only an answer that refuses the request, together with a pull request that is
    not merged, proves that nothing lands: after a lost answer or a server error
    the forge can still complete the merge.
    """
    number, head = decision["number"], decision["head"]
    try:
        api.merge(number, head, *mg.merge_text(current, policy))
    except ApiError as exc:
        decision.update(exc.detail)
        landed = (True if isinstance(exc, MergeLanded)
                  else _landed(api, number, head, policy, counts))
        if landed is not True:
            decision["reason"] = str(exc)
            refused = exc.status is not None and 400 <= exc.status < 500 and exc.status != 408
            if landed is None or not refused:
                decision["merge_unproven"] = True
            return exc
        decision["merge_error"] = str(exc)
    decision["merged"] = True
    return None


@dataclass
class _Queue:
    """The open pull requests that one run decides, oldest first, and what it found."""

    api: Forge
    policy: mg.Policy
    request: dispatch.Request | None = None
    #: Also hand out a pull request whose base branch moved on, with the new base.
    stale: bool = False
    #: Read this pull request alone, and go on after a blocker to find the others.
    only: int | None = None
    #: Give every pull request a reason, also after the base branch could not be read.
    every: bool = False
    base_error: ApiError | mg.Unusable | None = None
    silence: Silence = field(default_factory=Silence)
    counts: Counter[str] = field(default_factory=Counter)
    errors: list[ApiError | mg.Unusable] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    #: With ``stale``: the earlier clean refresh of a behind pull request, by number.
    behind_proofs: dict[int, CleanRefreshProof | None] = field(default_factory=dict)

    def unreadable(self, decision: dict[str, Any], exc: ApiError | mg.Unusable) -> None:
        if self.request:
            raise exc
        self.errors.append(exc)
        self.refuse(decision, str(exc), **_detail(exc))

    def refuse(self, decision: dict[str, Any], reason: str, **detail: Any) -> bool:
        """Record why the gate refuses, and say whether this pull request is settled."""
        if self.only is None:
            decision.update(detail, reason=reason)
            return True
        blockers = decision.setdefault("blockers", [])
        if all(item["code"] != reason for item in blockers):
            blockers.append({"code": reason, **detail})
        return False

    def undecided(self) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Each pull request that needs the merge decision: its record, and the pull read now.

        Any other one already has its reason in ``decisions``. The caller can act on
        one before the next is read, so each read sees what that changed.
        """
        api, policy, request, silence = self.api, self.policy, self.request, self.silence
        counts, waits = self.counts, MAX_MERGEABILITY_WAITS
        unread: list[Unread] = []
        approved_refresh: dict[int, CleanRefreshProof] = {}
        snapshot = collect_reviews(api, counts, policy, request, None if request else unread,
                                   silence, self.only, approved_refresh=approved_refresh)
        plan = _plan_with_clean_refresh(snapshot, policy, approved_refresh)
        for item in unread:
            self.decisions.append({"number": item.number, "head": item.heads[-1],
                                   "eligible": False, "merged": False})
            self.unreadable(self.decisions[-1], item.error)
        for pr in snapshot:
            head, base, number = pr["head"]["sha"], pr["base"]["sha"], pr["number"]
            decision = {"number": number, "head": head, "eligible": False, "merged": False}
            self.decisions.append(decision)
            if counts[head] > 1 and self.refuse(decision, "shared_head"):
                continue
            # A preview looks past a base update, so an earlier refresh can still count.
            if self.stale and policy.allow_clean_refresh and plan[head] in mg.CLEAN_REFRESH_VERDICTS:
                try:
                    self.behind_proofs[number] = _prove_stale_clean_refresh(api, pr, policy, silence)
                except (ApiError, mg.Unusable) as exc:
                    self.unreadable(decision, exc)
                    continue
            if (plan[head][0] != "success" and not self.behind_proofs.get(number)
                    and self.refuse(decision, plan[head][1])):
                continue
            if self.base_error:
                self.unreadable(decision, self.base_error)
                continue
            # The list view carries no mergeable/changed_files: re-read the PR.
            try:
                current = silence.read(api.pull, number)
                _count_move(counts, current, head, policy)
                if (waits and mg.same_refs(pr, current, policy)
                        and _mergeability(current) == "not_computed"):
                    waits -= 1
                    time.sleep(MERGEABILITY_WAIT_SECONDS)
                    current = silence.read(api.pull, number)
                    _count_move(counts, current, head, policy)
            except (ApiError, mg.Unusable) as exc:
                self.unreadable(decision, exc)
                continue
            tip = None
            try:
                changed = (not mg.same_refs(pr, current, policy)
                           or (request and not request.matches(current, policy)))
                if not changed:
                    # GitHub names the base as it was at the last update of the pull request.
                    tip = api.branch_head(policy.base_branch)
                    changed = tip != base and not (self.stale and mg.valid_sha(tip))
            except (ApiError, mg.Unusable) as exc:
                self.unreadable(decision, exc)
                self.base_error = exc
                if self.every:
                    continue
                return  # Every pull request needs the base branch.
            # There is no tip when the pull request itself changed: nothing is left to decide.
            if changed and (self.refuse(decision, "refs_changed") or not mg.valid_sha(tip)):
                continue
            yield decision, {**current, "base": {**current["base"], "sha": tip}}


def run_merge(api: Forge, policy: mg.Policy, apply: bool) -> list[dict[str, Any]]:
    """Merge the oldest eligible pull request, and say why each older one was not.

    A dry run decides every open pull request, each one alone against the base as it
    is now. An applied run merges the first eligible one of that list. It reads that
    one again just before the merge, and leaves it out when its refs changed.

    A pull request that cannot be read, or whose merge the forge refused, gets the
    error code as its reason, and the run goes on. A merge that may have landed
    stops it, because the base may have moved, and so does a base branch that
    cannot be read. When nothing landed (in a dry run: when nothing is eligible, or
    the base branch could not be read), the first such error ends the run. An
    explicit request has one target, so there every error ends the run.
    """
    request = None
    if policy.request_sender_id is not None:
        if not trusted_context(policy, "merge"):
            raise ApiError("request_context_required")
        request = dispatch.receive(api, policy)
    queue = _Queue(api, policy, request, every=not apply)
    errors, decisions = queue.errors, queue.decisions
    for decision, current in queue.undecided():
        try:
            eligible, reason, refresh_proof = queue.silence.read(
                _decide_with_refresh, api, current, policy, silence=queue.silence)
            if eligible and apply:
                if not request:
                    # The merge call names the head, but not the base branch.
                    latest = queue.silence.read(api.pull, decision["number"])
                    _count_move(queue.counts, latest, decision["head"], policy)
                    if not mg.same_refs(current, latest, policy):
                        eligible, reason = False, "refs_changed"
                if eligible and refresh_proof is not None:
                    live_tip = queue.silence.read(api.branch_head, policy.base_branch)
                    if live_tip != current["base"]["sha"]:
                        eligible, reason = False, "refs_changed"
                    else:
                        fresh_evidence = queue.silence.read(_evidence, api, current, policy, None)
                        fresh_refresh = (
                            _refresh_still_allowed(fresh_evidence)
                            and queue.silence.read(
                                _verify_clean_refresh_still_valid,
                                api, current, policy, refresh_proof,
                            )
                        )
                        eligible, reason = mg.merge_decision(
                            *fresh_evidence, clean_refresh_proven=fresh_refresh)
        except (ApiError, mg.Unusable) as exc:
            queue.unreadable(decision, exc)
            continue
        decision.update(eligible=eligible, reason=reason)
        if reason == "mergeability_not_clean":
            decision["mergeability"] = _mergeability(current)
        if eligible and apply:
            if request:
                request.confirm(api, policy)
            error = _merge(api, decision, current, policy, queue.counts)
            if error is not None:
                errors.append(error)
                if request or decision.get("merge_unproven"):
                    break
                continue
            if request:
                break  # Only the requested merge. No separate issue writes.
            closed, refused, unread = close_referenced_issues(api, decision["number"])
            # Present only when there is something to report, so an ordinary merge
            # keeps the envelope the fixture cases and consumers already know.
            if closed:
                decision["issues_closed"] = closed
            if refused:
                decision["issues_unclosed"] = refused
            if unread:
                decision["issues_unread"] = True
            # One admitted merge per run; the base moved, so the next run decides.
            break
    if errors and (queue.base_error or not any(
            item["merged" if apply else "eligible"] for item in decisions)):
        raise MergeRunFailed(errors[0], decisions) from errors[0]
    return decisions


#: The most members of a previewed batch.
MAX_BATCH_SIZE = 8


def _batch_candidate(api: Forge, current: dict[str, Any],
                     policy: mg.Policy,
                     silence: Silence | None = None,
                     proof: CleanRefreshProof | None = None
                     ) -> tuple[batch.Candidate | None, str]:
    """The pull request as a member, or the reason of the gate that keeps it out.

    A batch saves the base update. A pull request that is behind the base is therefore
    decided against the commit it started from, by the same decision as any other.
    """
    base, head = current["base"]["sha"], current["head"]["sha"]
    comparison = api.compare(base, head)
    start = _start_of(comparison)
    if (mg.valid_sha(start) and start != base
            and current.get("mergeable_state") in ("clean", "behind")):
        current = {**current, "mergeable_state": "clean", "base": {**current["base"], "sha": start}}
        comparison = api.compare(start, head)
    if proof is None:
        eligible, reason = _decide(api, current, policy, comparison, silence=silence)
    else:
        # The proof is already made, onto the start and not the live tip. Read all evidence after it.
        evidence = _evidence(api, current, policy, comparison)
        proven = _refresh_still_allowed(evidence) and _verify_clean_refresh_still_valid(
            api, current, policy, proof, require_live_base=False)
        eligible, reason = mg.merge_decision(*evidence, clean_refresh_proven=proven)
        if proven and reason == "review_status_not_success":
            # A review run cannot prove a head that is behind the live tip, so its status waits.
            codes = mg.merge_blockers(*evidence, clean_refresh_proven=True)
            reason = next((code for code in codes if code != "review_status_not_success"), "eligible")
            eligible = reason == "eligible"
    if not eligible and reason != "sensitive_paths":
        return None, reason
    paths = mg.changed_paths(comparison, current["changed_files"], current["base"]["sha"])
    return batch.Candidate(current["number"], head, tuple(paths), not eligible), reason


def run_batch(api: Forge, policy: mg.Policy) -> dict[str, Any]:
    """Show which pull requests could land together, and why each other one could not.

    Nothing is written. A read that fails ends the run with an error after all the
    others, because the counts are then not complete.
    """
    queue = _Queue(api, policy, stale=True)
    ready: list[tuple[dict[str, Any], batch.Candidate]] = []
    for decision, current in queue.undecided():
        try:
            candidate, reason = queue.silence.read(
                _batch_candidate, api, current, policy, silence=queue.silence,
                proof=queue.behind_proofs.get(decision["number"]))
        except (ApiError, mg.Unusable) as exc:
            queue.unreadable(decision, exc)
            continue
        decision["reason"] = reason
        if reason == "mergeability_not_clean":
            decision["mergeability"] = _mergeability(current)
        if candidate is not None:
            ready.append((decision, candidate))
    candidates = [candidate for _, candidate in ready]
    planned = batch.plan(candidates, MAX_BATCH_SIZE)
    for decision, candidate in ready:
        decision["reason"] = planned.left_out.get(candidate.number)  # None: a member.
    left_out = [{name: value for name, value in item.items() if name not in ("eligible", "merged")}
                for item in queue.decisions if item["reason"] is not None]
    result = {
        "batch": [{"number": item.number, "head": item.head} for item in planned.members],
        "left_out": left_out,
        "ready": len(ready),
        "reasons": dict(Counter(item["reason"] for item in left_out)),
        "empty_by_order": not planned.members and any(
            batch.plan(pair, 2).members for pair in combinations(candidates, 2)),
    }
    if queue.errors:
        raise MergeRunFailed(queue.errors[0], result) from queue.errors[0]
    return result


def _unlisted_state(api: Forge, number: int, policy: mg.Policy) -> str | None:
    """Why the list of open pull requests does not have this one.

    None means that it belongs there now, so it changed during the run.
    """
    try:
        pr = _read_pull(api, number)
    except ApiError as exc:
        # The list was readable, so this is not a missing permission.
        if exc.status == 404:
            return "not_found"
        raise
    state, merged, base = pr.get("state"), pr.get("merged"), pr.get("base")
    ref = base.get("ref") if isinstance(base, dict) else None
    known = (state == "open" and isinstance(ref, str)
             or state == "closed" and type(merged) is bool)
    if pr.get("number") is None or not known:
        raise ApiError(f"{_forge_name(api)}_pull_scope_unusable")
    if state == "closed":
        return "merged" if merged else "closed"
    if ref != policy.base_branch:
        return "other_base"
    return "draft" if pr.get("draft") is True else None


#: The conclusions with which ``explain`` shows a check as failed.
_FAILED = frozenset({"failure", "timed_out", "startup_failure"})


def _explained_checks(runs: Any, statuses: Any, head: str,
                      policy: mg.Policy) -> dict[str, dict[str, Any]]:
    """For each code about check runs: the fields that ``explain`` adds to its blocker.

    ``checks`` holds the names. ``state`` says how to show the runs: it picks a
    text and is no part of the decision.
    """
    found: dict[str, tuple[list[str], list[dict[str, Any]]]] = {}
    try:
        for code, names, runs_of_code in mg.check_findings(runs, statuses, head, policy):
            if names:
                entry = found.setdefault(code, ([], []))
                entry[0].extend(names)
                entry[1].extend(runs_of_code)
    except mg.Unusable:
        pass  # The decision gives this code itself.

    def failed(run: dict[str, Any]) -> bool:
        return run.get("status") == "completed" and run.get("conclusion") in _FAILED

    # A failed run is never green, so it is under one of the codes.
    any_failed = any(failed(run) for _, blocking in found.values() for run in blocking)
    result: dict[str, dict[str, Any]] = {}
    for code, (names, blocking) in found.items():
        result[code] = {"checks": list(dict.fromkeys(names))}
        if not blocking:  # A missing run.
            continue
        if any(map(failed, blocking)):
            result[code]["state"] = "failed"
        elif all(run.get("status") == "completed" for run in blocking):
            result[code]["state"] = "not_passed"
        # On Forgejo a job that waits for a failed one is not finished, and never runs.
        elif not any_failed:
            result[code]["state"] = "unfinished"
    return result


def run_explain(api: Forge, policy: mg.Policy, number: int) -> dict[str, Any]:
    """Every blocker of one pull request, found by the code that decides a merge.

    Nothing is written. The first blocker is the reason that a merge run gives. A
    read that fails is a blocker too, and ends the run with an error, because what
    it hides is unknown.
    """
    queue = _Queue(api, policy, only=number)
    accepted = None
    for decision, current in queue.undecided():
        try:
            evidence, proof = queue.silence.read(
                _evidence_with_refresh, api, current, policy, silence=queue.silence)
        except (ApiError, mg.Unusable) as exc:
            queue.unreadable(decision, exc)
            continue
        refresh = proof is not None
        # Grouped by code first: ``refuse`` keeps only the first record of a code.
        checks = _explained_checks(evidence[2], evidence[3], current["head"]["sha"], policy)
        for code in mg.merge_blockers(*evidence, clean_refresh_proven=refresh):
            state = ({"mergeability": _mergeability(current)}
                     if code == "mergeability_not_clean" else
                     {"state": "draft"} if code == "pull_not_ready" and current["draft"] else
                     checks.get(code, {}))
            queue.refuse(decision, code, **state)
        accepted = mg.merge_decision(*evidence, clean_refresh_proven=refresh)[1]
    found = queue.decisions[0] if queue.decisions else {"head": None}
    if not found.get("blockers") and accepted is None:
        # The listing has every open pull request into the base branch, and not this one.
        try:
            why = queue.silence.read(_unlisted_state, api, number, policy)
            queue.refuse(found, "pull_not_ready", **({"state": why} if why else {}))
        except ApiError as exc:
            queue.unreadable(found, exc)
    blockers = found.get("blockers", [])
    result = {"number": number, "head": found["head"], "eligible": not blockers,
              "reason": blockers[0]["code"] if blockers else accepted,
              "blockers": reasons.describe(blockers)}
    if queue.errors:
        raise MergeRunFailed(queue.errors[0], result) from queue.errors[0]
    return result


#: Grace window in which a newly updated live-tip head with no required check
#: run listed yet still holds behind candidates as in-flight.
ADVANCE_MISSING_RUN_GRACE_SECONDS = 600
ADVANCE_CLOCK_SKEW_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _missing_run_is_young(head_committed_at: Any) -> bool:
    """Whether ``head_committed_at`` falls in ``[-60s, +600s)`` relative to the current time.

    The clock is read here and not at the start of the run: a head can be made while the
    run reads other pull requests, and then looks too far in the future.
    """
    if not isinstance(head_committed_at, str) or not head_committed_at:
        return False
    try:
        committed = mg._timestamp(head_committed_at, "invalid_head_commit_time")
    except mg.Unusable:
        return False
    age = (_utcnow() - committed).total_seconds()
    return -ADVANCE_CLOCK_SKEW_SECONDS <= age < ADVANCE_MISSING_RUN_GRACE_SECONDS


def _advance_ci_state(runs: Any, statuses: Any, head: str, policy: mg.Policy, *,
                      head_committed_at: Any = None) -> tuple[str | None, bool]:
    remaining = [(code, blocking) for code, _names, blocking
                 in mg.check_findings(runs, statuses, head, policy)
                 if code != "review_status_not_success"]
    if not remaining:
        return None, False
    latest_statuses: dict[str, dict[str, Any]] = {}
    for status in statuses:
        key = status["context"]
        if key != policy.gate_context and (key not in latest_statuses or status["id"] > latest_statuses[key]["id"]):
            latest_statuses[key] = status
    status_failed = any(s.get("state") not in ("success", "pending") for s in latest_statuses.values())
    status_pending = any(s.get("state") == "pending" for s in latest_statuses.values())
    missing_young = _missing_run_is_young(head_committed_at)
    in_flight = (not status_failed) and all(
        (code == "additional_status_not_green" and status_pending)
        or (code == "required_check_run_missing" and missing_young)
        or (code in ("required_check_not_success", "additional_check_not_green")
            and bool(blocking) and all(run.get("status") != "completed" for run in blocking))
        for code, blocking in remaining)
    return remaining[0][0], in_flight


def _adv(number: int, head: str, **extra: Any) -> dict[str, Any]:
    return {"number": number, "head": head, "eligible": False, "update_requested": False, **extra}


def _listed_heads(api: Forge, policy: mg.Policy) -> dict[Any, str | None]:
    """The head of each listed pull request of this repository. A run never advances a fork."""
    listing = api.pulls()
    if not isinstance(listing, list) or not all(isinstance(item, dict) for item in listing):
        raise ApiError(f"{_forge_name(api)}_pull_listing_unusable")
    return {item.get("number"): _named_head(item, policy) for item in listing
            if mg.head_in_repository(item, policy)}


def run_advance(api: Forge, policy: mg.Policy, apply: bool) -> list[dict[str, Any]]:
    """Advance at most one approved behind pull request onto the live base branch."""
    if not policy.advance_enabled:
        return []
    counts, unread, approved_refresh = Counter(), [], {}
    silence, errors, decisions, waits = Silence(), [], [], MAX_MERGEABILITY_WAITS
    started = _listed_heads(api, policy)
    snapshot = collect_reviews(api, counts, policy, unread=unread, silence=silence,
                               approved_refresh=approved_refresh)
    plan = _plan_with_clean_refresh(snapshot, policy, approved_refresh)
    for item in unread:
        decisions.append(_adv(item.number, item.heads[-1], reason=str(item.error), **_detail(item.error)))
        errors.append(item.error)
    try:
        live_tip = silence.read(api.branch_head, policy.base_branch)
    except (ApiError, mg.Unusable) as exc:
        decisions.extend(_adv(p["number"], p["head"]["sha"], reason=str(exc), **_detail(exc)) for p in snapshot)
        raise MergeRunFailed(exc, decisions) from exc
    ordinary_ready = ordinary_in_flight = sensitive_ready = False
    ord_cands, sens_cands = [], []
    for pr in snapshot:
        number, head = pr["number"], pr["head"]["sha"]
        decision = _adv(number, head)
        decisions.append(decision)
        if counts[head] > 1 or pr["draft"]:
            decision["reason"] = "shared_head" if counts[head] > 1 else "pull_request_is_draft"
            continue
        try:
            current = silence.read(api.pull, number)
            if waits and mg.same_refs(pr, current, policy) and _mergeability(current) == "not_computed":
                waits -= 1
                time.sleep(MERGEABILITY_WAIT_SECONDS)
                current = silence.read(api.pull, number)
            if not mg.same_refs(pr, current, policy):
                decision["reason"] = "refs_changed"
                continue
            if not mg.head_in_repository(current, policy):
                decision["reason"] = "pull_request_from_fork"
                continue
            comparison = silence.read(api.compare, live_tip, head)
            mb = comparison.get("merge_base_commit") if isinstance(comparison, dict) else None
            start = mb.get("sha") if isinstance(mb, dict) else None
            if not mg.valid_sha(start):
                decision["reason"] = "comparison_base_mismatch"
                continue
            on_live = start == live_tip and comparison.get("status") == "ahead"
            pr_comp, comp_base = (comparison, live_tip) if on_live else (silence.read(api.compare, start, head), start)
            verdict = plan[head]
            refresh_proof = approved_refresh.get(number) if verdict[1] == "approved_clean_refresh" else None
            if (verdict[0] != "success" and not on_live and policy.allow_clean_refresh
                    and verdict in mg.CLEAN_REFRESH_VERDICTS):
                refresh_proof = _prove_behind_clean_refresh(api, pr, comp_base, policy, silence)
                if refresh_proof is not None:
                    verdict = ("success", "approved_clean_refresh")
            if verdict[0] != "success":
                decision["reason"] = verdict[1]
                continue
            if (verdict[1] != "approved_clean_refresh"
                    and mg.review_verdict(pr["reviews"], head, pr["user"]["login"], set(),
                                          policy, pr["head_committed_at"], pr["base_changed_at"])[0] != "success"):
                decision["reason"] = "configured_reviewer_required_for_automerge"
                continue
            try:
                paths = mg.changed_paths(pr_comp, current.get("changed_files"), comp_base)
            except mg.Unusable as exc:  # A decision about this pull request, as in a merge run.
                decision["reason"] = str(exc)
                continue
            is_ord = mg.dependency_update_only(paths, policy) or all(mg.ordinary(p, policy) for p in paths)
            ci_blocker, in_flight = _advance_ci_state(
                silence.read(api.check_runs, head), silence.read(api.statuses, head), head, policy,
                head_committed_at=pr["head_committed_at"])
        except (ApiError, mg.Unusable) as exc:
            decision.update(reason=str(exc), **_detail(exc))
            errors.append(exc)
            continue
        if on_live:
            if current.get("mergeable") is False or _mergeability(current) == "conflict":
                decision.update(reason="mergeability_not_clean", mergeability=_mergeability(current))
            elif ci_blocker is None:
                ordinary_ready, sensitive_ready = ordinary_ready or is_ord, sensitive_ready or not is_ord
                decision["reason"] = "advance_already_up_to_date"
            elif in_flight:
                ordinary_in_flight, sensitive_ready = ordinary_in_flight or is_ord, sensitive_ready or not is_ord
                decision["reason"] = "advance_already_up_to_date"
            else:
                decision["reason"] = ci_blocker
        elif not is_ord and not policy.advance_include_sensitive:
            decision["reason"] = "sensitive_paths"
        elif current.get("mergeable") is not True or current.get("mergeable_state") != "behind":
            decision.update(reason="mergeability_not_clean", mergeability=_mergeability(current))
        elif ci_blocker is not None:
            decision["reason"] = ci_blocker
        else:
            (ord_cands if is_ord else sens_cands).append((decision, current, pr, refresh_proof))
    hold, held = (("advance_ordinary_ready", ord_cands + sens_cands) if ordinary_ready
                  else ("advance_ordinary_in_flight", ord_cands + sens_cands) if ordinary_in_flight
                  else ("advance_ordinary_first", sens_cands) if ord_cands
                  else ("advance_sensitive_ready", sens_cands) if sens_cands and sensitive_ready
                  else (None, []))
    for item, *_ in held:
        item["reason"] = hold
    pool = ord_cands if hold == "advance_ordinary_first" else ([] if hold else sens_cands)
    if not apply:
        for item, *_ in pool:
            item.update(eligible=True, reason="eligible")
    else:
        for idx, (decision, current, pr, refresh_proof) in enumerate(pool):
            number, head, author = decision["number"], decision["head"], pr["user"]["login"]
            reading_tip = False
            try:
                latest = silence.read(api.pull, number)
                reading_tip = True
                fresh_tip = silence.read(api.branch_head, policy.base_branch)
            except (ApiError, mg.Unusable) as exc:
                decision.update(reason=str(exc), **_detail(exc))
                errors.append(exc)
                if reading_tip:
                    break
                continue
            if fresh_tip != live_tip:
                decision["reason"] = "refs_changed"
                break
            if (not mg.same_refs(current, latest, policy) or latest.get("mergeable") is not True
                    or latest.get("mergeable_state") != "behind"):
                decision["reason"] = "refs_changed"
                continue
            try:
                if refresh_proof is not None:
                    if (not isinstance(latest.get("user"), dict)
                            or latest["user"].get("login") != author
                            or not silence.read(_verify_clean_refresh_still_valid, api, pr, policy,
                                                refresh_proof, require_live_base=False)):
                        decision["reason"] = "current_head_approval_required"
                        continue
                else:
                    reviews = silence.read(api.reviews, number)
                    maintainers = silence.read(maintainer_ids, api, reviews, author)
                    reviews = silence.read(with_edit_state, api, latest, reviews, maintainers, policy)
                    base_changed_at = silence.read(api.base_changed_at, number)
                    if (mg.review_verdict(reviews, head, author, maintainers, policy,
                                          pr["head_committed_at"], base_changed_at)[0] != "success"
                            or mg.review_verdict(reviews, head, author, set(), policy,
                                                 pr["head_committed_at"], base_changed_at)[0] != "success"):
                        decision["reason"] = "configured_reviewer_required_for_automerge"
                        continue
                    if policy.human_approval_below and (code := mg.outside_code({
                            **latest, "reviews": reviews, "head_committed_at": pr["head_committed_at"],
                            "base_changed_at": base_changed_at, "final_approvers": silence.read(
                                _final_approvers, api, latest, reviews, policy)}, policy)):
                        decision["reason"] = code
                        continue
                fresh_ci, _ = _advance_ci_state(
                    silence.read(api.check_runs, head), silence.read(api.statuses, head), head, policy)
                listed = silence.read(_listed_heads, api, policy)
            except (ApiError, mg.Unusable) as exc:
                decision.update(reason=str(exc), **_detail(exc))
                errors.append(exc)
                continue
            if fresh_ci is not None:
                decision["reason"] = fresh_ci
                continue
            # A head that moved during the run can be the late update of an earlier run.
            if any(listed.get(item, was) != was for item, was in started.items()):
                for item, *_ in pool[idx:]:
                    item["reason"] = "refs_changed"
                break
            try:
                api.update_branch(number, head)
            except ApiError as exc:
                decision.update(reason=str(exc), **exc.detail)
                errors.append(exc)
                if str(exc) == "advance_update_refused":
                    continue
                break
            decision.update(eligible=True, update_requested=True, reason="advance_update_requested")
            for later, *_ in pool[idx + 1:]:
                later["reason"] = "advance_one_per_run"
            break
    if errors and not any(item["update_requested" if apply else "eligible"] for item in decisions):
        raise MergeRunFailed(errors[0], decisions) from errors[0]
    return decisions


def trusted_context_problem(policy: mg.Policy, mode: str) -> str | None:
    """Return the fixed name of the first failing trusted-context check, or None."""
    if mode == "advance":
        workflow, events = policy.advance_workflow, {"push", "workflow_run", "schedule"}
    else:
        workflow = policy.review_workflow if mode == "review" else policy.merge_workflow
        events = ({"workflow_run", "schedule", "pull_request_target"} if mode == "review"
                  else {"workflow_run", "schedule"})
        if mode == "merge" and policy.request_sender_id is not None:
            events = {"repository_dispatch"}
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return "not_github_actions"
    if os.environ.get("GITHUB_REPOSITORY") != policy.repository:
        return "repository_mismatch"
    if os.environ.get("GITHUB_EVENT_NAME") not in events:
        return "event_not_allowed"
    if os.environ.get("GITHUB_REF") != f"refs/heads/{policy.base_branch}":
        return "ref_mismatch"
    if os.environ.get("GITHUB_REF_PROTECTED") != "true":
        return "ref_not_protected"
    if os.environ.get("GITHUB_WORKFLOW_REF") != (
        f"{policy.repository}/.github/workflows/{workflow}@refs/heads/{policy.base_branch}"
    ):
        return "workflow_ref_mismatch"
    return None


def trusted_context(policy: mg.Policy, mode: str) -> bool:
    """Writes only from the pinned default-branch workflow file."""
    return trusted_context_problem(policy, mode) is None
