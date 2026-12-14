"""Exercise the development release checks with synthetic PyPI and pip responses."""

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


def Response(*names):
    """Serve the specified visible files with checksums from the synthetic build."""

    rows = [{"filename": name, "digests": {"sha256": hashlib.sha256(name.encode()).hexdigest()}, "yanked": False}
            for name in names]
    data = io.BytesIO(json.dumps({"info": METADATA, "urls": rows}).encode())
    data.url = ENDPOINT
    data.status = 200

    return data


@pytest.fixture
def check(tmp_path, monkeypatch):
    """Run the actual script without network access, package downloads or external commands."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELEASE_VERSION", VERSION)
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://invalid.local")
    Path("dist").mkdir()

    for name in (WHEEL, SOURCE):
        Path("dist", name).write_bytes(name.encode())

    request = Mock()
    sleep = Mock()
    commands = Mock()
    monkeypatch.setattr(urllib.request, "urlopen", request)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(venv, "create", Mock())
    monkeypatch.setattr(subprocess, "run", commands)

    def Run(action, *replies):
        """Replay the supplied responses in order, failing on any unexpected request."""

        request.side_effect = replies
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), action])
        runpy.run_path(str(SCRIPT), run_name="__main__")

    return Run, request, sleep, commands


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


@pytest.mark.parametrize("version", ["2.0.333", "2.1.dev333", "2.0.dev0333", "2.0.dev1/../"])
def test_DevelopmentOnly(check, monkeypatch, version):
    """Reject stable versions, incorrect series and malformed paths before network access."""

    run, request, _, _ = check
    monkeypatch.setenv("RELEASE_VERSION", version)

    with pytest.raises(ValueError, match="development version"):
        run("preflight")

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
