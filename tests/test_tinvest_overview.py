"""Verify the read-only T-Invest bridge with synthetic, account-bound REST replies."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from unittest.mock import Mock, call

import pytest
from tinvest_fixtures import Payload

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.overview import ReadTInvestOverviewSnapshot
from tksbrokerapi.overview import QueryOverview, ReadOverview
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Projection
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

_CASH = (
    ("RUB000UTSTOM", "rub", 500, 1, "RU"),
    ("BBG0013HGFT4", "usd", 2, 80, "US"),
    ("BBG0013HJJ31", "eur", 3, 90, "EU"),
    ("BBG0013HRTL0", "cny", 5, 12, "CN"),
)
_CONFIG = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "fixture"), TKS_SANDBOX_REST_URL)
_PREFIX = "/tinkoff.public.invest.api.contract.v1."


def _Amount(units, code="rub", nano=0):
    """Build a string-valued MoneyValue without going through a display price."""

    return {"currency": code, "units": str(units), "nano": nano}


def _Fixture():
    """Report the same four native balances in two independent response orders."""

    holdings = [
        {"figi": figi, "instrumentType": "currency", "quantity": _Amount(units), "currentPrice": _Amount(rate)}
        for figi, _, units, rate, _ in _CASH
    ]
    catalogue = [
        {"figi": figi, "isoCurrencyName": code, "countryOfRisk": country}
        for figi, code, _, _, country in _CASH
    ]
    portfolio = {"accountId": "fixture", "positions": holdings, "totalAmountPortfolio": _Amount(990)}
    limits = {
        "money": [_Amount(units, code) for _, code, units, _, _ in reversed(_CASH)],
        "blocked": [], "limitsLoadingInProgress": False,
    }

    return portfolio, limits, catalogue


def _Read(*responses, config=_CONFIG, **kwargs):
    """Capture the exact selected requests and assert deterministic cleanup."""

    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = responses
    factory = Mock(return_value=transport)

    try:
        snapshot = ReadTInvestOverviewSnapshot(config, factory, **kwargs)

    finally:
        factory.assert_called_once_with(config)
        transport.Close.assert_called_once_with()

    return snapshot, transport.Post.call_args_list


@pytest.mark.parametrize(("missing", "blocked", "blank"), [
    ((), 0, False), (("usd", "eur"), 0, False), (("usd", "eur"), 1, False),
    ((), 0, True), (("rub",), 0, False),
])
def test_FourCashRows(missing, blocked, blank):
    """Preserve native quantities, denomination and reservations in all five catalogue cases."""

    portfolio, limits, catalogue = _Fixture()
    catalogue = [item for item in catalogue if item["isoCurrencyName"] not in missing]

    if blank:
        portfolio["positions"][1]["instrumentType"] = ""

    if blocked:
        limits["blocked"] = [_Amount(blocked, "usd")]

    original = deepcopy((portfolio, limits, catalogue))

    with localcontext() as context:
        context.prec = 1
        snapshot, requests = _Read(portfolio, limits, currency_catalogue=catalogue)
        data = QueryOverview(snapshot.data, Projection).data

    expected = ["SandboxService/GetSandboxPortfolio", "OperationsService/GetPositions"]
    assert requests == [call(_CONFIG.endpoint + _PREFIX + route, {"accountId": "fixture"}) for route in expected]
    assert snapshot.name == "overview_snapshot", "CLI envelope does not describe an input snapshot"
    assert data == ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data, "wire round trip lost evidence"
    assert data["totals"] == {
        "nav": 990, "known_value": 990, "complete": True, "base_currency": "RUB", "position_count": 4,
        "data_complete": True, "nav_reconciliation": "exact", "delta": Decimal(0),
        "rounded_nav": Decimal("990.00"), "rounded_known_value": Decimal("990.00"),
        "currency_rule": {
            "currency": "RUB", "version": "ISO4217-2026-09-17/v1", "minor_unit": Decimal("0.01"),
            "rounding": "ROUND_HALF_EVEN", "status": "known",
        },
    }, "cash totals disagree with the independently reported NAV"
    assert data["orders"] is None and data["calendar"] is None, "optional queries became observed empty results"
    assert data["conflict"] == "unverified_revision", "sequential REST reads proved a common trading revision"

    for row, (figi, code, units, rate, _) in zip(data["positions"], _CASH, strict=True):
        assert row["source_id"] == row["instrument_id"] == figi, "source identity changed"
        assert row["currency"] == code.upper() and row["asset"] == "cash", "cash identity changed"
        assert row["quantity"] == units and row["value"] == units * rate, "reserved cash left NAV"
        assert row["reserved_units"] == (blocked if code == "usd" else 0), "reservation moved across currencies"
        assert row["metadata_resolved"] == (code not in missing), "catalogue miss became a confirmed listing"

    assert original == (portfolio, limits, catalogue), "the adapter mutated the broker evidence"


@pytest.mark.parametrize(("environment", "endpoint", "route"), [
    pytest.param(Environment.LIVE, TKS_PRODUCTION_REST_URL, "OperationsService/GetPortfolio", id="live"),
    pytest.param(Environment.SANDBOX, TKS_SANDBOX_REST_URL, "SandboxService/GetSandboxPortfolio", id="sandbox"),
])
@pytest.mark.parametrize(("side", "money", "blocked", "expected_free", "expected_reserve"), [
    pytest.param("buy", _Amount(4150, nano=775_600_000), _Amount(849, nano=224_400_000),
                 "4150.7756", "849.2244", id="buy"),
    pytest.param("sell", _Amount(4123, nano=911_650_000), _Amount(0, nano=450_750_000),
                 "4123.91165", "0.45075", id="sell"),
    pytest.param("sell", _Amount(4124, nano=362_400_000), _Amount(0),
                 "4124.3624", "0", id="sell-shares-only"),
])
def test_RestingOrderReservationsReleaseOnCancellation(
    environment, endpoint, route, side, money, blocked, expected_free, expected_reserve,
):
    """Keep gross cash and NAV through a synthetic before, resting and released observation."""

    config = SessionConfig(AccountRef("t-invest", environment, "fixture"), endpoint)
    units = {"units": "5000", "nano": 0} if side == "buy" else {"units": "4124", "nano": 362_400_000}
    cash = Decimal("5000") if side == "buy" else Decimal("4124.3624")
    nav = Decimal("5000") if side == "buy" else Decimal("5024.3624")
    rounded_nav = Decimal("5000.00") if side == "buy" else Decimal("5024.36")
    share, = Payload("GetPortfolio")["positions"][:1]
    share.update(quantity={"units": "10", "nano": 0}, quantityLots={"units": "1", "nano": 0},
                 currentPrice=_Amount(90))
    positions = [{"figi": "RUB000UTSTOM", "instrumentType": "currency", "quantity": units, "currentPrice": _Amount(1)}]
    if side == "sell":
        positions.append(share)

    portfolio = {
        "accountId": "fixture", "positions": positions,
        "totalAmountPortfolio": _Amount(5000) if side == "buy" else _Amount(5024, nano=362_400_000),
    }
    order, = Payload("GetOrders")["orders"]
    order.update(direction=f"ORDER_DIRECTION_{side.upper()}", executionReportStatus="EXECUTION_REPORT_STATUS_NEW",
                 lotsRequested="1", lotsExecuted="0")
    views = []

    for resting in (False, True, False):
        limits = {
            "limitsLoadingInProgress": False, "money": [money if resting else {"currency": "rub", **units}],
            "blocked": [blocked] if resting else [], "securities": [],
        }
        if side == "sell":
            limits["securities"] = [{"instrumentUid": share["instrumentUid"],
                                     "balance": "0" if resting else "10", "blocked": "10" if resting else "0"}]

        orders = {"orders": [order] if resting else []}
        original = deepcopy((portfolio, limits, orders))
        snapshot, requests = _Read(portfolio, limits, orders, config=config, include_orders=True)
        view = QueryOverview(snapshot.data, Projection).data
        assert ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data == view
        assert requests == [call(endpoint + _PREFIX + method, {"accountId": "fixture"}) for method in (
            route, "OperationsService/GetPositions", "OrdersService/GetOrders",
        )]
        assert (portfolio, limits, orders) == original, "the connector changed the native observations"
        assert "unallocated_cash_reservations" not in view
        cash_row, *security_rows = view["positions"]
        assert (cash_row["asset"], cash_row["currency"], cash_row["quantity"], cash_row["value"]) == (
            "cash", "RUB", cash, cash,
        )
        assert cash_row["reserved_units"] == (Decimal(expected_reserve) if resting else 0)
        assert cash_row["quantity"] - cash_row["reserved_units"] == (Decimal(expected_free) if resting else cash)
        if side == "sell":
            held, = security_rows
            assert (held["quantity"], held["reserved_units"], held["value"]) == (10, 10 if resting else 0, 900)
        else:
            assert not security_rows

        if resting:
            pending, = view["orders"]
            assert pending == {"order_id": "fixture-order", "instrument_id": "fixture-security", "side": side,
                               "status": "active", "requested_lots": 1, "filled_lots": 0}
        else:
            assert view["orders"] == ()

        totals = view["totals"]
        assert totals["complete"] and totals["nav_reconciliation"] == "exact" and totals["delta"] == 0
        assert totals["nav"] == totals["known_value"] == nav
        assert totals["rounded_nav"] == totals["rounded_known_value"] == rounded_nav
        views.append(view)

    before, _, released = views
    assert released["positions"] == before["positions"] and released["totals"] == before["totals"]


def test_ReconcileRepeatedMoneyRowsPerCurrency():
    """Keep split and already-gross cash independent across currencies and exact through replay."""

    portfolio, limits, _ = _Fixture()
    limits["money"] = [_Amount(250), _Amount(0, "usd", 499_999_999), _Amount(3, "eur"),
                       _Amount(249, nano=999_999_999), _Amount(0, "usd", 500_000_000), _Amount(5, "cny")]
    limits["blocked"] = [_Amount(0, "usd", 500_000_000), _Amount(0, "eur", 100_000_000),
                         _Amount(0, nano=1), _Amount(0, "usd", 500_000_001)]

    with localcontext() as context:
        context.prec = 1
        snapshot, _ = _Read(portfolio, limits)
        view = QueryOverview(snapshot.data, Projection)

    assert ReadOverview(SerializeProjection(snapshot.name, snapshot.data)) == view
    rows = view.data["positions"]
    assert [(row["currency"], row["quantity"], row["reserved_units"], row["value"]) for row in rows] == [
        ("RUB", 500, Decimal("0.000000001"), 500), ("USD", 2, Decimal("1.000000001"), 160),
        ("EUR", 3, Decimal("0.1"), 270), ("CNY", 5, 0, 60),
    ]
    assert [row["quantity"] - row["reserved_units"] for row in rows] == [
        Decimal("499.999999999"), Decimal("0.999999999"), Decimal("2.9"), 5,
    ]
    assert "unallocated_cash_reservations" not in view.data and "unallocated_cash_balances" not in view.data
    assert view.data["totals"]["complete"] and view.data["totals"]["known_value"] == 990


def test_FullyReservedCashRetainsGrossValue():
    """Use an explicit zero free balance to corroborate a fully reserved cash position."""

    portfolio, limits, _ = _Fixture()
    limits["money"][-1] = _Amount(0)
    limits["blocked"] = [_Amount(500)]
    snapshot, _ = _Read(portfolio, limits)
    view = QueryOverview(snapshot.data, Projection).data
    cash, = (row for row in view["positions"] if row["currency"] == "RUB")
    assert cash["quantity"] == cash["reserved_units"] == cash["value"] == 500
    assert "unallocated_cash_reservations" not in view and view["totals"]["complete"]


def test_MissingCashDoesNotProveAFullReservation():
    """Only an observed zero can corroborate an entirely reserved currency."""

    portfolio, limits, _ = _Fixture()
    limits["money"].pop()
    limits["blocked"] = [_Amount(500)]
    snapshot, _ = _Read(portfolio, limits)
    view = QueryOverview(snapshot.data, Projection).data
    assert view["positions"][0]["reserved_units"] is None
    assert view["unallocated_cash_reservations"] == {"RUB": 500}


def test_OneNanoDifferenceInSplitCustodyFails():
    """Require exact agreement even when the split buckets nearly recover gross cash."""

    portfolio, limits, _ = _Fixture()
    limits["money"][-1] = _Amount(499, nano=999_999_998)
    limits["blocked"] = [_Amount(0, nano=1)]

    with pytest.raises(ValueError, match="portfolio and custody cash quantities disagree"):
        _Read(portfolio, limits)


def test_SuppliedSnapshotReplaysWithZeroTransportCalls():
    """Reuse immutable base evidence without opening a connector or changing the result."""

    portfolio, limits, catalogue = _Fixture()
    snapshot, _ = _Read(portfolio, limits, currency_catalogue=catalogue)
    blocked = Mock(side_effect=AssertionError("supplied evidence opened a transport"))
    detached = Projection(snapshot.name, dict(snapshot.data))

    replay = ReadTInvestOverviewSnapshot(_CONFIG, blocked, snapshot=detached)

    assert replay is detached, "replay rebuilt or mutated the immutable evidence"
    assert replay.data["include_orders"] is False and replay.data["coupon_period"] is None
    assert QueryOverview(replay.data, Projection) == QueryOverview(snapshot.data, Projection)
    blocked.assert_not_called()


def test_SuppliedSnapshotReplaysTheExactOptionalSelection():
    """Bind replay to the recorded order switch and normalized coupon window."""

    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 8, tzinfo=UTC)
    portfolio = {"accountId": "fixture", "positions": [], "totalAmountPortfolio": _Amount(0)}
    limits = {"money": [], "blocked": [], "limitsLoadingInProgress": False}
    snapshot, _ = _Read(portfolio, limits, {"orders": []}, include_orders=True, coupon_period=period)
    blocked = Mock(side_effect=AssertionError("supplied evidence opened a transport"))

    replay = ReadTInvestOverviewSnapshot(
        _CONFIG, blocked, include_orders=True, coupon_period=period, snapshot=snapshot,
    )

    assert replay is snapshot and replay.data["orders"] == () and replay.data["calendar"] == ()
    assert replay.data["coupon_period"] == period
    blocked.assert_not_called()


@pytest.mark.parametrize("change", [
    "account",
    "environment",
    "orders",
    "period",
    "catalogue",
    "clock",
    "kind",
    "missing_orders",
    "missing_calendar",
])
def test_SuppliedSnapshotRejectsForeignOrInapplicableEvidence(change):
    """Fail before transport when supplied evidence has another scope, selection or clock."""

    portfolio, limits, catalogue = _Fixture()
    snapshot, _ = _Read(portfolio, limits, currency_catalogue=catalogue)
    config = _CONFIG
    options = {"snapshot": snapshot}

    if change == "account":
        config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "other"), TKS_SANDBOX_REST_URL)

    elif change == "environment":
        config = SessionConfig(AccountRef("t-invest", Environment.LIVE, "fixture"), TKS_PRODUCTION_REST_URL)

    elif change == "orders":
        options["include_orders"] = True

    elif change == "period":
        options["coupon_period"] = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)

    elif change == "catalogue":
        options["currency_catalogue"] = catalogue

    elif change == "clock":
        data = dict(snapshot.data)
        data["observed_at"] = data["observed_at"].astimezone(timezone(timedelta(hours=3)))
        options["snapshot"] = Projection(snapshot.name, data)

    elif change == "kind":
        options["snapshot"] = Projection("overview", snapshot.data)

    elif change == "missing_orders":
        data = dict(snapshot.data)
        data["include_orders"] = True
        options["include_orders"] = True
        options["snapshot"] = Projection(snapshot.name, data)

    else:
        period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
        data = dict(snapshot.data)
        data["coupon_period"] = period
        options["coupon_period"] = period
        options["snapshot"] = Projection(snapshot.name, data)

    blocked = Mock(side_effect=AssertionError("invalid supplied evidence opened a transport"))

    with pytest.raises((TypeError, ValueError)):
        ReadTInvestOverviewSnapshot(config, blocked, **options)

    blocked.assert_not_called()


@pytest.mark.parametrize("identity", [
    {"positionUid": "pool", "uid": "first", "instrumentUid": "other"},
    {"positionUid": "pool", "instrumentUid": False},
    {"instrumentUid": "uid", "figi": " padded "},
    {"figi": None, "ticker": "RUB"},
    {"figi": None, "positionUid": "pool"},
    {"positionUid": "BBG0013HGFT4"},
])
def test_InvalidPortfolioIdentityStopsBeforeCustody(identity):
    """A pool ID must not mask corrupt listing evidence or reuse another holding's source."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"][0].update(identity)
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [portfolio, limits, {"orders": []}]

    with pytest.raises(ValueError):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True)

    transport.Post.assert_called_once_with(
        _CONFIG.endpoint + _PREFIX + "SandboxService/GetSandboxPortfolio", {"accountId": "fixture"},
    )
    transport.Close.assert_called_once_with()


