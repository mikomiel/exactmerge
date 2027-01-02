"""The merge workflow runs once per gate publication, not once per prerequisite.

`checks` beside `exactmerge review` in the same `workflow_run` list evaluated
every head twice: the CI-triggered run always finished before the gate had
published, so it could not see a review that arrived after CI (issue #23). The
review workflow is itself triggered by CI and by the review relay, so the single
trigger keeps both paths and the "merge runs when the gate publishes" property
that `docs/trusted-relay.md` owns.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from exactmerge import engine
from exactmerge import policy as mg

ROOT = Path(__file__).resolve().parents[1]

RELAY_PULL_REQUEST_TYPES = [
    "ready_for_review",
    "converted_to_draft",
    "closed",
    "edited",
]
RELAY_REVIEW_TYPES = ["submitted", "edited", "dismissed"]


def _load(path: Path) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _triggers(path: Path) -> dict:
    document = _load(path)
    # PyYAML resolves the YAML 1.1 boolean spelling of ``on`` to True.
    value = document.get("on", document.get(True))
    assert isinstance(value, dict), f"{path} must declare a mapping of triggers"
    return value


def _workflow(name: str) -> Path:
    return ROOT / name


def test_the_merge_workflow_has_one_prerequisite_trigger():
    document = _load(_workflow(".github/workflows/exactmerge.yml"))
    triggers = _triggers(_workflow(".github/workflows/exactmerge.yml"))
    assert triggers == {
        "workflow_run": {
            "workflows": ["checks", "review relay"],
            "types": ["completed"],
        },
        "schedule": [{"cron": "7 * * * *"}],
    }
    assert document["permissions"] == {}
    assert document["jobs"]["merge"]["needs"] == "gate"
    assert document["jobs"]["merge"]["if"] == (
        "!cancelled() && (needs.gate.result == 'success' || needs.gate.result == 'failure')"
    )
    assert document["jobs"]["advance"]["needs"] == "merge"
    assert document["jobs"]["advance"]["if"] == (
        "!cancelled() && (needs.merge.result == 'success' || needs.merge.result == 'failure')"
    )


def _uncomment_job(text: str, job_name: str) -> dict:
    head, marker, block = text.partition(f"  # {job_name}:\n")
    assert marker, f"the example no longer shows the {job_name} job"
    section, _, _ = block.partition("\n\n")
    document = yaml.safe_load(head + re.sub(r"(?m)^  # ", "  ", marker + section))
    assert isinstance(document, dict)
    return document


def test_the_example_teaches_the_same_single_trigger():
    document = _load(_workflow("examples/exactmerge.yml"))
    triggers = _triggers(_workflow("examples/exactmerge.yml"))
    assert triggers == {
        "workflow_run": {
            "workflows": ["CI", "review relay"],
            "types": ["completed"],
        },
        "schedule": [{"cron": "7 * * * *"}],
    }
    assert document["permissions"] == {}
    assert document["jobs"]["merge"]["needs"] == "gate"
    assert document["jobs"]["merge"]["if"] == (
        "!cancelled() && (needs.gate.result == 'success' || needs.gate.result == 'failure')"
    )


def test_no_workflow_uses_pull_request_target():
    paths = sorted((ROOT / ".github" / "workflows").glob("*.y*ml")) + sorted(
        (ROOT / "examples").glob("*.y*ml")
    )
    assert paths
    for path in paths:
        assert "pull_request_target" not in _triggers(path), path


@pytest.mark.parametrize(
    "path, types",
    [
        (".github/workflows/review-relay.yml", ["ready_for_review", "converted_to_draft", "closed", "edited"]),
        ("examples/review-relay.yml", RELAY_PULL_REQUEST_TYPES),
    ],
)
def test_review_relay_is_zero_permission_and_covers_all_transitions(path, types):
    document = _load(_workflow(path))
    assert document["name"] == "review relay"
    assert document["permissions"] == {}
    triggers = _triggers(_workflow(path))
    assert triggers == {
        "pull_request": {"branches": ["main"], "types": types},
        "pull_request_review": {"types": RELAY_REVIEW_TYPES},
    }
    assert document["jobs"] == {"relay": {
        "if": "github.event_name != 'pull_request' || github.event.action != 'edited'"
              " || github.event.changes.base",
        "runs-on": "ubuntu-24.04",
        "timeout-minutes": 5,
        "steps": [{"run": 'echo "Pull request or review event received"'}],
    }}
    assert "env" not in document and "defaults" not in document


@pytest.mark.parametrize(
    "path, ci_workflow, cron, expected_jobs",
    [
        (".github/workflows/exactmerge.yml", "checks", "7 * * * *",
         {"gate", "merge", "release", "advance"}),
        ("examples/exactmerge.yml", "CI", "7 * * * *", {"gate", "merge"}),
    ],
)
def test_review_workflow_uses_trusted_workflow_run_and_default_branch_checkout(
    path, ci_workflow, cron, expected_jobs
):
    document = _load(_workflow(path))
    triggers = _triggers(_workflow(path))
    assert triggers["workflow_run"] == {
        "workflows": [ci_workflow, "review relay"],
        "types": ["completed"],
    }
    assert set(triggers) == {"workflow_run", "schedule"}
    assert triggers["schedule"] == [{"cron": cron}]
    expected_perms = {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "statuses": "write",
    }
    job = document["jobs"]["gate"]
    assert document["permissions"] == {}
    assert job["permissions"] == expected_perms
    assert set(document["jobs"]) == expected_jobs
    assert "if" not in job
    checkout, guard = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }
    inputs = {"mode": "review", "token": "${{ github.token }}"}
    assert guard["uses"].startswith("mikomiel/exactmerge@")
    assert guard["with"] == inputs
    assert "EVENT_HEAD" not in _workflow(path).read_text(encoding="utf-8")


def test_the_advance_example_runs_after_the_merge_job_with_the_app_token():
    text = _workflow("examples/exactmerge.yml").read_text(encoding="utf-8")
    document = _uncomment_job(text, "advance")
    triggers = _triggers(_workflow("examples/exactmerge.yml"))
    assert triggers["workflow_run"] == {
        "workflows": ["CI", "review relay"],
        "types": ["completed"],
    }
    assert set(triggers) == {"workflow_run", "schedule"}
    assert document["permissions"] == {}
    job = document["jobs"]["advance"]
    assert set(document["jobs"]) == {"gate", "merge", "advance"}
    assert job["needs"] == "merge"
    assert job["if"] == (
        "!cancelled() && (needs.merge.result == 'success' || needs.merge.result == 'failure')"
    )
    assert job["permissions"] == {"contents": "read"}
    # The key stays in an environment that only the base branch can use.
    assert job["environment"] == {"name": "exactmerge-advance", "deployment": False}
    checkout, token, guard = job["steps"]
    assert checkout["with"]["persist-credentials"] is False
    assert {key: value for key, value in token["with"].items() if key.startswith("permission-")} == {
        "permission-contents": "write",
        "permission-pull-requests": "write",
        "permission-actions": "read",
        "permission-checks": "read",
        "permission-issues": "read",
        "permission-statuses": "read",
    }
    assert token["id"] == "app-token"
    assert guard["with"] == {
        "mode": "advance", "token": "${{ steps.app-token.outputs.token }}"}


def test_the_product_runs_the_advance_example_from_its_default_branch():
    """Only the gate step differs from the uncommented example."""
    own = _load(_workflow(".github/workflows/exactmerge.yml"))["jobs"]["advance"]
    example_doc = _uncomment_job(
        _workflow("examples/exactmerge.yml").read_text(encoding="utf-8"), "advance"
    )
    example = example_doc["jobs"]["advance"]
    assert own["steps"][-1].pop("uses") == "./"
    assert example["steps"][-1].pop("uses").startswith("mikomiel/exactmerge@")
    assert own == example


def test_the_engine_accepts_every_trigger_of_the_advance_example(monkeypatch):
    policy = tomllib.loads(_workflow("examples/exactmerge.toml").read_text(encoding="utf-8"))
    name, branch = policy["repository"]["name"], policy["repository"]["base_branch"]
    workflow = policy["advance"]["workflow"]
    settings = SimpleNamespace(repository=name, base_branch=branch, advance_workflow=workflow)
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": name,
        "GITHUB_REF": f"refs/heads/{branch}",
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{name}/.github/workflows/{workflow}@refs/heads/{branch}",
    }.items():
        monkeypatch.setenv(key, value)
    for event in _triggers(_workflow("examples/exactmerge.yml")):
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
        assert engine.trusted_context_problem(settings, "advance") is None


@pytest.mark.parametrize(
    "directory, expected",
    [
        (".github/workflows", set()),
        ("examples", set()),
    ],
)
def test_every_watched_gate_name_is_the_name_of_a_workflow(directory, expected):
    """A watched name that no workflow has stops the gate and raises no error."""
    paths = sorted((ROOT / directory).glob("*.yml"))
    documents = [_load(path) for path in paths]
    names = {document.get("name") for document in documents}
    watched = {
        name
        for path in paths
        for name in _triggers(path).get("workflow_run", {}).get("workflows", [])
        if name.startswith("exactmerge")
    }
    assert watched == expected
    assert watched <= names


def test_the_live_policy_names_existing_workflows_and_keeps_the_core_human_only():
    text = (ROOT / ".github/exactmerge.toml").read_text(encoding="utf-8")
    policy = mg.load_policy(tomllib.loads(text))
    workflows = {policy.review_workflow, policy.merge_workflow, policy.advance_workflow}
    assert workflows == {"exactmerge.yml"}
    assert _load(ROOT / ".github/workflows/exactmerge.yml")["name"] == "exactmerge"
    core = [
        ".github/exactmerge.toml",
        "exactmerge/__init__.py",
        "exactmerge/dispatch.py",
        "exactmerge/git_proof.py",
        "exactmerge/policy.py",
        "scripts/exactmerge.py",
        "scripts/exactmerge_envelope.py",
        *(f".github/workflows/{file}" for file in workflows),
    ]
    for path in core:
        assert (ROOT / path).is_file(), path
        assert not mg.ordinary(path, policy), path
