"""A missed required run is recoverable by an event; a dispatch only when it can
produce every required context (#14).

The gate can name the condition and refuse the merge, but the head still has no
run. A dispatch restores only the checks the dispatched workflow produces; this
repository's `dependency-review` runs only on `pull_request`, so close/reopen is
its recovery, and the dispatch stays the consumer recommendation under that
condition.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _triggers(path: Path) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    # PyYAML resolves the YAML 1.1 boolean spelling of ``on`` to True.
    value = document.get("on", document.get(True))
    assert isinstance(value, dict), f"{path} must declare a mapping of triggers"
    return value


def _troubleshooting() -> str:
    text = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
    return " ".join(text.split())


def test_the_checks_workflow_can_be_dispatched_for_a_branch():
    assert "workflow_dispatch" in _triggers(
        ROOT / ".github" / "workflows" / "checks.yml")


def test_the_documented_command_is_conditioned_on_every_required_check():
    assert "gh workflow run <ci-workflow>.yml --ref <pr-branch>" in _troubleshooting()


def test_the_docs_limit_a_dispatch_to_the_checks_it_produces():
    text = _troubleshooting()
    assert "restores only the required checks that the dispatched workflow produces" in text
    assert "dependency-review" in text
    assert "reopening or pushing" in text


@pytest.mark.parametrize(("job", "name", "version"), [
    ("checks", "checks", "3.14"), ("python", "python ${{ matrix.python }}", "${{ matrix.python }}")])
def test_the_full_suite_runs_on_each_supported_python(job, name, version):
    document = yaml.safe_load((ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8"))
    found = document["jobs"][job]
    # The required context is the name of the job, and a job without a name has its key.
    assert found.get("name", job) == name and "if" not in found
    (setup,) = [step for step in found["steps"] if step.get("uses", "").startswith("actions/setup-python@")]
    assert setup["with"] == {"python-version": version}
    assert found["steps"][-1]["run"].endswith("\npython -m pytest -q\n")
    if job == "python":
        assert found["strategy"] == {"fail-fast": False, "matrix": {"python": ["3.13", "3.15"]}}


@pytest.mark.parametrize("name", ["checks", "forgejo"])
def test_only_a_newer_commit_of_the_same_pull_request_cancels_a_run(name):
    path = ROOT / ".github" / "workflows" / f"{name}.yml"
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": True}
