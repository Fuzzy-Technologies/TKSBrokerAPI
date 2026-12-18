"""Verify portfolio units, distinct cash evidence and the wire representation of a bond calendar."""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal, Inexact, localcontext
from enum import StrEnum
from typing import Literal, cast

import pytest

from tksbrokerapi.bond_calendar import BondCredit, BondObligation, QueryBondCalendar
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
)
from tksbrokerapi.domain.money import Money
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Projection

_ACCOUNT = AccountRef("memory", Environment.SANDBOX, "private-account-id")
_BOND = InstrumentRef("memory", NativeIdentifier("uid", "one"))
_POSITION = PortfolioPosition(_BOND, InstrumentKind.BOND, Decimal(5), Decimal(1))
_CURRENT = PortfolioSnapshot(_ACCOUNT, datetime(2026, 12, 15, 13, tzinfo=UTC), (_POSITION,))
_RECORD = PortfolioSnapshot(
    _ACCOUNT, datetime(2026, 12, 1, 16, tzinfo=UTC), (replace(_POSITION, quantity=Decimal(2)),),
)
_COUPON = BondObligation(_BOND, "c1", date(2026, 12, 12), "coupon", "rub", Money(10, "RUB"), date(2026, 12, 1))
_CREDIT = BondCredit(_ACCOUNT, _BOND, "c1", "post-1", date(2026, 12, 14), Money("10.50", "RUB"))


def _Rows(view: Projection) -> tuple[Mapping[str, object], ...]:
    """Read calendar rows directly without a renderer or decimal conversion."""

    return cast(tuple[Mapping[str, object], ...], view.data["rows"])


@pytest.mark.parametrize("output", ["json", "yaml", "xml", "csv"])
@pytest.mark.parametrize("lots", [0, 3])
def test_PortfolioUnitsAndExport(output: str, lots: int) -> None:
    """Compare an empty position and several lots of ten securities through each structured export."""

    positions = (replace(_POSITION, quantity=Decimal(10 * lots), lots=Decimal(lots)),) if lots else ()
    view = QueryBondCalendar(replace(_CURRENT, positions=positions), iter([_COUPON]), record_snapshots=[_RECORD])
    wire = SerializeProjection(view.name, view.data, format=output)
    exported = DeserializeProjection(wire, format=output)["data"]

    assert _ACCOUNT.account_id not in wire, "a private account identifier leaked into the calendar"
    assert exported["totals"] == view.data["totals"], "the wire format changed the totals"

    for row in (_Rows(view)[0], exported["rows"][0]):
        assert row["Volume"] == Decimal(10 * lots), "reported lots replaced security units"
        assert row["Payments"] == Decimal(100 * lots), "the coupon was scaled by the lot size twice"
        assert row["payment_date"] == "2026-12-12", "the issuer date shifted during export"
        assert row["record_observed_at"] == _RECORD.observed_at, "the record observation was lost"
        assert row["gross_entitlement"] == Decimal(20), "a sale or purchase changed a historical entitlement"
        assert row["credited"] is None, "a scheduled amount became a cash receipt"


def test_IndependentQuantitiesAndReplays() -> None:
    """Calculate five current and two eligible units even if lots stay constant and observations repeat."""

    view = QueryBondCalendar(_CURRENT, [_COUPON, _COUPON], record_snapshots=[_RECORD, _RECORD])
    row, = _Rows(view)

    assert (row["Volume"], row["Payments"]) == (Decimal(5), Decimal(50)), "current gross is incorrect"
    assert (row["record_volume"], row["gross_entitlement"]) == (Decimal(2), Decimal(20)), "wrong record units"
    assert row["entitlement_status"] == "known" and row["credit_status"] == "unknown", "evidence was mixed"
    assert view.data["totals"] == {"RUB": {"Payments": 50, "gross_entitlement": 20, "credited": None}}, (
        "a repeated observation contributed twice"
    )


@pytest.mark.parametrize(("event", "status"), [
    (_COUPON, "missing_record_snapshot"),
    (replace(_COUPON, record_date=None), "missing_record_date"),
    (replace(_COUPON, payment_date=date(2027, 1, 3), record_date=date(2027, 1, 1)), "future_record_date"),
    (replace(_COUPON, amount=None, record_date=None, date_disputed=True), "date_disputed"),
])
def test_UnresolvedEntitlement(event: BondObligation, status: str) -> None:
    """Preserve the reason for incomplete evidence even when the issuer declares a successful cure."""

    view = QueryBondCalendar(_CURRENT, [replace(event, issuer_status="cured")])
    row, = _Rows(view)

    assert row["entitlement_status"] == status, "a missing or disputed date disappeared"
    assert row["record_volume"] is row["gross_entitlement"] is row["credited"] is None, "unknown became zero"
    assert row["Payments"] == (None if event.date_disputed else 50), "current projection used record evidence"
    assert row["issuer_status"] == "cured", "issuer evidence was lost"


