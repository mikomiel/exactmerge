"""The checked wrapper of the gate operations: what reaches the adapter and what returns."""

from __future__ import annotations

from pathlib import Path

import pytest

from merge_guard import forge, forgejo, git_proof, github
from merge_guard import policy as mg
from merge_guard.forge import (
    ApiError,
    IoRecorder,
    record_call,
    record_io,
    template_path,
)
from merge_guard.operations import CheckedOperations
from merge_guard.policy import Unusable

HEAD, BASE, OLD = "a" * 40, "b" * 40, "c" * 40
#: One good call of each operation.
CALLS = {
    "candidates": ("example",),
    "inspect": ("example", 1),
    "consent_preserved": ("example", 1, OLD, HEAD, BASE),
    "merge": ("example", 2, HEAD, BASE),
    "refresh": ("a-1.b--c", 3, HEAD, BASE),
    "mark_candidate": ("example", 4, False),
    "queue_status": ("example", {5: (HEAD, None)}, {"5": [HEAD, "queued"]}),
}
RECORDS = [name for name in CALLS if name != "consent_preserved"]


class Gate:
    def __init__(self, answer=None, **members):
        self.calls = []
        self.answer = {"ok": True} if answer is None else answer
        for name in CALLS:
            setattr(self, name, self._member(name))
        for name, member in members.items():
            setattr(self, name, member)

    def _member(self, name):
        def call(*arguments):
            self.calls.append((name, arguments))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        return call


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("absent", [True, False])
def test_a_member_that_is_absent_or_not_callable_is_refused(name, absent):
    gate = Gate(**{name: "text"})
    if absent:
        delattr(gate, name)
    with pytest.raises(Unusable) as refused:
        CheckedOperations(gate)
    assert str(refused.value) == f"operations_incomplete: {name}"
    assert gate.calls == []


def test_all_absent_members_are_named_in_order():
    with pytest.raises(Unusable) as refused:
        CheckedOperations(object())
    assert str(refused.value) == "operations_incomplete: " + ", ".join(sorted(CALLS))


@pytest.mark.parametrize("name", CALLS)
def test_the_arguments_arrive_in_their_order(name):
    gate = Gate()
    getattr(CheckedOperations(gate), name)(*CALLS[name])
    assert gate.calls == [(name, CALLS[name])]


BAD = [
    *[(name, 0, value, "repository")
      for name in CALLS for value in ("", "A", "../x", ".x", "x.", None)],
    *[(name, 1, value, "pull request")
      for name in CALLS if name not in ("candidates", "queue_status")
      for value in (0, -1, True, "1")],
    *[("queue_status", 1, {value: (HEAD, None)}, "pull request") for value in (0, -1, True, "1")],
    *[(name, position, value, label)
      for name, position, label in (
          ("consent_preserved", 2, "consented head"), ("consent_preserved", 3, "expected head"),
          ("consent_preserved", 4, "expected base"), ("merge", 2, "expected head"),
          ("merge", 3, "expected base"), ("refresh", 2, "expected head"),
          ("refresh", 3, "expected base"))
      for value in ("a" * 39, "g" * 40, None)],
    ("mark_candidate", 2, 1, "candidate"),
    ("queue_status", 1, None, "descriptions"), ("queue_status", 1, [5], "descriptions"),
]


@pytest.mark.parametrize(("name", "position", "value", "label"), BAD)
def test_unusable_input_does_not_reach_the_adapter(name, position, value, label):
    gate = Gate()
    arguments = list(CALLS[name])
    arguments[position] = value
    with pytest.raises(Unusable) as refused:
        getattr(CheckedOperations(gate), name)(*arguments)
    assert str(refused.value) == f"operations_input_unusable: {label}"
    assert gate.calls == []


def test_queue_status_without_descriptions_still_checks_the_key():
    gate = Gate()
    with pytest.raises(Unusable):
        CheckedOperations(gate).queue_status("A", {}, {})
    assert gate.calls == []


