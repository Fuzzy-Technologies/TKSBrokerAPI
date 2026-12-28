"""Verify report redaction and issue deduplication without installing the broker client."""

import json
import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"
VERSION = "2.0.391"
NEXT_VERSION = "2.0.392"
FAILURE = "cli.price"
PRIVATE = "fixture-provider-account-token-unknown-details"
REPO = "Fuzzy-Technologies/TKSBrokerAPI"


@pytest.fixture(name="reporting")
def _Reporting(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Use the CI reporting code with no package or transport dependencies."""

    monkeypatch.syspath_prepend(str(SCRIPTS))

    return import_module("functional.reporting")


def test_ReportKeepsExecutedFailedAndSkippedChecksSeparate(reporting: ModuleType, capsys: pytest.CaptureFixture) -> None:
    """Record public status and preserve a private failure only for the in-process caller."""

    report = reporting.Report(("cli.version", "cli.buy", FAILURE, "cli.sell"), VERSION, "stable")
    report.Run("cli.version", lambda: VERSION)
    report.Skip("cli.buy", "market-closed")
    error = RuntimeError(PRIVATE)

    def Fail() -> None:
        """Simulate a provider diagnostic and exception behind the report boundary."""

        print(PRIVATE)
        raise error

    with pytest.raises(RuntimeError) as observed:
        report.Run(FAILURE, Fail)

    assert observed.value is error
    data = report.Finish()
    statuses = {row["key"]: row["status"] for row in data["rows"]}
    assert statuses == {"cli.version": "PASS", "cli.buy": "SKIP", FAILURE: "FAIL", "cli.sell": "SKIP"}
    assert data["version"] == VERSION and data["mode"] == "stable"
    markdown, html = reporting.Render(data)
    captured = capsys.readouterr()

    for artifact in (json.dumps(data), markdown, html, captured.out, captured.err):
        assert PRIVATE not in artifact, "Private diagnostic escaped the functional report boundary"

    for content in (markdown, html):
        assert all(status in content for status in ("PASS", "FAIL", "SKIP")), "Summary dropped a result category"
        assert all(key in content for key in statuses), "Summary dropped a scenario"

    assert "<html" in html.lower() and "</html>" in html.lower(), "Report is not a self-contained HTML document"
    assert "<script" not in html.lower() and "<link" not in html.lower()


def test_MissingCheckCannotLookLikeAnAuthorizedSkip(reporting: ModuleType) -> None:
    """An omitted case makes an otherwise successful run fail."""

    report = reporting.Report(("cli.version", FAILURE), VERSION, "stable")
    report.Run("cli.version", lambda: VERSION)
    rows = {row["key"]: row for row in report.Finish()["rows"]}
    assert rows[FAILURE]["status"] == "FAIL", "A missing check did not fail the run"


def test_ErrorLogsFailAnOtherwiseSuccessfulCheck(reporting: ModuleType, capsys: pytest.CaptureFixture) -> None:
    """Require explicit control cases to opt in to an expected application diagnostic."""

    report = reporting.Report((FAILURE, "cli.invalid-lots"), VERSION, "stable")

    def LogError() -> str:
        """Emit a private application error even though the action appears to complete."""

        logging.getLogger("TKSBrokerAPI-UniLogger").error(PRIVATE)

        return "apparent success"

    assert report.Run("cli.invalid-lots", LogError, expected_error=True) == "apparent success"

    with pytest.raises(RuntimeError):
        report.Run(FAILURE, LogError)

    data = report.Finish()
    assert {row["key"]: row["status"] for row in data["rows"]} == {FAILURE: "FAIL", "cli.invalid-lots": "PASS"}
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out + captured.err + json.dumps(data)


def test_NestedDiagnosticBelongsOnlyToTheEmittingCheck(reporting: ModuleType) -> None:
    """Keep successful reconciliation separate from a nested command that logged an error."""

    report = reporting.Report(("sdk.cleanup", "cli.close-account"), VERSION, "stable")

    def Close() -> None:
        """Simulate a failing closure command whose diagnostic the outer check resolves."""

        logging.getLogger("TKSBrokerAPI-UniLogger").error(PRIVATE)

    def Reconcile() -> None:
        """Allow the nested command to fail while independently resolving the account."""

        with pytest.raises(RuntimeError):
            report.Run("cli.close-account", Close)

    report.Run("sdk.cleanup", Reconcile)
    statuses = {row["key"]: row["status"] for row in report.Finish()["rows"]}
    assert statuses == {"sdk.cleanup": "PASS", "cli.close-account": "FAIL"}


def test_RejectsArbitrarySkipReason(reporting: ModuleType) -> None:
    """Prevent a user-defined skip note from bypassing the allowlist and spreading private values."""

    report = reporting.Report((FAILURE,), VERSION, "stable")

    with pytest.raises((ValueError, RuntimeError)) as observed:
        report.Skip(FAILURE, PRIVATE)

    assert PRIVATE not in str(observed.value)


class _Issues:
    """Record GitHub operations in memory and provide only authoritative bot identity on creates."""

    def __init__(self) -> None:
        """Begin with an empty issue listing."""

        self.items: list[dict] = []
        self.operations: list[tuple[str, str, dict]] = []

    def Request(self, method: str, path: str, body: dict | None = None) -> Any:
        """Model GET, POST and PATCH without allowing any real GitHub access."""

        if method == "GET":
            assert path == "issues?state=all&per_page=100&page=1"

            return self.items.copy()

        assert body is not None, "A GitHub mutation did not include its issue payload"
        self.operations.append((method, path, body.copy()))

        if method == "POST":
            assert path == "issues"
            item = {**body, "number": len(self.items) + 1, "state": "open", "user": {"login": "github-actions[bot]"}}
            self.items.append(item)

            return item

        assert method == "PATCH" and path.startswith("issues/")
        number = int(path.removeprefix("issues/"))
        item = self.items[number - 1]
        item.update(body)

        return item


def _Result(version: str, mode: str = "stable", status: str = "FAIL") -> dict:
    """Build a sanitized failure document of the same shape as the workflow artifact."""

    return {
        "version": version, "mode": mode, "elapsed": 0.1,
        "rows": [{"key": FAILURE, "status": status, "reason": "", "elapsed": 0.1}],
    }


@pytest.mark.parametrize("runner_os", ["Linux", "Windows"])
def test_ReportsIdentifyTheRunnerPlatform(
    reporting: ModuleType, monkeypatch: pytest.MonkeyPatch, runner_os: str,
) -> None:
    """Use the trusted platform to identify both public reports."""

    monkeypatch.setenv("RUNNER_OS", runner_os)
    markdown, html = reporting.Render(_Result(VERSION))
    assert runner_os in markdown and runner_os in html, "Platform missing from a public checklist"


def test_ReportRejectsAnUntrustedRunnerIdentifier(reporting: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject arbitrary runner values before rendering or reflecting them in diagnostics."""

    monkeypatch.setenv("RUNNER_OS", f"<script>{PRIVATE}</script>")

    with pytest.raises(ValueError) as observed:
        reporting.Render(_Result(VERSION))

    assert PRIVATE not in str(observed.value)


def test_OneIssuePerRegressionAcrossPlatformsVersionsAndReruns(
    reporting: ModuleType, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both runners update the same failing case across releases and ignore a PASS."""

    module = import_module("functional.issues")
    fake = _Issues()
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_SHA", "1" * 40)
    monkeypatch.setenv("RUNNER_OS", "Linux")
    module.Sync(_Result(VERSION), fake.Request)
    assert [method for method, _, _ in fake.operations] == ["POST"]
    assert "<!-- sandbox-functional:stable:cli.price -->" in fake.items[0]["body"]
    assert f"https://github.com/{REPO}/actions/runs/123" in fake.items[0]["body"]
    monkeypatch.setenv("RUNNER_OS", "Windows")
    module.Sync(_Result(VERSION), fake.Request)
    assert len(fake.items) == 1, "A regression present on both runners created duplicate issues"
    operations = len(fake.operations)
    monkeypatch.setenv("GITHUB_RUN_ID", "456")
    monkeypatch.setenv("GITHUB_SHA", "2" * 40)
    module.Sync(_Result(NEXT_VERSION), fake.Request)
    assert [method for method, _, _ in fake.operations[operations:]] == ["PATCH"]
    assert len(fake.items) == 1 and NEXT_VERSION in fake.items[0]["body"]
    module.Sync(_Result(NEXT_VERSION), fake.Request)
    module.Sync(_Result(NEXT_VERSION, status="PASS"), fake.Request)
    assert len(fake.operations) == operations + 1, "A rerun mutated an unchanged issue"
    assert len(fake.items) == 1 and fake.items[0]["state"] == "open"
    assert not any(body.get("state") == "closed" for _, _, body in fake.operations)


def test_ExistingHumanIssueWithTheMarkerIsNeverOverwritten(reporting: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a bot-owned regression marker is eligible for automated updates."""

    module = import_module("functional.issues")
    fake = _Issues()
    fake.items.append({
        "number": 1, "title": "Human issue", "body": "<!-- sandbox-functional:stable:cli.price -->",
        "state": "open", "user": {"login": "fixture-human"},
    })
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_SHA", "1" * 40)
    module.Sync(_Result(VERSION), fake.Request)
    assert [method for method, _, _ in fake.operations] == ["POST"]
    assert fake.items[0]["title"] == "Human issue"


@pytest.mark.parametrize(("invocation", "forbidden"), [("run", "GH_TOKEN"), ("publish", "TKS_SANDBOX_TOKEN")])
def test_RunnerRejectsCredentialsFromTheOtherPhase(
    reporting: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, invocation: str, forbidden: str,
) -> None:
    """Reject mixed credentials before starting either the broker client or the GitHub publisher."""

    daily = import_module("functional.daily")
    run, publish = Mock(), Mock()
    monkeypatch.setattr(daily, "Run", run)
    monkeypatch.setattr(daily, "Publish", publish)
    monkeypatch.setenv("SOURCE", "stable")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv(forbidden, PRIVATE)
    monkeypatch.setattr(sys, "argv", ["daily.py", invocation])
    assert daily.Main() == 2
    run.assert_not_called()
    publish.assert_not_called()


@pytest.mark.parametrize("invocation", ["run", "publish"])
@pytest.mark.parametrize(("platform", "runner_os"), [("linux", "Windows"), ("win32", "Linux"), ("darwin", "macOS")])
def test_RunnerRejectsMismatchedOrUnsupportedPlatforms(
    reporting: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    invocation: str, platform: str, runner_os: str,
) -> None:
    """Do not invoke either phase when the hosted OS is unsupported or mismatches Python."""

    daily = import_module("functional.daily")
    run, publish = Mock(), Mock()
    monkeypatch.setattr(daily, "Run", run)
    monkeypatch.setattr(daily, "Publish", publish)
    monkeypatch.setenv("SOURCE", "stable")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("RUNNER_OS", runner_os)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("TKS_SANDBOX_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["daily.py", invocation])

    with monkeypatch.context() as native:
        native.setattr(sys, "platform", platform)
        assert daily.Main() == 2

    run.assert_not_called()
    publish.assert_not_called()


def test_PrivateRunnerDiscardsCommandOutputAndFiles(
    reporting: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """Run the production orchestration around synthetic scenarios without a credential or socket."""

    daily = import_module("functional.daily")
    package = import_module("functional")
    monkeypatch.setattr(daily, "Installed", lambda root, mode: VERSION)
    umask = Mock()
    monkeypatch.setattr(daily.os, "umask", umask)
    monkeypatch.delenv("RUNNER_OS", raising=False)
    monkeypatch.setenv("FUNCTIONAL_RUN", "sandbox")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", PRIVATE)

    @contextmanager
    def Sandbox(report: Any) -> Any:
        """Write simulated private SDK output both before and after the scenario."""

        print(PRIVATE)
        yield object()
        print(PRIVATE, file=sys.stderr)

    def Exercise(scope: object, report: Any) -> None:
        """Produce a private command report that must be deleted on exit."""

        Path("private.md").write_text(PRIVATE, encoding="utf-8")
        report.Run(FAILURE, lambda: None)

    monkeypatch.setattr(package, "guard", SimpleNamespace(Sandbox=Sandbox), raising=False)
    monkeypatch.setattr(package, "scenarios", SimpleNamespace(
        Planned=lambda: (FAILURE,), CheckCoverage=lambda: None, Exercise=Exercise, Coverage=lambda: {FAILURE: ("--price",)},
    ), raising=False)
    daily.Run(tmp_path, "stable")
    assert {path.name for path in tmp_path.iterdir()} == {"functional.json"}
    serialized = (tmp_path / "functional.json").read_text(encoding="utf-8")
    output = capsys.readouterr()
    assert PRIVATE not in serialized + output.out + output.err
    assert {row["key"]: row["status"] for row in json.loads(serialized)["rows"]} == {
        "ci.coverage": "PASS", FAILURE: "PASS",
    }
    umask.assert_called_once_with(0o077)


def test_StandalonePublishReportsInstallationFailureWithoutPackageOrCredentials(tmp_path: Path) -> None:
    """Use the production isolated entry point with no installed client and no issue authentication."""

    summary = tmp_path / "summary.md"
    env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR") if name in os.environ}
    env.update(SOURCE="stable", RUNNER_TEMP=str(tmp_path), GITHUB_STEP_SUMMARY=str(summary), CHECK_OUTCOME="failure")
    runner_os = {"linux": "Linux", "win32": "Windows"}.get(sys.platform)

    if runner_os:
        env["RUNNER_OS"] = runner_os

    result = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-S", str(SCRIPTS / "functional/daily.py"), "publish"], env=env,
        check=False, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1 and result.stdout == result.stderr == ""
    markdown = summary.read_text(encoding="utf-8")
    html = (tmp_path / "sandbox.html").read_text(encoding="utf-8")
    assert all("ci.setup" in artifact and "FAIL" in artifact for artifact in (markdown, html))

    if runner_os:
        assert runner_os in markdown and runner_os in html
