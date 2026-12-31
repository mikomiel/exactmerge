"""Pin the consumer contract that docs/cli.md documents."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml

from merge_guard import cli, policy

ROOT = Path(__file__).resolve().parents[1]


def test_action_inputs_are_pinned():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    assert set(action["inputs"]) == {"mode", "policy", "token"}
    assert action["inputs"]["mode"]["required"] is True
    assert action["inputs"]["policy"]["default"] == ".github/merge-guard.toml"
    # Outputs derived from the envelope: consumers may gate follow-ups on them.
    assert set(action["outputs"]) == {"merged", "update_requested"}
    assert action["outputs"]["merged"]["value"] == "${{ steps.envelope.outputs.merged }}"
    assert action["outputs"]["update_requested"]["value"] == "${{ steps.envelope.outputs.update_requested }}"
    step = next(
        item for item in action["runs"]["steps"] if "scripts/merge_guard.py" in item.get("run", "")
    )
    run = step["run"]
    assert "$GITHUB_ACTION_PATH/scripts/merge_guard.py" in run
    assert "--apply" in run
    # Inputs travel through the environment: an expression spliced into the shell source is code injection.
    assert step["env"]["MERGE_GUARD_MODE"] == "${{ inputs.mode }}"
    assert step["env"]["MERGE_GUARD_POLICY"] == "${{ inputs.policy }}"
    assert '"$MERGE_GUARD_MODE"' in run
    assert '--policy "$MERGE_GUARD_POLICY"' in run
    assert "${{" not in run


FROZEN_SCHEMA = {
    "repository": {"name", "base_branch", "forge", "merge_method"},
    "review": {
        "reviewer_id", "reviewer_login", "reviewer_type", "required_checks",
        "gate_context", "review_workflow", "merge_workflow", "carry_unchanged_diff",
        "require_reviewed_head", "request_sender_id", "require_app_approval",
        "allow_clean_refresh", "allow_clean_refresh_shared_ordinary",
        "human_approval_below",
    },
    "paths": {"ordinary", "dependency_update_exemption"},
    "advance": {"enabled", "workflow", "include_sensitive"},
}


def test_the_policy_schema_is_frozen():
    assert {section: set(fields) for section, fields in policy.KNOWN_FIELDS.items()} == FROZEN_SCHEMA
    assert policy.DEPRECATED_FIELDS == {"review.carry_unchanged_diff"}


def test_the_example_uses_exactly_the_frozen_schema():
    example = tomllib.loads(
        (ROOT / "examples" / "merge-guard.toml").read_text(encoding="utf-8"))
    # The optional sender changes the trigger, so the queue example omits it.
    assert "request_sender_id" not in example["review"]
    example["review"]["request_sender_id"] = 1
    # Absent is the only way to say off, so the example has it in a comment.
    assert "human_approval_below" not in example["review"]
    example["review"]["human_approval_below"] = "write"
    assert {section: set(fields) for section, fields in example.items()} == FROZEN_SCHEMA


def test_this_repository_policy_uses_only_known_fields():
    data = tomllib.loads(
        (ROOT / ".github" / "merge-guard.toml").read_text(encoding="utf-8"))
    assert policy.unknown_fields(data) == []


#: What 0.4.0, the oldest release that "Roll back" in docs/pin-bump.md names, accepts.
KNOWN_BY_0_4_0 = {
    "repository.name", "repository.base_branch", "repository.forge",
    "review.reviewer_id", "review.reviewer_login", "review.reviewer_type",
    "review.required_checks", "review.gate_context", "review.review_workflow",
    "review.merge_workflow", "review.carry_unchanged_diff", "review.require_reviewed_head",
    "paths.ordinary", "paths.dependency_update_exemption",
}


def test_the_roll_back_section_names_each_newer_key():
    text = (ROOT / "docs" / "pin-bump.md").read_text(encoding="utf-8")
    section = text.split("\n### Roll back\n")[1].split("\n## ")[0]
    known = {f"{name}.{key}" for name, keys in policy.KNOWN_FIELDS.items() for key in keys}
    # These leave with their whole section. A key that a later release adds needs its own name.
    advance = {"advance.enabled", "advance.workflow", "advance.include_sensitive"}
    assert "`[advance]`" in section
    newer = sorted(known - KNOWN_BY_0_4_0 - advance)
    assert [key for key in newer if f"`{key.split('.')[1]}`" not in section] == []


def test_exit_codes_and_modes_are_pinned():
    assert (cli.EXIT_OK, cli.EXIT_OPERATIONAL, cli.EXIT_UNUSABLE) == (0, 1, 2)
    assert cli.MODES == ("status", "review", "merge", "advance", "batch", "explain", "doctor")


def test_the_document_covers_every_mode_and_exit_code():
    text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    for mode in cli.MODES:
        assert f"`{mode}`" in text
    for code in (cli.EXIT_OK, cli.EXIT_OPERATIONAL, cli.EXIT_UNUSABLE):
        assert f"| {code} |" in text


#: Each code of the reviewed-head rule, and the channel that docs/cli.md and
#: docs/design/reviewed-head.md give it.
REVIEWED_HEAD_CODES = {
    "reviewed_head_missing": "`pending` reason",
    "reviewed_head_malformed": "`pending` reason",
    "reviewed_head_mismatch": "`pending` reason",
    "reviewed_head_edited": "`pending` reason",
    "review_edit_state_unusable": "operation failure, exit 1",
    "policy_require_reviewed_head_invalid": "unusable input, exit 2",
    "policy_reviewed_head_requires_carry_off": "unusable input, exit 2",
    "policy_reviewed_head_forge_unsupported": "unusable input, exit 2",
}


def test_every_reviewed_head_code_is_emitted_by_the_source():
    """The pinned list is real: a code that no module can emit would pass vacuously below."""
    source = "".join(path.read_text(encoding="utf-8")
                     for path in (ROOT / "merge_guard").glob("*.py"))
    for code in REVIEWED_HEAD_CODES:
        assert f'"{code}"' in source, code


def test_the_documents_cover_the_reviewed_head_field_and_each_of_its_codes():
    cli_text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    design = (ROOT / "docs" / "design" / "reviewed-head.md").read_text(encoding="utf-8")
    troubleshooting = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
    assert "`require_reviewed_head`" in cli_text
    for code, channel in REVIEWED_HEAD_CODES.items():
        assert f"| `{code}` | {channel} |" in cli_text, code
        assert f"| `{code}` | {channel} |" in design, code
        assert f"`{code}`" in troubleshooting, code
    exit_codes = {line.split("|")[1].strip(): line for line in cli_text.splitlines()
                  if line.startswith(("| 1 |", "| 2 |"))}
    assert "review_edit_state_unusable" in exit_codes["1"]
    assert "policy_reviewed_head_forge_unsupported" in exit_codes["2"]


CLEAN_REFRESH_CODES = {
    "approved_clean_refresh": "`success` reason",
    "policy_allow_clean_refresh_invalid": "unusable input, exit 2",
    "policy_clean_refresh_requires_reviewed_head": "unusable input, exit 2",
    "policy_clean_refresh_forge_unsupported": "unusable input, exit 2",
    "policy_allow_clean_refresh_shared_ordinary_invalid": "unusable input, exit 2",
    "policy_shared_ordinary_requires_clean_refresh": "unusable input, exit 2",
}


def test_every_clean_refresh_code_is_emitted_by_the_source():
    source = "".join(path.read_text(encoding="utf-8")
                     for path in (ROOT / "merge_guard").glob("*.py"))
    for code in CLEAN_REFRESH_CODES:
        assert f'"{code}"' in source, code


def test_the_documents_cover_the_clean_refresh_field_and_each_of_its_codes():
    cli_text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    reasons_text = (ROOT / "docs" / "reasons.md").read_text(encoding="utf-8")
    assert "`allow_clean_refresh`" in cli_text
    assert "`allow_clean_refresh_shared_ordinary`" in cli_text
    for code, channel in CLEAN_REFRESH_CODES.items():
        assert f"| `{code}` | {channel} |" in cli_text, code
        assert f"`{code}`" in reasons_text, code
    exit_codes = {line.split("|")[1].strip(): line for line in cli_text.splitlines()
                  if line.startswith("| 2 |")}
    assert "policy_clean_refresh_forge_unsupported" in exit_codes["2"]


OUTSIDE_CODES = {
    "outside_agent_approval_required": "`pending` reason",
    "outside_human_approval_required": "`pending` reason",
    "policy_human_approval_below_invalid": "unusable input, exit 2",
    "policy_human_approval_requires_reviewed_head": "unusable input, exit 2",
    "policy_human_approval_forge_unsupported": "unusable input, exit 2",
}


def test_the_document_covers_the_outside_author_field_and_each_of_its_codes():
    cli_text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    assert "| `human_approval_below` |" in cli_text
    for code, channel in OUTSIDE_CODES.items():
        assert f"| `{code}` | {channel} |" in cli_text, code


ADVANCE_POLICY_CODES = {
    "policy_advance_enabled_invalid": "unusable input, exit 2",
    "policy_advance_workflow_invalid": "unusable input, exit 2",
    "policy_advance_include_sensitive_invalid": "unusable input, exit 2",
    "policy_advance_requires_enabled": "unusable input, exit 2",
    "policy_advance_forge_unsupported": "unusable input, exit 2",
    "advance_write_refused": "operation failure, exit 1",
    "advance_update_refused": "operation failure, exit 1",
    "advance_update_unproven": "operation failure, exit 1",
    "advance_forge_unsupported": "operation failure, exit 1",
}


def test_every_advance_policy_code_is_emitted_by_the_source():
    source = "".join(path.read_text(encoding="utf-8")
                     for path in (ROOT / "merge_guard").glob("*.py"))
    for code in ADVANCE_POLICY_CODES:
        assert f'"{code}"' in source, code


def test_the_documents_cover_the_advance_policy_fields_and_each_of_its_codes():
    cli_text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    reasons_text = (ROOT / "docs" / "reasons.md").read_text(encoding="utf-8")
    for field in ("`[advance]`", "`enabled`", "`workflow`", "`include_sensitive`"):
        assert field in cli_text, field
    for code, channel in ADVANCE_POLICY_CODES.items():
        assert f"| `{code}` | {channel} |" in cli_text, code
        assert f"`{code}`" in reasons_text, code
    exit_codes = {line.split("|")[1].strip(): line for line in cli_text.splitlines()
                  if line.startswith("| 2 |")}
    assert "policy_advance_forge_unsupported" in exit_codes["2"]


ADVANCE_DECISION_CODES = (
    "advance_already_up_to_date",
    "advance_ordinary_ready",
    "advance_ordinary_in_flight",
    "advance_ordinary_first",
    "advance_sensitive_ready",
    "advance_one_per_run",
    "advance_update_requested",
)


def test_advance_decision_codes_match_source_and_documents():
    source = "".join(path.read_text(encoding="utf-8")
                     for path in (ROOT / "merge_guard").glob("*.py"))
    cli_text = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")
    reasons_text = (ROOT / "docs" / "reasons.md").read_text(encoding="utf-8")
    for code in ADVANCE_DECISION_CODES:
        assert f'"{code}"' in source, code
        assert f"| `{code}` | advance decision |" in cli_text, code
        assert f"`{code}`" in reasons_text, code


def test_advance_policy_validation():
    base = {
        "repository": {"name": "o/r", "base_branch": "main", "forge": "github"},
        "review": {"reviewer_id": 42, "reviewer_login": "reviewer[bot]",
                   "required_checks": ["checks"]},
        "paths": {"ordinary": ["README.md"]},
    }
    defaulted = policy.load_policy(base)
    assert (defaulted.advance_enabled, defaulted.advance_workflow,
            defaulted.advance_include_sensitive) == (False, "merge-guard-advance.yml", False)
    configured = policy.load_policy({**base, "advance": {
        "enabled": True, "workflow": "custom-advance.yaml", "include_sensitive": True}})
    assert (configured.advance_enabled, configured.advance_workflow,
            configured.advance_include_sensitive) == (True, "custom-advance.yaml", True)
    assert policy.require_forge(configured).forge == "github"
    with pytest.raises(policy.Unusable, match="policy_missing_field"):
        policy.load_policy({**base, "advance": "yes"})
    with pytest.raises(policy.Unusable, match="policy_unknown_field"):
        policy.load_policy({**base, "advance": {"extra": True}})
    for bad in ("yes", 1, None):
        with pytest.raises(policy.Unusable, match="policy_advance_enabled_invalid"):
            policy.load_policy({**base, "advance": {"enabled": bad}})
        with pytest.raises(policy.Unusable, match="policy_advance_include_sensitive_invalid"):
            policy.load_policy({**base, "advance": {"enabled": True, "include_sensitive": bad}})
    for bad_wf in ("", 123, "a/b.yml", r"a\b.yml", "a..yml", ".yml", ".hidden.yml",
                   "bad name.yml", "advance.txt", "advance.yml "):
        with pytest.raises(policy.Unusable, match="policy_advance_workflow_invalid"):
            policy.load_policy({**base, "advance": {"workflow": bad_wf}})
    with pytest.raises(policy.Unusable, match="policy_advance_requires_enabled"):
        policy.load_policy({**base, "advance": {"include_sensitive": True}})
    forgejo_rule = policy.load_policy({
        **base, "repository": {**base["repository"], "forge": "forgejo"},
        "advance": {"enabled": True}})
    with pytest.raises(policy.Unusable, match="policy_advance_forge_unsupported"):
        policy.require_forge(forgejo_rule)


def test_the_action_captures_the_envelope_and_reports_it_through_github_output():
    """The `merged` output exists only if the shell wiring between the steps survives.

    The engine's stdout is the envelope. One step tees it to a file and the next
    hands that file, plus GitHub's output file, to the helper. Both halves are
    shell source, so neither `tests/test_envelope.py` nor the release-config
    assertions can see a break in the connection between them.
    """
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    steps = {step.get("id"): step for step in action["runs"]["steps"] if step.get("id")}
    assert set(steps) == {"guard", "envelope"}
    guard, report = steps["guard"], steps["envelope"]
    envelope = "${{ runner.temp }}/merge-guard-envelope.json"
    assert guard["env"]["MERGE_GUARD_ENVELOPE"] == envelope
    assert report["if"] == "always() && steps.guard.outcome != 'skipped'"
    assert report["env"]["MERGE_GUARD_ENVELOPE"] == envelope
    assert "set -o pipefail" in guard["run"]
    assert '| tee "$MERGE_GUARD_ENVELOPE"' in guard["run"]
    assert '"$MERGE_GUARD_ENVELOPE"' in report["run"]
    assert '"$GITHUB_OUTPUT"' in report["run"]
    # Path and argument order: a swap here would still pass the substring checks.
    assert (
        'python3 "$GITHUB_ACTION_PATH/scripts/merge_guard_envelope.py" '
        '"$MERGE_GUARD_ENVELOPE" "$GITHUB_OUTPUT"'
    ) in report["run"]
    # Nothing templated reaches shell source.
    assert "${" + "{" not in guard["run"]
    assert "${" + "{" not in report["run"]


def test_the_action_writes_the_job_summary_and_the_step_cannot_change_the_result():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    [step] = [item for item in action["runs"]["steps"] if "GITHUB_STEP_SUMMARY" in item.get("run", "")]
    assert step is action["runs"]["steps"][-1]
    # Also after a failed run, but never with the file of an earlier use of the action.
    assert step["if"] == "always() && steps.guard.outcome != 'skipped'"
    assert step["continue-on-error"] is True
    assert step["env"] == {"MERGE_GUARD_ENVELOPE": "${{ runner.temp }}/merge-guard-envelope.json"}
    assert step["run"].strip() == (
        'python3 "$GITHUB_ACTION_PATH/scripts/merge_guard_envelope.py" '
        '--summary "$MERGE_GUARD_ENVELOPE" "$GITHUB_STEP_SUMMARY"')
