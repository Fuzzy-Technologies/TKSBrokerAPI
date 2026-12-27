"""Exercise the sandbox lifecycle through the public CLI and compare it with Python offline."""

import json
import os
import sys
from collections.abc import Callable
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from test_sandbox_accounts import (
    FIRST,
    LIST,
    LIVE_ID,
    LIVE_TOKEN,
    NAME,
    OPEN,
    SECOND,
    TOKEN,
    UNNAMED,
    _Calls,
    _Directory,
    _Record,
)
from test_sandbox_close import CLOSE_FIRST
from test_sandbox_pay_in import PAY, POSITIONS, _Positions, _Rub
from tinvest_fixtures import PREFIX

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import UniLogger
from tksbrokerapi._version import __version__

type Command = Callable[..., tuple[str, str]]
type Call = tuple[str, dict[str, object]]

ALTERNATE = "alternate-sandbox-token"
VARIABLES = ("TKS_SANDBOX_TOKEN", "TKS_API_TOKEN", "TKS_ACCOUNT_ID")
LEGACY_LIST: Call = ("UsersService/GetAccounts", {})
REPORT = [
    (route, {"accountId": FIRST}) for route in (
        "OperationsService/GetPortfolio", "OperationsService/GetPositions",
        "OrdersService/GetOrders", "StopOrdersService/GetStopOrders",
    )
]


