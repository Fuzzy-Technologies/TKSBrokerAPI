"""Rehearse account preflight and retention using synthetic job facts and in-memory probes."""

from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from .access import CheckManualRead, CheckRemoval, Identity, ManualRun, Result

_ID = Identity("t-invest", "live", "synthetic-approved")
_RUN = ManualRun("workflow_dispatch", "refs/heads/master", "a" * 40, "a" * 40, True, "live-read-only", "environment", "read-only")
_OPEN = {
    "id": _ID.account_id,
    "name": "common-display-alias",
    "status": "ACCOUNT_STATUS_OPEN",
    "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
}


@pytest.fixture
def probe():
    """Expose only the two read operations, with no endpoint or credentials."""

    fixture = Mock(spec_set=["identity", "revision", "GetAccounts", "GetPortfolio"])
    fixture.identity = _ID
    fixture.revision = 1
    fixture.GetAccounts.return_value = {"accounts": [_OPEN.copy()]}
    fixture.GetPortfolio.return_value = {"accountId": _ID.account_id, "positions": []}

    return fixture


@pytest.mark.parametrize("changes", [
    {"event": "pull_request"}, {"event": "pull_request_target"}, {"event": "schedule"},
    {"ref": "refs/pull/42/head"}, {"ref": "refs/heads/feature/draft"}, {"checkout_sha": "b" * 40},
    {"reviewed_sha": "develop", "checkout_sha": "develop"}, {"reviewed_sha": "a" * 7, "checkout_sha": "a" * 7},
    {"owner_approved": False}, {"owner_approved": "true"}, {"environment": "sandbox"},
    {"credential_access": "trading"}, {"credential_access": "unknown"},
    {"secret_source": "repository"}, {"secret_source": "organization"}, {"secret_source": "input"},
])
def test_UntrustedJobStopsBeforeAccess(probe, changes):
    """Reject unreviewed sources and credentials outside the dedicated manual environment."""

    result = CheckManualRead(replace(_RUN, **changes), _ID, probe)

    assert result is Result.JOB, "Untrusted dispatch metadata passed the access gate."
    assert probe.method_calls == [], "Untrusted job metadata permitted a broker read."


@pytest.mark.parametrize("identity", [
    None,
    replace(_ID, environment="sandbox"),
    replace(_ID, provider="other"),
    replace(_ID, account_id="stale-account"),
    replace(_ID, account_id=_OPEN["name"]),
])
def test_IdentityCannotBeReplacedByAnAlias(probe, identity):
    """An ambiguous alias, stale mapping or equal raw ID in another provider is not authorization."""

    probe.identity = identity

    assert CheckManualRead(_RUN, _ID, probe) is Result.SCOPE, "The selected immutable identity was not validated."
    assert probe.method_calls == [], "The wrong provider, environment or account reached the preflight."


@pytest.mark.parametrize("identity", [
    replace(_ID, environment="sandbox"),
    replace(_ID, provider="other"),
    replace(_ID, account_id=""),
    replace(_ID, account_id=" padded "),
])
def test_InvalidApprovalCannotEnableAnotherSession(probe, identity):
    """The manual live policy remains scoped even if the selected session matches an invalid grant."""

    probe.identity = identity

    assert CheckManualRead(_RUN, identity, probe) is Result.SCOPE, "The policy switched environments or providers."
    assert probe.method_calls == [], "An invalid account grant allowed a broker request."


