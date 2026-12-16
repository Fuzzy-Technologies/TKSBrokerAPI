"""Read an estimated order price without placing an order."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from tksbrokerapi.connectors.contract import Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.quotations import (
    DecodeMoney,
    DecodeQuotation,
    EncodeQuotation,
)
from tksbrokerapi.cost_evidence import (
    DecodeTInvestOrderPreview,
    EvidenceScope,
    OrderPricePreview,
    PreviewRequest,
    TradeSide,
)
from tksbrokerapi.domain.money import _CurrencyCode

_ROUTES = {
    Environment.LIVE: "OrdersService/GetOrderPrice",
    Environment.SANDBOX: "SandboxService/GetSandboxOrderPrice",
}


def ReadOrderPrice(
    config: SessionConfig,
    request: PreviewRequest,
    post: Callable[[str, Mapping[str, object]], Mapping[str, object]],
) -> OrderPricePreview:
    """Bind account, instrument, side, quantity and limit price to one preview."""

    if type(request) is not PreviewRequest:
        raise TypeError("expected a limit preview request")
    PreviewRequest.__post_init__(request)
    if request.lots >= 2**63 or request.instrument_id != request.instrument_id.strip():
        raise ValueError("invalid T-Invest preview quantity or instrument")
    price = request.limit_price
    if (
        price.unit not in ("percent", "points")
        and _CurrencyCode(price.unit) != price.unit
    ):
        raise ValueError("expected a canonical price unit")
    route = _ROUTES[config.account.environment]
    direction = (
        "ORDER_DIRECTION_BUY"
        if request.side is TradeSide.BUY
        else "ORDER_DIRECTION_SELL"
    )
    payload = post(
        f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{route}",
        {
            "accountId": config.account.account_id,
            "instrumentId": request.instrument_id,
            "quantity": str(request.lots),
            "direction": direction,
            "price": EncodeQuotation(price),
        },
    )
    if not isinstance(payload, Mapping):
        raise TypeError("expected a T-Invest order preview object")
    expected = {
        "accountId": config.account.account_id,
        "brokerAccountId": config.account.account_id,
        "instrumentId": request.instrument_id,
        "direction": direction,
        "nextCursor": "",
        "nextPageToken": "",
    }
    records = [
        payload,
        *(value for value in payload.values() if isinstance(value, Mapping)),
    ]
    for record in records:
        if (
            any(record.get(key, value) != value for key, value in expected.items())
            or record.get("hasNext", False) is not False
        ):
            raise ValueError("incomplete or inconsistent T-Invest order preview")
        if "quantity" in record and record["quantity"] not in (
            request.lots,
            str(request.lots),
        ):
            raise ValueError("unexpected T-Invest preview quantity")
    lots = payload.get("lotsRequested")
    if not (
        type(lots) is int
        and lots == request.lots
        or type(lots) is str
        and lots == str(request.lots)
    ):
        raise ValueError("unexpected T-Invest preview quantity")

    # The v1 response has no price field. An optional echo may only corroborate the request.
    if "price" in payload:
        echoed = payload["price"]

        if (
            not isinstance(echoed, Mapping) or set(echoed) != {"units", "nano"}
            or DecodeQuotation(echoed, unit=price.unit) != price
        ):
            raise ValueError("unexpected T-Invest preview price")

    normalized = dict(payload)
    extra_bond = payload.get("extraBond")
    accrued = None

    if price.unit == "percent":
        if payload.get("extraFuture") is not None:
            raise ValueError("conflicting T-Invest bond and futures preview")

        if not isinstance(extra_bond, Mapping) or not isinstance(extra_bond.get("aciValue"), Mapping):
            raise ValueError("a bond preview requires explicit extraBond.aciValue")

        nested = extra_bond["aciValue"]
        accrued = DecodeMoney(nested)

        if "aciValue" in payload:
            flat = payload["aciValue"]

            if not isinstance(flat, Mapping) or DecodeMoney(flat) != accrued:
                raise ValueError("conflicting T-Invest bond accrued interest")

        normalized["aciValue"] = nested

    elif extra_bond is not None or payload.get("aciValue") is not None:
        raise ValueError("unexpected bond accrued interest for a non-bond quote")

    result = DecodeTInvestOrderPreview(
        request, normalized, EvidenceScope(config.account, route, datetime.now(UTC))
    )

    if result.accrued_interest != accrued:
        raise ValueError("inexact T-Invest bond accrued interest")

    if (
        price.unit not in ("percent", "points")
        and result.clean_amount.currency != price.unit
    ):
        raise ValueError("T-Invest preview currency differs from the limit")
    return result
