"""T-Invest v1 async submission, explicit native cancellation and read-only recovery.

The caller supplies a freshly verified account. Never infer order identities
from the broker's asynchronous intent ID or from a stop-order directory.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from tksbrokerapi.account_discovery import AccountAccess, AccountSelection, AccountSelectionError, SelectionStatus
from tksbrokerapi.connectors.contract import Capability, Environment, Operation, SessionConfig
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation, EncodeOrderPrice, EncodeQuotation
from tksbrokerapi.connectors.tinvest.reads import (
    CatalogueInstrumentUID,
    MaxLotsRequest,
    ReadInstrumentCatalogue,
    ReadMaxLots,
    _Record,
)
from tksbrokerapi.domain.money import Money, Quotation, TickRounding, _CurrencyCode
from tksbrokerapi.instrument_identity import InstrumentSelectionError
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import TransportError

type Payload = Mapping[str, object]
type Post = Callable[[str, Payload], Payload]

_PREFIX = "/tinkoff.public.invest.api.contract.v1."
_EXCHANGE = "ORDER_ID_TYPE_EXCHANGE"
_REQUEST = "ORDER_ID_TYPE_REQUEST"
_IDS = {"exchange": _EXCHANGE, "request": _REQUEST}
_DIRECTIONS = {"Buy": "ORDER_DIRECTION_BUY", "Sell": "ORDER_DIRECTION_SELL"}
_ROUTES = {
    Environment.LIVE: (
        TKS_PRODUCTION_REST_URL, "OrdersService/GetOrders", "OrdersService/GetOrderState",
        "OrdersService/PostOrderAsync", "OrdersService/CancelOrders",
    ),
    Environment.SANDBOX: (
        TKS_SANDBOX_REST_URL, "SandboxService/GetSandboxOrders", "SandboxService/GetSandboxOrderState",
        "SandboxService/PostSandboxOrderAsync", "SandboxService/CancelSandboxOrders",
    ),
}


class OrderEvidenceError(ValueError):
    """The broker did not establish the requested order identity or state."""


@dataclass(frozen=True, slots=True, repr=False)
class OrderState:
    """One regular order observation in lots. An absent state means unresolved."""

    exchange_id: str
    request_id: str | None
    status: str
    requested: int
    executed: int
    direction: str
    instrument_uid: str
    figi: str | None
    order_type: str
    initial_price: Money | None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class OrderResult:
    """Separate the write receipt from state observed in caller-supplied ID order."""

    acknowledged: bool
    states: tuple[OrderState | None, ...] = field(repr=False)

    @property
    def AllCancelled(self) -> bool:
        """Require both the matching receipt and confirmation for every requested order."""

        return self.acknowledged and bool(self.states) and all(
            state is not None and state.status == "CANCELLED" for state in self.states
        )


POST_ASYNC: Final[Operation[dict[str, object], OrderResult]] = Operation("post_order_async", Capability.EXECUTION)
CANCEL_BATCH: Final[Operation[dict[str, object], OrderResult]] = Operation("cancel_orders", Capability.EXECUTION)
READ_STATE: Final[Operation[dict[str, object], OrderState]] = Operation("get_order_state", Capability.ORDERS)


def _Identifier(value: object) -> str:
    """Reject padded, composite or blank identifiers without echoing private input."""

    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
        raise ValueError("Invalid order identifier")

    return value


def _CheckInstrumentAliases(row: Payload, uid: str, figi: str | None) -> None:
    """Reject explicit instrument aliases that contradict the verified listing."""

    if any(field in row and _Identifier(row[field]) != expected for field, expected in (
        ("uid", uid), ("instrumentUid", uid), ("figi", figi),
    )) or ("instrumentId" in row and _Identifier(row["instrumentId"]) not in (uid, figi)):
        raise ValueError("Conflicting order instrument identity")


def _Key(value: object) -> str:
    """Keep the original nonzero canonical UUID unchanged across recovery."""

    key = _Identifier(value)

    parsed = UUID(key)

    if str(parsed) != key or not parsed.int:
        raise ValueError("Expected a nonzero canonical request UUID")

    return key


def _Selector(values: tuple[str, ...], *, optional: bool = False) -> tuple[str, ...]:
    """Enforce the provider limit independently on both arrays before any I/O."""

    if type(values) is not tuple or len(values) > 10 or (not optional and not values):
        raise ValueError("Expected one to ten unique order selectors")

    checked = tuple(_Identifier(value) for value in values)

    if len(set(checked)) != len(checked):
        raise ValueError("Duplicate order selector")

    return checked


def _Direction(direction: str) -> str:
    """Require an explicit buy or sell intent."""

    if type(direction) is not str or direction not in _DIRECTIONS:
        raise ValueError("Specify Buy or Sell")

    return _DIRECTIONS[direction]


def _IdType(id_type: str) -> str:
    """Reject ambiguous ID namespaces, including stop identifiers."""

    if type(id_type) is not str or id_type not in _IDS:
        raise ValueError("Specify exchange or request")

    return _IDS[id_type]


def AsyncRequest(
    request_id: str, instrument_id: str, direction: str, lots: int, limit_price: Decimal | None,
) -> dict[str, object]:
    """Validate lots and optional settlement-currency price per instrument before discovery."""

    if not re.fullmatch(r"[A-Z0-9]{12}", _Identifier(instrument_id)):
        _Key(instrument_id)

    if type(lots) is not int or not 1 <= lots < 2 ** 63:
        raise ValueError("Specify positive int64 lots")

    body: dict[str, object] = {
        "orderId": _Key(request_id), "instrumentId": instrument_id,
        "direction": _Direction(direction), "quantity": str(lots), "orderType": "ORDER_TYPE_MARKET",
    }

    if limit_price is not None:
        if type(limit_price) is not Decimal or not limit_price.is_finite() or limit_price <= 0:
            raise ValueError("Specify a positive finite Decimal limit price")

        body.update(
            price=EncodeQuotation(Quotation(limit_price, "native")),
            priceType="PRICE_TYPE_CURRENCY", orderType="ORDER_TYPE_LIMIT",
        )

    return body


def BatchRequest(
    idempotency_key: str, order_ids: tuple[str, ...], id_type: str, direction: str, instrument_ids: tuple[str, ...],
) -> dict[str, object]:
    """Require an exact ID set. Instruments constrain the snapshot and cannot widen dispatch."""

    key = _Key(idempotency_key)
    orders = _Selector(order_ids)
    namespace = _IdType(id_type)

    if namespace == _REQUEST:
        orders = tuple(_Key(value) for value in orders)

    if key in orders:
        raise ValueError("Cancellation requires a distinct request key")

    return {
        "idempotencyKey": key, "orderId": list(orders), "orderIdType": namespace,
        "direction": _Direction(direction), "instrumentIds": list(_Selector(instrument_ids, optional=True)),
    }


def StateRequest(order_id: str, id_type: str) -> dict[str, object]:
    """Keep exchange IDs separate from the caller's submission UUID."""

    namespace = _IdType(id_type)

    return {"orderId": _Key(order_id) if namespace == _REQUEST else _Identifier(order_id), "orderIdType": namespace}


