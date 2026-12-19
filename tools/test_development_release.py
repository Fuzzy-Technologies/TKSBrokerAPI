"""Exercise the actual development dispatch, receipt and Docker commands without registry access."""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
SHA = "a" * 40
VERSION = "2.0.dev321"
STABLE = "2.0.321"
DIGEST = "sha256:" + "d" * 64
LATEST = "sha256:" + "c" * 64
IDENTITY = "sha256:" + "b" * 64
IMAGE = "tim55667757/tksbrokerapi"
PROFILE = {
    "provider": "t-invest",
    "environment": "sandbox",
    "capabilities": ["market_data", "instruments", "portfolio", "streaming"],
    "operations": [
        "list_bonds", "read_bond", "read_bond_asset", "read_portfolio",
        "read_option", "read_trading_schedule", "check_stream", "subscribe",
    ],
}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """Provide deterministic local replacements for every external command."""

    monkeypatch.chdir(tmp_path)
    commands = {
        "gh": 'echo "$DEVELOP_TIP"',
        "curl": """
case "${!#}" in
    *auth.docker.io*) echo '{"token":"fixture"}'; exit 0 ;;
    */latest)
        digest=$PUBLIC_LATEST
        if [[ -f smoked ]]; then digest=$AFTER_SMOKE_LATEST; fi
        if [[ -f promoted ]]; then digest=$PROMOTED_LATEST; fi
        status=200 ;;
    */2.0.dev321|*/2.0.321)
        status=$STATUS
        digest=$DIGEST
        if [[ -f pushed ]]; then status=200; digest=$AFTER_PUSH_DIGEST; fi
        if [[ -f smoked ]]; then digest=$AFTER_SMOKE_DIGEST; fi
        if [[ -f promoted ]]; then digest=$PROMOTED_DIGEST; fi ;;
    *) exit 1 ;;
esac
url=${!#}
selector=${url##*/}
echo "manifest $selector $status $digest" >> events
printf 'HTTP/2 %s\\r\\nDocker-Content-Digest: %s\\r\\n' "$status" "$digest"
if [[ "$CURL_FAILURE" == "$selector" ]]; then exit 28; fi
""",
        "docker": """
echo "$*" >> calls
echo "docker $*" >> events
case "$1" in
    image) if [[ "${!#}" == tksbrokerapi:candidate ]]; then
               echo "$IDENTITY"
           else
               echo "$ACTUAL_ID"
               test "$INSPECT_STATUS" = 0
           fi ;;
    push) case "$2" in
              "tim55667757/tksbrokerapi:$RELEASE_VERSION")
                  test "$PUSH_STATUS" = 0
                  touch pushed
                  printf '%s: digest: %s size: 1573\\n' "$RELEASE_VERSION" "$PUSH_DIGEST" ;;
              tim55667757/tksbrokerapi:latest)
                  test "$RELEASE_VERSION" = 2.0.321 && test "$LATEST_PUSH_STATUS" = 0
                  touch promoted ;;
              *) exit 1 ;;
          esac ;;
    pull) test "$PULL_STATUS" = 0 ;;
    tag) test "$#" = 3 ;;
    run) if [[ "${!#}" == --version ]]; then
             printf '⚙️ TKSBrokerAPI Platform by Fuzzy Technologies, v%s\\n\\nTechnologies · Knowledge · Science\\n' "$RELEASE_VERSION"
         elif [[ "${!#}" == --help ]]; then
             echo --sandbox
         elif [[ "${!#}" == --sandbox ]]; then
             echo "$PROFILE"
         elif [[ "$*" == *" --entrypoint python "* ]]; then
             cat >/dev/null
             exit "${GUIDE_STATUS:-0}"
         elif [[ "${!#}" == missing ]]; then
             echo '2 PLATFORM_USAGE Check the command.' >&2
             exit 2
         elif [[ "${!#}" == --invalid-private-input ]]; then
             echo "2 PLATFORM_USAGE Check the command." >&2
             exit 2
         elif [[ "${!#}" == --accounts ]]; then
             touch smoked
             echo "5 PLATFORM_CREDENTIALS_MISSING Check the token." >&2
             exit 5
         elif [[ "${!#}" == /missing-snapshot.json ]]; then
             printf '%s' "${REPORT_OUTPUT:-}"
             echo "${REPORT_ERROR:-9 PLATFORM_IO_ERROR Check the file or output stream.}" >&2
             exit "${REPORT_CODE:-9}"
         else
             exit 1
         fi ;;
    *) exit 1 ;;
esac
""",
        "sleep": 'exit 0',
    }

    for command, body in commands.items():
        path = tmp_path / command
        path.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def Run(script="development_gate", *args, **changes):
        """Pass only the expected GitHub fields and simulated registry state."""

        env = dict(
            PATH=f"{tmp_path}:{os.environ['PATH']}", GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_RUN_ATTEMPT="1",
            GITHUB_REPOSITORY="Fuzzy-Technologies/TKSBrokerAPI", GITHUB_REF="refs/heads/develop",
            GITHUB_ACTOR_ID="7660870", GITHUB_ACTOR="owner", GITHUB_TRIGGERING_ACTOR="owner",
            DEVELOPMENT_SHA=SHA, GITHUB_SHA=SHA, DEVELOP_TIP=SHA, PUBLISH_DEVELOPMENT="true",
            OTHER_MODE="false", RELEASE_SHA="", RELEASE_VERSION=VERSION, GITHUB_OUTPUT="out",
            ORIGINAL_LATEST=LATEST, PUBLIC_LATEST=LATEST, IDENTITY=IDENTITY, ACTUAL_ID=IDENTITY, DIGEST=DIGEST,
            STATUS="404", PUSH_DIGEST=DIGEST, AFTER_PUSH_DIGEST=DIGEST, AFTER_SMOKE_DIGEST=DIGEST,
            AFTER_SMOKE_LATEST=LATEST, PROMOTED_DIGEST=DIGEST, PROMOTED_LATEST=DIGEST, CURL_FAILURE="",
            PUSH_STATUS="0", PULL_STATUS="0", INSPECT_STATUS="0", LATEST_PUSH_STATUS="0",
            PROFILE=json.dumps(PROFILE),
        )
        env.update(changes)

        return subprocess.run(["bash", SCRIPTS / f"{script}.sh", *args], env=env, capture_output=True, text=True, check=False)

    return Run


