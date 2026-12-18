"""Exercise the release checks with synthetic PyPI and pip responses."""

import hashlib
import io
import json
import runpy
import subprocess
import sys
import time
import urllib.request
import venv
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "check_development_pypi.py"
VERSION = "2.0.dev333"
ENDPOINT = f"https://pypi.org/pypi/tksbrokerapi/{VERSION}/json"
WHEEL = f"tksbrokerapi-{VERSION}-py3-none-any.whl"
SOURCE = f"tksbrokerapi-{VERSION}.tar.gz"
METADATA = {"name": "tksbrokerapi", "version": VERSION}
STABLE = "2.0.1"
STABLE_ENDPOINT = f"https://pypi.org/pypi/tksbrokerapi/{STABLE}/json"
STABLE_WHEEL = f"tksbrokerapi-{STABLE}-py3-none-any.whl"
STABLE_SOURCE = f"tksbrokerapi-{STABLE}.tar.gz"


def Response(*names, version=VERSION):
    """Serve the specified visible files with checksums from the synthetic build."""

    rows = [{"filename": name, "digests": {"sha256": hashlib.sha256(name.encode()).hexdigest()}, "yanked": False}
            for name in names]
    data = io.BytesIO(json.dumps({"info": {**METADATA, "version": version}, "urls": rows}).encode())
    data.url = f"https://pypi.org/pypi/tksbrokerapi/{version}/json"
    data.status = 200

    return data


@pytest.fixture
def check(tmp_path, monkeypatch, request):
    """Run the actual script without network access, package downloads or external commands."""

    monkeypatch.chdir(tmp_path)
    version = getattr(request, "param", VERSION)
    monkeypatch.setenv("RELEASE_VERSION", version)
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://invalid.local")
    Path("dist").mkdir()

    for name in (f"tksbrokerapi-{version}-py3-none-any.whl", f"tksbrokerapi-{version}.tar.gz"):
        Path("dist", name).write_bytes(name.encode())

    http = Mock()
    sleep = Mock()
    commands = Mock()
    monkeypatch.setattr(urllib.request, "urlopen", http)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(venv, "create", Mock())
    monkeypatch.setattr(subprocess, "run", commands)

    def Run(action, *replies):
        """Replay the supplied responses in order, failing on any unexpected request."""

        http.side_effect = replies
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), action])
        runpy.run_path(str(SCRIPT), run_name="__main__")

    return Run, http, sleep, commands


def test_Preflight(check):
    """Accept an exact 404 with no installation or registry write."""

    run, request, sleep, commands = check
    run("preflight", HTTPError(ENDPOINT, 404, "absent", {}, None))
    request.assert_called_once_with(ENDPOINT, timeout=10)
    sleep.assert_not_called()
    commands.assert_not_called()


@pytest.mark.parametrize("reply", [
    HTTPError(ENDPOINT, 503, "unavailable", {}, None),
    HTTPError("https://invalid.local", 404, "redirect", {}, None),
    Response(WHEEL),
])
def test_IndeterminateOrOccupied(check, reply):
    """Existing versions and ambiguous failures cannot authorize an upload."""

    run, _, _, commands = check

    with pytest.raises((HTTPError, ValueError)):
        run("preflight", reply)

    commands.assert_not_called()


@pytest.mark.parametrize("action", ["preflight", "verify"])
@pytest.mark.parametrize("version", ["2.0.333", "2.1.dev333", "2.0.dev0333", "2.0.dev1/../"])
def test_DevelopmentOnly(check, monkeypatch, version, action):
    """Reject stable versions, incorrect series and malformed paths before network access."""

    run, request, _, _ = check
    monkeypatch.setenv("RELEASE_VERSION", version)

    with pytest.raises(ValueError, match="development version"):
        run(action)

    request.assert_not_called()


@pytest.mark.parametrize("names", [(WHEEL, WHEEL), (WHEEL, SOURCE, "unexpected")])
def test_UnexpectedFiles(check, names):
    """Stop immediately on ambiguous names instead of treating them as publication delay."""

    run, _, sleep, commands = check

    with pytest.raises(ValueError, match="distribution"):
        run("verify", Response(*names))

    sleep.assert_not_called()
    commands.assert_not_called()


def test_HashMismatch(check):
    """A changed archive must prevent pip from starting."""

    run, _, sleep, commands = check
    Path("dist", SOURCE).write_bytes(b"changed")

    with pytest.raises(ValueError, match="mismatched"):
        run("verify", Response(WHEEL, SOURCE))

    sleep.assert_not_called()
    commands.assert_not_called()


def test_BoundedVisibility(check):
    """Persistent partial visibility must exhaust a finite read budget."""

    run, request, sleep, commands = check

    with pytest.raises(TimeoutError):
        run("verify", *(Response(WHEEL) for _ in range(12)))

    assert request.call_count == 12 and sleep.call_count == 11, "Unexpected polling budget"
    commands.assert_not_called()


