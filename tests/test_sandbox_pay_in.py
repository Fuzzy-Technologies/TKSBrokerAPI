"""Verify explicit, non-replayable sandbox deposits at the prepared HTTP boundary."""

from decimal import Decimal, Inexact, Rounded, localcontext
from typing import Any

import pytest
from test_sandbox_accounts import (
    DETAIL,
    FIRST,
    LIST,
    LIVE_ID,
    LIVE_TOKEN,
    SECOND,
    TOKEN,
    _AssertPrivate,
    _Calls,
    _Directory,
    _Record,
)
from tinvest_fixtures import AccountList

from tksbrokerapi.domain.money import Money
from tksbrokerapi.TKSBrokerAPI import TInvest

POSITIONS = ("SandboxService/GetSandboxPositions", {"accountId": FIRST})
PAY = "SandboxService/SandboxPayIn"
ONE = Decimal(1)
USD = {"currency": "usd", "units": "50", "nano": 0}


def _Rub(units: str, nano: int = 0) -> dict[str, object]:
    """Specify independent REST fixtures directly in signed units and billionths."""

    return {"currency": "rub", "units": units, "nano": nano}


def _Positions(*money: object) -> dict[str, object]:
    """Provide only the scoped positions fields required by the payment."""

    return {"accountId": FIRST, "money": list(money)}


BEFORE = _Positions(_Rub("0"))
AFTER = _Positions(_Rub("1"))
RECEIPT = {"balance": _Rub("1")}
DEPOSIT = (PAY, {"accountId": FIRST, "amount": _Rub("1")})
SEQUENCE = [LIST, POSITIONS, DEPOSIT, POSITIONS]


def test_DepositAcrossFreshClients(monkeypatch: pytest.MonkeyPatch) -> None:
    """Preserve existing cash, holdings, reservations and B through two independent deposits to A."""

    directory = _Directory(FIRST, SECOND)
    existing = {"securities": [{"figi": "fixture-share", "balance": "8", "blocked": "2"}], "blocked": [_Rub("4")]}
    start = _Positions(USD, _Rub("17", 250_000_000)) | existing
    first = _Rub("100017", 250_000_000)
    second = _Rub("102517", 750_000_000)
    middle = _Positions(first, USD) | existing
    captured = _Record(
        monkeypatch, directory, start, {"balance": first}, middle,
        directory, middle, {"balance": second}, _Positions(USD, second) | existing,
    )
    credentials = {"TKS_API_TOKEN": LIVE_TOKEN, "TKS_SANDBOX_TOKEN": TOKEN, "TKS_ACCOUNT_ID": LIVE_ID}

    with TInvest(sandbox=True, environ=credentials) as trader:
        initial = trader.SandboxPayIn(accountId=FIRST, amount=Decimal("100000.00"))
        assert initial.balance == Money("100017.25", "RUB") and initial.delta_matches is True
        assert trader.Selection is None

    with TInvest(sandbox=True, environ=credentials) as fresh:
        result = fresh.SandboxPayIn(accountId=FIRST, amount=Decimal("2500.50"), currency="RUB")
        assert result.balance == Money("102517.75", "RUB") and result.delta_matches is True
        assert fresh.Selection is None

    # This exhaustive trace excludes any account, order or security mutation outside the two deposits.
    assert _Calls(captured) == [
        LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": _Rub("100000")}), POSITIONS,
        LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": {"currency": "rub", "units": "2500", "nano": 500000000}}),
        POSITIONS,
    ]