def test_an_upper_case_sha_arrives_in_lower_case():
    gate = Gate()
    CheckedOperations(gate).consent_preserved("example", 1, OLD.upper(), HEAD.upper(), BASE.upper())
    assert gate.calls == [("consent_preserved", CALLS["consent_preserved"])]


@pytest.mark.parametrize("name", RECORDS)
@pytest.mark.parametrize("answer", [
    [], {}, {"ok": 1}, {"ok": False}, {"ok": False, "code": ""}, {"ok": False, "code": 1},
])
def test_an_unreadable_answer_is_unusable(name, answer):
    with pytest.raises(Unusable) as refused:
        getattr(CheckedOperations(Gate(answer)), name)(*CALLS[name])
    assert str(refused.value) == f"operations_answer_unusable: {name}"


def test_no_answer_is_unusable():
    checked = CheckedOperations(Gate(merge=lambda *arguments: None))
    with pytest.raises(Unusable):
        checked.merge(*CALLS["merge"])


@pytest.mark.parametrize("answer", [
    {"ok": True, "extra": [1]}, {"ok": False, "code": "example_refused", "extra": None},
])
def test_a_proper_answer_returns_as_a_copy_with_all_keys(answer):
    original = dict(answer)
    result = CheckedOperations(Gate(answer)).inspect("example", 1)
    assert result == original
    result["ok"] = None
    assert answer == original


@pytest.mark.parametrize("name", CALLS)
def test_an_exception_of_the_adapter_passes(name):
    error = OSError("no answer")
    with pytest.raises(OSError) as raised:
        getattr(CheckedOperations(Gate(error)), name)(*CALLS[name])
    assert raised.value is error


@pytest.mark.parametrize(("answer", "preserved"), [
    (True, True), (False, False), (1, False), ("yes", False), ({"ok": True}, False),
])
def test_consent_is_preserved_only_for_true(answer, preserved):
    checked = CheckedOperations(Gate(answer))
    assert checked.consent_preserved(*CALLS["consent_preserved"]) is preserved


@pytest.mark.parametrize("member", [None, "text"])
def test_an_absent_optional_member_is_not_offered(member):
    call = ("example", 1, {"ok": True})
    absent = CheckedOperations(Gate(review_attempt=member)).review_attempt(*call)
    assert absent == {"ok": False, "code": "OPERATION_NOT_OFFERED"}
    offered = CheckedOperations(Gate(review_attempt=lambda *arguments: {"ok": True, "got": arguments}))
    assert offered.review_attempt(*call)["got"] == call
    for bad in (("A", *call[1:]), ("example", 0, {}), ("example", 1, [])):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            offered.review_attempt(*bad)


def test_a_rerun_names_one_pull_request():
    checked = CheckedOperations(Gate(rerun_lost=lambda *arguments: {"ok": True, "got": arguments}))
    assert checked.rerun_lost("example", 1)["got"] == ("example", 1)
    for bad in (("A", 1), ("example", 0)):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            checked.rerun_lost(*bad)
    assert CheckedOperations(Gate()).rerun_lost("example", 1) == {"ok": False, "code": "OPERATION_NOT_OFFERED"}


def test_a_batch_candidate_is_one_pull_request():
    checked = CheckedOperations(Gate(inspect_batch_candidate=lambda *arguments: {"ok": True, "got": arguments}))
    assert checked.inspect_batch_candidate("example", 1)["got"] == ("example", 1)
    for bad in (("A", 1), ("example", 0)):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            checked.inspect_batch_candidate(*bad)


def test_batch_abort_checks_its_arguments():
    call = ("example", 9, "mq/main/staging-1", HEAD)
    gate = Gate(batch_abort=lambda *arguments: {"ok": True, "got": arguments})
    assert CheckedOperations(gate).batch_abort(*call)["got"] == call
    for position, bad in ((0, "A"), (1, 0), (2, ""), (2, None), (3, "x"), (3, None)):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            CheckedOperations(gate).batch_abort(*call[:position], bad, *call[position + 1:])


