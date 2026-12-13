"""Reconcile synthetic connector reads without a broker, clock or renderer."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import NamedTuple

import pytest

from tksbrokerapi.domain.market import (
    MARKET_MODEL_VERSION,
    Conflict,
    Custody,
    Execution,
    Listing,
    MarketReads,
    Observation,
    OpenOrder,
)


class AccountFixture(NamedTuple):
    """Minimal immutable scope provided by a fake connector."""

    provider: str
    environment: str = "sandbox"
    account_id: str = "demo"


class InstrumentFixture(NamedTuple):
    """A provider-owned identity with an optional display alias."""

    provider: str
    primary: tuple[str, str]
    alias: str = ""


class HoldingFixture(NamedTuple):
    """Holdings retain their original units and optional broker lot count."""

    instrument: InstrumentFixture
    quantity: Decimal
    lots: Decimal | None


_TIME = datetime(2026, 12, 12, tzinfo=UTC)
_ACCOUNT = AccountFixture("t-invest")
_SHARE = InstrumentFixture("t-invest", ("instrument_uid", "example-uid"), "example-figi")
type _Reads = MarketReads[HoldingFixture, tuple[Decimal, str], tuple[Decimal, str]]


def _Read[Row](source: str, *rows: Row, revision: str = "A") -> Observation[Row]:
    """Record a read at a fixed time shared by multiple logical revisions."""

    return Observation(_ACCOUNT, source, _TIME, rows, revision)


def _ReadAccount(*, fill_during_read: bool = False, filled: bool = False) -> _Reads:
    """Replay a five-lot holding with ten units per lot and a pending two-lot sale."""

    quantity = Decimal(30 if filled else 50)
    row = HoldingFixture(_SHARE, quantity, Decimal(3 if filled else 5))
    portfolio = _Read("portfolio", row, revision="B" if filled else "A")

    if fill_during_read or filled:
        custody = _Read("positions", Custody(_SHARE, Decimal(30), Decimal(0)), revision="B")
        orders: Observation[OpenOrder] = _Read("orders", revision="B")

    else:
        custody = _Read("positions", Custody(_SHARE, Decimal(50), Decimal(20)))
        orders = _Read("orders", OpenOrder(_SHARE, "sell", Decimal(20)))

    return MarketReads(portfolio, custody, orders, capabilities=("portfolio", "orders"))


def test_SaleBetweenIndependentReads() -> None:
    """Neither duplicate the reservation nor expose the old five lots after a fill."""

    before = _ReadAccount().Enrich()
    interleaved = _ReadAccount(fill_during_read=True).Enrich()
    refreshed = _ReadAccount(filled=True).Enrich()

    assert MARKET_MODEL_VERSION == 1, "the initial market model changed without a version decision"
    assert before.holdings[0].position.lots == 5, "the opening portfolio lost its reported lots"
    assert before.holdings[0].unreserved_units == 30, "the same reservation was subtracted twice"
    assert interleaved.conflict is Conflict.MIXED, "equal timestamps hid the intervening sale"
    assert interleaved.holdings[0].unreserved_units is None, "old holdings were combined with the new order book"
    assert refreshed.conflict is None, "a coherent reread still reports a conflict"
    assert refreshed.holdings[0].position.lots == 3, "the sale failed to reduce the lot count"
    assert refreshed.holdings[0].unreserved_units == 30, "the completed sale changed available inventory twice"


def test_InconsistentEvidenceSuppressesAvailability() -> None:
    """Catch disagreement even when a connector accidentally reuses a revision."""

    reads = _ReadAccount()
    mismatch = _Read("positions", Custody(_SHARE, Decimal(30), Decimal(0)))
    cases = (
        (replace(reads, custody=None), Conflict.UNAVAILABLE),
        (replace(reads, orders=None), Conflict.UNAVAILABLE),
        (replace(reads, portfolio=replace(reads.portfolio, revision=None)), Conflict.UNVERIFIED),
        (replace(reads, custody=mismatch), Conflict.HOLDINGS),
        (replace(reads, portfolio=_Read("portfolio", *reads.portfolio.rows * 2)), Conflict.HOLDINGS),
        (replace(reads, orders=_Read("orders")), Conflict.RESERVATIONS),
    )

    for source, expected in cases:
        snapshot = source.Enrich()
        assert snapshot.conflict is expected, "the snapshot hid the reason for incomplete inventory"
        assert all(row.unreserved_units is None for row in snapshot.holdings), "a partial result exposed availability"
        assert tuple(row.position for row in snapshot.holdings) == source.portfolio.rows, "a conflict dropped a holding"


@pytest.mark.parametrize("reserved", [None, Decimal(-1), Decimal("NaN"), Decimal("Infinity"), Decimal(51)])
def test_InvalidOrUnconfirmedReservations(reserved: Decimal | None) -> None:
    """Never infer zero or publish negative availability from invalid reservations."""

    custody = _Read("positions", Custody(_SHARE, Decimal(50), reserved))
    orders = _Read("orders", OpenOrder(_SHARE, "sell", reserved))
    snapshot = replace(_ReadAccount(), custody=custody, orders=orders).Enrich()

    assert snapshot.conflict is Conflict.RESERVATIONS, "invalid reservations were treated as available"
    assert snapshot.holdings[0].unreserved_units is None, "unknown reservations became an explicit balance"


def test_DuplicateOrdersAndAmbiguousListings() -> None:
    """Keep ambiguous metadata out of the result and count each order at most once."""

    order = OpenOrder(_SHARE, "same-order", Decimal(10))
    listing = Listing(_SHARE, "venue", "day", (Decimal(12), "RUB"))
    source = replace(_ReadAccount(), orders=_Read("orders", order, order), listings=_Read("quotes", listing, listing))
    snapshot = source.Enrich()

    assert snapshot.conflict is Conflict.RESERVATIONS, "two copies of a reservation passed the total check"
    assert snapshot.holdings[0].listing is None, "the last listing silently won"


def test_FractionalAssetsAndMissingCatalogueEntries() -> None:
    """Retain a symbol-only exchange holding, unlisted cash and exact source evidence."""

    account = AccountFixture("exchange")
    asset = InstrumentFixture("exchange", ("market", "DEMO-USDT"))
    cash = InstrumentFixture("exchange", ("asset", "USDT"))
    amount = Decimal("1.000000001")
    reserved = Decimal("0.000000002")
    holdings = (HoldingFixture(asset, amount, None), HoldingFixture(cash, Decimal(7), None))
    custody = (Custody(asset, amount, reserved), Custody(cash, Decimal(7), Decimal(0)))
    orders = (OpenOrder(asset, "a", reserved),)
    listing = Listing(asset._replace(alias="DEMO"), "spot", "continuous", (Decimal(21), "USDT"))
    fill = Execution(asset, "b", "fill-1", Decimal(1), (Decimal(-20), "USDT"))
    reads = MarketReads(
        Observation(account, "balances", _TIME, holdings, "1"),
        Observation(account, "reserved", _TIME, custody, "1"),
        Observation(account, "open", _TIME, orders, "1"),
        Observation(account, "quotes", _TIME, (listing,), "other", (("quantity", "do not trust"),)),
        Observation(account, "fills", _TIME, (fill,)),
    )

    with localcontext() as context:
        context.prec = 2
        snapshot = reads.Enrich()

    first, second = snapshot.holdings
    assert first.listing == listing, "alias changes overrode stable identity"
    assert first.unreserved_units == Decimal("0.999999999"), "ambient precision or an extension changed the quantity"
    assert second.listing is None and second.position is holdings[1], "the missing listing removed a balance"
    assert second.unreserved_units == 7, "the asset catalogue changed a reported holding"
    assert snapshot.reads is reads, "market provenance and execution evidence were discarded"


def test_AccountsAndTimeCannotLeakAcrossSessions() -> None:
    """Reject mixed environments, foreign instruments and ambiguous observation times."""

    reads = _ReadAccount()

    with pytest.raises(ValueError, match="account"):
        replace(reads, portfolio=replace(reads.portfolio, account=AccountFixture("t-invest", "live"))).Enrich()

    with pytest.raises(ValueError, match="provider"):
        foreign = _SHARE._replace(provider="other")
        replace(reads, orders=_Read("orders", OpenOrder(foreign, "order", Decimal(1)))).Enrich()

    with pytest.raises(ValueError, match="UTC"):
        replace(reads.portfolio, observed_at=_TIME.replace(tzinfo=None))


def test_ExactArithmeticOrNoReportedBalance() -> None:
    """Never round a near-zero reservation away when subtracting it requires too many digits."""

    tiny = Decimal("1e-80")
    orders = _Read("orders", OpenOrder(_SHARE, "tiny", tiny))
    custody = _Read("positions", Custody(_SHARE, Decimal(50), tiny))
    snapshot = replace(_ReadAccount(), custody=custody, orders=orders).Enrich()

    assert snapshot.conflict is Conflict.RESERVATIONS, "an inexact subtraction produced a balance"
    assert snapshot.holdings[0].unreserved_units is None, "a small reservation was silently discarded"


def test_ConfirmedEmptyBookAndMultipleOrders() -> None:
    """An empty observation differs from unavailable data and independent orders are additive."""

    reads = _ReadAccount()
    empty = replace(reads, portfolio=_Read("portfolio"), custody=_Read("positions"), orders=_Read("orders")).Enrich()

    assert empty.holdings == () and empty.conflict is None, "a complete empty book was marked incomplete"
    orders = _Read("orders", OpenOrder(_SHARE, "a", Decimal(5)), OpenOrder(_SHARE, "b", Decimal(15)))
    current = replace(reads, orders=orders).Enrich()

    assert current.holdings[0].unreserved_units == 30, "two distinct orders were merged or subtracted twice"
