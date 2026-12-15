"""Verify order book normalization and scoped reuse without a transport or a live account."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.order_book import (
    READ_ORDER_BOOK,
    BookRequest,
    ReadOrderBook,
)
from tksbrokerapi.connectors.tinvest.order_book import DecodeOrderBook
from tksbrokerapi.depth import BookTerms, DepthStatus, EstimateDepth
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import InstrumentTerms

_ACCOUNT = AccountRef("t-invest", Environment.SANDBOX, "fixture")
_CONFIG = SessionConfig(_ACCOUNT, "memory://book")
_EXCHANGE = datetime(2026, 12, 14, 11, 0, tzinfo=UTC)
_RECEIVED = _EXCHANGE + timedelta(seconds=1)
_REFERENCE = InstrumentRef(
    "t-invest", NativeIdentifier("instrument_uid", "fixture-uid"), (NativeIdentifier("figi", "fixture-figi"),),
)
_LISTING = InstrumentTerms(_REFERENCE, "DEMO", "BOARD", "EXAMPLE", 10, Quotation("0.01", "RUB"))
_TERMS = BookTerms(_LISTING, InstrumentKind.SHARE, "RUB")
_REQUEST = BookRequest(_TERMS, 10)


def _Payload() -> dict:
    """Supply one exchange timestamp, a different last-trade time and synthetic price ladders."""

    return {
        "figi": "fixture-figi", "instrumentUid": "fixture-uid", "ticker": "DEMO", "classCode": "BOARD",
        "depth": 10, "priceCurrency": "rub", "orderbookTs": "2026-12-14T14:00:00+03:00",
        "lastPriceTs": "2026-12-14T11:00:01Z", "lastPrice": {"units": "998", "nano": 0},
        "bids": [
            {"quantity": "2", "price": {"units": "100", "nano": 0}},
            {"quantity": 1, "price": {"units": "99", "nano": 0}},
        ],
        "asks": [{"quantity": "1", "price": {"units": "102", "nano": 0}}],
    }


def _Decode(payload, request=_REQUEST):
    """Keep the incoming receipt time distinct from both exchange and trade times."""

    return DecodeOrderBook(_CONFIG, request, payload, observed_at=_RECEIVED)


def _Value(book, side="sell", lots=3, terms=_TERMS):
    """Evaluate the same price evidence without a session or a clock."""

    return EstimateDepth(
        account=_ACCOUNT, terms=terms, side=side, lots=lots, book=book,
        as_of=_RECEIVED, max_age=timedelta(seconds=1),
    )


def test_RecordingConnectorAndReplay():
    """One read supports multiple sizes, both sides and replay after closing the session."""

    calls = []
    raw = _Payload()

    def Read(request):
        """Bind only the market data operation and count every dispatch."""

        calls.append(request)

        return _Decode(raw, request)

    with ConnectorSession(_CONFIG, (READ_ORDER_BOOK.Bind(Read),)) as session:
        assert session.Capabilities() == (Capability.MARKET_DATA,)
        book = ReadOrderBook(session, _REQUEST)
        assert book.quoted_at == _EXCHANGE and book.observed_at == _RECEIVED
        assert book.source == "MarketDataService/GetOrderBook" and book.revision is None
        raw["bids"][0]["price"]["units"] = "500"
        assert _Value(book).gross_cash == Money(2990, "RUB"), "A mutable response changed the stored evidence"
        assert _Value(book, lots=4).uncovered_lots == 1
        assert _Value(book, side="buy", lots=1).gross_cash == Money(1020, "RUB")
        assert ReadOrderBook(session, _REQUEST, snapshot=book) is book

    assert _Value(ReadOrderBook(session, _REQUEST, snapshot=book)).spread_impact == Money(30, "RUB")
    assert calls == [_REQUEST], "Calculations and supplied snapshots must not issue a second read"


def test_IndependentConnectorAndUnsupportedRead():
    """The operation also accepts providers whose canonical ID is a local symbol."""

    config = SessionConfig(replace(_ACCOUNT, provider="memory"), "memory://anonymous")
    instrument = InstrumentRef("memory", NativeIdentifier("symbol", "DEMO"))
    request = replace(_REQUEST, terms=replace(_TERMS, listing=replace(_LISTING, instrument=instrument)))
    fixture = replace(_Decode(_Payload()), terms=request.terms, account=config.account)
    calls = []

    def Read(selection):
        """Observe dispatch without installing execution or adapter capabilities."""

        calls.append(selection)

        return fixture

    with ConnectorSession(config, (READ_ORDER_BOOK.Bind(Read),)) as session:
        with pytest.raises(ValueError, match="provider"):
            ReadOrderBook(session, _REQUEST)

        value = EstimateDepth(
            account=config.account, terms=request.terms, side="sell", lots=3,
            book=ReadOrderBook(session, request), as_of=_RECEIVED, max_age=timedelta(seconds=2),
        )
        assert calls == [request] and value.gross_cash == Money(2990, "RUB")

    with ConnectorSession(config, ()) as session, pytest.raises(UnsupportedOperation):
        ReadOrderBook(session, request)

    with pytest.raises(ValueError, match="T-Invest"):
        DecodeOrderBook(config, request, _Payload(), observed_at=_RECEIVED)


def test_ScopeGuardAppliesToFreshAndReplayedReads():
    """The same account, depth and listing checks guard a handler and preloaded data."""

    book = _Decode(_Payload())

    for invalid in (
        replace(book, account=replace(_ACCOUNT, account_id="other")),
        replace(book, account=replace(_ACCOUNT, environment=Environment.LIVE)),
        replace(book, depth=20),
        replace(book, terms=replace(_TERMS, listing=replace(_LISTING, lot_size=5))),
    ):
        binding = READ_ORDER_BOOK.Bind(lambda request, result=invalid: result)

        with ConnectorSession(_CONFIG, (binding,)) as session, pytest.raises(ValueError):
            ReadOrderBook(session, _REQUEST)

        with ConnectorSession(_CONFIG, ()) as session, pytest.raises(ValueError):
            ReadOrderBook(session, _REQUEST, snapshot=invalid)

    for size in (0, True, 2.5):
        with pytest.raises(ValueError):
            BookRequest(_TERMS, size)


def test_PercentBookAndNanoPrecision():
    """A normalized T-Invest bond level uses exact nominal and full wire precision."""

    listing = replace(_LISTING, tick=Quotation("0.000000001", "percent"))
    terms = BookTerms(listing, InstrumentKind.BOND, "rub", Money(125, "rub"))
    payload = _Payload()
    payload["bids"][0]["price"]["nano"] = 1
    book = _Decode(payload, BookRequest(terms, 10))
    assert book.rows[0].price == Quotation("100.000000001", "percent")
    assert _Value(book, lots=1, terms=terms).gross_cash == Money("1250.0000000125", "RUB")


@pytest.mark.parametrize("ladder", ["bids", "asks"])
@pytest.mark.parametrize("currency_field", ["currency", "priceCurrency"])
def test_RejectNestedPriceCurrencies(ladder, currency_field):
    """Matching RUB on a nested MoneyValue cannot make it a percent-of-par quotation."""

    listing = replace(_LISTING, tick=Quotation("0.01", "percent"))
    terms = BookTerms(listing, InstrumentKind.BOND, "rub", Money(1000, "rub"))
    raw = _Payload()
    raw["bids"] = [{"quantity": "1", "price": {"units": "1000", "nano": 0}}]
    raw["asks"] = [{"quantity": "1", "price": {"units": "1020", "nano": 0}}]
    raw[ladder][0]["price"][currency_field] = "rub"

    with pytest.raises(ValueError, match="Quotation"):
        _Decode(raw, BookRequest(terms, 10))


def test_TimeAndPresence():
    """A trade timestamp never substitutes for the exchange book's time or levels."""

    raw = _Payload()
    del raw["orderbookTs"]
    assert _Value(_Decode(raw)).status == DepthStatus.MISSING_TIME
    raw["orderbookTs"] = "2026-12-14T11:00:00.123456789Z"
    value = _Value(_Decode(raw))
    assert value.quote_age == timedelta(microseconds=876544)
    assert dict(value.book.extensions)["orderbookTs"] == raw["orderbookTs"]
    assert _Value(_Decode(raw | {"asks": []})).status == DepthStatus.ONE_SIDED
    assert _Value(_Decode(raw | {"bids": [], "asks": []})).status == DepthStatus.EMPTY

    for key in ("bids", "asks", "priceCurrency", "depth"):
        incomplete = _Payload()
        del incomplete[key]

        with pytest.raises(ValueError):
            _Decode(incomplete)

    alternate = _Payload()
    alternate["bids"][0]["orderbookTs"] = "2026-12-14T11:00:01Z"

    with pytest.raises(ValueError, match="unsynchronized"):
        _Decode(alternate)

    del raw["instrumentUid"], raw["figi"]

    with pytest.raises(ValueError):
        _Decode(raw)


