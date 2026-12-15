"""Verify exact option metadata and instrument discovery without broker access."""

from collections.abc import Mapping
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest

from tksbrokerapi.connectors.bonds import READ_BOND
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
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
from tksbrokerapi.connectors.options import READ_OPTION, ReadOption
from tksbrokerapi.connectors.tinvest.options import OpenTInvestOptions
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.options import (
    ExerciseStyle,
    OptionPayment,
    OptionSettlement,
    OptionSide,
    OptionTerms,
)
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL

_CONFIG = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "client-A"), "https://example.test/rest")
_UID = InstrumentRef("t-invest", NativeIdentifier("instrument_uid", "option-A"))
_POSITION = NativeIdentifier("position_uid", "position-A")
_EXPIRY = datetime(2027, 3, 18, 15, 45, tzinfo=UTC)


def _Row() -> dict[str, object]:
    """Make strike currency, valuation currency, contract multiplier and lot size deliberately different."""

    return {
        "uid": "option-A", "positionUid": "position-A", "ticker": "OPT",
        "basicAsset": "ASSET", "basicAssetPositionUid": "underlying-A",
        "direction": "OPTION_DIRECTION_CALL", "paymentType": "OPTION_PAYMENT_TYPE_PREMIUM",
        "style": "OPTION_STYLE_EUROPEAN", "settlementType": "OPTION_EXECUTION_TYPE_CASH_SETTLEMENT",
        "expirationDate": "2027-03-18T18:45:00+03:00", "lastTradeDate": "2027-03-17T15:45:00Z",
        "currency": "eur", "settlementCurrency": "rub", "lot": 5,
        "basicAssetSize": {"units": "10", "nano": 500_000_001},
        "strikePrice": {"units": "125", "nano": 1, "currency": "usd"},
        "apiTradeAvailableFlag": True,
    }


