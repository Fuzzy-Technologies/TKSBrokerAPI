"""Credit one explicitly requested sandbox account and compare independent RUB observations.

Only the broker's receipt establishes the reported balance. The account may
have other activity between reads, and a lost reply never permits a replay.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from time import monotonic, sleep
from typing import Final, cast

from tksbrokerapi.account_discovery import AccountAccess
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.quotations import (
    DecodeMoney,
    EncodeMoney,
    _DecodeAmount,
)
from tksbrokerapi.connectors.tinvest.reads import _IsComplete
from tksbrokerapi.connectors.tinvest.sandbox_accounts import (
    ReadDirectory,
    SandboxVerificationError,
)
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SandboxRejected,
    SandboxUnresolved,
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.domain.money import Money
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

PAY_IN_ROUTE: Final = "SandboxService/SandboxPayIn"
POSITIONS_ROUTE: Final = "SandboxService/GetSandboxPositions"
_PORTFOLIO_ROUTE: Final = "SandboxService/GetSandboxPortfolio"
_PREFIX: Final = f"{TKS_SANDBOX_REST_URL}/tinkoff.public.invest.api.contract.v1."
_HOLDINGS: Final = frozenset({"securities", "futures", "options"})
_POSITION_FIELDS: Final = _HOLDINGS | {"accountId", "money", "blocked", "limitsLoadingInProgress"}
_MONEY_FIELDS: Final = frozenset({"currency", "units", "nano"})
_NAV_FIELDS: Final = frozenset({"totalAmountPortfolio", "totalAmountCurrencies"})
_ASSET_TOTALS: Final = frozenset({
    "totalAmountShares", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
    "totalAmountSp", "totalAmountOptions", "totalAmountDfa",
})
_MARGIN_TOTALS: Final = frozenset({"totalVarMargin", "totalVarMarginSettled"})
_PORTFOLIO_GROUPS: Final = frozenset({"virtualPositions", "blocked", "blockedGuarantee"})
_PORTFOLIO_YIELDS: Final = frozenset({"expectedYield", "dailyYield", "dailyYieldRelative"})
_PORTFOLIO_FIELDS: Final = (
    _NAV_FIELDS | _ASSET_TOTALS | _MARGIN_TOTALS | _PORTFOLIO_GROUPS | _PORTFOLIO_YIELDS
    | {
        "accountId", "brokerAccountId", "positions", "partial", "isPartial",
        "isConsistent", "hasNext", "nextPageToken", "nextCursor",
    }
)
_CONFIRMATION_SECONDS: Final = 2.0
_BALANCE_BACKOFF_SECONDS: Final = (0.15, 0.4, 0.8)
_BALANCE_READ_TIMEOUT_SECONDS: Final = 0.6
_TRANSIENT_HTTP_STATUS: Final = frozenset({408, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class PayInRequest:
    """One intentional deposit in major currency units for a caller-supplied sandbox ID."""

    account_id: str = field(repr=False)
    amount: Decimal = field(repr=False)
    currency: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class SandboxPayInReceipt:
    """The reported balance and optional agreement with both position snapshots.

    False flags a known discrepancy. None means insufficient evidence.
    Even an exact match does not establish the absence of other activity.
    """

    balance: Money = field(repr=False)
    delta_matches: bool | None


@dataclass(frozen=True, slots=True, repr=False)
class _Positions:
    """Separate observed RUB values. Blocked funds must never be added to the reported cash balance."""

    money: Fraction | None
    blocked: Fraction
    raw: dict[str, object]


def PayInPayload(environment: Environment, request: PayInRequest) -> dict[str, object]:
    """Validate the entire wire message before requesting a transport or inspecting the directory."""

    if environment is not Environment.SANDBOX:
        raise ValueError("Pay-in requires sandbox mode")

    if type(request) is not PayInRequest or type(request.amount) is not Decimal:
        raise TypeError("Sandbox pay-in requires a Decimal amount")

    if type(request.currency) is not str or request.currency.upper() != "RUB":
        raise ValueError("Sandbox pay-in requires RUB")

    try:
        amount = EncodeMoney(Money(request.amount, request.currency))
        payload: dict[str, object] = {"accountId": request.account_id, "amount": amount}
        ValidateSandboxLifecycleMessage("SandboxPayIn", payload, account_id=request.account_id)

    except (TypeError, ValueError, ArithmeticError):
        # Never include the supplied account, amount or a decimal conversion error.
        payload = {}

    if not payload:
        raise ValueError("Expected an explicit account ID and a positive exact RUB amount up to 30000000")

    return payload


def _Rubles(rows: object, *, reserved: bool = False) -> Fraction | None:
    """Read exact RUB cash or sum its independent, nonnegative reservations."""

    if type(rows) is not list:
        raise ValueError("Invalid sandbox currency list")

    balances: dict[str, Fraction] = {}

    for row in rows:
        if type(row) is not dict or set(row) != _MONEY_FIELDS:
            raise ValueError("Invalid sandbox money row")

        value = DecodeMoney(row)

        if row["units"] != EncodeMoney(value)["units"] or (not reserved and value.currency in balances):
            raise ValueError("Ambiguous sandbox currency balance")

        if reserved and value.amount < 0:
            raise ValueError("Invalid negative sandbox reservation")

        balances[value.currency] = balances.get(value.currency, Fraction()) + Fraction(value.amount)

    return balances.get("RUB")


def _ReadPositions(transport: HTTPTransport, account_id: str, *, timeout: float | None = None) -> _Positions:
    """Validate the scope and fields before treating a loading response as transient."""

    positions = transport.Post(_PREFIX + POSITIONS_ROUTE, {"accountId": account_id}, timeout=timeout)

    if (
        type(positions) is not dict or not _POSITION_FIELDS.issuperset(positions)
        or type(positions.get("accountId")) is not str or positions["accountId"] != account_id
        or type(positions.get("limitsLoadingInProgress", False)) is not bool
    ):
        raise ValueError("Unverified sandbox positions")

    for key in _HOLDINGS.intersection(positions):
        rows = positions[key]

        if type(rows) is not list or any(
            type(row) is not dict or {"error", "code", "message", "details"}.intersection(row) for row in rows
        ):
            raise ValueError("Invalid sandbox holdings")

    # No reservation rows means no reported reservations. Missing cash stays unknown.
    blocked = _Rubles(positions.get("blocked", []), reserved=True)

    return _Positions(_Rubles(positions.get("money", [])), blocked or Fraction(), positions)


def _ZeroRub(row: object, *, allow_missing_components: bool = False) -> bool:
    """Require exact RUB zero, allowing ProtoJSON defaults only for optional margin amounts."""

    if type(row) is not dict or not _MONEY_FIELDS.issuperset(row):
        return False

    units = row.get("units", "0" if allow_missing_components else None)
    nano = row.get("nano", 0 if allow_missing_components else None)

    return row.get("currency") in ("rub", "RUB") and units == "0" and type(nano) is int and nano == 0


def _IsIdle(positions: _Positions) -> bool:
    """Recognize fully loaded positions with no holdings or nonzero reservations."""

    payload = positions.raw
    blocked = payload.get("blocked")

    return (
        payload.get("limitsLoadingInProgress") is False
        and type(blocked) is list and (not blocked or len(blocked) == 1 and _ZeroRub(blocked[0]))
        and all(payload.get(group, []) == [] for group in _HOLDINGS)
    )


def _FirstPaymentActivityMatches(positions: _Positions) -> bool | None:
    """Treat new reserves as a discrepancy and other held assets as inconclusive."""

    reservations = positions.raw.get("blocked")
    cash = positions.raw.get("money")

    if isinstance(reservations, list) and any(not DecodeMoney(row).amount.is_zero() for row in reservations):
        return False

    if any(positions.raw.get(group) for group in _HOLDINGS) or (
        isinstance(cash, list) and any(DecodeMoney(row).currency != "RUB" for row in cash)
    ):
        return None

    return True


def _VerifyZeroPortfolio(transport: HTTPTransport, account_id: str) -> None:
    """Require an independent, complete zero RUB portfolio before paying into explicitly empty positions."""

    portfolio = transport.Post(_PREFIX + _PORTFOLIO_ROUTE, {"accountId": account_id})

    if (
        type(portfolio) is not dict or not _PORTFOLIO_FIELDS.issuperset(portfolio) or not _IsComplete(portfolio)
        or portfolio.get("accountId") != account_id or portfolio.get("brokerAccountId", account_id) != account_id
        or portfolio.get("positions") != [] or any(portfolio.get(group, []) != [] for group in _PORTFOLIO_GROUPS)
        or not all(_ZeroRub(portfolio.get(name)) for name in _NAV_FIELDS | _ASSET_TOTALS.intersection(portfolio))
        or not all(_ZeroRub(portfolio[name], allow_missing_components=True) for name in _MARGIN_TOTALS.intersection(portfolio))
    ):
        raise ValueError("Unverified empty sandbox portfolio")

    for name in _PORTFOLIO_YIELDS.intersection(portfolio):
        value = portfolio[name]
        fields = _MONEY_FIELDS if name == "dailyYield" else {"units", "nano"}

        if type(value) is not dict or not fields.issuperset(value):
            raise ValueError("Invalid sandbox portfolio yield")

        value = {"units": "0", "nano": 0} | value

        if name == "dailyYield" and value.get("currency", "") != "":
            DecodeMoney(value)

        else:
            amount = _DecodeAmount(value)

            if name == "dailyYield" and not amount.is_zero():
                raise ValueError("Nonzero sandbox daily yield requires a currency")


def _ReadAfterPayment(
    transport: HTTPTransport, account_id: str, before: _Positions, expected: Fraction | None, *, verified_zero: bool,
) -> tuple[_Positions | None, bool]:
    """Refresh temporarily unavailable or idle empty positions and retain any strict idle requirement."""

    idle_zero = verified_zero or (
        before.money == 0 and _IsIdle(before) and _FirstPaymentActivityMatches(before) is True
    )
    require_idle = verified_zero
    deadline = None
    timeout = None

    for delay in (0.0, *_BALANCE_BACKOFF_SECONDS):
        if deadline is not None:
            if delay >= deadline - monotonic():
                break

            sleep(delay)
            remaining = deadline - monotonic()

            if remaining <= 0:
                break

            timeout = min(remaining, _BALANCE_READ_TIMEOUT_SECONDS)

        try:
            after = _ReadPositions(transport, account_id, timeout=timeout)

        except TransportError as error:
            if expected is None or not (
                (error.kind is TransportErrorKind.NETWORK and error.timed_out)
                or (
                    error.kind in (TransportErrorKind.CLIENT, TransportErrorKind.SERVER)
                    and error.status_code in _TRANSIENT_HTTP_STATUS
                )
            ):
                raise

        else:
            if deadline is not None and monotonic() >= deadline:
                break

            if after.raw.get("limitsLoadingInProgress") is True:
                if (
                    expected is None or (after.money is not None and after.money != expected)
                    or ("blocked" in after.raw and after.blocked != before.blocked)
                    or (idle_zero and _FirstPaymentActivityMatches(after) is not True)
                ):
                    break

            elif expected is not None and idle_zero and after.raw.get("money") == [] and _IsIdle(after):
                require_idle = True

            else:
                return after, require_idle

        if deadline is None:
            deadline = monotonic() + _CONFIRMATION_SECONDS

    return None, require_idle


def _DeltaMatches(
    before: _Positions, before_money: Fraction | None, amount: Decimal, balance: Money,
    after: _Positions | None, *, require_idle: bool,
) -> bool | None:
    """Check known discrepancies first, using exact arithmetic independent of the caller's decimal context."""

    if before_money is not None and Fraction(balance.amount) - before_money != Fraction(amount):
        return False

    if after is None:
        return None

    if after.money is not None and after.money != Fraction(balance.amount):
        return False

    if before.blocked != after.blocked:
        return False

    if require_idle:
        activity_matches = _FirstPaymentActivityMatches(after)

        if activity_matches is not True:
            return activity_matches

        if not _IsIdle(after):
            return None

    return True if before_money is not None and after.money is not None else None