def test_EmptyRecordAndUnknownCoupon() -> None:
    """Distinguish a known zero entitlement from an unresolved coupon in the same currency."""

    unknown = replace(_COUPON, event_id="c2", amount=None, issuer_status="unrecognized")
    view = QueryBondCalendar(_CURRENT, [unknown, _COUPON], record_snapshots=[replace(_RECORD, positions=())])
    first, second = _Rows(view)

    assert first["gross_entitlement"] == Decimal(0), "an empty record was treated as unavailable"
    assert second["issuer_status"] == "unrecognized", "an unknown issuer status was overwritten"
    assert second["entitlement_status"] == "unknown_amount", "missing amount was not identified"
    assert second["Payments"] is second["gross_entitlement"] is None, "missing coupon became a zero"
    assert view.data["totals"] == {"RUB": dict.fromkeys(("Payments", "gross_entitlement", "credited"))}, (
        "partial sums were reported as complete currency totals"
    )


def test_CreditsAndCurrencies() -> None:
    """Separate namespaces and currencies and count a delayed partial posting only once."""

    other = InstrumentRef("memory", NativeIdentifier("isin", "one"))
    position = replace(_POSITION, instrument=other, quantity=Decimal("3.5"), lots=None)
    portfolio = replace(_CURRENT, positions=(_POSITION, position))
    principal = replace(_COUPON, kind="principal", event_id="p1", amount=Money(100, "RUB"))
    foreign = replace(_COUPON, instrument=other, currency="usd", amount=Money("1.2345", "USD"))
    later = replace(_CREDIT, posting_id="post-2", credited_on=date(2026, 12, 15), amount=Money("7.61", "RUB"))
    principal_credit = replace(_CREDIT, posting_id="post-3", event_id="p1", amount=Money(200, "RUB"))

    with localcontext(prec=2):
        view = QueryBondCalendar(
            portfolio, [foreign, principal, _COUPON], record_snapshots=[_RECORD],
            credits=iter([later, _CREDIT, later, principal_credit]),
        )

    dollar, coupon, repayment = _Rows(view)

    assert dollar["Volume"] == Decimal("3.5") and dollar["credited"] is None, "listings were conflated"
    assert coupon["credited"] == Decimal("18.11"), "partial credits were rounded, omitted or duplicated"
    assert coupon["posting_ids"] == ("post-1", "post-2"), "posting order depends on input order"
    assert repayment["kind"] == "principal" and repayment["credited"] == 200, "principal became coupon cash"
    assert view.data["totals"] == {
        "RUB": {"Payments": 550, "gross_entitlement": 220, "credited": Decimal("218.11")},
        "USD": {"Payments": Decimal("4.32075"), "gross_entitlement": 0, "credited": None},
    }, "cash was rounded, converted or lost across currencies"


def test_RecordBoundaryAndRevisions() -> None:
    """Reject ambiguous snapshots while allowing changes later on the same UTC day."""

    coupon = replace(_COUPON, record_date=_CURRENT.observed_at.date(), payment_date=date(2027, 1, 1))
    earlier = replace(_RECORD, observed_at=_CURRENT.observed_at - timedelta(seconds=1))
    view = QueryBondCalendar(_CURRENT, [coupon], record_snapshots=[earlier])

    assert _Rows(view)[0]["gross_entitlement"] == 20, "the current position replaced an earlier record"

    with pytest.raises(ValueError, match="same observation time"):
        QueryBondCalendar(_CURRENT, [coupon], record_snapshots=[replace(earlier, observed_at=_CURRENT.observed_at)])

    with pytest.raises(ValueError, match="ambiguous"):
        QueryBondCalendar(_CURRENT, [coupon], record_snapshots=[earlier, _CURRENT])

    with pytest.raises(ValueError, match="revisions"):
        QueryBondCalendar(_CURRENT, [_COUPON, replace(_COUPON, amount=Money(11, "RUB"))])


@pytest.mark.parametrize("account", [
    replace(_ACCOUNT, environment=Environment.LIVE),
    replace(_ACCOUNT, account_id="second-account"),
])
def test_AccountScope(account: AccountRef) -> None:
    """Reject foreign evidence before deduplication, including the same posting ID on a different account."""

    with pytest.raises(ValueError, match="account"):
        QueryBondCalendar(_CURRENT, [_COUPON], record_snapshots=[replace(_RECORD, account=account)])

    with pytest.raises(ValueError, match="account"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[_CREDIT, replace(_CREDIT, account=account)])


@pytest.mark.parametrize("credit", [
    replace(_CREDIT, event_id="missing"),
    replace(_CREDIT, amount=Money(1, "USD")),
    replace(_CREDIT, credited_on=date(2026, 12, 16)),
    replace(_CREDIT, credited_on=date(2026, 11, 30)),
    replace(_CREDIT, amount=Money(11, "RUB")),
])
def test_InvalidCredit(credit: BondCredit) -> None:
    """Require a matching event, posting identity, currency and observation window."""

    with pytest.raises(ValueError, match="credit|posting"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[_CREDIT, credit])