@pytest.mark.parametrize(("response", "outcome"), [
    (None, Result.ACCOUNTS), ({}, Result.ACCOUNTS), ({"accounts": None}, Result.ACCOUNTS),
    ({"accounts": []}, Result.ACCOUNTS), ({"accounts": [None]}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "code": 16}, Result.ACCOUNTS), ({"accounts": [_OPEN], "error": {}}, Result.ACCOUNTS),
    ({"accounts": [_OPEN, _OPEN]}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "accountId": "foreign"}, Result.SCOPE),
    ({"accounts": [dict(_OPEN, accountId="foreign")]}, Result.SCOPE),
    ({"accounts": [dict(_OPEN, error={})]}, Result.ACCOUNTS),
    ({"accounts": [dict(_OPEN, code=0)]}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "nextPageToken": "more"}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "hasNext": True}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "hasNext": 0}, Result.ACCOUNTS),
    ({"accounts": [_OPEN], "nextPageToken": False}, Result.ACCOUNTS),
    ({"accounts": [_OPEN, dict(_OPEN, id="other")]}, Result.ACCOUNTS),
    ({"accounts": [_OPEN, dict(_OPEN, id="former", status="ACCOUNT_STATUS_CLOSED")]}, Result.ACCOUNTS),
    ({"accounts": [dict(_OPEN, id="other")]}, Result.SCOPE),
    ({"accounts": [dict(_OPEN, id=None)]}, Result.SCOPE),
    ({"accounts": [dict(_OPEN, status="ACCOUNT_STATUS_CLOSED")]}, Result.ACCESS),
    ({"accounts": [dict(_OPEN, status=None)]}, Result.ACCESS),
    ({"accounts": [dict(_OPEN, closedDate="2026-01-01T00:00:00Z")]}, Result.ACCESS),
    ({"accounts": [dict(_OPEN, accessLevel="ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")]}, Result.ACCESS),
    ({"accounts": [dict(_OPEN, accessLevel="ACCOUNT_ACCESS_LEVEL_UNSPECIFIED")]}, Result.ACCESS),
    ({"accounts": [dict(_OPEN, accessLevel=None)]}, Result.ACCESS),
])
def test_EntireAccountListMustBeAuthorized(probe, response, outcome):
    """Reject extra, closed, missing, ambiguous or elevated accounts before touching holdings."""

    probe.GetAccounts.return_value = response

    assert CheckManualRead(_RUN, _ID, probe) is outcome, "An account-list failure received the wrong diagnostic."
    probe.GetAccounts.assert_called_once_with(status="ACCOUNT_STATUS_ALL")
    probe.GetPortfolio.assert_not_called()


def test_ScopeChangeDuringAuditStopsPortfolio(probe):
    """An account read cannot authorize a session switched to a same-ID sandbox account."""

    def Switch(*, status):
        """Simulate a mutable connection changing environment after account discovery."""

        probe.identity = replace(_ID, environment="sandbox")

        return {"accounts": [_OPEN]}

    probe.GetAccounts.side_effect = Switch

    assert CheckManualRead(_RUN, _ID, probe) is Result.SCOPE, "The session changed during account discovery."
    probe.GetPortfolio.assert_not_called()


@pytest.mark.parametrize("revision", [None, -1, "1", True, 1.0])
def test_InvalidSessionRevisionStopsDiscovery(probe, revision):
    """An absent, invalid or ambiguous revision cannot establish a trusted session."""

    probe.revision = revision

    assert CheckManualRead(_RUN, _ID, probe) is Result.SCOPE, "An invalid revision authorized a read."
    assert probe.method_calls == [], "An invalid revision reached account discovery."


@pytest.mark.parametrize("method", ["GetAccounts", "GetPortfolio"])
def test_TemporaryRouteChangeInvalidatesRead(probe, method):
    """A same-ID sandbox detour inside one call must invalidate the entire audit."""

    request = getattr(probe, method)

    def ChangeAndRestore(**kwargs):
        """Simulate a trusted counter advancing on both route transitions."""

        probe.identity = replace(_ID, environment="sandbox")
        probe.revision += 1
        response = request.return_value
        probe.identity = _ID
        probe.revision += 1

        return response

    request.side_effect = ChangeAndRestore

    assert CheckManualRead(_RUN, _ID, probe) is Result.SCOPE, "A temporary route change passed the audit."
    probe.GetAccounts.assert_called_once_with(status="ACCOUNT_STATUS_ALL")
    assert probe.GetPortfolio.call_count == int(method == "GetPortfolio"), "A rejected read was followed or retried."