@pytest.mark.parametrize("change", ["price", "identity", "scope"])
def test_CustodyReadCannotRewritePortfolioEvidence(change):
    """Detect a reused response buffer even if equal and opposite price changes leave NAV unchanged."""

    portfolio, limits, _ = _Fixture()
    transport = Mock(spec_set=["Post", "Close"])

    def Read(route, body):
        """Mutate the first response as soon as the second request uses the transport."""

        if route.endswith("Portfolio"):
            return portfolio

        usd, eur = portfolio["positions"][1:3]

        if change == "price":
            usd["currentPrice"]["units"] = "83"
            eur["currentPrice"]["units"] = "88"

        elif change == "identity":
            usd["positionUid"] = "changed"

        else:
            usd["accountId"] = "other"

        return limits

    transport.Post.side_effect = Read

    with pytest.raises(ValueError, match="original holdings changed"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True)

    assert transport.Post.call_count == 2, "Untrusted evidence allowed another optional read"
    transport.Close.assert_called_once_with()


def test_OptionalReadsRetainTheOriginalBondIdentity():
    """Keep the original listing when the orders reader reuses the portfolio response buffer."""

    portfolio, limits, _ = _Fixture()
    bond = {"figi": "original", "instrumentType": "bond", "quantity": _Amount(2), "extra": [{"nested": "row"}]}
    portfolio["positions"].append(bond)
    transport = Mock(spec_set=["Post", "Close"])

    def Read(route, body):
        """Overwrite the listing only after the custody observations have been reconciled."""

        if route.endswith("Portfolio"):
            return portfolio

        if route.endswith("GetPositions"):
            return limits

        if route.endswith("GetOrders"):
            bond["figi"] = "another"

            return {"orders": []}

        assert body["instrumentId"] == "original", "Unrelated bond was queried after the listing changed"

        return {"events": []}

    transport.Post.side_effect = Read
    bounds = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    snapshot = ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True, coupon_period=bounds)
    assert snapshot.data["positions"][-1]["instrument_id"] == "original", "Orders changed a prior holding"
    assert transport.Post.call_count == 4, "The selected bond calendar was skipped or duplicated"
    transport.Close.assert_called_once_with()


