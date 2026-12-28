"""Check the daily functional job's trigger, execution boundary and permissions offline."""

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/sandbox-functional-alive.yml"


def _Workflow() -> dict:
    """Use GitHub's string keys even when a YAML 1.1 parser would coerce 'on'."""

    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_OnlyScheduleAndManualDispatchCanReachTheSandbox() -> None:
    """Keep the stable installed wheel as default and enforce one bounded Linux runner."""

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
    assert len(workflow["jobs"]) == 1, "Execution and cleanup must share one Linux runner"
    job = next(iter(workflow["jobs"].values()))
    assert job["runs-on"].startswith("ubuntu-") and job["timeout-minutes"] == "15"
    setup = [step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python@")]
    assert len(setup) == 1 and setup[0]["with"]["python-version"] == "3.14"
    assert "matrix" not in job.get("strategy", {})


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
    assert "TKS_API_TOKEN" not in WORKFLOW.read_text(encoding="utf-8")
    assert workflow.get("permissions", {}) in ({}, {"contents": "read", "issues": "write"})
    assert job.get("permissions", workflow.get("permissions")) == {"contents": "read", "issues": "write"}

    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[^@]+@[a-f0-9]{40}", step["uses"]), "Action dependency must be pinned"


def test_SandboxRunsShareNonCancellingConcurrencyAcrossEntrypoints() -> None:
    """Serialize sandbox lifecycle jobs while a temporary account may need cleanup."""

    workflow = _Workflow()
    job = next(iter(workflow["jobs"].values()))
    concurrency = job.get("concurrency", workflow.get("concurrency"))
    assert concurrency == {"group": "sandbox-lifecycle", "cancel-in-progress": "false"}
    package = WORKFLOW.with_name("python-package-ci-cd.yml")
    release = yaml.load(package.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert release["jobs"]["sandbox-lifecycle"]["concurrency"]["group"] == concurrency["group"]
