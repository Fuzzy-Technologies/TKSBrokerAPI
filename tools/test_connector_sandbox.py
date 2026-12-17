"""Verify the opt-in sandbox connector runner entirely with local fixtures."""

import importlib.util
import inspect
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/connector_sandbox.py"
WORKFLOW = ROOT / ".github/workflows/connector-sandbox.yml"
SPEC = importlib.util.spec_from_file_location("connector_sandbox", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

ACCOUNT = "sandbox-account-01"
ENVIRONMENT = {
    "TKS_CONNECTOR_PROVIDER": "t-invest",
    "TKS_CONNECTOR_ENVIRONMENT": "sandbox",
    "TKS_CONNECTOR_PROFILE": "portfolio-v1",
    "TKS_SANDBOX_TOKEN": "fixture-token",
    "TKS_SANDBOX_ACCOUNT_ID": ACCOUNT,
}
POSITION = {
    "instrumentUid": "fixture-instrument",
    "figi": "fixture-figi",
    "positionUid": "fixture-position",
    "instrumentType": "share",
    "quantity": {"units": "1", "nano": 0},
    "quantityLots": {"units": "1", "nano": 0},
}


class FixtureTransport:
    """Record one local request and return a selected response."""

    def __init__(self, response: object) -> None:
        """Keep the response and cleanup counters visible to assertions."""

        self.response = response
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Return the fixture without network access."""

        self.calls.append((url, dict(body)))

        if isinstance(self.response, Exception):
            raise self.response

        return self.response  # type: ignore[return-value]

    def Close(self) -> None:
        """Record connector-owned cleanup."""

        self.closed += 1


def OpenFixture(response: object):
    """Create a transport factory and expose whether configuration reached it."""

    transports: list[FixtureTransport] = []

    def Open(config: Any, token: str) -> FixtureTransport:
        """Require the fixed sandbox endpoint and synthetic credential."""

        assert config.endpoint == "https://sandbox-invest-public-api.tbank.ru/rest"
        assert token == "fixture-token"
        transport = FixtureTransport(response)
        transports.append(transport)

        return transport

    return Open, transports


def test_ReadUsesExactSandboxScopeAndSharedAssertions() -> None:
    """Allow one normalized portfolio read after local unsupported-operation rejection."""

    open_transport, transports = OpenFixture({"accountId": ACCOUNT, "positions": [POSITION]})
    runner.Run(ENVIRONMENT, open_transport)

    transport, = transports
    assert transport.calls == [(
        (
            "https://sandbox-invest-public-api.tbank.ru/rest/"
            "tinkoff.public.invest.api.contract.v1.SandboxService/GetSandboxPortfolio"
        ),
        {"accountId": ACCOUNT},
    )]
    assert transport.closed == 1


@pytest.mark.parametrize("name", [
    "TKS_CONNECTOR_PROVIDER",
    "TKS_CONNECTOR_ENVIRONMENT",
    "TKS_CONNECTOR_PROFILE",
    "TKS_SANDBOX_TOKEN",
    "TKS_SANDBOX_ACCOUNT_ID",
])
def test_MissingConfigurationStopsBeforeTransport(name: str) -> None:
    """Reject missing, non-ASCII and whitespace configuration before resolving credentials."""

    for value in ("", " ", "value\n", "v\u0430lue"):
        environment = ENVIRONMENT | {name: value}
        open_transport, transports = OpenFixture({"positions": []})

        with pytest.raises(ValueError):
            runner.Run(environment, open_transport)

        assert transports == []


@pytest.mark.parametrize(("field", "value"), [
    ("TKS_CONNECTOR_PROVIDER", "other"),
    ("TKS_CONNECTOR_ENVIRONMENT", "live"),
    ("TKS_CONNECTOR_PROFILE", "portfolio-v2"),
    ("TKS_SANDBOX_ACCOUNT_ID", "first,second"),
    ("TKS_API_TOKEN", "ambient-token"),
    ("TKS_ACCOUNT_ID", "ambient-account"),
    ("TKS_API_URL", "https://invest-public-api.tbank.ru/rest"),
])
def test_AmbiguousOrLiveConfigurationStopsBeforeTransport(field: str, value: str) -> None:
    """Never infer a profile, account or environment from conflicting settings."""

    open_transport, transports = OpenFixture({"positions": []})

    with pytest.raises(ValueError):
        runner.Run(ENVIRONMENT | {field: value}, open_transport)

    assert transports == []


@pytest.mark.parametrize(("response", "expected"), [
    ({"accountId": "other-account", "positions": []}, ValueError),
    ({"brokerAccountId": "other-account", "positions": []}, ValueError),
    ({}, TypeError),
    ({"positions": {}}, TypeError),
    ({"positions": [], "code": 16}, RuntimeError),
    ({"positions": [], "error": "denied"}, RuntimeError),
    ({"positions": [], "hasNext": True}, ValueError),
    ({"positions": [], "nextPageToken": "more"}, ValueError),
    ({"positions": [], "nextCursor": "more"}, ValueError),
    ({"positions": [POSITION | {"instrumentUid": None, "figi": None}]}, ValueError),
    (TimeoutError("offline fixture"), TimeoutError),
])
def test_InvalidOrIncompleteResponseFailsClosed(response: object, expected: type[Exception]) -> None:
    """Do not turn provider, identity, pagination or transport failures into a pass."""

    open_transport, transports = OpenFixture(response)

    with pytest.raises(expected):
        runner.Run(ENVIRONMENT, open_transport)

    transport, = transports
    assert len(transport.calls) == 1 and transport.closed == 1


def test_CommandOutputIsFixedAndSanitized(monkeypatch, capsys) -> None:
    """Provider failures expose neither supplied markers nor exception diagnostics."""

    marker = "PRIVATE-ACCOUNT-MARKER"

    def Fail(_environment: Mapping[str, str]) -> None:
        raise RuntimeError(marker)

    monkeypatch.setattr(runner, "Run", Fail)

    assert runner.Main() == 1
    output = capsys.readouterr()
    assert output == ("FAIL_CONNECTOR_SANDBOX\n", "")
    assert marker not in output.out + output.err


def test_SuccessOutputIsFixedAndSecretsLeaveAmbientEnvironment(monkeypatch, capsys) -> None:
    """Pass a private snapshot to the runner after removing both ambient secrets."""

    observed: list[dict[str, str]] = []
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "private-token")
    monkeypatch.setenv("TKS_SANDBOX_ACCOUNT_ID", ACCOUNT)

    def Observe(environment: Mapping[str, str]) -> None:
        observed.append(dict(environment))
        assert "TKS_SANDBOX_TOKEN" not in os.environ
        assert "TKS_SANDBOX_ACCOUNT_ID" not in os.environ

    monkeypatch.setattr(runner, "Run", Observe)

    assert runner.Main() == 0
    assert capsys.readouterr() == ("PASS_CONNECTOR_SANDBOX\n", "")
    assert observed[0]["TKS_SANDBOX_TOKEN"] == "private-token"
    assert observed[0]["TKS_SANDBOX_ACCOUNT_ID"] == ACCOUNT


def test_WorkflowIsManualReadOnlyAndLeavesNoEvidenceArtifact() -> None:
    """Keep broker access outside PRs and retain only the fixed run status."""

    workflow = WORKFLOW.read_text(encoding="utf-8")
    source = SCRIPT.read_text(encoding="utf-8")
    forbidden = (
        "pull_request:", "pull_request_target:", "push:", "schedule:", "workflow_call:",
        "upload-artifact", "GITHUB_STEP_SUMMARY", "permissions: write", "publish", "docker",
        "OpenSandboxAccount", "CloseSandboxAccount", "SandboxPayIn", "PostSandboxOrder",
        "PostOrder", "CancelOrder", "ReplaceOrder",
    )

    assert workflow.count("workflow_dispatch:") == 1
    assert "environment: sandbox-integration" in workflow
    assert "contents: read" in workflow
    assert '"$GITHUB_REPOSITORY" == Fuzzy-Technologies/TKSBrokerAPI' in workflow
    assert '"$GITHUB_REF" == refs/heads/develop' in workflow
    assert '"$GITHUB_RUN_ATTEMPT" == 1' in workflow
    assert '"$REVIEWED_SHA" =~ ^[0-9a-f]{40}$' in workflow
    assert '"$REVIEWED_SHA" == "$GITHUB_SHA"' in workflow
    assert workflow.index("request-gate:") < workflow.index("environment: sandbox-integration")
    assert workflow.count("secrets.TKS_SANDBOX_TOKEN") == 1
    assert workflow.count("secrets.TKS_SANDBOX_ACCOUNT_ID") == 1
    assert "tests/contracts/connectors.py" in source
    assert not any(term in workflow + source for term in forbidden)


def test_CheckedTransportHasNoMutationSurface() -> None:
    """Limit the runtime wrapper to the one connector read and cleanup methods."""

    public = {
        name for name, member in inspect.getmembers(runner._CheckedTransport, inspect.isfunction)
        if not name.startswith("_")
    }

    assert public == {"Post", "Close"}


def test_CheckedTransportRejectsEscapedAndRepeatedRequestsBeforeSending() -> None:
    """Reject another route, account or send without delegating the invalid request."""

    endpoint = "https://sandbox-invest-public-api.tbank.ru/rest"
    route = (
        endpoint
        + "/tinkoff.public.invest.api.contract.v1.SandboxService/GetSandboxPortfolio"
    )
    underlying = FixtureTransport({"positions": []})
    checked = runner._CheckedTransport(underlying, endpoint, ACCOUNT)

    with pytest.raises(RuntimeError, match="escaped"):
        checked.Post(
            endpoint + "/tinkoff.public.invest.api.contract.v1.SandboxService/SandboxPayIn",
            {},
        )

    with pytest.raises(RuntimeError, match="escaped"):
        checked.Post(route, {"accountId": "other-account"})

    assert underlying.calls == []
    assert checked.Post(route, {"accountId": ACCOUNT}) == {"positions": []}
    assert len(underlying.calls) == 1

    with pytest.raises(RuntimeError, match="escaped"):
        checked.Post(route, {"accountId": ACCOUNT})

    assert len(underlying.calls) == 1
    checked.Close()
    assert underlying.closed == 1