def test_MixedHoldingsOrdersAndCalendar():
    """Distinguish units, pending lots, independent reservations and per-bond payments."""

    portfolio = Payload("GetPortfolio")
    portfolio.update(accountId="fixture", totalAmountPortfolio=_Amount(3260, nano=30))
    portfolio["positions"][1] = {
        "instrumentUid": "bond-id", "figi": "B", "instrumentType": "bond", "quantity": _Amount(2),
        "currentPrice": _Amount(990), "currentNkd": _Amount(10),
    }
    limits = Payload("GetPositions")
    period = datetime(2026, 8, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
    payment = {"figi": "B", "couponDate": "2026-08-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(20)}
    snapshot, requests = _Read(
        portfolio, limits, Payload("GetOrders"), {"events": [payment]}, include_orders=True, coupon_period=period,
    )
    data = QueryOverview(snapshot.data, Projection).data
    share, bond = data["positions"]
    assert share["quantity"] == 30 and share["reserved_units"] == 10, "reservation changed from units to lots"
    assert share["value"] == Decimal("1260.000000030"), "pricing lost wire precision"
    assert bond["reserved_units"] is None and bond["value"] == 2000, "missing custody or accrued interest changed"
    assert data["totals"]["complete"], "the exact mark and accrued coupon did not reconcile"
    order, = data["orders"]
    assert (order["order_id"], order["requested_lots"], order["filled_lots"]) == ("fixture-order", 2, 1)
    coupon, = data["calendar"]
    assert (coupon["instrument_id"], coupon["amount_per_bond"], coupon["currency"]) == ("bond-id", 20, "RUB")
    assert requests[2:] == [
        call(_CONFIG.endpoint + _PREFIX + "OrdersService/GetOrders", {"accountId": "fixture"}),
        call(_CONFIG.endpoint + _PREFIX + "InstrumentsService/GetBondCoupons", {
            "instrumentId": "bond-id", "from": period[0].isoformat(), "to": period[1].isoformat(),
        }),
    ], "optional reads changed scope or requested unrelated instruments"


def test_ExactOffsetCurrenciesAcrossOutputs(tmp_path, monkeypatch):
    """Prove per-currency detail when replacing USD and EUR with duplicate RUB would preserve NAV."""

    from test_overview_integration import Command, _ReadFields

    portfolio, limits, _ = _Fixture()
    portfolio["totalAmountPortfolio"] = _Amount(1000)
    rows = portfolio["positions"][:3]
    limits["money"] = []
    limits["blocked"] = [_Amount(1, "usd")]

    for holding, code, units, rate in zip(rows, ("rub", "usd", "eur"), (100, 1, 1), (1, 60, 40), strict=True):
        holding.update(quantity=_Amount(units), currentPrice=_Amount(rate))
        limits["money"].append(_Amount(units, code))

    portfolio["positions"] = [
        {"figi": "S", "instrumentType": "share", "quantity": _Amount(1), "currentPrice": _Amount(800)}, *rows,
    ]
    snapshot, _ = _Read(portfolio, limits)
    source = tmp_path / "input.json"
    wire = SerializeProjection(snapshot.name, snapshot.data)
    source.write_text(wire, encoding="utf-8")
    oracle = {"RUB": (900, 90), "USD": (60, 6), "EUR": (40, 4)}
    python_data = QueryOverview(snapshot.data, Projection).data

    for code, (value, percent) in oracle.items():
        bucket = python_data["allocation"]["currency"][code]
        assert (bucket["value"], bucket["percent"]) == (value, percent), "native currency allocation changed"

    for name in ("json", "yaml", "xml", "html", "console", "markdown", "csv", "xlsx"):
        target = tmp_path / f"report.{name}"
        code = Command(monkeypatch, source, "--format", name, "--output", str(target))
        assert code == 0, f"{name} export failed"
        fields = _ReadFields(target, name)
        assert Decimal(fields["totals.nav"]) == 1000, f"{name} changed the independent NAV"
        assert Decimal(fields["positions[2].reserved_units"]) == 1, f"{name} lost a reservation"

        for code, (value, percent) in oracle.items():
            prefix = f"allocation.currency.{code}"
            assert Decimal(fields[prefix + ".value"]) == value, f"{name} changed the {code} value"
            assert Decimal(fields[prefix + ".percent"]) == percent, f"{name} changed the {code} weight"

    assert source.read_text(encoding="utf-8") == wire, "an exporter modified the original observation"


@pytest.mark.parametrize(("nav_nano", "complete", "percent"), [
    (912345000, True, Decimal(100)),
    (910000000, False, Decimal("100.0023238529382618174611040")),
])
def test_UnroundedForeignCashPreservesExactNavMismatch(
    nav_nano: int, complete: bool, percent: Decimal,
) -> None:
    """Keep the provider NAV separate from exact cash conversion without a tolerance."""

    portfolio = {
        "accountId": "fixture", "totalAmountPortfolio": _Amount(100, nano=nav_nano),
        "positions": [
            {
                "figi": "RUB000UTSTOM", "instrumentType": "currency",
                "quantity": _Amount(100),
            },
            {
                "figi": "BBG0013HGFT4", "instrumentType": "currency",
                "quantity": _Amount(0, "usd", 10000000),
                "currentPrice": _Amount(91, nano=234500000),
            },
        ],
    }
    limits = {
        "money": [_Amount(100), _Amount(0, "usd", 10000000)],
        "blocked": [], "securities": [], "limitsLoadingInProgress": False,
    }
    snapshot, requests = _Read(portfolio, limits)
    data = QueryOverview(snapshot.data, Projection).data
    allocation = data["allocation"]["currency"]

    assert data["totals"] == {
        "base_currency": "RUB", "nav": Decimal(100) + Decimal(nav_nano).scaleb(-9),
        "known_value": Decimal("100.912345"), "complete": complete, "position_count": 2,
        "data_complete": True, "nav_reconciliation": "exact" if complete else "below_minor_unit",
        "delta": Decimal(0) if complete else Decimal("-0.002345"),
        "rounded_nav": Decimal("100.91"), "rounded_known_value": Decimal("100.91"),
        "currency_rule": {
            "currency": "RUB", "version": "ISO4217-2026-09-17/v1", "minor_unit": Decimal("0.01"),
            "rounding": "ROUND_HALF_EVEN", "status": "known",
        },
    }, "foreign cash conversion hid the exact independent NAV"
    assert sum(bucket["percent"] for bucket in allocation.values()) == percent
    assert len(requests) == 2, "FX reconciliation added an unrelated provider read"


@pytest.mark.parametrize(("quantity_nano", "rate", "rate_nano", "known_value", "delta"), [
    pytest.param(370000000, 10, 12300000, "3.704551", "-0.004551", id="fractional-cash-control"),
    pytest.param(500000000, 7, 397136000, "3.698568", "0.001432", id="observed-positive-001432"),
    pytest.param(500000000, 7, 407280000, "3.703640", "-0.003640", id="observed-delta-003640"),
    pytest.param(500000000, 7, 411480000, "3.705740", "-0.005740", id="observed-delta-005740"),
])
def test_ExactCurrencySubtotalMismatchReplaysUnchanged(
    quantity_nano: int, rate: int, rate_nano: int, known_value: str, delta: str,
) -> None:
    """Keep the exact converted cash and independent broker totals through offline replay."""

    quantity = _Amount(0, "usd", quantity_nano)
    portfolio = {
        "accountId": "fixture",
        "positions": [{
            "figi": "BBG0013HGFT4", "instrumentType": "currency",
            "quantity": quantity, "currentPrice": _Amount(rate, nano=rate_nano),
        }],
        "totalAmountCurrencies": _Amount(3, nano=700000000),
        "totalAmountPortfolio": _Amount(3, nano=700000000),
    }
    limits = {"money": [quantity.copy()], "blocked": [], "limitsLoadingInProgress": False}
    snapshot, requests = _Read(portfolio, limits)
    overview = QueryOverview(snapshot.data, Projection)
    row, = overview.data["positions"]
    totals = overview.data["totals"]

    assert row["quantity"] == Decimal(quantity_nano).scaleb(-9), "The native cash quantity was rescaled"
    assert row["value"] == totals["known_value"] == Decimal(known_value), "The exact RUB value was rounded or rescaled"
    assert totals["nav"] == Decimal("3.70") and totals["complete"] is False, "The broker NAV mismatch was hidden"
    assert totals["nav"] - totals["known_value"] == Decimal(delta), "The independent RUB delta changed"
    assert totals["delta"] == Decimal(delta) and totals["nav_reconciliation"] == "below_minor_unit"
    assert totals["data_complete"] is True and snapshot.data["currency_policy_version"] == "ISO4217-2026-09-17/v1"
    assert len(requests) == 2, "The snapshot read fetched unrelated broker evidence"

    wire = SerializeProjection(snapshot.name, snapshot.data)
    saved = DeserializeProjection(wire)
    factory = Mock(side_effect=AssertionError("replay attempted broker I/O"))
    replay = ReadTInvestOverviewSnapshot(_CONFIG, factory, snapshot=Projection(saved["name"], saved["data"]))

    assert QueryOverview(replay.data, Projection) == ReadOverview(wire) == overview, "Replay changed the valuation"
    factory.assert_not_called()


def test_EmptyAndUnrequestedBlocks():
    """Recognize empty observations and preserve the selected environment without a route fallback."""

    config = SessionConfig(AccountRef("t-invest", Environment.LIVE, "fixture"), TKS_PRODUCTION_REST_URL)
    bounds = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    snapshot, requests = _Read(
        {"positions": [], "totalAmountPortfolio": _Amount(0)}, {"money": []}, {"orders": []},
        config=config, include_orders=True, coupon_period=bounds,
    )
    routes = ("OperationsService/GetPortfolio", "OperationsService/GetPositions", "OrdersService/GetOrders")
    assert requests == [call(config.endpoint + _PREFIX + route, {"accountId": "fixture"}) for route in routes]
    data = QueryOverview(snapshot.data, Projection).data
    assert data["positions"] == data["orders"] == data["calendar"] == (), "a confirmed empty read became unknown"
    assert data["totals"]["nav"] == 0 and data["totals"]["complete"], "an empty account lost its explicit NAV"


@pytest.mark.parametrize("change", ["loading", "missing", "unknown"])
def test_PositionsWithoutReservationEvidence(change):
    """Do not convert stale or absent limits into a confirmed zero."""

    portfolio, limits, _ = _Fixture()

    if change == "loading":
        limits.update(limitsLoadingInProgress=True, blocked=[_Amount(1, "usd")])

    elif change == "missing":
        del limits["blocked"]

    else:
        del limits["limitsLoadingInProgress"]

    snapshot, _ = _Read(portfolio, limits)
    assert all(row["reserved_units"] is None for row in snapshot.data["positions"]), "unconfirmed reserves became zero"


@pytest.mark.parametrize("quantity", [1, 9007199254740993])
def test_OneNanoDifferenceAndBalanceOnlyRuble(quantity):
    """Keep a single wire nano even when the caller uses low precision and no RUB listing exists."""

    portfolio = {"positions": [], "totalAmountPortfolio": _Amount(quantity, nano=1)}
    limits = {"money": [_Amount(quantity, nano=1)], "blocked": [], "limitsLoadingInProgress": False}

    with localcontext() as context:
        context.prec = 1
        snapshot, _ = _Read(portfolio, limits)

    view = QueryOverview(snapshot.data, Projection).data
    expected = Decimal(f"{quantity}.000000001")
    assert view["positions"][0]["source_id"] == "GetPositions:rub", "custody-only money lost its source"
    assert view["totals"]["known_value"] == expected and view["totals"]["complete"], "one native nano was lost"
    portfolio["totalAmountPortfolio"]["nano"] = 0
    changed, _ = _Read(portfolio, limits)
    assert not QueryOverview(changed.data, Projection).data["totals"]["complete"], "one-nano NAV mismatch passed"
    assert view["totals"]["nav"] == expected, "the previous snapshot mutated"


def test_MissingFigiAndUnpricedExposure():
    """Prefer UID and retain unresolved rows while pricing only independently supported marks."""

    portfolio, limits, catalogue = _Fixture()
    usd = portfolio["positions"][1]
    del usd["figi"]
    usd.update(instrumentUid="uid", positionUid="source", instrumentType="")
    catalogue[1]["uid"] = "uid"
    del portfolio["positions"][2]["currentPrice"]
    portfolio["positions"].insert(0, {
        "figi": "S", "instrumentType": "share", "quantity": _Amount(2), "currentPrice": _Amount(3, "usd"),
    })
    portfolio["positions"].append({"figi": "N", "instrumentType": "note", "quantity": _Amount(2)})
    snapshot, _ = _Read(portfolio, limits, currency_catalogue=catalogue)
    data = QueryOverview(snapshot.data, Projection).data
    share, _, usd, eur, _, note = data["positions"]
    assert share["value"] == 480, "a later cash row could not supply a confirmed FX rate"
    assert (usd["instrument_id"], usd["source_id"], usd["value"]) == ("uid", "source", 160)
    assert eur["value"] is None and note["value"] is None, "an unknown valuation became zero"
    assert data["allocation"]["currency"]["EUR"]["percent"] is None, "an unpriced asset acquired a weight"
    assert not data["totals"]["complete"] and data["totals"]["nav"] == 990, "the independent NAV was rescaled"


@pytest.mark.parametrize("change", [
    "duplicate", "mismatched", "bad_units", "negative", "missing", "currency", "conflict", "foreign", "bad_code",
])
def test_RejectIncoherentEvidence(change):
    """Stop inconsistent or malformed evidence before optional reads, even when totals might match."""

    portfolio, limits, _ = _Fixture()

    if change == "duplicate":
        portfolio["positions"][1]["positionUid"] = portfolio["positions"][2]["positionUid"] = "duplicate"

    elif change == "mismatched":
        limits["money"][1]["nano"] = 1

    elif change == "bad_units":
        portfolio["positions"][1]["quantity"]["units"] = True

    elif change == "negative":
        limits["blocked"] = [_Amount(-1, "usd")]

    elif change == "missing":
        del portfolio["totalAmountPortfolio"]

    elif change == "currency":
        portfolio["totalAmountPortfolio"]["currency"] = "usd"

    elif change == "conflict":
        portfolio["positions"][1]["isoCurrencyName"] = "eur"

    elif change == "foreign":
        limits["accountId"] = "other"

    else:
        limits["code"] = 3

    with pytest.raises((TypeError, ValueError)):
        _Read(portfolio, limits, include_orders=True)


@pytest.mark.parametrize("change", ["provider", "endpoint", "period", "orders", "catalogue"])
def test_RejectInvalidScopeBeforeFactory(change):
    """Reject invalid configuration before resolving authentication or sending requests."""

    factory = Mock(side_effect=AssertionError("transport opened before validation"))
    config = _CONFIG
    options = {}

    if change == "provider":
        config = SessionConfig(AccountRef("other", Environment.SANDBOX, "fixture"), _CONFIG.endpoint)

    elif change == "endpoint":
        config = SessionConfig(_CONFIG.account, TKS_PRODUCTION_REST_URL)

    elif change == "period":
        options["coupon_period"] = datetime(2026, 1, 1), datetime(2026, 1, 2)

    elif change == "orders":
        options["include_orders"] = 1

    else:
        options["currency_catalogue"] = ["broken"]

    with pytest.raises(ValueError):
        ReadTInvestOverviewSnapshot(config, factory, **options)

    factory.assert_not_called()


@pytest.mark.parametrize("money", [_Amount(2, "usd"), _Amount(0, "usd", 999_999_999)], ids=("gross", "split"))
def test_SplitCashAndUnallocatedReservations(money):
    """Never duplicate an aggregate across two custody rows or convert it into another holding."""

    portfolio, limits, _ = _Fixture()
    usd = portfolio["positions"][1]
    usd.update(positionUid="pool-a", quantity=_Amount(1))
    portfolio["positions"].append(dict(usd, positionUid="pool-b"))
    limits["money"][-2] = money
    limits["blocked"] = [_Amount(0, "usd", 500_000_000), _Amount(0, "usd", 500_000_001)]
    snapshot, _ = _Read(portfolio, limits)
    data = ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data
    rows = [item for item in data["positions"] if item["currency"] == "USD"]
    assert [row["source_id"] for row in rows] == ["pool-a", "pool-b"], "two custody identities collapsed"
    assert all(row["reserved_units"] is None for row in rows), "a reserve was attributed without evidence"
    assert data["unallocated_cash_reservations"] == {"USD": Decimal("1.000000001")}, "aggregate was lost"
    assert "unallocated_cash_balances" not in data, "the native USD holding was counted again"
    assert data["totals"]["complete"] and data["totals"]["known_value"] == 990, "reserve changed NAV"


def test_CurrencyCatalogueDescribesAListingAcrossCustodyPools():
    """Use listing metadata for each cash source without merging custody identities."""

    portfolio, limits, catalogue = _Fixture()
    usd = portfolio["positions"][1]
    usd.update(instrumentUid="usd-listing", positionUid="first-pool", quantity=_Amount(1))
    portfolio["positions"].append(dict(usd, positionUid="second-pool"))
    catalogue[1].update(uid="usd-listing", positionUid="first-pool")
    limits["blocked"] = [_Amount(1, "usd")]
    snapshot, _ = _Read(portfolio, limits, currency_catalogue=catalogue)
    data = QueryOverview(snapshot.data, Projection).data
    rows = [item for item in data["positions"] if item["currency"] == "USD"]
    assert tuple(row["source_id"] for row in rows) == ("first-pool", "second-pool"), "Catalogue collapsed two pools"
    assert all(row["metadata_resolved"] and row["country"] == "US" for row in rows), "Listing metadata was lost"
    assert data["unallocated_cash_reservations"] == {"USD": Decimal(1)}, "Catalogue assigned a shared reservation"
    assert data["allocation"]["currency"]["USD"]["value"] == 160, "Listing value changed across custody pools"


@pytest.mark.parametrize("field", ["instrumentUid", "figi"])
def test_OneCashListingCannotHaveTwoNativeCurrencies(field):
    """Reject contradictory currencies for one listing even when each cash value reconciles."""

    portfolio, limits, _ = _Fixture()
    usd, eur = portfolio["positions"][1:3]
    usd.update(positionUid="usd-pool", isoCurrencyName="USD")
    eur.update(positionUid="eur-pool", isoCurrencyName="EUR")
    usd[field] = eur[field] = "shared-listing"
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [portfolio, limits, {"orders": []}]

    with pytest.raises(ValueError, match="currency identifiers"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True)

    assert transport.Post.call_count == 2, "Conflicting currency identity allowed an optional request"
    transport.Close.assert_called_once_with()


@pytest.mark.parametrize("kind", ["", "currency"])
def test_AmbiguousCurrenciesKeepNativeEvidence(kind):
    """Distinguish a missing instrument identity from an independent report of native cash."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"][1].update(instrumentType=kind, figi="unlisted")
    limits["money"].append(_Amount(7, "chf"))
    limits["blocked"] = [_Amount(1, "usd"), _Amount(1, "chf")]
    snapshot, _ = _Read(portfolio, limits)
    data = ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data
    assert len(data["positions"]) == 4 and data["positions"][1]["currency"] is None, "a denomination was guessed"
    assert data["unallocated_cash_balances"] == {"USD": 2, "CHF": 7}, "an unmatched balance disappeared"
    assert data["unallocated_cash_reservations"] == {"USD": 1, "CHF": 1}, "unmatched reservations disappeared"
    assert not data["totals"]["complete"], "an unidentified position was valued"


@pytest.mark.parametrize("amounts", [{}, {"USD": -1}, {"USD": Decimal(-1)}, {"USD": Decimal(1)},
                                      {"USD": Decimal(1), "usd": Decimal(1)}])
def test_RejectInvalidUnallocatedReservations(amounts):
    """Reject malformed or duplicate evidence from a saved snapshot, independent of the adapter."""

    portfolio, limits, _ = _Fixture()
    limits["blocked"] = [_Amount(1, "usd")]
    snapshot, _ = _Read(portfolio, limits)

    with pytest.raises(ValueError):
        QueryOverview({**snapshot.data, "unallocated_cash_reservations": amounts}, Projection)


def test_SingleSecurityReservationCannotFundTwoPools():
    """Do not attribute the same broker custody row to two matching portfolio holdings."""

    portfolio = Payload("GetPortfolio")
    portfolio.update(accountId="fixture", totalAmountPortfolio=_Amount(2520, nano=60))
    portfolio["positions"][1] = dict(portfolio["positions"][0], positionUid="another")
    snapshot, _ = _Read(portfolio, Payload("GetPositions"))
    assert all(row["reserved_units"] is None for row in snapshot.data["positions"]), "one reservation counted twice"


@pytest.mark.parametrize("group", ["securities", "futures", "options"])
@pytest.mark.parametrize("quantities", [
    {"balance": "12", "blocked": "0"}, {"balance": "0", "blocked": "1"}, {"balance": "-1", "blocked": "0"},
    {"balance": "0"}, {"blocked": "0"}, {},
])
def test_MissingNonCashHoldingStopsOptionalReads(group, quantities):
    """A matching cash NAV must not conceal another position or a reservation held in custody."""

    portfolio, limits, _ = _Fixture()
    limits[group] = [{"instrumentUid": "extra", **quantities}]
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [portfolio, limits]

    with pytest.raises(ValueError, match="unmatched custody"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True)

    assert transport.Post.call_count == 2, "Unexplained exposure triggered an optional request"
    transport.Close.assert_called_once_with()


@pytest.mark.parametrize(("group", "kind"), [("securities", "share"), ("futures", "futures"), ("options", "option")])
def test_CustodyEvidenceDoesNotRevalueKnownHoldings(group, kind):
    """A duplicate, short balance or pending quantity never adds value or implies a reservation."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"instrumentUid": "known", "instrumentType": kind, "quantity": _Amount(-2)})
    limits[group] = [
        {"instrumentUid": "known", "balance": "-1", "blocked": "0"},
        {"instrumentUid": "known", "balance": "-1", "blocked": "0"},
        {"instrumentUid": "flat", "balance": "0", "blocked": "0"},
    ]
    snapshot, _ = _Read(portfolio, limits)
    view = QueryOverview(snapshot.data, Projection).data
    assert len(view["positions"]) == 5, "Custody evidence duplicated a holding"
    assert view["positions"][-1]["reserved_units"] is None, "A duplicate balance proved an executable reserve"
    assert view["totals"]["known_value"] == 990 and not view["totals"]["complete"], "Unpriced position gained value"


def test_SameListingDifferentCustodyPositions():
    """A second pool of one security must not conflict with or borrow the first pool's reservation."""

    portfolio = Payload("GetPortfolio")
    portfolio.update(accountId="fixture", totalAmountPortfolio=_Amount(2520, nano=60))
    portfolio["positions"][1] = dict(portfolio["positions"][0], positionUid="second")
    limits = Payload("GetPositions")
    first, = limits["securities"]
    first["positionUid"] = "fixture-holding"
    limits["securities"].append(dict(first, positionUid="second", balance="29", blocked="1"))
    snapshot, _ = _Read(portfolio, limits)
    assert [row["reserved_units"] for row in snapshot.data["positions"]] == [10, 1], "Custody pools were mixed"
    first["instrumentUid"] = "other"

    with pytest.raises(ValueError, match="identity"):
        _Read(portfolio, limits)


def test_LoadingLimitsCannotDisproveAnObservedPortfolio():
    """Do not reject the portfolio on the basis of pending custody rows."""

    portfolio, limits, _ = _Fixture()
    limits.update(limitsLoadingInProgress=True, futures=[{"instrumentUid": "pending", "balance": "1"}])
    snapshot, _ = _Read(portfolio, limits)
    assert len(snapshot.data["positions"]) == 4, "A pending response altered the independent portfolio"


def test_IncompleteCustodyCannotSupplyAMissingBalance():
    """Never complete a portfolio with balances from a pending limits refresh."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].pop(0)
    limits["limitsLoadingInProgress"] = True
    snapshot, _ = _Read(portfolio, limits)
    data = QueryOverview(snapshot.data, Projection).data
    assert len(data["positions"]) == 3 and not data["totals"]["complete"], "a pending cash balance completed NAV"


@pytest.mark.parametrize("key", ["orders", "positions", "money"])
def test_RejectContradictoryRowScope(key):
    """Reject untrusted row scope even when the response envelope names the expected account."""

    portfolio, limits, _ = _Fixture()
    orders = Payload("GetOrders")
    (portfolio | limits | orders)[key][0]["accountId"] = "other"

    with pytest.raises(ValueError, match="account"):
        _Read(portfolio, limits, orders, include_orders=True)


@pytest.mark.parametrize(("index", "path", "marker"), [
    pytest.param(0, (), {"isPartial": True}, id="partial-portfolio"),
    pytest.param(0, ("totalAmountPortfolio",), {"environment": "live"}, id="live-nav-in-sandbox"),
    pytest.param(0, ("positions", 1, "currentPrice"), {"provider": "foreign"}, id="foreign-mark"),
    pytest.param(1, ("money", 0), {"isConsistent": False}, id="inconsistent-cash"),
    pytest.param(2, ("orders", 0), {"partial": True}, id="partial-order"),
])
def test_RejectContradictoryObservationBeforeEnrichment(
    index: int, path: tuple[str | int, ...], marker: dict[str, object],
) -> None:
    """Matching NAV and account ID cannot certify partial or foreign evidence."""

    portfolio, limits, _ = _Fixture()
    responses = [portfolio, limits, Payload("GetOrders")]
    target = responses[index]

    for key in path:
        target = target[key]

    target.update(marker)
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = responses

    with pytest.raises(ValueError, match="incomplete|provider or environment"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True)

    assert transport.Post.call_count == index + 1, "an invalid observation allowed another read"
    transport.Close.assert_called_once_with()


@pytest.mark.parametrize("account", ["$fixture", "fixture "])
def test_RejectInvalidAccountBeforeFactory(account):
    """Check that the requested account will fit the overview schema before authentication."""

    config = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, account), _CONFIG.endpoint)
    factory = Mock(side_effect=AssertionError("invalid account reached the transport"))

    with pytest.raises(ValueError):
        ReadTInvestOverviewSnapshot(config, factory)

    factory.assert_not_called()


def test_RejectNonObjectEnvelope():
    """Apply the same response type contract as the portfolio reader."""

    with pytest.raises(TypeError, match="object"):
        _Read([])


@pytest.mark.parametrize("marker", [{"code": 7}, {"error": {}}, {"brokerAccountId": "foreign"}])
@pytest.mark.parametrize("path", [
    (0,), (0, "totalAmountPortfolio"), (0, "positions", 0),
    (0, "positions", 0, "quantity"), (0, "positions", 0, "currentPrice"),
    (0, "positions", -1, "quantityLots"), (0, "positions", -1, "currentNkd"),
    (1, "money", 0), (1, "blocked", 0), (1, "securities", 0), (1, "futures", 0),
    (1, "options", 0), (2, "orders", 0), (3, "events", 0), (3, "events", 0, "payOneBond"),
])
def test_RejectUntrustedEvidenceBeforeNextRead(path, marker):
    """Reject explicit errors and conflicting accounts on rows and amounts before the next request."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({
        "instrumentType": "bond", "figi": "B", "quantity": _Amount(1),
        "quantityLots": _Amount(1), "currentPrice": _Amount(99), "currentNkd": _Amount(1),
    })
    portfolio["totalAmountPortfolio"] = _Amount(1090)
    limits["blocked"] = [_Amount(1, "usd")]

    for field in ("securities", "futures", "options"):
        limits[field] = [{"instrumentUid": "flat", "balance": "0", "blocked": "0"}]

    event = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(3)}
    responses = [portfolio, limits, Payload("GetOrders"), {"events": [event]}]
    target = responses

    for key in path:
        target = target[key]

    target.update(marker)
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)

    with pytest.raises(ValueError, match="account|invalid overview"):
        _Read(*responses[:path[0] + 1], include_orders=True, coupon_period=period)