def test_batch_merge_checks_its_arguments():
    call = ("example", 9, HEAD, BASE)
    gate = Gate(batch_merge=lambda *arguments: {"ok": True, "got": arguments})
    assert CheckedOperations(gate).batch_merge(*call)["got"] == call
    for position, bad in ((0, "A"), (1, 0), (2, "x"), (2, None), (3, "x"), (3, None)):
        with pytest.raises(Unusable, match="operations_input_unusable"):
            CheckedOperations(gate).batch_merge(*call[:position], bad, *call[position + 1:])


@pytest.mark.parametrize(("raw", "expected"), [
    ("https://f.example/api/v1/repos/o/r/pulls/42?token=s&page=2#x", "api/v1/repos/o/r/pulls/{id}?page=2"),
    (f"repos/o/r/compare/{HEAD}...{BASE}?per_page=100&cursor=a", "repos/o/r/compare/{sha}...{sha}"),
    ("repos/o/r/pulls/7/reviews?page=x&ref=main", "repos/o/r/pulls/{id}/reviews"),
])
def test_template_path(raw, expected):
    assert template_path(raw) == expected


def _io_tuples(rec):
    return [(c["kind"], c["method"], c["template"], c["status"]) for c in rec.calls]


def test_adapter_and_git_call_counts(monkeypatch):
    import json
    import subprocess

    from forge_replay import FORGEJO_TOKEN, FORGEJO_URL, Exchanges, ForgejoOpener

    cp = subprocess.CompletedProcess
    pol = lambda f=None: mg.load_policy({"repository": {"name": "o/r", "base_branch": "main", **({"forge": f} if f else {})},
                                         "review": {"reviewer_id": 1, "reviewer_login": "bot", "required_checks": ["checks"]}})
    gql = {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}}}}}
    served = []

    def fake_gh(cmd, **_):
        served.append(cmd)
        if cmd[2] == "graphql":
            return cp(cmd, 0, json.dumps(gql), "")
        path = cmd[6]
        if "timeout" in path:
            raise subprocess.TimeoutExpired(cmd, 30)
        if "fail" in path:
            return cp(cmd, 1, "", "gh: down (HTTP 502)\n")
        return cp(cmd, 0, "{}" if "compare/" in path else json.dumps([{"id": n} for n in range(100)] if path.endswith("page=1") else [{"id": 100}]), "")

    monkeypatch.setattr(subprocess, "run", fake_gh)
    gh, rec = github.GitHub(pol()), IoRecorder()
    with record_io(rec):
        assert len(gh.reviews(1)) == 101 and gh.closing_issues(1) == [] and gh.compare(BASE, HEAD) == {}
        for bad in ("fail", "timeout"):
            with pytest.raises(ApiError):
                gh.request(bad)
    assert len(rec.calls) == len(served) and _io_tuples(rec) == [
        ("forge", "GET", "repos/o/r/pulls/{id}/reviews?page=1", "2xx"), ("forge", "GET", "repos/o/r/pulls/{id}/reviews?page=2", "2xx"),
        ("forge", "GRAPHQL", "graphql", "ok"), ("forge", "GET", "repos/o/r/compare/{sha}...{sha}", "2xx"),
        ("forge", "GET", "repos/o/r/fail", "5xx"), ("forge", "GET", "repos/o/r/timeout", "timeout")]

    def ex(path, body, status=200, hdr=None):
        return {"request": {"method": "GET", "path": path}, "response": {"status": status, "body": body, **({"headers": hdr} if hdr else {})}}

    h = {"X-Total-Count": "2"}
    fj = forgejo.Forgejo(pol("forgejo"), FORGEJO_URL, FORGEJO_TOKEN, opener=ForgejoOpener(Exchanges([
        ex("/settings/api", {"max_response_items": 1}),
        ex("/repos/o/r/pulls?state=open&base=main&limit=1&page=1", [{"number": 1, "head": {"sha": HEAD}}], hdr=h),
        ex("/repos/o/r/pulls?state=open&base=main&limit=1&page=2", [{"number": 2, "head": {"sha": BASE}}], hdr=h),
        ex("/repos/o/r/pulls/99", {}, status=404)])))
    rec = IoRecorder()
    with record_io(rec):
        assert len(fj.pulls()) == 2
        with pytest.raises(ApiError):
            fj.pull(99)
    assert _io_tuples(rec) == [("forge", "GET", "api/v1/settings/api", "2xx"), ("forge", "GET", "api/v1/repos/o/r/pulls?page=1", "2xx"),
                               ("forge", "GET", "api/v1/repos/o/r/pulls?page=2", "2xx"), ("forge", "GET", "api/v1/repos/o/r/pulls/{id}", "4xx")]

    def fake_git(cmd, **_):
        if "timeout" in cmd:
            raise subprocess.TimeoutExpired(cmd, 60)
        return cp(cmd, 1 if "fail" in cmd else 0, b"" if "fail" in cmd else b"false\n", b"")

    monkeypatch.setattr(subprocess, "run", fake_git)
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setattr(git_proof, "is_clean_refresh", lambda *_a, **_k: True)
    rec = IoRecorder()
    with record_io(rec):
        assert git_proof.git(Path("."), "rev-parse", "--is-shallow-repository") == (0, b"false\n")
        assert git_proof.git(Path("."), f"--attr-source={HEAD}", "merge-tree", "--write-tree", BASE, HEAD) == (0, b"false\n")
        assert git_proof.git(Path("."), "merge-base", "fail") == (1, b"")
        with pytest.raises(subprocess.TimeoutExpired):
            git_proof.git(Path("."), "diff-tree", "timeout")
        assert gh.prove_clean_refresh(OLD, BASE, BASE, HEAD) is True
    assert _io_tuples(rec) == [("git", "rev-parse", "rev-parse", "ok"), ("git", "merge-tree", "merge-tree", "ok"),
                               ("git", "merge-base", "merge-base", "error"), ("git", "diff-tree", "diff-tree", "timeout"),
                               ("git", "init", "init", "ok"), ("git", "fetch", "fetch", "ok")]


