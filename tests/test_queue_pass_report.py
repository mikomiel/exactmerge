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
RULES, TR, HOLD = QueueRules("owner"), TurnRules(EvidenceRules(False)), ("DEPLOY_WAITING",)
WAIT = lambda: ("DEPLOY_WAITING", "plan")


def _store(path, names, state=None):
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)
    store = QueueStore(path / "queue.json", repositories=names)
    if state is not None:
        store.path.write_text(json.dumps(state))
        store.path.chmod(0o600)
    return store


def _repo(name, log, *, listing=None, reads=None, status=None):
    def rec(op, *a):
        log.append((name, op, *a))

    default = {"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE}
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
        "candidates": lambda _: rec("candidates") or (listing() if callable(listing) else (default if listing is None else listing)),
        "inspect": lambda _, pr: rec("inspect", pr) or (reads or {}).get(pr, READY),
        "queue_status": lambda _, d, p: rec("queue_status", dict(d), dict(p)) or (
            status(d, p) if callable(status) else (status or {"ok": True, "published": {str(k): [h or HEAD, t] for k, (t, h) in d.items()}})),
    })
    return qp.PassRepository(name, gate, RULES, TR, sleep=lambda _: None)


def _hold(repo, store, t, *, guard=WAIT, hold_id="plan-1"):
    return qp.run_pass([repo], store, now=lambda: t, clock=lambda: t, guard=guard, waiting_reasons=HOLD, hold_id=hold_id)


def _park(reason):
    return {"reason": reason, "head": HEAD, "run": [None, None], "review": [None, None], "since": 10}


def test_waiting_yield_publishes_retries_partial_and_dedups(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {
        "2": _park("ci_stalled"), "3": _park("conflict")}}}}
    log, store, listing = [], _store(tmp_path, ["one"], state), {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}}
    partial = {"ok": True, "published": {"1": [HEAD, QUEUE_HELD], "2": None, "3": [HEAD, "queue=parked reason=conflict owner=author pos=-"]}}
    s1 = _hold(_repo("one", log, listing=listing, status=partial), store, 50)
    assert s1 == [{"repository": "one", "results": [], "authority_integrity_failed": False,
                   "ok": True, "skipped": True, "hold": {"reason": "DEPLOY_WAITING", "detail": "plan"}}]
    sent = log[1][2]
    assert [e[1] for e in log] == ["candidates", "queue_status"] and "held" not in store.read()["repositories"]["one"]
    assert sent[1] == sent[2] == (QUEUE_HELD, None) and sent[3][0].startswith("queue=parked ")
    log.clear()
    s2 = _hold(_repo("one", log, listing=listing), store, 60)
    assert s2[0]["ok"] and log[1][3].keys() == {"3"} and store.read()["repositories"]["one"]["held"] == "plan-1"
    log.clear()
    assert _hold(_repo("one", log, listing=listing), store, 70)[0]["ok"] and log == []


def test_non_waiting_yield_skips_and_errors_are_isolated(tmp_path, caplog):
    log, store = [], _store(tmp_path, ["one"])
    s = _hold(_repo("one", log), store, 10, guard=lambda: ("OTHER_HOLD", "stopped"), hold_id="bad id!")
    assert s[0]["ok"] is False and s[0]["skipped"] is True and s[0]["error"] == "OTHER_HOLD" and log == []
    assert _hold(_repo("one", log), store, 10, hold_id="bad id!")[0]["ok"] is True
    assert store.read()["repositories"]["one"]["held"] == "-"
    store2 = _store(tmp_path / "err", ["one"])
    with executor_lock(store2.path.with_name("automerge.lock")):
        qp._publish_hold([_repo("one", [])], store2, "plan-1", lambda: 10)
    log_ok, s_exc = [], _store(tmp_path / "exc", ["one", "two"])
    qp._publish_hold([_repo("one", [], listing=lambda: (_ for _ in ()).throw(RuntimeError("boom"))),
                      _repo("two", log_ok)], s_exc, "plan-1", lambda: 10)
    qp._publish_hold([qp.PassRepository("one", SimpleNamespace(), RULES, TR)], _store(tmp_path / "inc", ["one"]), "plan-1", lambda: 10)
    assert all(t in "\n".join(caplog.messages) for t in ("AUTOMERGE_PASS_BUSY", "RuntimeError", "Unusable"))
    assert s_exc.read()["repositories"]["two"]["held"] == "plan-1" and [e[1] for e in log_ok] == ["candidates", "queue_status"]


def test_empty_listing_does_not_set_held(tmp_path):
    log, store = [], _store(tmp_path, ["one"])
    _hold(_repo("one", log, listing={"ok": True, "pull_requests": [], "head_refs": {}}), store, 10)
    assert "held" not in store.read()["repositories"].get("one", {}) and [e[1] for e in log] == ["candidates"]
    log.clear()
    _hold(_repo("one", log), store, 20)
    assert store.read()["repositories"]["one"]["held"] == "plan-1" and log[1][2][1] == (QUEUE_HELD, None)


def test_release_held_texts_retains_lost_write(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {
        "active": None, "parked": {}, "held": "plan-1", "published": {"1": [HEAD, QUEUE_HELD], "2": [HEAD, QUEUE_HELD]}}}}
    store, seen = _store(tmp_path, ["one"], state), []
    partial = {"ok": True, "published": {"1": [HEAD, "queue=eligible reason=- owner=queue pos=1"], "2": None}}
    qp.run_pass([_repo("one", [], listing={"ok": True, "pull_requests": [1, 2], "head_refs": {}},
                       reads={1: WAITING, 2: WAITING}, status=lambda *_: seen.append(store.read()["repositories"]["one"]) or partial)],
                store, now=lambda: 50, clock=lambda: 50, guard=lambda: None)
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