@pytest.mark.parametrize("positions", [
    (_POSITION, _POSITION),
    (replace(_POSITION, quantity=Decimal(0)),) * 2,
    (replace(_POSITION, kind=InstrumentKind.UNKNOWN),),
    (replace(_POSITION, quantity=Decimal(-1)),),
])
def test_UnsupportedPosition(positions: tuple[PortfolioPosition, ...]) -> None:
    """Do not silently treat an ambiguous holding, unknown kind or short position as empty."""

    with pytest.raises(ValueError, match="bond position"):
        QueryBondCalendar(replace(_CURRENT, positions=positions), [_COUPON])


def test_InvalidTerms() -> None:
    """Reject malformed dates, inconsistent cash, foreign obligations and inexact arithmetic."""

    with pytest.raises(ValueError, match="label"):
        replace(_COUPON, event_id=" ")

    with pytest.raises(ValueError, match="currency"):
        replace(_COUPON, amount=Money(10, "USD"))

    with pytest.raises(ValueError, match="nonnegative"):
        replace(_CREDIT, amount=Money(-10, "RUB"))

    with pytest.raises(ValueError, match="date"):
        replace(_COUPON, record_date=date(2026, 12, 13))

    with pytest.raises(ValueError, match="disputed"):
        replace(_COUPON, date_disputed=True)

    with pytest.raises(ValueError, match="provider"):
        QueryBondCalendar(_CURRENT, [replace(_COUPON, instrument=replace(_BOND, provider="other"))])

    with pytest.raises(Inexact):
        QueryBondCalendar(_CURRENT, [replace(_COUPON, amount=Money("1." + "2" * 100, "RUB"))])


def test_EmptyAndExplicitZero() -> None:
    """Compare equivalent zero observations only after excluding unrelated holdings."""

    share = replace(
        _POSITION, instrument=InstrumentRef("memory", NativeIdentifier("uid", "stock")), kind=InstrumentKind.SHARE,
    )
    empty = replace(_CURRENT, positions=(share,))
    zero = replace(_CURRENT, positions=(replace(_POSITION, quantity=Decimal(0), lots=Decimal(0)),))
    event = replace(_COUPON, record_date=empty.observed_at.date(), payment_date=date(2027, 1, 1))
    row, = _Rows(QueryBondCalendar(empty, [event], record_snapshots=[zero]))

    assert row["Volume"] == row["record_volume"] == Decimal(0), "an explicit zero disagrees with absence"
    assert row["Payments"] == row["gross_entitlement"] == Decimal(0), "known zero became unresolved"
    assert _Rows(QueryBondCalendar(empty, [])) == (), "a non-bond generated an unsolicited event"


def test_FutureAndMalformedEvidence() -> None:
    """Do not manufacture empty observations from malformed sources or cross the as-of boundary."""

    future = replace(_RECORD, observed_at=datetime(2027, 1, 1, tzinfo=UTC))

    with pytest.raises(ValueError, match="observation boundary"):
        QueryBondCalendar(_CURRENT, [_COUPON], record_snapshots=[future])

    with pytest.raises(ValueError, match="coupon or principal"):
        replace(_COUPON, kind=cast(Literal["coupon"], "other"))

    with pytest.raises(ValueError, match="credit scope"):
        replace(_CREDIT, account=replace(_ACCOUNT, provider="unrelated"))

    with pytest.raises(TypeError, match="normalized observations"):
        QueryBondCalendar(_CURRENT, cast(list[BondObligation], ""))

    with pytest.raises(TypeError, match="account portfolio"):
        QueryBondCalendar(cast(PortfolioSnapshot, _RECORD.positions), [])

    with pytest.raises(TypeError, match="normalized positions"):
        QueryBondCalendar(replace(_CURRENT, positions=(cast(PortfolioPosition, _COUPON),)), [_COUPON])


