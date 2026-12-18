"""Verify the manual CI read boundary with synthetic HTTP responses only."""

import http.client
import json
import runpy
import ssl
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/live_readonly_ci.py"
ACCOUNT = "synthetic-account"
TOKEN = "fixture-secret"
OPEN = {"id": ACCOUNT, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}


@pytest.fixture
def audit(monkeypatch):
    """Intercept the exact HTTP and TLS constructors used by the shared transport."""

    entry = runpy.run_path(str(SCRIPT))["Main"]
    scope = entry.__globals__
    env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", scope["ACCOUNT"]: ACCOUNT,
           scope["TOKEN"]: TOKEN}
    flags = SimpleNamespace(isolated=True, dont_write_bytecode=True)
    scope["sys"] = SimpleNamespace(flags=flags)
    scope["os"] = SimpleNamespace(environ=env, devnull=scope["os"].devnull)
    connection = Mock()
    monkeypatch.setattr(http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(ssl, "create_default_context", Mock())

    return SimpleNamespace(entry=entry, env=env, connection=connection)


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("GITHUB_ACTIONS", "false", "FAIL_PREFLIGHT"), ("GITHUB_EVENT_NAME", "pull_request", "FAIL_PREFLIGHT"),
    ("SSLKEYLOGFILE", "", "FAIL_PREFLIGHT"), ("SSL_CERT_DIR", "", "FAIL_PREFLIGHT"),
    ("TKS_QUALIFICATION_LIVE_ACCOUNT_ID", "", "FAIL_INPUT"),
    ("TKS_QUALIFICATION_LIVE_READ_TOKEN", "", "FAIL_INPUT"),
    ("TKS_QUALIFICATION_LIVE_READ_TOKEN", "header\nprivate", "FAIL_INPUT"),
])
def test_RefuseUnsafeLaunch(audit, field, value, expected):
    """Reject unsafe context and malformed or missing dedicated credentials before transport."""

    audit.env.update({"TKS_API_TOKEN": TOKEN, "TKS_SANDBOX_TOKEN": TOKEN, field: value})
    assert audit.entry() == expected
    audit.connection.assert_not_called()


@pytest.mark.parametrize(("inventory", "portfolio", "expected", "count"), [
    ({"accounts": [OPEN]}, {"accountId": ACCOUNT, "positions": []}, "PASS_LIVE_READ_ONLY", 2),
    ({"accounts": [OPEN, {**OPEN, "id": "extra"}]}, {}, "FAIL_ACCOUNTS", 1),
    ({"accounts": [OPEN], "nextPageToken": "continuation"}, {}, "FAIL_ACCOUNTS", 1),
    ({"accounts": [{**OPEN, "id": "other"}]}, {}, "FAIL_SCOPE", 1),
    ({"accounts": [{**OPEN, "status": "ACCOUNT_STATUS_CLOSED"}]}, {}, "FAIL_ACCESS", 1),
    ({"accounts": [{**OPEN, "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"}]}, {}, "FAIL_ACCESS", 1),
    ({"accounts": [OPEN]}, {"accountId": "other", "positions": []}, "FAIL_PORTFOLIO", 2),
])
def test_ReadOnlyScopeAndRouting(audit, inventory, portfolio, expected, count, capsys):
    """Assert the complete request sequence, account boundary and output suppression."""

    def Reply(body):
        """Return one complete response and simulate private transport diagnostics."""

        print(ACCOUNT)

        return Mock(status=200, length=0, getheader=Mock(return_value=None), read=Mock(return_value=body))

    replies = iter(json.dumps(payload).encode() for payload in (inventory, portfolio))
    audit.connection.return_value.getresponse.side_effect = lambda: Reply(next(replies))
    assert audit.entry() == expected
    assert capsys.readouterr() == ("", "")
    assert [call.args[0] for call in audit.connection.call_args_list] == ["invest-public-api.tbank.ru"] * count
    calls = audit.connection.return_value.request.call_args_list
    expected_routes = ("UsersService/GetAccounts", "OperationsService/GetPortfolio")[:count]
    assert [request.args for request in calls] == [
        ("POST", "/rest/tinkoff.public.invest.api.contract.v1." + route) for route in expected_routes
    ]
    assert [json.loads(request.kwargs["body"]) for request in calls] == [
        {"status": "ACCOUNT_STATUS_ALL"}, {"accountId": ACCOUNT},
    ][:count]
    assert all(request.kwargs["headers"]["Authorization"] == "Bearer " + TOKEN for request in calls)
    assert audit.connection.return_value.close.call_count == count


def test_TransportErrorIsSanitized(audit, capsys):
    """A private exception must stop the run and prevent a retry or portfolio request."""

    audit.connection.return_value.getresponse.side_effect = RuntimeError(f"{TOKEN} {ACCOUNT}")
    assert audit.entry() == "FAIL_READ"
    assert capsys.readouterr() == ("", "")
    audit.connection.assert_called_once()
