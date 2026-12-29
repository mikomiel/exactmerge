"""The guard before each write, and the start of a pass."""

from __future__ import annotations

import copy
import json
from functools import partial

import pytest
from test_queue_rehearsal import BATCH, LISTING, ROW, run
from test_queue_state import FULL, posix

from merge_guard import queue_guard as qg
from merge_guard import queue_rehearsal as qr
from merge_guard import queue_state as qs
from merge_guard.operations import _OPERATIONS, _OPTIONAL, CheckedOperations
from merge_guard.queue_order import QueueRules, listing_facts
from merge_guard.queue_state import QueueStateError, QueueStore
from merge_guard.queue_turn import RepositoryTurn

HOLD = ("EXAMPLE_WAITING", "an example")
GUARDED = {"refresh", "merge", "mark_candidate", "rerun_lost", "rerun_lost_main", "batch_open", "batch_merge", "batch_abort",
           "inspect_batch_candidate"}


@pytest.mark.parametrize("name", sorted({*_OPERATIONS, *_OPTIONAL}))
def test_each_write_waits_for_the_guard(name):
    called, answers = [], [HOLD, None]
    gate = type("Gate", (), {name: lambda _, *arguments: called.append(arguments) or "answer"})()
    guarded = qg.GuardedOperations(gate, lambda: qg.check_guard(lambda: answers.pop(0), {}, lambda: None))
    if name in GUARDED:
        with pytest.raises(qg.PassYield):
            getattr(guarded, name)("example", 1)
        assert called == []
    assert getattr(guarded, name)("example", 1) == "answer" and called == [("example", 1)]
    assert len(answers) == (0 if name in GUARDED else 2)
    gate.new = lambda *, number: number
    with pytest.raises(qg.PassYield):  # a member that has no place in the list is guarded
        qg.GuardedOperations(gate, lambda: qg.check_guard(lambda: HOLD, {}, lambda: None)).new(number=1)
    assert qg.GuardedOperations(gate, lambda: None).new(number=1) == 1
    with pytest.raises(AttributeError):
        guarded.absent  # noqa: B018 - an unknown member is no member


@pytest.mark.parametrize(("clock", "stamp"), [(None, 5), (lambda: 9, 9)], ids=["before the start", "after it"])
def test_a_hold_saves_the_state_and_then_raises(clock, stamp):
    state, saved = {"last_pass": 5}, []
    with pytest.raises(qg.PassYield, match="^EXAMPLE_WAITING$") as held:
        qg.check_guard(lambda: HOLD, state, lambda: saved.append(dict(state)), clock)
    assert saved == [{"last_pass": stamp}] and isinstance(held.value, QueueStateError)
    assert (held.value.reason, held.value.detail) == HOLD
    qg.check_guard(lambda: None, state, lambda: pytest.fail("saved"), clock)
    assert state == {"last_pass": stamp}

    def full():
        raise QueueStateError("AUTOMERGE_STATE_FULL")

    with pytest.raises(QueueStateError, match="^AUTOMERGE_STATE_FULL$"):  # still an error that ends the pass
        qg.check_guard(lambda: HOLD, state, full)


@posix
def test_a_hold_that_cannot_be_saved_ends_the_pass_too(tmp_path):
    made, answers = [], iter([HOLD])  # after the hold, the guard would let each write pass
    gate = type("Gate", (), {"__getattr__": lambda _, name: lambda *arguments: made.append(name) or {"ok": True}})()
    state = {"version": 1, "cursor": 0, "repositories": {"example": {"active": None, "parked": {}}}}
    save = partial(QueueStore(tmp_path / "gone" / "queue.json", repositories=["example"]).save, state)
    turn = RepositoryTurn("example", qg.GuardedOperations(
        CheckedOperations(gate), partial(qg.check_guard, lambda: next(answers, None), state, save)), lambda: 9)
    facts = listing_facts({**ONE, "main_head_sha": "a" * 40}, [1], QueueRules("operator"))
    with pytest.raises(QueueStateError, match="^AUTOMERGE_STATE_WRITE_FAILED$"):
        for step in qr.STEPS:
            step(turn, state["repositories"]["example"], facts, [1], open_prs=frozenset([1]), save=save)
    assert not GUARDED & {*made} and next(answers, None) is None


#: Each time from which a wait counts.
PLACES = [("active", "wait_since"), ("active", "scanned"), ("active", "ci_missing", 1), ("active", "unmergeable", 2),
          ("active", "progress", 1), ("batch", "wait_since"), ("batch", "progress", 1), ("parked", "2", "since"),
          ("linger_since",)]