@pytest.mark.parametrize("portfolio", [
    None, {}, {"accountId": _ID.account_id}, {"accountId": "other", "positions": []},
    {"accountId": _ID.account_id, "positions": [], "code": 16},
    {"accountId": _ID.account_id, "positions": [], "hasNext": True},
    {"accountId": _ID.account_id, "positions": [], "hasNext": 0},
    {"accountId": _ID.account_id, "positions": [], "nextPageToken": False},
    {"accountId": _ID.account_id, "positions": [], "nextPageToken": "more"},
    {"accountId": _ID.account_id, "positions": [None]},
    {"accountId": _ID.account_id, "positions": [{"accountId": "other"}]},
    {"accountId": _ID.account_id, "positions": [{"accountId": _ID.account_id}, {"error": "unknown"}]},
])
def test_MismatchedOrIncompletePortfolioCannotPass(probe, portfolio):
    """An empty response or a different account must not be reported as a successful audit."""

    probe.GetPortfolio.return_value = portfolio

    assert CheckManualRead(_RUN, _ID, probe) is Result.PORTFOLIO, "A malformed response passed."
    probe.GetPortfolio.assert_called_once_with(account_id=_ID.account_id)


def test_AccountScopedPositionRows(probe):
    """Unscoped position rows inherit the verified account, while explicit IDs must agree."""

    probe.GetPortfolio.return_value["positions"] = [
        {"figi": "fixture-a"}, {"figi": "fixture-b", "accountId": _ID.account_id},
        {"uid": "same", "instrumentUid": "same"}, {"positionUid": "pool"}, {"instrumentUid": "listing"},
    ]

    assert CheckManualRead(_RUN, _ID, probe) is Result.PASS, "A complete single-account result was rejected"
    probe.GetPortfolio.assert_called_once_with(account_id=_ID.account_id)


@pytest.mark.parametrize("method", ["GetAccounts", "GetPortfolio"])
def test_RejectedPayloadNeverEntersOutput(probe, method, capsys, tmp_path, monkeypatch):
    """No broker body, balance, account ID, exception text or credential enters output or artifacts."""

    monkeypatch.chdir(tmp_path)
    marker = "synthetic-private-marker"
    getattr(probe, method).side_effect = RuntimeError(f"{marker} balance=123.45 account={_ID.account_id}")
    result = CheckManualRead(_RUN, _ID, probe)
    output = capsys.readouterr()

    assert str(result) == "FAIL_TRANSPORT", "The response leaked details or changed the public code."
    assert not output.out and not output.err, "The probe printed private diagnostics."
    assert not list(tmp_path.iterdir()), "The probe retained a local artifact."


def test_ExactScopeIgnoresRenamedAccount(probe):
    """Read once after all scopes pass, without treating a display name as an identifier."""

    probe.GetAccounts.return_value = {"accounts": [dict(_OPEN, name="renamed", closedDate="1970-01-01T00:00:00Z")]}

    assert CheckManualRead(_RUN, _ID, probe) is Result.PASS, "A renamed authorized account was rejected."
    assert probe.method_calls == [
        call.GetAccounts(status="ACCOUNT_STATUS_ALL"), call.GetPortfolio(account_id=_ID.account_id),
    ], "The manual probe must audit every account before exactly one read."


@pytest.mark.parametrize(("statuses", "artifacts", "summary", "expected"), [
    ({1: (200, 404), 2: (200, 404)}, 0, False, Result.PASS),
    ({1: (200, 404)}, 0, False, Result.RETENTION),
    ({1: (200, 404), 2: (404, 404)}, 0, False, Result.RETENTION),
    ({1: (200, 404), 2: (200, 200)}, 0, False, Result.RETENTION),
    ({1: (200, 404), 2: (200, 403)}, 0, False, Result.RETENTION),
    ({1: (200, 404), 2: (200, 404)}, 1, False, Result.RETENTION),
    ({1: (200, 404), 2: (200, 404)}, 0, True, Result.RETENTION),
])
def test_LogRemovalNeedsIndependentEvidence(statuses, artifacts, summary, expected):
    """A missing job or an authorization failure cannot establish log removal."""

    result = CheckRemoval(frozenset({1, 2}), statuses, artifact_count=artifacts, has_summary=summary)

    assert result is expected, "The post-run check accepted incomplete or retained data."
