"""Check release and heartbeat conditions and rehearse isolated approval steps offline."""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from fnmatch import fnmatchcase
from hashlib import sha256
from itertools import product
from pathlib import Path

import pytest
import yaml

WORKFLOW_DIR = Path(__file__).resolve().parents[1] / ".github" / "workflows"
SHA = "a" * 40
LINUX_RUNNER = pytest.mark.skipif(
    sys.platform != "linux", reason="The Ubuntu release scripts require Bash, jq and POSIX symlinks",
)
MASTER = "refs/heads/master"
DEVELOP = "refs/heads/develop"
WRITE = re.compile(r"twine upload|docker (?:image )?push|development_image\.sh (?:stable-)?publish")


# BaseLoader preserves the Actions 'on' key and unquoted expressions as strings.
WORKFLOWS = {
    path.name: yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    for path in WORKFLOW_DIR.iterdir() if path.suffix in (".yaml", ".yml")
}
PACKAGE = WORKFLOWS["python-package-ci-cd.yml"]
RECOVERY = WORKFLOWS["recover-docker-2.0.380.yml"]
QUALITY = WORKFLOWS["quality.yml"]
MATRIX = WORKFLOWS["rest-compatibility.yml"]
JOBS = PACKAGE["jobs"]
INPUTS = PACKAGE["on"]["workflow_dispatch"]["inputs"]
LIFECYCLE_SHA = "inputs.sandbox_lifecycle_sha"
SESSION = {
    "github.event_name": "workflow_dispatch", "github.repository": "Fuzzy-Technologies/TKSBrokerAPI",
    "github.run_attempt": "1", "github.actor_id": "7660870", "github.sha": SHA, "github.ref_protected": True,
    "github.event.pull_request.draft": False,
    **{f"inputs.{key}": False if item["type"] == "boolean" else "" for key, item in INPUTS.items()},
}


def _Evaluate(expression: str, values: dict) -> str | bool:
    """Interpret the limited Actions expressions used in guards and job names."""

    source = expression.removeprefix("${{").removesuffix("}}").replace("&&", " and ").replace("||", " or ")
    source = re.sub(r"!(?!=)", "not ", source).strip()
    source = source.replace("needs.build-distributions.", "needs.build_distributions.")

    def Read(node):
        """Reject unknown context fields and unsupported syntax in either branch."""

        match node:
            case ast.Attribute():
                return values[ast.unparse(node)]

            case ast.Constant(value=str(text)):
                return text

            case ast.BoolOp(op=ast.And(), values=terms):
                evaluated = [Read(term) for term in terms]
                return next((term for term in evaluated if not term), evaluated[-1])

            case ast.BoolOp(op=ast.Or(), values=terms):
                evaluated = [Read(term) for term in terms]
                return next((term for term in evaluated if term), evaluated[-1])

            case ast.UnaryOp(op=ast.Not(), operand=term):
                return not Read(term)

            case ast.Compare(left=left, ops=[ast.Eq() | ast.NotEq()], comparators=[right]):
                equal = Read(left).casefold() == Read(right).casefold()

                return equal if isinstance(node.ops[0], ast.Eq) else not equal

            case ast.Call(func=ast.Name(id="always"), args=[], keywords=[]):
                return True

            case ast.Call(func=ast.Name(id="format"), args=[template, *args], keywords=[]):
                return Read(template).format(*(Read(arg) for arg in args))

            case _:
                raise AssertionError(f"Unsupported release condition: {expression}")

    return Read(ast.parse(f"({source})", mode="eval").body)


def _Enabled(expression: str, values: dict) -> bool:
    """Read an Actions condition as a boolean."""

    return bool(_Evaluate(expression, values))


@pytest.mark.parametrize(("job", "mode", "ref"), [
    ("publish", "release", MASTER), ("publish-development", "development", DEVELOP),
])
def test_PublicationRequiresExclusiveDispatch(job, mode, ref):
    """Check each job's real predicate with otherwise eligible requests, changing one field at a time."""

    condition = JOBS[job]["if"]
    requested = f"inputs.publish_{mode}"
    revision = f"inputs.{mode}_sha"
    valid = {**SESSION, "github.ref": ref, requested: True, revision: SHA}
    assert _Enabled(condition, valid), f"The authorized {mode} job cannot start"
    assert _Enabled(JOBS["build-package"]["with"][f"{mode}_candidate"], valid), f"Missing {mode} candidate"
    blocked = {
        "github.event_name": ["push", "pull_request", "schedule", "workflow_call"],
        "github.ref": [DEVELOP if ref == MASTER else MASTER, "refs/heads/release-2.0", "refs/tags/v2.0"],
        "github.repository": ["fork/TKSBrokerAPI"], "github.run_attempt": ["2"],
        requested: [False], revision: ["", SHA[:7], "b" * 40],
        "inputs.sandbox_accounts": [True], "inputs.sandbox_trade": [True], LIFECYCLE_SHA: [SHA, SHA[:7]],
    }

    if ref == MASTER:
        blocked["github.ref_protected"] = [False]

    else:
        blocked.update({"github.actor_id": ["1"], "inputs.publish_release": [True], "inputs.release_sha": [SHA]})

    for field, variants in blocked.items():
        for variant in variants:
            assert not _Enabled(condition, {**valid, field: variant}), f"{job} accepted {field}={variant}"


def test_ApprovalAndDevelopmentPreflight():
    """Keep the current-head checks active, including when both dispatch modes are requested."""

    approval = JOBS["publish"]["steps"][0]
    assert "if" not in approval and all(
        marker in approval["run"] for marker in ("/approvals", '"approved"', '"User"', "production-release", "git/ref/heads/master")
    ), "Stable approval or current-head verification was bypassed"

    def Gate(job):
        """Find the exact script exercised by test_development_release.py."""

        step, = [step for step in JOBS[job]["steps"] if step.get("run") == "bash .github/scripts/development_gate.sh"]

        return step

    before = Gate("prepare-package")
    final = Gate("publish-development")
    assert before["env"] == final["env"] and "if" not in final, "Development recheck lost the original request"

    for key, value in (("inputs.publish_development", True), ("inputs.development_sha", SHA)):
        mixed = {**SESSION, "github.ref": MASTER, "inputs.publish_release": True, "inputs.release_sha": SHA, key: value}
        assert _Enabled(before["if"], mixed), "A mixed release dispatch escaped validation"
        assert _Enabled(before["env"]["OTHER_MODE"], mixed), "The development gate cannot see a competing release"


