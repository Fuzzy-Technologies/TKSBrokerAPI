"""Read the estimated charges for a limit price without placing an order.

https://developer.tbank.ru/invest/api/orders-service-get-order-price
https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-order-price
https://developer.tbank.ru/invest/api/instruments-service-bond-by
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.mapping import _Count, _Identifiers, _Required
from tksbrokerapi.connectors.tinvest.quotations import EncodeQuotation
from tksbrokerapi.connectors.tinvest.reads import CheckInstrumentAliases, ResolveReadingInstrument
from tksbrokerapi.cost_evidence import (
    DecodeTInvestOrderPreview,
    EvidenceScope,
    OrderPricePreview,
    PreviewRequest,
    TradeSide,
    _MoneyValue,
)
from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation, _CurrencyCode

_ROUTES = {
    Environment.LIVE: "OrdersService/GetOrderPrice",
    Environment.SANDBOX: "SandboxService/GetSandboxOrderPrice",
}
_BOND_ID_TYPES = {"instrument_uid": "INSTRUMENT_ID_TYPE_UID", "figi": "INSTRUMENT_ID_TYPE_FIGI"}

type _Post = Callable[[str, Mapping[str, object]], Mapping[str, object]]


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

    if price.unit != "percent":
        EncodeQuotation(owned_request.limit_price)

    selection = getattr(request, "_bond_selection", None)

    if selection is not None:
        if type(selection) is not tuple or len(selection) != 3 or price.unit != "percent":
            raise TypeError("expected a scoped bond preview selection")

        namespace, lot, nominal = selection

        if (
            type(namespace) is not str or namespace not in _BOND_ID_TYPES or type(lot) is not int or lot <= 0
            or type(nominal) is not Money or type(nominal.amount) is not Decimal or type(nominal.currency) is not str
        ):
            raise TypeError("invalid bond preview selection")

        object.__setattr__(owned_request, "_bond_selection", (namespace, lot, Money(nominal.amount, nominal.currency)))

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


def _CheckRecord(record: Mapping[str, object], expected: Mapping[str, object]) -> None:
    """Reject explicit scope disagreements and incomplete response records."""

    if (
        any(record.get(key, value) != value for key, value in expected.items())
        or record.get("isPartial", False) is not False or record.get("isConsistent", True) is not True
        or record.get("partial", False) is not False or record.get("hasNext", False) is not False
    ):
        raise ValueError("incomplete or inconsistent T-Invest order preview")


def _BondLimit(
    prefix: str, request: PreviewRequest, scope: Mapping[str, object], post: _Post, *,
    instrument_id: str, uid: str | None, figi: str | None,
) -> tuple[Quotation, Money, int, str | None, str | None]:
    """Resolve current terms on the same transport before encoding a bond limit."""

    selection = getattr(request, "_bond_selection", None)
    namespace = "instrument_uid" if uid else "figi"

    if uid is None and selection is None and len(instrument_id) == 36:
        namespace = "instrument_uid"

    payload = _SnapshotResponse(post(prefix + "InstrumentsService/BondBy", {
        "idType": _BOND_ID_TYPES[namespace], "id": instrument_id,
    }))
    instrument = payload.get("instrument")

    if not isinstance(instrument, dict):
        raise TypeError("T-Invest BondBy requires the selected instrument record")

    for record in (payload, instrument):
        _CheckRecord(record, scope)

        if "code" in record or "error" in record:
            raise RuntimeError("T-Invest returned a bond terms error")

    identifiers = dict(_Identifiers(instrument))

    if identifiers.get(namespace) != instrument_id:
        raise ValueError("T-Invest BondBy differs from the requested instrument")

    CheckInstrumentAliases((payload, instrument), uid=uid, figi=figi, instrument_id=instrument_id)

    kind = instrument.get("instrumentKind", "INSTRUMENT_TYPE_BOND")

    if instrument.get("instrumentType", "bond") != "bond" or not (
        kind == "INSTRUMENT_TYPE_BOND" or type(kind) is int and kind == 1
    ):
        raise ValueError("T-Invest BondBy requires a bond")

    lot = _Count(instrument, "lot", positive=True)
    nominal = _MoneyValue(instrument.get("nominal"), "BondBy.nominal")
    currency = _CurrencyCode(_Required(instrument, "currency"))

    if lot is None or lot >= 2 ** 31:
        raise ValueError("T-Invest BondBy requires a positive int32 lot size")

    if selection is not None and (lot, nominal) != selection[1:]:
        raise ValueError("T-Invest BondBy differs from the selected lot size or nominal")

    if nominal.currency != currency:
        raise ValueError("T-Invest bond preview requires a verified conversion to the settlement currency")

    units = request.lots * lot
    per_bond = CleanBondValue(request.limit_price, nominal)
    return (
        Quotation(per_bond.amount, currency), CleanBondValue(request.limit_price, nominal, units=units), units,
        identifiers.get("instrument_uid", uid), identifiers.get("figi", figi),
    )


def ReadOrderPrice(
    config: SessionConfig,
    request: PreviewRequest,
    post: _Post,
) -> OrderPricePreview:
    """Bind the price, side and size to one response on the current session."""

    config, request = _SnapshotRequest(config, request)
    account = config.account

    if account.provider != "t-invest":
        raise TypeError("expected a T-Invest limit preview request")

    price = request.limit_price
    route = _ROUTES[account.environment]
    direction = "ORDER_DIRECTION_BUY" if request.side is TradeSide.BUY else "ORDER_DIRECTION_SELL"
    prefix = f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1."
    selection = getattr(request, "_bond_selection", None)

    if selection is not None and selection[0] == "instrument_uid":
        instrument_id, uid, figi = request.instrument_id, request.instrument_id, None

    else:
        instrument_id, uid, figi = ResolveReadingInstrument(config, post, request.instrument_id)

    expected = {
        "provider": account.provider, "environment": account.environment,
        "accountId": account.account_id, "brokerAccountId": account.account_id,
        "instrumentId": instrument_id, "nextCursor": "", "nextPageToken": "",
    }
    terms = None
    wire_price = price

    if price.unit == "percent":
        terms = _BondLimit(prefix, request, expected, post, instrument_id=instrument_id, uid=uid, figi=figi)
        wire_price, _, _, uid, figi = terms

    payload = _SnapshotResponse(post(prefix + route, {
        "accountId": account.account_id, "instrumentId": instrument_id,
        "quantity": str(request.lots), "direction": direction, "price": EncodeQuotation(wire_price),
    }))
    scope = EvidenceScope(account, route, datetime.now(UTC))
    expected["direction"] = direction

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

    CheckInstrumentAliases(records, uid=uid, figi=figi, instrument_id=instrument_id)

    for record in records:
        _CheckRecord(record, expected)

        if "quantity" in record:
            lots = record["quantity"]

            if type(lots) not in (int, str) or lots not in (request.lots, str(request.lots)):
                raise ValueError("unexpected T-Invest preview quantity")

    # The current terms authorize this dispatch. The returned evidence keeps the original limit.
    result = DecodeTInvestOrderPreview(
        PreviewRequest(request.instrument_id, request.side, request.lots, price),
        payload, scope, require_lots=True, bond_cash_price=wire_price if terms is not None else None,
    )

    if terms is not None:
        _, clean_amount, units, _, _ = terms

        if result.clean_amount != clean_amount:
            raise ValueError("T-Invest bond preview clean amount differs from the requested limit and units")

        result._BondAccrual(units)

    if price.unit not in ("percent", "points") and result.clean_amount.currency != price.unit:
        raise ValueError("T-Invest preview currency differs from the limit")

    return result
