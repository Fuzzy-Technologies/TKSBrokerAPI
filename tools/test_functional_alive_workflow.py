"""Check the daily functional job's trigger, execution boundary and permissions offline."""

import re
import sys
from pathlib import Path
from runpy import run_path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/sandbox-functional-alive.yml"


def _Workflow() -> dict:
    """Use GitHub's string keys even when a YAML 1.1 parser would coerce 'on'."""

    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_OnlyScheduleAndManualDispatchCanReachTheSandbox() -> None:
    """Keep the stable wheel as default and bound both primary runners independently."""

    workflow = _Workflow()
    triggers = workflow["on"]
    assert set(triggers) == {"schedule", "workflow_dispatch"}, "Unexpected workflow event can reach sandbox credentials"
    schedules = triggers["schedule"]
    assert len(schedules) == 1, "Expected one daily schedule"
    minute, hour, day, month, weekday = schedules[0]["cron"].split()
    assert minute.isdecimal() and hour.isdecimal() and (day, month, weekday) == ("*", "*", "*")
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["source"]["default"] == "stable" and set(inputs["source"]["options"]) == {"stable", "develop"}
    assert "develop_sha" in inputs
    assert len(workflow["jobs"]) == 1, "Execution and cleanup must share each matrix runner"
    job = next(iter(workflow["jobs"].values()))
    assert job["runs-on"] == "${{ matrix.os }}" and job["timeout-minutes"] == "15"
    strategy = job["strategy"]
    assert strategy["matrix"] == {"os": ["ubuntu-latest", "windows-latest"]}
    assert strategy["max-parallel"] == "1", "Only one platform may enter the sandbox at a time"
    assert strategy["fail-fast"] == "false", "One platform failure must not cancel the other platform"
    setup = [step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python@")]
    assert len(setup) == 1 and setup[0]["with"]["python-version"] == "3.14"


def test_ExactDevelopCheckoutStillRequiresTheReviewedRevision() -> None:
    """Select the reviewed SHA rather than a moving develop branch or a repository-wide token."""

    job = next(iter(_Workflow()["jobs"].values()))
    checkouts = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 2, "Expected separate checkouts for the driver and the optional candidate"
    assert checkouts[0]["with"]["ref"] == "${{ github.sha }}"
    assert checkouts[1]["if"] == "env.SOURCE == 'develop'"
    assert checkouts[1]["with"]["ref"] == "${{ env.DEVELOP_SHA }}"
    assert all(step["with"]["persist-credentials"] == "false" for step in checkouts)


def test_BrokerAndIssueCredentialsHaveDisjointStepScope() -> None:
    """Allow only the private runner to see the sandbox token and only the publisher to write issues."""

    workflow = _Workflow()
    job = next(iter(workflow["jobs"].values()))
    assert "secrets." not in repr(workflow.get("env", {})) + repr(job.get("env", {}))
    steps = job["steps"]
    broker_steps = [step for step in steps if "secrets.TKS_SANDBOX_TOKEN" in str(step.get("env", {}))]
    github_steps = [step for step in steps if "GH_TOKEN" in step.get("env", {})]
    publishers = [step for step in github_steps if re.search(r"\bpublish\b", step.get("run", ""))]
    assert len(broker_steps) == len(publishers) == 1 and broker_steps[0] not in github_steps
    assert job["env"]["SCRIPT"] == ".github/scripts/functional/daily.py"
    assert re.search(r"\$SCRIPT[\"']? run\b", broker_steps[0]["run"])
    assert re.search(r"\$SCRIPT[\"']? publish\b", publishers[0]["run"])
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "TKS_API_TOKEN" not in text
    assert text.count("secrets.TKS_SANDBOX_TOKEN") == 1
    assert all("secrets." not in repr(step) for step in steps if step not in broker_steps)
    assert workflow.get("permissions", {}) in ({}, {"contents": "read", "issues": "write"})
    assert job.get("permissions", workflow.get("permissions")) == {"contents": "read", "issues": "write"}

    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[^@]+@[a-f0-9]{40}", step["uses"]), "Action dependency must be pinned"


def test_PortableRunnerAndPublisherHaveSeparateLimitsAndArtifacts() -> None:
    """Verify portable phase limits and distinguish the two HTML artifact names."""

    workflow = _Workflow()
    job = next(iter(workflow["jobs"].values()))
    steps = job["steps"]
    private, = [step for step in steps if "TKS_SANDBOX_TOKEN" in step.get("env", {})]
    publisher, = [step for step in steps if re.search(r"\$SCRIPT[\"']? publish\b", step.get("run", ""))]
    upload, = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    shell = job.get("defaults", workflow.get("defaults", {})).get("run", {}).get("shell")
    assert shell == "bash" and all(step.get("shell", shell) == "bash" for step in steps)
    assert private["timeout-minutes"] == "10" and publisher["timeout-minutes"] == "1"
    assert "VENV_PYTHON" in private["run"], "Use the virtual environment path resolved for the current runner"
    unset = " ".join(re.findall(r"(?m)^\s*unset\s+([^\n]+)", private["run"])).split()
    assert {"GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY"} <= set(unset)

    for step in (private, publisher):
        assert "-I" in step["run"] and "-X utf8" in step["run"]
        assert not re.search(r"(?m)^\s*(?:exec\s+)?timeout\s", step["run"]), "GNU timeout is unavailable on Windows"

    assert "${{ runner.os }}" in upload["with"]["name"], "The platforms would upload to the same artifact name"
    assert upload["with"]["path"] == "${{ runner.temp }}/sandbox.html"
    assert upload["with"]["if-no-files-found"] == "error"


def test_SandboxRunsShareNonCancellingConcurrencyAcrossEntrypoints() -> None:
    """Serialize sandbox lifecycle jobs while a temporary account may need cleanup."""

    workflow = _Workflow()
    job = next(iter(workflow["jobs"].values()))
    concurrency = job.get("concurrency", workflow.get("concurrency"))
    assert concurrency == {"group": "sandbox-lifecycle", "cancel-in-progress": "false"}
    package = WORKFLOW.with_name("python-package-ci-cd.yml")
    release = yaml.load(package.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert release["jobs"]["sandbox-lifecycle"]["concurrency"]["group"] == concurrency["group"]


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_InstalledSuiteStagesFunctionalChecksOnlyOnPrimaryPlatforms(
    platform: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Keep the functional tests off macOS while preserving the general installed test suite."""

    root = WORKFLOW.parents[2]
    stage_tests = run_path(str(root / ".github/scripts/check_runtime.py"))["StageTests"]

    with monkeypatch.context() as native:
        native.setattr(sys, "platform", platform)
        stage_tests(tmp_path)

    staged = tmp_path / "tests"
    general = {path.name for path in (root / "tests").glob("test_*.py")}
    functional = {path.name for path in (root / "tests").glob("test_functional_alive_*.py")}
    actual = {path.name for path in staged.glob("test_*.py")}
    assert functional, "The installed offline suite lost all functional test sources"
    assert actual & functional == (set() if platform == "darwin" else functional)
    assert actual - functional == (general - functional - {"test_owner_overview.py"}) | {"test_installed_origin.py"}
