"""Pass hold publication, release, wait metrics, decision line, and --pass-file wiring."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from merge_guard import queue_pass as qp
from merge_guard import queue_rehearsal as qr
from merge_guard.operations import _OPERATIONS
from merge_guard.queue_evidence import EvidenceRules
from merge_guard.queue_guard import PassYield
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
RED = "queue=parked reason=ci_failed owner=author pos=-"
RED_HELD = f"{RED} run=7 held=deploy_in_progress"
WAIT = lambda: ("DEPLOY_WAITING", "plan")


def _store(path, names, state=None):
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)
    store = QueueStore(path / "queue.json", repositories=names)
    if state is not None:
        store.path.write_text(json.dumps(state))
        store.path.chmod(0o600)
    return store


def _repo(name, log, *, listing=None, reads=None, status=None, batching="off", batch_open=None):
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
    if batching != "off":
        gate.inspect_batch_candidate = lambda _, pr: rec("scan", pr) or (reads or {}).get(pr, READY)
        gate.batch_open = lambda _, prs, b: rec("batch_open", list(prs)) or (batch_open or {"ok": False, "code": "WAIT"})
        gate.batch_merge = lambda _, pr, *a: rec("batch_merge", pr) or {"ok": True}
        gate.batch_abort = lambda _, pr, *a: rec("batch_abort", pr) or {"ok": True}
    return qp.PassRepository(name, gate, RULES, TurnRules(EvidenceRules(False), batching=batching), sleep=lambda _: None)


def _decisions(caplog):
    prefix = "automerge: queue_decision "
    return [json.loads(m[len(prefix):]) for m in caplog.messages if m.startswith(prefix)]


def _hold(repo, store, t, *, guard=WAIT, hold_id="plan-1"):
    return qp.run_pass([repo], store, now=lambda: t, clock=lambda: t, guard=guard, waiting_reasons=HOLD, hold_id=hold_id)


def _park(reason, since=10):
    return {"reason": reason, "head": HEAD, "run": [None, None], "review": [None, None], **({} if since is None else {"since": since})}


def test_waiting_yield_publishes_retries_partial_and_dedups(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {
        "2": _park("ci_stalled"), "3": _park("conflict")}}}}
    log, store, listing = [], _store(tmp_path, ["one"], state), {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}}
    partial = {"ok": True, "published": {"1": [HEAD, QUEUE_HELD], "2": None, "3": [HEAD, "queue=parked reason=conflict owner=author pos=-"]}}
    s1 = _hold(_repo("one", log, listing=listing, status=partial), store, 50)
    assert len(s1) == 1
    assert {k: v for k, v in s1[0].items() if k not in ("io", "inspected_tiers")} == {
        "repository": "one", "results": [], "authority_integrity_failed": False,
        "ok": True, "skipped": True, "hold": {"reason": "DEPLOY_WAITING", "detail": "plan"}}
    assert {"enter", "hold"} <= set(s1[0]["io"]["phase_ms"])
    assert s1[0]["io"]["operation_counts"] == {"candidates": 1, "queue_status": 1}
    assert s1[0]["io"]["call_counts"] == {"forge": 0, "git": 0}
    assert s1[0]["inspected_tiers"] == {}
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


def test_hold_marks_a_red_park_that_names_its_run(tmp_path):
    parked = {"1": {**_park("ci_failed"), "run": [7, 1]}, "2": _park("ci_failed")}
    store = _store(tmp_path, ["one"], {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": parked}}})
    log, listing = [], {"ok": True, "pull_requests": [1, 2], "head_refs": {}}
    _hold(_repo("one", log, listing=listing), store, 50)
    assert log[1][2] == {1: (RED_HELD, HEAD), 2: (RED, HEAD)}
    assert store.read()["repositories"]["one"]["held"] == "plan-1"


@pytest.mark.parametrize(("text", "marker"), [(QUEUE_HELD, {"held": "plan-1"}), (RED_HELD, {})],
                         ids=["held", "run-hold-without-marker"])
def test_release_held_texts_retains_lost_write(tmp_path, text, marker):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {
        "active": None, "parked": {}, **marker, "published": {"1": [HEAD, text], "2": [HEAD, text]}}}}
    store, seen = _store(tmp_path, ["one"], state), []
    partial = {"ok": True, "published": {"1": [HEAD, "queue=eligible reason=- owner=queue pos=1"], "2": None}}
    qp.run_pass([_repo("one", [], listing={"ok": True, "pull_requests": [1, 2], "head_refs": {}},
                       reads={1: WAITING, 2: WAITING}, status=lambda *_: seen.append(store.read()["repositories"]["one"]) or partial)],
                store, now=lambda: 50, clock=lambda: 50, guard=lambda: None)
    after = store.read()["repositories"]["one"]
    assert len(seen) == 2  # the early release, then the final publish
    assert "held" not in seen[0] and "held" not in after and after["published"]["2"] == [HEAD, text]


def test_an_unread_pull_request_keeps_its_published_text(tmp_path):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {
        "active": None, "parked": {}, "held": "plan-1", "published": {"2": [HEAD, "old"]}}}}
    store, log = _store(tmp_path, ["one"], state), []
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "labels": {"1": [], "2": ["gate/hold"]}}
    reads = {1: WAITING, 2: {"ok": False, "code": "FORGE_DOWN"}}
    qp.run_pass([_repo("one", log, listing=listing, reads=reads)], store, now=lambda: 50, clock=lambda: 50)
    sent = [list(e[2]) for e in log if e[1] == "queue_status"]
    assert sent == [[1], [1]]  # the release of the held texts, then the final publish
    assert store.read()["repositories"]["one"]["published"]["2"] == [HEAD, "old"]


@pytest.mark.parametrize(("free", "held"), [(3, True), (4, False)], ids=["before the pop", "before the publish"])
def test_a_hold_at_the_release_of_held_texts_publishes_nothing(tmp_path, free, held):
    state = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": {}, "held": "plan-1"}}}
    store, log, answers = _store(tmp_path, ["one"], state), [], iter([None] * free + [("DEPLOY_WAITING", "plan")])
    with pytest.raises(PassYield):
        qp.run_pass([_repo("one", log)], store, now=lambda: 50, clock=lambda: 50, guard=lambda: next(answers, None))
    assert ("held" in store.read()["repositories"]["one"]) is held and [e[1] for e in log] == ["candidates"]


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


def test_wait_metrics_owner_rules_and_consent_exclusion(tmp_path):
    parked = {"2": _park("ci_stalled", 20), "3": _park("conflict", 1),
              "4": _park("renovate_major", 5), "5": _park("renovate_labels_unknown", 60), "6": _park("stuck", None)}
    reads = {1: WAITING, 2: {"ok": False, "code": "FORGE_DOWN"}, 3: {"ok": False, "code": "FORGE_DOWN"}, 9: WAITING}
    free = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": parked}}}
    listing = {"ok": True, "pull_requests": [2, 3, 4, 5, 6], "head_refs": {}}
    s_free = qp.run_pass([_repo("one", [], listing=listing, reads=reads)], _store(tmp_path / "f", ["one"], free), now=lambda: 100, clock=lambda: 100)
    assert (s_free[0]["queue_depth"], s_free[0]["head_wait_s"], s_free[0]["park_wait_s"]) == (5, 0, 80)
    active = {"version": 1, "cursor": 0, "repositories": {"one": {
        "active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 75}, "parked": parked}}}
    s_act = qp.run_pass([_repo("one", [], listing={**listing, "pull_requests": [1, 2, 3, 4, 5, 6]}, reads=reads)],
                        _store(tmp_path / "a", ["one"], active), now=lambda: 100, clock=lambda: 100)
    assert (s_act[0]["queue_depth"], s_act[0]["head_wait_s"], s_act[0]["park_wait_s"]) == (6, 25, 40)
    members = [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "e" * 64, "review": "none"} for pr in (1, 7)]
    batched = {"version": 1, "cursor": 0, "repositories": {"one": {"active": None, "parked": parked, "batch": {
        "pr": 9, "branch": "mq/main/staging-1", "base": BASE, "head": HEAD, "tree": "f" * 40, "members": members, "run": [None, None], "wait_since": 70, "rerun_used": False}}}}
    lb = {"ok": True, "pull_requests": [2, 3, 4, 5, 6, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": BASE}
    s_bat = qp.run_pass([_repo("one", [], listing=lb, reads=reads)], _store(tmp_path / "b", ["one"], batched), now=lambda: 100, clock=lambda: 100)
    assert (s_bat[0]["queue_depth"], s_bat[0]["head_wait_s"], s_bat[0]["park_wait_s"]) == (5, 30, 40)


def test_wait_metrics_clamp_after_clock_rollback_and_future_timestamps(tmp_path):
    parked = {"2": _park("ci_stalled", 200), "5": _park("renovate_labels_unknown", 200)}
    reads = {1: WAITING, 2: {"ok": False, "code": "FORGE_DOWN"}, 9: WAITING}
    members = [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "e" * 64, "review": "none"} for pr in (1, 7)]
    rows = {
        "free": ({"active": None, "parked": parked}, [2, 5], {}, None),
        "active": ({"active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 200},
                    "parked": parked}, [1, 2, 5], {}, "active"),
        "batch": ({"active": None, "parked": parked, "batch": {
            "pr": 9, "branch": "mq/main/staging-1", "base": BASE, "head": HEAD, "tree": "f" * 40,
            "members": members, "run": [None, None], "wait_since": 200, "rerun_used": False}},
            [2, 5, 9], {"9": "mq/main/staging-1"}, "batch"),
    }
    for name, (row, prs, head_refs, slot) in rows.items():
        store = _store(tmp_path / name, ["one"], {"version": 1, "cursor": 0, "last_pass": 250, "repositories": {"one": row}})
        listing = {"ok": True, "pull_requests": prs, "head_refs": head_refs, "main_head_sha": BASE}
        [s] = qp.run_pass([_repo("one", [], listing=listing, reads=reads)], store, now=lambda: 100, clock=lambda: 100)
        assert (s["head_wait_s"], s["park_wait_s"]) == (0, 0)
        after = store.read()
        assert after["last_pass"] == 100
        assert after["repositories"]["one"]["parked"]["2"]["since"] == 200
        assert after["repositories"]["one"]["parked"]["5"]["since"] == 200
        if slot is not None:
            assert after["repositories"]["one"][slot]["wait_since"] == 200
    fwd_row = {"active": {"pr": 1, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 100},
               "parked": {"5": _park("renovate_labels_unknown", 100)}}
    fwd_store = _store(tmp_path / "fwd", ["one"], {"version": 1, "cursor": 0, "last_pass": 100, "repositories": {"one": fwd_row}})
    fwd_listing = {"ok": True, "pull_requests": [1, 5], "head_refs": {}}
    for t, expected in ((100, (0, 0)), (110, (10, 10))):
        [s] = qp.run_pass([_repo("one", [], listing=fwd_listing, reads=reads)], fwd_store, now=lambda t=t: t, clock=lambda t=t: t)
        assert (s["head_wait_s"], s["park_wait_s"]) == expected
        after_fwd = fwd_store.read()["repositories"]["one"]
        assert after_fwd["active"]["wait_since"] == 100 and after_fwd["parked"]["5"]["since"] == 100


def test_decision_actions_and_formatter_error_isolation(tmp_path, caplog, monkeypatch):
    caplog.set_level("INFO", logger="merge_guard.queue_pass")
    members = [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "e" * 64, "review": "none"} for pr in (1, 2)]
    opened = {"ok": True, "pr": 9, "branch": "mq/main/staging-1", "base_sha": BASE, "head_sha": HEAD, "tree_sha": "f" * 40, "members": members}
    l2 = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "main_head_sha": BASE}
    qp.run_pass([_repo("open", [], listing=l2, batching="coalesce", batch_open=opened)], _store(tmp_path / "o", ["open"]), now=lambda: 10, clock=lambda: 10)
    b_row = {"active": None, "parked": {}, "batch": {"pr": 9, "branch": "mq/main/staging-1", "base": BASE, "head": HEAD, "tree": "f" * 40, "members": members, "run": [None, None], "wait_since": 5, "rerun_used": False}}
    lb = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": BASE}
    qp.run_pass([_repo("b", [], listing=lb, reads={9: WAITING})], _store(tmp_path / "b", ["b"], {"version": 1, "cursor": 0, "repositories": {"b": b_row}}), now=lambda: 10, clock=lambda: 10)
    qp.run_pass([_repo("h", [], listing=lb, reads={9: {**WAITING, "queue_hold": True}})], _store(tmp_path / "h", ["h"], {"version": 1, "cursor": 0, "repositories": {"h": b_row}}), now=lambda: 10, clock=lambda: 10)
    qp.run_pass([_repo("i", [], listing={"ok": True, "pull_requests": [], "head_refs": {}, "main_head_sha": BASE}, batching="coalesce")], _store(tmp_path / "i", ["i"]), now=lambda: 10, clock=lambda: 10)
    qp.run_pass([_repo("p", [], listing={"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE}, reads={1: WAITING}, batching="coalesce")], _store(tmp_path / "p", ["p"]), now=lambda: 10, clock=lambda: 10)
    qp.run_pass([_repo("s", [], listing={"ok": True, "pull_requests": [1], "head_refs": {}}, reads={1: {"ok": False, "code": "INTERNAL_ERROR"}}),
                 _repo("n", [], listing={"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE}, batching="coalesce")], _store(tmp_path / "s", ["s", "n"]), now=lambda: 10, clock=lambda: 10)
    turn = qp.RepositoryTurn("bh", SimpleNamespace(), lambda: 10, TurnRules(EvidenceRules(False), batching="coalesce"), batch_halted="BATCH_OPEN_FAILED")
    qp._write_decision(turn, b_row, {"results": [], "authority_integrity_failed": False}, None)
    by_repo = {d["repository"]: d for d in _decisions(caplog)}
    assert "s" not in by_repo and by_repo["open"]["action"] == "batch_opened" and by_repo["open"]["reason"] is None
    assert by_repo["b"]["action"] == "batch_active" and by_repo["h"]["action"] == "halted" and by_repo["h"]["reason"] == "BATCH_HELD"
    assert by_repo["i"]["action"] == "idle" and by_repo["p"]["action"] == "pr_active" and by_repo["p"]["active_reason"] == "waiting_ci"
    assert by_repo["n"]["action"] == "idle" and by_repo["n"]["reason"] == "not_reached"
    assert by_repo["bh"]["action"] == "halted" and by_repo["bh"]["reason"] == "BATCH_OPEN_FAILED"
    monkeypatch.setattr(qp, "json", SimpleNamespace(dumps=lambda *a, **k: (_ for _ in ()).throw(ValueError("bad"))))
    s = qp.run_pass([_repo("e", [], listing=l2, batching="coalesce")], _store(tmp_path / "e", ["e"]), now=lambda: 10, clock=lambda: 10)
    assert s[0]["authority_integrity_failed"] is False and any("queue_decision not written" in m for m in caplog.messages)


def test_run_pass_records_io_counts_phases_and_inspected_tiers(tmp_path):
    from merge_guard.forge import record_call

    reads, log = {1: READY, 2: WAITING, 3: {**WAITING, "review_state": "none"}, 4: {"ok": False, "code": "DOWN"}}, []
    gate = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
        "candidates": lambda _: record_call("forge", "GET", "p", "2xx", 1.0) or {"ok": True, "pull_requests": [1, 2, 3, 4], "head_refs": {}, "main_head_sha": BASE},
        "inspect": lambda _, pr: log.append(pr) or record_call("forge", "GET", "p/{id}", "2xx", 2.0) or record_call("git", "rev-parse", "rev-parse", "ok", 0.5) or reads[pr],
        "queue_status": lambda *_: {"ok": True, "published": {}},
    })
    [s] = qp.run_pass([qp.PassRepository("one", gate, RULES, TR, sleep=lambda _: None)], _store(tmp_path, ["one"]), now=lambda: 100, clock=lambda: 100)
    io, n = s["io"], len(log)
    assert set(io["phase_ms"]) == {"enter", "listing", "rerun", "prepare", "release", "turns", "repair", "clears", "publish"}
    assert io["operation_counts"]["candidates"] == 1 and io["operation_counts"]["inspect"] == n and io["operation_counts"]["queue_status"] == 1
    assert io["call_counts"] == {"forge": 1 + n, "git": n} and s["inspected_tiers"] == {"1": 0, "2": 1, "3": 2}
    # Second pre-merge read in land() updates the recorded tier when the read changes.
    seq = iter((READY, {**WAITING, "review_state": "none"}))
    gate2 = SimpleNamespace(**{
        **dict.fromkeys(_OPERATIONS, lambda *_: {"ok": True}),
        "candidates": lambda _: {"ok": True, "pull_requests": [1], "head_refs": {}, "main_head_sha": BASE},
        "inspect": lambda *_: next(seq),
        "queue_status": lambda *_: {"ok": True, "published": {}},
    })
    [s2] = qp.run_pass([qp.PassRepository("one", gate2, RULES, TR, sleep=lambda _: None)], _store(tmp_path / "b", ["one"]), now=lambda: 100, clock=lambda: 100)
    assert s2["inspected_tiers"] == {"1": 2}


def _batch_row(members=(1, 2)):
    record = {"pr": 9, "branch": "mq/main/staging-1", "base": BASE, "head": HEAD, "tree": "f" * 40,
              "members": [{"pr": pr, "head": f"{pr:040x}", "base": BASE, "claim": "e" * 64, "review": "none"}
                          for pr in members],
              "run": [None, None], "wait_since": 10, "rerun_used": False}
    return {"active": None, "parked": {}, "batch": record}


@pytest.mark.parametrize(("head_refs", "with_batch", "releases"), [
    ({"9": "mq/main/staging-1"}, True, True),
    (None, True, False),
    ({"9": ""}, True, False),
    ({"9": "mq/main/staging-1"}, False, True),
], ids=["head-refs", "missing-head-refs", "bad-head-refs", "orphan-staging"])
def test_hold_and_release_exclude_staging_pr(tmp_path, head_refs, with_batch, releases):
    row = _batch_row() if with_batch else {"active": None, "parked": {}, "batch": None}
    store = _store(tmp_path, ["one"], {"version": 1, "cursor": 0, "repositories": {"one": row}})
    listing = {"ok": True, "pull_requests": [1, 2, 3, 9], "main_head_sha": BASE,
               **({} if head_refs is None else {"head_refs": head_refs})}
    log = []
    assert _hold(_repo("one", log, listing=listing), store, 50)[0]["ok"] is True
    hold_sent = [entry[2] for entry in log if entry[1] == "queue_status"]
    assert hold_sent == [{1: (QUEUE_HELD, None), 2: (QUEUE_HELD, None), 3: (QUEUE_HELD, None)}]
    assert "9" not in store.read()["repositories"]["one"]["published"]

    log.clear()
    reads = {1: WAITING, 2: WAITING, 3: WAITING, 9: WAITING}
    qp.run_pass([_repo("one", log, listing=listing, reads=reads)], store, now=lambda: 60, clock=lambda: 60, guard=lambda: None)
    status_calls = [entry[2] for entry in log if entry[1] == "queue_status"]
    after = store.read()["repositories"]["one"]
    if not releases:
        assert status_calls == [] and "9" not in after["published"]
        return
    assert len(status_calls) == 2 and all(9 not in sent for sent in status_calls)
    expected_reason = "batch_waiting" if with_batch else "-"
    assert status_calls[0] == {
        1: (f"queue=eligible reason={expected_reason} owner=queue pos=1", None),
        2: (f"queue=eligible reason={expected_reason} owner=queue pos=2", None),
        3: ("queue=eligible reason=- owner=queue pos=3", None),
    }
    first_after = (f"queue=eligible reason={expected_reason} owner=queue pos=1" if with_batch
                   else "queue=active reason=waiting_ci owner=queue pos=1")
    assert status_calls[1] == {
        1: (first_after, None),
        2: (f"queue=eligible reason={expected_reason} owner=queue pos=2", None),
        3: ("queue=eligible reason=- owner=queue pos=3", None),
    }
    assert "held" not in after and "9" not in after["published"]


def test_batch_waiting_matches_rehearsal_and_clears_after_batch(tmp_path, capsys):
    listing = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": BASE}
    state = {"version": 1, "cursor": 0, "repositories": {"one": _batch_row(members=(1,))}}
    store = _store(tmp_path / "pass", ["one"], state)
    log = []
    qp.run_pass([_repo("one", log, listing=listing, reads={9: WAITING})], store, now=lambda: 50, clock=lambda: 50)
    pass_sent = [entry[2] for entry in log if entry[1] == "queue_status"][-1]

    reh_dir = tmp_path / "reh"
    reh_dir.mkdir(mode=0o700)
    state_file = reh_dir / "queue.json"
    state_file.write_text(json.dumps(state))
    state_file.chmod(0o600)
    (reh_dir / "listing").write_text(json.dumps(listing))
    (reh_dir / "answers").write_text(json.dumps({"ok": True, "inspect": {"9": WAITING}}))
    assert qr.main(["--state", str(state_file), "--repository", "one", "--from", "one",
                    "--operator", "owner", "--executor", "bot", "--now", "50",
                    "--listing", str(reh_dir / "listing"), "--answers", str(reh_dir / "answers")]) == 0
    reh_sent = json.loads(capsys.readouterr().out)["operations"][-1]["descriptions"]
    normalized = {str(pr): [text, head] for pr, (text, head) in pass_sent.items()}
    assert normalized == reh_sent == {
        "1": ["queue=eligible reason=batch_waiting owner=queue pos=1", None],
        "2": ["queue=eligible reason=- owner=queue pos=2", None],
    }

    # Once the batch clears and another PR takes the active slot, PR 1 returns to reason=-;
    # when PR 1 leaves the listing it gets queue=done on its recorded head.
    cleared = store.read()
    cleared["repositories"]["one"]["batch"] = None
    cleared["repositories"]["one"]["active"] = {"pr": 3, "head": HEAD, "base": BASE, "run": [None, None], "wait_since": 55}
    store.path.write_text(json.dumps(cleared))
    log.clear()
    l_after = {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}, "main_head_sha": BASE}
    qp.run_pass([_repo("one", log, listing=l_after, reads={3: WAITING})], store, now=lambda: 60, clock=lambda: 60)
    assert [entry[2] for entry in log if entry[1] == "queue_status"][-1] == {
        1: ("queue=eligible reason=- owner=queue pos=2", None),
        2: ("queue=eligible reason=- owner=queue pos=3", None),
        3: ("queue=active reason=waiting_ci owner=queue pos=1", None),
    }
    log.clear()
    l_merged = {"ok": True, "pull_requests": [2, 3], "head_refs": {}, "main_head_sha": BASE}
    qp.run_pass([_repo("one", log, listing=l_merged, reads={3: WAITING})], store, now=lambda: 70, clock=lambda: 70)
    assert [entry[2] for entry in log if entry[1] == "queue_status"][-1][1] == (
        "queue=done reason=- owner=- pos=-", HEAD)


@pytest.mark.parametrize("mode", ["hold", "release", "pass", "rehearsal"])
def test_legacy_staging_published_record_gets_queue_done_once(tmp_path, capsys, mode):
    row = _batch_row(members=(1,))
    # Without a held record, only the last publish of the pass writes.
    old = "queue=eligible reason=- owner=queue pos=3" if mode == "pass" else QUEUE_HELD
    row["published"] = {"1": [HEAD, old], "9": [HEAD, old]}
    if mode == "release":
        row["held"] = "plan-1"
    state = {"version": 1, "cursor": 0, "repositories": {"one": row}}
    listing = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": BASE}
    store = _store(tmp_path, ["one"], state)
    (tmp_path / "listing").write_text(json.dumps(listing))
    (tmp_path / "answers").write_text(json.dumps({"ok": True, "inspect": {"9": WAITING}}))

    def run(t):
        """The descriptions that one run sends, and the published record after it."""
        if mode == "rehearsal":
            assert qr.main(["--state", str(store.path), "--repository", "one", "--from", "one",
                            "--operator", "owner", "--executor", "bot", "--now", str(t),
                            "--listing", str(tmp_path / "listing"), "--answers", str(tmp_path / "answers")]) == 0
            after = json.loads(capsys.readouterr().out)
            _store(tmp_path, ["one"], {**state, "repositories": {"one": after["after"]}})
            return ([{int(k): tuple(v) for k, v in op["descriptions"].items()}
                     for op in after["operations"] if op["operation"] == "queue_status"], after["after"]["published"])
        log = []
        repo = _repo("one", log, listing=listing, reads={9: WAITING})
        if mode == "hold":
            # A new hold id, so that the second run publishes again.
            assert _hold(repo, store, t, hold_id=f"plan-{t}")[0]["ok"] is True
        else:
            qp.run_pass([repo], store, now=lambda: t, clock=lambda: t, guard=lambda: None)
        return ([entry[2] for entry in log if entry[1] == "queue_status"],
                store.read()["repositories"]["one"]["published"])

    first, after_first = run(60)
    second, after_second = run(70)
    assert [sent[9] for sent in first + second if 9 in sent] == [("queue=done reason=- owner=- pos=-", HEAD)]
    assert 9 in first[0] and second
    assert "9" not in after_first and "9" not in after_second
    expected = ({1: (QUEUE_HELD, None), 2: (QUEUE_HELD, None)} if mode == "hold" else
                {1: ("queue=eligible reason=batch_waiting owner=queue pos=1", None),
                 2: ("queue=eligible reason=- owner=queue pos=2", None)})
    assert all({pr: pair for pr, pair in sent.items() if pr != 9} == expected for sent in first + second)