def test_RepeatDepositWithDifferentBoundPortfolio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refresh cash on each intentional action while retaining the unrelated report binding."""

    directory = _Directory(FIRST, SECOND)
    portfolio: dict[str, list[object]] = {"positions": []}
    read = ("SandboxService/GetSandboxPortfolio", {"accountId": SECOND})
    captured = _Record(
        monkeypatch, directory, portfolio, directory, BEFORE, RECEIPT, AFTER,
        directory, _Positions(_Rub("9")), {"balance": _Rub("10")}, _Positions(_Rub("10")), portfolio,
    )

    with TInvest(sandbox=True, token=TOKEN, accountId=SECOND) as trader:
        bound = trader.ReadPortfolio().account
        assert bound.account_id == SECOND

        for expected in ("1", "10"):
            receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)
            assert receipt.balance == Money(expected, "RUB") and receipt.delta_matches is True

        assert trader.ReadPortfolio().account == bound

    assert _Calls(captured) == [LIST, read, *SEQUENCE, *SEQUENCE, read]


@pytest.mark.parametrize(("amount", "payment", "balance", "total"), [
    ("30000000", _Rub("30000000"), _Rub("30000000", 1), "30000000.000000001"),
    ("29999999.999999999", _Rub("29999999", 999_999_999), _Rub("30000000"), "30000000"),
    ("0.000000001", _Rub("0", 1), _Rub("0", 2), "0.000000002"),
])
def test_ExactPayInBoundaries(
    monkeypatch: pytest.MonkeyPatch, amount: str, payment: dict[str, object], balance: dict[str, object], total: str,
) -> None:
    """Preserve every nano, including a carry, independently of the user's Decimal context."""

    captured = _Record(
        monkeypatch, _Directory(FIRST), _Positions(_Rub("0", 1)), {"balance": balance}, _Positions(balance),
    )

    with localcontext() as context, TInvest(sandbox=True, token=TOKEN) as trader:
        context.prec = 8
        context.traps[Inexact] = context.traps[Rounded] = True
        result = trader.SandboxPayIn(accountId=FIRST, amount=Decimal(amount))
        assert result.balance == Money(total, "RUB") and result.delta_matches is True

    calls = _Calls(captured)
    assert calls == [LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": payment}), POSITIONS]
    encoded = calls[2][1]["amount"]
    assert type(encoded) is dict and type(encoded["nano"]) is int


@pytest.mark.parametrize(("before", "balance", "after", "matches"), [
    (BEFORE, "7", _Positions(_Rub("7")), False),
    (BEFORE, "1", _Positions(_Rub("9")), False),
    (BEFORE, "0", AFTER, False),
    (BEFORE, "7", None, False),
    (_Positions(), "1", _Positions(_Rub("2")), False),
    (_Positions(), "1", AFTER, None),
    (_Positions(USD), "1", AFTER, None),
    ({"accountId": FIRST}, "1", AFTER, None),
    (BEFORE, "1", _Positions(), None),
    (BEFORE, "1", None, None),
    (BEFORE, "1", AFTER | {"accountId": SECOND}, None),
    (BEFORE, "1", AFTER | {"limitsLoadingInProgress": True}, None),
    (BEFORE, "1", AFTER | {"blocked": [_Rub("1")]}, False),
    (BEFORE | {"blocked": [_Rub("2")]}, "1", AFTER | {"blocked": [_Rub("1")]}, False),
    (
        _Positions(_Rub("10")) | {"blocked": [_Rub("2", 1), USD, _Rub("4"), USD]}, "11",
        _Positions(_Rub("11")) | {"blocked": [_Rub("6", 1)]}, True,
    ),
    (
        _Positions(_Rub("10")) | {"blocked": [_Rub("2", 1), _Rub("4")]}, "11",
        _Positions(_Rub("11")) | {"blocked": [_Rub("6")]}, False,
    ),
    (BEFORE, "1", AFTER | {"blocked": [_Rub("0", -1)]}, None),
    (_Positions(_Rub("-2")), "-1", _Positions(_Rub("-1")), True),
    (_Positions(_Rub("-1")), "0", BEFORE, True),
])
def test_ReturnBrokerBalanceWithIndependentEvidence(
    monkeypatch: pytest.MonkeyPatch, before: object, balance: str, after: object, matches: bool | None,
) -> None:
    """A known discrepancy survives missing observations. Absence of RUB never proves a zero balance."""

    captured = _Record(monkeypatch, _Directory(FIRST), before, {"balance": _Rub(balance)}, after)

    with TInvest(sandbox=True, token=TOKEN) as trader:
        result = trader.SandboxPayIn(accountId=FIRST, amount=ONE)
        assert result.balance == Money(balance, "RUB") and result.delta_matches is matches

    assert _Calls(captured) == SEQUENCE


@pytest.mark.parametrize("amount", [
    "0", "-0", "-1", "NaN", "sNaN", "Infinity", "-Infinity", "1.0000000001", "30000000.000000001", "1e999999",
])
def test_RejectInvalidAmountLocally(monkeypatch: pytest.MonkeyPatch, amount: str) -> None:
    """Never round, split or negate a deposit to fit the sandbox limit."""

    captured = _Record(monkeypatch)

    with localcontext() as context, TInvest(sandbox=True, token=TOKEN) as trader:
        context.prec = 8
        context.traps[Inexact] = context.traps[Rounded] = True

        with pytest.raises(ValueError):
            trader.SandboxPayIn(accountId=FIRST, amount=Decimal(amount))

    assert captured == []


@pytest.mark.parametrize(("options", "failure"), [
    ({"amount": ONE}, TypeError),
    ({"accountId": FIRST, "amount": 1.0}, TypeError),
    ({"accountId": FIRST, "amount": 1}, TypeError),
    ({"accountId": FIRST, "amount": "1"}, TypeError),
    ({"accountId": FIRST, "amount": ONE, "currency": "USD"}, ValueError),
    ({"accountId": None, "amount": ONE}, ValueError),
    ({"accountId": "", "amount": ONE}, ValueError),
    ({"accountId": " padded", "amount": ONE}, ValueError),
])
def test_RequireExplicitIdAndRubDecimal(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], failure: type[Exception],
) -> None:
    """A configured account cannot authorize a deposit or relax the input contract."""

    captured = _Record(monkeypatch)

    with TInvest(sandbox=True, token=TOKEN, accountId=FIRST) as trader, pytest.raises(failure):
        trader.SandboxPayIn(**options)

    assert captured == []


