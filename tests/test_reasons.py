"""docs/reasons.md has a row for every refusal code in the source, and for no other.

The source is read, not imported: every string that has the shape of a code counts,
so a new one fails here until it has a row or is listed as something else.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from merge_guard import reasons

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    *sorted((ROOT / "merge_guard").glob("*.py")),
    ROOT / "scripts" / "assurance.py",
    ROOT / "scripts" / "merge_guard_envelope.py",
    *sorted((ROOT / "actions").glob("*/*.py")),
]
#: Strings with the shape of a code that are no refusal.
NOT_A_CODE = {
    "approved_at_head", "checks_green", "doc_only", "eligible_dependency_update", "in_progress",
    "merge_guard_refused", "model_definition", "previous_filename", "pull_request_target",
    "store_true", "tests_and_review", "workflow_runs",
    # Fields of a GitHub answer that `doctor` reads, or a policy field it names.
    "allow_clean_refresh", "allow_deletions", "allow_force_pushes", "pull_request",
    # The second line of a refusal and the values of its fields: docs/cli.md has them.
    "error_class", "http_error", "merge_guard_detail", "merge_guard_next", "no_status", "not_computed", "too_large",
    # The state of a setting that `doctor` could not read.
    "not_checked",
    # The state of a pull request in `explain`.
    "not_found", "other_base",
    # The state of a check in `explain`.
    "not_passed",
    # The verdict words of a CI evidence record: docs/ci-evidence.md has them.
    "no_pr", "no_run",
    # Conclusions of a run or a job that are not refusal codes.
    "action_required", "startup_failure", "timed_out",
    # Fields and a park reason of the queue state: docs/queue-state.md has them.
    "author_review_reruns", "clear_candidates", "linger_since", "renovate_consent_stale",
    # Hold reasons of the queue order: docs/queue-order.md has them.
    "author_hold", "hold_labels_unknown", "renovate_labels_unknown", "renovate_major", "renovate_premerge",
    # Park reasons and a review verdict of the queue state: docs/queue-state.md has them.
    "already_in_base", "ci_failed", "claim_unavailable", "evidence_unavailable", "renovate_ci_failed",
    "ci_stalled", "human_changes_requested", "renovate_changes_requested",
    "ci_run_missing", "gate_blocked", "mergeability_unknown", "pull_ref_stale",
    "renovate_consent_missing", "review_execution_failed",
    # The text for CI evidence that the gate could not decide: docs/queue-evidence.md has it.
    "ci_evidence_unknown",
    # A log text of the queue: CI that the gate could not read.
    "ci_unavailable",
    # Operations of the gate: docs/executor-operations.md has them.
    "consent_preserved", "mark_candidate", "queue_status", "rerun_lost", "rerun_lost_main",
    "review_attempt",
    # Keys of its answer.
    "blocking_reason", "ci_reason", "ci_run_conclusion", "ci_state", "claim_error", "pr_state",
    "approval_basis", "reviewed_base_sha", "reviewed_head_sha", "recovery_action",
    "review_error", "review_error_detail", "head_sha", "rerun_jobs", "run_id",
    # A write, log events and abort reasons of a batch: docs/queue-batch.md has them.
    "batch_abort", "batch_aborted", "batch_ci_run", "batch_halted", "base_mismatch", "main_moved",
    "batch_open", "batch_opened", "batch_fallback", "conflicting_pr", "gate_refused", "head_pr_rejected", "member_pr", "serial_due",
    "insufficient_members", "batch_merge", "batch_merged", "member_branches_deleted", "members_closed", "members_skipped",
    "merge_refused", "serial_due_dropped",
    "batch_bisected", "batch_parked", "batch_rerun", "group_limit", "red_ci", "rerun_refused", "split_dropped", "suspect_red",
    "suspect_requeued",
    # The report of the batch scan, with the reasons that leave a pull request out: docs/queue-batch.md has them.
    "active_not_batchable", "base_unknown", "ci_not_green", "claim_invalid", "consent_missing", "consent_stale", "inspect_batch_candidate",
    "inspection_limit", "labels_unknown", "low_withheld", "main_red", "not_approved", "not_open", "not_read", "refresh_first",
    "solo_turn", "split_suspect_alone", "too_few_ready", "linger_waiting",
    "after_batch", "head_shas", "park_released", "refresh_ahead",
    "active_owed", "active_suspect", "active_unreadable", "batch_scan_cut", "batch_skipped", "candidate_marked",
    "full_run_active", "no_overtake", "scan_throttled", "waiting_ci", "waiting_review",
    # Actions and fallback reason of the pass decision log: docs/queue-rehearsal.md has them.
    "batch_active", "not_reached", "pr_active",
    # Default eligible reason for an open batch member: docs/queue-status.md has it.
    "batch_waiting",
    # Why a pull request gets no early review: docs/queue-review.md has them.
    "head_unknown", "needs_full_run", "not_in_order", "not_mergeable",
    # A field of the queue state: docs/queue-state.md has it.
    "pending_splits",
    # Trusted-context check labels in `merge_guard/engine.py`.
    "event_not_allowed", "not_github_actions", "ref_mismatch",
    "ref_not_protected", "repository_mismatch", "workflow_ref_mismatch",
}
#: A refusal is written with one of these; its code can be a single word.
REFUSALS = {"ApiError", "MergeLanded", "Refused", "RulesUnusable", "Unusable"}
CODE = re.compile(r"([a-z]+(?:_[a-z0-9]+)+)(?::.*)?", re.DOTALL)
WORD = re.compile(r"([a-z]+(?:_[a-z0-9]+)*)(?::.*)?", re.DOTALL)


def _name(node: ast.AST) -> str:
    return getattr(node, "attr", getattr(node, "id", ""))


def _keys(tree: ast.AST) -> set[int]:
    """The nodes that name a field, a key or a value to compare with: never a report."""
    found: set[int] = set()
    for node in ast.walk(tree):
        parts: list[ast.AST | None] = []
        if isinstance(node, ast.Dict):
            parts = node.keys
        elif isinstance(node, ast.Subscript):
            parts = [node.slice]
        elif isinstance(node, ast.Set):
            parts = node.elts
        elif isinstance(node, ast.Compare):
            parts = [node.left, *node.comparators]
        elif isinstance(node, ast.Call) and _name(node.func) in {"get", "pop"}:
            parts = node.args[:1]
        elif isinstance(node, ast.Call) and _name(node.func) == "_at":
            parts = node.args
        for part in parts:
            if part is not None:
                found.update(map(id, ast.walk(part)))
    return found


def _strings(tree: ast.AST):
    """Each string literal. An f-string gives its start, once for each forge if it needs one."""
    skip = _keys(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(map(id, node.values))
            first, *rest = node.values
            if isinstance(first, ast.Constant):
                yield first.value
            elif rest and isinstance(rest[0], ast.Constant) and rest[0].value.startswith("_"):
                yield from (forge + rest[0].value for forge in ("github", "forgejo"))
        elif isinstance(node, ast.Constant) and id(node) not in skip and isinstance(node.value, str):
            yield node.value


def _source_codes() -> set[str]:
    codes: set[str] = set()
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for text in _strings(tree):
            match = CODE.fullmatch(text.removeprefix("merge_guard_refused: "))
            if match:
                codes.add(match[1])
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _name(node.func) in REFUSALS and node.args:
                found = (WORD.fullmatch(text) for text in _strings(node.args[0]))
                codes.update(match[1] for match in found if match)
    # An action written in shell has no code after its prefix: the prefix is the code.
    for path in sorted((ROOT / "actions").glob("*/action.yml")):
        # A shell step can write the line itself, with a code after the colon.
        for line in re.findall(r"(release_[a-z]+_refused)(?:: ([a-z]+(?:_[a-z0-9]+)+):)?",
                               path.read_text(encoding="utf-8")):
            codes.add(line[1] or line[0])  # the prefix is the code only without one
    return codes - NOT_A_CODE


def _table_codes() -> set[str]:
    codes: set[str] = set()
    for line in (ROOT / "docs" / "reasons.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| `"):
            for token in re.findall(r"`([^`]+)`", line.split("|")[1]):
                match = WORD.fullmatch(token)
                if match:
                    codes.add(match[1])
    return codes


def test_github_api_failed_names_gh_auth_login() -> None:
    text = reasons.describe([{"code": "github_api_failed"}])[0]["next_action"]
    assert "`gh auth login`" in text
    assert "on Forgejo" in text


def test_every_refusal_code_has_a_row():
    assert sorted(_source_codes() - _table_codes()) == [], "add a row to docs/reasons.md"


def test_no_row_names_a_code_that_the_source_does_not_publish():
    assert sorted(_table_codes() - _source_codes()) == []
