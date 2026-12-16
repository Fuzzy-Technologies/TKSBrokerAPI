"""Check both public entry points against one independent account directory."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from tinvest_fixtures import ACCOUNT, AccountList, Payload, Record

from tksbrokerapi.account_discovery import AccountSelectionError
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
@pytest.mark.parametrize(("visible", "requested", "allowed"), [
    ((), None, False),
    ((_SELECTED,), None, True),
    ((_SELECTED,), _OTHER, False),
    ((_SELECTED, _OTHER), None, False),
    ((_OTHER, _SELECTED), _SELECTED, True),
    ((_SELECTED, _SELECTED), None, False),
])
def test_OneDirectoryAcrossPublicClients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: bool,
    visible: tuple[str, ...], requested: str | None, allowed: bool,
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

    directory = AccountList(*visible)
    reads = Record(monkeypatch, Payload("GetPortfolio"), directory=directory)

    with TInvest(sandbox=sandbox, accountId=requested) as client:
        if allowed:
            snapshot = client.ReadPortfolio()
            assert snapshot.account.account_id == _SELECTED, "The facade selected a different account"
            assert snapshot.positions[0].quantity == Decimal(30), "Expected share units"

        else:
            with pytest.raises(AccountSelectionError):
                client.ReadPortfolio()

    if allowed:
        strategy = _Strategy(accountId=_SELECTED, sandbox=sandbox)
        assert strategy.Units() == snapshot.positions[0].quantity, "The legacy robot lost share units"

    limits = {"money": [{"currency": "rub", "units": "88", "nano": 250000000}], "blocked": [], "blockedGuarantee": []}
    cli = Record(monkeypatch, limits, directory=directory)
    args = ["tksbrokerapi", "--limits", "--output", "check.md"]

    if sandbox:
        args.append("--sandbox")

    if requested is not None:
        args.extend(["--account-id", requested])

    monkeypatch.setattr(sys, "argv", args)

    with pytest.raises(SystemExit) as result:
        Main()

    assert (result.value.code == 0) is allowed, "CLI and Python disagreed on account eligibility"
    assert len(reads) == (3 if allowed else 1), "Unexpected portfolio or legacy request"
    assert len(cli) == (2 if allowed else 1), "Unexpected limits request"
    assert Path("check.md").exists() is allowed, "The export must follow the selection decision"
    expected_token = "fixture-sandbox" if sandbox else "fixture-live"
    host = "sandbox-invest-public-api.tbank.ru" if sandbox else "invest-public-api.tbank.ru"

    for request in [*reads, *cli]:
        assert (request.url or "").startswith(f"https://{host}/rest/"), "Selected environment changed"
        assert request.headers["Authorization"] == f"Bearer {expected_token}", "Cross-mode token lookup"
        discovery = (request.url or "").endswith("UsersService/GetAccounts")
        expected = {"status": "ACCOUNT_STATUS_ALL"} if discovery else ACCOUNT
        assert json.loads(request.body or b"{}") == expected, "Unexpected discovery filter or account ID"

    if allowed:
        report = Path("check.md").read_text(encoding="utf-8")
        assert _SELECTED in report and _OTHER not in report and "88.25" in report, "Wrong limits export"

    stdin.read.assert_not_called()
    stdin.readline.assert_not_called()
