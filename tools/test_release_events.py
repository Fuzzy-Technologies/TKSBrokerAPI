"""Check release and heartbeat conditions and rehearse isolated approval steps offline."""

import ast
import json
import re
import shutil
import subprocess
import sys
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
WRITE = re.compile(r"twine upload|docker (?:image )?push|development_image\.sh publish")


# BaseLoader preserves the Actions 'on' key and unquoted expressions as strings.
WORKFLOWS = {
    path.name: yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    for path in WORKFLOW_DIR.iterdir() if path.suffix in (".yaml", ".yml")
}
PACKAGE = WORKFLOWS["python-package-ci-cd.yml"]
JOBS = PACKAGE["jobs"]
INPUTS = PACKAGE["on"]["workflow_dispatch"]["inputs"]
SESSION = {
    "github.event_name": "workflow_dispatch", "github.repository": "Fuzzy-Technologies/TKSBrokerAPI",
    "github.run_attempt": "1", "github.actor_id": "7660870", "github.sha": SHA, "github.ref_protected": True,
    **{f"inputs.{key}": False if item["type"] == "boolean" else "" for key, item in INPUTS.items()},
}


def _Enabled(expression: str, values: dict) -> bool:
    """Interpret only the boolean operators, text comparisons and context fields in these guards."""

    source = expression.removeprefix("${{").removesuffix("}}").replace("&&", " and ").replace("||", " or ")
    source = re.sub(r"!(?!=)", "not ", source).strip()

    def Read(node):
        """Refuse calls, unknown names and unsupported syntax, even in a short-circuited branch."""

        match node:
            case ast.Attribute(value=ast.Name(id=group), attr=field):
                return values[f"{group}.{field}"]

            case ast.Constant(value=str(text)):
                return text

            case ast.BoolOp(op=operation, values=terms):
                return (all if isinstance(operation, ast.And) else any)([Read(term) for term in terms])

            case ast.UnaryOp(op=ast.Not(), operand=term):
                return not Read(term)

            case ast.Compare(left=left, ops=[ast.Eq() | ast.NotEq()], comparators=[right]):
                equal = Read(left).casefold() == Read(right).casefold()

                return equal if isinstance(node.ops[0], ast.Eq) else not equal

            case _:
                raise AssertionError(f"Unsupported release condition: {expression}")

    return bool(Read(ast.parse(source, mode="eval").body))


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
    assert _Enabled(JOBS["building"]["with"][f"{mode}_candidate"], valid), f"Missing {mode} candidate"
    blocked = {
        "github.event_name": ["push", "pull_request", "schedule", "workflow_call"],
        "github.ref": [DEVELOP if ref == MASTER else MASTER, "refs/heads/release-2.0", "refs/tags/v2.0"],
        "github.repository": ["fork/TKSBrokerAPI"], "github.run_attempt": ["2"],
        requested: [False], revision: ["", SHA[:7], "b" * 40],
        "inputs.sandbox_accounts": [True], "inputs.sandbox_trade": [True],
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

    before = Gate("pre_build")
    final = Gate("publish-development")
    assert before["env"] == final["env"] and "if" not in final, "Development recheck lost the original request"

    for key, value in (("inputs.publish_development", True), ("inputs.development_sha", SHA)):
        mixed = {**SESSION, "github.ref": MASTER, "inputs.publish_release": True, "inputs.release_sha": SHA, key: value}
        assert _Enabled(before["if"], mixed), "A mixed release dispatch escaped validation"
        assert _Enabled(before["env"]["OTHER_MODE"], mixed), "The development gate cannot see a competing release"


def test_ValidationAndArtifactHandoff():
    """Require unfiltered PR checks, checked artifact IDs and receipt verification before registry writes."""

    matrix = WORKFLOWS["rest-compatibility.yml"]
    assert WORKFLOWS["quality.yml"]["on"]["pull_request"] == "", "Quality no longer covers every PR"
    assert matrix["on"]["pull_request"] == {"branches": ["develop"]}, "A docs-only PR may skip installed tests"
    push = PACKAGE["on"]["push"]
    assert set(push) == {"branches"} and "develop" in push["branches"], "A docs-only push can skip package checks"
    push_context = {**SESSION, "github.event_name": "push", "github.ref": DEVELOP}
    assert _Enabled(JOBS["building"]["if"], push_context), "A develop push no longer builds the package"
    assert JOBS["building"]["uses"] == "./.github/workflows/rest-compatibility.yml", "The release bypassed the matrix"
    assert JOBS["building"]["needs"] == "pre_build", "Release selection must precede the build"
    assert "installed-client" in matrix["jobs"]["container"]["needs"], "The image bypassed installed checks"
    assert JOBS["publish"]["needs"] == "building", "A stable release can skip artifact checks"
    assert set(JOBS["publish-development"]["needs"]) == {"building", "development-quality"}, "Missing development gate"
    assert JOBS["development-quality"]["uses"] == "./.github/workflows/quality.yml", "Missing quality validation"
    assert all(item.get("default", "") in ("", "false") for item in INPUTS.values()), "Unsafe dispatch default"

    for job, environment in (("publish", "production-release"), ("publish-development", "development-release")):
        steps = JOBS[job]["steps"]
        assert JOBS[job]["environment"] == environment, f"Wrong approval environment for {job}"
        artifacts = {
            step["with"]["artifact-ids"] for step in steps if step.get("uses", "").startswith("actions/download-artifact@")
        }
        assert artifacts == {"${{ needs.building.outputs.package }}", "${{ needs.building.outputs.image }}"}, (
            f"{job} does not consume both artifacts from this run"
        )
        scripts = [step.get("run", "") for step in steps]
        verify, = [index for index, code in enumerate(scripts) if "release_receipt.py verify" in code]
        assert steps[verify]["env"]["EXPECTED_RECEIPT"] == "${{ needs.building.outputs.receipt }}", "Receipt not bound"
        writes = [i for i, code in enumerate(scripts) if WRITE.search(code)]
        assert writes and verify < min(writes) and "if" not in steps[verify], f"{job} can skip receipt verification"

        if job == "publish-development":
            assert scripts.index("bash .github/scripts/development_gate.sh") < min(writes), "Late develop recheck"


def test_RegistryWritesStayInApprovedJobs():
    """Catch publication commands moved into ordinary validation or heartbeat steps."""

    for name, workflow in WORKFLOWS.items():
        for job, spec in workflow.get("jobs", {}).items():
            if any(WRITE.search(step.get("run", "")) for step in spec.get("steps", [])):
                assert workflow is PACKAGE and job in ("publish", "publish-development"), (
                    f"Unexpected registry write in {name} job {job}"
                )


@pytest.mark.parametrize(("ref", "accounts", "trade", "expected"), [
    (DEVELOP, False, False, set()),
    (DEVELOP, True, False, {"sandbox-accounts"}),
    (DEVELOP, False, True, {"sandbox-accounts"}),
    ("refs/heads/integration/2.0", True, False, {"sandbox-candidate"}),
])
def test_SandboxRoutes(ref, accounts, trade, expected):
    """A read-only candidate probe skips the regular build and never enables a publisher."""

    context = {**SESSION, "github.ref": ref, "inputs.sandbox_accounts": accounts, "inputs.sandbox_trade": trade}
    build = _Enabled(JOBS["building"]["if"], context)
    active = {
        job for job in ("sandbox-candidate", "sandbox-accounts", "publish", "publish-development")
        if (build or "building" not in JOBS[job]["needs"]) and _Enabled(JOBS[job]["if"], context)
    }
    assert active == expected, "The selected sandbox mode activated an unrelated job"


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
    JOBS["sandbox-candidate"], JOBS["sandbox-accounts"], WORKFLOWS["sandbox-alive.yml"]["jobs"]["ping"],
], ids=["candidate", "accounts", "heartbeat"])
def test_SandboxCredentialSource(job: dict) -> None:
    """Keep the sandbox jobs independent of the live variable, including in shell and Python snippets."""

    bindings = [step["env"]["TKS_SANDBOX_TOKEN"] for step in job["steps"] if "TKS_SANDBOX_TOKEN" in step.get("env", {})]
    assert bindings == ["${{ secrets.TKS_SANDBOX_TOKEN }}"]
    assert "TKS_API_TOKEN" not in str(job)