@pytest.mark.parametrize(("key", "invalid"), [
    ("accountId", "foreign"), ("brokerAccountId", "foreign"), ("provider", "foreign"),
    ("environment", "live"), ("uid", "foreign"), ("instrumentUid", "foreign"),
    ("instrumentId", "foreign"), ("figi", "foreign"), ("classCode", "OTHER"), ("ticker", "OTHER"),
    ("lot", 5), ("depth", 5), ("priceCurrency", "USD"), ("currency", "USD"),
    ("orderbookTs", "2026-12-14T11:00:00"), ("orderbookTs", "2026-12-14"),
    ("orderbookTs", "2026-12-14T11:00:02Z"), ("orderbookTs", "2026-12-14T11:00:01.000000001Z"),
    ("orderbookTs", "2026-12-14T11:00:00.1111111111Z"), ("orderbookTs", None),
    ("asks", {}), ("bids", [None]), ("bids", _Payload()["bids"] * 6),
])
def test_InvalidEnvelope(key, invalid):
    """Fail closed on mismatched scope, contradictory selectors and malformed times."""

    with pytest.raises((ValueError, TypeError)):
        _Decode(_Payload() | {key: invalid})


@pytest.mark.parametrize("changes", [
    {"brokerAccountId": "foreign"}, {"accountId": None}, {"instrumentUid": "foreign"},
    {"currency": "USD"},
    {"error": {}}, {"code": 7}, {"hasNext": True}, {"nextPageToken": "next"},
    {"nextCursor": "next"}, {"isConsistent": False}, {"isPartial": True}, {"partial": True},
])
def test_PartialScopeOrErrorAtAnyConsumedLevel(changes):
    """A usable top level cannot hide mixed evidence deeper in the same response."""

    for index in range(3):
        raw = _Payload()
        target = (raw, raw["bids"][1], raw["asks"][0]["price"])[index]
        target.update(changes)

        with pytest.raises((ValueError, RuntimeError)):
            _Decode(raw)


@pytest.mark.parametrize("quantity", [None, "0", -1, 1.5, True, 2 ** 63])
def test_InvalidQuantity(quantity):
    """Reject malformed lots before computing a weighted cash value."""

    raw = _Payload()
    raw["bids"][0]["quantity"] = quantity

    with pytest.raises(ValueError):
        _Decode(raw)


def test_InvalidSelectionsAndAliases():
    """Reject malformed requests and ambiguous identifiers independently of response content."""

    with ConnectorSession(_CONFIG, ()) as session, pytest.raises(TypeError):
        ReadOrderBook(session, _TERMS)

    with pytest.raises(TypeError):
        _Decode(_Payload(), _TERMS)

    with pytest.raises(ValueError, match="int32"):
        _Decode(_Payload(), BookRequest(_TERMS, 2 ** 31))

    duplicate = replace(_REFERENCE, aliases=(NativeIdentifier("instrument_uid", "another"),))
    terms = replace(_TERMS, listing=replace(_LISTING, instrument=duplicate))

    with pytest.raises(ValueError, match="unambiguous"):
        _Decode(_Payload(), BookRequest(terms, 10))