def PayIn(
    get_transport: Callable[[], HTTPTransport], environment: Environment, request: PayInRequest, *, seen_ids: set[str],
) -> SandboxPayInReceipt:
    """Verify current write access, submit once and refresh positions even after an uncertain outcome.

    A rejected or unresolved payment raises RuntimeError. The account directory
    and all balance reads belong to this call alone. Never infer a receipt
    from a position change or use a prior selection to authorize a payment.
    """

    payload = PayInPayload(environment, request)
    account_id, amount = request.account_id, request.amount
    failure = TransportError(TransportErrorKind.INVALID_PAYLOAD)

    try:
        transport = get_transport()
        directory = ReadDirectory(transport, environment, seen_ids=seen_ids)

        if not any(
            entry.account.account_id == account_id and entry.is_open and entry.access is AccountAccess.FULL
            for entry in directory.entries
        ):
            raise SandboxVerificationError("Unable to verify sandbox account access for pay-in")

        before = _ReadPositions(transport, account_id)

        if before.raw.get("limitsLoadingInProgress") is True:
            raise ValueError("Sandbox positions are still loading")

        verified_zero = before.raw.get("money") == [] and _IsIdle(before)

        if verified_zero:
            _VerifyZeroPortfolio(transport, account_id)

    except SandboxVerificationError:
        raise

    except TransportError as error:
        failure = error
        transport = None

    except Exception:  # noqa: BLE001 - Do not chain account, provider or transport errors.
        transport = None

    if transport is None:
        raise SandboxVerificationError("Unable to verify the sandbox account, write access or positions before pay-in", failure)

    balance = None
    rejected = None

    try:
        response = transport.Post(_PREFIX + PAY_IN_ROUTE, payload)
        ValidateSandboxLifecycleMessage("SandboxPayIn", response, response=True)
        balance = DecodeMoney(cast(Mapping[str, object], response["balance"]))

    except Exception as error:  # noqa: BLE001 - No raw response or private exception may escape.
        rejected = SandboxRejected.FromError("The broker rejected the sandbox pay-in", error)

    if rejected is not None:
        raise rejected

    before_money = Fraction() if verified_zero else before.money
    expected = None

    if balance is not None:
        reported_balance = Fraction(balance.amount)

        if before_money is None or reported_balance - before_money == Fraction(amount):
            expected = reported_balance

    try:
        after, require_idle = _ReadAfterPayment(transport, account_id, before, expected, verified_zero=verified_zero)

    except Exception:  # noqa: BLE001 - An unavailable observation cannot invalidate a verified receipt.
        after, require_idle = None, verified_zero

    if balance is None:
        raise SandboxUnresolved("Sandbox pay-in unresolved. Reconcile the account before taking further action.")

    return SandboxPayInReceipt(balance, _DeltaMatches(before, before_money, amount, balance, after, require_idle=require_idle))
