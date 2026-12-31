"""Multi-repository pass: lock, rotation, listing errors, stops, staging gate, crash safety and CLI."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import ANY

import pytest
from queue_benchmark import REFUSED, Forge, Workload

from merge_guard import queue_pass as qp
from merge_guard import queue_rehearsal as qr
from merge_guard.operations import _OPERATIONS, OperationRefused
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_guard import PassYield
from merge_guard.queue_order import QueueRules
from merge_guard.queue_state import QueueStateError, QueueStore, executor_lock
from merge_guard.queue_turn import TurnRules

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
BASE, HEAD = "a" * 40, "b" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": []}
HOLD = ("EXAMPLE_WAITING", "paused")


def _clock():
    return 100


def _store(tmp_path, names, state=None):
    tmp_path.mkdir(mode=0o700, exist_ok=True)
    tmp_path.chmod(0o700)
    store = QueueStore(tmp_path / "queue.json", repositories=names)
    if state is not None:
        store.path.write_text(json.dumps(state))
        store.path.chmod(0o600)
    return store


def _raise(exc):
    raise exc


def _repo(name, log, *, listing=None, reads=None, merges=None, batching="off", batch_open=None, rerun_main=None):
    def rec(op, *a):
        log.append((name, op, *a))

    def call(v):
        return v() if callable(v) else v

    default = {"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE}
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
        "candidates": lambda _: rec("candidates") or call(default if listing is None else listing),
        "inspect": lambda _, pr: rec("inspect", pr) or call((reads or {}).get(pr, READY)),
        "merge": lambda _, pr, *a: rec("merge", pr) or call((merges or {}).get(pr, {"ok": True})),
        "refresh": lambda _, pr, *a: rec("refresh", pr) or {"ok": True, "head_sha": "c" * 40},
        "mark_candidate": lambda _, pr, f: rec("mark", pr, f) or {"ok": True, "changed": True},
        "queue_status": lambda _, d, p: rec("status", sorted(d)) or {
            "ok": True, "published": {str(k): [h or HEAD, t] for k, (t, h) in d.items()}},
    })
    if rerun_main is not None:
        gate.rerun_lost_main = lambda _: rec("rerun_main") or call(rerun_main)
    if batching != "off":
        gate.inspect_batch_candidate = lambda _, pr: rec("scan", pr) or call((reads or {}).get(pr, READY))
        gate.batch_open = lambda _, prs, b: rec("batch_open", list(prs)) or call(batch_open or {"ok": False, "code": "WAIT"})
        gate.batch_merge = lambda _, pr, *a: rec("batch_merge", pr) or {"ok": True}
        gate.batch_abort = lambda _, pr, *a: rec("batch_abort", pr) or {"ok": True}
    return qp.PassRepository(name, gate, QueueRules("owner"), TurnRules(EvidenceRules(False), batching=batching), sleep=lambda _: None)


def test_rotated_order_and_lock_busy(tmp_path):
    pub = {n: {"active": None, "parked": {}, "published": {"1": [HEAD, "old"]}} for n in ("alpha", "beta", "gamma")}
    log, store = [], _store(tmp_path, ["alpha", "beta", "gamma"], {"version": 1, "cursor": 1, "last_pass": 10, "repositories": pub})
    repos = [_repo(n, log, rerun_main={"ok": False, "code": "RERUN_NOT_RED"}) for n in ("alpha", "beta", "gamma")]
    assert [s["repository"] for s in qp.run_pass(repos, store, now=_clock, clock=_clock)] == ["alpha", "beta", "gamma"]
    assert all([e[0] for e in log if e[1] == op] == ["beta", "gamma", "alpha"] for op in ("candidates", "rerun_main", "merge", "status"))
    assert store.read()["cursor"] == 2 and store.read()["last_pass"] == 100
    log.clear()
    with executor_lock(store.path.with_name("automerge.lock")), pytest.raises(QueueStateError, match="^AUTOMERGE_PASS_BUSY$"):
        qp.run_pass(repos, store, now=_clock, clock=_clock)
    assert log == []
    with pytest.raises(ValueError, match="unique"):
        qp.run_pass([repos[0], repos[0]], store, now=_clock, clock=_clock)


def test_stop_in_first_repo_halts_second_and_publishes_no_texts(tmp_path):
    log, store = [], _store(tmp_path, ["one", "two"])
    s = qp.run_pass([_repo("one", log, merges={1: {"ok": False, "code": "INTERNAL_ERROR"}}), _repo("two", log)], store, now=_clock, clock=_clock)
    assert s[0]["authority_integrity_failed"] and s[1]["results"] == [] and not s[1]["authority_integrity_failed"]
    assert [e for e in log if e[1] == "status" or (e[0] == "two" and e[1] == "merge")] == []
    assert [e for e in log if e[1] == "merge"] == [("one", "merge", 1)]


@pytest.mark.parametrize(("listing", "is_stop"), [
    ({"ok": False, "code": "FORGE_DOWN"}, False),
    (lambda: _raise(OperationRefused("LIST_REFUSED")), False),
    (lambda: _raise(RuntimeError("boom")), False),
    ({"ok": True, "pull_requests": ["bad"]}, False),
    ({"ok": False, "code": "INTERNAL_ERROR"}, True),
    (lambda: _raise(OperationRefused("INTERNAL_ERROR")), True),
], ids=["code", "refused", "exc", "bad_prs", "stop", "raised_stop"])
def test_unread_listing_leaves_row_untouched_and_handles_stop(tmp_path, listing, is_stop):
    log, old = [], {"active": None, "parked": {"7": {"reason": "author_hold", "head": HEAD, "run": [None, None], "review": [None, None]}}}
    store = _store(tmp_path, ["one", "two"], {"version": 1, "cursor": 0, "repositories": {"one": deepcopy(old)}})
    s = qp.run_pass([_repo("one", log, listing=listing), _repo("two", log)], store, now=_clock, clock=_clock)
    assert store.read()["repositories"]["one"] == old and "error" in s[0] and s[0]["authority_integrity_failed"] is is_stop
    assert [e for e in log if e[0] == "one" and e[1] == "status"] == []
    if is_stop:
        assert [e for e in log if e[0] == "two"] == []
    else:
        assert [e for e in log if e[0] == "two" and e[1] == "merge"] == [("two", "merge", 1)]


def test_a_stop_in_a_later_listing_asks_no_main_rerun_for_an_earlier_one(tmp_path):
    log, store = [], _store(tmp_path, ["one", "two"])
    one = _repo("one", log, rerun_main={"ok": False, "code": "RERUN_NOT_RED"})
    qp.run_pass([one, _repo("two", log, listing={"ok": False, "code": "INTERNAL_ERROR"})], store, now=_clock, clock=_clock)
    assert log == [("one", "candidates"), ("two", "candidates")]


def test_an_unsorted_listing_serves_the_oldest_pull_request_that_is_not_from_renovate(tmp_path):
    log, store = [], _store(tmp_path, ["one"])
    listing = {"ok": True, "pull_requests": [3, 1, 2], "head_refs": {}, "main_head_sha": BASE,
               "labels": {"1": ["renovate"], "2": [], "3": []}}
    qp.run_pass([_repo("one", log, listing=listing)], store, now=_clock, clock=_clock)
    assert next(e for e in log if e[1] == "merge") == ("one", "merge", 2)


def test_all_unread_listings_never_save(tmp_path):
    store, answers = _store(tmp_path, ["one"]), iter([None, HOLD])
    s = qp.run_pass([_repo("one", [], listing={"ok": False, "code": "DOWN"})], store, now=_clock, clock=_clock, guard=lambda: next(answers, None))
    assert s[0]["error"] == "DOWN" and not store.path.exists()


@pytest.mark.parametrize("phase", ["entry", "list", "prepare", "turns"])
def test_queue_state_error_and_pass_yield_propagate(tmp_path, phase):
    log, store = [], _store(tmp_path, ["one"])
    answers = iter({"entry": [HOLD], "prepare": [None, HOLD], "turns": [None, None, HOLD]}.get(phase, []))
    guard = None if phase == "list" else (lambda: next(answers, None))
    listing = (lambda: _raise(QueueStateError("AUTOMERGE_STATE_INVALID"))) if phase == "list" else None
    exc_type, match = (QueueStateError, "^AUTOMERGE_STATE_INVALID$") if phase == "list" else (PassYield, "^EXAMPLE_WAITING$")
    with pytest.raises(exc_type, match=match):
        qp.run_pass([_repo("one", log, listing=listing)], store, now=_clock, clock=_clock, guard=guard)
    assert [e for e in log if e[1] in ("merge", "status")] == []


def test_staging_unreadable_halts_before_prepare_and_publishes_nothing(tmp_path):
    log, store = [], _store(tmp_path, ["one", "two"], {"version": 1, "cursor": 0, "repositories": {"two": {"active": None, "parked": {}, "published": {"1": [HEAD, "old"]}}}})
    bad = {"ok": True, "pull_requests": [1, 9], "head_refs": "broken", "main_head_sha": BASE}
    s = qp.run_pass([_repo("one", log, listing=bad, batching="coalesce"), _repo("two", log)], store, now=_clock, clock=_clock)
    assert s[0]["error"] == "BATCH_LISTING_UNREADABLE"
    assert [e for e in log if e[0] == "one" and e[1] in ("inspect", "scan", "status")] == []
    assert [e for e in log if e[0] == "two" and e[1] in ("merge", "status")] == [("two", "merge", 1), ("two", "status", [1])]


def test_unhandled_batch_write_error_exits_without_finish_or_texts(tmp_path):
    log, ticks = [], iter([50, 99])
    store = _store(tmp_path, ["one", "two"], {"version": 1, "cursor": 0, "last_pass": 1, "repositories": {}})
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "main_head_sha": BASE}
    repos = [_repo("one", log, listing=listing, batching="coalesce", batch_open=lambda *_: _raise(RuntimeError("lost"))), _repo("two", log)]
    with pytest.raises(RuntimeError, match="lost"):
        qp.run_pass(repos, store, now=lambda: 50, clock=lambda: next(ticks))
    saved = store.read()
    assert [e for e in log if e[1] == "status" or (e[0] == "two" and e[1] == "merge")] == []
    assert saved["cursor"] == 1 and saved["last_pass"] == 50 and "published" not in saved["repositories"]["one"]


def test_second_pass_after_saved_batch_or_merge_does_not_repeat(tmp_path):
    log, store = [], _store(tmp_path, ["one"])
    members = [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "e" * 64, "review": "none"} for pr in (1, 2)]
    opened = {"ok": True, "pr": 9, "branch": "mq/main/staging-1", "base_sha": BASE, "head_sha": HEAD, "tree_sha": "f" * 40, "members": members}
    l1 = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "main_head_sha": BASE}
    qp.run_pass([_repo("one", log, listing=l1, batching="coalesce", batch_open=opened)], store, now=_clock, clock=_clock)
    log.clear()
    l2 = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": BASE}
    wait = {**READY, "ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS"}
    s2 = qp.run_pass([_repo("one", log, listing=l2, reads={9: wait}, batching="coalesce")], store, now=_clock, clock=_clock)
    assert [e[1] for e in log if e[1] in ("batch_open", "batch_merge", "merge")] == [] and s2[0]["results"][0]["reason"] == "BATCH_WAIT"
    s_merge = _store(tmp_path / "m", ["one"], {"version": 1, "cursor": 0, "repositories": {
        "one": {"active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 1}, "parked": {}}}})
    log.clear()
    qp.run_pass([_repo("one", log, reads={1: {**READY, "pr_state": "merged"}})], s_merge, now=_clock, clock=_clock)
    assert [e[1] for e in log if e[1] == "merge"] == []


def test_cli_pass_file_rehearses_copy_without_mutating_state(tmp_path, capsys):
    store, pf = _store(tmp_path, ["one", "two"], {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {}}}}), tmp_path / "pass.json"
    text = store.path.read_text()
    pf.write_text(json.dumps({"ok": True, "repositories": {
        "one": {"listing": {"ok": True, "pull_requests": [1], "head_refs": {}},
                "answers": {"ok": True, "inspect": {"1": READY}, "merge": {"1": {"ok": True}}}},
        "two": {"listing": {"ok": False, "code": "FORGE_DOWN"}}}}))
    code = qr.main(["--state", str(store.path), "--repository", "one", "--repository", "two",
                    "--operator", "owner", "--executor", "bot", "--now", "10", "--pass-file", str(pf)])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and store.path.read_text() == text and report["after"]["cursor"] == 1
    assert [r["repository"] for r in report["repositories"]] == ["one", "two"]
    assert report["repositories"][1]["error"] == "FORGE_DOWN" and report["repositories"][0]["results"][0]["outcome"] == "merged"
    assert set(report["operations"]) == {"one", "two"} and isinstance(report["messages"], list) and report["before"]["cursor"] == 0


def test_cli_pass_file_hold_and_validation(tmp_path, capsys):
    store, pf = _store(tmp_path, ["one", "two"], {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {}}}}), tmp_path / "pass.json"
    text = store.path.read_text()
    base_args = ["--state", str(store.path), "--operator", "owner", "--executor", "bot", "--now", "10", "--pass-file", str(pf)]
    pf.write_text(json.dumps({"ok": True, "guard": [["EXAMPLE_WAITING", "paused"]], "repositories": {
        "one": {"listing": {"ok": True, "pull_requests": [1], "head_refs": {}}},
        "two": {"listing": {"ok": False, "code": "FORGE_DOWN"}}}}))
    code = qr.main([*base_args, "--repository", "one", "--repository", "two"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["repositories"] == [] and report["hold"] == {"reason": "EXAMPLE_WAITING", "detail": "paused"}
    assert store.path.read_text() == text
    for bad in (
        {"ok": False, "repositories": {"one": {"listing": {"ok": True}}, "two": {"listing": {"ok": True}}}},
        {"ok": True, "repositories": {"one": {"listing": {"ok": True}}}},
        {"ok": True, "repositories": {"one": {"listing": {"ok": True}, "answers": {"ok": True, "guard": []}}, "two": {"listing": {"ok": True}}}},
    ):
        pf.write_text(json.dumps(bad))
        assert qr.main([*base_args, "--repository", "one", "--repository", "two"]) == 2
        assert json.loads(capsys.readouterr().out) == {"error": "queue_answers_unusable"}
    for extra in (("--from", "one"), ("--listing", str(pf)), ("--answers", str(pf))):
        with pytest.raises(SystemExit) as exc:
            qr.main([*base_args, "--repository", "one", "--repository", "two", *extra])
        assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        qr.main([*base_args, "--repository", "one", "--repository", "one"])
    assert exc.value.code == 2


_CHANGES = {**READY, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED"}


# Each row is a value that the queue would store: in the active record or in a park.
@pytest.mark.parametrize("read", [
    {**READY, "ci_run_id": "7"}, {**READY, "ci_run_id": 7, "ci_run_attempt": "1"}, {**_CHANGES, "latest_delegated_review_id": "5"},
    {**_CHANGES, "claim_sha": "example"}], ids=["run", "attempt", "review", "claim"])
def test_a_value_that_the_state_refuses_stops_only_its_pull_request(tmp_path, read):
    log, store = [], _store(tmp_path, ["one", "two"])
    one, two = qp.run_pass([_repo("one", log, reads={1: read}), _repo("two", log)], store, now=_clock, clock=_clock)
    assert [(item["pr"], item["reason"]) for item in one["results"]] == [(1, "INSPECT_UNUSABLE")]
    assert [item["outcome"] for item in two["results"]] == ["merged"] and ("two", "merge", 1) in log
    assert store.read()["repositories"]["one"] == {"active": None, "parked": {}, "published": {"1": [HEAD, ANY]}}


def test_an_attempt_without_a_run_is_not_stored(tmp_path):
    log, store = [], _store(tmp_path, ["one"])
    reads = {1: {**READY, "review_state": "not_approved", "ci_run_attempt": 1}}
    qp.run_pass([_repo("one", log, reads=reads)], store, now=_clock, clock=_clock)
    assert store.read()["repositories"]["one"]["active"]["run"] == [None, None]


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_a_held_one_without_commits_that_left_the_queue_does_not_end_the_pass(tmp_path, state):
    listing = {"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE, "labels": {"1": ["gate/hold"]}}
    log, store = [], _store(tmp_path, ["one", "two"])
    one, two = qp.run_pass([_repo("one", log, listing=listing, reads={1: {"ok": True, "pr_state": state}}), _repo("two", log)],
                           store, now=_clock, clock=_clock)
    assert one["results"] == [] and [item["outcome"] for item in two["results"]] == ["merged"]
    assert store.read()["repositories"]["one"]["parked"] == {}


@pytest.mark.parametrize("why", ["suspect", "owed"])
def test_one_that_must_land_alone_lands_while_more_arrive(tmp_path, why):
    """Three arrive at each pass. A batch that passes number 1 moves main, and its run is stale again."""
    refreshed, batches = [], []

    class Alone(Forge):
        def candidates(self, name):
            listed, high = super().candidates(name), {"queue/high": {"actor": "operator", "added": True}}
            labels = {str(number): ["queue/high"] if why == "owed" and number == 1 else [] for number in listed["pull_requests"]}
            return listed | {"labels": labels, "queue_label_events": {"1": high}}

        def inspect(self, name, number):
            read = super().inspect(name, number)
            if number == 1 and refreshed and self.pulls[1].run.end > self.now:  # no review of the new head before its run ends
                return read | {"review_state": "not_approved", "latest_delegated_review_state": None}
            return read

        def refresh(self, name, number, head, base):
            refreshed.append(number)
            return super().refresh(name, number, head, base)

        def batch_open(self, name, numbers, base):
            if why == "owed" and 1 in numbers:
                return {**REFUSED, "code": "BATCH_MEMBER_ISOLATED", "member_pr": 1}
            opened = super().batch_open(name, numbers, base)
            if opened["ok"]:
                batches.append(numbers)
                self.pulls[opened["pr"]].run.end = self.now  # a batch is green at once; number 1 waits two passes
            return opened

    arrivals = (0, 0, *(300 * turn for turn in range(20) for _ in range(3)))
    reviews = (0, 10**6 if why == "owed" else 0, *[0] * 60)  # the debt names number 2, which never gets ready
    forge = Alone(Workload("alone", 300, arrivals, reviews, (600, *[0] * 61), (600,)))
    row = {"active": None, "parked": {}, **({"serial_due": 2} if why == "owed" else {"pending_splits": [[1]]})}
    if why == "suspect":  # it is active already, and its base is stale: a refresh, and then it waits
        row["active"] = {"pr": 1, "head": HEAD, "base": "0" * 40, "run": [None, None], "wait_since": 0}
    store = _store(tmp_path, ["one"], {"version": 1, "cursor": 0, "repositories": {"one": row}})
    repo = qp.PassRepository("one", forge, QueueRules("operator"), TurnRules(EvidenceRules(True), batching="coalesce"), sleep=lambda _: None)
    for turn in range(20):
        forge.advance(300 * turn)
        if why == "suspect" and turn == 0:
            forge.pulls[1].head, forge.pulls[1].base, forge.pulls[1].run.end = HEAD, "0" * 40, 0
        qp.run_pass([repo], store, now=lambda: forge.now, clock=lambda: forge.now)
        if forge.pulls[1].merged is not None:
            break
    assert forge.pulls[1].merged is not None and refreshed.count(1) <= 2, refreshed
    if why == "suspect":
        assert refreshed and batches[0] == [1], batches  # no batch passed it, and it landed alone
    else:
        assert any(1 not in group for group in batches), batches  # main moved under it
