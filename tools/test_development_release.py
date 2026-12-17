"""Exercise the actual development dispatch, receipt and Docker commands without registry access."""

import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
SHA = "a" * 40
VERSION = "2.0.dev321"
DIGEST = "sha256:" + "d" * 64
LATEST = "sha256:" + "c" * 64
IDENTITY = "sha256:" + "b" * 64
IMAGE = "tim55667757/tksbrokerapi"


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """Provide deterministic local replacements for every external command."""

    monkeypatch.chdir(tmp_path)
    commands = {
        "gh": 'echo "$DEVELOP_TIP"',
        "curl": """
case "${!#}" in
    *auth.docker.io*) echo '{"token":"fixture"}' ;;
    */latest) printf 'HTTP/2 200\\r\\nDocker-Content-Digest: %s\\r\\n' "$PUBLIC_LATEST" ;;
    */2.0.dev321) printf 'HTTP/2 %s\\r\\nDocker-Content-Digest: %s\\r\\n' "$STATUS" "$DIGEST" ;;
    *) exit 1 ;;
esac
""",
        "docker": """
echo "$*" >> calls
case "$1" in
    image) echo "$ACTUAL_ID" ;;
    push) test "$2" = "tim55667757/tksbrokerapi:2.0.dev321" && touch pushed ;;
    run) if [[ "${!#}" == --version ]]; then
             printf '⚙️ TKSBrokerAPI Platform by Fuzzy Technologies, v%s\\n\\nTechnologies · Knowledge · Science\\n' "$RELEASE_VERSION"
         elif [[ "${!#}" == --help ]]; then
             echo --sandbox
         elif [[ "${!#}" == --invalid-private-input ]]; then
             echo "2 PLATFORM_USAGE Check the command." >&2
             exit 2
         elif [[ "${!#}" == --accounts ]]; then
             echo "5 PLATFORM_CREDENTIALS_MISSING Check the token." >&2
             exit 5
         elif [[ "${!#}" == /missing-snapshot.json ]]; then
             printf '%s' "${REPORT_OUTPUT:-}"
             echo "${REPORT_ERROR:-9 PLATFORM_IO_ERROR Check the file or output stream.}" >&2
             exit "${REPORT_CODE:-9}"
         else
             exit 1
         fi ;;
esac
""",
    }
    commands["curl"] = 'if [[ -f pushed ]]; then STATUS=200; fi\n' + commands["curl"]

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
            STATUS="404",
        )
        env.update(changes)

        return subprocess.run(["bash", SCRIPTS / f"{script}.sh", *args], env=env, capture_output=True, text=True)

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
    assert commands[-7:] == [
        f"pull {IMAGE}@{DIGEST}", f"image inspect --format {{{{.Id}}}} {IMAGE}@{DIGEST}",
        f"run --rm {IMAGE}@{DIGEST} --version", f"run --rm {IMAGE}@{DIGEST} --help",
        f"run --rm --network none {IMAGE}@{DIGEST} overview /missing-snapshot.json",
        f"run --rm --network none {IMAGE}@{DIGEST} --invalid-private-input",
        f"run --rm --network none {IMAGE}@{DIGEST} --sandbox --accounts",
    ], "The post-publication check must run the image downloaded by digest"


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
