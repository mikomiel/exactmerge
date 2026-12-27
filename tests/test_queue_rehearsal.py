"""The rehearsal command: its output, its refusals and that it writes nothing."""

from __future__ import annotations

import copy
import json
import os

import pytest

from merge_guard import queue_rehearsal as qr
from merge_guard.operations import OperationRefused
from merge_guard.queue_state import MAX_BYTES

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
PARK = {"reason": "renovate_major", "head": "a" * 40, "run": [None, None], "review": [None, None]}
ROW = {"active": None, "parked": {"2": PARK}, "clear_candidates": [1]}
LISTING = {"ok": True, "pull_requests": [1]}


def compact(state):
    return json.dumps(state, separators=(",", ":"))


def run(tmp_path, capsys, answers, listing=LISTING, row=ROW, extra=(), state=None):
    """Run the command on a state file with ``row``, or with the text ``state``."""
    tmp_path.chmod(0o700)
    text = state or json.dumps({"version": 1, "cursor": 0, "repositories": {"example": row}})
    state = tmp_path / "queue.json"
    state.write_text(text)
    state.chmod(0o600)
    files = {"listing": listing, "answers": answers}
    for name, content in files.items():
        (tmp_path / name).write_text(content if isinstance(content, str) else json.dumps(content))
    written = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    code = qr.main(["--state", str(state), "--repository", "example", "--from", "example",
                    "--operator", "owner", "--executor", "bot", "--now", "5", *extra,
                    "--listing", str(tmp_path / "listing"), "--answers", str(tmp_path / "answers")])
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == written
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(("answers", "message"), [
    ({"inspect": {"2": {"ok": True, "pr_state": "merged"}}}, "merged outside the queue example#2"),
    ({}, "unread example#2 REHEARSAL_ANSWER_MISSING"),
    ({"inspect": {"2": []}}, "unread example#2 CANDIDATE_ERROR:Unusable"),
], ids=["merged", "missing", "damaged"])
def test_the_command_shows_one_turn(tmp_path, capsys, answers, message):
    code, report = run(tmp_path, capsys, {"ok": True, **answers}, extra=["--marks-candidates"])
    assert code == 0 and message in report.pop("messages")[0]
    text = "queue=eligible reason=- owner=queue pos=1"
    assert report == {
        "from": "example", "stopped": False, "results": [], "before": ROW,
        "after": {"active": None, "parked": {}, "published": {"1": ["0" * 40, text]}},
        "operations": [{"operation": "mark_candidate", "pr": 1, "candidate": False},
                       {"operation": "queue_status", "descriptions": {"1": [text, None]}, "published": {}}]}


def test_the_rerun_is_asked_before_the_prepare_step_writes(tmp_path, capsys):
    answers = {"ok": True, "rerun_lost_main": {"ok": False, "code": "RERUN_NOT_RED", "settled": True}}
    listing = {**LISTING, "main_head_sha": "a" * 40}
    report = run(tmp_path, capsys, answers, listing, extra=["--marks-candidates"])[1]
    operations = [item["operation"] for item in report["operations"]]
    assert operations == ["rerun_lost_main", "mark_candidate", "queue_status"]
    assert report["after"]["main_rerun_checked"] == ["a" * 40, "RERUN_NOT_RED"]


def test_a_recorded_write_answer_counts(tmp_path, capsys):
    answers = {"ok": True, "mark_candidate": {"1": {"ok": False, "code": "EXAMPLE"}}}
    report = run(tmp_path, capsys, answers, extra=["--marks-candidates"])[1]
    assert report["after"]["clear_candidates"] == [1]
    assert report["messages"][-1].endswith("mark not cleared: EXAMPLE")


