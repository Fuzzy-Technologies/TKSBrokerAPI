"""Credit one explicitly requested sandbox account and compare independent RUB observations.

Only the broker's receipt establishes the reported balance. The account may
have other activity between reads, and a lost reply never permits a replay.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Final, cast

from tksbrokerapi.account_discovery import AccountAccess
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, EncodeMoney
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
_PREFIX: Final = f"{TKS_SANDBOX_REST_URL}/tinkoff.public.invest.api.contract.v1."
_HOLDINGS: Final = frozenset({"securities", "futures", "options"})
_POSITION_FIELDS: Final = _HOLDINGS | {"accountId", "money", "blocked", "limitsLoadingInProgress"}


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
        if type(row) is not dict or set(row) != {"currency", "units", "nano"}:
            raise ValueError("Invalid sandbox money row")

        value = DecodeMoney(row)

        if row["units"] != EncodeMoney(value)["units"] or (not reserved and value.currency in balances):
            raise ValueError("Ambiguous sandbox currency balance")

        if reserved and value.amount < 0:
            raise ValueError("Invalid negative sandbox reservation")

        balances[value.currency] = balances.get(value.currency, Fraction()) + Fraction(value.amount)

    return balances.get("RUB")


def _ReadPositions(transport: HTTPTransport, account_id: str) -> _Positions:
    """Require the exact account and complete limits. ProtoJSON can omit an empty repeated field."""

    positions = transport.Post(_PREFIX + POSITIONS_ROUTE, {"accountId": account_id})

    if (
        type(positions) is not dict or not _POSITION_FIELDS.issuperset(positions)
        or type(positions.get("accountId")) is not str or positions["accountId"] != account_id
        or positions.get("limitsLoadingInProgress", False) is not False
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

    return _Positions(_Rubles(positions.get("money", [])), blocked or Fraction())


def _DeltaMatches(before: _Positions, amount: Decimal, balance: Money, after: _Positions | None) -> bool | None:
    """Check known discrepancies first, using exact arithmetic independent of the caller's decimal context."""

    if before.money is not None and Fraction(balance.amount) - before.money != Fraction(amount):
        return False

    if after is None:
        return None

    if after.money is not None and after.money != Fraction(balance.amount):
        return False

    if before.blocked != after.blocked:
        return False

    return True if before.money is not None and after.money is not None else None


def PayIn(
    get_transport: Callable[[], HTTPTransport], environment: Environment, request: PayInRequest, *, seen_ids: set[str],
) -> SandboxPayInReceipt:
    """Verify current write access, submit once and refresh positions even after an uncertain outcome.

    A rejected or unresolved payment raises RuntimeError. The account directory
    and both balance reads belong to this call alone. Never infer a receipt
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

    try:
        after = _ReadPositions(transport, account_id)

    except Exception:  # noqa: BLE001 - An unavailable observation cannot invalidate a verified receipt.
        after = None

    if balance is None:
        raise SandboxUnresolved("Sandbox pay-in unresolved. Reconcile the account before taking further action.")

    return SandboxPayInReceipt(balance, _DeltaMatches(before, amount, balance, after))
