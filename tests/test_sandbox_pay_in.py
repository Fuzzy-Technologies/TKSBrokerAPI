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
from test_sandbox_opening_clock import Clock, Record
from tinvest_fixtures import AccountList

from tksbrokerapi.connectors.tinvest import sandbox_pay_in
from tksbrokerapi.connectors.tinvest.sandbox_accounts import SandboxVerificationError
from tksbrokerapi.connectors.tinvest.sandbox_contract import SandboxUnresolved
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
PORTFOLIO = ("SandboxService/GetSandboxPortfolio", {"accountId": FIRST})
PRISTINE = _Positions() | {"blocked": [], "limitsLoadingInProgress": False}
ZERO_NAV = {"accountId": FIRST, "positions": [], "totalAmountPortfolio": _Rub("0"), "totalAmountCurrencies": _Rub("0")}


@pytest.fixture
def pay_clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Make the first-deposit refresh budget deterministic without waiting."""

    clock = Clock()
    monkeypatch.setattr(sandbox_pay_in, "monotonic", clock.Monotonic, raising=False)
    monkeypatch.setattr(sandbox_pay_in, "sleep", clock.Sleep, raising=False)

    return clock


@pytest.mark.parametrize(("blocked", "daily_yield"), [
    ([], {}), ([_Rub("0")], {"currency": "", "units": "0", "nano": 0}),
], ids=["empty", "explicit-zero"])
@pytest.mark.parametrize("delayed", [False, True], ids=["current", "stale-first-read"])
def test_FirstDepositCrossChecksZeroAndConfirmsFreshCash(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, blocked: list[dict[str, object]],
    daily_yield: dict[str, object], delayed: bool,
) -> None:
    """A fresh context can verify a first deposit from scoped empty cash and exact zero NAV."""

    pristine = PRISTINE | {"blocked": blocked}
    balance = _Rub("1", 1)
    deposit = (PAY, {"accountId": FIRST, "amount": balance})
    lag = [pristine] if delayed else []
    funded = _Positions(balance) | {"blocked": blocked, "limitsLoadingInProgress": False}
    portfolio = ZERO_NAV | {"expectedYield": {}, "dailyYield": daily_yield, "dailyYieldRelative": {}}
    calls = Record(monkeypatch, _Directory(FIRST), pristine, portfolio, {"balance": balance}, *lag, funded)

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=Decimal("1.000000001"))
        assert trader.Selection is None, "A deposit must preserve the portfolio selection"

    assert receipt.balance == Money("1.000000001", "RUB"), "The exact receipt balance was changed"
    assert receipt.delta_matches is True, "Fresh cash did not verify the exact deposit from zero"
    expected_calls = [LIST, POSITIONS, PORTFOLIO, deposit, *([POSITIONS] * (len(lag) + 1))]
    assert [call for call, _ in calls] == expected_calls, "Pay-in or its evidence was dispatched out of order"
    assert pay_clock.elapsed < 2, "Read-only refresh exceeded the confirmation budget"


@pytest.mark.parametrize(("before", "zero_nav"), [
    (PRISTINE | BEFORE, False), (PRISTINE | {"securities": []}, True),
], ids=["explicit-zero-rub", "omitted-empty-holdings"])
def test_FirstDepositRechecksEmptyCashAfterProvenZero(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, before: dict, zero_nav: bool,
) -> None:
    """An exact receipt can outpace a scoped, loaded cash list on an idle account."""

    portfolio = [ZERO_NAV] if zero_nav else []
    calls = Record(monkeypatch, _Directory(FIRST), before, *portfolio, RECEIPT, PRISTINE, PRISTINE | AFTER)

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is True, "The funded read must confirm exact cash from zero"
    expected_calls = [LIST, POSITIONS, *([PORTFOLIO] if zero_nav else []), DEPOSIT, POSITIONS, POSITIONS]
    assert [call for call, _ in calls] == expected_calls, "Only one pay-in and a scoped positions refresh were expected"
    assert 0 < calls[-1][1] <= 2 and pay_clock.elapsed < 2, "The refresh exceeded the confirmation budget"


def test_EmptyCashAfterDepositDoesNotProveStartingZero(monkeypatch: pytest.MonkeyPatch, pay_clock: Clock) -> None:
    """A subsequent empty snapshot cannot fill in an absent starting cash list."""

    unknown = {"accountId": FIRST, "blocked": [], "limitsLoadingInProgress": False}
    calls = Record(monkeypatch, _Directory(FIRST), unknown, RECEIPT, PRISTINE, PRISTINE | AFTER)

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is None, "Missing starting cash cannot become zero"
    routes = [call for call, _ in calls]
    assert routes[:4] == SEQUENCE and all(route == POSITIONS for route in routes[4:]), "Only a positions read may follow the pay-in"


@pytest.mark.parametrize("portfolio", [
    {key: value for key, value in ZERO_NAV.items() if key != "totalAmountCurrencies"},
    ZERO_NAV | {"accountId": SECOND}, ZERO_NAV | {"totalAmountCurrencies": _Rub("0", 1)},
    ZERO_NAV | {"totalAmountPortfolio": _Rub("0", 1)}, ZERO_NAV | {"totalAmountPortfolio": USD | {"units": "0"}},
    ZERO_NAV | {"partial": True},
    ZERO_NAV | {"virtualPositions": [{"instrumentUid": "synthetic-holding"}]},
    ZERO_NAV | {"dailyYield": {"currency": "", "units": "0", "nano": 1}},
], ids=["missing-cash", "foreign", "nonzero-cash", "nonzero-nav", "wrong-currency", "partial", "virtual-holding", "invalid-yield"])
def test_FirstDepositRejectsContradictoryZeroPortfolio(monkeypatch: pytest.MonkeyPatch, portfolio: object) -> None:
    """An empty cash array cannot authorize payment against incomplete or conflicting NAV evidence."""

    captured = _Record(monkeypatch, _Directory(FIRST), PRISTINE, portfolio, RECEIPT, AFTER)

    with TInvest(sandbox=True, token=TOKEN) as trader, pytest.raises(SandboxVerificationError):
        trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert _Calls(captured) == [LIST, POSITIONS, PORTFOLIO], "Conflicting zero evidence reached the payment route"


@pytest.mark.parametrize("reply", [408, {"balance": _Rub("2")}], ids=["lost-receipt", "wrong-balance"])
def test_FirstDepositDoesNotPollWithoutExactReceipt(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, reply: object,
) -> None:
    """Unchanged empty cash cannot rescue a missing receipt or contradict one from verified zero."""

    calls = Record(monkeypatch, _Directory(FIRST), PRISTINE, ZERO_NAV, reply, PRISTINE, AFTER)

    with TInvest(sandbox=True, token="fixture") as trader:
        if reply == 408:
            with pytest.raises(SandboxUnresolved, match="unresolved"):
                trader.SandboxPayIn(accountId=FIRST, amount=ONE)

        else:
            receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)
            assert receipt.balance == Money("2", "RUB") and receipt.delta_matches is False, "The receipt contradicts known zero"

    expected_calls = [LIST, POSITIONS, PORTFOLIO, DEPOSIT, POSITIONS]
    assert [call for call, _ in calls] == expected_calls, "An inexact receipt enabled another read or payment"
    assert not pay_clock.sleeps, "No retry delay is justified without the exact receipt"


@pytest.mark.parametrize(("after", "matches"), [
    (PRISTINE | {"accountId": SECOND}, None),
    (PRISTINE | {"limitsLoadingInProgress": "true"}, None),
    (PRISTINE | {"blocked": [_Rub("0", 1)]}, False),
    (_Positions(_Rub("2")), False),
], ids=["foreign", "malformed-loading", "reservation", "wrong-cash"])
def test_FirstDepositStopsAfterConflictingCashRead(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, after: object, matches: bool | None,
) -> None:
    """Only a complete unchanged cash response permits another confirmation read."""

    calls = Record(monkeypatch, _Directory(FIRST), PRISTINE, ZERO_NAV, RECEIPT, after, AFTER)

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is matches, "The receipt and readback disagree"
    assert [call for call, _ in calls] == [LIST, POSITIONS, PORTFOLIO, DEPOSIT, POSITIONS], "A conflict enabled another read or payment"
    assert not pay_clock.sleeps, "No retry delay is justified after an incomplete or conflicting read"


@pytest.mark.parametrize("update", [
    {"securities": [{"figi": "synthetic-share", "balance": "1", "blocked": "0"}]},
    {"money": [_Rub("1"), USD]},
], ids=["new-holding", "foreign-cash"])
@pytest.mark.parametrize("loading", [False, True], ids=["loaded", "still-loading"])
def test_FirstDepositRequiresCashWithoutNewHoldings(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, update: dict, loading: bool,
) -> None:
    """Matching RUB cash alone cannot confirm a clean first deposit after new holdings appear."""

    cash = PRISTINE | AFTER
    conflicting = cash | update | {"limitsLoadingInProgress": loading}
    captured = _Record(monkeypatch, _Directory(FIRST), PRISTINE, ZERO_NAV, RECEIPT, conflicting, cash)

    with TInvest(sandbox=True, token=TOKEN) as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is not True, "New activity contradicts pristine cash"
    assert _Calls(captured) == [LIST, POSITIONS, PORTFOLIO, DEPOSIT, POSITIONS], "New activity must stop confirmation"
    assert not pay_clock.sleeps, "Loading limits cannot excuse conflicting holdings"


def test_FirstDepositCannotConfirmCashAtTheDeadline(monkeypatch: pytest.MonkeyPatch, pay_clock: Clock) -> None:
    """Known receipt and unchanged post-write evidence cannot prove a timed-out balance update."""

    final_read_times: list[float] = []
    initial_read_cost = 0.25

    def Stale() -> dict[str, object]:
        """Consume time before an unchanged post-payment response is observed."""

        pay_clock.Advance(initial_read_cost)

        return PRISTINE

    def Expired() -> dict[str, object]:
        """Deliver otherwise matching cash at the end of the original read-only budget."""

        final_read_times.append(pay_clock.elapsed)
        pay_clock.Advance(initial_read_cost + 2 - pay_clock.elapsed)

        return PRISTINE | AFTER

    calls = Record(monkeypatch, _Directory(FIRST), PRISTINE, ZERO_NAV, RECEIPT, Stale, Expired)

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is None, "A late observation must remain unverified"
    assert [call for call, _ in calls] == [LIST, POSITIONS, PORTFOLIO, DEPOSIT, POSITIONS, POSITIONS], "Only read-only refreshes may follow pay-in"
    assert len(final_read_times) == 1, "Expected one final read before expiry"
    remaining = initial_read_cost + 2 - final_read_times[0]
    assert 0 < calls[-1][1] <= remaining, "Refresh escaped the original deadline"


@pytest.mark.parametrize("temporary", [408, PRISTINE | {"limitsLoadingInProgress": True}], ids=["timeout", "loading"])
@pytest.mark.parametrize("recovers", [True, False], ids=["current-cash", "unavailable"])
def test_DepositRechecksTemporaryPositionsOnceReceiptIsKnown(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, temporary: object, recovers: bool,
) -> None:
    """An exact payment can survive a temporary read failure without replaying either deposit."""

    first = _Rub("10000", 250_000_000)
    second = _Rub("10010", 750_000_000)
    first_cash = _Positions(first)
    open_directory = _Directory(FIRST)

    def Expired() -> object:
        """Leave positions unavailable through the end of the read-only budget."""

        pay_clock.Advance(2 - pay_clock.elapsed)

        return temporary

    calls = Record(
        monkeypatch, open_directory, BEFORE, {"balance": first}, temporary, first_cash if recovers else Expired,
        open_directory, first_cash, {"balance": second}, _Positions(second),
    )

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=Decimal("10000.25"))
        assert receipt.balance == Money("10000.25", "RUB"), "Read failure must preserve the exact receipt"
        assert receipt.delta_matches is (True if recovers else None), "Only a complete read verifies the receipt"

        if recovers:
            later = trader.SandboxPayIn(accountId=FIRST, amount=Decimal("10.50"))
            assert later.balance == Money("10010.75", "RUB") and later.delta_matches is True, "The later deposit must remain independent"

    expected_calls = [LIST, POSITIONS, (PAY, {"accountId": FIRST, "amount": first}), POSITIONS, POSITIONS]

    if recovers:
        later_deposit = (PAY, {"accountId": FIRST, "amount": _Rub("10", 500_000_000)})
        expected_calls.extend([LIST, POSITIONS, later_deposit, POSITIONS])

    assert [call for call, _ in calls] == expected_calls, "Retry must be limited to read-only positions"


@pytest.mark.parametrize(("balance", "expected"), [("1", None), ("9", False)])
def test_TemporaryReadDoesNotTurnUnknownStartingCashIntoZero(
    monkeypatch: pytest.MonkeyPatch, pay_clock: Clock, balance: str, expected: bool | None,
) -> None:
    """A matching late observation cannot supply the missing starting balance."""

    calls = Record(monkeypatch, _Directory(FIRST), _Positions(), RECEIPT, 408, _Positions(_Rub(balance)))

    with TInvest(sandbox=True, token="fixture") as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.delta_matches is expected, "Starting cash is still unknown after reconciliation"
    assert [call for call, _ in calls] == [*SEQUENCE, POSITIONS], "The temporary failure must only refresh positions"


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


def test_IncompleteLimitsRemainUnknownWhenRefreshFails(monkeypatch: pytest.MonkeyPatch, pay_clock: Clock) -> None:
    """Matching cash from a still-loading snapshot remains unverified after a terminal read failure."""

    loading = AFTER | {"limitsLoadingInProgress": True}
    captured = _Record(monkeypatch, _Directory(FIRST), BEFORE, RECEIPT, loading, None)

    with TInvest(sandbox=True, token=TOKEN) as trader:
        receipt = trader.SandboxPayIn(accountId=FIRST, amount=ONE)

    assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is None, "Loading limits cannot confirm cash"
    assert _Calls(captured) == [*SEQUENCE, POSITIONS], "Read failure must leave exactly one dispatched payment"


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
