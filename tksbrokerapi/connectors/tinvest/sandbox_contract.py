"""Reviewed T-Invest SandboxService boundary without dispatch or credentials.

This inventory is deliberately inert.  It records the provider wire contract
that downstream adapters must bind, but cannot open a transport or authorize a
mutation. A verified wire signature alone does not enable an operation.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from tksbrokerapi.transport_errors import TransportError

SANDBOX_HOST: Final = "https://sandbox-invest-public-api.tbank.ru/rest"
SANDBOX_SERVICE: Final = "SandboxService"
PINNED_SCHEMA_REVISION: Final = "ru.tinkoff.piapi:java-sdk-grpc-contract:1.55"
PINNED_SCHEMA_SHA256: Final = (
    "533a3e20ebb1f126a2b0e99879640d49497b0a8fc0a9cac8ee45b9cd1571fdb3"
)


class SandboxRejected(RuntimeError):
    """The broker explicitly refused the sandbox mutation."""

    def __init__(self, message: str, failure: TransportError | None = None) -> None:
        """Retain the refusal category without any provider message or request."""

        super().__init__(message)
        self.failure = TransportError(failure.kind, status_code=failure.status_code) if failure else None

    @staticmethod
    def FromError(message: str, error: Exception) -> "SandboxRejected | None":
        """Distinguish a definite client refusal from a lost or interrupted write."""

        if type(error) is TransportError:
            status = error.status_code

            if type(status) is int and 400 <= status < 500 and status not in (408, 499):
                return SandboxRejected(message, error)

        return None


class SandboxUnresolved(RuntimeError):
    """The sandbox mutation may have taken effect. Reconcile its outcome before further action."""


@dataclass(frozen=True, slots=True)
class SandboxMethod:
    """One reviewed unary method and its dispatch safety classification."""

    name: str
    request: str
    response: str
    mutates: bool
    retry_safe: bool
    owner: int
    evidence: str = "proto"

    def __post_init__(self) -> None:
        """Reject incomplete rows and unsafe mutation retry claims."""

        for field in (self.name, self.request, self.response):
            if type(field) is not str or not field or not field.isidentifier():
                raise ValueError("sandbox contract names must be identifiers")

        if type(self.mutates) is not bool or type(self.retry_safe) is not bool:
            raise TypeError("sandbox safety flags must be booleans")

        if self.mutates and self.retry_safe:
            raise ValueError("sandbox mutations cannot be declared safe to replay")

        if type(self.owner) is not int or self.owner < 1:
            raise ValueError("sandbox contract rows require an owner issue")

        if type(self.evidence) is not str or self.evidence != "proto":
            raise ValueError("sandbox contract rows require a verified signature")


SANDBOX_METHODS: Final = (
    SandboxMethod(
        "OpenSandboxAccount",
        "OpenSandboxAccountRequest",
        "OpenSandboxAccountResponse",
        True,
        False,
        474,
    ),
    SandboxMethod(
        "GetSandboxAccounts",
        "GetAccountsRequest",
        "GetAccountsResponse",
        False,
        True,
        474,
    ),
    SandboxMethod(
        "CloseSandboxAccount",
        "CloseSandboxAccountRequest",
        "CloseSandboxAccountResponse",
        True,
        False,
        476,
    ),
    SandboxMethod(
        "PostSandboxOrder", "PostOrderRequest", "PostOrderResponse", True, False, 478
    ),
    SandboxMethod(
        "PostSandboxOrderAsync",
        "PostOrderAsyncRequest",
        "PostOrderAsyncResponse",
        True,
        False,
        478,
    ),
    SandboxMethod(
        "ReplaceSandboxOrder",
        "ReplaceOrderRequest",
        "PostOrderResponse",
        True,
        False,
        478,
    ),
    SandboxMethod(
        "GetSandboxOrders", "GetOrdersRequest", "GetOrdersResponse", False, True, 478
    ),
    SandboxMethod(
        "CancelSandboxOrder",
        "CancelOrderRequest",
        "CancelOrderResponse",
        True,
        False,
        478,
    ),
    SandboxMethod(
        "GetSandboxOrderState", "GetOrderStateRequest", "OrderState", False, True, 478
    ),
    SandboxMethod(
        "GetSandboxOrderPrice",
        "GetOrderPriceRequest",
        "GetOrderPriceResponse",
        False,
        True,
        477,
    ),
    SandboxMethod(
        "GetSandboxPositions", "PositionsRequest", "PositionsResponse", False, True, 477
    ),
    SandboxMethod(
        "GetSandboxOperations",
        "OperationsRequest",
        "OperationsResponse",
        False,
        True,
        477,
    ),
    SandboxMethod(
        "GetSandboxOperationsByCursor",
        "GetOperationsByCursorRequest",
        "GetOperationsByCursorResponse",
        False,
        True,
        477,
    ),
    SandboxMethod(
        "GetSandboxPortfolio", "PortfolioRequest", "PortfolioResponse", False, True, 477
    ),
    SandboxMethod(
        "SandboxPayIn", "SandboxPayInRequest", "SandboxPayInResponse", True, False, 475
    ),
    SandboxMethod(
        "GetSandboxWithdrawLimits",
        "WithdrawLimitsRequest",
        "WithdrawLimitsResponse",
        False,
        True,
        477,
    ),
    SandboxMethod(
        "GetSandboxMaxLots", "GetMaxLotsRequest", "GetMaxLotsResponse", False, True, 477
    ),
    SandboxMethod(
        "PostSandboxStopOrder",
        "PostStopOrderRequest",
        "PostStopOrderResponse",
        True,
        False,
        478,
    ),
    SandboxMethod(
        "GetSandboxStopOrders",
        "GetStopOrdersRequest",
        "GetStopOrdersResponse",
        False,
        True,
        478,
    ),
    SandboxMethod(
        "CancelSandboxStopOrder",
        "CancelStopOrderRequest",
        "CancelStopOrderResponse",
        True,
        False,
        478,
    ),
    SandboxMethod(
        "CancelSandboxOrders",
        "CancelOrdersRequest",
        "CancelOrdersResponse",
        True,
        False,
        478,
    ),
)


def SandboxContract(name: str) -> SandboxMethod:
    """Return a reviewed row or fail closed for an unreviewed route."""

    if type(name) is not str:
        raise TypeError("sandbox method name must be a string")

    for method in SANDBOX_METHODS:
        if method.name == name:
            return method

    raise ValueError(f"Unreviewed SandboxService method: {name}")


def _Keys(
    payload: Mapping[str, object], required: set[str], optional: set[str] | None = None
) -> None:
    """Require an exact reviewed JSON field set without accepting missing-as-zero."""

    if type(payload) is not dict or any(type(key) is not str for key in payload):
        raise TypeError("sandbox messages must be plain mappings")

    keys = set(payload)
    optional = set() if optional is None else optional

    if not required <= keys or not keys <= required | optional:
        raise ValueError("sandbox message fields do not match the reviewed schema")


def _Account(value: object, expected: str | None) -> str:
    """Validate one explicit native ID and optionally bind it to a verified scope."""

    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or not value.isprintable()
    ):
        raise ValueError("sandbox account ID must be non-empty and unpadded")

    if expected is not None and (type(expected) is not str or value != expected):
        raise ValueError("sandbox account ID conflicts with the verified scope")

    return value


def _Money(value: object, *, pay_in: bool) -> None:
    """Validate protobuf-JSON MoneyValue without conflating absence with zero."""

    if type(value) is not dict:
        raise TypeError("sandbox money must be a plain mapping")

    _Keys(value, {"currency", "units", "nano"})
    currency, units, nano = value["currency"], value["units"], value["nano"]

    if type(currency) is not str or currency.lower() != "rub":
        raise ValueError("sandbox lifecycle money must be RUB")

    if type(units) is not str or not re.fullmatch(r"0|-?[1-9][0-9]{0,18}", units):
        raise ValueError("sandbox money units must be a canonical integer string")

    integer = int(units)

    if not -(2**63) <= integer < 2**63:
        raise ValueError("sandbox money units must fit a signed int64")

    if type(nano) is not int or not -999_999_999 <= nano <= 999_999_999:
        raise ValueError("sandbox money nano must be a signed protobuf integer")

    if (integer > 0 and nano < 0) or (integer < 0 and nano > 0):
        raise ValueError("sandbox money units and nano must have a consistent sign")

    # A caller's decimal context must never round an excessive payment down to the cap.
    amount_nano = integer * 1_000_000_000 + nano

    if pay_in and not 0 < amount_nano <= 30_000_000 * 1_000_000_000:
        raise ValueError("sandbox pay-in must be positive and at most 30000000 RUB")


def ValidateSandboxLifecycleMessage(
    method: str,
    payload: Mapping[str, object],
    *,
    response: bool = False,
    account_id: str | None = None,
) -> None:
    """Validate sandbox-owned lifecycle messages before dispatch or acceptance.

    Shared order and portfolio messages remain owned by their normal connector
    operations. Bulk cancellation requires a separate scoped order contract.
    """

    if type(response) is not bool:
        raise TypeError("sandbox response selector must be a boolean")

    SandboxContract(method)

    if method == "CancelSandboxOrders":
        raise ValueError("Sandbox bulk cancellation is blocked pending order integration")

    if method == "OpenSandboxAccount":
        if response:
            _Keys(payload, {"accountId"})
            _Account(payload["accountId"], None)

        else:
            _Keys(payload, set(), {"name"})

            if "name" in payload and (
                type(payload["name"]) is not str
                or not payload["name"]
                or payload["name"] != payload["name"].strip()
                or not payload["name"].isprintable()
            ):
                raise ValueError("sandbox account name must be printable, non-empty and unpadded")

        return

    if method == "CloseSandboxAccount":
        if response:
            _Keys(payload, set())

        else:
            if account_id is None:
                raise ValueError("sandbox mutation requires a verified account ID")

            _Keys(payload, {"accountId"})
            _Account(payload["accountId"], account_id)

        return

    if method == "SandboxPayIn":
        if response:
            _Keys(payload, {"balance"})
            _Money(payload["balance"], pay_in=False)

        else:
            if account_id is None:
                raise ValueError("sandbox mutation requires a verified account ID")

            _Keys(payload, {"accountId", "amount"})
            _Account(payload["accountId"], account_id)
            _Money(payload["amount"], pay_in=True)

        return

    raise ValueError("method does not use a sandbox-owned lifecycle message")