@pytest.fixture(name="invoke")
def _Command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Command:
    """Run separate command invocations with a local catalogue and isolated console channels."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    WriteCatalogueCache(Path("dump.sandbox.json"))
    stdin = Mock()
    monkeypatch.setattr(sys, "stdin", stdin)

    def Invoke(*args: str) -> tuple[str, str]:
        """Check a real successful parser exit without allowing prompts or environment changes."""

        environment = {key: os.environ.get(key) for key in VARIABLES}
        stdout, stderr = StringIO(), StringIO()
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])
        monkeypatch.setattr(sys, "stdout", stdout)
        monkeypatch.setattr(sys, "stderr", stderr)
        monkeypatch.setattr(UniLogger.streamHandler, "stream", stdout)

        exit_status = pytest.raises(SystemExit, broker.Main)
        output, diagnostics = stdout.getvalue(), stderr.getvalue()
        assert exit_status.value.code == 0, (output, diagnostics)
        assert {key: os.environ.get(key) for key in VARIABLES} == environment
        stdin.read.assert_not_called()
        stdin.readline.assert_not_called()

        for secret in (TOKEN, LIVE_TOKEN, ALTERNATE, LIVE_ID):
            assert secret not in output + diagnostics

        return output, diagnostics

    return Invoke


def _Trace(captured: list[requests.PreparedRequest]) -> list[Call]:
    """Both legacy string bodies and facade byte bodies must target the selected sandbox."""

    result: list[Call] = []

    for request in captured:
        assert request.method == "POST" and request.url and request.url.startswith(PREFIX)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert isinstance(request.body, str | bytes)
        result.append((request.url.removeprefix(PREFIX), json.loads(request.body)))

    return result


@pytest.mark.parametrize("source", ["sandbox", "both", "override"])
def test_CompleteLifecycle(
    monkeypatch: pytest.MonkeyPatch, invoke: Command, source: str, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """List, open two accounts, fund A twice, inspect its real legacy report, close A and retain B."""

    flags = ["--sandbox"]

    if source != "sandbox":
        monkeypatch.setenv("TKS_API_TOKEN", LIVE_TOKEN)
        monkeypatch.setenv("TKS_ACCOUNT_ID", LIVE_ID)

    if source == "override":
        monkeypatch.setenv("TKS_SANDBOX_TOKEN", ALTERNATE)
        flags.extend(["--token", TOKEN])

    opening = "2050-01-02T03:04:05Z"
    empty = _Directory()
    one = _Directory(FIRST, openedDate=opening)
    both = _Directory(FIRST, SECOND, openedDate=opening)
    remaining = _Directory(SECOND, openedDate=opening)
    opens = (empty, {"accountId": FIRST}, one, one, {"accountId": SECOND}, both)
    middle, final = _Rub("100017", 250_000_000), _Rub("102517", 750_000_000)
    deposits = (
        both, _Positions(_Rub("17", 250_000_000)), {"balance": middle}, _Positions(middle),
        both, _Positions(middle), {"balance": final}, _Positions(final),
    )
    portfolio = {
        "positions": [], "totalAmountCurrencies": final, "totalAmountPortfolio": final,
        "totalAmountShares": _Rub("0"), "totalAmountBonds": _Rub("0"), "totalAmountEtf": _Rub("0"),
        "totalAmountFutures": _Rub("0"), "expectedYield": {"units": "0", "nano": 0},
    }
    report: tuple[object, ...] = (
        both, portfolio, _Positions(final) | {"blocked": []}, {"orders": []}, {"stopOrders": []},
    )
    close: tuple[object, ...] = (both, {}, remaining)
    captured = _Record(monkeypatch, empty, *opens, *deposits, *report, *close, remaining)
    initial, errors = invoke(*flags, "--accounts")
    assert "# User accounts" in initial and FIRST not in initial and SECOND not in initial and not errors
    first, errors = invoke(*flags, "--open-account", "--account-name", NAME)
    assert first == f"{FIRST}\n" and not errors
    second, errors = invoke(*flags, "--open-account")
    assert second == f"{SECOND}\n" and not errors
    target = [*flags, "--account-id", first.strip()]
    paid, errors = invoke(*target, "--pay-in", "100000.00")
    assert paid == "100017.25 RUB\n" and not errors
    funded, errors = invoke(*target, "--pay-in", "2500.50")
    assert funded == "102517.75 RUB\n" and not errors
    overview, errors = invoke(*target, "--overview", "--log-file", "overview.log")
    assert FIRST in overview and "102517.75 RUB" in overview and SECOND not in overview and not errors
    closed, errors = invoke(*target, "--close-account", "--confirm-close")
    assert closed == f"Closed sandbox account {FIRST}\n" and not errors
    listed, errors = invoke(*flags, "--accounts", "--log-file", "accounts.log")
    assert SECOND in listed and FIRST not in listed and not errors
    assert SECOND in Path("accounts.md").read_text(encoding="utf-8")
    assert "102517.75 RUB" in Path("overview.md").read_text(encoding="utf-8")

    for path in ("overview.log", "accounts.log"):
        diagnostics = Path(path).read_text(encoding="utf-8") + caplog.text
        assert all(marker not in diagnostics for marker in (FIRST, SECOND, NAME, "102517.75 RUB"))

    for file in tmp_path.iterdir():
        assert all(value.encode() not in file.read_bytes() for value in (TOKEN, LIVE_TOKEN, ALTERNATE, LIVE_ID))

    opening = [LIST, OPEN, LIST, LIST, UNNAMED, LIST]
    funding = [
        LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": _Rub("100000")}), POSITIONS,
        LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": _Rub("2500", 500_000_000)}), POSITIONS,
    ]
    closing = [LIST, CLOSE_FIRST, LIST]
    assert _Trace(captured) == [LEGACY_LIST, *opening, *funding, LIST, *REPORT, *closing, LEGACY_LIST]

    # An independent client must issue the same mutations and return the exact values printed by the CLI.
    python = _Record(monkeypatch, *opens, *deposits, *close, remaining)

    with broker.TInvest(sandbox=True, token=TOKEN) as trader:
        account = trader.OpenSandboxAccount(name=NAME)
        other = trader.OpenSandboxAccount()
        assert (account.account_id, other.account_id) == (first.strip(), second.strip())

        for amount, output in (("100000.00", paid), ("2500.50", funded)):
            receipt = trader.SandboxPayIn(accountId=account.account_id, amount=Decimal(amount))
            value, currency = output.split()
            assert receipt.balance.amount == Decimal(value) and receipt.balance.currency == currency
            assert receipt.delta_matches is True

        trader.CloseSandboxAccount(accountId=account.account_id)
        assert [entry.account for entry in trader.GetAccounts().entries] == [other]

    assert _Calls(python) == [*opening, *funding, *closing, LIST]


def test_WholeBalanceWithTokenOnlyOnCommandLine(monkeypatch: pytest.MonkeyPatch, invoke: Command) -> None:
    """Keep significant integer zeros and exclude the successful result and credentials from debug logs."""

    monkeypatch.delenv("TKS_SANDBOX_TOKEN")
    balance = _Rub("30000000")
    captured = _Record(monkeypatch, _Directory(FIRST), _Positions(_Rub("0")), {"balance": balance}, _Positions(balance))
    output, errors = invoke(
        "--sandbox", f"--token={TOKEN}", f"--account-id={FIRST}", "--pay-in=30000000.00",
        "--log-file", "command.log", "--debug-level", "10",
    )
    assert output == "30000000 RUB\n" and not errors
    assert _Calls(captured) == [LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": balance}), POSITIONS]
    log = Path("command.log").read_text(encoding="utf-8")
    assert all(value not in log for value in (TOKEN, FIRST, NAME, output.strip()))


@pytest.mark.parametrize(("before", "warning"), [
    (_Positions(_Rub("0")), "discrepancy"), (_Positions(), "unverified"),
])
def test_ObservedBalanceWithWarning(
    monkeypatch: pytest.MonkeyPatch, invoke: Command, before: dict[str, object], warning: str,
) -> None:
    """Return the verified broker balance while keeping uncertainty out of machine-readable output."""

    balance = _Rub("3", 1)
    captured = _Record(monkeypatch, _Directory(FIRST), before, {"balance": balance}, _Positions(balance))
    output, diagnostics = invoke("--sandbox", "--account-id", FIRST, "--pay-in", "0.000000001")
    assert output == "3.000000001 RUB\n"
    assert warning in diagnostics.lower() and FIRST not in diagnostics and NAME not in diagnostics
    assert _Calls(captured) == [LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": _Rub("0", 1)}), POSITIONS]


def test_OfflineHelpAndVersion(monkeypatch: pytest.MonkeyPatch, invoke: Command) -> None:
    """Advertise every lifecycle selector without requiring credentials or any network traffic."""

    monkeypatch.delenv("TKS_SANDBOX_TOKEN")
    captured = _Record(monkeypatch)
    version, errors = invoke("--version")
    assert __version__ in version and not errors
    help_text, errors = invoke("--help")
    assert not errors and "TKS_SANDBOX_TOKEN" in help_text

    for flag in ("--sandbox", "--accounts", "--account-id", "--overview", "--open-account", "--account-name",
                 "--pay-in", "--close-account", "--confirm-close"):
        assert flag in help_text

    management, errors = invoke("--sandbox", "--open-account", "-h")
    assert not errors and "--account-name" in management and "--confirm-close" in management
    assert captured == []