def _Lots(value: object) -> int:
    """Require explicit nonnegative int64 lots even for zero fills."""

    if type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        value = int(value)

    if type(value) is not int or not 0 <= value < 2 ** 63:
        raise ValueError("Invalid order quantity")

    return value


def _State(config: SessionConfig, value: object) -> OrderState:
    """Validate regular order identity, account scope, lifecycle and cumulative fills."""

    row = _Record(config, value)

    if {"stopOrderId", "stopOrderType"}.intersection(row):
        raise ValueError("Invalid regular order")

    exchange = _Identifier(row.get("orderId"))
    request = _Key(row["orderRequestId"]) if "orderRequestId" in row else None
    direction = row.get("direction")
    kind = row.get("orderType")
    status = _Identifier(row.get("executionReportStatus"))
    requested, executed = _Lots(row.get("lotsRequested")), _Lots(row.get("lotsExecuted"))
    valid = {
        "EXECUTION_REPORT_STATUS_NEW": executed == 0,
        "EXECUTION_REPORT_STATUS_REJECTED": executed == 0,
        "EXECUTION_REPORT_STATUS_CANCELLED": executed < requested,
        "EXECUTION_REPORT_STATUS_PARTIALLYFILL": 0 < executed < requested,
        "EXECUTION_REPORT_STATUS_FILL": executed == requested,
    }

    if (
        exchange == request or not requested or not valid.get(status)
        or direction not in _DIRECTIONS.values() or kind not in ("ORDER_TYPE_MARKET", "ORDER_TYPE_LIMIT", "ORDER_TYPE_BESTPRICE")
    ):
        raise ValueError("Inconsistent regular order state")

    uid = _Identifier(row.get("instrumentUid"))
    figi = _Identifier(row["figi"]) if "figi" in row else None
    _CheckInstrumentAliases(row, uid, figi)

    def Price(field: str) -> Money | None:
        """Apply the order identity to each amount exposed as execution evidence."""

        if field not in row:
            return None

        record = _Record(config, row[field])
        _CheckInstrumentAliases(record, uid, figi)
        return DecodeMoney(record)

    price = Price("initialSecurityPrice")
    executed_price = Price("executedOrderPrice")
    raw_currency = row.get("currency")
    currency = None

    if "currency" in row:
        if not isinstance(raw_currency, str):
            raise ValueError("Invalid order currency")

        currency = _CurrencyCode(raw_currency)

    for money in (price, executed_price):
        if money is not None:
            if currency is not None and money.currency != currency:
                raise ValueError("Inconsistent order currency")

            currency = money.currency

    return OrderState(
        exchange, request, status.removeprefix("EXECUTION_REPORT_STATUS_"), requested, executed, direction,
        uid, figi, kind, price, currency,
    )