@pytest.mark.parametrize(("answers", "head", "message"), [
    ({"inspect": {"1": {"head_sha": "b" * 40}}}, "b" * 40, None),
    ({"inspect": {"1": [{"head_sha": digit * 40} for digit in "abc"]}}, "a" * 40, None),
    ({"queue_status": {"ok": False, "code": "EXAMPLE"}}, None, "published: example EXAMPLE"),
    ({"queue_status": {"ok": True}}, None, "published: example CANDIDATE_ERROR:AnswerUnusable"),
    ({"queue_status": {"ok": True, "published": {"1": ["x", "t"]}}}, None,
     "published: example CANDIDATE_ERROR:AnswerUnusable"),
    ({"queue_status": {"ok": True, "published": {"1": ["b" * 40, 7]}}}, None,
     "published: example CANDIDATE_ERROR:AnswerUnusable"),
    ({"queue_status": {"ok": True, "published": {"2": ["b" * 40, "t"]}}}, None,
     "published: example CANDIDATE_ERROR:AnswerUnusable"),
], ids=["recorded-head", "first-of-a-list", "refused", "damaged", "damaged-head", "damaged-text", "not-described"])
def test_the_command_publishes_the_queued_order(tmp_path, capsys, answers, head, message):
    report = run(tmp_path, capsys, {"ok": True, **answers}, row={"active": None, "parked": {}})[1]
    text = "queue=eligible reason=- owner=queue pos=1"
    assert report["after"].get("published") == (head and {"1": [head, text]})
    assert report["messages"] == ([] if message is None else [f"automerge queue status not {message}"])


def test_a_stop_in_the_prepare_step_publishes_nothing(tmp_path, capsys):
    answers = {"ok": True, "inspect": {"1": {"ok": False, "code": "INTERNAL_ERROR"}}}
    listing = {**LISTING, "labels": {"1": ["gate/hold"]}}
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}})[1]
    assert (report["stopped"], report["operations"]) == (True, [])
    assert "published" not in report["after"]


def test_the_state_is_checked_after_publishing(tmp_path, capsys, monkeypatch):
    checked = []
    monkeypatch.setattr(qr, "encoded_state", lambda state, names: checked.append(copy.deepcopy(state)))
    report = run(tmp_path, capsys, {"ok": True}, row={"active": None, "parked": {}})[1]
    assert "published" in report["after"]
    assert checked[-1]["repositories"]["example"] == report["after"]


def test_one_with_no_turn_keeps_its_published_record(tmp_path, capsys):
    old = ["a" * 40, "queue=eligible reason=- owner=queue pos=2"]
    row = {"active": None, "parked": {}, "consented": {"2": ["a" * 40, "renovate_major"]}, "published": {"2": old}}
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {"2": "renovate/x"}}
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "review_state": "approved"}
    answers = {"ok": True, "inspect": {"1": read, "2": {"ok": False, "code": "EXAMPLE"}}}
    report = run(tmp_path, capsys, answers, listing, row)[1]
    refused = {"pr": 1, "outcome": "retained", "reason": "REHEARSAL_WRITE_REFUSED"}
    assert report["results"] == [{"pr": 2, "outcome": "retained", "reason": "EXAMPLE"}, refused]
    assert report["after"]["published"]["2"] == old
    assert list(report["operations"][-1]["descriptions"]) == ["1"]


def test_the_command_elects(tmp_path, capsys):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "review_state": "approved"}
    asked = {**read, "blocking_reason": "PR_REVIEW_CHANGES_REQUESTED", "agent_comments_pending": True,
             "agent_comment_review_base": "c" * 40}
    listing = {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {"3": "mq/main/staging-1"}}
    answers = {"ok": True, "inspect": {"1": asked, "2": read},
               "review_attempt": {"1": {"ok": True, "recovery_action": "operator"}}}
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}})[1]
    assert report["elected"] == [{"pr": 2, "tier": 0}] and report["after"]["active"]["pr"] == 2
    assert report["results"] == [{"pr": 1, "outcome": "retained", "reason": "REVIEW_EXECUTION_FAILED",
                                  "recovery_action": "operator", "comment_rereview": True},
                                 {"pr": 2, "outcome": "retained", "reason": "REHEARSAL_WRITE_REFUSED"}]
    texts = {number: text for number, (text, _) in report["operations"][-1]["descriptions"].items()}
    assert texts == {"1": "queue=parked reason=review_execution_failed owner=operator pos=-",
                     "2": "queue=active reason=- owner=queue pos=1"}
    del answers["review_attempt"]  # not offered: 1 waits, with no park and no record
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}})[1]
    assert ([item["pr"] for item in report["results"]], report["after"]["parked"]) == ([2], {})