class Recorder:
    """Record every attempted read and count transport releases."""

    def __init__(self, payload: dict[str, object]) -> None:
        """Return a mutable response to exercise detachment."""

        self.payload = payload
        self.calls: list[tuple[str, Mapping[str, str]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Capture the exact request, including the native identifier namespace."""

        self.calls.append((url, body))

        return self.payload

    def Close(self) -> None:
        """Count close calls even after failed mappings."""

        self.closed += 1


def _Read(row: dict[str, object]) -> OptionTerms:
    """Read a synthetic option through the actual operation binding."""

    with OpenTInvestOptions(_CONFIG, lambda _: Recorder({"instrument": row})) as session:
        return ReadOption(session, _UID).rows[0]


def _HeldOption(position_uid: str) -> InstrumentRef:
    """Carry the portfolio's position identifier alongside every known listing identifier."""

    portfolio = Recorder({"positions": [{
        "instrumentType": "option", "instrumentUid": "option-A", "positionUid": position_uid,
        "quantity": {"units": "-10", "nano": 0}, "quantityLots": {"units": "-2", "nano": 0},
    }]})

    with OpenTInvestPortfolio(_CONFIG, lambda _: portfolio) as holdings:
        position, = holdings.Invoke(READ_PORTFOLIO, None).positions
        assert position.kind is InstrumentKind.OPTION, "The holding lost its asset class"
        assert position.quantity == -10 and position.lots == -2, "The portfolio lost its short exposure"
        assert not holdings.Supports(READ_OPTION), "A holding cannot establish metadata capability"
        assert position.source_id == position_uid, "The portfolio lost its position identifier"

    reference = position.instrument
    alias = NativeIdentifier("position_uid", position.source_id)

    return replace(reference, aliases=(*reference.aliases, alias))


def test_OptionHoldingCanSelectTerms() -> None:
    """Resolve both normalized identifiers while keeping a short position distinct from put or call."""

    selected = _HeldOption("position-A")
    options = Recorder({"instrument": _Row()})

    with OpenTInvestOptions(_CONFIG, lambda _: options) as contracts:
        terms, = ReadOption(contracts, selected).rows
        assert terms.side is OptionSide.CALL, "Short exposure does not change call to put"
        assert terms.instrument == selected, "The lookup changed the listing or position identity"


@pytest.mark.parametrize("config", [
    replace(_CONFIG, account=replace(_CONFIG.account, provider="another")),
    replace(_CONFIG, endpoint=TKS_PRODUCTION_REST_URL),
])
def test_InvalidEndpointBeforeFactory(config: SessionConfig) -> None:
    """Reject provider or environment mismatch before a factory can resolve credentials."""

    with pytest.raises(ValueError):
        OpenTInvestOptions(config, lambda _: pytest.fail("invalid options scope reached transport creation"))


def test_CallTermsAndReadOnlyCapability() -> None:
    """Bind the correct account, position and route while preserving fractional precision."""

    row = _Row()
    recorder = Recorder({"instrument": row})
    selected = replace(_UID, aliases=(_POSITION,))

    with OpenTInvestOptions(_CONFIG, lambda _: recorder) as session, localcontext(prec=3):
        assert session.Capabilities() == (Capability.INSTRUMENTS,), "Metadata cannot establish execution support"
        assert session.Supports(READ_OPTION) and not recorder.calls, "Discovery must be local"
        observation = ReadOption(session, selected)

    session.Close()
    row.clear()
    assert recorder.closed == 1, "The session must release the transport exactly once"
    assert recorder.calls == [(
        "https://example.test/rest/tinkoff.public.invest.api.contract.v1.InstrumentsService/OptionBy",
        {"idType": "INSTRUMENT_ID_TYPE_UID", "id": "option-A"},
    )], "Read only the selected instrument, without a catalogue or portfolio request"
    assert observation.account == _CONFIG.account, "Account provenance changed"
    assert observation.source == "InstrumentsService/OptionBy", "Missing route provenance"
    assert observation.rows == (OptionTerms(
        instrument=selected,
        underlying=InstrumentRef("t-invest", NativeIdentifier("position_uid", "underlying-A")),
        side=OptionSide.CALL, strike=Money("125.000000001", "USD"), expires_at=_EXPIRY,
        lot_size=5, multiplier=Decimal("10.500000001"), exercise_style=ExerciseStyle.EUROPEAN,
        settlement=OptionSettlement.CASH, payment=OptionPayment.PREMIUM, settlement_currency="RUB",
    ),), "The two denominations or the two sizes were conflated"

    with pytest.raises(FrozenInstanceError):
        observation.rows[0].lot_size = 42  # type: ignore[misc]


@pytest.mark.parametrize("codes", [
    (1, 1, 2, 1),
    ("OPTION_DIRECTION_PUT", "OPTION_STYLE_AMERICAN", "OPTION_PAYMENT_TYPE_MARGINAL",
     "OPTION_EXECUTION_TYPE_PHYSICAL_DELIVERY"),
])
def test_PutDeliveryAndExpiry(codes: tuple[object, ...]) -> None:
    """Physical delivery does not imply a particular premium treatment or order side."""

    fields = ("direction", "style", "paymentType", "settlementType")
    terms = _Read({**_Row(), **dict(zip(fields, codes, strict=True))})
    assert terms.side is OptionSide.PUT and terms.exercise_style is ExerciseStyle.AMERICAN, "Expected an American put"
    assert terms.payment is OptionPayment.MARGIN, "Expected margin payment"
    assert terms.settlement is OptionSettlement.PHYSICAL, "Expected physical delivery"
    assert not terms.IsExpired(_EXPIRY - timedelta(microseconds=1)), "Expiration must not use lastTradeDate"
    assert terms.IsExpired(_EXPIRY) and terms.IsExpired(_EXPIRY + timedelta(days=1)), "Expiry must be inclusive"

    with pytest.raises(ValueError, match="UTC"):
        terms.IsExpired(_EXPIRY.replace(tzinfo=None))


def test_MissingTermsStayUnknown() -> None:
    """An absent multiplier or settlement currency must not inherit other terms."""

    row = _Row()
    row.update(direction=2, paymentType=0, settlementType="OPTION_EXECUTION_TYPE_UNSPECIFIED")

    for key in ("style", "basicAssetSize", "settlementCurrency"):
        del row[key]

    terms = _Read(row)
    assert terms.side is OptionSide.CALL, "Expected a call"
    assert terms.lot_size == 5 and terms.multiplier is None, "A lot size cannot supply a missing multiplier"
    assert all(field is None for field in (
        terms.settlement, terms.exercise_style, terms.payment, terms.settlement_currency,
    )), "Unspecified values must stay unknown"


def test_ValidateIndependentTerms() -> None:
    """Keep the invariants when data is supplied outside the adapter."""

    terms = _Read(_Row())

    for underlying in (
        terms.instrument, replace(_UID, provider="another"), InstrumentRef("t-invest", _POSITION),
        InstrumentRef("t-invest", NativeIdentifier("other", "X"), (_POSITION,)),
    ):
        with pytest.raises(ValueError, match="distinct"):
            replace(terms, underlying=underlying)

    ambiguous = replace(terms, expires_at=_EXPIRY.replace(fold=1))
    assert ambiguous.expires_at.fold == 0 and ambiguous.IsExpired(_EXPIRY), "UTC expiry cannot depend on fold"

    with pytest.raises(ValueError, match="primary identifier"):
        replace(terms, underlying=None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="immutable"):
        replace(terms, underlying=SimpleNamespace(provider="t-invest", primary="other", aliases=[]))

    for multiplier in (Decimal("NaN"), Decimal("Infinity"), Decimal(-1)):
        with pytest.raises(ValueError, match="multiplier"):
            replace(terms, multiplier=multiplier)

    with pytest.raises(ValueError, match="lot size"):
        replace(terms, lot_size=True)

    with pytest.raises(ValueError, match="UTC"):
        replace(terms, expires_at=_EXPIRY.replace(tzinfo=None))

    with pytest.raises(TypeError, match="option side"):
        replace(terms, side="call")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="OptionSettlement"):
        replace(terms, settlement="physical")  # type: ignore[arg-type]


@pytest.mark.parametrize(("key", "value"), [
    ("uid", ""), ("uid", "other"), ("instrumentUid", "other"), ("basicAssetPositionUid", None),
    ("basicAssetPositionUid", "position-A"), ("direction", "OPTION_DIRECTION_UNSPECIFIED"),
    ("direction", "ORDER_DIRECTION_BUY"), ("direction", True), ("direction", 1.0), ("direction", 0),
    ("style", 3), ("settlementType", "OPTION_STYLE_UNSPECIFIED"), ("paymentType", False),
    ("expirationDate", None), ("expirationDate", "2027-03-18T15:45:00"),
    ("expirationDate", "2027-03-18T15:45:00.000000001Z"),
    ("strikePrice", 125), ("strikePrice", {}), ("strikePrice", {"units": "0", "nano": 0, "currency": "rub"}),
    ("strikePrice", {"units": "100", "nano": 0}), ("settlementCurrency", " RUB"),
    ("basicAssetSize", {"units": "0", "nano": 0}), ("basicAssetSize", {"units": "-1", "nano": 0}),
    ("basicAssetSize", {"units": "1", "nano": 1_000_000_000}), ("lot", True), ("lot", 0), ("lot", 2 ** 31),
])
def test_RejectInvalidTerms(key: str, value: object) -> None:
    """Refuse malformed or contradictory wire terms without filling from display metadata."""

    with pytest.raises((ValueError, TypeError)):
        _Read({**_Row(), key: value})


@pytest.mark.parametrize("at", ["envelope", "instrument", "strikePrice", "basicAssetSize"])
@pytest.mark.parametrize(("bad", "error"), [
    ({"error": "failed"}, RuntimeError), ({"code": 7}, RuntimeError), ({"accountId": "foreign"}, ValueError),
    ({"brokerAccountId": "foreign"}, ValueError), ({"hasNext": True}, ValueError),
    ({"nextCursor": "again"}, ValueError), ({"nextPageToken": "more"}, ValueError),
])
def test_RejectBadMessages(at: str, bad: dict[str, object], error: type[Exception]) -> None:
    """Never use a partial or failed read as a valid option contract."""

    row = _Row()
    payload: dict[str, object] = {"instrument": row}
    target = payload if at == "envelope" else row if at == "instrument" else row[at]
    assert isinstance(target, dict), "Invalid fixture path"
    target.update(bad)
    recorder = Recorder(payload)

    with pytest.raises(error), OpenTInvestOptions(_CONFIG, lambda _: recorder) as session:
        ReadOption(session, _UID)

    assert len(recorder.calls) == recorder.closed == 1, "An invalid response must not trigger a retry or leak resources"


@pytest.mark.parametrize("request_ref", [
    replace(_UID, provider="another"), InstrumentRef("t-invest", NativeIdentifier("ticker", "OPT")),
    InstrumentRef("t-invest", NativeIdentifier("instrument_uid", " option-A")),
    replace(_UID, aliases=(NativeIdentifier("figi", "other"),)),
])
def test_RejectSelectorsLocally(request_ref: InstrumentRef) -> None:
    """Unverifiable selectors and cross-provider requests must stop before transport."""

    recorder = Recorder({})

    with OpenTInvestOptions(_CONFIG, lambda _: recorder) as session:
        with pytest.raises(ValueError):
            ReadOption(session, request_ref)

        with pytest.raises(ValueError):
            session.Invoke(READ_OPTION, request_ref)

    assert not recorder.calls, "Invalid UID reached the transport"


@pytest.mark.parametrize("reported", ["position-A", None])
def test_DifferentPositionRejected(reported: str | None) -> None:
    """A matching UID cannot override a contradictory position alias."""

    selected = _HeldOption("position-X")
    response = Recorder({"instrument": {**_Row(), "positionUid": reported}})

    with (
        OpenTInvestOptions(_CONFIG, lambda _: response) as session,
        pytest.raises(ValueError, match="position identifiers"),
    ):
        ReadOption(session, selected)


def test_UnsupportedOperationInInstrumentsGroup() -> None:
    """An instruments operation for another asset class is insufficient."""

    with ConnectorSession(_CONFIG, [READ_BOND.Bind(lambda _: pytest.fail("unexpected bond read"))]) as session:
        assert session.Capabilities() == (Capability.INSTRUMENTS,), "Expected instrument discovery"
        assert not session.Supports(READ_OPTION), "A bond binding does not support options"

        with pytest.raises(UnsupportedOperation, match="read_option"):
            ReadOption(session, _UID)


def _FixtureSession(config: SessionConfig, result: Observation[OptionTerms]) -> ConnectorSession:
    """Isolate session scope checks from the T-Invest decoder."""

    return ConnectorSession(config, (READ_OPTION.Bind(lambda _: result),))


def test_IndependentConnectorAndScope() -> None:
    """Another provider can supply its own native IDs without T-Invest aliases or response fields."""

    account = AccountRef("other", Environment.SANDBOX, "client-A")
    config = SessionConfig(account, "in-memory")
    instrument = InstrumentRef("other", NativeIdentifier("contract", "C17"))
    underlying = InstrumentRef("other", NativeIdentifier("security", "S12"))
    terms = OptionTerms(
        instrument=instrument, underlying=underlying, side=OptionSide.CALL, strike=Money(8, "eur"), expires_at=_EXPIRY,
    )
    result = Observation(account, "fixture", _EXPIRY, (terms,))

    with _FixtureSession(config, result) as session:
        assert ReadOption(session, instrument) == result, "The neutral read changed the provider's metadata"

        with pytest.raises(ValueError, match="identity"):
            ReadOption(session, underlying)

    with pytest.raises(ValueError, match="distinct"):
        replace(terms, underlying=replace(underlying, aliases=(instrument.primary,)))

    malformed = Observation(account, "fixture", _EXPIRY, ("wrong-row",))

    with (
        _FixtureSession(config, malformed) as session,  # type: ignore[arg-type]
        pytest.raises(TypeError, match="native references"),
    ):
        ReadOption(session, instrument)

    for bad in (
        replace(result, account=replace(account, environment=Environment.LIVE)),
        replace(result, rows=()), replace(result, rows=(terms, terms)),
    ):
        with _FixtureSession(config, bad) as session, pytest.raises(ValueError):
            ReadOption(session, instrument)
