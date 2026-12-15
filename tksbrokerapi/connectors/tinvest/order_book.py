"""Normalize one T-Invest GetOrderBook response without transport or account reads.

The market data FAQ defines quantity in lots and a bond price as a percentage
of outstanding nominal. Only orderbookTs timestamps the entire ladder.
https://developer.tbank.ru/invest/services/quotes/faq_marketdata
https://developer.tbank.ru/invest/services/quotes/marketdata
"""

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal

from tksbrokerapi.connectors.contract import SessionConfig
from tksbrokerapi.connectors.order_book import BookRequest
from tksbrokerapi.connectors.tinvest.mapping import (
    Row,
    _Count,
    _Identifiers,
    _Required,
    _Timestamp,
)
from tksbrokerapi.connectors.tinvest.quotations import DecodeQuotation
from tksbrokerapi.depth import BookLevel, OrderBook
from tksbrokerapi.domain.money import _CurrencyCode

_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.([0-9]{1,9}))?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _ExchangeTime(raw: str, observed_at: datetime) -> datetime:
    """Floor nanoseconds to the earlier microsecond, retaining the original in extensions."""

    match = _STAMP.fullmatch(raw)

    if match is None:
        raise ValueError("invalid T-Invest orderbookTs")

    stamp = _Timestamp(raw)

    if stamp is None:
        raise ValueError("missing T-Invest orderbookTs")

    remainder = (match.group(1) or "")[6:]

    if stamp == observed_at and int(remainder or "0"):
        raise ValueError("exchange quote is newer than its receipt")

    return stamp


def DecodeOrderBook(
    config: SessionConfig, request: BookRequest, payload: Row, *, observed_at: datetime,
) -> OrderBook:
    """Decode a synchronized REST response in the listing's explicit price convention.

    Require matching depth, currency and identifiers. Reject partial reads
    and contradictory evidence. A missing exchange timestamp remains unknown.
    """

    if not isinstance(config, SessionConfig) or not isinstance(request, BookRequest):
        raise TypeError("expected session configuration and book selection")

    account = config.account
    terms = request.terms
    listing = terms.listing
    instrument = listing.instrument

    if account.provider != "t-invest" or instrument.provider != account.provider:
        raise ValueError("expected T-Invest session and listing")

    if request.depth >= 2 ** 31:
        raise ValueError("T-Invest depth exceeds int32 range")

    identifiers = (instrument.primary, *instrument.aliases)
    expected = {item.namespace: item.value for item in identifiers}

    if len(expected) != len(identifiers) or instrument.primary.namespace not in ("figi", "instrument_uid"):
        raise ValueError("expected unambiguous T-Invest identifiers")

    selectors = {
        "instrumentUid": expected.get("instrument_uid"), "uid": expected.get("instrument_uid"),
        "figi": expected.get("figi"), "ticker": listing.symbol, "classCode": listing.board,
    }

    def Message(value: object) -> Row:
        """Check each consumed envelope, level and nested price before decoding."""

        if not isinstance(value, Mapping):
            raise TypeError("expected a T-Invest order book object")

        if "code" in value or "error" in value:
            raise RuntimeError("T-Invest returned an order book error")

        if (
            value.get("hasNext", False) is not False
            or value.get("nextCursor", "") != "" or value.get("nextPageToken", "") != ""
            or value.get("partial", False) is not False or value.get("isPartial", False) is not False
            or value.get("isConsistent", True) is not True
        ):
            raise ValueError("incomplete order book response")

        if (
            value.get("provider", account.provider) != account.provider
            or value.get("environment", account.environment) != account.environment
            or value.get("accountId", account.account_id) != account.account_id
            or value.get("brokerAccountId", account.account_id) != account.account_id
        ):
            raise ValueError("order book account mismatch")

        if "instrumentId" in value and _Required(value, "instrumentId") not in expected.values():
            raise ValueError("order book instrument mismatch")

        for key, target in selectors.items():
            if key in value and _Required(value, key) != target:
                raise ValueError("order book instrument mismatch")

        for key in ("priceCurrency", "currency"):
            if key in value and _CurrencyCode(_Required(value, key)) != terms.currency:
                raise ValueError("order book currency mismatch")

        if "orderbookTs" in value and value["orderbookTs"] != payload.get("orderbookTs"):
            raise ValueError("unsynchronized order book")

        return value

    row = Message(payload)
    _Identifiers(row)
    _Required(row, "priceCurrency")

    if _Count(row, "depth", positive=True) != request.depth:
        raise ValueError("order book depth mismatch")

    if "lot" in row and _Count(row, "lot", positive=True) != listing.lot_size:
        raise ValueError("order book lot size changed")

    raw = _Required(row, "orderbookTs") if "orderbookTs" in row else None
    quoted_at = _ExchangeTime(raw, observed_at) if raw else None
    levels = []

    ladders: tuple[tuple[str, Literal["bid", "ask"]], ...] = (("bids", "bid"), ("asks", "ask"))

    for key, side in ladders:
        ladder = row.get(key)

        if not isinstance(ladder, list) or len(ladder) > request.depth:
            raise ValueError("expected both ladders within the requested depth")

        for item in ladder:
            level = Message(item)
            raw_price = Message(level.get("price"))

            if "currency" in raw_price or "priceCurrency" in raw_price:
                raise ValueError("order book price must be a Quotation without currency fields")

            price = DecodeQuotation(raw_price, unit=terms.quote_unit)
            quantity = _Count(level, "quantity", positive=True)

            if quantity is None:
                raise ValueError("missing order book quantity")

            levels.append(BookLevel(side, price, quantity))

    return OrderBook(
        account, "MarketDataService/GetOrderBook", observed_at, tuple(levels),
        terms=terms, depth=request.depth, quoted_at=quoted_at,
        extensions=(("orderbookTs", raw),) if raw else (),
    )