def test_ValidationAndArtifactHandoff():
    """Require checked artifact IDs and receipt verification before registry writes."""

    assert JOBS["build-package"]["uses"] == "./.github/workflows/rest-compatibility.yml", "The release bypassed the matrix"
    assert JOBS["build-package"]["needs"] == "prepare-package", "Release selection must precede the build"
    assert set(MATRIX["jobs"]["test-container"]["needs"]) == {"build-distributions", "test-installed-client"}
    assert JOBS["publish"]["needs"] == "build-package", "A stable release can skip artifact checks"
    assert set(JOBS["publish-development"]["needs"]) == {"build-package", "development-quality"}, "Missing development gate"
    assert JOBS["development-quality"]["uses"] == "./.github/workflows/quality.yml", "Missing quality validation"
    assert all(item.get("default", "") in ("", "false") for item in INPUTS.values()), "Unsafe dispatch default"

    for job, environment in (("publish", "production-release"), ("publish-development", "development-release")):
        steps = JOBS[job]["steps"]
        assert JOBS[job]["environment"] == environment, f"Wrong approval environment for {job}"
        artifacts = {
            step["with"]["artifact-ids"] for step in steps if step.get("uses", "").startswith("actions/download-artifact@")
        }
        assert artifacts == {"${{ needs.build-package.outputs.package }}", "${{ needs.build-package.outputs.image }}"}, (
            f"{job} does not consume both artifacts from this run"
        )
        scripts = [step.get("run", "") for step in steps]
        checks = [index for index, code in enumerate(scripts) if "release_receipt.py verify" in code]
        assert len(checks) == (2 if job == "publish" else 1), "Missing artifact receipt check"
        for index in checks:
            assert steps[index]["env"]["EXPECTED_RECEIPT"] == "${{ needs.build-package.outputs.receipt }}", "Receipt not bound"
        writes = [i for i, code in enumerate(scripts) if WRITE.search(code)]
        assert writes and checks[0] < min(writes) and "if" not in steps[checks[0]], f"{job} can skip receipt verification"

        if job == "publish-development":
            assert scripts.index("bash .github/scripts/development_gate.sh") < min(writes), "Late develop recheck"


def test_StableRegistryOrder():
    """Require both preflights before upload and verify the approved pair before any Docker write."""

    steps = JOBS["publish"]["steps"]
    scripts = [step.get("run", "") for step in steps]
    preflight, = [i for i, step in enumerate(steps) if step.get("id") == "stable_preflight"]
    upload, promote = [i for i, code in enumerate(scripts) if WRITE.search(code)]
    verify, = [i for i, code in enumerate(scripts) if "check_development_pypi.py stable-verify" in code]
    assert preflight < upload < verify < promote
    assert "check_development_pypi.py stable-preflight" in scripts[preflight]
    assert "development_image.sh stable-preflight" in scripts[preflight]
    assert "twine upload" in scripts[upload]
    assert scripts[verify].index("release_receipt.py verify") < scripts[verify].index("check_development_pypi.py")
    assert scripts[promote] == "bash .github/scripts/development_image.sh stable-publish"
    assert steps[promote]["env"]["ORIGINAL_LATEST"] == "${{ steps.stable_preflight.outputs.latest }}"
    for i in (preflight, verify, promote):
        assert steps[i]["env"]["RELEASE_VERSION"] == "${{ needs.build-package.outputs.version }}"
    for i in (preflight, upload, verify, promote):
        assert "if" not in steps[i] and "continue-on-error" not in steps[i]


def _Triggered(event: str, branch: str, action: str) -> set[str]:
    """Resolve the event and branch filters used by the hosted workflows under test."""

    active = set()

    for name, workflow in WORKFLOWS.items():
        if event not in workflow["on"]:
            continue

        trigger = workflow["on"][event] or {}
        assert set(trigger) <= {"branches", "types"}, "Unexpected workflow filter"
        if action in trigger.get("types", [action]) and any(
            fnmatchcase(branch, pattern) for pattern in trigger.get("branches", ["*"])
        ):
            active.add(name)

    return active


@pytest.mark.parametrize(("branch", "workflows"), [
    ("develop", {"quality.yml", "rest-compatibility.yml"}),
    ("master", {"quality.yml", "python-package-ci-cd.yml"}),
    ("release-2.0", {"quality.yml", "python-package-ci-cd.yml"}),
    ("integration/2.0", set()),
    ("feature/another", set()),
])
def test_FinalPullRequestEvents(branch: str, workflows: set[str]) -> None:
    """Keep the existing target coverage and ignore intermediate revisions and metadata edits."""

    for action in ("opened", "reopened", "ready_for_review"):
        assert _Triggered("pull_request", branch, action) == workflows

    for action in ("synchronize", "edited", "converted_to_draft", "closed"):
        assert not _Triggered("pull_request", branch, action)


@pytest.mark.parametrize(("branch", "workflows"), [
    ("develop", set()), ("dev/task", set()), ("feature/task", set()), ("integration/2.0", set()),
    ("master", set()), ("release-2.0", set()),
])
def test_PushValidationTargets(branch: str, workflows: set[str]) -> None:
    """Prevent a second package build after the reviewed candidate lands."""

    assert _Triggered("push", branch, "") == workflows


@pytest.mark.parametrize(("jobs", "job_id", "ready_name", "draft_name"), [
    (QUALITY["jobs"], "run-quality", "quality", "quality (draft)"),
    (MATRIX["jobs"], "build-distributions", "distributions", "distributions (draft)"),
    (MATRIX["jobs"], "test-installed-client", "installed-client (ubuntu-latest, 3.14)", "installed-client (draft)"),
    (MATRIX["jobs"], "test-container", "container", "container (draft)"),
    (JOBS, "prepare-package", "pre_build", "pre_build (draft)"),
    (JOBS, "build-package", "building", "building (draft)"),
])
def test_DraftNeverReportsARequiredName(jobs: dict, job_id: str, ready_name: str, draft_name: str) -> None:
    """Keep the ready names for the same SHA while blocking all runner work on the draft."""

    manual = {**SESSION, "github.ref": DEVELOP, "matrix.os": "ubuntu-latest", "matrix.python": "3.14"}
    ready = {**manual, "github.event_name": "pull_request"}
    draft = {**ready, "github.event.pull_request.draft": True}
    job = jobs[job_id]
    assert _Enabled(job["if"], ready) and _Enabled(job["if"], manual)
    assert not _Enabled(job["if"], draft)
    assert _Evaluate(job["name"], ready) == _Evaluate(job["name"], manual) == ready_name
    assert _Evaluate(job["name"], draft) == draft_name
    assert ready_name not in (draft_name, job_id, job["name"])


def test_PullRequestChecksUseTheSameCandidate() -> None:
    """Use the event merge SHA, preserving the checked same-repository integration head."""

    head = "b" * 40
    pr = {
        **SESSION, "github.event_name": "pull_request", "github.base_ref": "develop",
        "github.head_ref": "integration/2.0", "github.event.pull_request.head.sha": head,
        "github.event.pull_request.head.repo.full_name": SESSION["github.repository"],
    }
    for spec in (QUALITY["jobs"]["run-quality"], MATRIX["jobs"]["build-distributions"]):
        ref = spec["steps"][0]["with"]["ref"]
        assert _Evaluate(ref, pr) == head
        assert _Evaluate(ref, {**pr, "github.head_ref": "feature/task"}) == SHA
        assert _Evaluate(ref, {**pr, "github.base_ref": "master"}) == SHA
        assert _Evaluate(ref, {**pr, "github.event.pull_request.head.repo.full_name": "fork/TKSBrokerAPI"}) == SHA

    for job in ("test-installed-client", "test-container"):
        checkout, = [step for step in MATRIX["jobs"][job]["steps"] if step.get("uses", "").startswith("actions/checkout@")]
        assert checkout["with"]["ref"] == "${{ needs.build-distributions.outputs.commit }}"


