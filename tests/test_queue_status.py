"""The status texts of a queue, what is published and what the record keeps."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from merge_guard import queue_status as qs
from merge_guard.operations import OperationRefused
from merge_guard.queue_state import QueueStateError
from merge_guard.queue_turn import RepositoryTurn

A, B = "a" * 40, "b" * 40
ACTIVE = "queue=active reason=- owner=queue pos=1"
RED = "queue=parked reason=ci_failed owner=author pos=-"
RED_HELD = f"{RED} run=7 held=deploy_in_progress"


def parked(reason):
    return {"reason": reason, "head": A, "run": [None, None], "review": [None, None]}


def red_parks(run):
    """A park with a run id and one with ``run``, or without the list when ``run`` is ``None``."""
    bad = parked("ci_failed")
    if run is None:
        del bad["run"]
    else:
        bad["run"] = run
    return {"active": None, "parked": {"1": {**parked("ci_failed"), "run": [7, 1]}, "2": bad}}


#: Only the first of the two parks names its run.
ONE_RUN = {1: (f"{RED} run=7", A), 2: (RED, A)}


def eligible(position, reason="-"):
    return (f"queue=eligible reason={reason} owner=queue pos={position}", None)


@pytest.mark.parametrize(("row", "reasons", "expected"), [
    ({"active": None}, None, {1: eligible(1), 2: eligible(2)}),
    ({"active": {"pr": 2}}, None, {1: eligible(2), 2: (ACTIVE, None)}),
    ({"active": None}, {2: "reviewing"}, {1: eligible(1), 2: eligible(2, "reviewing")}),
    ({"active": None, "parked": {"1": {**parked("conflict"), "run": [7, 1]}}}, None,
     {1: ("queue=parked reason=conflict owner=author pos=-", A), 2: eligible(1)}),
    ({"active": None, "parked": {"1": parked("author_hold")}}, None,
     {1: ("queue=parked reason=author_hold owner=author pos=-", None), 2: eligible(1)}),
    ({"active": None, "parked": {"1": parked("renovate_major")}, "consented": {"1": [B, "renovate_major"]}},
     None, {1: ("queue=parked reason=renovate_consent_stale owner=operator pos=-"
                + f" consented={B} hold=major", None), 2: eligible(1)}),
    *[(red_parks(run), None, ONE_RUN)
      for run in ([None, 1], [True, 1], [0, 1], [-3, 1], ["7", 1], [], None)],
    ({"active": None, "parked": {"1": {**parked("renovate_ci_failed"), "run": [7, 1]}}}, None,
     {1: ("queue=parked reason=renovate_ci_failed owner=operator pos=-", A), 2: eligible(1)}),
], ids=["eligible", "active", "reasons", "parked", "held-park", "stale-consent", "run-none", "run-bool",
        "run-zero", "run-negative", "run-text", "run-empty", "run-missing", "run-of-renovate"])
def test_the_descriptions(row, reasons, expected):
    assert qs.descriptions({"parked": {}, **row}, [1, 2], "-", reasons) == expected


def test_the_active_one_shows_its_reason_also_with_a_park():
    row = {"active": {"pr": 1}, "parked": {"1": parked("conflict")}}
    assert qs.descriptions(row, [1], "reviewing") == {
        1: ("queue=active reason=reviewing owner=queue pos=1", None)}


def test_open_batch_members_show_batch_waiting_until_batch_ends():
    batch = {"pr": 9, "members": [{"pr": 1}, {"pr": 3}, {"pr": True}, "bad"]}
    row = {"active": None, "parked": {"3": parked("conflict")}, "batch": batch}
    assert qs.descriptions(row, [1, 2, 3, 4, 9], "-") == {
        1: eligible(1, "batch_waiting"),
        2: eligible(2),
        3: ("queue=parked reason=conflict owner=author pos=-", A),
        4: eligible(3),
    }
    assert qs.descriptions(row, [1, 2], "-", {1: "reviewing"}) == {
        1: eligible(1, "reviewing"),
        2: eligible(2),
    }
    # After split, abort, or completion, remaining open members return to "-" and merged ones get done.
    cleared = {"active": None, "parked": {}, "batch": None,
               "published": {"1": [A, eligible(1, "batch_waiting")[0]],
                             "2": [A, eligible(2, "batch_waiting")[0]]}}
    described = qs.descriptions(cleared, [2], "-")
    assert described == {2: eligible(1)}
    ok, sent, after = publish(cleared, described)
    assert ok and sent[0][0] == {2: eligible(1), 1: (qs.QUEUE_DONE, A)}
    assert after == {"2": [B, eligible(1)[0]]}


def publish(row, described, answer=None, **options):
    """The result, the descriptions and published pairs sent, and the record after."""
    sent = []

    def queue_status(repository, wanted, known):
        sent.append((wanted, known))
        if isinstance(answer, Exception):
            raise answer
        proven = {str(n): [head or B, text] for n, (text, head) in wanted.items()}
        return answer or {"ok": True, "published": proven}

    turn = RepositoryTurn("example", SimpleNamespace(queue_status=queue_status), lambda: 5)
    return qs.publish(turn, row, described, **options), sent, row.get("published")


NEW = {1: ("new", None)}
OLD, HELD, DONE = [A, "old"], [A, qs.QUEUE_HELD], [A, qs.QUEUE_DONE]
UNPROVEN = {"ok": True, "published": {"1": None, "2": None}}
#: No answer for 1, and one for a pull request that has no text.
PARTIAL = {"ok": True, "published": {"2": [B, "new"], "9": [B, "new"]}}


@pytest.mark.parametrize(("before", "described", "options", "answer", "ok", "known", "after"), [
    ({}, NEW, {}, None, True, {}, {"1": [B, "new"]}),
    ({"1": OLD, "2": OLD}, NEW, {}, None, True, {"1": OLD, "2": OLD}, {"1": [B, "new"]}),
    ({"2": OLD}, NEW, {"retain_published": [2]}, None, True, {"2": OLD}, {"1": [B, "new"], "2": OLD}),
    ({"1": HELD}, {1: (qs.QUEUE_HELD, None)}, {"reassert_held": True}, None, True, {},
     {"1": [B, qs.QUEUE_HELD]}),
    ({"1": HELD}, NEW, {"reassert_held": True}, None, True, {"1": HELD}, {"1": [B, "new"]}),
    ({"1": OLD}, NEW, {}, UNPROVEN, False, {"1": OLD}, {}),
    ({"1": HELD, "2": HELD}, NEW, {}, UNPROVEN, False, {"1": HELD, "2": HELD}, {"1": HELD, "2": DONE}),
    ({"1": OLD}, NEW, {}, {"ok": False, "code": "EXAMPLE"}, False, {"1": OLD}, {"1": OLD}),
    ({"1": OLD}, NEW, {}, OperationRefused("EXAMPLE"), False, {"1": OLD}, {"1": OLD}),
    ({"1": OLD}, NEW, {}, OperationRefused("EXAMPLE", claim_error=["x"]), False, {"1": OLD}, {"1": OLD}),
    ({"1": OLD}, NEW, {"retain_published": [1]}, UNPROVEN, False, {"1": OLD}, {}),
    ({"1": HELD, "2": OLD}, {**NEW, 2: ("new", None)}, {}, PARTIAL, False, {"1": HELD, "2": OLD},
     {"1": HELD, "2": [B, "new"]}),
    ({"1": HELD, "2": HELD}, {1: (qs.QUEUE_HELD, None)}, {"reassert_held": True, "retain_published": [2]}, None,
     True, {"2": HELD}, {"1": [B, qs.QUEUE_HELD], "2": HELD}),
    ({"1": [A, RED_HELD]}, {1: (RED_HELD, A)}, {"reassert_held": True}, None, True, {}, {"1": [A, RED_HELD]}),
    ({"1": [A, RED_HELD]}, NEW, {}, UNPROVEN, False, {"1": [A, RED_HELD]}, {"1": [A, RED_HELD]}),
], ids=["first", "done", "retained", "reassert", "release", "unproven", "failed-release", "refused", "raised",
        "claim-not-text", "retained-with-new-text", "no-answer-for-one", "reassert-beside-retained",
        "reassert-run-hold", "failed-run-release"])
def test_what_is_published_and_kept(before, described, options, answer, ok, known, after):
    result, sent, record = publish({"published": before}, described, answer, **options)
    assert (result, sent[0][1], record) == (ok, known, after)


def test_a_departed_pull_request_gets_done_on_its_recorded_head():
    sent = publish({"published": {"2": OLD}}, NEW)[1]
    assert sent[0][0] == {**NEW, 2: (qs.QUEUE_DONE, A)}
    assert publish({"published": {"2": DONE}}, {})[2] == {}


@pytest.mark.parametrize("before", [OLD, HELD])
def test_a_failed_last_text_is_written_again(before):
    row = {"published": {"2": before}}
    for answer, ok, known, after in ((UNPROVEN, False, {"2": before}, {"2": DONE}), (None, True, {}, {})):
        assert publish(row, {}, answer) == (ok, [({2: (qs.QUEUE_DONE, A)}, known)], after)


@pytest.mark.parametrize("answer", [UNPROVEN, {"ok": False, "code": "EXAMPLE"}, OSError("lost")])
def test_a_return_after_an_unproven_last_text_differs_from_the_record(answer):
    row = {"published": {"2": OLD}}
    publish(row, {}, answer)
    # An adapter may skip a text that is equal to the known one. The old text must not be that.
    _, ((_, known),), after = publish(row, {2: (OLD[1], OLD[0])})
    assert known == {"2": DONE} and after == {"2": OLD}


@pytest.mark.parametrize(("row", "options", "after"), [
    ({}, {}, {}),
    ({"published": {"2": OLD}}, {"retain_published": [2]}, {"2": OLD}),
])
def test_nothing_to_say_makes_no_call(row, options, after):
    assert publish(row, {}, **options) == (True, [], after)


def test_the_log_and_damaged_state(caplog):
    publish({}, NEW, {"ok": False, "code": "EXAMPLE"})
    publish({}, {10: ("new", None), 2: ("new", None)}, {"ok": True, "published": {"10": None, "2": None}})
    assert caplog.messages == ["automerge queue status not published: example EXAMPLE",
                               "automerge queue status not published: example#2,10"]
    with pytest.raises(QueueStateError):
        publish({}, NEW, QueueStateError("EXAMPLE"))
    with pytest.raises(KeyError):  # a success must say what is published
        publish({}, NEW, {"ok": True})
