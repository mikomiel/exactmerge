"""Pass hold publication, release, and --pass-file wiring."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from merge_guard import queue_pass as qp
from merge_guard import queue_rehearsal as qr
from merge_guard.operations import _OPERATIONS
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_order import QueueRules
from merge_guard.queue_state import QueueStore, executor_lock
from merge_guard.queue_status import QUEUE_HELD
from merge_guard.queue_turn import TurnRules

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
BASE, HEAD = "a" * 40, "b" * 40
READY = {"ok": True, "pr_state": "open", "head_sha": HEAD, "base_sha": BASE, "ci_state": "green",
         "ci_run_conclusion": "success", "review_state": "approved", "label_history": []}
WAITING = {**READY, "ci_state": "pending", "ci_run_conclusion": None, "blocking_reason": "CI_RUN_IN_PROGRESS"}


def _store(tmp_path, names, state=None):
    tmp_path.mkdir(mode=0o700, exist_ok=True)
    tmp_path.chmod(0o700)
    store = QueueStore(tmp_path / "queue.json", repositories=names)
    if state is not None:
        store.path.write_text(json.dumps(state))
        store.path.chmod(0o600)
    return store


def _park(reason, since, head=HEAD):
    return {"reason": reason, "head": head, "run": [None, None], "review": [None, None], "since": since}


def _repo(name, log, *, listing=None, reads=None, status=None, batching="off"):
    def rec(op, *a):
        log.append((name, op, *a))

    default = {"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE}
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
        "candidates": lambda _: rec("candidates") or (listing() if callable(listing) else (default if listing is None else listing)),
        "inspect": lambda _, pr: rec("inspect", pr) or (reads or {}).get(pr, READY),
        "merge": lambda _, pr, *a: rec("merge", pr) or {"ok": True},
        "refresh": lambda _, pr, *a: rec("refresh", pr) or {"ok": True, "head_sha": "c" * 40},
        "mark_candidate": lambda _, pr, f: rec("mark", pr, f) or {"ok": True, "changed": True},
        "queue_status": lambda _, d, p: rec("queue_status", dict(d), dict(p)) or (
            status(d, p) if callable(status) else (status if status is not None else {
                "ok": True, "published": {str(k): [h or HEAD, t] for k, (t, h) in d.items()}})),
    })
    return qp.PassRepository(name, gate, QueueRules("owner"), TurnRules(EvidenceRules(False), batching=batching), sleep=lambda _: None)


def test_waiting_yield_publishes_only_hold_texts_retries_partial_and_dedups(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {
        "2": _park("ci_stalled", 10), "3": _park("conflict", 10)}}}}
    log, store = [], _store(tmp_path, ["one"], state)
    listing = {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}}
    partial = {"ok": True, "published": {"1": [HEAD, QUEUE_HELD], "2": None, "3": [HEAD, "queue=parked reason=conflict owner=author pos=-"]}}
    s1 = qp.run_pass([_repo("one", log, listing=listing, status=partial)], store, now=lambda: 50, clock=lambda: 50,
                     guard=lambda: ("DEPLOY_WAITING", "plan"), waiting_reasons=("DEPLOY_WAITING",), hold_id="plan-1")
    assert s1 == [{"repository": "one", "results": [], "authority_integrity_failed": False,
                   "ok": True, "skipped": True, "hold": {"reason": "DEPLOY_WAITING", "detail": "plan"}}]
    assert [e[1] for e in log] == ["candidates", "queue_status"]
    sent = log[1][2]
    assert sent[1] == (QUEUE_HELD, None) and sent[2] == (QUEUE_HELD, None) and sent[3][0].startswith("queue=parked ")
    assert "held" not in store.read()["repositories"]["one"]
    log.clear()
    s2 = qp.run_pass([_repo("one", log, listing=listing)], store, now=lambda: 60, clock=lambda: 60,
                     guard=lambda: ("DEPLOY_WAITING", "plan"), waiting_reasons=("DEPLOY_WAITING",), hold_id="plan-1")
    assert s2[0]["ok"] and [e[1] for e in log] == ["candidates", "queue_status"] and log[1][3].keys() == {"3"}
    assert store.read()["repositories"]["one"]["held"] == "plan-1"
    log.clear()
    s3 = qp.run_pass([_repo("one", log, listing=listing)], store, now=lambda: 70, clock=lambda: 70,
                     guard=lambda: ("DEPLOY_WAITING", "plan"), waiting_reasons=("DEPLOY_WAITING",), hold_id="plan-1")
    assert s3[0]["ok"] and log == []


def test_non_waiting_yield_skips_hold_and_errors_are_logged(tmp_path, caplog):
    log, store = [], _store(tmp_path, ["one"])
    s = qp.run_pass([_repo("one", log)], store, now=lambda: 10, clock=lambda: 10,
                    guard=lambda: ("OTHER_HOLD", "stopped"), waiting_reasons=("DEPLOY_WAITING",), hold_id="bad id!")
    assert s[0]["ok"] is False and s[0]["skipped"] is True and s[0]["error"] == "OTHER_HOLD" and log == []
    s2 = qp.run_pass([_repo("one", log)], store, now=lambda: 10, clock=lambda: 10,
                     guard=lambda: ("DEPLOY_WAITING", "wait"), waiting_reasons=("DEPLOY_WAITING",), hold_id="bad id!")
    assert s2[0]["ok"] is True and store.read()["repositories"]["one"]["held"] == "-"
    store2 = _store(tmp_path / "err", ["one"])
    with executor_lock(store2.path.with_name("automerge.lock")):
        qp._publish_hold([_repo("one", [])], store2, "plan-1", lambda: 10)
    assert any("AUTOMERGE_PASS_BUSY" in m for m in caplog.messages)
    qp._publish_hold([_repo("one", [], listing=lambda: (_ for _ in ()).throw(RuntimeError("boom")))],
                     _store(tmp_path / "exc", ["one"]), "plan-1", lambda: 10)
    assert any("RuntimeError" in m for m in caplog.messages)
    bad_repo = qp.PassRepository("one", SimpleNamespace(), QueueRules("owner"), TurnRules(EvidenceRules(False)), sleep=lambda _: None)
    qp._publish_hold([bad_repo], _store(tmp_path / "inc", ["one"]), "plan-1", lambda: 10)
    assert any("Unusable" in m for m in caplog.messages)


def test_release_held_texts_retains_lost_write(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {
        "active": None, "parked": {}, "held": "plan-1", "published": {"1": [HEAD, QUEUE_HELD], "2": [HEAD, QUEUE_HELD]}}}}
    log, store = [], _store(tmp_path, ["one"], state)
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}}
    partial = {"ok": True, "published": {"1": [HEAD, "queue=eligible reason=- owner=queue pos=1"], "2": None}}
    checks, seen = iter([None, None, None, None]), []

    def status(d, _):
        seen.append(store.read()["repositories"]["one"])
        return partial

    qp.run_pass([_repo("one", log, listing=listing, reads={1: WAITING, 2: WAITING}, status=status)],
                store, now=lambda: 50, clock=lambda: 50, guard=lambda: next(checks, None))
    after = store.read()["repositories"]["one"]
    assert "held" not in seen[0] and "held" not in after and after["published"]["2"] == [HEAD, QUEUE_HELD]


def test_cli_pass_file_wires_waiting_reasons_and_hold_id(tmp_path, capsys):
    store, pf = _store(tmp_path, ["one"], {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {}}}}), tmp_path / "p.json"
    args = ["--state", str(store.path), "--repository", "one", "--operator", "owner", "--executor", "bot", "--now", "10", "--pass-file", str(pf)]
    pf.write_text(json.dumps({"ok": True, "guard": [["DEPLOY_WAITING", "wait"]], "waiting_reasons": ["DEPLOY_WAITING"],
                              "hold_id": "plan-7", "repositories": {"one": {"listing": {"ok": True, "pull_requests": [1], "head_refs": {}}}}}))
    assert qr.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["repositories"][0]["ok"] is True and report["after"]["repositories"]["one"]["held"] == "plan-7"
    assert [o["operation"] for o in report["operations"]["one"]] == ["queue_status"]
    for bad in ({"waiting_reasons": "DEPLOY_WAITING"}, {"waiting_reasons": [1]}, {"hold_id": 7}):
        pf.write_text(json.dumps({"ok": True, **bad, "repositories": {"one": {"listing": {"ok": True}}}}))
        assert qr.main(args) == 2 and json.loads(capsys.readouterr().out) == {"error": "queue_answers_unusable"}