def test_checked_operations_io_summary():
    checked = CheckedOperations(Gate(
        inspect=lambda *_: record_call("forge", "GET", "p", "2xx", 1.0) or record_call("git", "rev-parse", "rev-parse", "ok", 0.5) or {"ok": True},
        consent_preserved=lambda *_: False, refresh=lambda *_: {"ok": False, "code": "NO"},
        merge=lambda *_: (_ for _ in ()).throw(OSError("boom"))))
    checked.phase = "turns"
    checked.inspect("example", 1)
    assert checked.consent_preserved("example", 1, OLD, HEAD, BASE) is False
    checked.refresh("example", 1, HEAD, BASE)
    checked.rerun_lost("example", 1)
    with pytest.raises(OSError, match="boom"):
        checked.merge("example", 1, HEAD, BASE)
    s = checked.io_summary()
    assert [(o["operation"], o["phase"], o["status"]) for o in s["operations"]] == [
        ("inspect", "turns", "ok"), ("consent_preserved", "turns", "ok"),
        ("refresh", "turns", "refused"), ("rerun_lost", "turns", "unoffered"), ("merge", "turns", "error")]
    assert s["operation_counts"] == {"inspect": 1, "consent_preserved": 1, "refresh": 1, "rerun_lost": 1, "merge": 1}
    assert s["call_counts"] == {"forge": 1, "git": 1} and forge.status_class(302) == "other"
    s["operations"][0]["status"] = "x"
    assert checked.io_summary()["operations"][0]["status"] == "ok"
