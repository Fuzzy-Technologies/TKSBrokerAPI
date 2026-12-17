"""Offline T-Invest bond evidence decoding and cash-flow reconciliation."""

from collections.abc import Callable, Mapping
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal

import pytest

from tksbrokerapi.bond_cashflows import BondPayment, ProjectBondCashFlows
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    Operation,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.bond_events import (
    READ_ACCRUED_INTERESTS,
    READ_BOND_COUPONS,
    READ_BOND_EVENTS,
    BondEvidenceWindow,
    DecodeAccruedInterests,
    DecodeBondCoupons,
    DecodeBondEvents,
    MergeAccruedInterestWindows,
    MergeBondCouponWindows,
    MergeBondEventWindows,
    OpenTInvestBondEvents,
    ReadAccruedInterests,
    ReadBondCoupons,
    ReadBondEvents,
    ReconcileBondSchedule,
)
from tksbrokerapi.domain.money import Money, Quotation

_ID = "BBG000BOND"
_UID = "11111111-2222-3333-4444-555555555555"
_OPEN = date(2026, 12, 1)
_OBSERVED = date(2026, 12, 15)
_CUT = date(2027, 3, 1)
_END = date(2027, 6, 1)
_PAR = Money(1000, "RUB")


class RecordingTransport:
    """Record selected REST reads and replay deterministic response mappings."""

    def __init__(self, responses: Mapping[str, object]) -> None:
        """Store route fixtures without performing I/O."""

        self.responses = dict(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Return the selected route fixture or propagate its configured failure."""

        self.calls.append((url, dict(body)))
        response = self.responses[url.rsplit("/", 1)[-1]]

        if isinstance(response, BaseException):
            raise response

        if not isinstance(response, Mapping):
            raise TypeError("fixture response must be a mapping")

        return response

    def Close(self) -> None:
        """Record connector ownership without touching a network resource."""

        self.closed += 1


def _Window() -> BondEvidenceWindow:
    """Create one UID request scope with a trusted FIGI response alias."""

    return BondEvidenceWindow(
        InstrumentRef(
            "t-invest",
            NativeIdentifier("instrument_uid", _UID),
            (NativeIdentifier("figi", _ID),),
        ),
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 6, 1, tzinfo=UTC),
        "rub",
    )


def _AdjacentWindows() -> tuple[BondEvidenceWindow, BondEvidenceWindow]:
    """Split the fixture scope into closed windows sharing one exact instant."""

    window = _Window()
    boundary = datetime(2027, 3, 1, tzinfo=UTC)

    return replace(window, end_at=boundary), replace(window, start_at=boundary)


def _Open(
    transport: RecordingTransport,
) -> tuple[SessionConfig, ConnectorSession]:
    """Open the read-only adapter against a caller-owned recording transport."""

    config = SessionConfig(
        AccountRef("t-invest", Environment.LIVE, "fixture-account"),
        "https://fixture.invalid/rest",
    )

    def OpenTransport(selected: SessionConfig) -> RecordingTransport:
        """Keep the adapter bound to the exact caller-provided session scope."""

        assert selected is config

        return transport

    return config, OpenTInvestBondEvents(config, OpenTransport)


def _Q(value: str) -> dict[str, object]:
    """Encode a nonnegative decimal as a REST quotation."""

    amount = Decimal(value)
    units = int(amount)
    nano = int((amount - units) * 1_000_000_000)
    return {"units": str(units), "nano": nano}


def _Cash(value: str, currency: str = "rub") -> dict[str, object]:
    """Encode REST money."""

    return _Q(value) | {"currency": currency}


def _Coupon(day: str, amount: str | None, *, number: str = "1") -> dict[str, object]:
    """Build a coupon row with an optional unresolved amount."""

    row: dict[str, object] = {
        "figi": _ID,
        "couponDate": f"{day}T00:00:00Z",
        "couponNumber": number,
        "fixDate": f"{day}T00:00:00Z",
        "couponType": "COUPON_TYPE_CONSTANT",
        "couponStartDate": "2026-12-01T00:00:00Z",
        "couponEndDate": f"{day}T00:00:00Z",
        "couponPeriod": 90,
    }

    if amount is not None:
        row["payOneBond"] = _Cash(amount)

    return row


def _Event(
    kind: str,
    operation: str,
    day: str,
    amount: str | None,
    *,
    number: int = 1,
) -> dict[str, object]:
    """Build one provider event with issuer execution diagnostics."""

    row: dict[str, object] = {
        "instrumentId": _ID,
        "eventNumber": number,
        "eventType": kind,
        "eventDate": f"{day}T00:00:00Z",
        "fixDate": f"{day}T00:00:00Z",
        "rateDate": "2026-12-14T00:00:00Z",
        "payDate": f"{day}T00:00:00Z",
        "realPayDate": f"{day}T12:00:00Z",
        "defaultDate": "",
        "execution": "E",
        "operationType": operation,
        "eventTotalVol": _Q("1000000"),
        "value": _Q("30"),
        "note": "provider note",
        "couponStartDate": "2026-12-01T00:00:00Z",
        "couponEndDate": f"{day}T00:00:00Z",
        "couponPeriod": 90,
        "couponInterestRate": _Q("12.5"),
    }

    if amount is not None:
        row["payOneBond"] = _Cash(amount)

    return row


def _Accrued(day: str, value: str, nominal: str = "1000") -> dict[str, object]:
    """Build one currencyless provider accrual observation."""

    return {
        "date": f"{day}T00:00:00Z",
        "value": _Q(value),
        "valuePercent": _Q("1.25"),
        "nominal": _Q(nominal),
    }


def test_BondEvidenceDiscoveryIsLocalAndReadOnly():
    """Capability discovery and unsupported trading checks never reach transport."""

    transport = RecordingTransport({})
    config, connector = _Open(transport)
    submit = Operation[None, None]("submit_order", Capability.EXECUTION)

    with connector:
        assert connector.Config is config
        assert connector.Capabilities() == (Capability.INSTRUMENTS,)
        assert all(
            connector.Supports(operation)
            for operation in (
                READ_BOND_COUPONS,
                READ_BOND_EVENTS,
                READ_ACCRUED_INTERESTS,
            )
        )
        assert not connector.Supports(submit)

        with pytest.raises(UnsupportedOperation):
            connector.Invoke(submit, None)

        with pytest.raises(TypeError, match="bond evidence window"):
            connector.Invoke(READ_BOND_COUPONS, None)  # type: ignore[arg-type]

        assert transport.calls == []

    assert transport.closed == 1


def test_SelectedEvidenceReadsUseOneExactSharedWindowEach():
    """Choosing the three enrichments produces three bounded read-only calls."""

    event = _Event("EVENT_TYPE_CALL", "V", "2027-03-01", "980")
    event["instrumentId"] = _UID
    transport = RecordingTransport(
        {
            "GetBondCoupons": {"events": [_Coupon("2027-03-01", "30")]},
            "GetBondEvents": {"events": [event]},
            "GetAccruedInterests": {
                "accruedInterests": [_Accrued("2026-12-15", "1.50")]
            },
        }
    )
    _, connector = _Open(transport)
    window = _Window()

    with connector:
        coupons = ReadBondCoupons(connector, window)
        events = ReadBondEvents(connector, window)
        accrued = ReadAccruedInterests(connector, window)

    assert coupons[0].instrument_id == events[0].instrument_id == _UID
    assert accrued[0].instrument_id == _UID and accrued[0].currency == "RUB"
    expected_body = {
        "instrumentId": _UID,
        "from": "2026-12-01T00:00:00Z",
        "to": "2027-06-01T00:00:00Z",
    }
    prefix = (
        "https://fixture.invalid/rest/"
        "tinkoff.public.invest.api.contract.v1.InstrumentsService/"
    )
    assert transport.calls == [
        (prefix + "GetBondCoupons", expected_body),
        (prefix + "GetBondEvents", expected_body),
        (prefix + "GetAccruedInterests", expected_body),
    ]


def test_SuppliedEvidenceReplaysAfterCloseWithoutAnyRead():
    """Preloaded evidence stays usable offline and never triggers a refresh."""

    transport = RecordingTransport({})
    _, connector = _Open(transport)
    window = _Window()
    coupons = DecodeBondCoupons(
        {"events": [_Coupon("2027-03-01", "30")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )
    event = _Event("EVENT_TYPE_CALL", "V", "2027-03-01", "980")
    event["instrumentId"] = _UID
    events = DecodeBondEvents({"events": [event]}, instrument_id=_UID)
    accrued = DecodeAccruedInterests(
        {"accruedInterests": [_Accrued("2026-12-15", "1.50")]},
        instrument_id=_UID,
        currency="RUB",
    )
    connector.Close()

    assert ReadBondCoupons(connector, window, evidence=coupons) is coupons
    assert ReadBondEvents(connector, window, evidence=events) is events
    assert ReadAccruedInterests(connector, window, evidence=accrued) is accrued

    with pytest.raises(ValueError, match="outside the requested scope"):
        ReadBondCoupons(
            connector,
            window,
            evidence=(
                replace(coupons[0], payment_at=datetime(2027, 3, 1)),
            ),
        )

    assert transport.calls == [] and transport.closed == 1


@pytest.mark.parametrize(
    ("route", "payload", "read"),
    [
        (
            "GetBondCoupons",
            {"events": [], "hasNext": True},
            lambda session, window: ReadBondCoupons(session, window),
        ),
        (
            "GetBondEvents",
            {"error": {"code": 13}, "events": []},
            lambda session, window: ReadBondEvents(session, window),
        ),
        (
            "GetAccruedInterests",
            {},
            lambda session, window: ReadAccruedInterests(session, window),
        ),
    ],
)
def test_PartialAndErrorRepliesFailClosed(route, payload, read):
    """No partial or provider-error envelope can become valid empty evidence."""

    transport = RecordingTransport({route: payload})
    _, connector = _Open(transport)

    with connector, pytest.raises((TypeError, ValueError, RuntimeError)):
        read(connector, _Window())

    assert len(transport.calls) == 1


@pytest.mark.parametrize(("route", "row", "amount", "read"), [
    ("GetBondCoupons", _Coupon("2027-03-01", "30"), "payOneBond", ReadBondCoupons),
    ("GetBondEvents", _Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "1000"), "payOneBond", ReadBondEvents),
    ("GetAccruedInterests", _Accrued("2026-12-15", "1.50"), "value", ReadAccruedInterests),
])
@pytest.mark.parametrize("level", ["response", "row", "amount"])
def test_RequireCompleteBondEvidence(
    route: str, row: dict[str, object], amount: str,
    read: Callable[[ConnectorSession, BondEvidenceWindow], object], level: str,
) -> None:
    """Reject partial, contradictory and mistyped flags before admitting any payment."""

    field = "accruedInterests" if route == "GetAccruedInterests" else "events"
    complete = {"partial": False, "isPartial": False, "isConsistent": True}

    def Payload(flags: Mapping[str, object]) -> dict[str, object]:
        """Set flags at exactly one layer of a valid response."""

        if level == "response":
            return {field: [row], **flags}

        if level == "row":
            return {field: [{**row, **flags}]}

        value = row[amount]
        assert isinstance(value, dict), "The amount fixture must be a REST mapping"

        return {field: [{**row, amount: {**value, **flags}}]}

    transport = RecordingTransport({route: Payload(complete)})
    _, connector = _Open(transport)

    with connector:
        assert read(connector, _Window()), "An explicitly complete response was discarded"

        for flag, expected in complete.items():
            for invalid in (not expected, int(expected), str(expected).lower(), None):
                transport.responses[route] = Payload({flag: invalid})

                with pytest.raises(ValueError, match="incomplete"):
                    read(connector, _Window())

    assert len(transport.calls) == 13 and transport.closed == 1, "Invalid evidence caused hidden retries or leaks"


def test_ProviderFailurePropagatesWithoutTryingAnotherRead():
    """A failed selected read is not retried through another evidence endpoint."""

    transport = RecordingTransport(
        {"GetBondEvents": RuntimeError("recording transport failed")}
    )
    _, connector = _Open(transport)

    with connector, pytest.raises(RuntimeError, match="recording transport failed"):
        ReadBondEvents(connector, _Window())

    assert len(transport.calls) == 1
    assert transport.calls[0][0].endswith("/GetBondEvents")


def test_DispatchedEvidenceOutsideWindowFailsClosed():
    """A provider row outside the requested coverage cannot widen it implicitly."""

    transport = RecordingTransport(
        {"GetBondCoupons": {"events": [_Coupon("2027-06-02", "30")]}}
    )
    _, connector = _Open(transport)

    with connector, pytest.raises(ValueError, match="outside the requested scope"):
        ReadBondCoupons(connector, _Window())


@pytest.mark.parametrize(("route", "field", "row", "read"), [
    ("GetBondCoupons", "couponDate", _Coupon("2027-06-01", "30"), ReadBondCoupons),
    ("GetBondEvents", "eventDate", _Event("EVENT_TYPE_CPN", "C", "2027-06-01", "30"), ReadBondEvents),
    ("GetAccruedInterests", "date", _Accrued("2027-06-01", "1.50"), ReadAccruedInterests),
])
def test_OneNanosecondBeyondWindowRejected(
    route: str, field: str, row: Mapping[str, object], read: Callable[[ConnectorSession, BondEvidenceWindow], object],
) -> None:
    """A row just beyond the inclusive endpoint must never round into the window."""

    collection = "accruedInterests" if route == "GetAccruedInterests" else "events"
    outside = {**row, field: "2027-06-01T00:00:00.000000001Z"}
    transport = RecordingTransport({route: {collection: [outside]}})
    _, connector = _Open(transport)

    with connector, pytest.raises(ValueError, match=field):
        read(connector, _Window())

    assert len(transport.calls) == transport.closed == 1, "Invalid precision must not cause a retry or leak"


class _RepeatedHour(tzinfo):
    """Model the two offsets of a repeated hour without a system timezone database."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        """Only the second occurrence is at UTC offset zero."""

        return timedelta(0) if dt is not None and dt.fold else timedelta(hours=1)


def test_AdjacentWindowsShareOneZeroOffsetInstant() -> None:
    """The same wire boundary must merge across equivalent UTC representations."""

    left, right = _AdjacentWindows()
    repeated = left.end_at.replace(tzinfo=_RepeatedHour(), fold=1)
    alternatives = (
        (replace(left, end_at=repeated), right),
        (left, replace(right, start_at=repeated)),
    )

    for first, second in alternatives:
        assert first.Body()["to"] == second.Body()["from"], "the shared request boundary moved"
        assert MergeBondEventWindows((first, second), ((), ())) == (), "equivalent UTC endpoints split replay"

    with pytest.raises(ValueError, match="UTC"):
        replace(right, start_at=repeated.replace(fold=0))


@pytest.mark.parametrize("stamp", [
    "2027-03-01T12:00:00.1234561Z",
    "2027-03-01T12:00:00.12345601+00:00",
    "2027-03-01T12:00:00.123456001Z",
    "2027-03-01T12:00:00.1234560000Z",
    "2027-03-01T12:00:00+01:00",
    "2027-02-29T12:00:00Z",
    "2027-03-01T24:00:00Z",
    "2027-03-01T24:00:00.000000000+00:00",
])
def test_RejectLossyIssuerRevision(stamp: str) -> None:
    """A finer payment revision must fail before it can collapse into the earlier report."""

    event = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")
    original = {**event, "realPayDate": "2027-03-01T12:00:00.123456Z"}
    revision = {**event, "realPayDate": stamp}

    with pytest.raises(ValueError, match="realPayDate"):
        DecodeBondEvents({"events": [original, revision]}, instrument_id=_ID)


def test_ExactPaddedBoundariesPreserveIssuerRevisions() -> None:
    """Deduplicate equivalent UTC spellings and retain changes of one microsecond."""

    event = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")
    original = {**event, "realPayDate": "2027-03-01T12:00:00.123456Z"}
    repeated = {
        **event, "eventDate": "2027-03-01T00:00:00.000000000Z",
        "realPayDate": "2027-03-01T12:00:00.1234560+00:00",
    }
    revised = {**event, "realPayDate": "2027-03-01T12:00:00.12345700Z"}
    pages = tuple(
        DecodeBondEvents({"events": rows}, instrument_id=_UID, accepted_ids=(_ID,))
        for rows in ([original], [repeated, revised])
    )
    merged = MergeBondEventWindows(_AdjacentWindows(), pages)
    assert tuple(row.actual_payment_at for row in merged) == (
        datetime(2027, 3, 1, 12, 0, 0, 123456, tzinfo=UTC),
        datetime(2027, 3, 1, 12, 0, 0, 123457, tzinfo=UTC),
    ), "Replay must retain both distinct payment instants without duplicating the shared endpoint"


def test_AdjacentClosedWindowsDeduplicateEqualBoundaryRowsAndSortReplay():
    """Closed-window overlap counts identical rows once without trusting page order."""

    windows = _AdjacentWindows()
    boundary_coupon = DecodeBondCoupons(
        {"events": [_Coupon("2027-03-01", "30")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )[0]
    later_coupon = DecodeBondCoupons(
        {"events": [_Coupon("2027-06-01", "20", number="2")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )[0]
    boundary_event = DecodeBondEvents(
        {"events": [_Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )[0]
    later_event = DecodeBondEvents(
        {
            "events": [
                _Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "1000", number=2)
            ]
        },
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )[0]
    boundary_accrual = DecodeAccruedInterests(
        {"accruedInterests": [_Accrued("2027-03-01", "1.50")]},
        instrument_id=_UID,
        currency="RUB",
    )[0]
    later_accrual = DecodeAccruedInterests(
        {"accruedInterests": [_Accrued("2027-06-01", "0")]},
        instrument_id=_UID,
        currency="RUB",
    )[0]

    assert MergeBondCouponWindows(
        windows, ((boundary_coupon,), (later_coupon, boundary_coupon))
    ) == (boundary_coupon, later_coupon)
    assert MergeBondEventWindows(
        windows, ((boundary_event,), (later_event, boundary_event))
    ) == (boundary_event, later_event)
    assert MergeAccruedInterestWindows(
        windows, ((boundary_accrual,), (later_accrual, boundary_accrual))
    ) == (boundary_accrual, later_accrual)


def test_BoundaryRevisionIsPreservedForFailClosedReconciliation():
    """A changed repeated event remains two observations and makes valuation incomplete."""

    windows = _AdjacentWindows()
    original = DecodeBondEvents(
        {"events": [_Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )[0]
    changed = replace(original, payment_per_bond=Money(31, "RUB"))
    merged = MergeBondEventWindows(windows, ((original,), (changed,)))
    evidence = ReconcileBondSchedule(
        instrument_id=_UID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=_END,
        covered_through=_END,
        coupons=(),
        events=merged,
        accrued_interests=(),
    )

    assert merged == (original, changed)
    assert not evidence.complete
    assert evidence.conflicts[0].reason == "conflicting_coupon_event"


@pytest.mark.parametrize(
    "change",
    [
        {"start_at": datetime(2027, 3, 2, tzinfo=UTC)},
        {"start_at": datetime(2027, 2, 28, tzinfo=UTC)},
        {"currency": "USD"},
        {
            "instrument": InstrumentRef(
                "t-invest", NativeIdentifier("instrument_uid", "OTHER-UID")
            )
        },
    ],
)
def test_ReplayWindowsRejectGapsBroadOverlapAndScopeChanges(change):
    """Retry input cannot silently widen, truncate or change an evidence scope."""

    left, right = _AdjacentWindows()

    with pytest.raises(ValueError):
        MergeBondEventWindows((left, replace(right, **change)), ((), ()))


def test_ReplayRequiresOneImmutablePagePerExactWindow():
    """Missing and mutable retry pages fail before a partial result is returned."""

    windows = _AdjacentWindows()

    with pytest.raises(ValueError, match="requires one replay page"):
        MergeBondCouponWindows(windows, ((),))

    with pytest.raises(TypeError, match="immutable tuples"):
        MergeBondCouponWindows(windows, ((), []))  # type: ignore[arg-type]

    outside = DecodeBondCoupons(
        {"events": [_Coupon("2027-06-01", "30")]},
        instrument_id=_UID,
        accepted_ids=(_ID,),
    )

    with pytest.raises(ValueError, match="outside the requested scope"):
        MergeBondCouponWindows(windows, (outside, ()))


@pytest.mark.parametrize(
    "change",
    [
        {"end_at": datetime(2026, 12, 1, tzinfo=UTC)},
        {"start_at": datetime(2026, 12, 1)},
        {
            "instrument": InstrumentRef(
                "memory", NativeIdentifier("instrument_uid", _UID)
            )
        },
    ],
)
def test_BondEvidenceWindowRequiresCanonicalProviderAndUTC(change):
    """The request window cannot rely on local time or a foreign identifier."""

    window = _Window()
    values = {
        "instrument": window.instrument,
        "start_at": window.start_at,
        "end_at": window.end_at,
        "currency": window.currency,
    }

    with pytest.raises(ValueError):
        BondEvidenceWindow(**(values | change))


def test_DecodeCouponCalendarPreservesZeroUnknownAndOrdering():
    """An explicit zero is not the same as a missing future amount."""

    decoded = DecodeBondCoupons(
        {
            "events": [
                _Coupon("2027-06-01", None, number="2"),
                _Coupon("2027-03-01", "0", number="1"),
            ]
        },
        instrument_id=_ID,
    )

    assert [item.coupon_number for item in decoded] == [1, 2]
    assert decoded[0].amount == Money(0, "RUB")
    assert decoded[1].amount is None
    assert decoded[0].payment_at.tzinfo is UTC


def test_DecodeEventsPreservesExecutionDefaultAndUnknownTypes():
    """Novel codes and actual dates remain evidence instead of becoming receipts."""

    row = _Event("EVENT_TYPE_CALL", "V", "2027-03-01", "980")
    row.update(
        {
            "execution": "ED",
            "defaultDate": "2027-03-02T00:00:00Z",
            "realPayDate": "2027-03-05T00:00:00Z",
            "convertToFinToolId": "NEW-UID",
            "moneyFlowVal": _Cash("980000"),
        }
    )
    event = DecodeBondEvents({"events": [row]}, instrument_id=_ID)[0]

    assert event.event_type == "EVENT_TYPE_CALL" and event.operation_type == "V"
    assert event.execution == "ED" and event.default_at == datetime(
        2027, 3, 2, tzinfo=UTC
    )
    assert event.actual_payment_at == datetime(2027, 3, 5, tzinfo=UTC)
    assert event.aggregate_payment == Money(980000, "RUB")
    assert event.conversion_instrument_id == "NEW-UID"


def test_DecodeAccruedInterestIsDatedButNotAssumedDaily():
    """Sparse rows remain sparse observations with currency supplied by terms."""

    decoded = DecodeAccruedInterests(
        {
            "accruedInterests": [
                _Accrued("2026-12-15", "1.50"),
                _Accrued("2026-12-13", "1.00"),
            ]
        },
        instrument_id=_ID,
        currency="rub",
    )

    assert [item.observed_at.day for item in decoded] == [13, 15]
    assert [item.amount for item in decoded] == [
        Money("1.00", "RUB"),
        Money("1.50", "RUB"),
    ]


def test_ReconcileAmortizationWithoutExercisingCallOrCountingAccrual():
    """Only documented MTY principal and coupons feed the pure schedule."""

    coupons = DecodeBondCoupons(
        {
            "events": [
                _Coupon("2027-03-01", "30"),
                _Coupon("2027-06-01", "20", number="2"),
            ]
        },
        instrument_id=_ID,
    )
    events = DecodeBondEvents(
        {
            "events": [
                _Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "700", number=3),
                _Event("EVENT_TYPE_CALL", "M", "2027-04-01", "990", number=2),
                _Event("EVENT_TYPE_MTY", "CA", "2027-03-01", "300", number=1),
            ]
        },
        instrument_id=_ID,
    )
    accrued = DecodeAccruedInterests(
        {"accruedInterests": [_Accrued("2026-12-15", "2.50")]},
        instrument_id=_ID,
        currency="RUB",
    )
    evidence = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=_END,
        covered_through=_END,
        coupons=coupons,
        events=events,
        accrued_interests=accrued,
    )

    assert evidence.complete and not evidence.conflicts
    assert evidence.schedule.payments == (
        BondPayment(_CUT, Money(30, "RUB"), "coupon", record_date=_CUT),
        BondPayment(_CUT, Money(300, "RUB"), "principal", record_date=_CUT),
        BondPayment(_END, Money(20, "RUB"), "coupon", record_date=_END),
        BondPayment(_END, Money(700, "RUB"), "principal", record_date=_END),
    )
    assert all(
        payment.amount != Money("2.50", "RUB") for payment in evidence.schedule.payments
    )
    assert any(event.event_type == "EVENT_TYPE_CALL" for event in evidence.events)

    projection = ProjectBondCashFlows(
        evidence.schedule,
        valuation=_OBSERVED,
        settlement=_OBSERVED,
        horizon=_END,
        quote=Quotation(98, "percent"),
        accrued_interest=accrued[0].amount,
    )
    assert [mark.clean_price for mark in projection.marks if mark.clean_price] == [
        Money(980, "RUB"),
        Money(686, "RUB"),
    ]


def test_CouponSourcesMergeMissingFieldsButPreserveARevisionConflict():
    """Overlapping sources count a coupon once and expose a changed amount."""

    coupon = DecodeBondCoupons(
        {"events": [_Coupon("2027-03-01", "30")]},
        instrument_id=_ID,
    )
    matching = DecodeBondEvents(
        {"events": [_Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")]},
        instrument_id=_ID,
    )
    clean = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=_END,
        covered_through=_END,
        coupons=coupon,
        events=matching,
        accrued_interests=(),
    )
    assert len(clean.schedule.payments) == 1 and not clean.conflicts

    changed_row = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "31")
    changed = DecodeBondEvents({"events": [changed_row]}, instrument_id=_ID)
    conflicted = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=_END,
        covered_through=_END,
        coupons=coupon,
        events=changed,
        accrued_interests=(),
    )
    assert not conflicted.complete
    assert conflicted.conflicts[0].reason == "conflicting_coupon_event"
    assert conflicted.schedule.payments[0].amount == Money(30, "RUB")
    assert conflicted.schedule.payments[0].amount != Money(61, "RUB")


def test_MissingReadsDifferFromValidEmptyResponses():
    """Unavailable provider capabilities cannot masquerade as an empty calendar."""

    missing = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=None,
        covered_through=_END,
        coupons=None,
        events=None,
        accrued_interests=None,
    )
    empty = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=None,
        covered_through=_END,
        coupons=(),
        events=(),
        accrued_interests=(),
    )

    assert missing.unavailable_reads == (
        "GetBondCoupons",
        "GetBondEvents",
        "GetAccruedInterests",
    )
    assert not missing.complete and empty.complete
    assert empty.schedule.payments == () and empty.schedule.maturity is None


@pytest.mark.parametrize(
    "payload", [None, {}, {"events": None}, {"code": 3, "events": []}]
)
def test_InvalidOrFailedCouponResponses(payload):
    """Partial failures are caller-visible and never converted to an empty schedule."""

    with pytest.raises((TypeError, RuntimeError)):
        DecodeBondCoupons(payload, instrument_id=_ID)


@pytest.mark.parametrize(
    "change",
    [
        {"figi": "OTHER"},
        {"couponDate": "2027-03-01"},
        {"couponNumber": "-1"},
        {"payOneBond": {"currency": "rub", "units": "1", "nano": -1}},
    ],
)
def test_InvalidCouponEvidence(change):
    """Wrong scope, local time, signed counts and malformed decimals fail closed."""

    row = _Coupon("2027-03-01", "30") | change

    with pytest.raises(ValueError):
        DecodeBondCoupons({"events": [row]}, instrument_id=_ID)


@pytest.mark.parametrize("field", ["payOneBond", "moneyFlowVal"])
def test_NegativeIssuerPaymentsFailAtDecoderBoundary(field):
    """Neither per-bond nor aggregate issuer cash can cross as a negative obligation."""

    row = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")
    row[field] = {"currency": "rub", "units": "0", "nano": -1}

    with pytest.raises(ValueError, match="must be nonnegative"):
        DecodeBondEvents({"events": [row]}, instrument_id=_ID)


def test_InvalidAccruedInterestNominal():
    """A nonpositive nominal cannot support a percentage or cash comparison."""

    with pytest.raises(ValueError):
        DecodeAccruedInterests(
            {"accruedInterests": [_Accrued("2026-12-15", "1", nominal="0")]},
            instrument_id=_ID,
            currency="RUB",
        )


def test_EvidenceIsImmutable():
    """A replayed provider row cannot mutate after schedule construction."""

    evidence = DecodeBondEvents(
        {"events": [_Event("EVENT_TYPE_CALL", "N", "2027-03-01", "1000")]},
        instrument_id=_ID,
    )[0]

    with pytest.raises(FrozenInstanceError):
        evidence.execution = "D"  # type: ignore[misc]


@pytest.mark.parametrize(
    "change",
    [
        {"covered_through": date(2026, 12, 14)},
        {"maturity": date(2027, 6, 2)},
        {"opening_date": date(2027, 3, 1)},
    ],
)
def test_ReconcileRejectsEvidenceOutsideDeclaredCoverage(change):
    """The caller cannot widen or truncate provider coverage implicitly."""

    inputs = {
        "instrument_id": _ID,
        "nominal": _PAR,
        "opening_date": _OPEN,
        "observed_on": _OBSERVED,
        "maturity": _END,
        "covered_through": _END,
        "coupons": DecodeBondCoupons(
            {"events": [_Coupon("2027-03-01", "30")]}, instrument_id=_ID
        ),
        "events": (),
        "accrued_interests": (),
    }

    with pytest.raises(ValueError):
        ReconcileBondSchedule(**(inputs | change))


def test_ReconcileRejectsPaymentCurrencyMismatch():
    """A provider currency conflict cannot enter principal arithmetic."""

    coupon = _Coupon("2027-03-01", "30")
    coupon["payOneBond"] = _Cash("30", "usd")

    with pytest.raises(ValueError, match="incompatible money"):
        ReconcileBondSchedule(
            instrument_id=_ID,
            nominal=_PAR,
            opening_date=_OPEN,
            observed_on=_OBSERVED,
            maturity=_END,
            covered_through=_END,
            coupons=DecodeBondCoupons({"events": [coupon]}, instrument_id=_ID),
            events=(),
            accrued_interests=(),
        )


@pytest.mark.parametrize("kind", ["coupon", "principal"])
@pytest.mark.parametrize("foreign_first", [False, True])
def test_RejectForeignMoneyInEveryRevision(kind: str, foreign_first: bool) -> None:
    """A conflicting revision must pass the same currency checks as the retained event."""

    if kind == "coupon":
        row = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")

    else:
        row = _Event("EVENT_TYPE_MTY", "CA", "2027-03-01", "300")

    foreign = row | {"payOneBond": _Cash("31", "usd")}
    rows = [foreign, row] if foreign_first else [row, foreign]
    events = DecodeBondEvents({"events": rows}, instrument_id=_ID)

    with pytest.raises(ValueError, match="incompatible money"):
        ReconcileBondSchedule(
            instrument_id=_ID, nominal=_PAR, opening_date=_OPEN, observed_on=_OBSERVED,
            maturity=_END, covered_through=_END, coupons=(), events=events, accrued_interests=(),
        )


def test_AccruedRevisionsRemainVisibleAndMakeEvidenceIncomplete():
    """Equal duplicates are harmless, while a changed same-time quote is preserved."""

    decoded = DecodeAccruedInterests(
        {
            "accruedInterests": [
                _Accrued("2026-12-15", "1"),
                _Accrued("2026-12-15", "1"),
                _Accrued("2026-12-15", "2"),
            ]
        },
        instrument_id=_ID,
        currency="RUB",
    )
    evidence = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=None,
        covered_through=_END,
        coupons=(),
        events=(),
        accrued_interests=decoded,
    )

    assert len(evidence.accrued_interests) == 3
    assert not evidence.complete
    assert evidence.conflicts[-1].reason == "conflicting_accrued_revision"


@pytest.mark.parametrize(
    "kind, operation",
    [
        ("EVENT_TYPE_CPN", "C"),
        ("EVENT_TYPE_MTY", "CM"),
    ],
)
def test_MissingContractualPaymentDateIsVisible(kind, operation):
    """A dated provider event without its scheduled cash date cannot disappear."""

    row = _Event(kind, operation, "2027-03-01", "30")
    row.pop("payDate")
    events = DecodeBondEvents({"events": [row]}, instrument_id=_ID)
    evidence = ReconcileBondSchedule(
        instrument_id=_ID,
        nominal=_PAR,
        opening_date=_OPEN,
        observed_on=_OBSERVED,
        maturity=_END,
        covered_through=_END,
        coupons=(),
        events=events,
        accrued_interests=(),
    )

    assert not evidence.complete and evidence.schedule.payments == ()
    assert evidence.conflicts[0].reason == "missing_scheduled_payment_date"


def test_EvidenceCollectionsMustBeImmutableTypedTuples():
    """Mutable or untyped provider collections are rejected at the public boundary."""

    with pytest.raises(TypeError, match="immutable typed tuples"):
        ReconcileBondSchedule(
            instrument_id=_ID,
            nominal=_PAR,
            opening_date=_OPEN,
            observed_on=_OBSERVED,
            maturity=None,
            covered_through=_END,
            coupons=[],  # type: ignore[arg-type]
            events=(),
            accrued_interests=(),
        )


@pytest.mark.parametrize("source", ["coupons", "events", "both", "shifted_hours"])
@pytest.mark.parametrize("reversed_rows", [False, True])
def test_RescheduledCouponCannotBecomeTwoIncomeLegs(source: str, reversed_rows: bool) -> None:
    """Retain competing dates for one coupon and keep the independent redemption."""

    first = _Coupon("2027-03-01", "30")
    event = _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30", number=12)
    shifted = "2027-03-02T00:00:00Z"

    if source == "shifted_hours":
        event["couponStartDate"] = "2026-12-01T01:00:00Z"
        event["couponEndDate"] = "2027-03-01T23:59:59Z"

    coupons = [] if source == "events" else [first]
    events = [] if source == "coupons" else [{**event, "payDate": shifted}]

    if source == "coupons":
        coupons.append({**first, "couponDate": shifted, "couponEndDate": shifted})

    elif source == "events":
        events.append({**event, "couponEndDate": shifted})

    events.append(_Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "1000"))
    decoded = DecodeBondCoupons({"events": coupons}, instrument_id=_ID)
    issued = DecodeBondEvents({"events": events}, instrument_id=_ID)
    evidence = ReconcileBondSchedule(
        instrument_id=_ID, nominal=_PAR, opening_date=_OPEN, observed_on=_OBSERVED,
        maturity=_END, covered_through=_END, coupons=decoded[::-1] if reversed_rows else decoded,
        events=issued[::-1] if reversed_rows else issued, accrued_interests=(),
    )
    plan = ProjectBondCashFlows(evidence.schedule, valuation=_OBSERVED, settlement=_OBSERVED, horizon=_END)

    assert not evidence.complete and plan.status == "incomplete", "A moved coupon looked conclusive"
    assert len(evidence.coupons) + len(evidence.events) == 3, "The original or amended schedule was lost"
    assert evidence.events == (issued[::-1] if reversed_rows else issued), "Issuer instants were normalized away"
    assert [(row.payment_date, row.kind, row.reason) for row in evidence.conflicts] == [
        (_CUT, "coupon", "conflicting_payment_date"),
        (date(2027, 3, 2), "coupon", "conflicting_payment_date"),
    ], "Conflicts did not identify both possible dates"
    assert [(leg.kind, leg.amount) for leg in plan.cash_flows] == [
        ("principal", _PAR),
    ], "A disputed coupon date created income or suppressed a known redemption"
    assert plan.gaps == (
        (_CUT, "conflicting_coupon_date"), (date(2027, 3, 2), "conflicting_coupon_date"),
    ), "Both competing coupon dates must remain visible"


def test_RescheduledAmortizationWithholdsUncertainMarksOnly() -> None:
    """Keep the known coupon while withholding a disputed capital reduction and its marks."""

    original = _Event("EVENT_TYPE_MTY", "CA", "2027-03-01", "300")
    shifted = {**original, "payDate": "2027-03-02T00:00:00Z"}
    final = _Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "700", number=2)
    rows = [original, shifted, final, _Event("EVENT_TYPE_CPN", "C", "2027-03-01", "30")]
    evidence = ReconcileBondSchedule(
        instrument_id=_ID, nominal=_PAR, opening_date=_OPEN, observed_on=_OBSERVED,
        maturity=_END, covered_through=_END, coupons=(),
        events=DecodeBondEvents({"events": rows}, instrument_id=_ID), accrued_interests=(),
    )
    plan = ProjectBondCashFlows(
        evidence.schedule, valuation=_OBSERVED, settlement=_OBSERVED, horizon=_END, quote=Quotation(98, "percent"),
    )

    assert not evidence.complete and plan.status == "incomplete", "The same amortization was applied twice"
    assert [(leg.kind, leg.amount.amount) for leg in plan.cash_flows] == [
        ("coupon", 30), ("principal", 700),
    ], "A disputed repayment affected unrelated cash"
    assert plan.marks[0].clean_price == Money(980, "RUB"), "A revision altered the pre-event balance"
    assert all(mark.clean_price is None for mark in plan.marks[1:]), "An uncertain nominal was priced"
    assert plan.gaps[0] == (_CUT, "conflicting_principal_date"), "The first affected day was lost"


@pytest.mark.parametrize(("start", "end"), [
    ("2027-03-01T00:00:00Z", "2027-06-01T00:00:00Z"),
    ("2026-12-01T00:00:00Z", "2027-06-01T00:00:00Z"),
    ("2026-12-02T00:00:00Z", "2027-03-01T00:00:00Z"),
    (None, None),
])
def test_IndependentCouponAndEventNumbersCanCoincide(start: str | None, end: str | None) -> None:
    """An event for another accrual period may reuse the coupon catalogue number."""

    later = _Event("EVENT_TYPE_CPN", "C", "2027-06-01", "30")
    later["couponStartDate"] = start
    later["couponEndDate"] = end
    redemption = _Event("EVENT_TYPE_MTY", "CM", "2027-06-01", "1000")
    evidence = ReconcileBondSchedule(
        instrument_id=_ID, nominal=_PAR, opening_date=_OPEN, observed_on=_OBSERVED,
        maturity=_END, covered_through=_END,
        coupons=DecodeBondCoupons({"events": [_Coupon("2027-03-01", "30")]}, instrument_id=_ID),
        events=DecodeBondEvents({"events": [later, redemption]}, instrument_id=_ID), accrued_interests=(),
    )
    plan = ProjectBondCashFlows(evidence.schedule, valuation=_OBSERVED, settlement=_OBSERVED, horizon=_END)

    assert evidence.complete and plan.status == "scheduled", "Independent number spaces collided"
    assert [leg.amount.amount for leg in plan.cash_flows] == [30, 30, 1000], "A distinct obligation was suppressed"


def test_CouponPeriodIdentityRequiresUTCDates() -> None:
    """A manually supplied local timestamp must not be interpreted as a UTC date."""

    coupon = DecodeBondCoupons({"events": [_Coupon("2027-03-01", "30")]}, instrument_id=_ID)[0]

    with pytest.raises(ValueError, match="UTC"):
        ReconcileBondSchedule(
            instrument_id=_ID, nominal=_PAR, opening_date=_OPEN, observed_on=_OBSERVED,
            maturity=_END, covered_through=_END,
            coupons=(replace(coupon, period_start=datetime(2026, 12, 1)),), events=(), accrued_interests=(),
        )
