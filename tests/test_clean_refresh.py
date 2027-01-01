"""Opt-in clean-refresh approval reuse behind ``[review] allow_clean_refresh``."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from exactmerge import engine, forgejo, git_proof, github
from exactmerge import policy as mg
from exactmerge.forge import ApiError

REVIEWER_ID = 42
MAINTAINER_ID = 99
COMMITTED_AT = "2026-11-11T07:29:06Z"
SUBMITTED_AT = "2026-11-11T07:30:30Z"
BEFORE_SUBMIT = "2026-11-11T07:30:00Z"
AFTER_SUBMIT = "2026-11-11T07:31:00Z"


def _policy(*, allow_clean_refresh: bool = True, require_reviewed_head: bool = True,
            forge: str = "github", ordinary: tuple[str, ...] = ("README.md",)) -> mg.Policy:
    return mg.load_policy({
        "repository": {"name": "o/r", "base_branch": "main", "forge": forge},
        "review": {
            "reviewer_id": REVIEWER_ID,
            "reviewer_login": "reviewer[bot]",
            "required_checks": ["checks"],
            "gate_context": "review",
            "carry_unchanged_diff": False,
            "require_reviewed_head": require_reviewed_head,
            "allow_clean_refresh": allow_clean_refresh,
        },
        "paths": {"ordinary": list(ordinary)},
    })


def _review_body(reviewed_base: str, reviewed_head: str, *, include_base: bool = True,
                 include_head_marker: bool = True,
                 reviewed_head_line: str | None = None) -> str:
    lines: list[str] = []
    if include_head_marker:
        lines.append(f"<!-- github-review:{reviewed_head} -->")
    if include_base:
        lines.append(f"<!-- github-review-base:{reviewed_base} -->")
    lines.append("Looks good.")
    lines.append("")
    lines.append(reviewed_head_line if reviewed_head_line is not None
                 else f"Reviewed-Head: {reviewed_head}")
    return "\n".join(lines) + "\n"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", *files)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _make_clean_refresh_repo(tmp_path: Path) -> dict[str, object]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    reviewed_base = _commit(repo, {"README.md": "base\n", "other.txt": "base\n"}, "base")
    _git(repo, "checkout", "-b", "pr")
    reviewed_head = _commit(repo, {"README.md": "pr change\n"}, "pr")
    _git(repo, "checkout", "main")
    base = _commit(repo, {"other.txt": "main update\n"}, "main update")
    _git(repo, "checkout", "pr")
    _git(repo, "merge", "--no-edit", "main")
    head = _git(repo, "rev-parse", "HEAD")
    return {
        "repo": repo,
        "reviewed_base": reviewed_base,
        "reviewed_head": reviewed_head,
        "base": base,
        "head": head,
    }


def _review(rid: int, commit: str, *, state: str = "APPROVED",
            submitted_at: str = SUBMITTED_AT, maintainer: bool = False) -> dict[str, object]:
    user = (
        {"id": MAINTAINER_ID, "login": "maint", "type": "User"} if maintainer
        else {"id": REVIEWER_ID, "login": "reviewer[bot]", "type": "Bot"}
    )
    return {"id": rid, "state": state, "commit_id": commit,
            "submitted_at": submitted_at, "user": user}


def _pull(number: int, base: str, head: str, *, head_repo: str | None = "o/r",
          draft: bool = False) -> dict[str, object]:
    repo_obj = None if head_repo is None else {"full_name": head_repo}
    return {
        "number": number,
        "state": "open",
        "draft": draft,
        "mergeable": True,
        "mergeable_state": "clean",
        "changed_files": 1,
        "base": {"ref": "main", "sha": base, "repo": {"full_name": "o/r"}},
        "head": {"sha": head, "repo": repo_obj},
        "title": "docs: update readme",
        "body": None,
        "user": {"login": "author"},
    }


class GitFake:
    """Fake forge backed by a real local git repository for clean-refresh proof."""

    name = "github"

    def __init__(self, repo: Path, prs: list[dict[str, object]],
                 reviews: dict[int, list[dict[str, object]]],
                 edit_states: dict[int, dict[int, dict[str, object]]], *,
                 base_changed_at: str | None = None,
                 extra_checks: list[dict[str, object]] | None = None,
                 missing_required: bool = False,
                 files: list[dict[str, object]] | None = None) -> None:
        self.repo = repo
        self.prs = prs
        self.reviews_by = reviews
        self.edit_states = edit_states
        self.base_change = base_changed_at
        self.extra_checks = extra_checks or []
        self.missing_required = missing_required
        self.files = files or [{"filename": "README.md", "status": "modified"}]
        self.published: list[tuple[str, str, str]] = []
        self.merged: list[tuple[int, str]] = []
        self.edit_reads: list[int] = []
        self.base_change_reads: list[int] = []
        self.proof_calls: list[tuple[str, str, str, str]] = []

    def pulls(self):
        return [{"number": pr["number"], "head": {"sha": pr["head"]["sha"], "repo": pr["head"].get("repo")}}
                for pr in self.prs]

    def pull(self, number):
        return next(pr for pr in self.prs if pr["number"] == number)

    def reviews(self, number):
        return list(self.reviews_by[number])

    def review_edit_state(self, number):
        self.edit_reads.append(number)
        return dict(self.edit_states[number])

    def base_changed_at(self, number):
        self.base_change_reads.append(number)
        return self.base_change

    def prove_clean_refresh(self, reviewed_base, reviewed_head, base, head):
        self.proof_calls.append((reviewed_base, reviewed_head, base, head))
        return git_proof.is_clean_refresh(
            self.repo,
            reviewed_base=reviewed_base,
            reviewed_head=reviewed_head,
            base=base,
            head=head,
        )

    def request(self, path):
        if path.startswith("collaborators/"):
            return {"user": {"id": MAINTAINER_ID}, "permission": "write"}
        raise AssertionError(path)

    def check_runs(self, sha):
        runs = [] if self.missing_required else [{
            "id": 1, "name": "checks", "head_sha": sha, "status": "completed",
            "conclusion": "success", "app": {"id": mg.ACTIONS_APP_ID},
        }]
        return runs + self.extra_checks

    def statuses(self, sha):
        return [{
            "id": 1, "context": "review", "state": "success",
            "description": "approved_clean_refresh",
            "creator": {"login": "github-actions[bot]", "type": "Bot"},
        }]

    def compare(self, base, head):
        return {
            "status": "ahead",
            "base_commit": {"sha": base},
            "merge_base_commit": {"sha": base},
            "commits": [{"sha": head, "commit": {"committer": {"date": COMMITTED_AT}}}],
            "files": list(self.files),
        }

    def commit_time(self, sha):
        return COMMITTED_AT

    def branch_head(self, branch):
        return self.prs[0]["base"]["sha"]

    def publish(self, sha, state, description):
        self.published.append((sha, state, description))

    def merge(self, number, sha, title, message):
        self.merged.append((number, sha))

    def closing_issues(self, number):
        return []

    def close_issue(self, number):
        raise AssertionError("not expected")


def _build_fake(data: dict[str, object], *, body: str | None = None,
                last_edited_at: str | None = None, reviews: list[dict[str, object]] | None = None,
                base_changed_at: str | None = None, head: str | None = None,
                base: str | None = None, head_repo: str | None = "o/r",
                extra_checks: list[dict[str, object]] | None = None,
                missing_required: bool = False,
                files: list[dict[str, object]] | None = None) -> GitFake:
    reviewed_base = str(data["reviewed_base"])
    reviewed_head = str(data["reviewed_head"])
    pr_base = str(base or data["base"])
    pr_head = str(head or data["head"])
    review_list = reviews if reviews is not None else [_review(1, reviewed_head)]
    edit_body = _review_body(reviewed_base, reviewed_head) if body is None else body
    edits = {1: {"body": edit_body, "last_edited_at": last_edited_at}}
    return GitFake(
        Path(data["repo"]),
        [_pull(1, pr_base, pr_head, head_repo=head_repo)],
        {1: review_list},
        {1: edits},
        base_changed_at=base_changed_at,
        extra_checks=extra_checks,
        missing_required=missing_required,
        files=files,
    )


def test_clean_refresh_approves_in_review_and_merges(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    rule = _policy()

    review_result = engine.run_review(fake, rule, apply=True, event_head=None)
    assert review_result["heads"][data["head"]] == ("success", "approved_clean_refresh")
    assert fake.published == [(data["head"], "success", "approved_clean_refresh")]
    assert fake.edit_reads == [1, 1, 1]
    assert fake.base_change_reads == [1, 1, 1]
    assert fake.proof_calls == [(data["reviewed_base"], data["reviewed_head"],
                                 data["base"], data["head"])]

    decisions = engine.run_merge(fake, rule, apply=True)
    assert decisions[0]["eligible"] is True
    assert decisions[0]["merged"] is True
    assert decisions[0]["reason"] == "eligible"
    assert fake.merged == [(1, data["head"])]

    explanation = engine.run_explain(fake, rule, 1)
    assert explanation["eligible"] is True
    assert explanation["reason"] == "eligible"


@pytest.mark.parametrize(("kind", "reason"), [
    ("Bot", "approved_clean_refresh"), ("User", "current_head_approval_required")])
def test_an_outside_pull_request_gets_no_clean_refresh(tmp_path, kind, reason):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data)
    # The permission answer is about another user id, so the person is outside.
    fake.prs[0]["user"] = {"login": "author", "id": 5, "type": kind}
    rule = replace(_policy(), human_approval_below="write")
    assert engine.run_review(fake, rule, apply=True, event_head=None)["heads"][data["head"]][1] == reason
    assert bool(fake.proof_calls) == (kind == "Bot")
    merged = engine.run_merge(fake, rule, apply=True)[0]
    assert merged["reason"] == engine.run_explain(fake, rule, 1)["reason"] == (
        "eligible" if kind == "Bot" else reason)
    assert bool(fake.merged) == (kind == "Bot")


def test_clean_refresh_off_keeps_current_head_approval_required(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data)
    rule = _policy(allow_clean_refresh=False)

    engine.run_review(fake, rule, apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]
    assert fake.proof_calls == []

    decisions = engine.run_merge(fake, rule, apply=True)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["merged"] is False
    assert decisions[0]["reason"] == "current_head_approval_required"
    assert fake.merged == []


def test_clean_refresh_promotes_when_forge_moves_commit_id_to_new_head(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    head = str(data["head"])
    fake = _build_fake(data, reviews=[_review(1, head)], base_changed_at=BEFORE_SUBMIT)
    rule = _policy()

    review_result = engine.run_review(fake, rule, apply=True, event_head=None)
    assert review_result["heads"][head] == ("success", "approved_clean_refresh")
    assert fake.published == [(head, "success", "approved_clean_refresh")]
    assert fake.edit_reads == [1, 1, 1]
    assert fake.base_change_reads == [1, 1, 1]
    assert fake.proof_calls == [(data["reviewed_base"], data["reviewed_head"],
                                 data["base"], head)]

    decisions = engine.run_merge(fake, rule, apply=True)
    assert decisions[0]["eligible"] is True
    assert decisions[0]["merged"] is True
    assert fake.merged == [(1, head)]


def test_clean_refresh_keeps_reviewed_head_mismatch_on_non_refresh_with_moved_commit_id(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    new_head = _commit(Path(data["repo"]), {"extra.txt": "unreviewed\n"}, "extra commit")
    fake = _build_fake(data, reviews=[_review(1, new_head)], head=new_head)
    rule = _policy()

    engine.run_review(fake, rule, apply=True, event_head=None)
    assert fake.published == [(new_head, "pending", "reviewed_head_mismatch")]
    assert len(fake.proof_calls) == 1

    decisions = engine.run_merge(fake, rule, apply=False)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["reason"] == "reviewed_head_mismatch"


def test_clean_refresh_rejects_extra_commit_on_pr_branch(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    repo = Path(data["repo"])
    new_head = _commit(repo, {"extra.txt": "unreviewed\n"}, "extra commit")
    fake = _build_fake(data, head=new_head)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(new_head, "pending", "current_head_approval_required")]
    assert len(fake.proof_calls) == 1
    assert engine.run_merge(fake, _policy(), apply=False)[0]["reason"] == (
        "current_head_approval_required"
    )


def test_clean_refresh_rejects_modified_reviewed_file_on_base(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    repo = Path(data["repo"])
    _git(repo, "checkout", "main")
    new_base = _commit(repo, {"README.md": "pr change\n"}, "same file on base")
    _git(repo, "checkout", "pr")
    _git(repo, "merge", "--no-edit", "main")
    new_head = _git(repo, "rev-parse", "HEAD")
    fake = _build_fake(data, base=new_base, head=new_head)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(new_head, "pending", "current_head_approval_required")]
    assert engine.run_merge(fake, _policy(), apply=False)[0]["reason"] == (
        "current_head_approval_required"
    )


def test_clean_refresh_rejects_conflict_resolution_edit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    reviewed_base = _commit(repo, {"README.md": "line 1\n"}, "base")
    _git(repo, "checkout", "-b", "pr")
    reviewed_head = _commit(repo, {"README.md": "line pr\n"}, "pr")
    _git(repo, "checkout", "main")
    base = _commit(repo, {"README.md": "line main\n"}, "main")
    _git(repo, "checkout", "pr")
    subprocess.run(["git", "-C", str(repo), "merge", "--no-commit", "main"],
                   capture_output=True, check=False)
    (repo / "README.md").write_text("resolved\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "resolve conflict")
    head = _git(repo, "rev-parse", "HEAD")
    data = {"repo": repo, "reviewed_base": reviewed_base,
            "reviewed_head": reviewed_head, "base": base, "head": head}
    fake = _build_fake(data)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(head, "pending", "current_head_approval_required")]


def test_clean_refresh_rejects_edited_approval(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, last_edited_at=AFTER_SUBMIT)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]
    assert fake.base_change_reads == []
    assert fake.proof_calls == []


def test_clean_refresh_rejects_newer_dismissed_or_changes_requested(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    reviewed_head = str(data["reviewed_head"])
    head = str(data["head"])

    dismissed = [_review(1, reviewed_head), _review(2, head, state="DISMISSED", maintainer=True)]
    fake_dismissed = _build_fake(data, reviews=dismissed)
    engine.run_review(fake_dismissed, _policy(), apply=True, event_head=None)
    assert fake_dismissed.published == [(head, "pending", "current_head_approval_required")]
    assert fake_dismissed.proof_calls == []

    changes = [_review(1, reviewed_head),
               _review(2, head, state="CHANGES_REQUESTED", maintainer=True)]
    fake_changes = _build_fake(data, reviews=changes)
    engine.run_review(fake_changes, _policy(), apply=True, event_head=None)
    assert fake_changes.published == [(head, "failure", "changes_requested")]
    assert fake_changes.proof_calls == []


def test_clean_refresh_never_uses_maintainer_approval(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, reviews=[_review(1, str(data["reviewed_head"]), maintainer=True)])

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]
    assert fake.edit_reads == []
    assert fake.proof_calls == []


@pytest.mark.parametrize("marker", ["review-guard", "vethead"])
def test_clean_refresh_accepts_the_markers_of_review_guard(tmp_path, marker):
    data = _make_clean_refresh_repo(tmp_path)
    body = _review_body(str(data["reviewed_base"]), str(data["reviewed_head"]))
    fake = _build_fake(data, body=body.replace("<!-- github-review", f"<!-- {marker}"))

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "success", "approved_clean_refresh")]
    assert len(fake.proof_calls) == 1


@pytest.mark.parametrize("bad_body", [
    "No marker\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review:{reviewed_head} -->\n<!-- github-review-base:not-a-sha -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review:{other} -->\n<!-- github-review-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review:{reviewed_head} -->\n<!-- github-review-base:{reviewed_base} -->\n\nReviewed-Head: {other}\n",
    "Intro\n<!-- github-review:{reviewed_head} -->\n<!-- github-review-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review:{reviewed_head} -->\r\n<!-- github-review-base:{reviewed_base} -->\r\n\r\nReviewed-Head: {reviewed_head}\r\n",
    "<!-- github-review:{reviewed_head} -->\n<!-- github-review-base:{reviewed_base} -->\n",
    "<!-- review-guard:{reviewed_head} -->\n<!-- github-review-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- github-review:{reviewed_head} -->\n<!-- review-guard-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- vethead:{reviewed_head} -->\n<!-- review-guard-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- review-guard:{reviewed_head} -->\n<!-- vethead-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
    "<!-- other-review:{reviewed_head} -->\n<!-- other-review-base:{reviewed_base} -->\n\nReviewed-Head: {reviewed_head}\n",
])
def test_clean_refresh_rejects_bad_markers_or_reviewed_head_mismatch(tmp_path, bad_body):
    data = _make_clean_refresh_repo(tmp_path)
    body = bad_body.format(
        reviewed_base=data["reviewed_base"],
        reviewed_head=data["reviewed_head"],
        other="f" * 40,
    )
    fake = _build_fake(data, body=body)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]
    assert fake.base_change_reads == []
    assert fake.proof_calls == []


@pytest.mark.parametrize("changed_at", [SUBMITTED_AT, AFTER_SUBMIT])
def test_clean_refresh_rejects_base_changed_at_or_after_approval(tmp_path, changed_at):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, base_changed_at=changed_at)

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]
    assert fake.proof_calls == []


def test_clean_refresh_fails_when_edit_state_lacks_candidate(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data)
    fake.edit_states[1] = {}

    with pytest.raises(ApiError, match="review_edit_state_unusable"):
        engine.run_review(fake, _policy(), apply=False, event_head=None)
    assert fake.proof_calls == []


def test_clean_refresh_keeps_fork_check_additional_check_sensitive_paths_and_missing_check(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()

    fork = _build_fake(data, head_repo="other/r")
    decisions = engine.run_merge(fork, rule, apply=True)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["merged"] is False
    assert decisions[0]["reason"] == "pull_request_from_fork"
    assert fork.merged == []

    extra_red = {
        "id": 2, "name": "lint", "head_sha": data["head"], "status": "completed",
        "conclusion": "failure", "app": {"id": mg.ACTIONS_APP_ID},
    }
    red = _build_fake(data, extra_checks=[extra_red])
    assert engine.run_merge(red, rule, apply=False)[0]["reason"] == "additional_check_not_green"

    sensitive = _build_fake(data, files=[{"filename": "src/app.py", "status": "modified"}])
    assert engine.run_merge(sensitive, rule, apply=False)[0]["reason"] == "sensitive_paths"

    missing = _build_fake(data, missing_required=True)
    engine.run_review(missing, rule, apply=True, event_head=None)
    assert missing.published == [(data["head"], "pending", "required_check_missing: checks")]


def test_clean_refresh_shared_head_keeps_stricter_verdict(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    pr1 = _pull(1, str(data["base"]), str(data["head"]))
    pr2 = _pull(2, str(data["base"]), str(data["head"]))
    body = _review_body(str(data["reviewed_base"]), str(data["reviewed_head"]))
    fake = GitFake(
        Path(data["repo"]),
        [pr1, pr2],
        {1: [_review(1, str(data["reviewed_head"]))], 2: []},
        {1: {1: {"body": body, "last_edited_at": None}}, 2: {}},
    )

    engine.run_review(fake, _policy(), apply=True, event_head=None)
    assert fake.published == [(data["head"], "pending", "current_head_approval_required")]


def test_policy_validation_for_allow_clean_refresh():
    base = {
        "repository": {"name": "o/r", "base_branch": "main", "forge": "github"},
        "review": {
            "reviewer_id": REVIEWER_ID,
            "reviewer_login": "reviewer[bot]",
            "required_checks": ["checks"],
            "carry_unchanged_diff": False,
            "require_reviewed_head": True,
            "allow_clean_refresh": True,
        },
        "paths": {"ordinary": ["README.md"]},
    }
    assert mg.load_policy(base).allow_clean_refresh is True
    without_key = {**base, "review": {k: v for k, v in base["review"].items()
                                       if k != "allow_clean_refresh"}}
    assert mg.load_policy(without_key).allow_clean_refresh is False

    with pytest.raises(mg.Unusable, match="policy_allow_clean_refresh_invalid"):
        mg.load_policy({**base, "review": {**base["review"], "allow_clean_refresh": "yes"}})
    with pytest.raises(mg.Unusable, match="policy_clean_refresh_requires_reviewed_head"):
        mg.load_policy({**base, "review": {**base["review"], "require_reviewed_head": False}})
    with pytest.raises(mg.Unusable, match="policy_reviewed_head_requires_carry_off"):
        mg.load_policy({**base, "review": {**base["review"], "carry_unchanged_diff": True}})

    forgejo_policy = mg.load_policy({
        **base,
        "repository": {**base["repository"], "forge": "forgejo"},
    })
    with pytest.raises(mg.Unusable, match="policy_clean_refresh_forge_unsupported"):
        mg.require_forge(forgejo_policy)
    unnamed = replace(forgejo_policy, forge=None)
    with pytest.raises(mg.Unusable, match="policy_clean_refresh_forge_unsupported"):
        mg.require_forge(unnamed, "forgejo")


def test_forgejo_prove_clean_refresh_returns_false():
    rule = mg.load_policy({
        "repository": {"name": "o/r", "base_branch": "main", "forge": "forgejo"},
        "review": {"reviewer_id": REVIEWER_ID, "reviewer_login": "reviewer[bot]",
                   "required_checks": ["checks"]},
        "paths": {"ordinary": ["README.md"]},
    })
    adapter = forgejo.Forgejo(rule, "https://forgejo.example", "tok")
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, "c" * 40, "d" * 40) is False


def test_github_prove_clean_refresh_guards_and_hardened_fetch(monkeypatch):
    adapter = github.GitHub(_policy())
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fail_if_called(*args, **kwargs):
        raise AssertionError("subprocess.run must not be called")

    monkeypatch.setattr(github.subprocess, "run", fail_if_called)
    assert adapter.prove_clean_refresh("bad", "b" * 40, "c" * 40, "d" * 40) is False

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(
        github, "_gh",
        lambda cmd: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no auth"),
    )
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, "c" * 40, "d" * 40) is False

    monkeypatch.setenv("GH_TOKEN", "bad\ntoken")
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, "c" * 40, "d" * 40) is False

    monkeypatch.setenv("GH_TOKEN", "bad-token\n\n")
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, "c" * 40, "d" * 40) is False

    secret = "example-test-credential-value"
    monkeypatch.setenv("GH_TOKEN", secret + "\r\n")  # one trailing line end is removed
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/tmp/untrusted")
    kept = {"GIT_HTTP_PROXY_AUTHMETHOD": "basic", "GIT_SSL_CAINFO": "fake-ca.pem",
            "GIT_SSL_CAPATH": "fake-ca-dir"}
    dropped = ("GIT_SSL_NO_VERIFY", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_DIR",
               "GIT_PROXY_COMMAND")
    for name, value in (kept | dict.fromkeys(dropped, "1")).items():
        monkeypatch.setenv(name, value)

    def capture(cmd, **kwargs):
        env = kwargs["env"]
        calls.append((cmd, env))
        assert secret not in " ".join(cmd)
        if "fetch" in cmd:
            askpass = Path(env["GIT_ASKPASS"])
            assert askpass.exists()
            assert secret not in askpass.read_text(encoding="utf-8")
            assert askpass.stat().st_mode & 0o777 == 0o700
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(github.subprocess, "run", capture)
    monkeypatch.setattr(git_proof, "is_clean_refresh", lambda *args, **kwargs: True)
    base_sha = "c" * 40
    head_sha = "d" * 40
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, base_sha, head_sha) is True
    assert len(calls) == 2

    init_cmd, init_env = calls[0]
    assert "init" in init_cmd and "--bare" in init_cmd and "--object-format=sha1" in init_cmd
    assert "core.hooksPath=/dev/null" in init_cmd
    assert init_env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert init_env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert init_env["GIT_TERMINAL_PROMPT"] == "0"
    assert "EXACTMERGE_GIT_TOKEN" not in init_env

    fetch_cmd, fetch_env = calls[1]
    for flag in (
        "http.followRedirects=false",
        "core.hooksPath=/dev/null",
        "fetch.fsckObjects=true",
        "--filter=blob:none",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-auto-maintenance",
        "https://github.com/o/r.git",
        f"+{base_sha}:refs/refresh/base",
        f"+{head_sha}:refs/refresh/head",
    ):
        assert flag in fetch_cmd, flag
    assert "a" * 40 not in fetch_cmd
    assert "b" * 40 not in fetch_cmd
    assert fetch_env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert fetch_env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert fetch_env["GIT_TERMINAL_PROMPT"] == "0"
    assert fetch_env["GIT_ALLOW_PROTOCOL"] == "https"
    assert fetch_env["EXACTMERGE_GIT_TOKEN"] == secret
    assert "GH_TOKEN" not in fetch_env
    assert {name: fetch_env.get(name) for name in kept} == kept
    assert not set(dropped) & set(fetch_env)


@pytest.mark.parametrize("effect", [
    subprocess.CompletedProcess(["git"], 128, stdout=b"", stderr=b"fatal"),
    subprocess.TimeoutExpired(["git"], 60),
    OSError("boom"),
])
def test_github_prove_clean_refresh_fails_closed_on_git_errors(monkeypatch, effect):
    adapter = github.GitHub(_policy())
    monkeypatch.setenv("GH_TOKEN", "example-test-credential-value")
    count = 0

    def fake_run(cmd, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        if isinstance(effect, Exception):
            raise effect
        return effect

    monkeypatch.setattr(github.subprocess, "run", fake_run)
    assert adapter.prove_clean_refresh("a" * 40, "b" * 40, "c" * 40, "d" * 40) is False


def test_clean_refresh_proof_budget_short_circuits_and_keeps_publishing(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    repo = Path(data["repo"])
    reviewed_base = str(data["reviewed_base"])
    reviewed_head = str(data["reviewed_head"])
    base = str(data["base"])
    head1 = str(data["head"])
    head2 = _commit(repo, {"README.md": "pr2\n"}, "pr2")
    head3 = _commit(repo, {"README.md": "pr3\n"}, "pr3")
    body = _review_body(reviewed_base, reviewed_head)

    fake = GitFake(
        repo,
        [_pull(1, base, head1), _pull(2, base, head2), _pull(3, base, head3)],
        {
            1: [_review(1, reviewed_head)],
            2: [_review(2, reviewed_head)],
            3: [_review(3, reviewed_head)],
        },
        {
            1: {1: {"body": body, "last_edited_at": None}},
            2: {2: {"body": body, "last_edited_at": None}},
            3: {3: {"body": body, "last_edited_at": None}},
        },
    )
    clock = [0.0]
    monkeypatch.setattr(engine.time, "perf_counter", lambda: clock[0])

    def stalled_proof(rb, rh, b, h):
        fake.proof_calls.append((rb, rh, b, h))
        clock[0] += 60.0
        return False

    monkeypatch.setattr(fake, "prove_clean_refresh", stalled_proof)
    result = engine.run_review(fake, _policy(), apply=True, event_head=None)

    assert len(fake.proof_calls) == 2
    assert result["heads"] == {
        head1: ("pending", "current_head_approval_required"),
        head2: ("pending", "current_head_approval_required"),
        head3: ("pending", "current_head_approval_required"),
    }
    assert sorted(fake.published) == sorted([
        (head1, "pending", "current_head_approval_required"),
        (head2, "pending", "current_head_approval_required"),
        (head3, "pending", "current_head_approval_required"),
    ])

    fake.proof_calls.clear()
    clock[0] = 0.0
    decisions = engine.run_merge(fake, _policy(), apply=False)
    assert len(fake.proof_calls) == 2
    assert [item["reason"] for item in decisions] == [
        "current_head_approval_required",
        "current_head_approval_required",
        "current_head_approval_required",
    ]


def test_clean_refresh_proof_budget_short_circuits_before_proof_reads(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    silence = engine.Silence()
    silence.proof_seconds = engine.MAX_CLEAN_REFRESH_SECONDS

    proven = engine._clean_refresh_proven(
        fake,
        fake.prs[0],
        fake.reviews(1),
        set(),
        _policy(),
        base_changed_read=False,
        base_changed_at=None,
        silence=silence,
    )
    assert proven is False
    assert fake.edit_reads == []
    assert fake.base_change_reads == []
    assert fake.proof_calls == []


def test_clean_refresh_proof_duration_is_excluded_from_silence_seconds(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    repo = Path(data["repo"])
    reviewed_base = str(data["reviewed_base"])
    reviewed_head = str(data["reviewed_head"])
    base = str(data["base"])
    head1 = str(data["head"])
    head2 = _commit(repo, {"README.md": "pr2\n"}, "pr2")
    body = _review_body(reviewed_base, reviewed_head)

    fake = GitFake(
        repo,
        [_pull(1, base, head1), _pull(2, base, head2)],
        {1: [_review(1, reviewed_head)], 2: [_review(2, reviewed_head)]},
        {
            1: {1: {"body": body, "last_edited_at": None}},
            2: {2: {"body": body, "last_edited_at": None}},
        },
        base_changed_at=BEFORE_SUBMIT,
    )
    clock = [0.0]
    monkeypatch.setattr(engine.time, "perf_counter", lambda: clock[0])
    real_prove = fake.prove_clean_refresh
    real_branch_head = fake.branch_head
    timed_out = [False]

    def slow_prove(rb, rh, b, h):
        assert real_prove(rb, rh, b, h) is True
        clock[0] += 120.0
        return True

    def timeout_after_proof(branch):
        # First branch_head call is before proof; second is after proof.
        if len(fake.proof_calls) == 1 and not timed_out[0] and clock[0] >= 120.0:
            timed_out[0] = True
            clock[0] += 1.0
            raise ApiError("github_api_failed", error_class="timeout")
        return real_branch_head(branch)

    monkeypatch.setattr(fake, "prove_clean_refresh", slow_prove)
    monkeypatch.setattr(fake, "branch_head", timeout_after_proof)

    silence = engine.Silence()
    with pytest.raises(ApiError, match="github_api_failed"):
        silence.read(
            engine._deep_read, fake, 1, [head1], _policy(), None, set(), silence
        )
    assert silence.proof_seconds == 120.0
    assert silence.seconds == 1.0

    # Unrelated PR still runs cleanly instead of failing with forge_read_time_exhausted.
    pr2 = silence.read(
        engine._deep_read, fake, 2, [head2], _policy(), None, set(), silence
    )
    assert pr2 is not None
    assert pr2["number"] == 2
    assert len(fake.proof_calls) == 1


@pytest.mark.parametrize("mode", ["decide", "explain", "batch", "merge"])
def test_clean_refresh_rechecks_evidence_after_proof(tmp_path, monkeypatch, mode):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_prove = fake.prove_clean_refresh
    real_check_runs = fake.check_runs
    red_arrived = [False]

    def fail_check_during_proof(rb, rh, b, h):
        assert real_prove(rb, rh, b, h) is True
        red_arrived[0] = True
        return True

    def dynamic_checks(sha):
        if red_arrived[0]:
            return [{
                "id": 1, "name": "checks", "head_sha": sha, "status": "completed",
                "conclusion": "failure", "app": {"id": mg.ACTIONS_APP_ID},
            }]
        return real_check_runs(sha)

    monkeypatch.setattr(fake, "prove_clean_refresh", fail_check_during_proof)
    monkeypatch.setattr(fake, "check_runs", dynamic_checks)

    if mode == "decide":
        eligible, reason, _refresh = engine._decide_with_refresh(fake, fake.prs[0], rule)
        assert (eligible, reason) == (False, "required_check_not_success")
    elif mode == "explain":
        result = engine.run_explain(fake, rule, 1)
        assert result["eligible"] is False
        assert result["reason"] == "required_check_not_success"
    elif mode == "batch":
        result = engine.run_batch(fake, rule)
        assert result["batch"] == []
        assert result["left_out"][0]["reason"] == "required_check_not_success"
    else:
        decisions = engine.run_merge(fake, rule, apply=True)
        assert decisions[0]["eligible"] is False
        assert decisions[0]["merged"] is False
        assert decisions[0]["reason"] == "required_check_not_success"
        assert fake.merged == []


def test_clean_refresh_final_merge_recheck_catches_red_check_after_decide(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    check_calls = [0]
    red_arrived = [False]
    real_pull = fake.pull
    real_check_runs = fake.check_runs

    def flip_check_before_merge(number):
        # _decide_with_refresh calls check_runs twice; the next pull is the final merge recheck.
        if check_calls[0] == 2:
            red_arrived[0] = True
        return real_pull(number)

    def dynamic_checks(sha):
        check_calls[0] += 1
        if red_arrived[0]:
            return [{
                "id": 1, "name": "checks", "head_sha": sha, "status": "completed",
                "conclusion": "failure", "app": {"id": mg.ACTIONS_APP_ID},
            }]
        return real_check_runs(sha)

    monkeypatch.setattr(fake, "pull", flip_check_before_merge)
    monkeypatch.setattr(fake, "check_runs", dynamic_checks)

    decisions = engine.run_merge(fake, rule, apply=True)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["merged"] is False
    assert decisions[0]["reason"] == "required_check_not_success"
    assert fake.merged == []


@pytest.mark.parametrize("mutation", [
    "changes_requested",
    "dismissed",
    "edited",
    "base_changed",
    "head_moved",
])
def test_clean_refresh_rejects_toctou_changes_during_proof(tmp_path, monkeypatch, mutation):
    data = _make_clean_refresh_repo(tmp_path)
    head = str(data["head"])
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_prove = fake.prove_clean_refresh

    def mutate_during_proof(rb, rh, b, h):
        assert real_prove(rb, rh, b, h) is True
        if mutation == "changes_requested":
            fake.reviews_by[1].append(_review(2, head, state="CHANGES_REQUESTED", maintainer=True))
        elif mutation == "dismissed":
            fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
        elif mutation == "edited":
            fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
        elif mutation == "base_changed":
            fake.base_change = AFTER_SUBMIT
        elif mutation == "head_moved":
            fake.prs[0] = {**fake.prs[0], "head": {**fake.prs[0]["head"], "sha": "f" * 40}}
        return True

    monkeypatch.setattr(fake, "prove_clean_refresh", mutate_during_proof)
    proven = engine._clean_refresh_proven(
        fake,
        fake.prs[0],
        fake.reviews(1),
        set(),
        _policy(),
        base_changed_read=True,
        base_changed_at=BEFORE_SUBMIT,
    )
    assert proven is False
    assert len(fake.proof_calls) == 1


def test_clean_refresh_fails_closed_when_post_proof_edit_state_is_missing(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_prove = fake.prove_clean_refresh

    def drop_edit_state(rb, rh, b, h):
        assert real_prove(rb, rh, b, h) is True
        fake.edit_states[1] = {}
        return True

    monkeypatch.setattr(fake, "prove_clean_refresh", drop_edit_state)
    with pytest.raises(ApiError, match="review_edit_state_unusable"):
        engine._clean_refresh_proven(
            fake,
            fake.prs[0],
            fake.reviews(1),
            set(),
            _policy(),
            base_changed_read=True,
            base_changed_at=BEFORE_SUBMIT,
        )


def test_clean_refresh_rejects_stale_base_tip_before_proof(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    monkeypatch.setattr(fake, "branch_head", lambda branch: "e" * 40)

    proven = engine._clean_refresh_proven(
        fake,
        fake.prs[0],
        fake.reviews(1),
        set(),
        _policy(),
        base_changed_read=True,
        base_changed_at=BEFORE_SUBMIT,
    )
    assert proven is False
    assert fake.proof_calls == []


def test_clean_refresh_rejects_base_advance_during_proof_in_review_and_merge(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    base = str(data["base"])
    head = str(data["head"])
    rule = _policy()

    for mode in ("review", "merge"):
        fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
        tip = [base]
        real_prove = fake.prove_clean_refresh

        def advance_during_proof(rb, rh, b, h, _real=real_prove, _tip=tip):
            assert _real(rb, rh, b, h) is True
            _tip[0] = "e" * 40
            return True

        monkeypatch.setattr(fake, "branch_head", lambda branch, _tip=tip: _tip[0])
        monkeypatch.setattr(fake, "prove_clean_refresh", advance_during_proof)
        if mode == "review":
            result = engine.run_review(fake, rule, apply=True, event_head=None)
            assert result["heads"][head] == ("pending", "current_head_approval_required")
            assert fake.published == [(head, "pending", "current_head_approval_required")]
        else:
            decisions = engine.run_merge(fake, rule, apply=True)
            assert decisions[0]["eligible"] is False
            assert decisions[0]["merged"] is False
            assert decisions[0]["reason"] == "current_head_approval_required"
            assert fake.merged == []


def test_clean_refresh_rejects_base_advance_after_proof_before_publish_and_merge(
    tmp_path, monkeypatch
):
    data = _make_clean_refresh_repo(tmp_path)
    base = str(data["base"])
    head = str(data["head"])
    rule = _policy()

    fake_review = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    tip_review = [base]
    real_check_runs = fake_review.check_runs

    def advance_during_checks(sha):
        tip_review[0] = "e" * 40
        return real_check_runs(sha)

    monkeypatch.setattr(fake_review, "branch_head", lambda branch: tip_review[0])
    monkeypatch.setattr(fake_review, "check_runs", advance_during_checks)
    review_result = engine.run_review(fake_review, rule, apply=True, event_head=None)
    assert review_result["heads"][head] == ("pending", "review_snapshot_refs_changed")
    assert fake_review.published == [(head, "pending", "review_snapshot_refs_changed")]

    fake_merge = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    tip_merge = [base]
    check_calls = [0]
    real_merge_checks = fake_merge.check_runs
    real_pull = fake_merge.pull

    def count_merge_checks(sha):
        check_calls[0] += 1
        return real_merge_checks(sha)

    def advance_on_final_pull(number):
        # _decide_with_refresh calls check_runs twice; the next pull is the final merge recheck.
        if check_calls[0] == 2:
            tip_merge[0] = "e" * 40
        return real_pull(number)

    monkeypatch.setattr(fake_merge, "branch_head", lambda branch: tip_merge[0])
    monkeypatch.setattr(fake_merge, "check_runs", count_merge_checks)
    monkeypatch.setattr(fake_merge, "pull", advance_on_final_pull)
    decisions = engine.run_merge(fake_merge, rule, apply=True)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["merged"] is False
    assert decisions[0]["reason"] == "refs_changed"
    assert fake_merge.merged == []


@pytest.mark.parametrize("mutation", ["dismissed", "edited"])
def test_clean_refresh_revoked_after_proof_before_publish_is_downgraded(
    tmp_path, monkeypatch, mutation
):
    data = _make_clean_refresh_repo(tmp_path)
    head = str(data["head"])
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_check_runs = fake.check_runs

    def revoke_during_checks(sha):
        if mutation == "dismissed":
            fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
        else:
            fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
        return real_check_runs(sha)

    monkeypatch.setattr(fake, "check_runs", revoke_during_checks)
    result = engine.run_review(fake, rule, apply=True, event_head=None)
    assert result["heads"][head] == ("pending", "review_snapshot_refs_changed")
    assert fake.published == [(head, "pending", "review_snapshot_refs_changed")]


@pytest.mark.parametrize("mutation", ["dismissed", "edited"])
def test_clean_refresh_revoked_between_proof_and_evidence_recheck_refuses(
    tmp_path, monkeypatch, mutation
):
    data = _make_clean_refresh_repo(tmp_path)
    head = str(data["head"])
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_check_runs = fake.check_runs
    check_calls = [0]

    def revoke_on_reread_checks(sha):
        check_calls[0] += 1
        # Call 1 is pre-proof _evidence; call 2 is post-proof _evidence inside _evidence_with_refresh.
        if check_calls[0] == 2:
            if mutation == "dismissed":
                fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
            else:
                fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
        return real_check_runs(sha)

    monkeypatch.setattr(fake, "check_runs", revoke_on_reread_checks)
    evidence, proof = engine._evidence_with_refresh(fake, fake.prs[0], rule)
    assert proof is None
    assert mg.merge_decision(*evidence, clean_refresh_proven=False) == (
        False, "current_head_approval_required"
    )


@pytest.mark.parametrize("mutation", ["dismissed", "edited"])
def test_clean_refresh_revoked_before_final_merge_recheck_refuses(
    tmp_path, monkeypatch, mutation
):
    data = _make_clean_refresh_repo(tmp_path)
    head = str(data["head"])
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    check_calls = [0]
    real_check_runs = fake.check_runs
    real_pull = fake.pull

    def count_checks(sha):
        check_calls[0] += 1
        return real_check_runs(sha)

    def revoke_before_final_merge(number):
        # _decide_with_refresh calls check_runs twice; the next pull is the final merge recheck.
        if check_calls[0] == 2:
            if mutation == "dismissed":
                fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
            else:
                fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
        return real_pull(number)

    monkeypatch.setattr(fake, "check_runs", count_checks)
    monkeypatch.setattr(fake, "pull", revoke_before_final_merge)
    decisions = engine.run_merge(fake, rule, apply=True)
    assert decisions[0]["eligible"] is False
    assert decisions[0]["merged"] is False
    assert decisions[0]["reason"] == "current_head_approval_required"
    assert fake.merged == []


def test_clean_refresh_proves_once_per_run_and_does_not_share_across_runs(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    expected = (data["reviewed_base"], data["reviewed_head"], data["base"], data["head"])
    head = str(data["head"])

    for mode in ("review", "merge", "explain", "batch"):
        fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
        if mode == "review":
            assert engine.run_review(fake, rule, apply=True, event_head=None)["heads"][head] == (
                "success", "approved_clean_refresh"
            )
        elif mode == "merge":
            decisions = engine.run_merge(fake, rule, apply=True)
            assert decisions[0]["merged"] is True
            assert fake.merged == [(1, head)]
        elif mode == "explain":
            result = engine.run_explain(fake, rule, 1)
            assert (result["eligible"], result["reason"]) == (True, "eligible")
        else:
            result = engine.run_batch(fake, rule)
            assert result["ready"] == 1
            assert result["left_out"][0]["reason"] == "batch_alone"
        assert fake.proof_calls == [expected]

    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    assert engine.run_merge(fake, rule, apply=False)[0]["eligible"] is True
    assert engine.run_merge(fake, rule, apply=False)[0]["eligible"] is True
    assert fake.proof_calls == [expected, expected]


@pytest.mark.parametrize("mode", ["merge", "explain", "batch"])
def test_clean_refresh_reuses_slow_120s_proof_within_run(tmp_path, monkeypatch, mode):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    clock = [0.0]
    real_prove = fake.prove_clean_refresh
    real_prove_fn = engine._prove_clean_refresh
    seen: list[engine.Silence] = []

    def slow_prove(rb, rh, b, h):
        assert real_prove(rb, rh, b, h) is True
        clock[0] += engine.MAX_CLEAN_REFRESH_SECONDS
        return True

    def spy_prove(*args, **kwargs):
        if kwargs.get("silence") is not None:
            seen.append(kwargs["silence"])
        return real_prove_fn(*args, **kwargs)

    monkeypatch.setattr(engine.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(fake, "prove_clean_refresh", slow_prove)
    monkeypatch.setattr(engine, "_prove_clean_refresh", spy_prove)

    if mode == "merge":
        decisions = engine.run_merge(fake, rule, apply=True)
        assert decisions[0]["eligible"] is True
        assert decisions[0]["merged"] is True
        assert decisions[0]["reason"] != "current_head_approval_required"
    elif mode == "explain":
        result = engine.run_explain(fake, rule, 1)
        assert (result["eligible"], result["reason"]) == (True, "eligible")
    else:
        result = engine.run_batch(fake, rule)
        assert result["ready"] == 1
        assert result["left_out"][0]["reason"] == "batch_alone"

    assert len(fake.proof_calls) == 1
    assert len(seen) == 2 and seen[0] is seen[1]
    assert seen[0].proof_seconds == engine.MAX_CLEAN_REFRESH_SECONDS


def test_clean_refresh_failed_proof_not_cached_and_budget_blocks_new_tuple(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    real_prove = fake.prove_clean_refresh
    outcomes: list[object] = [False, 1, True]
    silence = engine.Silence()

    def scripted_prove(rb, rh, b, h):
        result = outcomes.pop(0)
        if result is True:
            return real_prove(rb, rh, b, h)
        fake.proof_calls.append((rb, rh, b, h))
        return result

    monkeypatch.setattr(fake, "prove_clean_refresh", scripted_prove)
    args = (fake, fake.prs[0], fake.reviews(1), set(), rule)
    kw = {"base_changed_read": True, "base_changed_at": BEFORE_SUBMIT, "silence": silence}

    assert engine._prove_clean_refresh(*args, **kw) is None
    assert engine._prove_clean_refresh(*args, **kw) is None
    assert silence.proven_refreshes == set()
    assert engine._prove_clean_refresh(*args, **kw) is not None
    assert len(fake.proof_calls) == 3

    silence.proof_seconds = engine.MAX_CLEAN_REFRESH_SECONDS
    assert engine._prove_clean_refresh(*args, **kw) is not None
    assert len(fake.proof_calls) == 3

    other_base = "e" * 40
    other_pr = {**fake.prs[0], "base": {**fake.prs[0]["base"], "sha": other_base}}
    monkeypatch.setattr(fake, "branch_head", lambda branch: other_base)
    assert engine._prove_clean_refresh(fake, other_pr, fake.reviews(1), set(), rule, **kw) is None
    assert len(fake.proof_calls) == 3


def test_clean_refresh_budget_skips_api_reads_for_uncached_pair_after_cache_hit(tmp_path, monkeypatch):
    data = _make_clean_refresh_repo(tmp_path)
    rule = _policy()
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT)
    silence = engine.Silence()
    reviews = fake.reviews(1)
    cached_pr = fake.prs[0]

    assert engine._prove_clean_refresh(
        fake, cached_pr, reviews, set(), rule,
        base_changed_read=True, base_changed_at=BEFORE_SUBMIT, silence=silence,
    ) is not None
    assert len(fake.proof_calls) == 1

    silence.proof_seconds = engine.MAX_CLEAN_REFRESH_SECONDS
    calls: list[str] = []
    real_edit_state = fake.review_edit_state
    real_base_changed_at = fake.base_changed_at
    real_branch_head = fake.branch_head

    def track_edit_state(number):
        calls.append("review_edit_state")
        return real_edit_state(number)

    def track_base_changed_at(number):
        calls.append("base_changed_at")
        return real_base_changed_at(number)

    def track_branch_head(branch):
        calls.append("branch_head")
        return real_branch_head(branch)

    monkeypatch.setattr(fake, "review_edit_state", track_edit_state)
    monkeypatch.setattr(fake, "base_changed_at", track_base_changed_at)
    monkeypatch.setattr(fake, "branch_head", track_branch_head)

    other_base = "e" * 40
    other_pr = {**cached_pr, "base": {**cached_pr["base"], "sha": other_base}}
    assert engine._prove_clean_refresh(
        fake, other_pr, reviews, set(), rule,
        base_changed_read=False, base_changed_at=None, silence=silence,
    ) is None
    assert calls == []
    assert len(fake.proof_calls) == 1

    assert engine._prove_clean_refresh(
        fake, cached_pr, reviews, set(), rule,
        base_changed_read=False, base_changed_at=None, silence=silence,
    ) is not None
    assert len(fake.proof_calls) == 1


@pytest.mark.parametrize("mutation", [
    "edited",
    "base_moved",
    "head_moved",
    "changes_requested",
    "dismissed",
    "maintainer_changed",
])
def test_clean_refresh_cache_hit_revalidates_mutable_state(tmp_path, monkeypatch, mutation):
    data = _make_clean_refresh_repo(tmp_path)
    reviewed_head = str(data["reviewed_head"])
    head = str(data["head"])
    rule = _policy()
    reviews = [_review(1, reviewed_head)]
    if mutation == "maintainer_changed":
        reviews.append(_review(2, head, state="CHANGES_REQUESTED", maintainer=True))
    fake = _build_fake(data, reviews=reviews, base_changed_at=BEFORE_SUBMIT)
    perm = ["read"]
    if mutation == "maintainer_changed":
        monkeypatch.setattr(
            fake,
            "request",
            lambda path: {"user": {"id": MAINTAINER_ID}, "permission": perm[0]},
        )
    stale_pr = fake.prs[0]
    stale_reviews = fake.reviews(1)
    silence = engine.Silence()

    assert engine._prove_clean_refresh(
        fake, stale_pr, stale_reviews, set(), rule,
        base_changed_read=True, base_changed_at=BEFORE_SUBMIT, silence=silence,
    ) is not None
    assert len(fake.proof_calls) == 1

    if mutation == "edited":
        fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
    elif mutation == "base_moved":
        monkeypatch.setattr(fake, "branch_head", lambda branch: "e" * 40)
    elif mutation == "head_moved":
        fake.prs[0] = {**fake.prs[0], "head": {**fake.prs[0]["head"], "sha": "f" * 40}}
    elif mutation == "changes_requested":
        fake.reviews_by[1].append(_review(2, head, state="CHANGES_REQUESTED", maintainer=True))
    elif mutation == "dismissed":
        fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
    elif mutation == "maintainer_changed":
        perm[0] = "write"

    assert engine._prove_clean_refresh(
        fake, stale_pr, stale_reviews, set(), rule,
        base_changed_read=True, base_changed_at=BEFORE_SUBMIT, silence=silence,
    ) is None
    assert len(fake.proof_calls) == 1


class _BehindFake(GitFake):
    """The refreshed head is behind again: main moved on, and compare names the merge base."""

    def __init__(self, *args, tip: str, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.tip = tip

    def compare(self, base, head):
        start = _git(self.repo, "merge-base", base, head)
        return {**super().compare(base, head), "merge_base_commit": {"sha": start},
                "status": "ahead" if start == base else "diverged"}

    def branch_head(self, branch):
        return self.tip


def _behind_fake(data: dict[str, object], *, recorded: str = "tip",
                 extra_commit: bool = False) -> _BehindFake:
    repo = Path(data["repo"])
    head = str(data["head"])
    if extra_commit:
        head = _commit(repo, {"README.md": "unreviewed\n"}, "more work")
    _git(repo, "checkout", "main")
    tip = _commit(repo, {"third.txt": "x\n"}, "main moves again")
    fake = _build_fake(data, base_changed_at=BEFORE_SUBMIT, head=head,
                       base=tip if recorded == "tip" else str(data["base"]))
    fake.prs[0]["mergeable_state"] = "behind"
    return _BehindFake(repo, fake.prs, fake.reviews_by, fake.edit_states,
                       base_changed_at=BEFORE_SUBMIT, tip=tip)


def _preview_reasons(fake: GitFake) -> tuple[int, dict[str, int]]:
    result = engine.run_batch(fake, _policy())
    return result["ready"], result["reasons"]


# The forge names the base as it was at the last update of the pull request.
@pytest.mark.parametrize("recorded", ["tip", "start"])
def test_batch_counts_a_clean_refreshed_pull_request_that_is_behind_again(tmp_path, recorded):
    data = _make_clean_refresh_repo(tmp_path)
    fake = _behind_fake(data, recorded=recorded)

    assert _preview_reasons(fake) == (1, {"batch_alone": 1})
    # The proof runs against the base that the head contains, and only once there.
    proof = (data["reviewed_base"], data["reviewed_head"], data["base"], data["head"])
    assert fake.proof_calls.count(proof) == 1

    # The merge still compares with the live tip.
    decisions = engine.run_merge(fake, _policy(), apply=False)
    assert decisions[0]["reason"] == "current_head_approval_required"


def test_batch_keeps_a_behind_pull_request_whose_refresh_cannot_be_proven(tmp_path):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path), extra_commit=True)

    assert _preview_reasons(fake) == (0, {"current_head_approval_required": 1})


@pytest.mark.parametrize("when", ["before", "during_proof", "after_proof"])
@pytest.mark.parametrize("mutation", ["edited", "dismissed", "base_changed"])
def test_batch_gives_no_proof_to_a_behind_pull_request_after_a_change(
    tmp_path, monkeypatch, when, mutation
):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    head = fake.prs[0]["head"]["sha"]
    changed = []

    def mutate():
        if changed:
            return
        changed.append(True)
        if mutation == "edited":
            fake.edit_states[1][1]["last_edited_at"] = AFTER_SUBMIT
        elif mutation == "dismissed":
            fake.reviews_by[1].append(_review(2, head, state="DISMISSED", maintainer=True))
        else:
            fake.base_change = AFTER_SUBMIT

    if when == "before":
        mutate()
    else:
        # The checks are read with the evidence, which follows the proof.
        name = "prove_clean_refresh" if when == "during_proof" else "check_runs"
        real = getattr(fake, name)

        def mutate_first(*args):
            mutate()
            return real(*args)

        monkeypatch.setattr(fake, name, mutate_first)

    assert _preview_reasons(fake) == (0, {"current_head_approval_required": 1})
    assert changed


def test_batch_gives_a_behind_refreshed_pull_request_the_reason_after_a_base_update(
    tmp_path, monkeypatch
):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    monkeypatch.setattr(fake, "missing_required", True)

    assert _preview_reasons(fake) == (0, {"required_check_run_missing": 1})


def test_batch_fails_when_the_start_of_a_behind_pull_request_cannot_be_read(
    tmp_path, monkeypatch
):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))

    def unreadable(base, head):
        raise ApiError("github_api_failed")

    monkeypatch.setattr(fake, "compare", unreadable)

    with pytest.raises(engine.MergeRunFailed, match="^github_api_failed$") as raised:
        engine.run_batch(fake, _policy())
    assert raised.value.decisions["reasons"] == {"github_api_failed": 1}


def test_batch_does_not_compare_a_behind_pull_request_without_an_approval(tmp_path, monkeypatch):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    fake.reviews_by[1] = []

    def unreadable(base, head):
        raise ApiError("github_api_failed")

    monkeypatch.setattr(fake, "compare", unreadable)

    assert _preview_reasons(fake) == (0, {"current_head_approval_required": 1})


def test_batch_does_not_compare_a_behind_pull_request_after_the_proof_budget(tmp_path, monkeypatch):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    monkeypatch.setattr(engine, "MAX_CLEAN_REFRESH_SECONDS", 0.0)

    def unreadable(base, head):
        raise ApiError("github_api_failed")

    monkeypatch.setattr(fake, "compare", unreadable)

    assert _preview_reasons(fake) == (0, {"current_head_approval_required": 1})
    assert fake.proof_calls == []


def test_a_cached_proof_of_a_behind_pull_request_counts_after_the_proof_budget(tmp_path):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    pr = {**fake.prs[0], "reviews": fake.reviews(1), "maintainers": []}
    silence = engine.Silence()
    proof = engine._prove_stale_clean_refresh(fake, pr, _policy(), silence)
    assert proof is not None

    silence.proof_seconds = engine.MAX_CLEAN_REFRESH_SECONDS
    assert engine._prove_stale_clean_refresh(fake, pr, _policy(), silence) == proof
    assert len(fake.proof_calls) == 1


def test_batch_proves_an_up_to_date_head_only_once(tmp_path):
    data = _make_clean_refresh_repo(tmp_path)
    head = _commit(Path(data["repo"]), {"README.md": "unreviewed\n"}, "more work")
    fake = _build_fake(data, head=head)

    assert _preview_reasons(fake) == (0, {"current_head_approval_required": 1})
    assert len(fake.proof_calls) == 1


def _review_run_on_a_behind_head(fake: _BehindFake, monkeypatch, *, publisher: str,
                                 others: tuple[str, ...] = ()) -> None:
    """A review run cannot prove a head that is behind the live tip; feed its status back."""
    engine.run_review(fake, _policy(), apply=True, event_head=None)
    _, state, description = fake.published[-1]
    assert (state, description) == ("pending", "current_head_approval_required")
    statuses = [{"id": 1, "context": "review", "state": state, "description": description,
                 "creator": {"login": publisher, "type": "Bot"}}]
    statuses += [{"id": 2, "context": name, "state": "failure"} for name in others]
    monkeypatch.setattr(fake, "statuses", lambda sha: statuses)


@pytest.mark.parametrize("recorded", ["tip", "start"])
def test_batch_counts_a_behind_refreshed_pull_request_after_a_review_run(
    tmp_path, monkeypatch, recorded
):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path), recorded=recorded)
    _review_run_on_a_behind_head(fake, monkeypatch, publisher="github-actions[bot]")

    assert _preview_reasons(fake) == (1, {"batch_alone": 1})
    # The status still holds the merge back.
    assert engine.run_merge(fake, _policy(), apply=False)[0]["eligible"] is False


@pytest.mark.parametrize("publisher, others, files, expected", [
    ("someone[bot]", (), "README.md", (0, {"untrusted_review_status": 1})),
    ("github-actions[bot]", ("other",), "README.md", (0, {"additional_status_not_green": 1})),
    ("github-actions[bot]", (), "src/app.py", (1, {"batch_sensitive": 1})),
])
def test_batch_keeps_every_other_reason_after_a_review_run(
    tmp_path, monkeypatch, publisher, others, files, expected
):
    fake = _behind_fake(_make_clean_refresh_repo(tmp_path))
    fake.files = [{"filename": files, "status": "modified"}]
    _review_run_on_a_behind_head(fake, monkeypatch, publisher=publisher, others=others)

    assert _preview_reasons(fake) == expected