def state_with(times, **top):
    state = {**copy.deepcopy(FULL), **top}
    for (*path, key), time in zip(PLACES, times, strict=True):
        record = state["repositories"]["example"]
        for step in path:
            record = record[step]
        record[key] = time
    return state


@pytest.mark.parametrize(("last", "ceiling", "shifted"), [
    (700, 5000, [10, 1, 1, 1, 20, 0, 1, 1, 5]),
    (699, 5000, [311, 302, 302, 302, 321, 301, 302, 302, 306]),
    (699, 302, [302, 302, 302, 302, 302, 301, 302, 302, 302]),
    (699, 15, [15, 15, 15, 15, 20, 15, 15, 15, 15]),
    (2000, 5000, [10, 1, 1, 1, 20, 0, 1, 1, 5]),
    (0, 5000, [1010, 1001, 1001, 1001, 1020, 1000, 1001, 1001, 1005]),
    (None, 5000, [10, 1, 1, 1, 20, 0, 1, 1, 5]),
], ids=["300 s", "301 s", "not past now", "later than now", "clock went back", "last pass at 0", "no last pass"])
def test_the_gap_is_no_waiting(caplog, last, ceiling, shifted):
    state = state_with([10, 1, 1, 1, 20, 0, 1, 1, 5], cursor=4, last_pass=last)
    if last is None:
        del state["last_pass"]
    with caplog.at_level("INFO"):
        assert qg.enter_pass(state, ["a", "b", "c"], lambda: 1000, lambda: ceiling) == ["b", "c", "a"]
    assert state == state_with(shifted, cursor=2, last_pass=1000)
    moved = last is not None and 1000 - last > 300
    assert caplog.messages == ([f"automerge: pass gap {1000 - last} s; re-based 9 wait timestamps"] if moved else [])


def test_a_row_with_the_least_fields_has_no_time_to_move():
    bare = {"cursor": 0, "last_pass": 0, "repositories": {"example": {"active": None, "parked": {"2": {}}}}}
    assert qg.enter_pass(bare, [], lambda: 1000, lambda: 1000) == []
    assert bare == {"cursor": 0, "last_pass": 1000, "repositories": {"example": {"active": None, "parked": {"2": {}}}}}


EXPECTED_TIMESTAMPS = frozenset({
    ("last_pass",),
    ("repositories", "alpha", "active", "wait_since"),
    ("repositories", "alpha", "active", "scanned"),
    ("repositories", "alpha", "active", "progress", 1),
    ("repositories", "alpha", "active", "ci_missing", 1),
    ("repositories", "alpha", "active", "unmergeable", 2),
    ("repositories", "alpha", "batch", "wait_since"),
    ("repositories", "alpha", "batch", "progress", 1),
    ("repositories", "alpha", "parked", "2", "since"),
    ("repositories", "alpha", "linger_since"),
})


def _maximal_alpha_state():
    return {
        "version": FULL["version"],
        "cursor": FULL["cursor"],
        "last_pass": FULL["last_pass"],
        "repositories": {"alpha": copy.deepcopy(FULL["repositories"]["example"])},
    }


def _leaf_at(state, path):
    container = state
    for step in path[:-1]:
        container = container[step]
    return container, path[-1]


def _scalar_leaves(state):
    leaves = []

    def walk(node, path):
        items = node.items() if isinstance(node, dict) else enumerate(node)
        for key, value in items:
            leaf = (*path, key)
            if isinstance(value, (dict, list)):
                yield from walk(value, leaf)
            else:
                def get(target, _path=leaf):
                    container, slot = _leaf_at(target, _path)
                    return container[slot]

                def set_(target, new_value, _path=leaf):
                    container, slot = _leaf_at(target, _path)
                    container[slot] = new_value

                yield leaf, get, set_

    leaves.extend(walk(state, ()))
    return leaves


def _discover_timestamp_paths(state):
    discovered = []
    for path, get, set_ in _scalar_leaves(state):
        original = get(state)
        try:
            set_(state, 1234.5)
            try:
                qs.validate(state, ["alpha"])
            except QueueStateError:
                continue
            rejected_all = True
            for bad in (-1.0, float("nan"), float("inf"), True, "not-a-time"):
                set_(state, bad)
                try:
                    qs.validate(state, ["alpha"])
                except QueueStateError as exc:
                    assert str(exc) == "AUTOMERGE_STATE_INVALID"
                else:
                    rejected_all = False
                    break
            if rejected_all:
                discovered.append((path, get, set_))
        finally:
            set_(state, original)
    return discovered