def test_ConfirmedZeroCannotCoexistWithAPositiveAggregate():
    """Reject a contradictory aggregate even when the confirmed row reservation is zero."""

    portfolio, limits, _ = _Fixture()
    snapshot, _ = _Read(portfolio, limits)
    assert "unallocated_cash_reservations" not in snapshot.data, "ordinary snapshots acquired an extra field"

    with pytest.raises(ValueError, match="assigned"):
        QueryOverview({**snapshot.data, "unallocated_cash_reservations": {"USD": Decimal(1)}}, Projection)


@pytest.mark.parametrize("reserve", [_Amount(10), _Amount(500, nano=1)])
def test_CustodyOnlyReserveCannotProveGrossCash(reserve):
    """An exact NAV match alone cannot classify a custody-only RUB observation."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].pop(0)
    limits["blocked"] = [reserve]
    snapshot, _ = _Read(portfolio, limits)
    data = ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data
    cash, = (row for row in data["positions"] if row["currency"] == "RUB")
    assert cash["quantity"] == 500 and cash["reserved_units"] is None and cash["value"] is None
    assert data["unallocated_cash_reservations"] == {"RUB": Decimal(reserve["units"]) + Decimal(reserve["nano"]).scaleb(-9)}
    assert data["totals"]["nav"] == 990 and data["totals"]["known_value"] == 490
    assert data["totals"]["nav_reconciliation"] == "unverifiable" and not data["totals"]["data_complete"]


def test_ReservationExceedsCashByOneNano():
    """Keep an oversized reservation separate from a known gross balance through a saved snapshot."""

    portfolio, limits, _ = _Fixture()
    limits["blocked"] = [_Amount(500, nano=1)]

    snapshot, _ = _Read(portfolio, limits)
    data = ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data
    cash, = (row for row in data["positions"] if row["currency"] == "RUB")
    assert cash["quantity"] == 500 and cash["reserved_units"] is None, "reservation exceeded the known balance"
    assert data["unallocated_cash_reservations"] == {"RUB": Decimal("500.000000001")}, "reservation was rounded"
    assert data["totals"]["known_value"] == data["totals"]["nav"] == 990, "reservation changed valuation"


@pytest.mark.parametrize("figi", [None, "B"])
def test_BondCalendarUsesInstrumentIdentity(figi):
    """Require a listing ID and fetch one schedule for two custody rows of the same bond."""

    portfolio, limits, _ = _Fixture()
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    portfolio["positions"].extend(
        {"positionUid": source, "figi": figi, "instrumentType": "bond", "quantity": _Amount(2)}
        for source in ("first", "second")
    )

    if figi is None:
        with pytest.raises(ValueError, match="requires an instrument UID or FIGI"):
            _Read(portfolio, coupon_period=period)

        return

    snapshot, requests = _Read(portfolio, limits, {"events": []}, coupon_period=period)
    assert requests[2:] == [call(_CONFIG.endpoint + _PREFIX + "InstrumentsService/GetBondCoupons", {
        "instrumentId": figi, "from": period[0].isoformat(), "to": period[1].isoformat(),
    })], "each custody row triggered a separate calendar request"
    sources = tuple(row["source_id"] for row in snapshot.data["positions"][-2:])
    assert sources == ("first", "second"), "deduplication merged distinct positions"


@pytest.mark.parametrize("aliases", ["portfolio", "complete_custody", "joined_custody"])
def test_BondCalendarReconcilesFigiAndUidAliases(aliases):
    """Fetch one FIGI-only provider schedule for aliased pools of a held bond."""

    portfolio, limits, _ = _Fixture()
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    first = {"positionUid": "first-pool", "instrumentType": "bond", "quantity": _Amount(2), "figi": "B"}
    second = {**first, "positionUid": "second-pool", "instrumentUid": "bond-uid"}

    if aliases != "portfolio":
        del second["figi"]
        limits["securities"] = [
            {"positionUid": "second-pool", "instrumentUid": "bond-uid", "figi": "B", "balance": "2", "blocked": "0"},
        ]

    if aliases == "joined_custody":
        limits["securities"][0]["positionUid"] = "first-pool"
        del limits["securities"][0]["figi"]

    portfolio["positions"].extend((first, second))
    event = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(5)}
    snapshot, requests = _Read(portfolio, limits, {"events": [event]}, {"events": [event]}, coupon_period=period)
    assert tuple(row["source_id"] for row in snapshot.data["positions"][-2:]) == ("first-pool", "second-pool"), (
        "Shared schedule merged distinct original positions"
    )
    assert len(requests) == 3 and requests[-1].args[1]["instrumentId"] == "bond-uid", "One listing was requested twice"
    coupon, = snapshot.data["calendar"]
    assert (coupon["instrument_id"], coupon["amount_per_bond"]) == ("bond-uid", 5), "Coupon lost its verified listing"


def test_ConflictingBondAliasesStopOptionalReads():
    """Reject contradictory FIGIs for one UID before performing optional reads."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].extend(
        {"positionUid": source, "instrumentUid": "one-uid", "figi": figi, "instrumentType": "bond", "quantity": _Amount(2)}
        for source, figi in (("first", "B"), ("second", "C"))
    )
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [portfolio, limits, {"orders": []}, {"events": []}, {"events": []}]

    with pytest.raises(ValueError, match="bond identity"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True, coupon_period=period)

    assert transport.Post.call_count == 2, "Conflicting bond aliases allowed an optional request"
    transport.Close.assert_called_once_with()


