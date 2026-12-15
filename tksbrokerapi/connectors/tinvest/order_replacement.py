"""Fail-closed T-Invest order replacement over cancel and repost.

T-Invest ``ReplaceOrder`` is a sequential cancel/create operation rather than
an atomic mutation.  This adapter deliberately does not call it.  It supports
working DAY limit orders, requests cancellation, reconciles an exact terminal
state and posts only the remaining target lots in explicit currency units.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from tksbrokerapi.order_replacement import (
    CancellationOutcome,
    CancellationReceipt,
    OrderState,
    OrderStateStatus,
    ReplacementOutcome,
    ReplacementReceipt,
    ReplacementResult,
    ReplacementService,
    ReplacementSupport,
    ReplaceRequest,
)

_UINT64 = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_PRICE_UNITS = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_DIRECTIONS = {"ORDER_DIRECTION_BUY", "ORDER_DIRECTION_SELL"}
_WORKING = {OrderStateStatus.WORKING, OrderStateStatus.PARTIAL}
_STATUS = {
    "EXECUTION_REPORT_STATUS_NEW": OrderStateStatus.WORKING,
    "EXECUTION_REPORT_STATUS_PARTIALLYFILL": OrderStateStatus.PARTIAL,
    "EXECUTION_REPORT_STATUS_CANCELLED": OrderStateStatus.CANCELLED,
    "EXECUTION_REPORT_STATUS_FILL": OrderStateStatus.FILLED,
    "EXECUTION_REPORT_STATUS_REJECTED": OrderStateStatus.REJECTED,
    "EXECUTION_REPORT_STATUS_UNSPECIFIED": OrderStateStatus.UNKNOWN,
}
_ACCEPTED = {
    "EXECUTION_REPORT_STATUS_NEW",
    "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
    "EXECUTION_REPORT_STATUS_FILL",
}
_REJECTED = {"EXECUTION_REPORT_STATUS_CANCELLED", "EXECUTION_REPORT_STATUS_REJECTED"}
_ORDER_ID_TYPE = "ORDER_ID_TYPE_EXCHANGE"
_PRICE_TYPE = "PRICE_TYPE_CURRENCY"
_TIME_IN_FORCE = "TIME_IN_FORCE_DAY"
_ROUTES = {
    False: {
        "cancel": "OrdersService/CancelOrder",
        "state": "OrdersService/GetOrderState",
        "post": "OrdersService/PostOrder",
    },
    True: {
        "cancel": "SandboxService/CancelSandboxOrder",
        "state": "SandboxService/GetSandboxOrderState",
        "post": "SandboxService/PostSandboxOrder",
    },
}


class UnsupportedTInvestReplacement(ValueError):
    """The original order cannot be reproduced without changing its meaning."""


@dataclass(frozen=True, slots=True)
class _OrderTemplate:
    """Immutable fields required to reproduce one supported DAY limit order."""

    instrument_id: str
    direction: str
    price_units: str
    price_nano: int
    price_currency: str
    requested_lots: int
    figi: str | None = None

    def Payload(self, account_id: str, request_id: str, lots: int) -> dict[str, object]:
        """Build the exact repost body with the replacement idempotency key."""

        payload: dict[str, object] = {
            "accountId": account_id,
            "instrumentId": self.instrument_id,
            "orderId": request_id,
            "quantity": str(lots),
            "price": {"units": self.price_units, "nano": self.price_nano},
            "direction": self.direction,
            "orderType": "ORDER_TYPE_LIMIT",
            "priceType": _PRICE_TYPE,
            "timeInForce": _TIME_IN_FORCE,
        }

        return payload


def _Integer(value: object, field: str) -> int:
    """Decode one canonical non-negative protobuf int64 JSON value."""

    if type(value) is not str or not _UINT64.fullmatch(value):
        raise ValueError(f"T-Invest {field} must be a canonical non-negative integer")

    decoded = int(value)

    if decoded >= 2**63:
        raise ValueError(f"T-Invest {field} exceeds signed 64-bit lots")

    return decoded


def _PriceUnits(value: object) -> str:
    """Require canonical non-negative protobuf int64 units for one positive price."""

    if type(value) is not str or not _PRICE_UNITS.fullmatch(value) or int(value) >= 2**63:
        raise ValueError("T-Invest limit order price units must be a canonical signed 64-bit integer")

    return value


def _Status(value: object) -> OrderStateStatus:
    """Decode only an exact textual execution status without passing Any into the enum map."""

    return _STATUS.get(value, OrderStateStatus.UNKNOWN) if type(value) is str else OrderStateStatus.UNKNOWN


def _Template(payload: Mapping[str, object], requested_lots: int) -> _OrderTemplate:
    """Extract only order fields that can be reposted without inference."""

    order_type = payload.get("orderType")

    if type(order_type) is not str or order_type != "ORDER_TYPE_LIMIT":
        raise UnsupportedTInvestReplacement("Only T-Invest limit orders can be safely reposted")

    direction = payload.get("direction")
    instrument_id = payload.get("instrumentUid") if "instrumentUid" in payload else payload.get("figi")
    price = payload.get("initialSecurityPrice")

    if (
        type(direction) is not str
        or direction not in _DIRECTIONS
        or type(instrument_id) is not str
        or not instrument_id
        or instrument_id.strip() != instrument_id
    ):
        raise ValueError("T-Invest order identity or direction is incomplete")

    if not isinstance(price, Mapping):
        raise TypeError("T-Invest limit order has no exact security price")

    units = _PriceUnits(price.get("units"))
    nano = price.get("nano")
    currency = price.get("currency")

    if (
        type(nano) is not int
        or not 0 <= nano < 1_000_000_000
        or (int(units) == 0 and nano == 0)
        or type(currency) is not str
        or not currency
        or currency.strip() != currency
    ):
        raise ValueError("T-Invest limit order price is invalid")

    figi = payload.get("figi")

    if figi == "":
        figi = None

    if figi is not None and (type(figi) is not str or figi.strip() != figi):
        raise ValueError("T-Invest FIGI must be a canonical string")

    _CheckCurrency(payload, currency)

    return _OrderTemplate(instrument_id, direction, units, nano, currency, requested_lots, figi)


def _CheckCurrency(payload: Mapping[str, object], currency: str) -> None:
    """Reject explicit order currency conflicts with the per-security price."""

    value = payload.get("currency", currency)

    if type(value) is not str or value.upper() != currency.upper():
        raise ValueError("T-Invest order and price currencies differ")


def _CheckStages(payload: Mapping[str, object], filled: int) -> None:
    """Reported trade lots are a lower bound on cumulative fills, never an additional fill."""

    stages = payload.get("stages", [])

    if not isinstance(stages, list):
        raise TypeError("T-Invest order stages must be a list")

    seen = set()
    total = 0

    for stage in stages:
        if not isinstance(stage, Mapping):
            raise TypeError("invalid T-Invest execution stage")

        trade = stage.get("tradeId")
        lots = _Integer(stage.get("quantity"), "stage lots")

        if type(trade) is not str or not trade or trade != trade.strip() or trade in seen or not lots:
            raise ValueError("invalid or duplicate T-Invest execution")

        seen.add(trade)
        total += lots

    if total > filled:
        raise ValueError("T-Invest executions exceed reported cumulative fills")


def _CheckAccount(payload: Mapping[str, object], account_id: str) -> None:
    """The request binds the account. Any extra account field must agree."""

    for record in (payload, payload.get("initialSecurityPrice")):
        if isinstance(record, Mapping):
            for name in ("accountId", "brokerAccountId"):
                value = record.get(name, account_id)

                if type(value) is not str or value != account_id:
                    raise ValueError("T-Invest response contradicts the request account")


def _State(
    payload: object, request: ReplaceRequest, account_id: str,
) -> tuple[OrderState, _OrderTemplate]:
    """Normalize an exact state while retaining the repost template."""

    if not isinstance(payload, Mapping) or "code" in payload or "error" in payload:
        raise ValueError("T-Invest returned no usable order state")

    _CheckAccount(payload, account_id)

    order_id = payload.get("orderId")
    request_id = payload.get("orderRequestId")

    if (
        type(order_id) is not str
        or order_id != request.original_order_id
        or type(request_id) is not str
        or request_id != request.original_request_id
    ):
        raise ValueError("T-Invest order state belongs to another request")

    requested = _Integer(payload.get("lotsRequested"), "requested lots")
    filled = _Integer(payload.get("lotsExecuted"), "executed lots")
    status = _Status(payload.get("executionReportStatus"))

    _CheckStages(payload, filled)

    if not requested or filled > requested:
        raise ValueError("T-Invest order quantities are inconsistent")

    if (
        (status is OrderStateStatus.WORKING and filled != 0)
        or (status is OrderStateStatus.PARTIAL and not 0 < filled < requested)
        or (status is OrderStateStatus.FILLED and filled != requested)
        or (status is OrderStateStatus.REJECTED and filled != 0)
    ):
        raise ValueError("T-Invest order status contradicts its quantities")

    return OrderState(
        request.original_order_id,
        request.original_request_id,
        status,
        filled,
    ), _Template(payload, requested)


def _Cancellation(payload: object, order_id: str) -> CancellationReceipt:
    """Treat only an aware timestamp without an error as an acknowledgement."""

    outcome = CancellationOutcome.UNKNOWN

    if isinstance(payload, Mapping) and "code" not in payload and "error" not in payload:
        timestamp = payload.get("time")

        if type(timestamp) is str:
            try:
                if datetime.fromisoformat(timestamp).utcoffset() is not None:
                    outcome = CancellationOutcome.ACKNOWLEDGED

            except ValueError:
                pass

    return CancellationReceipt(order_id, outcome)


def _Receipt(
    payload: object, request: ReplaceRequest, template: _OrderTemplate, lots: int, *, account_id: str,
) -> ReplacementReceipt:
    """Require an acknowledgement for the exact replacement request and size."""

    if not isinstance(payload, Mapping) or "code" in payload or "error" in payload:
        raise ValueError("T-Invest returned no usable replacement acknowledgement")

    _CheckAccount(payload, account_id)
    _CheckCurrency(payload, template.price_currency)

    figi = payload.get("figi")

    if figi is not None and type(figi) is not str:
        raise ValueError("T-Invest acknowledgement FIGI is not canonical")

    if template.figi is not None and figi not in (None, "", template.figi):
        raise ValueError("T-Invest acknowledgement contradicts the original FIGI")

    order_id = payload.get("orderId")
    key = payload.get("orderRequestId")

    if type(key) is not str or key != request.replacement_request_id:
        raise ValueError("T-Invest acknowledgement belongs to another request")

    # PostOrderResponse.order_id identifies the new exchange order.
    # A new idempotency key cannot rehabilitate the cancelled exchange ID.
    if "orderId" in payload and (
        type(order_id) is not str or order_id != order_id.strip() or order_id == request.original_order_id
    ):
        raise ValueError("T-Invest did not identify a distinct replacement order")

    if _Integer(payload.get("lotsRequested"), "replacement lots") != lots:
        raise ValueError("T-Invest acknowledged another replacement quantity")

    instrument_id = payload.get("instrumentUid") if "instrumentUid" in payload else payload.get("figi")
    price = payload.get("initialSecurityPrice")

    if not isinstance(price, Mapping):
        raise TypeError("T-Invest acknowledgement has no exact security price")

    units = _PriceUnits(price.get("units"))
    nano = price.get("nano")
    currency = price.get("currency")

    direction = payload.get("direction")
    order_type = payload.get("orderType")

    if (
        type(instrument_id) is not str
        or instrument_id != template.instrument_id
        or type(direction) is not str
        or direction != template.direction
        or type(order_type) is not str
        or order_type != "ORDER_TYPE_LIMIT"
        or units != template.price_units
        or type(nano) is not int
        or nano != template.price_nano
        or type(currency) is not str
        or not currency
        or currency.strip() != currency
        or currency != template.price_currency
    ):
        raise ValueError("T-Invest acknowledged another replacement order")

    status = payload.get("executionReportStatus")
    executed = _Integer(payload.get("lotsExecuted"), "replacement executed lots")

    if type(status) is not str:
        raise ValueError("T-Invest replacement status is not canonical")

    if (
        (status == "EXECUTION_REPORT_STATUS_NEW" and executed != 0)
        or (status == "EXECUTION_REPORT_STATUS_PARTIALLYFILL" and not 0 < executed < lots)
        or (status == "EXECUTION_REPORT_STATUS_FILL" and executed != lots)
        or (status in _REJECTED and executed != 0)
    ):
        raise ValueError("T-Invest replacement status contradicts its quantities")

    if status in _REJECTED:
        return ReplacementReceipt(request.replacement_request_id, False)

    if status not in _ACCEPTED or type(order_id) is not str or not order_id:
        raise ValueError("T-Invest replacement acknowledgement is ambiguous")

    return ReplacementReceipt(request.replacement_request_id, True, order_id)


class TInvestOrderReplacement:
    """Adapt one bound T-Invest account to the portable replacement contract."""

    def __init__(
        self,
        account_id: str,
        post: Callable[[str, Mapping[str, object]], Mapping[str, object]],
        *,
        sandbox: bool,
    ) -> None:
        """Bind an account-scoped POST seam without performing any I/O."""

        if type(account_id) is not str or not account_id or account_id.strip() != account_id:
            raise ValueError("T-Invest replacement requires an account ID")

        if not callable(post):
            raise TypeError("T-Invest replacement requires a POST transport")

        if type(sandbox) is not bool:
            raise TypeError("sandbox must be a boolean")

        self._account_id = account_id
        self._post = post
        self._routes = _ROUTES[sandbox]

    @property
    def Support(self) -> ReplacementSupport:
        """Declare cancel/repost; the non-atomic native endpoint is never used."""

        return ReplacementSupport.CANCEL_REPOST

    def Replace(self, request: ReplaceRequest) -> ReplacementResult:
        """Preflight, cancel, reconcile and submit a target remainder once."""

        if type(request) is not ReplaceRequest:
            raise TypeError("T-Invest replacement requires a ReplaceRequest")

        ReplaceRequest.__post_init__(request)

        if (
            type(request.original_order_id) is not str
            or not request.original_order_id
            or request.original_order_id.strip() != request.original_order_id
        ):
            raise ValueError("A canonical original order ID is required")

        try:
            keys = (request.original_request_id, request.replacement_request_id)
            canonical = all(type(key) is str and str(UUID(key)) == key for key in keys)

        except ValueError:
            canonical = False

        if not canonical:
            raise ValueError("A canonical order request UUID is required")

        reconciled_template: _OrderTemplate | None = None

        def ReadState() -> tuple[OrderState, _OrderTemplate]:
            """Read and normalize the exact original order under the bound account."""

            payload = self._post(self._routes["state"], {
                "accountId": self._account_id,
                "orderId": request.original_order_id,
                "orderIdType": _ORDER_ID_TYPE,
                "priceType": _PRICE_TYPE,
            })

            return _State(payload, request, self._account_id)

        try:
            preflight_state, preflight_template = ReadState()

        except UnsupportedTInvestReplacement:
            raise

        except Exception:  # noqa: BLE001 - malformed or unavailable preflight evidence is unresolved.
            return ReplacementResult(
                request,
                self.Support,
                ReplacementOutcome.UNRESOLVED,
                0,
                0,
            )

        if preflight_state.status is OrderStateStatus.UNKNOWN:
            return ReplacementResult(
                request,
                self.Support,
                ReplacementOutcome.UNRESOLVED,
                preflight_state.filled_lots,
                0,
                original_state=preflight_state,
            )

        if preflight_state.status not in _WORKING:
            raise UnsupportedTInvestReplacement("Only a working T-Invest order can be replaced")

        def Cancel(order_id: str) -> CancellationReceipt:
            """Cancel once and preserve an uncertain transport reply for reconciliation."""

            try:
                payload = self._post(self._routes["cancel"], {
                    "accountId": self._account_id,
                    "orderId": order_id,
                    "orderIdType": _ORDER_ID_TYPE,
                })

            except Exception:  # noqa: BLE001 - a terminal state can resolve a lost cancellation reply.
                return CancellationReceipt(order_id, CancellationOutcome.UNKNOWN)

            return _Cancellation(payload, order_id)

        def Reconcile(_order_id: str) -> OrderState:
            """Require terminal state evidence with the unchanged original definition."""

            nonlocal reconciled_template
            state, reconciled_template = ReadState()

            if reconciled_template != preflight_template:
                raise ValueError("T-Invest order definition changed during cancellation")

            if state.filled_lots < preflight_state.filled_lots:
                raise ValueError("T-Invest cumulative fills decreased during cancellation")

            return state

        def Submit(replacement: ReplaceRequest, lots: int) -> ReplacementReceipt:
            """Post the reconciled remainder once with its persisted replacement UUID."""

            if reconciled_template is None:
                raise RuntimeError("T-Invest replacement has no terminal order template")

            payload = self._post(
                self._routes["post"],
                reconciled_template.Payload(self._account_id, replacement.replacement_request_id, lots),
            )

            return _Receipt(payload, replacement, reconciled_template, lots, account_id=self._account_id)

        return ReplacementService(
            self.Support,
            cancel=Cancel,
            reconcile=Reconcile,
            submit=Submit,
        ).Replace(request)