def test_the_command_follows_the_active_one(tmp_path, capsys):
    active = {"pr": 1, "head": "b" * 40, "base": "c" * 40, "run": [None, None], "wait_since": 1}
    answers = {"ok": True, "inspect": {"1": {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "queue_hold": True}}}
    report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, {"active": active, "parked": {}})[1]
    assert (report["after"]["active"], report["after"]["parked"]["1"]["reason"]) == (None, "author_hold")
    assert report["operations"][0]["descriptions"]["1"][0].startswith("queue=parked reason=author_hold")
    del answers["inspect"]["1"]["queue_hold"]
    answers["inspect"]["1"]["adds_nothing"] = True  # elected and parked in one run
    report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, {"active": None, "parked": {}})[1]
    assert report["elected"] and report["after"]["parked"]["1"]["reason"] == "already_in_base"


def test_the_command_asks_for_a_rerun_only_with_a_recorded_answer(tmp_path, capsys):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "red", "ci_run_conclusion": "failure"}
    started = {"ok": True, "code": "RERUN_STARTED", "run_id": 7, "head_sha": "b" * 40, "rerun_jobs": [3]}
    for section, reason, noted, parked in (
            ({"1": started}, "CI_RERUN_LOST", [{"operation": "rerun_lost", "pr": 1}], False), ({"2": started}, "PR_CI_NOT_GREEN", [], True)):
        answers = {"ok": True, "inspect": {"1": read}, "rerun_lost": section}
        report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, {"active": None, "parked": {}})[1]
        assert report["results"][0]["reason"] == reason and report["operations"][:-1] == noted
        assert ("1" in report["after"]["parked"], report["messages"] == []) == (parked, parked)


BATCH = {"pr": 9, "branch": "mq/main/staging-1", "base": "a" * 40, "head": "b" * 40, "tree": "c" * 40, "run": [None, None],
         "members": [{"pr": 1, "head": "c" * 40, "base": "a" * 40, "claim": "d" * 64, "review": "none"}], "wait_since": 1, "rerun_used": False}


@pytest.mark.parametrize(("state", "aborts", "results", "error"), [
    ("open", {}, ["BATCH_WAIT"], None),
    ("closed", {}, ["REHEARSAL_WRITE_REFUSED"], "REHEARSAL_WRITE_REFUSED"),
    ("closed", {"9": {"ok": True}}, ["REHEARSAL_ANSWER_MISSING"], None),  # cleared: the election reads number 1
    ("closed", {"9": {}}, None, "queue_answers_unusable"),
])
def test_the_command_follows_a_batch(tmp_path, capsys, state, aborts, results, error):
    listing = {"ok": True, "pull_requests": [1, 9], "head_refs": {"9": "mq/main/staging-1"}}
    read = {"ok": True, "pr_state": state, "head_sha": "b" * 40, "base_sha": "a" * 40}
    answers, row = {"ok": True, "inspect": {"9": read}, "batch_abort": aborts}, {"active": None, "parked": {}}
    code, report = run(tmp_path, capsys, answers, listing, {**row, "batch": BATCH})
    assert (code, report.get("error")) == (0 if results else 2, error)
    if results:
        assert [item["reason"] for item in report["results"]] == results
        *writes, status = report["operations"]
        assert list(status["descriptions"]) == ["1"]  # the texts are published in each case
        assert writes == ([] if state == "open" else [
            {"operation": "batch_abort", "pr": 9, "branch": "mq/main/staging-1", "head": "b" * 40}])
    # Without the record, the option decides whether the staging pull request stops the election.
    reasons = [run(tmp_path, capsys, answers, listing, row, extra)[1]["results"][0]["reason"]
               for extra in ((), ("--batching", "drain"))]
    assert reasons == ["REHEARSAL_ANSWER_MISSING", "BATCH_ORPHAN_UNTRUSTED"]