def test_TypedBondCalendarKeepsSharedFIGIHoldingsSeparate():
    portfolio, limits, _ = _Fixture()
    uids = ("first-bond", "second-bond")
    for uid in uids:
        portfolio["positions"].append({
            "positionUid": "pool-" + uid, "instrumentUid": uid, "figi": "B", "instrumentType": "bond",
            "quantity": _Amount(2),
        })
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    event = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1"}
    replies = [{"events": [dict(event, payOneBond=_Amount(amount))]} for amount in (5, 7)]

    snapshot, requests = _Read(portfolio, limits, *replies, coupon_period=period)

    assert requests[2:] == [call(_CONFIG.endpoint + _PREFIX + "InstrumentsService/GetBondCoupons", {
        "instrumentId": uid, "from": period[0].isoformat(), "to": period[1].isoformat(),
    }) for uid in uids]
    assert {(coupon["instrument_id"], coupon["amount_per_bond"]) for coupon in snapshot.data["calendar"]} == {
        (uids[0], 5), (uids[1], 7),
    }


@pytest.mark.parametrize("change", ["coupon", "period", "order", "instrument", "negative_coupon", "currency"])
def test_CalendarAndOrderConflicts(change):
    """Stop duplicate or unrelated evidence before an optional read can appear verified."""

    portfolio, limits, _ = _Fixture()
    bond = {"figi": "B", "quantity": _Amount(2), "instrumentType": "bond", "currentPrice": _Amount(10)}
    portfolio["positions"].append(bond)
    orders = Payload("GetOrders")
    coupon = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(3)}
    events = [coupon]
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)

    if change == "coupon":
        events.append(coupon)

    elif change == "period":
        coupon["couponDate"] = "2026-02-01T00:00:00Z"

    elif change == "order":
        orders["orders"] *= 2

    elif change == "instrument":
        coupon["figi"] = "other"

    elif change == "negative_coupon":
        coupon["payOneBond"] = _Amount(-1)

    else:
        bond["currentNkd"] = _Amount(1, "eur")

    with pytest.raises(ValueError):
        _Read(portfolio, limits, orders, {"events": events}, include_orders=True, coupon_period=period)