def test_LiveModeBlocksPayIn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even a sandbox credential cannot enable a deposit outside explicit sandbox mode."""

    captured = _Record(monkeypatch)
    credentials = {"TKS_SANDBOX_TOKEN": TOKEN, "TKS_API_TOKEN": LIVE_TOKEN}

    with TInvest(sandbox=False, environ=credentials) as trader, pytest.raises(ValueError):
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert captured == []


@pytest.mark.parametrize("directory", [
    None, _Directory(), _Directory(SECOND), _Directory(FIRST, FIRST), AccountList(FIRST),
    _Directory(FIRST, status="ACCOUNT_STATUS_CLOSED"), _Directory(FIRST, accessLevel="ACCOUNT_ACCESS_LEVEL_NO_ACCESS"),
])
def test_RequireCurrentWriteAccess(monkeypatch: pytest.MonkeyPatch, directory: object) -> None:
    """A stale, ambiguous or inaccessible ID cannot authorize even the positions preflight."""

    captured = _Record(monkeypatch, directory)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="verify"):
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert _Calls(captured) == [LIST]


@pytest.mark.parametrize("before", [
    None, {"money": []}, {"accountId": FIRST, "money": None}, BEFORE | {"accountId": SECOND},
    BEFORE | {"limitsLoadingInProgress": True}, _Positions(_Rub("0"), _Rub("1")), _Positions(USD, USD),
    _Positions({"currency": "rub", "units": "1"}), _Positions(_Rub("1", -1)),
    BEFORE | {"blocked": None}, BEFORE | {"securities": [{"message": DETAIL}]},
    BEFORE | {"blocked": [_Rub("0", -1)]}, BEFORE | {"blocked": [USD | {"units": "-5"}]},
])
def test_RejectUnverifiedPositions(monkeypatch: pytest.MonkeyPatch, before: object) -> None:
    """Do not transfer funds against contradictory or malformed preflight evidence."""

    captured = _Record(monkeypatch, _Directory(FIRST), before)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="verify"):
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert _Calls(captured) == [LIST, POSITIONS]


@pytest.mark.parametrize("reply", [
    None, 408, 499, 503, {}, {"message": DETAIL}, {"balance": None}, {"balance": USD},
    {"balance": _Rub("1", -1)}, {"balance": _Rub("1", 1_000_000_000)}, RECEIPT | {"accountId": SECOND},
    b'{"balance":null,"balance":{"currency":"rub","units":"1","nano":0}}',
])
def test_UnknownOutcomeRequiresReconciliation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reply: object,
) -> None:
    """A fresh balance consistent with the deposit cannot prove a lost or contradictory acknowledgment."""

    captured = _Record(monkeypatch, _Directory(FIRST), BEFORE, reply, AFTER)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="unresolved") as failure:
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == SEQUENCE


def test_BrokerRejectionIsFinal(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A definitive refusal must neither trigger a second write nor expose the broker's message."""

    captured = _Record(monkeypatch, _Directory(FIRST), BEFORE, 403)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(RuntimeError, match="rejected") as failure:
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    _AssertPrivate(failure.value, caplog)
    assert _Calls(captured) == [LIST, POSITIONS, DEPOSIT]