def _PreflightSteps() -> tuple[dict, dict]:
    """Locate both guards in the actual release workflow."""

    steps = JOBS["pre_build"]["steps"]
    development, = [step for step in steps if step.get("run") == "bash .github/scripts/development_gate.sh"]
    stable, = [step for step in steps if "REQUESTED" in step.get("env", {})]

    return development, stable


def test_StableWorkflowBindings() -> None:
    """Check permissions, inputs and step ordering on every platform."""

    steps = JOBS["pre_build"]["steps"]
    development, stable = _PreflightSteps()
    assert "if" not in stable and steps.index(development) < steps.index(stable)
    assert all("continue-on-error" not in step for step in (stable, development))
    assert stable["env"]["RELEASE_SHA"] == "${{ inputs.release_sha }}"

    publish = JOBS["publish"]
    step = publish["steps"][0]
    assert publish["permissions"] == {"actions": "read", "contents": "read"}
    assert publish["defaults"]["run"]["shell"] == "bash"
    assert "if" not in step and "continue-on-error" not in step
    assert step["env"]["PACKAGE_ARTIFACT"] == "${{ needs.building.outputs.package }}"
    assert step["env"]["IMAGE_ARTIFACT"] == "${{ needs.building.outputs.image }}"


@LINUX_RUNNER
@pytest.mark.parametrize(("field", "value", "expected"), [
    ("github.ref", MASTER, True), ("github.ref", DEVELOP, False), ("github.ref", "refs/tags/master", False),
    ("github.ref_protected", False, False), ("github.run_attempt", "2", False),
    ("inputs.release_sha", "", False), ("inputs.release_sha", SHA[:7], False),
    ("inputs.release_sha", "b" * 40, False), ("inputs.release_sha", SHA.upper(), False),
    ("inputs.sandbox_accounts", True, False), ("inputs.sandbox_trade", True, False),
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
    assert not _Enabled(JOBS["building"]["with"]["release_candidate"], values)


@LINUX_RUNNER
@pytest.mark.parametrize(("case", "expected_reads", "passed"), [
    ("approved", ["approvals", "master"], True),
    ("package-missing", [], False), ("image-invalid", [], False),
    ("empty", ["approvals"], False), ("rejected", ["approvals"], False),
    ("bot", ["approvals"], False), ("other-environment", ["approvals"], False),
    ("split-evidence", ["approvals"], False), ("denied-approval-read", ["approvals"], False),
    ("denied-master-read", ["approvals", "master"], False),
    ("missing-head", ["approvals", "master"], False), ("advanced-head", ["approvals", "master"], False),
])
def test_StableApprovalAndHead(tmp_path: Path, case: str, expected_reads: list[str], passed: bool) -> None:
    """Run only the first stable step with local jq and synthetic read-only GitHub responses."""

    step = JOBS["publish"]["steps"][0]
    approved = {"state": "approved", "user": {"type": "User"}, "environments": [{"name": "production-release"}]}
    bot = {**approved, "user": {"type": "Bot"}}
    other = {**approved, "environments": [{"name": "development-release"}]}
    approvals = {
        "empty": [], "rejected": [{**approved, "state": "rejected"}], "bot": [bot],
        "other-environment": [other], "split-evidence": [bot, other],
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

    job = WORKFLOWS["rest-compatibility.yml"]["jobs"]["container"]
    assert set(job["needs"]) == {"distributions", "installed-client"}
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