def _assert_wait_clocks_rebased(state, discovered_timestamps, *, started, gap, now):
    before = {path: get(state) for path, get, _ in discovered_timestamps}
    qg.enter_pass(state, ["alpha"], lambda: started, lambda: now)
    qs.validate(state, ["alpha"])
    for path, get, _ in discovered_timestamps:
        if path == ("last_pass",):
            assert get(state) == started
        else:
            old = before[path]
            expected = min(old + gap, max(old, now))
            assert get(state) == expected, f"wait clock {path} did not rebase: {get(state)} != {expected}"


def test_every_validator_timestamp_is_discovered_and_rebased_across_a_gap():
    state = _maximal_alpha_state()
    assert qs.validate(state, ["alpha"]) is state

    discovered = _discover_timestamp_paths(state)
    discovered_paths = {path for path, _, _ in discovered}
    assert discovered_paths == EXPECTED_TIMESTAMPS
    assert {
        ("cursor",),
        ("repositories", "alpha", "active", "pr"),
        ("repositories", "alpha", "batch", "pr"),
        ("repositories", "alpha", "ticket_streak"),
    }.isdisjoint(discovered_paths)

    gap = qg.PASS_GAP_SECONDS + 100.0
    state["last_pass"] = 100.0
    before = {path: get(state) for path, get, _ in discovered}
    _assert_wait_clocks_rebased(state, discovered, started=100.0 + gap, gap=gap, now=5000.0)
    for path, get, _ in discovered:
        if path != ("last_pass",):
            assert get(state) == before[path] + gap

    capped = _maximal_alpha_state()
    capped["last_pass"] = 100.0
    capped_ceiling = 405.0
    capped["repositories"]["alpha"]["active"]["ci_missing"][1] = 600.0
    _assert_wait_clocks_rebased(capped, discovered, started=100.0 + gap, gap=gap, now=capped_ceiling)
    assert capped["repositories"]["alpha"]["active"]["wait_since"] == capped_ceiling
    assert capped["repositories"]["alpha"]["active"]["ci_missing"][1] == 600.0


def test_wait_clock_check_catches_a_dropped_clock(monkeypatch):
    base = _maximal_alpha_state()
    discovered = _discover_timestamp_paths(base)
    original = qg._wait_clocks
    gap = qg.PASS_GAP_SECONDS + 100.0
    count = len(list(original(copy.deepcopy(base))))
    assert count == len(EXPECTED_TIMESTAMPS) - 1

    for drop_index in range(count):
        def drop_one(target, _index=drop_index):
            clocks = list(original(target))
            del clocks[_index]
            yield from clocks

        monkeypatch.setattr(qg, "_wait_clocks", drop_one)
        state = _maximal_alpha_state()
        state["last_pass"] = 100.0
        with pytest.raises(AssertionError, match="did not rebase"):
            _assert_wait_clocks_rebased(state, discovered, started=100.0 + gap, gap=gap, now=5000.0)


READ = {"ok": True, "pr_state": "open", "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "ci_run_conclusion": "success",
        "review_state": "approved"}
STAGING = {**READ, "base_sha": "a" * 40}
LOST = {"ok": False, "code": "RERUN_NOT_LOST"}
IDLE, ONE, THREE = {"active": None, "parked": {}}, {**LISTING, "head_refs": {}}, {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}}
STAGED = {"ok": True, "pull_requests": [1, 9], "head_refs": {"9": BATCH["branch"]}}
MOVED = {"ok": True, "head_sha": "d" * 40}
FRESH = [{**READ, "blocking_reason": "CI_BASE_STALE"}, READ | MOVED]
#: Turns that together reach each write through each step that catches errors: the listing, the row, the answers and the
#: options. Then each call that the guard sees, in order.
TURNS = {
    "a long turn": (THREE, {**IDLE, "clear_candidates": [3]}, {
        "rerun_lost_main": {"ok": False, "code": "RERUN_NOT_RED"}, "inspect": dict.fromkeys("123", FRESH),
        "inspect_batch_candidate": dict.fromkeys("123", READ), "refresh": dict.fromkeys("123", MOVED)},
        ("--marks-candidates", "--batching", "coalesce"),
        "rerun_lost_main mark_candidate" + 3 * " inspect_batch_candidate" + " batch_open refresh" + 2 * " inspect_batch_candidate"
        + " batch_open mark_candidate"),
    "a merge": (ONE, IDLE, {"inspect": {"1": READ}}, (), "rerun_lost_main merge"),
    "lost CI": (ONE, IDLE, {"inspect": {"1": {**READ, "ci_state": "red", "ci_run_conclusion": "failure"}}, "rerun_lost": {"1": LOST}}, (),
                "rerun_lost_main rerun_lost"),
    "a batch merge": (STAGED, {**IDLE, "batch": BATCH}, {"inspect": {"9": STAGING}}, (), "rerun_lost_main batch_merge"),
    "a red batch": (STAGED, {**IDLE, "batch": BATCH}, {
        "inspect": {"9": {**STAGING, "ci_state": "red", "ci_run_conclusion": "failure"}}, "rerun_lost": {"9": LOST}, "batch_abort": {"9": {"ok": True}}},
        (), "rerun_lost_main rerun_lost batch_abort"),
}