@pytest.mark.parametrize(("read", "merges", "results", "landed"), [
    ({"ci_state": "green"}, {}, [(9, "REHEARSAL_WRITE_REFUSED")], False),
    ({"ci_state": "green"}, {"1": {"ok": True}}, [(9, "REHEARSAL_WRITE_REFUSED")], False),
    ({"ci_state": "green"}, {"9": {"ok": True, "origin_main_sha": "e" * 40}}, [(1, None)], True),
    ({"pr_state": "merged"}, {"9": {"ok": True}}, [(1, None)], True),
    ({"ci_state": "green"}, {"9": {"ok": 1}}, None, False),
])
def test_the_command_merges_a_batch_only_with_a_recorded_answer(tmp_path, capsys, read, merges, results, landed):
    listing = {"ok": True, "pull_requests": [1, 2, 9], "head_refs": {"9": "mq/main/staging-1"}, "main_head_sha": "a" * 40}
    read = {"ok": True, "pr_state": "open", "head_sha": "b" * 40, "base_sha": "a" * 40, **read}
    answers = {"ok": True, "inspect": {"9": read}, "batch_merge": merges}
    code, report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}, "batch": BATCH})
    if results is None:
        assert (code, report) == (2, {"error": "queue_answers_unusable"})
        return
    assert [(item["pr"], item.get("reason")) for item in report["results"]] == results
    write, status = report["operations"]
    assert write == {"operation": "batch_merge", "pr": 9, "expected_head": "b" * 40, "expected_base": "a" * 40}
    assert list(status["descriptions"]) == (["2"] if landed else ["1", "2"])  # a member that landed left the queue
    assert (report["after"]["batch"] is None) is landed and not report["stopped"]


def test_a_refresh_needs_a_recorded_answer(tmp_path, capsys):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "ci_run_conclusion": "success",
            "blocking_reason": "CI_BASE_STALE"}
    for section, record in (({"1": {"ok": True, "head_sha": "d" * 40}}, {"outcome": "refreshed", "head_sha": "d" * 40}),
                            ({"2": {"ok": True}}, {"outcome": "retained", "reason": "REHEARSAL_WRITE_REFUSED"})):
        answers = {"ok": True, "inspect": {"1": read}, "refresh": section}
        report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, {"active": None, "parked": {}})[1]
        assert report["results"] == [{"pr": 1, **record}] and report["after"]["active"]["head"] == "b" * 40
        assert report["operations"][:-1] == [
            {"operation": "refresh", "pr": 1, "expected_head": "b" * 40, "expected_base": "c" * 40}]


def test_a_merge_needs_a_recorded_answer_and_a_list_shows_a_second_read(tmp_path, capsys):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "review_state": "approved"}
    moved, listing = {**read, "head_sha": "d" * 40}, {**LISTING, "head_refs": {}}
    row = {"active": None, "parked": {}, "published": {"1": ["b" * 40, "x"]}}
    for reads, section, outcome in (([read, moved], {"1": {"ok": True}}, "merged"), ([read, moved], {"2": {"ok": True}}, "retained"),
                                    ([read, {**moved, "queue_hold": True}], {"1": {"ok": True}}, None)):
        report = run(tmp_path, capsys, {"ok": True, "inspect": {"1": reads}, "merge": section}, listing, row)[1]
        *writes, status = report["operations"]
        assert writes == ([{"operation": "merge", "pr": 1, "expected_head": "d" * 40, "expected_base": "c" * 40}] if outcome else [])
        assert report["results"][0]["outcome"] == (outcome or "retained")
        assert (status["descriptions"]["1"][0].split()[0] == "queue=done") == (outcome == "merged")
        assert (report["after"]["active"] is None) == (outcome != "retained")
    report = run(tmp_path, capsys, {"ok": True, "inspect": {"1": []}, "merge": {"1": {"ok": True}}}, listing, row)[1]
    assert report["results"][0]["reason"] == "CANDIDATE_ERROR:Unusable"  # an empty list is a damaged answer