def _Targets(config: SessionConfig, post: Post, payload: Payload, body: dict[str, object]) -> tuple[OrderState, ...]:
    """Prove the entire scope against one active regular-order snapshot before dispatch."""

    rows = payload.get("orders")

    if set(payload) != {"orders"} or type(rows) is not list:
        raise ValueError("Incomplete order directory")

    indexed: dict[str, OrderState] = {}
    seen: set[str] = set()

    for row in rows:
        state = _State(config, row)
        keys = {state.exchange_id}

        if state.request_id is not None:
            keys.add(state.request_id)

        if (
            state.status not in ("NEW", "PARTIALLYFILL") or seen.intersection(keys)
            or body["idempotencyKey"] in keys
        ):
            raise ValueError("Ambiguous active order directory")

        seen.update(keys)
        identifier = state.request_id if body["orderIdType"] == _REQUEST else state.exchange_id

        if identifier is not None:
            indexed[identifier] = state

    ids, instruments = body["orderId"], body.pop("instrumentIds")

    if not isinstance(ids, list) or not isinstance(instruments, list) or any(value not in indexed for value in ids):
        raise ValueError("Order is outside the active account scope")

    targets = tuple(indexed[value] for value in ids)

    if any(item.direction != body["direction"] for item in targets):
        raise ValueError("Order direction conflicts with the request")

    if instruments:
        # Keep these predicates local. The provider does not specify how it combines selector arrays.
        matched = [{item.instrument_uid, item.figi}.intersection(instruments) for item in targets]

        if any(len(values) != 1 for values in matched) or set().union(*matched) != set(instruments):
            raise ValueError("Order instruments conflict with the request")

        figis = {
            item.figi for item in targets
            if item.figi is not None and item.figi in instruments and item.figi != item.instrument_uid
        }

        if figis:
            catalogue = ReadInstrumentCatalogue(config, post)
            verified = {figi: _Key(CatalogueInstrumentUID(catalogue, figi)) for figi in sorted(figis)}

            if any(item.figi in verified and verified[item.figi] != item.instrument_uid for item in targets):
                raise ValueError("Order FIGI conflicts with the current instrument UID")

    return targets


