"""Tests for serial auto-advance (``run_advance``, CLI, and trusted context)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from merge_guard import cli, engine
from merge_guard import policy as mg
from merge_guard.forge import ApiError

OLD_BASE, LIVE_TIP, T0, T1 = "0" * 40, "1" * 40, "2026-11-11T07:29:06Z", "2026-11-11T07:30:30Z"
_sha = lambda n: f"{n:040x}"
_rs = lambda out: {d["number"]: d["reason"] for d in out}
_pol = lambda **adv: mg.load_policy({
    "repository": {"name": "o/r", "base_branch": "main", "forge": "github"},
    "review": {"reviewer_id": 42, "reviewer_login": "rev[bot]", "required_checks": ["checks"],
               "carry_unchanged_diff": False, "require_reviewed_head": True, "allow_clean_refresh": True},
    "paths": {"ordinary": ["README.md"]}, "advance": {"enabled": True, **adv}})
_rev = lambda h, rid=1, uid=42, login="rev[bot]", kind="Bot", body=None: {
    "id": rid, "user": {"id": uid, "login": login, "type": kind}, "state": "APPROVED",
    "commit_id": h, "submitted_at": T1, "_body": f"Reviewed-Head: {h}" if body is None else body}
_run = lambda h, name="checks", status="completed", conclusion="success": {
    "id": 1, "name": name, "head_sha": h, "status": status, "conclusion": conclusion,
    "app": {"id": mg.ACTIONS_APP_ID}, "check_suite": {"id": 1}}
_st = lambda state="success", ctx="review", login="github-actions[bot]": {
    "id": 1, "context": ctx, "state": state, "description": "", "creator": {"login": login, "type": "Bot"}}
_pr = lambda n, h, *, base=OLD_BASE, files=("README.md",), state="behind", mergeable=True, draft=False, repo="o/r", reviews=None, runs=None, statuses=None: {
    "number": n, "state": "open", "draft": draft, "mergeable": mergeable, "mergeable_state": state,
    "changed_files": len(files), "base": {"ref": "main", "sha": base, "repo": {"full_name": "o/r"}},
    "head": {"sha": h, "repo": {"full_name": repo} if repo else None}, "user": {"login": "author"},
    "_files": list(files), "_reviews": [_rev(h)] if reviews is None else reviews,
    "_runs": [_run(h)] if runs is None else runs, "_statuses": [_st("pending")] if statuses is None else statuses}


class FakeForge:
    name = "github"
    def __init__(self, prs, *, tip=LIVE_TIP, refresh_ok=True):
        self.prs, self.tip, self.refresh_ok = {p["number"]: p for p in prs}, tip, refresh_ok
        self.calls, self.updates, self.on_pull, self.on_update, self.on_tip = [], [], None, None, None
    def pulls(self):
        self.calls.append("pulls")
        return [{"number": n, "head": dict(p["head"])} for n, p in self.prs.items()]
    def pull(self, n): return self.on_pull(n, dict(self.prs[n])) if self.on_pull else dict(self.prs[n])
    def reviews(self, n): return list(self.prs[n]["_reviews"])
    def review_edit_state(self, n): return {r["id"]: {"body": r["_body"], "last_edited_at": None} for r in self.prs[n]["_reviews"]}
    def base_changed_at(self, n): return None
    def request(self, path): return {"permission": "write", "user": {"id": 99 if path.split("/")[1] == "maint" else 1}}
    def check_runs(self, sha): return [r for p in self.prs.values() if p["head"]["sha"] == sha for r in p["_runs"]]
    def statuses(self, sha): return [s for p in self.prs.values() if p["head"]["sha"] == sha for s in p["_statuses"]]
    def compare(self, base, head):
        p = next(x for x in self.prs.values() if x["head"]["sha"] == head)
        return {"status": "ahead", "base_commit": {"sha": base}, "merge_base_commit": {"sha": p["base"]["sha"]},
                "commits": [{"commit": {"committer": {"date": T0}}}], "files": [{"filename": f, "status": "modified"} for f in p["_files"]]}
    def commit_time(self, sha): return self.prs_by_head.get(sha, T0) if hasattr(self, "prs_by_head") else T0
    def branch_head(self, _b): return self.on_tip() if self.on_tip else self.tip
    def prove_clean_refresh(self, *_a): return self.refresh_ok
    def update_branch(self, n, sha):
        if self.on_update:
            self.on_update(n, sha)
        self.updates.append((n, sha))


def test_disabled_priority_anti_storm_and_dry_run():
    idle = FakeForge([_pr(1, _sha(10))])
    assert engine.run_advance(idle, _pol(enabled=False), True) == [] and idle.calls == []
    prs = [_pr(1, _sha(1), files=("src/a.py",)), _pr(2, _sha(2)), _pr(3, _sha(3))]
    api = FakeForge(prs)
    assert _rs(engine.run_advance(api, _pol(include_sensitive=True), True)) == {1: "advance_ordinary_first", 2: "advance_update_requested", 3: "advance_one_per_run"}
    assert api.updates == [(2, _sha(2))]
    assert [(d["number"], d["eligible"], d["update_requested"]) for d in engine.run_advance(
        FakeForge(prs), _pol(include_sensitive=True), False)] == [(1, False, False), (2, True, False), (3, True, False)]
    live_ord = _pr(1, _sha(1), base=LIVE_TIP, state="blocked", runs=[_run(_sha(1), status="in_progress", conclusion=None)])
    assert _rs(engine.run_advance(FakeForge([live_ord, _pr(2, _sha(2))]), _pol(), True)) == {1: "advance_already_up_to_date", 2: "advance_ordinary_in_flight"}
    ready_ord = _pr(1, _sha(1), base=LIVE_TIP, state="clean", runs=[_run(_sha(1))], statuses=[_st("success")])
    assert engine._advance_ci_state(ready_ord["_runs"], ready_ord["_statuses"], _sha(1), _pol()) == (None, False)
    assert _rs(engine.run_advance(FakeForge([ready_ord, _pr(2, _sha(2))]), _pol(), True)) == {1: "advance_already_up_to_date", 2: "advance_ordinary_ready"}
    failed_live = _pr(1, _sha(1), base=LIVE_TIP, state="blocked", runs=[_run(_sha(1), conclusion="failure")])
    assert _rs(engine.run_advance(FakeForge([failed_live, _pr(2, _sha(2))]), _pol(), True)) == {1: "required_check_not_success", 2: "advance_update_requested"}
    live_sens, sens_b = _pr(1, _sha(1), base=LIVE_TIP, files=("src/a.py",), state="clean"), _pr(2, _sha(2), files=("src/b.py",))
    assert _rs(engine.run_advance(FakeForge([live_sens, sens_b]), _pol(include_sensitive=True), True))[2] == "advance_sensitive_ready"
    assert _rs(engine.run_advance(FakeForge([sens_b]), _pol(), True))[2] == "sensitive_paths"
    assert _rs(engine.run_advance(FakeForge([sens_b]), _pol(include_sensitive=True), True))[2] == "advance_update_requested"


@pytest.mark.parametrize(("kw", "code"), [
    ({"runs": []}, "required_check_run_missing"), ({"runs": [_run(_sha(1), conclusion="failure")]}, "required_check_not_success"),
    ({"runs": [_run(_sha(1), status="in_progress", conclusion=None)]}, "required_check_not_success"),
    ({"runs": [_run(_sha(1)), _run(_sha(1), name="extra", conclusion="failure")]}, "additional_check_not_green"),
    ({"statuses": [_st("failure", ctx="ext")]}, "additional_status_not_green"), ({"statuses": [_st("success", login="evil")]}, "untrusted_review_status"),
    ({"repo": None}, "pull_request_from_fork"), ({"mergeable": False, "state": "dirty"}, "mergeability_not_clean"),
    ({"draft": True}, "pull_request_is_draft"), ({"reviews": [_rev(_sha(1), uid=99, login="maint", kind="User")]}, "configured_reviewer_required_for_automerge"),
])
def test_ci_guard_and_exclusions(kw, code):
    api = FakeForge([_pr(1, _sha(1), **kw)])
    assert engine.run_advance(api, _pol(include_sensitive=True), True)[0]["reason"] == code and api.updates == []


def test_shared_head_behind_refresh_toctou_refusal_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    assert _rs(engine.run_advance(FakeForge([_pr(1, _sha(5)), _pr(2, _sha(5))]), _pol(), True)) == {1: "shared_head", 2: "shared_head"}
    body = f"<!-- github-review:{_sha(8)} -->\n<!-- github-review-base:{_sha(7)} -->\nReviewed-Head: {_sha(8)}"
    cr_pr = _pr(1, _sha(9), reviews=[_rev(_sha(8), body=body)])
    assert _rs(engine.run_advance(FakeForge([cr_pr], refresh_ok=True), _pol(), True))[1] == "advance_update_requested"
    assert _rs(engine.run_advance(FakeForge([cr_pr], refresh_ok=False), _pol(), True))[1] != "advance_update_requested"
    api, seen = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))]), {}
    api.on_pull = lambda n, p: (seen.__setitem__(n, seen.get(n, 0) + 1) or ({**p, "head": {"sha": _sha(99), "repo": {"full_name": "o/r"}}} if n == 1 and seen[1] == 3 else p))
    assert _rs(engine.run_advance(api, _pol(), True)) == {1: "refs_changed", 2: "advance_update_requested"}
    api2, tc = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))]), [0]
    api2.on_tip = lambda: (tc.__setitem__(0, tc[0] + 1) or (LIVE_TIP if tc[0] == 1 else _sha(88)))
    assert engine.run_advance(api2, _pol(), True)[0]["reason"] == "refs_changed" and api2.updates == []
    api3 = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    api3.on_update = lambda n, _s: (_ for _ in ()).throw(ApiError("advance_update_refused", 409)) if n == 1 else None
    assert _rs(engine.run_advance(api3, _pol(), True)) == {1: "advance_update_refused", 2: "advance_update_requested"}
    api4 = FakeForge([_pr(1, _sha(1))])
    api4.on_update = lambda _n, _s: (_ for _ in ()).throw(ApiError("github_api_failed", 500))
    with pytest.raises(engine.MergeRunFailed, match="^github_api_failed$"):
        engine.run_advance(api4, _pol(), True)
    for k, v in (("GITHUB_ACTIONS", "true"), ("GITHUB_REPOSITORY", "o/r"), ("GITHUB_REF", "refs/heads/main"),
                 ("GITHUB_REF_PROTECTED", "true"), ("GITHUB_WORKFLOW_REF", "o/r/.github/workflows/merge-guard-advance.yml@refs/heads/main")):
        monkeypatch.setenv(k, v)
    for ev in ("push", "workflow_run", "schedule"):
        monkeypatch.setenv("GITHUB_EVENT_NAME", ev)
        assert engine.trusted_context_problem(_pol(), "advance") is None
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    assert engine.trusted_context_problem(_pol(), "advance") == "event_not_allowed"
    cfg = tmp_path / "p.toml"
    cfg.write_text('[repository]\nname="o/r"\nbase_branch="main"\nforge="github"\n[review]\nreviewer_id=42\n'
                   'reviewer_login="rev[bot]"\nrequired_checks=["checks"]\n[paths]\nordinary=["README.md"]\n[advance]\nenabled=false\n', encoding="utf-8")
    assert cli.main(["advance", "--policy", str(cfg)]) == cli.EXIT_OK and json.loads(capsys.readouterr().out) == {"mode": "advance", "apply": False, "result": []}
    assert cli.main(["advance", "--apply", "--policy", str(cfg)]) == cli.EXIT_UNUSABLE and json.loads(capsys.readouterr().out)["error"] == "write_refused_outside_trusted_workflow"


@pytest.mark.parametrize(("kind", "reason"), [("Bot", "advance_update_requested"), ("User", "current_head_approval_required")])
def test_an_outside_pull_request_is_not_advanced_on_an_old_approval(kind, reason):
    body = f"<!-- github-review:{_sha(8)} -->\n<!-- github-review-base:{_sha(7)} -->\nReviewed-Head: {_sha(8)}"
    pr = {**_pr(1, _sha(9), reviews=[_rev(_sha(8), body=body)]), "user": {"login": "author", "id": 1, "type": kind}}
    # The fake answers "write" for the author.
    rule = replace(_pol(), human_approval_below="maintain")
    assert _rs(engine.run_advance(FakeForge([pr]), rule, True)) == {1: reason}


@pytest.mark.parametrize(("change", "reason"), [
    (None, "advance_update_requested"), ("dismissed", "outside_human_approval_required"),
    ("demoted", "outside_human_approval_required"), ("author", "outside_human_approval_required")])
def test_an_update_judges_the_last_approval_again_before_it_writes(change, reason):
    person = {**_rev(_sha(1), rid=2, uid=99, login="maint", kind="User"), "submitted_at": "2026-11-11T07:30:40Z"}
    api = FakeForge([_pr(1, _sha(1), reviews=[_rev(_sha(1)), person])])
    levels = {"maint": "write", "author": "write" if change == "author" else "read"}
    api.request = lambda path: {"permission": levels[path.split("/")[1]],
                                "user": {"id": 99 if path.split("/")[1] == "maint" else 1}}
    api.prs[1]["user"] = {"login": "author", "id": 1, "type": "User"}
    reads = []

    def tip():  # The second read of the tip comes just before the last checks.
        reads.append(1)
        if len(reads) == 2 and change == "demoted":
            levels["maint"] = "read"
        elif len(reads) == 2 and change:
            levels["author"] = "read"
            api.prs[1]["_reviews"][1] = {**person, "state": "DISMISSED"}
        return LIVE_TIP

    api.on_tip = tip
    rule = replace(_pol(), human_approval_below="write")
    assert _rs(engine.run_advance(api, rule, True)) == {1: reason}
    assert bool(api.updates) == (change is None)


def test_an_author_who_loses_the_permission_after_the_proof_gets_no_update():
    body = f"<!-- github-review:{_sha(8)} -->\n<!-- github-review-base:{_sha(7)} -->\nReviewed-Head: {_sha(8)}"
    pr = {**_pr(1, _sha(9), reviews=[_rev(_sha(8), body=body)]), "user": {"login": "author", "id": 1, "type": "User"}}
    api, tips = FakeForge([pr]), []
    # The third read of the tip comes after the proof, just before the last checks.
    api.on_tip = lambda: tips.append(1) or LIVE_TIP
    api.request = lambda _path: {"permission": "read" if len(tips) > 2 else "write", "user": {"id": 1}}
    rule = replace(_pol(), human_approval_below="write")
    assert _rs(engine.run_advance(api, rule, True)) == {1: "current_head_approval_required"}
    assert api.updates == [] and len(tips) == 3


def test_an_incomplete_file_list_is_a_decision_and_not_a_failed_run():
    api = FakeForge([{**_pr(1, _sha(1)), "changed_files": 301}])
    for apply in (False, True):
        assert _rs(engine.run_advance(api, _pol(), apply)) == {1: "incomplete_changed_files"}
    assert api.updates == []


def test_review_6561037694_regressions(monkeypatch: pytest.MonkeyPatch):
    # (a) pending additional status holds; failed additional status + pending required check does not.
    pend_st = _pr(1, _sha(1), base=LIVE_TIP, state="blocked", statuses=[_st("pending", ctx="ext")])
    assert _rs(engine.run_advance(FakeForge([pend_st, _pr(2, _sha(2))]), _pol(), True)) == {
        1: "advance_already_up_to_date", 2: "advance_ordinary_in_flight"}
    fail_st = _pr(1, _sha(1), base=LIVE_TIP, state="blocked",
                  runs=[_run(_sha(1), status="in_progress", conclusion=None)],
                  statuses=[_st("failure", ctx="ext")])
    assert _rs(engine.run_advance(FakeForge([fail_st, _pr(2, _sha(2))]), _pol(), True)) == {
        1: "required_check_not_success", 2: "advance_update_requested"}
    # (b) transient ApiError in _prove_behind_clean_refresh accrues Silence.seconds and raises MergeRunFailed.
    body = f"<!-- github-review:{_sha(8)} -->\n<!-- github-review-base:{_sha(7)} -->\nReviewed-Head: {_sha(8)}"
    cr_pr = _pr(1, _sha(9), reviews=[_rev(_sha(8), body=body)])
    api_err = FakeForge([cr_pr])
    api_err.review_edit_state = lambda _n: (_ for _ in ()).throw(ApiError("github_api_failed", error_class="timeout"))
    silence = engine.Silence()
    cr_full = {**cr_pr, "reviews": cr_pr["_reviews"], "maintainers": []}
    with pytest.raises(ApiError, match="^github_api_failed$"):
        engine._prove_behind_clean_refresh(api_err, cr_full, OLD_BASE, _pol(), silence)
    assert silence.seconds > 0.0 and api_err.updates == []
    monkeypatch.setattr(engine, "_prove_behind_clean_refresh",
                        lambda *_a: (_ for _ in ()).throw(ApiError("github_api_failed", error_class="timeout")))
    with pytest.raises(engine.MergeRunFailed, match="^github_api_failed$"):
        engine.run_advance(FakeForge([cr_pr]), _pol(), True)
    monkeypatch.undo()
    # (c) final write recheck blocks dismissed review, invalidated behind refresh, and late CI failure.
    rev_api = FakeForge([_pr(1, _sha(1))])
    rev_calls = [0]
    rev_api.reviews = lambda n: (rev_calls.__setitem__(0, rev_calls[0] + 1) or (
        list(rev_api.prs[n]["_reviews"]) if rev_calls[0] == 1 else [{**_rev(_sha(1)), "state": "DISMISSED"}]))
    assert engine.run_advance(rev_api, _pol(), True)[0]["reason"] == "configured_reviewer_required_for_automerge"
    cr_api, cr_calls = FakeForge([cr_pr], refresh_ok=True), [0]
    orig_verify = engine._verify_clean_refresh_still_valid
    monkeypatch.setattr(engine, "_verify_clean_refresh_still_valid", lambda *a, **kw: (
        cr_calls.__setitem__(0, cr_calls[0] + 1) or (orig_verify(*a, **kw) if cr_calls[0] == 1 else False)))
    assert engine.run_advance(cr_api, _pol(), True)[0]["reason"] == "current_head_approval_required"
    monkeypatch.undo()
    ci_api, ci_calls = FakeForge([_pr(1, _sha(1))]), [0]
    ci_api.check_runs = lambda sha: (ci_calls.__setitem__(0, ci_calls[0] + 1) or (
        [_run(sha)] if ci_calls[0] == 1 else [_run(sha, conclusion="failure")]))
    assert engine.run_advance(ci_api, _pol(), True)[0]["reason"] == "required_check_not_success"
    # (d) PR2 moving to PR1's head during scan causes PR1 to be refused as shared_head before update_branch.
    sh_api = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    sh_api.on_pull = lambda n, p: {**p, "head": {"sha": _sha(1), "repo": {"full_name": "o/r"}}} if n == 2 else p
    assert _rs(engine.run_advance(sh_api, _pol(), True))[1] == "shared_head" and sh_api.updates == []


def test_missing_run_grace_window_and_multi_run_brake(monkeypatch: pytest.MonkeyPatch):
    now = datetime(2026, 11, 11, 7, 31, 0, tzinfo=UTC)
    clock = [now]
    monkeypatch.setattr(engine, "_utcnow", lambda: clock[0])
    young = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = (now - timedelta(seconds=engine.ADVANCE_MISSING_RUN_GRACE_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Clock-skew bounds and malformed/missing timestamps.
    assert engine._missing_run_is_young((now + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")) is True
    assert engine._missing_run_is_young((now + timedelta(seconds=61)).strftime("%Y-%m-%dT%H:%M:%SZ")) is False
    assert engine._missing_run_is_young(old) is False
    for bad in (None, "", "not-a-timestamp", "2026-11-11T07:30:50"):
        assert engine._missing_run_is_young(bad) is False
    # Fail-closed when young missing required run is paired with failed check or status.
    assert engine._advance_ci_state(
        [_run(_sha(1), name="extra", conclusion="failure")], [], _sha(1), _pol(),
        head_committed_at=young) == ("required_check_run_missing", False)
    assert engine._advance_ci_state(
        [], [_st("failure", ctx="ext")], _sha(1), _pol(),
        head_committed_at=young) == ("required_check_run_missing", False)
    # Behind candidate with young missing required run is still refused and never advanced.
    behind = _pr(1, _sha(1), runs=[])
    behind_api = FakeForge([behind])
    behind_api.prs_by_head = {_sha(1): young}
    assert _rs(engine.run_advance(behind_api, _pol(), True)) == {1: "required_check_run_missing"}
    assert behind_api.updates == []
    # Multi-run sequence: Run 1 advances #1; Run 2 immediately sees young missing run on #1 and holds #2.
    api = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    assert _rs(engine.run_advance(api, _pol(), True)) == {1: "advance_update_requested", 2: "advance_one_per_run"}
    assert api.updates == [(1, _sha(1))]
    cr_body = f"<!-- github-review:{_sha(1)} -->\n<!-- github-review-base:{OLD_BASE} -->\nReviewed-Head: {_sha(1)}"
    api.prs[1] = _pr(1, _sha(11), base=LIVE_TIP, state="blocked", runs=[],
                     reviews=[_rev(_sha(1), body=cr_body)])
    api.prs_by_head = {_sha(11): young}
    assert _rs(engine.run_advance(api, _pol(), True)) == {
        1: "advance_already_up_to_date", 2: "advance_ordinary_in_flight"}
    assert api.updates == [(1, _sha(1))]
    # After grace window expires (age == 600s), Run 3 stops holding and advances #2.
    clock[0] = now + timedelta(seconds=engine.ADVANCE_MISSING_RUN_GRACE_SECONDS - 10)
    assert _rs(engine.run_advance(api, _pol(), True)) == {
        1: "required_check_run_missing", 2: "advance_update_requested"}
    assert api.updates == [(1, _sha(1)), (2, _sha(2))]
    # With allow_clean_refresh=False, an unreviewed updated head does not hold subsequent runs.
    no_cr = replace(_pol(), allow_clean_refresh=False)
    api2 = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    assert _rs(engine.run_advance(api2, no_cr, True)) == {1: "advance_update_requested", 2: "advance_one_per_run"}
    api2.prs[1] = _pr(1, _sha(12), base=LIVE_TIP, state="blocked", runs=[],
                      reviews=[_rev(_sha(1))])
    clock[0] = now
    api2.prs_by_head = {_sha(12): young}
    assert _rs(engine.run_advance(api2, no_cr, True)) == {
        1: "current_head_approval_required", 2: "advance_update_requested"}
    assert api2.updates == [(1, _sha(1)), (2, _sha(2))]


def test_an_updated_head_made_during_the_run_still_holds_the_next_update(monkeypatch: pytest.MonkeyPatch):
    # The update of the earlier run finishes while this run reads the pull requests.
    end = datetime(2026, 11, 11, 7, 31, 0, tzinfo=UTC)
    clock = [end - timedelta(seconds=100)]
    monkeypatch.setattr(engine, "_utcnow", lambda: clock[0])
    body = f"<!-- github-review:{_sha(1)} -->\n<!-- github-review-base:{OLD_BASE} -->\nReviewed-Head: {_sha(1)}"
    api = FakeForge([_pr(1, _sha(11), base=LIVE_TIP, state="blocked", runs=[], reviews=[_rev(_sha(1), body=body)]),
                     _pr(2, _sha(2))])
    api.prs_by_head = {_sha(11): (end - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def tip():
        clock[0] = end
        return LIVE_TIP

    api.on_tip = tip
    assert _rs(engine.run_advance(api, _pol(), True)) == {
        1: "advance_already_up_to_date", 2: "advance_ordinary_in_flight"}
    assert api.updates == []


@pytest.mark.parametrize("late", [1, 2])
def test_a_late_update_of_an_earlier_run_stops_this_run(monkeypatch: pytest.MonkeyPatch, late: int):
    # The head of #1 or #2 moves after the reviews were collected. #1 is the first candidate.
    api = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    listing = api.pulls

    def pulls():
        items = listing()
        if api.calls.count("pulls") > 1:
            items[late - 1]["head"]["sha"] = _sha(11)
        return items

    monkeypatch.setattr(api, "pulls", pulls)
    assert _rs(engine.run_advance(api, _pol(), True)) == {1: "refs_changed", 2: "refs_changed"}
    assert api.updates == []


def test_a_fork_does_not_hold_an_advance_run():
    # #2 has the head of #1, and the head of #3 moves between the two listings.
    api = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(1), repo="someone/r", reviews=[]), _pr(3, _sha(3), repo=None)])
    listing = api.pulls

    def pulls():
        api.prs[3] = _pr(3, _sha(10 + len(api.calls)), repo=None)
        return listing()

    api.pulls = pulls
    assert _rs(engine.run_advance(api, _pol(), True))[1] == "advance_update_requested"
    assert api.updates == [(1, _sha(1))]


def test_a_head_that_moved_before_its_reviews_were_read_stops_this_run(monkeypatch: pytest.MonkeyPatch):
    # The new head of #2 has no approval, so #2 itself holds nothing.
    api = FakeForge([_pr(1, _sha(1)), _pr(2, _sha(2))])
    listing = api.pulls

    def pulls():
        items = listing()
        api.prs[2] = _pr(2, _sha(11), reviews=[])
        return items

    monkeypatch.setattr(api, "pulls", pulls)
    reasons = _rs(engine.run_advance(api, _pol(), True))
    assert reasons[1] == "refs_changed" and reasons[2] != "refs_changed"
    assert api.updates == []


@pytest.mark.parametrize("listing", [None, [None]])
def test_an_unusable_listing_ends_the_run(monkeypatch: pytest.MonkeyPatch, listing):
    api = FakeForge([_pr(1, _sha(1))])
    monkeypatch.setattr(api, "pulls", lambda: listing)
    with pytest.raises(ApiError, match="^github_pull_listing_unusable$"):
        engine.run_advance(api, _pol(), True)