def test_the_turns_reach_each_guarded_member():
    assert {name for *_, guarded in TURNS.values() for name in guarded.split()} == GUARDED


@posix
@pytest.mark.parametrize("turn", TURNS)
def test_a_hold_at_any_check_of_a_turn_ends_it(tmp_path, capsys, monkeypatch, turn):
    listing, row, answers, extra, guarded = TURNS[turn]
    calls, saved = [], []
    for name in {*_OPERATIONS, *_OPTIONAL}:
        member = getattr(qr.RecordedGate, name)
        monkeypatch.setattr(qr.RecordedGate, name, lambda gate, *arguments, _name=name, _member=member: (
            calls.append(_name), _member(gate, *arguments))[1])
    encoded = qr.encoded_state
    monkeypatch.setattr(qr, "encoded_state", lambda state, names: (saved.append(copy.deepcopy(state)), encoded(state, names))[1])

    check = qr.check_guard
    monkeypatch.setattr(qr, "check_guard", lambda *arguments: (calls.append("check"), check(*arguments))[1])

    def rehearse(*guard):
        calls.clear(), saved.clear()
        return run(tmp_path, capsys, {"ok": True, **answers, "guard": guard}, listing, row, extra)[1], [*calls]

    free, all_calls = rehearse()
    checks = [index for index, name in enumerate(all_calls) if name == "check"]
    seen = [name for name in all_calls if name != "check"]
    assert [name for name in seen if name in GUARDED] == guarded.split() and "hold" not in free and seen[-1] == "queue_status"
    assert len(checks) == len(guarded.split()) + 2 + (turn == "lost CI")  # entry, round 1, and round 2 after park
    for number, index in enumerate(checks[1:], 1):  # check 0 is the one before the start of the pass
        report, done = rehearse(*[None] * number, HOLD)
        assert [name for name in done if name != "check"] == [name for name in all_calls[:index] if name != "check"], number
        assert report["hold"] == {"reason": HOLD[0], "detail": HOLD[1]} and not report["stopped"]
        assert report["operations"] == free["operations"][:len(report["operations"])]
        assert (saved[-1]["repositories"]["example"], saved[-1]["last_pass"]) == (report["after"], 5)
    assert "hold" not in rehearse(*[None] * len(checks), HOLD)[0]  # there is no other check


@posix
def test_the_guard_answers_make_the_rehearsal_a_whole_pass(tmp_path, capsys):
    active = {"pr": 1, "head": "b" * 40, "base": "c" * 40, "run": [None, None], "wait_since": 100}
    state = json.dumps({"version": 1, "cursor": 1, "last_pass": 1000, "repositories": {"example": {"active": active, "parked": {}}}})
    answers = {"ok": True, "inspect": {"1": {**READ, "ci_state": "pending", "blocking_reason": "CI_RUN_QUEUED"}}}
    names = ("--now", "2000", "--repository", "other")
    for guard, wait, order, last, reasons in (([], 1100, ["other", "example"], 2000, ["CI_RUN_QUEUED"]), ([["EXAMPLE_WAITING", ""]], 100, None, 1000, [])):
        report = run(tmp_path, capsys, {**answers, "guard": guard}, state=state, listing=ONE, extra=names)[1]
        assert (report["after"]["active"]["wait_since"], report.get("order"), report["last_pass"]) == (wait, order, last)
        assert (report["cursor"], "hold" in report) == ((1, True) if guard else (0, False))
        assert [item["reason"] for item in report["results"]] == reasons
    report = run(tmp_path, capsys, answers, state=state, listing=ONE, extra=names)[1]  # no guard: only the steps
    assert report["after"]["active"]["wait_since"] == 100 and not {"hold", "order", "cursor", "last_pass"} & {*report}


@posix
@pytest.mark.parametrize("guard", [None, {}, [False], [[]], [["A"]], [["A", "b", "c"]], [["A", 1]], ["AB"]], ids=str)
def test_a_damaged_guard_is_refused(tmp_path, capsys, guard):
    assert run(tmp_path, capsys, {"ok": True, "guard": guard}, row=ROW) == (2, {"error": "queue_answers_unusable"})