def _Read(config: SessionConfig, post: Post, url: str, body: Payload) -> OrderState:
    """Require positive identity evidence from the named namespace."""

    try:
        state = _State(config, post(url, {**body, "accountId": config.account.account_id}))

    except (TypeError, ValueError):
        raise OrderEvidenceError("Invalid order state") from None

    actual = state.request_id if body["orderIdType"] == _REQUEST else state.exchange_id

    if actual != body["orderId"]:
        raise OrderEvidenceError("Order lookup returned a different identity")

    return state


def _Reconcile(config: SessionConfig, post: Post, url: str, original: OrderState) -> OrderState | None:
    """Read one selected exchange ID even when a sibling lookup has already failed."""

    try:
        state = _Read(config, post, url, StateRequest(original.exchange_id, "exchange"))

    except (TransportError, ValueError):
        return None

    if (
        state.request_id != original.request_id or state.direction != original.direction
        or state.instrument_uid != original.instrument_uid or state.figi != original.figi
        or state.order_type != original.order_type or state.requested != original.requested
        or state.executed < original.executed or state.status == "REJECTED"
        or (original.currency is not None and state.currency is not None and state.currency != original.currency)
        or (original.initial_price is not None and state.initial_price != original.initial_price)
    ):
        return None

    return state


@dataclass(frozen=True, slots=True)
class _Share:
    """Identity and denomination verified on this transport immediately before submission."""

    uid: str
    figi: str
    currency: str