def test_the_command_marks_and_does_not_wait(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("merge_guard.queue_land.REFRESHED_RUN_POLL_SECONDS", -1)  # a real wait fails
    old = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "ci_run_conclusion": "success",
           "review_state": "approved", "blocking_reason": "CI_BASE_STALE"}
    new = {**old, "head_sha": "d" * 40, "blocking_reason": None}
    answers = {"ok": True, "inspect": {"1": [old, {**new, "ci_reason": "CI_RUN_MISSING"}, new]}, "refresh": {"1": {"ok": True}}}
    report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, {"active": None, "parked": {}}, ["--marks-candidates"])[1]
    assert report["operations"][1] == {"operation": "mark_candidate", "pr": 1, "candidate": True}
    assert (report["results"], report["after"]["active"]["wait_since"]) == ([{"pr": 1, "outcome": "refreshed"}], 5)
    # A mark of the first read with no recorded answer is a new one, so the CI wait starts again.
    row = {"active": {"pr": 1, "head": "b" * 40, "base": "c" * 40, "run": [None, None], "wait_since": 1}, "parked": {}}
    answers = {"ok": True, "inspect": {"1": {**old, "blocking_reason": None, "merge_candidate": False}}}
    report = run(tmp_path, capsys, answers, {**LISTING, "head_refs": {}}, row, ["--marks-candidates"])[1]
    assert (report["results"][0]["reason"], report["after"]["active"]["wait_since"]) == ("PR_CANDIDATE_MARKED", 5)


@pytest.mark.parametrize(("extra", "elected"), [
    ((), 1), (("--batching", "coalesce"), None), (("--batching", "coalesce", "--recovery-label", "example/repair"), 2)])
def test_the_command_obeys_a_red_base(tmp_path, capsys, extra, elected):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "review_state": "approved"}
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {}, "labels": {"1": [], "2": ["example/repair"]},
               "queue_label_events": {"2": {"example/repair": {"actor": "owner", "added": True}}}}
    answers = {"ok": True, "inspect": {"1": read, "2": read}, "rerun_lost_main": {"ok": False, "code": "RERUN_NOT_LOST"}}
    report = run(tmp_path, capsys, answers, listing, {"active": None, "parked": {}}, extra)[1]
    assert [item["pr"] for item in report.get("elected", [])] == ([elected] if elected else [])
    assert list(report["operations"][-1]["descriptions"]) == ["1", "2"] and not report["stopped"]


def test_the_command_opens_a_batch_only_with_a_recorded_answer(tmp_path, capsys, monkeypatch):
    read = {"ok": True, "head_sha": "b" * 40, "base_sha": "c" * 40, "ci_state": "green", "review_state": "approved"}
    listing = {"ok": True, "pull_requests": [1, 2, 3], "head_refs": {}}
    answers = {"ok": True, "inspect": dict.fromkeys("123", read), "inspect_batch_candidate": {"2": {**read, "queue_hold": True}}}
    row = {"active": None, "parked": {}}
    report = run(tmp_path, capsys, answers, listing, row, ("--batching", "coalesce"))[1]
    assert report["batch_decision"] == {"reason": "REHEARSAL_WRITE_REFUSED", "ready": [1, 3], "left_out": {"held": [2]}, "scan_cut": None}
    # The merge is the one of the pull request that the election then takes.
    asked = {"operation": "batch_open", "pull_requests": [1, 3], "expected_base": "c" * 40}
    assert report["operations"][0] == asked and not report["after"].get("batch")
    assert [(item["operation"], item.get("pr")) for item in report["operations"][1:]] == [("merge", 1), ("queue_status", None)]
    assert "batch_decision" not in run(tmp_path, capsys, answers, listing, row)[1]
    # One answer for each call, in order.
    members = [{**BATCH["members"][0], "pr": pr, "head": str(pr) * 40} for pr in (1, 2)]
    made = {"ok": True, "pr": 9, "branch": BATCH["branch"], "base_sha": "c" * 40, "head_sha": "b" * 40, "tree_sha": "d" * 40, "members": members}
    answers |= {"inspect_batch_candidate": {}, "batch_open": [{"ok": False, "code": "PR_DRAFT", "member_pr": 3}, made]}
    report = run(tmp_path, capsys, answers, listing, row, ("--batching", "coalesce"))[1]
    assert [item.get("pull_requests") for item in report["operations"]] == [[1, 2, 3], [1, 2], None]
    assert (report["after"]["batch"]["pr"], report["after"]["active"], report["results"]) == (9, None, [])
    answers["batch_open"] = [{**made, "members": []}]
    assert run(tmp_path, capsys, answers, listing, row, ("--batching", "coalesce")) == (2, {"error": "queue_answers_unusable"})
    monkeypatch.setattr(qr.RecordedGate, "batch_abort", None)  # batching needs all three writes
    assert run(tmp_path, capsys, answers, listing, row, ("--batching", "drain"))[0] == 2
    assert run(tmp_path, capsys, answers, listing, row)[0] == 0


