"""Check both public entry points against one independent account directory."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from tinvest_fixtures import ACCOUNT, AccountList, Payload, Record

from tksbrokerapi.account_discovery import AccountSelectionError, SelectionStatus
from tksbrokerapi.domain.money import Money
from tksbrokerapi.TKSBrokerAPI import Main, TinkoffBrokerServer, TInvest

_SELECTED = ACCOUNT["accountId"]
_OTHER = "another-account"


class _Strategy(TinkoffBrokerServer):
    """Check that the legacy robot still receives a raw portfolio."""

    def Units(self) -> Decimal:
        """Read the recorded share quantity using the legacy public method."""

        rows = self.RequestPortfolio()["positions"]
        holding = next(row for row in rows if row.get("instrumentUid") == "fixture-security")
        amount = holding["quantity"]

        return Decimal(amount["units"]) + Decimal(amount["nano"]).scaleb(-9)


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("visible", "requested", "selection", "code"), [
    ((), None, SelectionStatus.UNAVAILABLE, 6),
    ((_SELECTED,), None, SelectionStatus.SELECTED_AUTOMATIC, 0),
    ((_SELECTED,), _OTHER, SelectionStatus.UNAVAILABLE, 6),
    ((_SELECTED, _OTHER), None, SelectionStatus.SELECTION_REQUIRED, 6),
    ((_OTHER, _SELECTED), _SELECTED, SelectionStatus.SELECTED_EXPLICIT, 0),
    ((_SELECTED, _SELECTED), None, SelectionStatus.UNVERIFIED, 68),
])
def test_OneDirectoryAcrossPublicClients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: bool,
    visible: tuple[str, ...], requested: str | None, selection: SelectionStatus, code: int,
) -> None:
    """Compare the facade, legacy subclass and one-shot CLI without prompting or contacting a broker."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.setenv("TKS_API_TOKEN", "fixture-live")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture-sandbox")
    stdin = Mock()
    monkeypatch.setattr(sys, "stdin", stdin)

    for cache in ("dump.json", "dump.sandbox.json"):
        Path(cache).write_text('{"Shares":{"DEMO":{"ticker":"DEMO","figi":"FIXTURE","lot":1}}}', encoding="utf-8")

    allowed = code == 0
    directory = AccountList(*visible)
    reads = Record(monkeypatch, Payload("GetPortfolio"), directory=directory)

    limits = {"money": [{"currency": "rub", "units": "88", "nano": 250000000}], "blocked": [], "blockedGuarantee": []}
    withdrawals = []

    with TInvest(sandbox=sandbox, accountId=requested) as client:
        if allowed:
            snapshot = client.ReadPortfolio()
            assert snapshot.account.account_id == _SELECTED, "The facade selected a different account"
            assert snapshot.positions[0].quantity == Decimal(30), "Expected share units"
            strategy = _Strategy(accountId=_SELECTED, sandbox=sandbox)
            assert strategy.Units() == snapshot.positions[0].quantity, "The legacy robot lost share units"
            withdrawals = Record(monkeypatch, limits, directory=directory)
            available = client.ReadWithdrawLimits().available
            assert available == (Money("88.25", "RUB"),), "The facade changed the available amount"

        else:
            with pytest.raises(AccountSelectionError):
                client.ReadPortfolio()

        assert client.Selection is not None and client.Selection.status is selection, "Unexpected selection"

    cli = Record(monkeypatch, limits, directory=directory)
    args = ["tksbrokerapi", "--limits", "--output", "check.md"]

    if sandbox:
        args.append("--sandbox")

    if requested is not None:
        args.extend(["--account-id", requested])

    monkeypatch.setattr(sys, "argv", args)

    with pytest.raises(SystemExit) as result:
        Main()

    assert result.value.code == code, "Unexpected account selection exit code"
    directory_rpc = "UsersService/GetAccounts"
    portfolio_rpc = "SandboxService/GetSandboxPortfolio" if sandbox else "OperationsService/GetPortfolio"
    limits_rpc = "SandboxService/GetSandboxWithdrawLimits" if sandbox else "OperationsService/GetWithdrawLimits"
    expected_reads = [directory_rpc, portfolio_rpc, "OperationsService/GetPortfolio"] if allowed else [directory_rpc]
    expected_cli = [directory_rpc, "OperationsService/GetWithdrawLimits"] if allowed else [directory_rpc]
    routes = expected_reads + ([limits_rpc] if allowed else []) + expected_cli
    assert Path("check.md").exists() is allowed, "The export must follow the selection decision"
    expected_token = "fixture-sandbox" if sandbox else "fixture-live"
    host = "sandbox-invest-public-api.tbank.ru" if sandbox else "invest-public-api.tbank.ru"

    for request, route in zip([*reads, *withdrawals, *cli], routes, strict=True):
        assert request.method == "POST", "Unexpected HTTP method"
        assert request.url == f"https://{host}/rest/tinkoff.public.invest.api.contract.v1.{route}", "Unexpected RPC"
        assert request.headers["Authorization"] == f"Bearer {expected_token}", "Cross-mode token lookup"
        discovery = route == directory_rpc
        expected = {"status": "ACCOUNT_STATUS_ALL"} if discovery else ACCOUNT
        assert json.loads(request.body or b"{}") == expected, "Unexpected discovery filter or account ID"

    if allowed:
        report = Path("check.md").read_text(encoding="utf-8")
        assert f"* **Account ID:** [{_SELECTED}]" in report.splitlines() and _OTHER not in report, "Wrong report account"
        heading, *rows = [
            tuple(cell.strip() for cell in line.strip("|").split("|"))
            for line in report.splitlines() if line.startswith("|")
        ]
        currency = f"[{available[0].currency.lower()}]"
        row, = [line for line in rows if line[0] == currency]
        column = heading.index("Available for withdrawal")
        assert row[column] == f"{available[0].amount:.2f}", "Wrong available withdrawal amount"

    stdin.read.assert_not_called()
    stdin.readline.assert_not_called()