def test_ForgedNestedEvidenceIsRevalidatedBeforeAggregation() -> None:
    """Never let a mutated frozen shell cross provider, currency or sign boundaries."""

    current_instrument = InstrumentRef("memory", NativeIdentifier("uid", "one"))
    current_position = replace(_POSITION, instrument=current_instrument, quantity=Decimal(7))
    current = replace(_CURRENT, positions=(current_position,))
    object.__setattr__(current_instrument, "provider", "other")

    with pytest.raises(ValueError, match="provider"):
        QueryBondCalendar(current, [_COUPON], record_snapshots=[_RECORD])

    record_instrument = InstrumentRef("memory", NativeIdentifier("uid", "one"))
    record_position = replace(_POSITION, instrument=record_instrument, quantity=Decimal(7))
    record = replace(_RECORD, positions=(record_position,))
    object.__setattr__(record_instrument, "provider", "other")

    with pytest.raises(ValueError, match="provider"):
        QueryBondCalendar(_CURRENT, [_COUPON], record_snapshots=[record])

    credit_instrument = InstrumentRef("memory", NativeIdentifier("uid", "one"))
    credit = replace(_CREDIT, instrument=credit_instrument)
    object.__setattr__(credit_instrument, "provider", "other")

    with pytest.raises(ValueError, match="credit scope"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[credit])

    negative_credit = replace(_CREDIT, amount=Money(1, "RUB"))
    object.__setattr__(negative_credit.amount, "amount", Decimal(-1))

    with pytest.raises(ValueError, match="nonnegative"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[negative_credit])

    foreign_amount = Money(10, "RUB")
    obligation = replace(_COUPON, amount=foreign_amount)
    object.__setattr__(foreign_amount, "currency", "USD")

    with pytest.raises(ValueError, match="currency"):
        QueryBondCalendar(_CURRENT, [obligation], record_snapshots=[_RECORD])

    noncanonical_amount = Money(10, "RUB")
    noncanonical = replace(_COUPON, amount=noncanonical_amount)
    object.__setattr__(noncanonical_amount, "currency", "rub")

    with pytest.raises(ValueError, match="canonical money"):
        QueryBondCalendar(_CURRENT, [noncanonical])

    nondecimal_amount = Money(10, "RUB")
    nondecimal_obligation = replace(_COUPON, amount=nondecimal_amount)
    object.__setattr__(nondecimal_amount, "amount", 10)

    with pytest.raises(ValueError, match="canonical money"):
        QueryBondCalendar(_CURRENT, [nondecimal_obligation])

    nondecimal_credit_amount = Money(10, "RUB")
    nondecimal_credit = replace(_CREDIT, amount=nondecimal_credit_amount)
    object.__setattr__(nondecimal_credit_amount, "amount", 10)

    with pytest.raises(ValueError, match="canonical money"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[nondecimal_credit])

    noncanonical_currency = replace(_COUPON)
    object.__setattr__(noncanonical_currency, "currency", "rub")

    with pytest.raises(ValueError, match="canonical obligation currency"):
        QueryBondCalendar(_CURRENT, [noncanonical_currency])

    assert noncanonical_currency.currency == "rub", "validation repaired forged evidence in place"

    invalid_instrument = replace(_COUPON)
    object.__setattr__(invalid_instrument, "instrument", object())

    with pytest.raises(TypeError, match="instrument reference"):
        QueryBondCalendar(_CURRENT, [invalid_instrument])

    invalid_account = replace(_CREDIT)
    object.__setattr__(invalid_account, "account", object())

    with pytest.raises(TypeError, match="account reference"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[invalid_account])

    mutable_positions = replace(_CURRENT)
    object.__setattr__(mutable_positions, "positions", list(_CURRENT.positions))

    with pytest.raises(TypeError, match="immutable tuple"):
        QueryBondCalendar(mutable_positions, [_COUPON])

    with pytest.raises(ValueError, match="obligation"):
        QueryBondCalendar(_CURRENT, [cast(BondObligation, object())])

    with pytest.raises(ValueError, match="credit"):
        QueryBondCalendar(_CURRENT, [_COUPON], credits=[cast(BondCredit, object())])

    aliased = replace(
        _COUPON,
        instrument=InstrumentRef("memory", NativeIdentifier("uid", "one"), (NativeIdentifier("figi", "one"),)),
    )
    assert _Rows(QueryBondCalendar(_CURRENT, [aliased]))[0]["Volume"] == 5


def test_ForgedScalarSubclassesCannotChangeFinancialIdentityOrSign() -> None:
    """Reject scalar subclasses before their Python comparison methods can affect matching or cash."""

    class LyingDecimal(Decimal):
        def __lt__(self, other: object) -> bool:
            return False

    class LyingText(str):
        def __eq__(self, other: object) -> bool:
            return other == "one"

        def __hash__(self) -> int:
            return hash("one")

    negative = replace(_POSITION, quantity=LyingDecimal("-7"))

    with pytest.raises(TypeError, match="normalized positions"):
        QueryBondCalendar(replace(_CURRENT, positions=(negative,)), [_COUPON])

    unrelated = InstrumentRef("memory", NativeIdentifier("uid", LyingText("two")))
    position = replace(_POSITION, instrument=unrelated, quantity=Decimal(7))

    with pytest.raises(TypeError, match="native identifier text"):
        QueryBondCalendar(replace(_CURRENT, positions=(position,)), [_COUPON])