def _CheckShare(config: SessionConfig, post: Post, body: Payload) -> _Share:
    """Require a tradable non-margin share, exact tick and current side-specific lot ceiling."""

    identifier = _Identifier(body["instrumentId"])
    requested_figi = None

    if len(identifier) != 36:
        requested_figi = identifier
        identifier = _Key(CatalogueInstrumentUID(ReadInstrumentCatalogue(config, post), requested_figi))

    prefix = config.endpoint + _PREFIX
    response = post(
        prefix + "InstrumentsService/GetInstrumentBy",
        {"idType": "INSTRUMENT_ID_TYPE_UID", "id": identifier},
    )

    if set(response) != {"instrument"}:
        raise OrderEvidenceError("Missing instrument terms")

    instrument = _Record(config, response["instrument"])
    uid = _Key(instrument.get("uid"))
    figi = _Identifier(instrument.get("figi"))
    _CheckInstrumentAliases(instrument, uid, figi)
    currency = _Identifier(instrument.get("currency")).upper()
    lot = instrument.get("lot")
    quantity = _Lots(body["quantity"])
    buy = body["direction"] == "ORDER_DIRECTION_BUY"
    limit = body["orderType"] == "ORDER_TYPE_LIMIT"
    normal = "SECURITY_TRADING_STATUS_NORMAL_TRADING"

    if (
        identifier != uid or requested_figi not in (None, figi) or not re.fullmatch(r"[A-Z0-9]{12}", figi)
        or not re.fullmatch(r"[A-Z]{3}", currency) or type(lot) is not int or not 1 <= lot < 2 ** 31
        or not 1 <= quantity * lot < 2 ** 63 or instrument.get("instrumentKind") != "INSTRUMENT_TYPE_SHARE"
        or instrument.get("instrumentType", "share") != "share" or instrument.get("apiTradeAvailableFlag") is not True
        or instrument.get("buyAvailableFlag" if buy else "sellAvailableFlag") is not True
        or instrument.get("tradingStatus") != normal or instrument.get("requiredTests") != []
        or any(instrument.get(key) is not False for key in ("blockedTcaFlag", "otcFlag", "forQualInvestorFlag"))
    ):
        raise OrderEvidenceError("Unverified share identity, sizing or trading eligibility")

    increment = _Record(config, instrument.get("minPriceIncrement"))
    _CheckInstrumentAliases(increment, uid, figi)
    tick = DecodeQuotation(increment, unit=currency)

    if tick.value <= 0:
        raise OrderEvidenceError("Invalid price increment")

    price = None

    if limit:
        raw = body.get("price")

        if not isinstance(raw, Mapping) or body.get("priceType") != "PRICE_TYPE_CURRENCY":
            raise OrderEvidenceError("Expected a settlement-currency limit")

        price = DecodeQuotation(raw, unit=currency)
        EncodeOrderPrice(price, tick=tick, rounding=TickRounding.EXACT)

    status = _Record(config, post(prefix + "MarketDataService/GetTradingStatus", {"instrumentId": uid}), instrument_id=uid)
    _CheckInstrumentAliases(status, uid, figi)

    if (
        status.get("instrumentUid") != uid or status.get("figi") != figi or status.get("tradingStatus") != normal
        or status.get("apiTradeAvailableFlag") is not True or status.get("onlyBestPrice") is not False
        or status.get("limitOrderAvailableFlag" if limit else "marketOrderAvailableFlag") is not True
    ):
        raise OrderEvidenceError("Trading status does not authorize this order")

    def CheckCurrency(url: str, request: Payload) -> Payload:
        """Bind the non-margin estimate to the verified settlement currency and instrument."""

        payload = _Record(config, post(url, request), instrument_id=uid)
        _CheckInstrumentAliases(payload, uid, figi)

        if payload.get("currency") not in (currency, currency.lower()):
            raise OrderEvidenceError("Lot ceiling is outside instrument scope")

        for field in ("price", "buyLimits", "buyMarginLimits", "sellLimits", "sellMarginLimits"):
            record = payload.get(field)

            if isinstance(record, Mapping):
                _CheckInstrumentAliases(record, uid, figi)
                buying_power = record.get("buyMoneyAmount")

                if isinstance(buying_power, Mapping):
                    _CheckInstrumentAliases(buying_power, uid, figi)

        return payload

    limits = ReadMaxLots(config, MaxLotsRequest(uid, price), CheckCurrency)
    ceiling = limits.sell_max_lots

    if buy:
        ceiling = limits.buy_max_lots if limit else limits.buy_max_market_lots

    if ceiling is None or quantity > ceiling:
        raise OrderEvidenceError("Insufficient verified non-margin capacity")

    return _Share(uid, figi, currency)