@pytest.mark.parametrize("fault", [None, "host", "digest", "version", "help"])
def test_InstalledWheel(check, fault):
    """Require public wheel provenance and successful package and CLI checks after propagation."""

    run, request, sleep, commands = check

    def Execute(args, *, check, cwd, env, **kwargs):
        """Generate pip's report in the fresh installation directory and simulate CLI startup."""

        assert cwd != Path.cwd() and check and "PIP_EXTRA_INDEX_URL" not in env, "Leaked checkout or index settings"

        if "install" in args:
            assert f"tksbrokerapi=={VERSION}" in args and "--no-cache-dir" in args, "Expected exact uncached install"
            assert args[args.index("--index-url") + 1] == "https://pypi.org/simple", "Expected public PyPI"
            host = "invalid.local" if fault == "host" else "files.pythonhosted.org"
            digest = "0" * 64 if fault == "digest" else hashlib.sha256(WHEEL.encode()).hexdigest()
            download = {"url": f"https://{host}/{WHEEL}", "archive_info": {"hashes": {"sha256": digest}}}
            report = {"install": [{"metadata": METADATA, "download_info": download}]}
            args[args.index("--report") + 1].write_text(json.dumps(report), encoding="utf-8")

        return Mock(stdout="" if args[-1] == f"--{fault}" else f"v{VERSION}\n--sandbox", stderr="")

    commands.side_effect = Execute
    replies = HTTPError(ENDPOINT, 404, "absent", {}, None), Response(WHEEL), Response(WHEEL, SOURCE)

    if fault:
        with pytest.raises((ValueError, RuntimeError), match="wheel|CLI"):
            run("verify", *replies)

    else:
        run("verify", *replies)
        assert request.call_count == 3 and sleep.call_count == 2, "Incomplete visibility was ignored"
        assert [call.args[0][-1] for call in commands.call_args_list] == [
            f"tksbrokerapi=={VERSION}", "check", "--version", "--help",
        ], "Missing install, package or startup check"


@pytest.mark.parametrize("check", [STABLE], indirect=True)
@pytest.mark.parametrize("occupied", [False, True])
def test_StablePreflight(check, occupied):
    """Require an absent numeric release before publishing the local pair."""

    run, request, sleep, commands = check
    if occupied:
        with pytest.raises(ValueError, match="stable version already exists"):
            run("stable-preflight", Response(STABLE_WHEEL, version=STABLE))
    else:
        run("stable-preflight", HTTPError(STABLE_ENDPOINT, 404, "absent", {}, None))

    request.assert_called_once_with(STABLE_ENDPOINT, timeout=10)
    sleep.assert_not_called()
    commands.assert_not_called()


@pytest.mark.parametrize("action", ["stable-preflight", "stable-verify"])
@pytest.mark.parametrize("version", [VERSION, "2.0.1rc1", "2.0.1+build", "2.0", "2.0.1/../", "２.０.１"])
def test_StableOnly(check, monkeypatch, version, action):
    """Reject nonnumeric versions before looking up or installing a release."""

    run, request, _, commands = check
    monkeypatch.setenv("RELEASE_VERSION", version)
    with pytest.raises(ValueError, match="stable, numeric release version"):
        run(action)

    request.assert_not_called()
    commands.assert_not_called()


@pytest.mark.parametrize("check", [STABLE], indirect=True)
def test_StableRequiresExactlyTheLocalPair(check):
    """Reject an incomplete local stable distribution before contacting PyPI."""

    run, request, _, commands = check
    Path("dist", STABLE_SOURCE).unlink()
    for action in ("stable-preflight", "stable-verify"):
        with pytest.raises(ValueError, match="stable wheel and sdist"):
            run(action)

    request.assert_not_called()
    commands.assert_not_called()


@pytest.mark.parametrize("check", [STABLE], indirect=True)
@pytest.mark.parametrize("changed", [None, STABLE_WHEEL, STABLE_SOURCE])
def test_StableVerificationChecksBothHashesWithoutInstallation(check, changed):
    """Verify the complete published pair and leave installation to the independent matrix."""

    run, request, sleep, commands = check
    published = Response(STABLE_WHEEL, STABLE_SOURCE, version=STABLE)
    if changed is None:
        run("stable-verify", Response(STABLE_WHEEL, version=STABLE), published)
        assert request.call_count == 2
        sleep.assert_called_once_with(5)
    else:
        Path("dist", changed).write_bytes(b"changed")
        with pytest.raises(ValueError, match="mismatched distribution"):
            run("stable-verify", published)
        sleep.assert_not_called()

    request.assert_called_with(STABLE_ENDPOINT, timeout=10)
    venv.create.assert_not_called()
    commands.assert_not_called()