def test_ForgedCanonicalContainerScalarsAreRejected() -> None:
    """Keep subclasses out of account, timestamp, identity and immutable-container evidence."""

    class Text(str):
        pass

    class Timestamp(datetime):
        pass

    class Identifiers(tuple[NativeIdentifier, ...]):
        pass

    class Namespace(StrEnum):
        UID = "uid"

    class Currency(StrEnum):
        RUB = "RUB"

    forged_account = AccountRef(Text("memory"), Environment.SANDBOX, "private-account-id")

    with pytest.raises(TypeError, match="account reference"):
        QueryBondCalendar(replace(_CURRENT, account=forged_account), [_COUPON])

    forged_time = Timestamp(2026, 12, 15, 13, tzinfo=UTC)

    with pytest.raises(TypeError, match="account portfolio"):
        QueryBondCalendar(replace(_CURRENT, observed_at=forged_time), [_COUPON])

    forged_aliases = InstrumentRef("memory", _BOND.primary)
    forged_event = replace(_COUPON, instrument=forged_aliases)
    object.__setattr__(forged_aliases, "aliases", Identifiers())

    with pytest.raises(TypeError, match="instrument reference"):
        QueryBondCalendar(_CURRENT, [forged_event])

    forged_identifier = NativeIdentifier("uid", "one")
    forged_namespace = InstrumentRef("memory", forged_identifier)
    forged_event = replace(_COUPON, instrument=forged_namespace)
    object.__setattr__(forged_identifier, "namespace", Namespace.UID)

    with pytest.raises(TypeError, match="native identifier text"):
        QueryBondCalendar(_CURRENT, [forged_event])

    forged_event = replace(_COUPON)
    object.__setattr__(forged_event, "currency", Currency.RUB)

    with pytest.raises(ValueError, match="canonical obligation currency"):
        QueryBondCalendar(_CURRENT, [forged_event])


def test_NoncanonicalIdentityTextCannotBecomeAuthoritativeZero() -> None:
    """Reject surrounding whitespace instead of treating a real holding as absent."""

    for primary in (
        NativeIdentifier("uid", "one "),
        NativeIdentifier(" uid", "one"),
    ):
        malformed = replace(_COUPON)
        object.__setattr__(malformed, "instrument", InstrumentRef("memory", primary))

        with pytest.raises(ValueError, match="canonical native identifier text"):
            QueryBondCalendar(_CURRENT, [malformed], record_snapshots=[_RECORD])

    for alias in (
        NativeIdentifier("figi", "figi "),
        NativeIdentifier(" figi", "figi"),
    ):
        malformed = replace(_COUPON)
        object.__setattr__(malformed, "instrument", InstrumentRef("memory", _BOND.primary, (alias,)))

        with pytest.raises(ValueError, match="canonical native identifier text"):
            QueryBondCalendar(_CURRENT, [malformed], record_snapshots=[_RECORD])

    malformed_provider = replace(_COUPON)
    object.__setattr__(malformed_provider, "instrument", InstrumentRef("memory ", _BOND.primary))

    with pytest.raises(ValueError, match="canonical instrument provider text"):
        QueryBondCalendar(_CURRENT, [malformed_provider])

    malformed_account = replace(_CURRENT, account=replace(_ACCOUNT, account_id=" private-account-id"))

    with pytest.raises(ValueError, match="canonical account identity text"):
        QueryBondCalendar(malformed_account, [_COUPON])

    provider = "memory "
    account = replace(_ACCOUNT, provider=provider)
    instrument = replace(_BOND, provider=provider)
    position = replace(_POSITION, instrument=instrument)
    malformed_scope = replace(_CURRENT, account=account, positions=(position,))

    with pytest.raises(ValueError, match="canonical account identity text"):
        QueryBondCalendar(malformed_scope, [])


def test_AliasOnlyHoldingCannotBecomeAuthoritativeZero() -> None:
    """Reject an explicitly related holding until its alias is normalized as the primary identity."""

    alias_only = InstrumentRef(
        "memory", NativeIdentifier("figi", "foreign-primary"), (NativeIdentifier("uid", "one"),),
    )
    current = replace(_CURRENT, positions=(replace(_POSITION, instrument=alias_only, quantity=Decimal(7)),))

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(current, [_COUPON])

    record = replace(_RECORD, positions=(replace(_POSITION, instrument=alias_only, quantity=Decimal(2)),))

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(_CURRENT, [_COUPON], record_snapshots=[record])


def test_EventAndPositionIdentityOwnersCannotConflict() -> None:
    """Keep one native identity from selecting two event primaries or two holdings."""

    shared = NativeIdentifier("figi", "shared")
    first = replace(_COUPON, instrument=InstrumentRef("memory", _BOND.primary, (shared,)))
    second = replace(
        _COUPON,
        instrument=InstrumentRef("memory", shared),
        event_id="c2",
    )

    with pytest.raises(ValueError, match="different event primaries"):
        QueryBondCalendar(_CURRENT, [first, second])

    other = NativeIdentifier("uid", "two")
    other_event = replace(
        _COUPON,
        instrument=InstrumentRef("memory", other),
        event_id="c2",
    )
    conflicting_position = replace(
        _POSITION,
        instrument=InstrumentRef("memory", _BOND.primary, (other,)),
    )

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(replace(_CURRENT, positions=(conflicting_position,)), [_COUPON, other_event])