@LINUX_RUNNER
@pytest.mark.parametrize(("build", "matrix", "code"), [
    ("success", "success", 0), ("failure", "skipped", 1), ("success", "failure", 1),
    ("success", "cancelled", 1), ("success", "skipped", 1),
])
def test_ContainerRequiresSuccessfulInputs(build: str, matrix: str, code: int) -> None:
    """Guard the required container check even when upstream jobs did not finish."""

    container = MATRIX["jobs"]["test-container"]
    assert container["if"].startswith("always() && ")
    gate = container["steps"][0]
    assert gate["env"] == {
        "DISTRIBUTIONS": "${{ needs.build-distributions.result }}",
        "INSTALLED_CLIENT": "${{ needs.test-installed-client.result }}",
    }
    assert "if" not in gate and "continue-on-error" not in gate
    env = {**os.environ, "DISTRIBUTIONS": build, "INSTALLED_CLIENT": matrix}
    assert subprocess.run(["bash", "-c", gate["run"]], env=env, capture_output=True, check=False).returncode == code


def test_ManualFullValidationAndPullRequestIsolation() -> None:
    """Allow a full manual run and keep PRs away from publish and sandbox jobs."""

    context = {**SESSION, "github.ref": DEVELOP}
    for job in ("build-package", "development-quality"):
        assert _Enabled(JOBS[job]["if"], context)

    # Even synthetic true inputs cannot activate credential-bearing jobs on a PR event.
    for job in ("publish", "publish-development", "sandbox-candidate", "sandbox-accounts", "sandbox-lifecycle"):
        assert not _Enabled(JOBS[job]["if"], context)
        pull_request = {
            **context, "github.event_name": "pull_request",
            "inputs.publish_release": True, "inputs.publish_development": True,
            "inputs.sandbox_accounts": True, "inputs.sandbox_trade": True,
            LIFECYCLE_SHA: SHA,
        }
        assert not _Enabled(JOBS[job]["if"], pull_request)

    for workflow in (QUALITY, MATRIX):
        assert workflow["permissions"] == {"contents": "read"}
        assert "secrets." not in str(workflow) and "pull_request_target" not in workflow["on"]


def test_RegistryWritesStayInApprovedJobs():
    """Catch publication commands moved into ordinary validation or heartbeat steps."""

    for name, workflow in WORKFLOWS.items():
        for job, spec in workflow.get("jobs", {}).items():
            writes = [step["run"] for step in spec.get("steps", []) if WRITE.search(step.get("run", ""))]
            if workflow is RECOVERY and job == "recover":
                assert writes == ["bash .github/scripts/development_image.sh stable-publish"]

            elif writes:
                assert workflow is PACKAGE and job in ("publish", "publish-development"), (
                    f"Unexpected registry write in {name} job {job}"
                )


