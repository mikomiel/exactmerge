"""The merge workflow runs once per gate publication, not once per prerequisite.

`checks` beside `merge-guard review` in the same `workflow_run` list evaluated
every head twice: the CI-triggered run always finished before the gate had
published, so it could not see a review that arrived after CI (issue #23). The
review workflow is itself triggered by CI and by the review relay, so the single
trigger keeps both paths and the "merge runs when the gate publishes" property
that `docs/trusted-relay.md` owns.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from merge_guard import engine

ROOT = Path(__file__).resolve().parents[1]

RELAY_PULL_REQUEST_TYPES = [
    "opened",
    "reopened",
    "synchronize",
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
    triggers = _triggers(_workflow(".github/workflows/merge-guard-merge.yml"))
    assert triggers["workflow_run"] == {
        "workflows": ["merge-guard review"],
        "types": ["completed"],
    }
    assert triggers["schedule"] == [{"cron": "17 * * * *"}]


def test_the_example_teaches_the_same_single_trigger():
    document = _load(_workflow("examples/merge.yml"))
    triggers = _triggers(_workflow("examples/merge.yml"))
    assert triggers["workflow_run"] == {
        "workflows": ["merge-guard review"],
        "types": ["completed"],
    }
    assert triggers["schedule"] == [{"cron": "17 * * * *"}]
    condition = document["jobs"]["merge"]["if"]
    assert condition == (
        "github.event_name != 'workflow_run'"
        " || github.event.workflow_run.event != 'schedule'"
    )
    assert "conclusion == 'success'" not in condition


def test_no_workflow_uses_pull_request_target():
    paths = sorted((ROOT / ".github" / "workflows").glob("*.y*ml")) + sorted(
        (ROOT / "examples").glob("*.y*ml")
    )
    assert paths
    for path in paths:
        assert "pull_request_target" not in _triggers(path), path


@pytest.mark.parametrize(
    "path",
    [".github/workflows/review-relay.yml", "examples/review-relay.yml"],
)
def test_review_relay_is_zero_permission_and_covers_all_transitions(path):
    document = _load(_workflow(path))
    assert document["name"] == "review relay"
    assert document["permissions"] == {}
    triggers = _triggers(_workflow(path))
    assert triggers == {
        "pull_request": {"branches": ["main"], "types": RELAY_PULL_REQUEST_TYPES},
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
    "path, ci_workflow, cron",
    [
        (".github/workflows/merge-guard-review.yml", "checks", "*/5 * * * *"),
        ("examples/review.yml", "CI", "7 * * * *"),
    ],
)
def test_review_workflow_uses_trusted_workflow_run_and_default_branch_checkout(
    path, ci_workflow, cron
):
    document = _load(_workflow(path))
    triggers = _triggers(_workflow(path))
    assert triggers["workflow_run"] == {
        "workflows": [ci_workflow, "review relay"],
        "types": ["completed"],
    }
    assert set(triggers) == {"workflow_run", "schedule"}
    assert triggers["schedule"] == [{"cron": cron}]
    assert document["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "statuses": "write",
    }
    job = document["jobs"]["gate"]
    assert set(document["jobs"]) == {"gate"}
    assert "if" not in job and "permissions" not in job
    checkout, guard = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }
    assert guard["uses"].startswith("mikomiel/merge-guard@")
    assert guard["with"] == {"mode": "review", "token": "${{ github.token }}"}
    assert "EVENT_HEAD" not in _workflow(path).read_text(encoding="utf-8")


def test_the_advance_example_runs_after_the_merge_workflow_with_the_app_token():
    text = _workflow("examples/advance.yml")
    document = _load(text)
    triggers = _triggers(text)
    assert triggers["workflow_run"] == {
        "workflows": [_load(_workflow("examples/merge.yml"))["name"]],
        "types": ["completed"],
    }
    assert set(triggers) == {"workflow_run", "schedule"}
    assert document["permissions"] == {"contents": "read"}
    job = document["jobs"]["advance"]
    assert set(document["jobs"]) == {"advance"} and "permissions" not in job
    # The key stays in an environment that only the base branch can use.
    assert job["environment"] == {"name": "merge-guard-advance", "deployment": False}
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
    """Only the gate step differs: the product runs its own tree, as its merge does."""
    own = _load(_workflow(".github/workflows/merge-guard-advance.yml"))
    example = _load(_workflow("examples/advance.yml"))
    assert own["jobs"]["advance"]["steps"][-1].pop("uses") == "./"
    assert example["jobs"]["advance"]["steps"][-1].pop("uses").startswith("mikomiel/merge-guard@")
    assert own == example


def test_the_engine_accepts_every_trigger_of_the_advance_example(monkeypatch):
    policy = tomllib.loads(_workflow("examples/merge-guard.toml").read_text(encoding="utf-8"))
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
    for event in _triggers(_workflow("examples/advance.yml")):
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
        assert engine.trusted_context_problem(settings, "advance") is None