def _Async(config: SessionConfig, post: Post, submit: str, lookup: str, body: Payload, share: _Share) -> OrderResult:
    """Send once and look up the original key, including after an interrupted response."""

    key = _Key(body["orderId"])
    intent = None
    reported = ""

    try:
        receipt = post(submit, body)

        if "tradeIntentId" in receipt:
            raw_intent = receipt["tradeIntentId"]

            # Sandbox can encode the optional protobuf string with its empty default.
            if not (config.account.environment is Environment.SANDBOX and type(raw_intent) is str and raw_intent == ""):
                intent = _Identifier(raw_intent)

        reported = _Identifier(receipt.get("executionReportStatus"))
        acknowledged = (
            set(receipt) <= {"orderRequestId", "tradeIntentId", "executionReportStatus"}
            and receipt.get("orderRequestId") == key
            and reported in {
                "EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "EXECUTION_REPORT_STATUS_FILL",
                "EXECUTION_REPORT_STATUS_REJECTED", "EXECUTION_REPORT_STATUS_CANCELLED",
            }
            and intent != key
        )

    except (TransportError, ValueError):
        acknowledged = False

    try:
        state = _Read(config, post, lookup, StateRequest(key, "request"))

    except (TransportError, ValueError):
        return OrderResult(acknowledged, (None,))

    # A limit state must prove the original price even if the request UUID matches.
    initial_price = (
        EncodeQuotation(Quotation(state.initial_price.amount, "native")) if state.initial_price is not None else None
    )

    if (
        (acknowledged and state.exchange_id == intent) or state.figi != share.figi or state.instrument_uid != share.uid
        or state.currency not in (None, share.currency)
        or ("price" in body and initial_price != body["price"])
        or state.direction != body["direction"] or state.order_type != body["orderType"]
        or str(state.requested) != body["quantity"] or body["instrumentId"] != state.instrument_uid
    ):
        return OrderResult(acknowledged, (None,))

    # A NEW receipt may progress to any exchange result. A terminal receipt cannot change.
    if acknowledged and reported != "EXECUTION_REPORT_STATUS_NEW":
        if reported == "EXECUTION_REPORT_STATUS_PARTIALLYFILL":
            acknowledged = state.executed > 0 and state.status in ("PARTIALLYFILL", "FILL", "CANCELLED")

        else:
            acknowledged = reported == "EXECUTION_REPORT_STATUS_" + state.status

    return OrderResult(acknowledged, (state,))


def _RunOrder(
    selection: AccountSelection, environment: Environment, post: Post, operation: Operation[Any, Any],
    request: dict[str, object], attempted: set[str],
) -> OrderState | OrderResult:
    """Execute within one serialized client call. Never repeat a write or change origins."""

    if operation is not READ_STATE and operation is not POST_ASYNC and operation is not CANCEL_BATCH:
        raise ValueError("Unsupported order operation. Native replacement awaits #109 and #236")

    account = selection.account

    if (
        selection.status is not SelectionStatus.SELECTED_EXPLICIT or account is None or selection.directory is None
        or account.provider != "t-invest" or account.environment is not environment
    ):
        raise AccountSelectionError(selection)

    base, listing, lookup, submit, cancel = _ROUTES[environment]
    config = SessionConfig(account, base)
    prefix = base + _PREFIX
    account_id = account.account_id

    if operation is READ_STATE:
        return _Read(config, post, prefix + lookup, request)

    if not any(row.account == account and row.is_open and row.access is AccountAccess.FULL for row in selection.directory.entries):
        raise PermissionError("Order changes require full account access")

    body = {**request, "accountId": account_id}
    key = _Key(body["orderId"] if operation is POST_ASYNC else body["idempotencyKey"])

    if key in attempted:
        raise ValueError("Order key already attempted. Reconcile by reading state")

    if operation is POST_ASYNC:
        try:
            share = _CheckShare(config, post, body)

        except InstrumentSelectionError as error:
            raise OrderEvidenceError(f"{error}. Specify an instrument UID.") from None

        except (ValueError, TypeError):
            raise OrderEvidenceError("Unable to verify share terms and non-margin lot ceiling") from None

        attempted.add(key)

        return _Async(config, post, prefix + submit, prefix + lookup, {**body, "instrumentId": share.uid}, share)

    try:
        targets = _Targets(config, post, post(prefix + listing, {"accountId": account_id}), body)

    except InstrumentSelectionError as error:
        raise OrderEvidenceError(f"{error}. Specify an instrument UID.") from None

    except (ValueError, TypeError):
        raise OrderEvidenceError("Unable to verify the targeted orders") from None

    attempted.add(key)

    try:
        acknowledged = post(prefix + cancel, body) == {"orderRequestId": key}

    except (TransportError, ValueError):
        acknowledged = False

    return OrderResult(
        acknowledged, tuple(_Reconcile(config, post, prefix + lookup, item) for item in targets),
    )
