"""Read the estimated charges for a limit price without placing an order.

https://developer.tbank.ru/invest/api/orders-service-get-order-price
https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-order-price
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.quotations import EncodeQuotation
from tksbrokerapi.cost_evidence import (
    DecodeTInvestOrderPreview,
    EvidenceScope,
    OrderPricePreview,
    PreviewRequest,
    TradeSide,
)
from tksbrokerapi.domain.money import Quotation, _CurrencyCode

_ROUTES = {
    Environment.LIVE: "OrdersService/GetOrderPrice",
    Environment.SANDBOX: "SandboxService/GetSandboxOrderPrice",
}


def _SnapshotRequest(config: SessionConfig, request: PreviewRequest) -> tuple[SessionConfig, PreviewRequest]:
    """Own one exact account, endpoint and order request before transport acquisition."""

    if type(config) is not SessionConfig or type(config.account) is not AccountRef:
        raise TypeError("expected an exact T-Invest session configuration")

    raw_account = config.account
    provider = raw_account.provider
    environment = raw_account.environment
    account_id = raw_account.account_id
    endpoint = config.endpoint

    if (
        type(provider) is not str or type(environment) is not Environment
        or type(account_id) is not str or type(endpoint) is not str
    ):
        raise TypeError("T-Invest preview scope requires exact scalar fields")

    account = AccountRef(provider, environment, account_id)
    owned_config = SessionConfig(account, endpoint)

    return owned_config, PreparePreviewRequest(request)


def PreparePreviewRequest(request: PreviewRequest) -> PreviewRequest:
    """Detach the exact limit request and verify its wire representation before discovery."""

    if type(request) is not PreviewRequest:
        raise TypeError("expected a T-Invest limit preview request")

    instrument_id = request.instrument_id
    side = request.side
    lots = request.lots
    price = request.limit_price

    if (
        type(instrument_id) is not str or type(side) is not TradeSide or type(lots) is not int
        or type(price) is not Quotation or type(price.value) is not Decimal or type(price.unit) is not str
    ):
        raise TypeError("T-Invest preview request requires exact scalar fields")

    owned_request = PreviewRequest(instrument_id, side, lots, Quotation(price.value, price.unit))

    if lots >= 2 ** 63 or instrument_id != instrument_id.strip():
        raise ValueError("invalid T-Invest preview quantity or instrument")

    if price.unit not in ("percent", "points") and _CurrencyCode(price.unit) != price.unit:
        raise ValueError("expected a canonical price unit")

    EncodeQuotation(owned_request.limit_price)

    return owned_request


def _SnapshotResponse(raw: Mapping[str, object]) -> dict[str, object]:
    """Detach one ordinary JSON object and reject stateful mapping shells."""

    if type(raw) is not dict:
        raise TypeError("expected an exact T-Invest order preview object")

    result: dict[str, object] = {}

    for key, value in raw.items():
        if type(key) is not str:
            raise TypeError("T-Invest order preview keys must be exact strings")

        if isinstance(value, Mapping):
            value = _SnapshotResponse(value)

        result[key] = value

    return result


def ReadOrderPrice(
    config: SessionConfig,
    request: PreviewRequest,
    post: Callable[[str, Mapping[str, object]], Mapping[str, object]],
) -> OrderPricePreview:
    """Bind the price, side and size to one response on the current session."""

    config, request = _SnapshotRequest(config, request)
    account = config.account

    if account.provider != "t-invest":
        raise TypeError("expected a T-Invest limit preview request")

    price = request.limit_price
    route = _ROUTES[account.environment]
    direction = "ORDER_DIRECTION_BUY" if request.side is TradeSide.BUY else "ORDER_DIRECTION_SELL"
    payload = post(f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{route}", {
        "accountId": account.account_id, "instrumentId": request.instrument_id,
        "quantity": str(request.lots), "direction": direction, "price": EncodeQuotation(price),
    })
    payload = _SnapshotResponse(payload)
    scope = EvidenceScope(account, route, datetime.now(UTC))

    expected = {
        "provider": account.provider, "environment": account.environment,
        "accountId": account.account_id, "brokerAccountId": account.account_id,
        "instrumentId": request.instrument_id, "direction": direction,
        "nextCursor": "", "nextPageToken": "",
    }

    records = [payload, *(value for value in payload.values() if isinstance(value, Mapping))]
    bond = payload.get("extraBond")

    if payload.get("extraFuture") is not None and price.unit != "points":
        raise ValueError("unexpected T-Invest futures extension for a spot preview")

    if price.unit == "percent":
        if not isinstance(bond, Mapping) or not isinstance(bond.get("aciValue"), Mapping):
            raise ValueError("a bond preview requires explicit extraBond.aciValue")

        if "aciValue" in payload and payload["aciValue"] is None:
            raise ValueError("conflicting T-Invest bond accrued interest")

    elif bond is not None or payload.get("aciValue") is not None:
        raise ValueError("unexpected bond accrued interest for a non-bond quote")

    if isinstance(bond, Mapping):
        records.extend(value for value in bond.values() if isinstance(value, Mapping))

    for record in records:
        if (
            any(record.get(key, value) != value for key, value in expected.items())
            or record.get("isPartial", False) is not False or record.get("isConsistent", True) is not True
            or record.get("partial", False) is not False or record.get("hasNext", False) is not False
        ):
            raise ValueError("incomplete or inconsistent T-Invest order preview")

        if "quantity" in record:
            lots = record["quantity"]

            if type(lots) not in (int, str) or lots not in (request.lots, str(request.lots)):
                raise ValueError("unexpected T-Invest preview quantity")

    result = DecodeTInvestOrderPreview(request, payload, scope, require_lots=True)

    if price.unit not in ("percent", "points") and result.clean_amount.currency != price.unit:
        raise ValueError("T-Invest preview currency differs from the limit")

    return result