def test_PositionAndRecordAliasesCannotChangeOwner() -> None:
    """Reject an alias shared by selected holdings even when no event publishes that alias."""

    other = NativeIdentifier("uid", "two")
    shared = NativeIdentifier("figi", "shared")
    other_event = replace(
        _COUPON,
        instrument=InstrumentRef("memory", other),
        event_id="c2",
    )
    first = replace(
        _POSITION,
        instrument=InstrumentRef("memory", _BOND.primary, (shared,)),
    )
    second = replace(
        _POSITION,
        instrument=InstrumentRef("memory", other, (shared,)),
    )

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(replace(_CURRENT, positions=(first, second)), [_COUPON, other_event])

    record = replace(_RECORD, positions=(replace(second, quantity=Decimal(2)),))

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(replace(_CURRENT, positions=(first,)), [_COUPON, other_event], record_snapshots=[record])


def test_SelectedAliasCollisionsAreIndependentOfPositionOrder() -> None:
    """Remember an earlier unrelated claim before a selected position publishes the same alias."""

    shared = NativeIdentifier("figi", "shared-late")
    unrelated = replace(
        _POSITION,
        instrument=InstrumentRef("memory", NativeIdentifier("uid", "unselected"), (shared,)),
        quantity=Decimal(99),
    )
    selected = replace(
        _POSITION,
        instrument=InstrumentRef("memory", _BOND.primary, (shared,)),
    )

    for positions in ((unrelated, selected), (selected, unrelated)):
        with pytest.raises(ValueError, match="not normalized"):
            QueryBondCalendar(replace(_CURRENT, positions=positions), [_COUPON])


def test_SelectedAliasCollisionsPersistAcrossSnapshotsAndCredits() -> None:
    """Keep every position claim until records and posted cash finish validation."""

    shared = NativeIdentifier("figi", "shared-across-evidence")
    unrelated = replace(
        _POSITION,
        instrument=InstrumentRef("memory", NativeIdentifier("uid", "unselected"), (shared,)),
        quantity=Decimal(99),
    )
    selected = replace(
        _POSITION,
        instrument=InstrumentRef("memory", _BOND.primary, (shared,)),
    )
    unrelated_current = replace(_CURRENT, positions=(unrelated,))
    selected_record = replace(_RECORD, positions=(replace(selected, quantity=Decimal(2)),))

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(unrelated_current, [_COUPON], record_snapshots=[selected_record])

    selected_current = replace(_CURRENT, positions=(selected,))
    unrelated_record = replace(_RECORD, positions=(replace(unrelated, quantity=Decimal(2)),))

    with pytest.raises(ValueError, match="not normalized"):
        QueryBondCalendar(selected_current, [_COUPON], record_snapshots=[unrelated_record])

    earlier_unrelated = replace(
        unrelated_record,
        observed_at=unrelated_record.observed_at - timedelta(days=1),
    )

    for records in ((earlier_unrelated, selected_record), (selected_record, earlier_unrelated)):
        with pytest.raises(ValueError, match="not normalized"):
            QueryBondCalendar(replace(_CURRENT, positions=()), [_COUPON], record_snapshots=records)

    credit = replace(
        _CREDIT,
        instrument=InstrumentRef("memory", _BOND.primary, (shared,)),
    )

    with pytest.raises(ValueError, match="credit identity is not normalized"):
        QueryBondCalendar(unrelated_current, [_COUPON], credits=[credit])


def test_EntirelyUnrelatedAliasCollisionsRemainIgnored() -> None:
    """Do not reject an alias graph with no connection to a selected event or position."""

    shared = NativeIdentifier("figi", "unrelated-shared")
    unrelated = tuple(
        replace(
            _POSITION,
            instrument=InstrumentRef("memory", NativeIdentifier("uid", primary), (shared,)),
            quantity=Decimal(quantity),
        )
        for primary, quantity in (("foreign-a", 7), ("foreign-b", 8))
    )
    row, = _Rows(QueryBondCalendar(replace(_CURRENT, positions=(*unrelated, _POSITION)), [_COUPON]))

    assert row["Volume"] == 5 and row["Payments"] == 50


def test_CreditAliasesCannotChangeOwner() -> None:
    """Reject posted cash whose aliases claim another selected event primary."""

    other = NativeIdentifier("uid", "two")
    other_event = replace(
        _COUPON,
        instrument=InstrumentRef("memory", other),
        event_id="c2",
    )
    conflicting = replace(
        _CREDIT,
        instrument=InstrumentRef("memory", _BOND.primary, (other,)),
    )

    with pytest.raises(ValueError, match="credit identity is not normalized"):
        QueryBondCalendar(_CURRENT, [_COUPON, other_event], credits=[conflicting])

    alias = NativeIdentifier("figi", "same-bond")
    consistent = replace(
        _CREDIT,
        instrument=InstrumentRef("memory", _BOND.primary, (alias,)),
    )
    row, = _Rows(QueryBondCalendar(_CURRENT, [_COUPON], credits=[consistent]))
    assert row["credited"] == Decimal("10.50") and row["posting_ids"] == ("post-1",)