def test_DockerRecoveryRequiresOwnerAndProtectedMaster():
    """Keep the one-off recovery behind the same protected environment as publication."""

    assert RECOVERY["on"] == {"workflow_dispatch": ""} and RECOVERY["permissions"] == {}
    assert set(RECOVERY["jobs"]) == {"verify", "recover"}
    preview = RECOVERY["jobs"]["verify"]
    job = RECOVERY["jobs"]["recover"]
    assert job["needs"] == "verify" and preview["if"] == job["if"]
    assert "environment" not in preview and "secrets." not in str(preview)
    assert preview["permissions"] == job["permissions"]
    assert job["environment"] == "production-release"
    assert job["concurrency"] == JOBS["publish"]["concurrency"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    valid = {**SESSION, "github.ref": MASTER}
    assert _Enabled(job["if"], valid)
    for key, value in {
        "github.ref": DEVELOP, "github.ref_protected": False, "github.actor_id": "1",
        "github.event_name": "pull_request", "github.run_attempt": "2", "github.repository": "fork/TKSBrokerAPI",
    }.items():
        assert not _Enabled(job["if"], {**valid, key: value}), key


def test_DockerRecoveryUsesOriginalArtifactsOnly():
    """Verify run 180, the receipt and PyPI before exposing either Docker credential."""

    job = RECOVERY["jobs"]["recover"]
    assert job["env"]["SOURCE_SHA"] == "aff953060b856d6aaaa820f56c7c9f2a917257e8"
    assert job["env"]["RELEASE_VERSION"] == "2.0.380"
    gate, checkout, packages, image, receipt, candidate, preflight, refs, login, publish, cleanup = job["steps"]
    preview = RECOVERY["jobs"]["verify"]
    assert preview["steps"] == [checkout, image, candidate] and preview["env"] == job["env"]
    assert all("if" not in step and "continue-on-error" not in step for step in job["steps"][:-1])
    assert "/approvals" in gate["run"] and "/actions/jobs/157399952893" in gate["run"]
    assert checkout["with"] == {"ref": "${{ env.SOURCE_SHA }}", "persist-credentials": "false"}
    for step, artifact in ((packages, "17514544265"), (image, "17516246972")):
        assert step["with"]["run-id"] == "50983235282" and step["with"]["artifact-ids"] == artifact
        assert step["with"]["github-token"] == "${{ github.token }}"

    assert "sha256sum --check" in receipt["run"]
    assert "check_development_pypi.py stable-verify" in receipt["run"]
    commands = candidate["run"]
    assert commands.index("sha256sum --check") < commands.index("docker image load")
    assert commands.index("docker image inspect") < commands.index("check_docker_cli.sh")
    assert "stable-preflight" in preflight["run"] and "latest=$ORIGINAL_LATEST" in preflight["run"]
    assert "heads/master" in refs["run"] and "tags/$RELEASE_VERSION" in refs["run"]
    assert str(RECOVERY).count("secrets.") == 2
    assert login["env"] == {
        "DOCKER_USERNAME": "${{ secrets.DOCKERHUB_USERNAME }}", "DOCKER_TOKEN": "${{ secrets.DOCKERHUB_TOKEN }}",
    }
    assert "docker build" not in str(RECOVERY) and "stable-publish" in publish["run"]
    assert cleanup["if"] == "always()" and cleanup["run"] == "docker logout"


@LINUX_RUNNER
@pytest.mark.parametrize(("identity", "passes"), [
    ("sha256:9f526de92541f55d8e5b31e84e6a44ef4b6dcc82c20a4c11f96c78b5ecfb9a9d", True),
    ("sha256:2c2959f2e4594ad3f01f305607c319386509f37a7626c3a97bb0a384826b0df7", False),
    ("sha256:8ae2994101ffb1a1b27b1e5d307a472d98d1743951736fd419709d42ceea8f16", False),
    ("", False),
])
def test_RecoveryChecksTheTaggedIndexBeforeRunningTheImage(tmp_path, identity, passes):
    """Run 180 exported an OCI index with a platform manifest and a separate attestation."""

    job = RECOVERY["jobs"]["recover"]
    step, = [item["run"] for item in job["steps"] if "docker image load" in item.get("run", "")]
    script = """
    docker() {
        case "$1 $2" in
            "image load") return 0 ;;
            "image inspect") echo "$IDENTITY" ;;
            *) return 1 ;;
        esac
    }
    sha256sum() { cat >/dev/null; }
    bash() { [[ "$1" == .github/scripts/check_docker_cli.sh ]] && touch "$RUNNER_TEMP/cli"; }
    """
    (tmp_path / "release-image").mkdir()
    env = {**job["env"], "IDENTITY": identity, "RUNNER_TEMP": str(tmp_path), "GITHUB_WORKSPACE": str(tmp_path)}
    result = subprocess.run(["bash", "-c", script + step], cwd=tmp_path, env=env, capture_output=True, check=False)
    assert (result.returncode == 0) is passes, result.stderr
    assert (tmp_path / "cli").exists() is passes


@pytest.mark.parametrize(("ref", "accounts", "trade", "expected"), [
    (DEVELOP, False, False, set()),
    (DEVELOP, True, False, {"sandbox-accounts"}),
    (DEVELOP, False, True, {"sandbox-accounts"}),
    ("refs/heads/integration/2.0", True, False, {"sandbox-candidate"}),
])
def test_SandboxRoutes(ref, accounts, trade, expected):
    """A read-only candidate probe skips the regular build and never enables a publisher."""

    context = {**SESSION, "github.ref": ref, "inputs.sandbox_accounts": accounts, "inputs.sandbox_trade": trade}
    build = _Enabled(JOBS["build-package"]["if"], context)
    active = {
        job for job in ("sandbox-candidate", "sandbox-accounts", "publish", "publish-development")
        if (build or "build-package" not in JOBS[job]["needs"]) and _Enabled(JOBS[job]["if"], context)
    }
    assert active == expected, "The selected sandbox mode activated an unrelated job"


def test_SandboxConflictExpression() -> None:
    """Detect every competing dispatch mode before the Bash trade guard runs."""

    guard = JOBS["sandbox-accounts"]["steps"][0]
    context = {**SESSION, "github.ref": DEVELOP, "inputs.sandbox_trade": True}
    assert _Enabled(guard["if"], context) and not _Enabled(guard["if"], SESSION), "Trade guard changed scope"

    for values in product((False, True), (False, True), (False, True), ("", SHA), ("", SHA), ("", SHA)):
        accounts, development, release, dev_sha, release_sha, lifecycle_sha = values
        inputs = {
            **context, "inputs.sandbox_accounts": accounts, "inputs.publish_development": development,
            "inputs.publish_release": release, "inputs.development_sha": dev_sha, "inputs.release_sha": release_sha,
            LIFECYCLE_SHA: lifecycle_sha,
        }
        assert _Enabled(guard["if"], inputs), f"Trade guard was bypassed for {values}"
        assert _Evaluate(guard["env"]["CONFLICTING_MODE"], inputs) is any(values), (
            f"Incorrect dispatch conflict verdict for {values}"
        )


def test_HeartbeatStaysIndependent():
    """The twice-daily master scheduler dispatches the sandbox check on develop only."""

    heartbeat = WORKFLOWS["sandbox-alive.yml"]
    jobs = heartbeat["jobs"]
    assert heartbeat["on"]["schedule"] == [{"cron": "17 6,18 * * *"}], "The twice-daily heartbeat changed"
    assert set(jobs) == {"dispatch-develop", "ping"}, "Unexpected work on the heartbeat"
    dispatch = jobs["dispatch-develop"]["steps"][0]["run"]
    assert "sandbox-alive.yml/dispatches" in dispatch and "ref=develop" in dispatch, "Wrong heartbeat target"
    assert "sandbox_alive.py" in jobs["ping"]["steps"][-1]["run"], "The scheduled job lost its account check"

    for event, ref, expected in (("schedule", MASTER, {"dispatch-develop"}), ("workflow_dispatch", DEVELOP, {"ping"})):
        context = {"github.event_name": event, "github.ref": ref}
        active = {name for name, job in jobs.items() if _Enabled(job["if"], context)}
        assert active == expected, "The heartbeat no longer routes the scheduler to the sandbox"


@pytest.mark.parametrize("job", [
    JOBS["sandbox-candidate"], JOBS["sandbox-accounts"], JOBS["sandbox-lifecycle"],
    WORKFLOWS["sandbox-alive.yml"]["jobs"]["ping"],
], ids=["candidate", "accounts", "lifecycle", "heartbeat"])
def test_SandboxCredentialSource(job: dict) -> None:
    """Keep the sandbox jobs independent of the live variable, including in shell and Python snippets."""

    bindings = [step["env"]["TKS_SANDBOX_TOKEN"] for step in job["steps"] if "TKS_SANDBOX_TOKEN" in step.get("env", {})]
    assert bindings == ["${{ secrets.TKS_SANDBOX_TOKEN }}"]
    assert "TKS_API_TOKEN" not in str(job)


def test_LifecycleAdmission() -> None:
    """Admit only a fresh owner dispatch for the reviewed protected develop commit."""

    selection = INPUTS["sandbox_lifecycle_sha"]
    assert selection["type"] == "string" and selection["default"] == ""
    valid = {**SESSION, "github.ref": DEVELOP, LIFECYCLE_SHA: SHA}
    assert _Enabled(JOBS["sandbox-lifecycle"]["if"], valid), "A valid owner dispatch could not start lifecycle acceptance"

    for job in ("build-package", "development-quality"):
        assert _Enabled(JOBS[job]["if"], valid), f"Lifecycle dispatch skipped prerequisite {job}"

    blocked = {
        "github.event_name": ["push", "pull_request", "schedule", "workflow_call"],
        "github.repository": ["fork/TKSBrokerAPI"], "github.actor_id": ["1"], "github.run_attempt": ["2"],
        "github.ref": [MASTER, "refs/heads/integration/2.0", "refs/tags/develop"], "github.ref_protected": [False],
        LIFECYCLE_SHA: ["", SHA[:7], "b" * 40], "github.sha": ["b" * 40],
        **{
            f"inputs.{name}": [True if item["type"] == "boolean" else SHA]
            for name, item in INPUTS.items() if f"inputs.{name}" != LIFECYCLE_SHA
        },
    }

    for field, variants in blocked.items():
        for variant in variants:
            assert not _Enabled(JOBS["sandbox-lifecycle"]["if"], {**valid, field: variant}), (
                f"The lifecycle job accepted {field}={variant}"
            )


@pytest.mark.parametrize(("job", "ref", "selected"), [
    ("sandbox-candidate", "refs/heads/integration/2.0", {"inputs.sandbox_accounts": True}),
    ("sandbox-accounts", DEVELOP, {"inputs.sandbox_accounts": True}),
    ("sandbox-accounts", DEVELOP, {"inputs.sandbox_trade": True}),
    ("publish", MASTER, {"inputs.publish_release": True, "inputs.release_sha": SHA}),
    ("publish-development", DEVELOP, {"inputs.publish_development": True, "inputs.development_sha": SHA}),
])
def test_LifecycleSelectionCannotActivateOtherModes(job: str, ref: str, selected: dict) -> None:
    """Reject every competing job even when the lifecycle revision itself is invalid."""

    normal = {**SESSION, "github.ref": ref, **selected}
    assert _Enabled(JOBS[job]["if"], normal), f"The base scenario cannot start {job}"

    for revision in (SHA, SHA[:7]):
        mixed = {**normal, LIFECYCLE_SHA: revision}
        assert not _Enabled(JOBS[job]["if"], mixed), f"Lifecycle selection allowed {job}"
        build = JOBS["build-package"]["with"]
        assert not _Enabled(build["release_candidate"], mixed)
        assert not _Enabled(build["development_candidate"], mixed)


def _LifecycleSteps() -> tuple[dict, dict]:
    """Locate the current-head guard and the connected harness invocation."""

    steps = JOBS["sandbox-lifecycle"]["steps"]
    head, = [step for step in steps if "/git/ref/heads/develop" in step.get("run", "")]
    probe, = [step for step in steps if "--authorized-sandbox" in step.get("run", "")]

    return head, probe


def test_LifecycleSecretIsolation() -> None:
    """Require verified artifacts and a serialized, fail-closed transition to sandbox access."""

    job = JOBS["sandbox-lifecycle"]
    assert set(job["needs"]) == {"build-package", "development-quality"}
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "continue-on-error" not in job
    group = job["concurrency"]["group"]
    assert group.strip() and "${{" not in group and job["concurrency"]["cancel-in-progress"] == "false"
    steps = job["steps"]
    checkout, = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    download, = [step for step in steps if step.get("uses", "").startswith("actions/download-artifact@")]
    install, = [step for step in steps if "pip install" in step.get("run", "")]
    head, probe = _LifecycleSteps()
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": "false"}
    assert download["with"]["artifact-ids"] == "${{ needs.build-package.outputs.package }}"
    assert install["env"]["EXPECTED_CHECKSUM"] == "${{ needs.build-package.outputs.checksum }}"
    assert install["run"].index("sha256sum --strict --check") < install["run"].index("pip install")
    assert steps.index(checkout) < steps.index(download) < steps.index(install) < steps.index(head)
    assert steps.index(head) + 1 == steps.index(probe), "The current-head guard must immediately precede sandbox access"
    assert all("if" not in step and "continue-on-error" not in step for step in (checkout, download, install, head, probe))
    assert head["env"] == {"GH_TOKEN": "${{ github.token }}", "REVIEWED_SHA": "${{ inputs.sandbox_lifecycle_sha }}"}
    assert probe["env"] == {"TKS_SANDBOX_TOKEN": "${{ secrets.TKS_SANDBOX_TOKEN }}", "SANDBOX_LIFECYCLE": "true"}
    assert "secrets." not in str({key: value for key, value in job.items() if key != "steps"})
    assert all("secrets." not in str(step) for step in steps if step is not probe)


@LINUX_RUNNER
@pytest.mark.parametrize("case", ["matching", "wrong-manifest", "changed-wheel", "wrong-commit", "wrong-run", "two-wheels"])
def test_LifecycleWheelInstall(tmp_path: Path, case: str) -> None:
    """Verify the candidate manifest and provenance before the only pip invocation."""

    step, = [step for step in JOBS["sandbox-lifecycle"]["steps"] if "pip install" in step.get("run", "")]
    wheel = tmp_path / "dist/candidate.whl"
    wheel.parent.mkdir()
    wheel.write_bytes(b"checked wheel")
    build = tmp_path / "BUILD.txt"
    build.write_text(f"commit={'b' * 40 if case == 'wrong-commit' else SHA}\nrun_id={5 if case == 'wrong-run' else 42}\n",
                     encoding="utf-8")
    manifest = "".join(f"{sha256(path.read_bytes()).hexdigest()}  {path.relative_to(tmp_path)}\n" for path in (wheel, build))
    (tmp_path / "SHA256SUMS").write_text(manifest, encoding="utf-8")

    if case == "changed-wheel":
        wheel.write_bytes(b"different wheel")

    elif case == "two-wheels":
        wheel.with_name("other.whl").write_bytes(b"another wheel")

    env = {
        "PATH": str(tmp_path), "GITHUB_SHA": SHA, "GITHUB_RUN_ID": "42",
        "EXPECTED_CHECKSUM": "0" * 64 if case == "wrong-manifest" else sha256(manifest.encode()).hexdigest(),
    }
    bash = shutil.which("bash")
    assert bash is not None

    for binary in ("grep", "sha256sum"):
        executable = shutil.which(binary)
        assert executable is not None
        (tmp_path / binary).symlink_to(executable)

    stub = 'python() { printf "%s\\n" "$*" >> pip-calls; }\n'
    result = subprocess.run([bash, "-e", "-o", "pipefail", "-c", stub + step["run"]],
                            env=env, cwd=tmp_path, capture_output=True)
    calls = tmp_path / "pip-calls"

    if case == "matching":
        assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
        assert calls.read_text(encoding="utf-8").splitlines() == ["-m pip install dist/candidate.whl", "-m pip check"]

    else:
        assert (result.returncode, result.stdout, result.stderr) == (1, b"FAIL_BUILD\n", b"")
        assert not calls.exists(), f"The lifecycle package installer accepted {case}"


@LINUX_RUNNER
@pytest.mark.parametrize("case", ["matching", "stale", "denied", "invalid-tip", "different-checkout", "different-request"])
def test_LifecycleChecksDevelopHead(tmp_path: Path, case: str) -> None:
    """Use local command stubs to check the revision guard without accessing GitHub."""

    head, _ = _LifecycleSteps()
    env = {
        "PATH": str(tmp_path), "GITHUB_REPOSITORY": SESSION["github.repository"], "GITHUB_SHA": SHA,
        "GH_TOKEN": "fixture-github-token", "REVIEWED_SHA": "b" * 40 if case == "different-request" else SHA,
        "HEAD": "b" * 40 if case == "different-checkout" else SHA,
        "TIP": {"stale": "b" * 40, "invalid-tip": "unknown"}.get(case, SHA), "CASE": case,
    }
    bash = shutil.which("bash")
    assert bash is not None
    stub = r"""
git() {
    [[ "$*" == 'rev-parse HEAD' ]] || return 9
    echo checkout >> calls
    printf '%s\n' "$HEAD"
}
gh() {
    [[ "$*" == "api repos/$GITHUB_REPOSITORY/git/ref/heads/develop --jq .object.sha" ]] || return 9
    [[ "$GH_TOKEN" == fixture-github-token && ! -v TKS_SANDBOX_TOKEN ]] || return 9
    echo develop >> calls
    printf '%s\n' "$TIP"
    if [[ "$CASE" == denied ]]; then
        printf 'fixture auth diagnostic\n' >&2
        return 3
    fi
}
"""
    result = subprocess.run([bash, "-e", "-o", "pipefail", "-c", stub + head["run"]],
                            env=env, cwd=tmp_path, capture_output=True)
    passed = case == "matching"
    assert (result.returncode, result.stdout, result.stderr) == (
        int(not passed), b"" if passed else b"FAIL_REVISION\n", b"",
    ), f"The lifecycle revision guard returned an unexpected outcome for {case}"

    if case in ("matching", "stale", "denied", "invalid-tip"):
        assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines().count("develop") == 1, (
            "The lifecycle guard did not read protected develop exactly once"
        )


@LINUX_RUNNER
@pytest.mark.parametrize(("token", "status", "stdout", "stderr", "code", "expected"), [
    ("", 0, "PASS_SANDBOX_LIFECYCLE\\n", "", 1, b"FAIL_TOKEN\n"),
    ("fixture", 0, "PASS_SANDBOX_LIFECYCLE\\n", "", 0, b"PASS_SANDBOX_LIFECYCLE\n"),
    ("fixture", 1, "", "FAIL_LIFECYCLE_UNRESOLVED_CLEANUP\\n", 1, b"FAIL_LIFECYCLE_UNRESOLVED_CLEANUP\n"),
    ("fixture", 1, "", "FAIL_LIFECYCLE\\n", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 0, "PASS_SANDBOX_LIFECYCLE\\n", "private payload\\n", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 0, "PASS_SANDBOX_LIFECYCLE\\n\\n", "", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 0, "PASS_SANDBOX_LIFECYCLE\\0\\n", "", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 0, "PASS_SANDBOX_LIFECYCLE", "", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 1, "PASS_SANDBOX_LIFECYCLE\\n", "", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 0, "", "FAIL_LIFECYCLE_UNRESOLVED_CLEANUP\\n", 1, b"FAIL_LIFECYCLE\n"),
    ("fixture", 2, "private payload\\n", "FAIL_LIFECYCLE_UNRESOLVED_CLEANUP\\n", 1, b"FAIL_LIFECYCLE\n"),
], ids=["no-token", "passed", "cleanup-uncertain", "failed", "noisy-stderr", "extra-line", "nul", "missing-lf",
        "failing-pass", "successful-failure", "private-output"])
def test_LifecycleOnlyReportsFixedOutcomes(
    tmp_path: Path, token: str, status: int, stdout: str, stderr: str, code: int, expected: bytes,
) -> None:
    """Check the credential-bearing shell with a synthetic installed harness and a private PATH."""

    _, probe = _LifecycleSteps()
    workspace = tmp_path / "source"
    workspace.mkdir()
    env = {
        "PATH": str(tmp_path), "GITHUB_WORKSPACE": str(workspace), "RUNNER_TEMP": str(tmp_path),
        "TKS_SANDBOX_TOKEN": token, "SANDBOX_LIFECYCLE": "true", "STATUS": str(status),
        "PROBE_OUT": stdout, "PROBE_ERR": stderr,
    }
    bash = shutil.which("bash")
    assert bash is not None

    binaries = ("cmp", "mkdir", "mktemp", "rm")

    for binary in binaries:
        executable = shutil.which(binary)
        assert executable is not None
        (tmp_path / binary).symlink_to(executable)

    stub = r"""
python() {
    printf '%s\n' "$PWD" >> "$RUNNER_TEMP/probe-calls"
    [[ "$*" == "-I -B $GITHUB_WORKSPACE/tests/installed_lifecycle.py --authorized-sandbox" ]] || return 7
    [[ "$TKS_SANDBOX_TOKEN" == fixture && "$SANDBOX_LIFECYCLE" == true && ! -v TKS_API_TOKEN ]] || return 7
    printf '%b' "$PROBE_OUT"
    printf '%b' "$PROBE_ERR" >&2
    return "$STATUS"
}
"""
    result = subprocess.run([bash, "-e", "-o", "pipefail", "-c", stub + probe["run"]],
                            env=env, cwd=workspace, capture_output=True)
    assert (result.returncode, result.stdout, result.stderr) == (code, expected, b""), (
        "The lifecycle shell changed a fixed outcome or exposed private harness output"
    )
    calls = tmp_path / "probe-calls"

    if token:
        invocation, = calls.read_text(encoding="utf-8").splitlines()
        work = Path(invocation)
        assert work.is_relative_to(tmp_path) and not work.is_relative_to(workspace)
        assert not work.exists(), "The lifecycle shell left its temporary work directory behind"

    else:
        assert not calls.exists(), "The sandbox harness started without a token"

    expected_names = {*binaries, workspace.name} | ({calls.name} if token else set())
    assert {path.name for path in tmp_path.iterdir()} == expected_names, "The shell retained private harness files"


def test_BrokerWorkflowsUseOnlySandbox() -> None:
    """Keep live account credentials and the local owner runner out of every hosted workflow."""

    allowed = {"TKS_SANDBOX_TOKEN", "TKS_SANDBOX_ACCOUNT_ID", "PYPI_API_TOKEN", "DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"}
    for name, workflow in WORKFLOWS.items():
        content = json.dumps(workflow)
        for marker in ("live-read-only", "live_readonly", "TKS_API_TOKEN", "TKS_ACCOUNT_ID", "TKS_QUALIFICATION_LIVE"):
            assert marker not in content, f"{name} references a private broker check"
        # Require explicit secret names. Reject inherited contexts and indirect lookups.
        assert not re.search(r'"secrets":\s*"inherit"|\bsecrets\s*\[', content, re.IGNORECASE)
        assert set(re.findall(r"\bsecrets\.([a-z0-9_]+)", content, re.IGNORECASE)) <= allowed, name


@pytest.mark.parametrize("job", ["publish", "publish-development"])
def test_RegistryCredentialBindings(job: str) -> None:
    """Use the configured registry names only at login and upload, after verification."""

    steps = JOBS[job]["steps"]
    login, upload = [i for i, step in enumerate(steps) if "secrets." in str(step)]
    assert "docker login" in steps[login]["run"] and "twine upload" in steps[upload]["run"]
    assert any("release_receipt.py verify" in step.get("run", "") for step in steps[:login])
    assert steps[login]["env"] == {
        "PYPI_TOKEN": "${{ secrets.PYPI_API_TOKEN }}",
        "DOCKER_USERNAME": "${{ secrets.DOCKERHUB_USERNAME }}",
        "DOCKER_TOKEN": "${{ secrets.DOCKERHUB_TOKEN }}",
    }
    assert steps[upload]["env"] == {"TWINE_USERNAME": "__token__", "TWINE_PASSWORD": "${{ secrets.PYPI_API_TOKEN }}"}
    assert all("if" not in steps[i] and "continue-on-error" not in steps[i] for i in (login, upload))


@LINUX_RUNNER
@pytest.mark.parametrize("missing", ["PYPI_TOKEN", "DOCKER_USERNAME", "DOCKER_TOKEN", ""])
def test_StableCredentialsBeforeLogin(tmp_path: Path, missing: str) -> None:
    """Exercise the actual credential guard with synthetic values and no Docker binary."""

    login, = [step["run"] for step in JOBS["publish"]["steps"] if "docker login" in step.get("run", "")]
    bash = shutil.which("bash")
    assert bash
    stub = """
docker() {
    [[ "$*" == "login --username sample-user --password-stdin" && "$(</dev/stdin)" == sample-token ]] || exit 2
    echo login > invoked
}
"""
    env = {"PATH": str(tmp_path), "PYPI_TOKEN": "sample-key", "DOCKER_USERNAME": "sample-user", "DOCKER_TOKEN": "sample-token"}
    if missing:
        env[missing] = ""
    result = subprocess.run(
        [bash, "-e", "-o", "pipefail", "-c", stub + login], env=env, cwd=tmp_path, capture_output=True, timeout=5,
    )
    assert result.returncode == int(bool(missing))
    assert (tmp_path / "invoked").exists() == (not missing)
    assert b"sample-" not in result.stdout + result.stderr


def _PreflightSteps() -> tuple[dict, dict]:
    """Locate both guards in the actual release workflow."""

    steps = JOBS["prepare-package"]["steps"]
    development, = [step for step in steps if step.get("run") == "bash .github/scripts/development_gate.sh"]
    stable, = [step for step in steps if "REQUESTED" in step.get("env", {})]

    return development, stable


def test_StableWorkflowBindings() -> None:
    """Check permissions, inputs and step ordering on every platform."""

    steps = JOBS["prepare-package"]["steps"]
    development, stable = _PreflightSteps()
    assert "if" not in stable and steps.index(development) < steps.index(stable)
    assert all("continue-on-error" not in step for step in (stable, development))
    assert stable["env"]["RELEASE_SHA"] == "${{ inputs.release_sha }}"

    publish = JOBS["publish"]
    step = publish["steps"][0]
    assert publish["permissions"] == {"actions": "read", "contents": "read"}
    assert publish["defaults"]["run"]["shell"] == "bash"
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"]["PACKAGE_ARTIFACT"] == "${{ needs.build-package.outputs.package }}"
    assert step["env"]["IMAGE_ARTIFACT"] == "${{ needs.build-package.outputs.image }}"


@LINUX_RUNNER
@pytest.mark.parametrize(("field", "value", "expected"), [
    ("github.ref", MASTER, True), ("github.ref", DEVELOP, False), ("github.ref", "refs/tags/master", False),
    ("github.ref_protected", False, False), ("github.run_attempt", "2", False),
    ("inputs.release_sha", "", False), ("inputs.release_sha", SHA[:7], False),
    ("inputs.release_sha", "b" * 40, False), ("inputs.release_sha", SHA.upper(), False),
    ("inputs.sandbox_accounts", True, False), ("inputs.sandbox_trade", True, False),
    (LIFECYCLE_SHA, SHA, False),
    ("inputs.publish_development", True, False), ("inputs.development_sha", SHA, False),
])
def test_StablePreflight(tmp_path: Path, field: str, value: str | bool, expected: bool) -> None:
    """Exercise both pre-build guards, including mixed requests that the publish predicate alone permits."""

    values = {**SESSION, "github.ref": MASTER, "inputs.publish_release": True, "inputs.release_sha": SHA, field: value}
    development, stable = _PreflightSteps()
    env = {
        "PATH": str(tmp_path), "GITHUB_EVENT_NAME": values["github.event_name"],
        "GITHUB_RUN_ATTEMPT": values["github.run_attempt"], "GITHUB_REPOSITORY": values["github.repository"],
        "GITHUB_REF": values["github.ref"], "GITHUB_SHA": SHA, "RELEASE_SHA": values["inputs.release_sha"],
    }

    for name in ("REQUESTED", "REF_PROTECTED", "SANDBOX_REQUESTED"):
        env[name] = str(_Enabled(stable["env"][name], values)).lower()

    bash = shutil.which("bash")
    assert bash is not None

    mixed = field in ("inputs.publish_development", "inputs.development_sha")
    assert _Enabled(development["if"], values) is mixed, "Unexpected dispatch routing"

    if mixed:
        env.update(
            GITHUB_ACTOR_ID=values["github.actor_id"], GITHUB_ACTOR="owner", GITHUB_TRIGGERING_ACTOR="owner",
            DEVELOPMENT_SHA=values["inputs.development_sha"],
            PUBLISH_DEVELOPMENT=str(values["inputs.publish_development"]).lower(),
            OTHER_MODE=str(_Enabled(development["env"]["OTHER_MODE"], values)).lower(),
        )
        result = subprocess.run(
            [bash, WORKFLOW_DIR.parent / "scripts/development_gate.sh"], env=env, cwd=tmp_path, capture_output=True,
        )
        assert not expected and result.returncode == 1, "Mixed dispatch passed the development gate"

        return

    result = subprocess.run([bash, "-e", "-c", stable["run"]], env=env, cwd=tmp_path, capture_output=True)
    assert result.returncode == int(not expected), f"Incorrect stable preflight outcome for {field}"


@pytest.mark.parametrize("event", ["push", "pull_request", "schedule", "workflow_call"])
def test_NonReleaseEventsCannotPrepareStableArtifacts(event: str) -> None:
    """Even a matching master SHA and a stray release flag cannot select a stable candidate."""

    values = {**SESSION, "github.ref": MASTER, "inputs.publish_release": True, "inputs.release_sha": SHA,
              "github.event_name": event}
    _, stable = _PreflightSteps()
    assert not _Enabled(stable["env"]["REQUESTED"], values)
    assert not _Enabled(JOBS["build-package"]["with"]["release_candidate"], values)


@LINUX_RUNNER
@pytest.mark.parametrize(("case", "expected_reads", "passed"), [
    ("approved", ["approvals", "master"], True),
    ("package-missing", [], False), ("image-invalid", [], False),
    ("empty", ["approvals"], False), ("rejected", ["approvals"], False),
    ("bot", ["approvals"], False), ("non-owner", ["approvals"], False),
    ("other-environment", ["approvals"], False),
    ("split-evidence", ["approvals"], False), ("denied-approval-read", ["approvals"], False),
    ("denied-master-read", ["approvals", "master"], False),
    ("missing-head", ["approvals", "master"], False), ("advanced-head", ["approvals", "master"], False),
])
def test_StableApprovalAndHead(tmp_path: Path, case: str, expected_reads: list[str], passed: bool) -> None:
    """Run only the first stable step with local jq and synthetic read-only GitHub responses."""

    step = JOBS["publish"]["steps"][0]
    approved = {"state": "approved", "user": {"type": "User", "id": 7660870}, "environments": [{"name": "production-release"}]}
    bot = {**approved, "user": {"type": "Bot", "id": 7660870}}
    non_owner = {**approved, "user": {"type": "User", "id": 42}}
    other = {**approved, "environments": [{"name": "development-release"}]}
    approvals = {
        "empty": [], "rejected": [{**approved, "state": "rejected"}], "bot": [bot],
        "non-owner": [non_owner], "other-environment": [other], "split-evidence": [non_owner, other],
    }.get(case, [approved])
    env = {
        "PATH": str(tmp_path), "GITHUB_REPOSITORY": SESSION["github.repository"], "GITHUB_RUN_ID": "42",
        "GITHUB_SHA": SHA, "PACKAGE_ARTIFACT": "" if case == "package-missing" else "101",
        "IMAGE_ARTIFACT": "invalid" if case == "image-invalid" else "102", "APPROVALS": json.dumps(approvals),
        "TIP": {"missing-head": "", "advanced-head": "b" * 40}.get(case, SHA), "CASE": case,
    }
    bash, jq = shutil.which("bash"), shutil.which("jq")
    assert bash and jq, "Stable release checks require Bash and jq"
    (tmp_path / "jq").symlink_to(jq)
    calls = tmp_path / "calls"
    calls.touch()
    # Even a denied read returning plausible output must fail under the runner's pipefail setting.
    stub = r"""
gh() {
    case "$*" in
        "api repos/$GITHUB_REPOSITORY/actions/runs/42/approvals")
            echo approvals >> calls
            echo "$APPROVALS"
            [[ "$CASE" != denied-approval-read ]] ;;
        "api repos/$GITHUB_REPOSITORY/git/ref/heads/master --jq .object.sha")
            echo master >> calls
            echo "$TIP"
            [[ "$CASE" != denied-master-read ]] ;;
        *) echo unexpected >> calls; return 2 ;;
    esac
}
"""
    result = subprocess.run(
        [bash, "-e", "-o", "pipefail", "-c", stub + step["run"]], env=env, cwd=tmp_path, capture_output=True,
    )
    assert calls.read_text(encoding="utf-8").splitlines() == expected_reads
    assert result.returncode == int(not passed), f"Unexpected stable approval outcome for {case}"


def test_OfflineContainerLifecycle() -> None:
    """Require the network-isolated candidate probe after startup and before preserving an image."""

    job = MATRIX["jobs"]["test-container"]
    assert set(job["needs"]) == {"build-distributions", "test-installed-client"}
    steps = job["steps"]
    build, = [index for index, step in enumerate(steps) if "check_docker_cli.sh --wheel" in step.get("run", "")]
    probe, = [index for index, step in enumerate(steps) if "installed_lifecycle.py" in step.get("run", "")]
    save, = [index for index, step in enumerate(steps) if "docker image save" in step.get("run", "")]
    assert build < probe < save
    assert set(steps[probe]) == {"name", "shell", "run"} and steps[probe]["shell"] == "bash"
    command = steps[probe]["run"]
    assert "set -euo pipefail" in command
    assert "docker run --rm --pull never --network none --entrypoint python" in command
    assert "source=$GITHUB_WORKSPACE/tests/installed_lifecycle.py,target=/tmp/installed_lifecycle.py,readonly" in command
    assert "tksbrokerapi:candidate -I -B /tmp/installed_lifecycle.py --offline" in command
    assert 'test "$result" = PASS_OFFLINE_LIFECYCLE' in command
    assert "secrets." not in command and "--authorized-sandbox" not in command


@LINUX_RUNNER
@pytest.mark.parametrize(("event", "action", "head", "base", "draft", "foreign", "expected"), [
    ("pull_request", "opened", "develop", "master", False, "", True),
    ("pull_request", "reopened", "develop", "master", False, "", True),
    ("pull_request", "ready_for_review", "develop", "master", False, "", True),
    ("pull_request", "opened", "feature/1", "develop", False, "", False),
    ("pull_request", "opened", "integration/2.0", "develop", False, "", False),
    ("pull_request", "opened", "develop", "release-2.0", False, "", False),
    ("pull_request", "opened", "release-2.0", "master", False, "", False),
    ("pull_request", "opened", "Develop", "master", False, "", False),
    ("pull_request", "opened", "develop", "master", True, "", False),
    ("pull_request", "opened", "develop", "master", None, "", False),
    ("pull_request", "opened", "develop", "master", False, "head", False),
    ("pull_request", "opened", "develop", "master", False, "base", False),
    ("pull_request", "opened", "develop", "master", False, "repository", False),
    ("pull_request", "synchronize", "develop", "master", False, "", False),
    ("push", "opened", "develop", "master", False, "", False),
    ("schedule", "opened", "develop", "master", False, "", False),
    ("workflow_dispatch", "opened", "develop", "master", False, "", False),
])
def test_PromotionPlatforms(tmp_path, event, action, head, base, draft, foreign, expected):
    """Run the actual event selector and verify exactly two extra installs on promotion only."""

    repo = SESSION["github.repository"]
    local = {"full_name": repo}
    other = {"full_name": "fork/TKSBrokerAPI"}
    payload = {
        "action": action, "repository": other if foreign == "repository" else local,
        "pull_request": {
            "draft": draft, "head": {"ref": head, "repo": other if foreign == "head" else local},
            "base": {"ref": base, "repo": other if foreign == "base" else local},
        },
    }
    build = MATRIX["jobs"]["build-distributions"]
    selector, = [step for step in build["steps"] if step.get("id") == "promotion"]
    assert build["outputs"]["promotion"] == "${{ steps.promotion.outputs.enabled }}"
    context = {**SESSION, "github.event_name": event, "github.event.pull_request.draft": draft}
    enabled = ""

    if _Enabled(selector["if"], context):
        source, target = tmp_path / "event.json", tmp_path / "output"
        source.write_text(json.dumps(payload), encoding="utf-8")
        env = {**os.environ, "GITHUB_EVENT_PATH": str(source), "GITHUB_OUTPUT": str(target), "GITHUB_REPOSITORY": repo}
        subprocess.run(["bash", "-eo", "pipefail", "-c", selector["run"]], env=env, check=True)
        enabled = target.read_text(encoding="utf-8").strip().removeprefix("enabled=")
        assert enabled in ("true", "false")

    context["needs.build_distributions.outputs.promotion"] = enabled
    mac = MATRIX["jobs"]["review-macos"]
    assert _Enabled(mac["if"], context) is expected
    assert mac["needs"] == "build-distributions"
    assert mac["strategy"]["matrix"] == {"os": ["macos-latest"], "python": ["3.14", "3.15"]}
    primary = MATRIX["jobs"]["test-installed-client"]
    assert primary["strategy"]["matrix"] == {"os": ["ubuntu-latest", "windows-latest"], "python": ["3.14", "3.15"]}
    assert primary["steps"] == mac["steps"] and primary["runs-on"] == mac["runs-on"] == "${{ matrix.os }}"
    assert not any("continue-on-error" in spec for spec in (primary, mac, *mac["steps"]))
    assert all("review-macos" not in spec.get("needs", []) for spec in MATRIX["jobs"].values())


@pytest.mark.parametrize("selection", ("sandbox_lifecycle_sha", "sandbox_accounts", "sandbox_trade", "publish_release", "publish_development"))
def test_DispatchNeverSelectsMac(selection):
    """Even a forged promotion output cannot schedule a manual run on macOS."""

    context = {
        **SESSION, f"inputs.{selection}": SHA if selection == "sandbox_lifecycle_sha" else True,
        "needs.build_distributions.outputs.promotion": "true", "github.ref": MASTER,
    }
    assert not _Enabled(MATRIX["jobs"]["review-macos"]["if"], context)
    assert _Enabled(MATRIX["jobs"]["test-installed-client"]["if"], context)
    assert _Enabled(MATRIX["jobs"]["test-container"]["if"], context)