@pytest.mark.parametrize("field", ["orderId", "instrumentUid"])
def test_UnprojectableOrderIdentityStopsBeforeCalendar(field):
    """Reject reserved identifiers before collecting more evidence for an unusable snapshot."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"figi": "B", "instrumentType": "bond", "quantity": _Amount(2)})
    orders = Payload("GetOrders")
    orders["orders"][0][field] = "$reserved"
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [portfolio, limits, orders, {"events": []}]

    with pytest.raises(ValueError, match="identifier"):
        ReadTInvestOverviewSnapshot(_CONFIG, lambda _: transport, include_orders=True, coupon_period=period)

    assert transport.Post.call_count == 3, "An invalid order allowed a calendar request"
    transport.Close.assert_called_once_with()


def test_CouponTimestampRetainsTheExactWindowBoundary():
    """A provider nanosecond past the window cannot become an in-range payment."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"figi": "B", "instrumentType": "bond", "quantity": _Amount(2)})
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    event = {"figi": "B", "couponNumber": "1", "payOneBond": _Amount(3)}
    in_range = event | {"couponDate": "2026-01-05T00:00:00.000000000Z"}
    snapshot, _ = _Read(portfolio, limits, {"events": [in_range]}, coupon_period=period)
    assert snapshot.data["calendar"][0]["coupon_date"] == period[1], "An exact endpoint was lost"

    out_of_range = event | {"couponDate": "2026-01-05T00:00:00.000000001Z"}

    with pytest.raises(ValueError, match="couponDate"):
        _Read(portfolio, limits, {"events": [out_of_range]}, coupon_period=period)