def test_SameOwnerAliasesRemainValid() -> None:
    """Allow aliases repeated by events and holdings when their canonical primary is identical."""

    alias = NativeIdentifier("figi", "same-bond")
    instrument = InstrumentRef("memory", _BOND.primary, (alias,))
    event = replace(_COUPON, instrument=instrument)
    current = replace(_CURRENT, positions=(replace(_POSITION, instrument=instrument),))
    record = replace(
        _RECORD,
        positions=(replace(_POSITION, instrument=instrument, quantity=Decimal(2)),),
    )
    row, = _Rows(QueryBondCalendar(current, [event], record_snapshots=[record]))

    assert row["Volume"] == 5 and row["Payments"] == 50
    assert row["record_volume"] == 2 and row["gross_entitlement"] == 20


@pytest.mark.parametrize("field", ["event_id", "issuer_status"])
def test_NoncanonicalObligationLabelsAreRejected(field: str) -> None:
    """Keep whitespace from creating a second event or status identity."""

    with pytest.raises(ValueError, match="calendar label"):
        replace(_COUPON, **{field: getattr(_COUPON, field) + " "})


def test_NoncanonicalPostingLabelIsRejected() -> None:
    """Do not let whitespace bypass posting replay deduplication."""

    with pytest.raises(ValueError, match="calendar label"):
        replace(_CREDIT, posting_id=_CREDIT.posting_id + " ")


def test_GeneratorSideEffectsCannotChangeValidatedFinancialEvidence() -> None:
    """Aggregate detached canonical values after caller-controlled iterables resume."""

    event_cash = Money(10, "RUB")
    event_identity = NativeIdentifier("uid", "one")
    event = replace(_COUPON, instrument=InstrumentRef("memory", event_identity), amount=event_cash)

    def Obligations() -> Iterable[BondObligation]:
        yield event
        object.__setattr__(event_cash, "amount", 0)
        object.__setattr__(event_identity, "value", "other")

    event_view = QueryBondCalendar(_CURRENT, Obligations(), record_snapshots=[_RECORD])
    event_row, = _Rows(event_view)
    assert event_row["instrument_id"] == "one" and event_row["Payments"] == 50
    assert event_row["gross_entitlement"] == 20 and event_view.data["totals"]["RUB"]["Payments"] == 50
    assert type(event_cash.amount) is int and event_identity.value == "other", "the generator did not resume"

    credit_cash = Money("10.50", "RUB")
    credit_identity = NativeIdentifier("uid", "one")
    credit = replace(_CREDIT, instrument=InstrumentRef("memory", credit_identity), amount=credit_cash)

    def Credits() -> Iterable[BondCredit]:
        yield credit
        object.__setattr__(credit_cash, "amount", 0)
        object.__setattr__(credit_identity, "value", "other")

    credit_view = QueryBondCalendar(_CURRENT, [_COUPON], credits=Credits())
    credit_row, = _Rows(credit_view)
    assert credit_row["credited"] == Decimal("10.50") and credit_row["posting_ids"] == ("post-1",)
    assert credit_row["credits"][0]["amount"] == Decimal("10.50")
    assert type(credit_cash.amount) is int and credit_identity.value == "other", "the generator did not resume"

    record_account = replace(_ACCOUNT)
    record_identity = NativeIdentifier("uid", "one")
    record_position = replace(
        _POSITION, instrument=InstrumentRef("memory", record_identity), quantity=Decimal(2),
    )
    record = replace(_RECORD, account=record_account, positions=(record_position,))

    def Records() -> Iterable[PortfolioSnapshot]:
        yield record
        object.__setattr__(record_position, "quantity", 0)
        object.__setattr__(record_identity, "value", "other")
        object.__setattr__(record_account, "provider", "other")

    record_view = QueryBondCalendar(_CURRENT, [_COUPON], record_snapshots=Records())
    record_row, = _Rows(record_view)
    assert record_row["record_volume"] == 2 and record_row["gross_entitlement"] == 20
    assert type(record_position.quantity) is int and record_account.provider == "other", "generator did not resume"

    current_account = replace(_ACCOUNT)
    current = replace(_CURRENT, account=current_account)

    def EmptyCredits() -> Iterable[BondCredit]:
        object.__setattr__(current_account, "provider", "other")
        yield from ()

    current_view = QueryBondCalendar(current, [_COUPON], credits=EmptyCredits())
    current_row, = _Rows(current_view)
    assert current_view.data["provider"] == "memory" and current_row["Volume"] == 5
    assert current_account.provider == "other", "the empty generator did not run"


def test_StatefulTimezoneCannotShiftTheValidatedCalendarDate() -> None:
    """Reject a timezone before repeated offset reads can move the UTC day."""

    class ShiftingUTC(tzinfo):
        callbacks = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.callbacks += 1

            return timedelta(0) if self.callbacks == 1 else timedelta(hours=1)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    shifting = ShiftingUTC()
    portfolio = replace(_CURRENT)
    object.__setattr__(portfolio, "observed_at", datetime(2026, 12, 15, 0, 30, tzinfo=shifting))

    with pytest.raises(ValueError, match="datetime.UTC"):
        QueryBondCalendar(portfolio, [_COUPON])

    assert shifting.callbacks == 0, "validation invoked caller-controlled timezone code"