def test_ExactDevelopmentDispatch(runner):
    """Accept an explicit owner request for the current develop revision."""

    result = runner()
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_EVENT_NAME", "push"), ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_EVENT_NAME", "schedule"),
    ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_REPOSITORY", "other/TKSBrokerAPI"), ("GITHUB_REF", "refs/heads/master"),
    ("GITHUB_REF", "refs/tags/develop"), ("GITHUB_ACTOR_ID", "1"), ("GITHUB_TRIGGERING_ACTOR", "someone"),
    ("DEVELOPMENT_SHA", ""), ("DEVELOPMENT_SHA", SHA[:7]), ("DEVELOPMENT_SHA", "b" * 40), ("GITHUB_SHA", "b" * 40),
    ("PUBLISH_DEVELOPMENT", "false"), ("OTHER_MODE", "true"), ("RELEASE_SHA", SHA), ("DEVELOP_TIP", "b" * 40),
])
def test_InvalidDevelopmentDispatch(runner, key, value):
    """Reject conflicting switches, ordinary events, changed revisions and repeat attempts."""

    assert runner(**{key: value}).returncode != 0, f"Development gate accepted {key}={value}"


def test_DevelopmentImageRoundTrip(runner, tmp_path):
    """Publish only a fresh version tag and execute the pulled manifest by digest."""

    for mode in ("preflight", "publish", "verify"):
        result = runner("development_image", mode)
        assert result.returncode == 0, result.stderr

    commands = (tmp_path / "calls").read_text().splitlines()
    writes = [line for line in commands if line.startswith(("tag ", "push "))]
    assert writes == [f"tag tksbrokerapi:candidate {IMAGE}:{VERSION}", f"push {IMAGE}:{VERSION}"]
    assert commands[-10:] == [
        f"pull {IMAGE}@{DIGEST}", f"image inspect --format {{{{.Id}}}} {IMAGE}@{DIGEST}",
        f"run --rm {IMAGE}@{DIGEST} --version", f"run --rm {IMAGE}@{DIGEST} --help",
        f"run --rm --network none {IMAGE}@{DIGEST} --connectors --provider t-invest --sandbox",
        f"run --rm --network none -i --entrypoint python {IMAGE}@{DIGEST} -I - {VERSION}",
        f"run --rm --network none {IMAGE}@{DIGEST} --connectors --provider missing",
        f"run --rm --network none {IMAGE}@{DIGEST} overview /missing-snapshot.json",
        f"run --rm --network none {IMAGE}@{DIGEST} --invalid-private-input",
        f"run --rm --network none {IMAGE}@{DIGEST} --sandbox --accounts",
    ], "The post-publication check must run the image downloaded by digest"