@pytest.mark.parametrize("input_kind", ["missing", "uid", "rate", "nominal", "money", "custody", "rub"])
def test_PrimaryReadsRejectMalformedOrConflictingFields(input_kind):
    """Malformed inputs cannot fall through as empty or zero-valued positions."""

    portfolio, limits, catalogue = _Fixture()

    if input_kind == "missing":
        del portfolio["positions"][0]["figi"]

    elif input_kind == "uid":
        portfolio["positions"][1]["instrumentUid"] = "uid"
        catalogue[1].update(uid="uid", figi="conflicting-figi")

    elif input_kind == "rate":
        portfolio["positions"].append(dict(portfolio["positions"][1], positionUid="second", currentPrice=_Amount(81)))

    elif input_kind == "nominal":
        catalogue[0]["nominal"] = 1

    elif input_kind == "money":
        limits["money"] = {}

    elif input_kind == "custody":
        limits = {}

    else:
        portfolio["positions"][0]["currentPrice"] = _Amount(2)

    with pytest.raises((TypeError, ValueError)):
        _Read(portfolio, limits, currency_catalogue=catalogue)


def test_AmbiguousSecurityBalanceAndMissingBondInterest():
    """A lot-like custody balance cannot authorize a unit count or price an unrelated bond."""

    portfolio, limits = Payload("GetPortfolio"), Payload("GetPositions")
    portfolio.update(accountId="fixture", totalAmountPortfolio=_Amount(1260, nano=30))
    limits["securities"][0].update(balance="2", blocked="1")
    portfolio["positions"][1] = {
        "figi": "B", "instrumentType": "bond", "quantity": _Amount(2), "currentPrice": _Amount(99),
    }
    snapshot, _ = _Read(portfolio, limits)
    data = QueryOverview(snapshot.data, Projection).data
    share, bond = data["positions"]
    assert share["reserved_units"] is None, "a lot reservation became a unit reservation"
    assert bond["value"] is None and not data["totals"]["complete"], "missing accrued interest became zero"


