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
from tksbrokerapi.connectors.contract import Capability, Environment, Operation
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, EncodeQuotation
from tksbrokerapi.domain.money import Money, Quotation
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

    if "_" in _Identifier(instrument_id):
        raise ValueError("Specify a FIGI or instrument UID for order reconciliation")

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


def _State(row: object, account_id: str) -> OrderState:
    """Validate regular order identity, account scope, lifecycle and cumulative fills."""

    if (
        not isinstance(row, Mapping) or row.get("accountId", account_id) != account_id
        or {"error", "code", "stopOrderId", "stopOrderType"}.intersection(row)
    ):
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

    price = row.get("initialSecurityPrice")

    if "initialSecurityPrice" in row and not isinstance(price, Mapping):
        raise ValueError("Invalid initial order price")

    return OrderState(
        exchange, request, status.removeprefix("EXECUTION_REPORT_STATUS_"), requested, executed, direction,
        _Identifier(row.get("instrumentUid")), _Identifier(row["figi"]) if "figi" in row else None, kind,
        DecodeMoney(price) if isinstance(price, Mapping) else None,
    )


def _Targets(payload: Payload, account_id: str, body: dict[str, object]) -> tuple[OrderState, ...]:
    """Prove the entire scope against one active regular-order snapshot before dispatch."""

    rows = payload.get("orders")

    if set(payload) != {"orders"} or type(rows) is not list:
        raise ValueError("Incomplete order directory")

    indexed: dict[str, OrderState] = {}
    seen: set[str] = set()

    for row in rows:
        state = _State(row, account_id)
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

    return targets


def _Read(post: Post, url: str, account_id: str, body: Payload) -> OrderState:
    """Require positive identity evidence from the named namespace."""

    try:
        state = _State(post(url, {**body, "accountId": account_id}), account_id)

    except (TypeError, ValueError):
        raise OrderEvidenceError("Invalid order state") from None

    actual = state.request_id if body["orderIdType"] == _REQUEST else state.exchange_id

    if actual != body["orderId"]:
        raise OrderEvidenceError("Order lookup returned a different identity")

    return state


def _Reconcile(post: Post, url: str, account_id: str, original: OrderState) -> OrderState | None:
    """Read one selected exchange ID even when a sibling lookup has already failed."""

    try:
        state = _Read(post, url, account_id, StateRequest(original.exchange_id, "exchange"))

    except (TransportError, ValueError):
        return None

    if (
        state.request_id != original.request_id or state.direction != original.direction
        or state.instrument_uid != original.instrument_uid or state.figi != original.figi
        or state.order_type != original.order_type or state.requested != original.requested
        or state.executed < original.executed or state.status == "REJECTED"
        or (original.initial_price is not None and state.initial_price != original.initial_price)
    ):
        return None

    return state


def _Async(post: Post, submit: str, lookup: str, account_id: str, body: Payload) -> OrderResult:
    """Send once and look up the original key, including after an interrupted response."""

    key = _Key(body["orderId"])
    intent = None

    try:
        receipt = post(submit, body)
        intent = _Identifier(receipt.get("tradeIntentId"))
        acknowledged = (
            set(receipt) <= {"orderRequestId", "tradeIntentId", "executionReportStatus"}
            and receipt.get("orderRequestId") == key
            and receipt.get("executionReportStatus", "EXECUTION_REPORT_STATUS_NEW") == "EXECUTION_REPORT_STATUS_NEW"
            and intent != key
        )

    except (TransportError, ValueError):
        acknowledged = False

    try:
        state = _Read(post, lookup, account_id, StateRequest(key, "request"))

    except (TransportError, ValueError):
        return OrderResult(acknowledged, (None,))

    if (
        state.exchange_id == intent
        or (state.initial_price is not None and "price" in body
            and EncodeQuotation(Quotation(state.initial_price.amount, "native")) != body["price"])
        or state.direction != body["direction"] or state.order_type != body["orderType"]
        or str(state.requested) != body["quantity"] or body["instrumentId"] not in (state.instrument_uid, state.figi)
    ):
        return OrderResult(acknowledged, (None,))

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
    prefix = base + _PREFIX
    account_id = account.account_id

    if operation is READ_STATE:
        return _Read(post, prefix + lookup, account_id, request)

    if not any(row.account == account and row.is_open and row.access is AccountAccess.FULL for row in selection.directory.entries):
        raise PermissionError("Order changes require full account access")

    body = {**request, "accountId": account_id}
    key = _Key(body["orderId"] if operation is POST_ASYNC else body["idempotencyKey"])

    if key in attempted:
        raise ValueError("Order key already attempted. Reconcile by reading state")

    if operation is POST_ASYNC:
        attempted.add(key)

        return _Async(post, prefix + submit, prefix + lookup, account_id, body)

    try:
        targets = _Targets(post(prefix + listing, {"accountId": account_id}), account_id, body)

    except (ValueError, TypeError):
        raise OrderEvidenceError("Unable to verify the targeted orders") from None

    attempted.add(key)

    try:
        acknowledged = post(prefix + cancel, body) == {"orderRequestId": key}

    except (TransportError, ValueError):
        acknowledged = False

    return OrderResult(
        acknowledged, tuple(_Reconcile(post, prefix + lookup, account_id, item) for item in targets),
    )