@pytest.mark.parametrize("change", [
    {"operations": "read_portfolio"},
    {"operations": PROFILE["operations"][:-1]},
    {"operations": [*PROFILE["operations"], "live_only"]},
    {"capabilities": ["portfolio"]},
])
def test_DockerDiscoveryRejectsProfileDrift(runner, change):
    """Reject incorrect operation lists and capabilities even when read_portfolio is still present."""

    result = runner("check_docker_cli", IMAGE, VERSION, PROFILE=json.dumps({**PROFILE, **change}))
    assert result.returncode != 0, "Docker smoke accepted an incorrect sandbox profile"


@pytest.mark.parametrize("changes", [
    {"REPORT_CODE": "0"}, {"REPORT_CODE": "2"}, {"REPORT_OUTPUT": "unexpected"},
    {"REPORT_ERROR": "9 UNKNOWN_FAILURE Check the file or output stream."},
    {"REPORT_ERROR": "9 PLATFORM_IO_ERROR Check the file.\nTraceback"},
    {"REPORT_ERROR": "9 PLATFORM_IO_ERROR private-input"},
])
def test_OfflineReportFailureContract(runner, changes):
    """Reject an unexpected return code, output contamination or a missing error symbol."""

    result = runner("check_docker_cli", IMAGE, VERSION, **changes)
    assert result.returncode != 0, "Docker smoke accepted a broken report failure contract"


def test_DockerRejectsGuideDrift(runner):
    """Propagate a discrepancy between the installed CLI and Python index."""

    result = runner("check_docker_cli", IMAGE, VERSION, GUIDE_STATUS="1")
    assert result.returncode != 0, "The Docker gate ignored a failed operation guide comparison"


@pytest.mark.parametrize(("key", "value"), [
    ("STATUS", "200"), ("STATUS", "403"), ("STATUS", "429"), ("STATUS", "503"), ("PUBLIC_LATEST", DIGEST),
    ("RELEASE_VERSION", "latest"), ("RELEASE_VERSION", "2.0.321"), ("RELEASE_VERSION", "1.6.dev321"),
])
def test_NoUnsafeDockerWrite(runner, tmp_path, key, value):
    """Stop before tagging on uncertain availability, existing versions or a stable target."""

    result = runner("development_image", "publish", **{key: value})
    assert result.returncode != 0 and not (tmp_path / "calls").exists(), "Unsafe Docker operation"


def test_ChangedImageIdentity(runner, tmp_path):
    """A different registry image cannot pass just because the CLI version looks right."""

    result = runner("development_image", "verify", STATUS="200", ACTUAL_ID=DIGEST)
    assert result.returncode != 0 and "run --rm" not in (tmp_path / "calls").read_text(), "Unexpected image executed"


def test_StableImageRoundTrip(runner, tmp_path):
    """Promote the digest pulled and smoke-tested, after checking both public tags again."""

    preflight = runner("development_image", "stable-preflight", RELEASE_VERSION=STABLE)
    assert preflight.returncode == 0, preflight.stderr
    assert (tmp_path / "out").read_text() == f"latest={LATEST}\n"
    assert not (tmp_path / "calls").exists(), "Preflight used the local Docker cache"

    result = runner("development_image", "stable-publish", RELEASE_VERSION=STABLE, ORIGINAL_LATEST=LATEST)
    assert result.returncode == 0, result.stderr
    events = (tmp_path / "events").read_text().splitlines()
    tagged = f"{IMAGE}:{STABLE}"
    pinned = f"{IMAGE}@{DIGEST}"
    assert events[:9] == [
        f"manifest {STABLE} 404 {DIGEST}", f"manifest latest 200 {LATEST}",
        "docker image inspect --format {{.Id}} tksbrokerapi:candidate",
        f"manifest latest 200 {LATEST}", f"manifest {STABLE} 404 {DIGEST}",
        f"docker tag tksbrokerapi:candidate {tagged}", f"docker push {tagged}",
        f"manifest {STABLE} 200 {DIGEST}", f"docker pull {pinned}",
    ]
    assert events[-7:] == [
        f"docker run --rm --network none {pinned} --sandbox --accounts",
        f"manifest {STABLE} 200 {DIGEST}", f"manifest latest 200 {LATEST}",
        f"docker tag {pinned} {IMAGE}:latest", f"docker push {IMAGE}:latest",
        f"manifest {STABLE} 200 {DIGEST}", f"manifest latest 200 {DIGEST}",
    ]


