"""Fail-closed T-Invest order replacement over cancel and repost.

T-Invest ``ReplaceOrder`` is a sequential cancel/create operation rather than
an atomic mutation.  This adapter deliberately does not call it.  It supports
working DAY limit orders, requests cancellation, reconciles an exact terminal
state and posts only the remaining target lots in explicit currency units.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from uuid import UUID

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.connectors.tinvest.reads import _Record
from tksbrokerapi.domain.money import _CurrencyCode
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
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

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
    is_share: bool | None = field(default=None, compare=False)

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


def _ReplacementRecord(config: SessionConfig, value: object) -> Mapping[str, object]:
    """Reject contradictory scope, completeness and price-unit metadata."""

    record = _Record(config, value)
    scope_fields = ("accountId", "brokerAccountId", "provider", "environment", "priceType", "timeInForce")

    if any(type(record[key]) is not str for key in scope_fields if key in record):
        raise ValueError("T-Invest replacement metadata requires plain strings")

    if record.get("priceType", _PRICE_TYPE) != _PRICE_TYPE:
        raise ValueError("T-Invest replacement requires a settlement-currency price")

    if record.get("timeInForce", _TIME_IN_FORCE) != _TIME_IN_FORCE or "stopOrderId" in record:
        raise ValueError("T-Invest replacement requires a regular DAY order")

    return record


def _Template(config: SessionConfig, payload: Mapping[str, object], requested_lots: int) -> _OrderTemplate:
    """Extract only order fields that can be reposted without inference."""

    order_type = payload.get("orderType")

    if type(order_type) is not str or order_type != "ORDER_TYPE_LIMIT":
        raise UnsupportedTInvestReplacement("Only T-Invest limit orders can be safely reposted")

    direction = payload.get("direction")
    instrument_id = payload.get("instrumentUid") if "instrumentUid" in payload else payload.get("figi")

    if (
        type(direction) is not str
        or direction not in _DIRECTIONS
        or type(instrument_id) is not str
        or not instrument_id
        or instrument_id.strip() != instrument_id
    ):
        raise ValueError("T-Invest order identity or direction is incomplete")

    price = _ReplacementRecord(config, payload.get("initialSecurityPrice"))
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

    _CheckCurrency(config, payload, currency)

    return _OrderTemplate(instrument_id, direction, units, nano, currency, requested_lots, figi)


def _CheckCurrency(config: SessionConfig, payload: Mapping[str, object], currency: str) -> None:
    """Require one settlement currency across the order and its confirmed execution."""

    settlement = _CurrencyCode(currency)
    value = payload.get("currency", settlement)

    if type(value) is not str or _CurrencyCode(value) != settlement:
        raise ValueError("T-Invest order and price currencies differ")

    for field in ("executedOrderPrice", "initialOrderPrice", "totalOrderAmount"):
        if field not in payload:
            continue

        executed = DecodeMoney(_ReplacementRecord(config, payload[field]))

        if executed.currency != settlement:
            raise ValueError("T-Invest execution and price currencies differ")


def _ShareEvidence(payload: Mapping[str, object], known: bool | None) -> bool | None:
    """Carry explicit share evidence across replies. Neither a UID nor a FIGI identifies the asset class."""

    for key, share in (("instrumentKind", "INSTRUMENT_TYPE_SHARE"), ("instrumentType", "share")):
        if key not in payload:
            continue

        value = payload[key]

        if type(value) is not str or not value or value != value.strip():
            raise ValueError("Invalid T-Invest instrument class")

        if known is not None and known != (value == share):
            raise ValueError("Conflicting T-Invest share evidence")

        known = value == share

    return known


def _CheckStages(
    config: SessionConfig, payload: Mapping[str, object], filled: int, currency: str, is_share: bool | None,
) -> bool | None:
    """Reported trade lots are a lower bound on cumulative fills, never an additional fill."""

    stages = payload.get("stages", [])

    if not isinstance(stages, list) or any(key in payload for key in ("executions", "trades", "orderTrades")):
        raise TypeError("T-Invest replacement requires an unambiguous order stage list")

    seen = set()
    total = 0
    currencies = set()
    is_share = _ShareEvidence(payload, is_share)

    for raw_stage in stages:
        stage = _ReplacementRecord(config, raw_stage)
        is_share = _ShareEvidence(stage, is_share)
        trade = stage.get("tradeId")
        lots = _Integer(stage.get("quantity"), "stage lots")

        if type(trade) is not str or not trade or trade != trade.strip() or trade in seen or not lots:
            raise ValueError("invalid or duplicate T-Invest execution")

        for field in ("orderId", "orderRequestId", "instrumentUid", "figi", "direction"):
            if field in stage and (type(stage[field]) is not str or stage[field] != payload.get(field)):
                raise ValueError("T-Invest execution belongs to a different order")

        if "price" in stage:
            price = DecodeMoney(_ReplacementRecord(config, stage["price"]))
            currencies.add(price.currency)

        seen.add(trade)
        total += lots

    if total > filled:
        raise ValueError("T-Invest executions exceed reported cumulative fills")

    # A currency limit alone cannot establish the units of a bond's execution stages.
    if is_share and currencies - {_CurrencyCode(currency)}:
        raise ValueError("T-Invest share execution currency differs from the limit")

    return is_share


def _State(
    config: SessionConfig, value: object, request: ReplaceRequest, is_share: bool | None,
) -> tuple[OrderState, _OrderTemplate]:
    """Normalize an exact state while retaining the repost template."""

    payload = _ReplacementRecord(config, value)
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

    if not requested or filled > requested:
        raise ValueError("T-Invest order quantities are inconsistent")

    if (
        (status is OrderStateStatus.WORKING and filled != 0)
        or (status is OrderStateStatus.PARTIAL and not 0 < filled < requested)
        or (status is OrderStateStatus.FILLED and filled != requested)
        or (status is OrderStateStatus.REJECTED and filled != 0)
    ):
        raise ValueError("T-Invest order status contradicts its quantities")

    template = _Template(config, payload, requested)
    is_share = _CheckStages(config, payload, filled, template.price_currency, is_share)

    return OrderState(
        request.original_order_id,
        request.original_request_id,
        status,
        filled,
    ), replace(template, is_share=is_share)


def _Cancellation(config: SessionConfig, value: object, order_id: str) -> CancellationReceipt:
    """Require a scoped, complete reply and an aware cancellation timestamp."""

    try:
        payload = _ReplacementRecord(config, value)
        echo = payload.get("orderId", order_id)

        if type(echo) is not str or echo != order_id:
            return CancellationReceipt(order_id, CancellationOutcome.UNKNOWN)

        timestamp = payload.get("time")

        if type(timestamp) is str and datetime.fromisoformat(timestamp).utcoffset() is not None:
            return CancellationReceipt(order_id, CancellationOutcome.ACKNOWLEDGED)

    except ValueError:
        pass

    return CancellationReceipt(order_id, CancellationOutcome.UNKNOWN)


def _Receipt(
    config: SessionConfig, value: object, request: ReplaceRequest, template: _OrderTemplate, lots: int,
) -> ReplacementReceipt:
    """Require an acknowledgement for the exact replacement request and size."""

    payload = _ReplacementRecord(config, value)
    _CheckCurrency(config, payload, template.price_currency)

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
    price = _ReplacementRecord(config, payload.get("initialSecurityPrice"))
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
    _CheckStages(config, payload, executed, template.price_currency, template.is_share)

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

        environment = Environment.SANDBOX if sandbox else Environment.LIVE
        endpoint = TKS_SANDBOX_REST_URL if sandbox else TKS_PRODUCTION_REST_URL
        self._config = SessionConfig(AccountRef("t-invest", environment, account_id), endpoint)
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

        config = self._config
        account_id = config.account.account_id
        reconciled_template: _OrderTemplate | None = None

        def ReadState(is_share: bool | None = None) -> tuple[OrderState, _OrderTemplate]:
            """Read and normalize the exact original order under the bound account."""

            payload = self._post(self._routes["state"], {
                "accountId": account_id,
                "orderId": request.original_order_id,
                "orderIdType": _ORDER_ID_TYPE,
                "priceType": _PRICE_TYPE,
            })

            return _State(config, payload, request, is_share)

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
                    "accountId": account_id,
                    "orderId": order_id,
                    "orderIdType": _ORDER_ID_TYPE,
                })

            except Exception:  # noqa: BLE001 - a terminal state can resolve a lost cancellation reply.
                return CancellationReceipt(order_id, CancellationOutcome.UNKNOWN)

            return _Cancellation(config, payload, order_id)

        def Reconcile(_order_id: str) -> OrderState:
            """Require terminal state evidence with the unchanged original definition."""

            nonlocal reconciled_template
            state, reconciled_template = ReadState(preflight_template.is_share)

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
                reconciled_template.Payload(account_id, replacement.replacement_request_id, lots),
            )

            return _Receipt(config, payload, replacement, reconciled_template, lots)

        return ReplacementService(
            self.Support,
            cancel=Cancel,
            reconcile=Reconcile,
            submit=Submit,
        ).Replace(request)