def test_UnauthorizedTransportErrorNeverFallsBack():
    """An interrupted custody read closes the transport without changing the selected route."""

    portfolio, _, _ = _Fixture()

    with pytest.raises(TimeoutError):
        _Read(portfolio, TimeoutError(), include_orders=True)


@pytest.mark.parametrize("index", [0, 1, 2, 3])
@pytest.mark.parametrize("marker", [{"hasNext": True}, {"nextPageToken": "more"}, {"nextCursor": "more"}])
def test_RejectIncompleteResponsePages(index, marker):
    """Reject explicit continuation before a partial observation can look complete."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({
        "instrumentType": "bond", "figi": "B", "quantity": _Amount(2), "currentPrice": _Amount(99),
    })
    responses = [portfolio, limits, {"orders": []}, {"events": []}]
    responses[index].update(marker)
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)

    with pytest.raises(ValueError, match="incomplete"):
        _Read(*responses[:index + 1], include_orders=True, coupon_period=period)


def test_CouponPeriodUsesAbsoluteInstantsAtClockRollback():
    """Compare UTC instants when an earlier wall time is actually the later boundary."""

    from dateutil.tz import tzstr

    zone = tzstr("EST5EDT,M3.2.0,M11.1.0")
    start = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
    end = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"instrumentType": "bond", "figi": "B", "quantity": _Amount(1)})
    event = {"figi": "B", "couponDate": "2026-11-01T06:00:00Z", "couponNumber": "1", "payOneBond": _Amount(2)}
    snapshot, requests = _Read(portfolio, limits, {"events": [event]}, coupon_period=(start, end))
    assert len(snapshot.data["calendar"]) == 1, "an in-range payment vanished in the repeated hour"
    assert requests[-1].args[1] == {
        "instrumentId": "B", "from": "2026-11-01T05:45:00+00:00", "to": "2026-11-01T06:15:00+00:00",
    }, "the requested window changed during normalization"
    factory = Mock(side_effect=AssertionError("a reversed window reached authentication"))

    with pytest.raises(ValueError, match="period"):
        ReadTInvestOverviewSnapshot(_CONFIG, factory, coupon_period=(end, start))

    factory.assert_not_called()


@pytest.mark.parametrize(("block", "patch"), [
    ("orders", {"side": "unknown"}),
    ("orders", {"status": "filled"}),
    ("orders", {"filled_lots": 2}),
    ("orders", {"filled_lots": -1}),
    ("orders", {"requested_lots": True}),
    ("orders", {"instrument_id": ""}),
    ("orders", {"accountId": "foreign"}),
    ("orders", None),
    ("calendar", {"amount_per_bond": Decimal("-0.000000001")}),
    ("calendar", {"instrument_id": "unrelated"}),
    ("calendar", {"coupon_date": datetime(2026, 1, 8, tzinfo=UTC)}),
    ("calendar", {"coupon_number": True}),
    ("calendar", {"currency": "1"}),
    ("calendar", None),
])
def test_OptionalReplayRejectsContradictoryRows(block: str, patch: dict[str, object] | None) -> None:
    """Check normalized optional rows on both immutable replay and saved-file projection."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"figi": "B", "instrumentType": "bond", "quantity": _Amount(2)})
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    payment = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(0)}
    snapshot, _ = _Read(
        portfolio, limits, Payload("GetOrders"), {"events": [payment]}, include_orders=True, coupon_period=period,
    )
    factory = Mock(side_effect=AssertionError("replay opened a transport"))
    options = {"include_orders": True, "coupon_period": period}
    assert ReadTInvestOverviewSnapshot(_CONFIG, factory, snapshot=snapshot, **options) is snapshot
    assert ReadOverview(SerializeProjection(snapshot.name, snapshot.data)) == QueryOverview(snapshot.data, Projection)

    row, = snapshot.data[block]
    changed = (row, row) if patch is None else ({**row, **patch},)
    forged = Projection(snapshot.name, {**snapshot.data, block: changed})

    with pytest.raises(ValueError):
        ReadTInvestOverviewSnapshot(_CONFIG, factory, snapshot=forged, **options)

    with pytest.raises(ValueError):
        ReadOverview(SerializeProjection(forged.name, forged.data))

    factory.assert_not_called()


@pytest.mark.parametrize("change", [{"conflict": None}, {"base_currency": "USD"}])
def test_ReplayKeepsUnverifiedRubScope(change: dict[str, object]) -> None:
    """A second projection cannot certify a common revision or relabel RUB NAV."""

    portfolio, limits, _ = _Fixture()
    snapshot, _ = _Read(portfolio, limits)
    forged = Projection(snapshot.name, {**snapshot.data, **change})
    factory = Mock(side_effect=AssertionError("replay opened a transport"))

    with pytest.raises(ValueError):
        ReadTInvestOverviewSnapshot(_CONFIG, factory, snapshot=forged)

    factory.assert_not_called()


def test_CustodyOnlyUidRetainsHeldCouponIdentity() -> None:
    """A custody alias can scope the read while the saved payment still refers to a held listing."""

    portfolio, limits, _ = _Fixture()
    portfolio["positions"].append({"figi": "B", "instrumentType": "bond", "quantity": _Amount(2)})
    limits["securities"] = [{"figi": "B", "instrumentUid": "custody-uid", "balance": "2", "blocked": "0"}]
    period = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 5, tzinfo=UTC)
    event = {"figi": "B", "couponDate": "2026-01-03T00:00:00Z", "couponNumber": "1", "payOneBond": _Amount(5)}
    snapshot, calls = _Read(portfolio, limits, {"events": [event]}, coupon_period=period)
    assert calls[-1].args[1]["instrumentId"] == "custody-uid", "The request lost the verified alias"
    factory = Mock(side_effect=AssertionError("replay opened a transport"))
    replay = ReadTInvestOverviewSnapshot(_CONFIG, factory, snapshot=snapshot, coupon_period=period)
    view = ReadOverview(SerializeProjection(replay.name, replay.data))
    assert view.data["calendar"][0]["instrument_id"] == "B", "The payment cannot be joined to the original holding"
    factory.assert_not_called()


def test_FractionalQuoteIsNotAResult():
    """Multiply 300,000 units by 0.00326 RUB before applying the reporting quantum."""

    portfolio = {
        "accountId": "fixture", "totalAmountPortfolio": _Amount(978),
        "positions": [{
            "instrumentUid": "small-price", "instrumentType": "share",
            "quantity": {"units": "300000", "nano": 0}, "currentPrice": _Amount(0, nano=3260000),
        }],
    }
    snapshot, _ = _Read(portfolio, {"money": [], "blocked": [], "securities": [], "limitsLoadingInProgress": False})
    view = QueryOverview(snapshot.data, Projection).data

    assert view["positions"][0]["value"] == Decimal(978)
    assert str(view["totals"]["rounded_known_value"]) == "978.00"
    assert view["totals"]["nav_reconciliation"] == "exact"


def test_FractionalFxAggregation():
    """Multiply four balances by source FX marks before rounding any reporting-currency value."""

    portfolio, limits, catalogue = _Fixture()
    portfolio["totalAmountPortfolio"] = _Amount(0, nano=710_000_000)
    marks = (1_000_000_000, 117_000_000, 115_000_000, 800_000)

    for index, (row, rate) in enumerate(zip(portfolio["positions"], marks, strict=True)):
        if index == 0:
            row["quantity"] = _Amount(0, nano=123_000_000)
            limits["money"][-1] = _Amount(0, nano=123_000_000)

        else:
            row["currentPrice"] = _Amount(0, nano=rate)

    snapshot, _ = _Read(portfolio, limits, currency_catalogue=catalogue)
    data = ReadOverview(SerializeProjection(snapshot.name, snapshot.data)).data
    assert sorted(row["value"] for row in data["positions"]) == list(map(Decimal, ("0.004", "0.123", "0.234", "0.345")))
    assert data["totals"]["known_value"] == Decimal("0.706") and data["totals"]["delta"] == Decimal("0.004")
    assert str(data["totals"]["rounded_known_value"]) == "0.71"