@pytest.mark.parametrize(("mode", "version"), [
    ("stable-preflight", VERSION), ("stable-publish", VERSION),
    ("preflight", STABLE), ("publish", STABLE), ("verify", STABLE),
])
def test_RegistryModesRequireMatchingVersions(runner, tmp_path, mode, version):
    result = runner("development_image", mode, RELEASE_VERSION=version)
    assert result.returncode != 0 and not (tmp_path / "events").exists()


def test_StablePreflightRefusesAnExistingVersion(runner, tmp_path):
    result = runner("development_image", "stable-preflight", RELEASE_VERSION=STABLE, STATUS="200")
    assert result.returncode != 0 and not (tmp_path / "out").exists() and not (tmp_path / "calls").exists()


@pytest.mark.parametrize("changes", [
    {"STATUS": "200"}, {"STATUS": "429"}, {"CURL_FAILURE": STABLE},
    {"PUBLIC_LATEST": DIGEST}, {"ORIGINAL_LATEST": "invalid"},
])
def test_StableRefusesUnverifiedDestinations(runner, tmp_path, changes):
    result = runner("development_image", "stable-publish", RELEASE_VERSION=STABLE, **changes)
    assert result.returncode != 0
    assert not (tmp_path / "pushed").exists() and not (tmp_path / "promoted").exists()


@pytest.mark.parametrize("changes", [
    {"PUSH_STATUS": "1"}, {"PUSH_DIGEST": "invalid"}, {"AFTER_PUSH_DIGEST": LATEST}, {"PULL_STATUS": "1"},
    {"INSPECT_STATUS": "1"}, {"ACTUAL_ID": LATEST}, {"REPORT_CODE": "0"},
    {"AFTER_SMOKE_DIGEST": LATEST}, {"AFTER_SMOKE_LATEST": DIGEST},
    {"LATEST_PUSH_STATUS": "1"},
])
def test_StablePromotionStopsOnFailedVerification(runner, tmp_path, changes):
    result = runner("development_image", "stable-publish", RELEASE_VERSION=STABLE, **changes)
    assert result.returncode != 0
    assert not (tmp_path / "promoted").exists(), "A failure still wrote latest"


@pytest.mark.parametrize("changes", [{"PROMOTED_DIGEST": LATEST}, {"PROMOTED_LATEST": LATEST}])
def test_StableVerifiesBothPublishedTags(runner, tmp_path, changes):
    result = runner("development_image", "stable-publish", RELEASE_VERSION=STABLE, **changes)
    assert (tmp_path / "promoted").is_file() and result.returncode != 0


def test_DevelopmentReceipt(tmp_path, monkeypatch):
    """Bind the development build without relaxing the stable version or source checks."""

    monkeypatch.chdir(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    image = tmp_path / "release-image.tar"
    image.write_bytes(b"image")
    (dist / f"tksbrokerapi-{VERSION}-py3-none-any.whl").write_bytes(b"wheel")
    (dist / f"tksbrokerapi-{VERSION}.tar.gz").write_bytes(b"sdist")
    script = str(SCRIPTS / "release_receipt.py")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "summary")
    monkeypatch.setenv("GITHUB_OUTPUT", "outputs")
    monkeypatch.setenv("RELEASE_VERSION", VERSION)
    monkeypatch.setattr(sys, "argv", [script, "record", str(image)])

    with pytest.raises(ValueError, match="stable"):
        runpy.run_path(script, run_name="__main__")

    sys.argv.append("--development")
    runpy.run_path(script, run_name="__main__")
    monkeypatch.setenv("EXPECTED_RECEIPT", Path("outputs").read_text().strip().removeprefix("receipt="))
    sys.argv[1] = "verify"
    runpy.run_path(script, run_name="__main__")
    image.write_bytes(b"different")

    with pytest.raises(ValueError, match="differ"):
        runpy.run_path(script, run_name="__main__")

    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")

    with pytest.raises(ValueError, match="from develop"):
        runpy.run_path(script, run_name="__main__")