def test_TimezoneCallbackCannotExtendTheCreditBoundary() -> None:
    """Do not let timestamp validation admit a posting after the caller's as-of date."""

    class BoundaryMutator(tzinfo):
        target: PortfolioSnapshot | None = None
        callbacks = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.callbacks += 1
            assert self.target is not None
            object.__setattr__(self.target, "observed_at", datetime(2030, 1, 2, tzinfo=UTC))

            return timedelta(0)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    mutator = BoundaryMutator()
    portfolio = replace(_CURRENT)
    object.__setattr__(portfolio, "observed_at", datetime(2026, 12, 15, tzinfo=mutator))
    mutator.target = portfolio
    future = replace(_CREDIT, posting_id="future", credited_on=date(2029, 12, 31))

    with pytest.raises(ValueError, match="datetime.UTC"):
        QueryBondCalendar(portfolio, [_COUPON], credits=[future])

    assert mutator.callbacks == 0 and portfolio.observed_at.year == 2026


def test_TimezoneCallbackCannotChangeScopeOrCreateAuthoritativeZero() -> None:
    """Reject callback-bearing time before it can mutate validated account and holdings."""

    class EvidenceMutator(tzinfo):
        callbacks = 0

        def __init__(self, account: AccountRef, position: PortfolioPosition) -> None:
            self.account = account
            self.position = position

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.callbacks += 1
            object.__setattr__(self.account, "environment", Environment.LIVE)
            object.__setattr__(self.position, "quantity", Decimal(0))

            return timedelta(0)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    account = replace(_ACCOUNT)
    position = replace(_POSITION)
    mutator = EvidenceMutator(account, position)
    portfolio = replace(_CURRENT, account=account, positions=(position,))
    object.__setattr__(portfolio, "observed_at", datetime(2026, 12, 15, tzinfo=mutator))

    with pytest.raises(ValueError, match="datetime.UTC"):
        QueryBondCalendar(portfolio, [_COUPON])

    assert mutator.callbacks == 0
    assert account.environment is Environment.SANDBOX and position.quantity == 5


def test_NonUtcTimezoneIsRejectedBeforeSnapshotValidation() -> None:
    """Require the canonical UTC singleton, not merely an aware timestamp."""

    portfolio = replace(_CURRENT)
    object.__setattr__(
        portfolio,
        "observed_at",
        datetime(2026, 12, 15, 13, tzinfo=timezone(timedelta(hours=1))),
    )

    with pytest.raises(ValueError, match="datetime.UTC"):
        QueryBondCalendar(portfolio, [_COUPON])


def test_FractionalAccrualsAggregateBeforeRounding() -> None:
    """Preserve each sub-cent coupon and only round the resulting gross amounts."""

    tiny = replace(_COUPON, amount=Money("0.0008", "RUB"))
    data = QueryBondCalendar(_CURRENT, [tiny, replace(tiny, event_id="c2")]).data

    assert data["rows"][0]["amount_per_bond"] == Decimal("0.0008")
    assert data["rows"][0]["rounded"]["values"]["Payments"] == Decimal("0.00")
    assert data["totals"]["RUB"]["Payments"] == Decimal("0.008")
    assert data["rounded_totals"]["RUB"]["values"]["Payments"] == Decimal("0.01")


def test_FractionalCouponsAndBookedCredits():
    """Aggregate contractual amounts separately from three actual transfers and one replay."""

    current = replace(_CURRENT, positions=(replace(_POSITION, quantity=Decimal(1)),))
    obligations = [
        replace(_COUPON, event_id=f"c{index}", amount=Money(value, "RUB"))
        for index, value in enumerate(("0.123", "0.234", "0.345", "0.004"), 1)
    ]
    credits = [replace(_CREDIT, posting_id=f"p{i}", amount=Money("0.01", "RUB")) for i in range(3)]

    for group, exact, final in [(obligations[:3], "0.702", "0.70"), (obligations[::-1], "0.706", "0.71")]:
        view = QueryBondCalendar(current, group, record_snapshots=[_RECORD], credits=[*credits, credits[0]])
        assert view.data["totals"]["RUB"]["Payments"] == Decimal(exact)
        assert view.data["totals"]["RUB"]["gross_entitlement"] == 2 * Decimal(exact)
        assert view.data["totals"]["RUB"]["credited"] is None
        assert str(view.data["rounded_totals"]["RUB"]["values"]["Payments"]) == final

    credited = QueryBondCalendar(current, obligations[:1], credits=[*credits, credits[0]])
    assert credited.data["totals"]["RUB"]["credited"] == Decimal("0.03")