def test_the_published_order_is_the_one_from_before_the_step(tmp_path, capsys, monkeypatch):
    def use_up_a_slot(turn, row, facts, numbers, **_):
        row["agent_streak"] = 99  # a new order would now put the Renovate pull request first

    monkeypatch.setattr(qr, "STEPS", (qr.prepare_row, use_up_a_slot, qr.publish_row))
    listing = {"ok": True, "pull_requests": [1, 2], "head_refs": {"2": "renovate/x"}}
    report = run(tmp_path, capsys, {"ok": True}, listing, {"active": None, "parked": {}})[1]
    texts = report["operations"][0]["descriptions"]
    assert [texts[number][0].rsplit(" ", 1)[1] for number in ("1", "2")] == ["pos=1", "pos=2"]


def test_a_row_too_deep_to_copy_is_damaged_state(tmp_path, capsys):
    deep = "[" * 700 + "]" * 700
    state = ('{"version": 1, "cursor": 0, "repositories": {"example": '
             '{"active": null, "parked": {}, "ticket_streak": ' + deep + "}}}")
    assert run(tmp_path, capsys, {"ok": True}, state=state) == (2, {"error": "AUTOMERGE_STATE_INVALID"})


def test_a_state_that_grows_above_the_limit_is_refused(tmp_path, capsys):
    # The parks fill the file almost to the limit, and the run gives each one a ``since``.
    size = len(compact({"10000": {**PARK, "reason": "ci_failed"}})) - 1
    parks = {str(n): {**PARK, "reason": "ci_failed"} for n in range(10000, 10000 + (MAX_BYTES - 200) // size)}
    state = compact({"version": 1, "cursor": 0, "repositories": {"example": {"active": None, "parked": parks}}})
    assert len(state) < MAX_BYTES
    listing = {"ok": True, "pull_requests": [int(n) for n in parks]}
    assert run(tmp_path, capsys, {"ok": True}, listing, state=state) == (2, {"error": "AUTOMERGE_STATE_FULL"})


@pytest.mark.parametrize(("listing", "answers", "row", "error"), [
    ("{", {"ok": True}, ROW, "queue_listing_unusable"),
    (LISTING, "{", ROW, "queue_answers_unusable"),
    (LISTING, {"ok": False}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "inspect": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "queue_status": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "rerun_lost": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "refresh": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "merge": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "batch_abort": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "batch_merge": []}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True, "batch_open": {}}, ROW, "queue_answers_unusable"),
    (LISTING, {"ok": True}, {}, "AUTOMERGE_STATE_INVALID"),
], ids=["listing", "not-json", "not-ok", "wrong-type", "wrong-status-type", "wrong-rerun-type", "wrong-refresh-type", "wrong-merge-type", "wrong-abort-type", "wrong-batch-merge-type", "wrong-open-type", "state"])
def test_the_command_refuses_a_damaged_file(tmp_path, capsys, listing, answers, row, error):
    assert run(tmp_path, capsys, answers, listing, row) == (2, {"error": error})


@pytest.mark.parametrize("extra", [["--now", "nan"], ["--executor", ""], ["--batching", "on"], ["--from", "other"]])
def test_the_command_refuses_a_wrong_argument(tmp_path, capsys, extra):
    with pytest.raises(SystemExit):
        run(tmp_path, capsys, {"ok": True}, extra=extra)


def test_the_recorded_gate():
    gate = qr.RecordedGate({"consent_preserved": {"1": True}})
    assert gate.consent_preserved("example", 1, "a", "b", "c") is True
    assert gate.queue_status("example", {1: ("a", None)}, {}) == {
        "ok": True, "published": {"1": ["0" * 40, "a"]}}
    assert gate.operations[0]["operation"] == "queue_status"
    for call, code in ((lambda: gate.candidates("example"), "REHEARSAL_ANSWER_MISSING"),
                       (lambda: gate.merge("example", 1, "a", "b"), "REHEARSAL_WRITE_REFUSED"),
                       (lambda: gate.refresh("example", 1, "a", "b"), "REHEARSAL_WRITE_REFUSED")):
        with pytest.raises(OperationRefused, match=code):
            call()
