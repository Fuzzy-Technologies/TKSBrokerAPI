"""Exercise scoped, hypothetical exits on recorded portfolios and immutable offline snapshots."""

from collections.abc import Mapping
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from unittest.mock import Mock

import pytest
from tinvest_fixtures import ACCOUNT, AccountList, AssertRequest, Record

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest import overview as overview_connector, portfolio
from tksbrokerapi.domain.money import FxRate, Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import (
    BrokerMark,
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReason,
    ExitReceipt,
    ExitSale,
    ExitStatus,
    SaleFee,
)
from tksbrokerapi.overview import QueryOverview
from tksbrokerapi.portfolio_exit import ExitPlan, ExitSelection
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Projection
from tksbrokerapi.tinvest import TInvest

SCOPE = AccountRef("t-invest", Environment.SANDBOX, ACCOUNT["accountId"])
NOW = datetime(2026, 9, 15, 11, tzinfo=UTC)
LATER = NOW + timedelta(hours=2)
IDENTITY = NativeIdentifier("instrument_uid", "A")
BASIS = ExitBasis(
    "A", InstrumentKind.SHARE, 50, NOW - timedelta(days=1), "allocated",
    Money(5000, "RUB"), OrderCharges(posted_fee=Money(2, "RUB")), receipts=(),
)
SALE = ExitSale(
    "A", 50, LATER, "hypothetical", Quotation(110, "RUB"), OrderCharges(),
    tick=Quotation("0.01", "RUB"), fee_schedule=SaleFee("flat", Money(3, "RUB")),
)
MARK = BrokerMark("A", 50, NOW, "observed", Money(500, "RUB"))
FIRST = ExitSelection(IDENTITY, 5, 10, BASIS, SALE, MARK)
SECOND = ExitSelection(
    NativeIdentifier("instrument_uid", "B"), 5, 10, replace(BASIS, instrument_id="B"), replace(SALE, instrument_id="B"),
)
HOLDING = PortfolioPosition(InstrumentRef("t-invest", IDENTITY), InstrumentKind.SHARE, Decimal(80), Decimal(8))
SNAPSHOT = PortfolioSnapshot(SCOPE, NOW, (
    HOLDING, replace(HOLDING, instrument=InstrumentRef("t-invest", SECOND.instrument)),
))


def test_OneReadForSelectedExits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compare both paths, keep selected order and render twice without reopening the session."""

    payload = {**ACCOUNT, "positions": [
        {
            "instrumentUid": uid, "instrumentType": "share",
            "quantity": {"units": "80", "nano": 0}, "quantityLots": {"units": "8", "nano": 0},
        }
        for uid in ("B", "ignored", "A")
    ]}
    captured = Record(monkeypatch, payload, directory=AccountList(SCOPE.account_id))
    clock = Mock()
    clock.now.return_value = NOW
    monkeypatch.setattr(portfolio, "datetime", clock)
    plan = ExitPlan(SCOPE, (FIRST, SECOND, FIRST))

    with TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader:
        assert not captured, "Constructing an exit plan must be offline"
        default = trader.ReadPortfolio()
        discovery = captured.pop(0)
        assert (discovery.url or "").endswith("UsersService/GetAccounts"), "Account discovery route changed"
        AssertRequest(captured, "SandboxService/GetSandboxPortfolio", ACCOUNT)
        captured.clear()
        exits = trader.EstimateExits(plan)

    assert exits.snapshot == default and len(default.positions) == 3, "The default snapshot changed"
    assert exits.snapshot.account == SCOPE and exits.snapshot.observed_at == NOW, "Lost environment or observation time"
    assert plan.Estimate(default) == exits, "The facade changed offline exit components"
    assert tuple(row.selection for row in exits.rows) == (FIRST, SECOND), "The query leaked or reordered positions"
    assert exits.rows[0].result == EstimateExitProfit(BASIS, SALE, broker_mark=MARK), "Cash calculation diverged"

    with pytest.raises(FrozenInstanceError):
        FIRST.lots = 1  # type: ignore[misc]  # Verify runtime immutability.

    renderers = Renderers(SerializeProjection)
    document = renderers.Render(exits.Project(), "json")
    assert isinstance(document, str) and SCOPE.account_id not in document, "Projection leaked an account ID"
    assert document == renderers.Render(exits.Project(), "json"), "Rendering changed the scenario"
    data = DeserializeProjection(document)["data"]
    assert data["context"]["observed_at"] == NOW, "Snapshot timestamp changed"
    row = data["rows"][0]
    assert (row["lots"], row["lot_size"], row["units"]) == (5, 10, 50), "Position size replaced selected units"
    assert (row["price_origin"], row["assumed_price"], row["price_at"]) == ("scenario", 110, LATER), "Quote changed"
    assert row["broker_profit_loss"] == 500 and row["broker_at"] == NOW, "Broker evidence was overwritten"
    assert row["estimated_pretax_profit_loss"] == 495 and row["net_proceeds"] == 5497, "Wrong exit fee or basis"
    AssertRequest(captured, "SandboxService/GetSandboxPortfolio", ACCOUNT)


def test_OneObservationForOverviewAndSelectedExits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use recorded lots from the shared observation and replay saved estimates without I/O."""

    clock = Mock(now=Mock(return_value=NOW))
    monkeypatch.setattr(portfolio, "datetime", clock)
    price = {"currency": "rub", "units": "110", "nano": 0}
    payload = {
        **ACCOUNT, "totalAmountPortfolio": {**price, "units": "18100"}, "positions": [
            {
                "instrumentUid": uid, "figi": f"FIGI-{uid}", "positionUid": f"pool-{uid}",
                "instrumentType": "share", "quantity": {"units": "80", "nano": 0}, "currentPrice": price,
            } for uid in ("B", "A")
        ],
    }
    payload["positions"][1]["quantityLots"] = {"units": "8", "nano": 0}
    limits = {
        "money": [{**price, "units": "500"}], "blocked": [], "securities": [], "limitsLoadingInProgress": False,
    }
    plan = ExitPlan(SCOPE, (FIRST, SECOND, FIRST))
    config = SessionConfig(SCOPE, "https://fixture.invalid/rest")

    def Read(include_exit_holdings: bool) -> tuple[Projection, list[str]]:
        transport = Mock(spec_set=["Post", "Close"])
        transport.Post.side_effect = [payload, limits]
        snapshot = overview_connector.ReadTInvestOverviewSnapshot(
            config, lambda _: transport, include_exit_holdings=include_exit_holdings,
        )
        transport.Close.assert_called_once_with()
        return snapshot, [entry.args[0].rsplit("/", 1)[-1] for entry in transport.Post.call_args_list]

    with monkeypatch.context() as collection:
        collection.setattr(overview_connector, "datetime", clock)
        original, default_calls = Read(False)
        snapshot, opt_in_calls = Read(True)
    assert opt_in_calls == default_calls == ["GetSandboxPortfolio", "GetPositions"]
    exit_fields = {"exit_holdings", "exit_holdings_checksum"}
    assert exit_fields.isdisjoint(original.data)
    assert {key: value for key, value in snapshot.data.items() if key not in exit_fields} == original.data

    saved = DeserializeProjection(SerializeProjection(snapshot.name, snapshot.data))
    saved_snapshot = Projection(saved["name"], saved["data"])
    forbidden = Mock(side_effect=AssertionError("offline replay opened the transport"))
    replayed = overview_connector.ReadTInvestOverviewSnapshot(
        config, forbidden, snapshot=saved_snapshot, include_exit_holdings=True,
    )
    holdings = overview_connector.PortfolioFromTInvestOverview(replayed)
    assert holdings.observed_at == NOW and holdings.account == SCOPE
    assert holdings.positions[0].lots is None and holdings.positions[1].lots == Decimal(8)
    assert holdings.positions[1].instrument.aliases == (NativeIdentifier("figi", "FIGI-A"),)
    assert holdings.positions[2].lots is None and holdings.positions[2].kind is InstrumentKind.CURRENCY

    default = QueryOverview(original.data, Projection)
    overview = QueryOverview(replayed.data, Projection)
    assert SerializeProjection(default.name, default.data) == SerializeProjection(overview.name, overview.data)
    exits = plan.Estimate(holdings)
    combined = exits.Project(overview)
    combined_wire = SerializeProjection(combined.name, combined.data)
    assert combined_wire == SerializeProjection(combined.name, exits.Project(overview).data)
    assert combined.data == {**default.data, "exit_estimates": exits.Project().data["rows"]}
    assert exits.rows[0].Fields()["broker_profit_loss"] == Decimal(500)
    assert exits.rows[0].Fields()["estimated_pretax_profit_loss"] == Decimal(495)
    assert exits.rows[1].reasons == ("missing_lots",)
    first = combined.data["exit_estimates"][0]
    assert str(first["rounded"]["values"]["estimated_pretax_profit_loss"]) == "495.00"
    assert str(first["rounded_broker"]["values"]["broker_profit_loss"]) == "500.00"

    with pytest.raises(ValueError, match="requires opt-in"):
        overview_connector.PortfolioFromTInvestOverview(original)

    first, *rest = saved_snapshot.data["exit_holdings"]
    for changed in ({"source_id": "pool-A"}, {"lots": 8}, {"namespace": "figi"}):
        bad = Projection(saved_snapshot.name, {**saved_snapshot.data, "exit_holdings": ({**first, **changed}, *rest)})
        with pytest.raises(ValueError, match="does not match"):
            overview_connector.ReadTInvestOverviewSnapshot(
                config, forbidden, snapshot=bad, include_exit_holdings=True,
            )

    first_position, *other_positions = saved_snapshot.data["positions"]
    mismatched_units = ({**first_position, "quantity": Decimal(70)}, *other_positions)
    mismatched = Projection(saved_snapshot.name, {**saved_snapshot.data, "positions": mismatched_units})
    with pytest.raises(ValueError, match="exit holdings do not match the recorded observation"):
        overview_connector.PortfolioFromTInvestOverview(mismatched)

    forbidden.assert_not_called()
    calls = Record(monkeypatch, payload, directory=AccountList(SCOPE.account_id))
    with TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader:
        assert trader.EstimateExits(plan).rows == exits.rows

    assert [(entry.url or "").rsplit("/", 1)[-1] for entry in calls] == ["GetAccounts", "GetSandboxPortfolio"]


@pytest.mark.parametrize(("uid", "identity", "change", "reason"), [
    ("A", NativeIdentifier("instrument_uid", "A"), {"figi_alias": None}, None),
    ("A", NativeIdentifier("instrument_uid", "A"), {"figi_alias": "UNRELATED"}, None),
    ("N", NativeIdentifier("figi", "N"), {"namespace": "figi"}, "missing_position"),
    ("N", NativeIdentifier("instrument_uid", "N"), {"lots": Decimal(8)}, "missing_lots"),
])
def test_OverviewReplayBindsExitEvidenceToTheObservation(
    uid: str, identity: NativeIdentifier, change: dict[str, object], reason: str | None,
) -> None:
    """Reject edits limited to the lot and listing data after a snapshot is saved."""

    rows = [
        {
            "instrumentUid": native_id, "positionUid": f"pool-{native_id}", "instrumentType": "share",
            "quantity": {"units": "80", "nano": 0}, "currentPrice": {"currency": "rub", "units": "110", "nano": 0},
        } for native_id in ("A", "B", "N")
    ]
    for row in rows[:2]:
        row.update(figi="SHARED", quantityLots={"units": "8", "nano": 0})

    if reason != "missing_lots":
        rows[2]["quantityLots"] = {"units": "8", "nano": 0}

    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [
        {**ACCOUNT, "totalAmountPortfolio": {"currency": "rub", "units": "26400", "nano": 0}, "positions": rows},
        {"money": [], "blocked": [], "securities": [], "limitsLoadingInProgress": False},
    ]
    config = SessionConfig(SCOPE, "https://fixture.invalid/rest")
    observed = overview_connector.ReadTInvestOverviewSnapshot(config, lambda _: transport, include_exit_holdings=True)
    assert transport.Post.call_count == 2
    transport.Close.assert_called_once_with()

    def Reload(data: Mapping[str, object]) -> Projection:
        decoded = DeserializeProjection(SerializeProjection(observed.name, data))
        return Projection(decoded["name"], decoded["data"])

    selector = replace(
        FIRST, instrument=identity, basis=replace(BASIS, instrument_id=uid), sale=replace(SALE, instrument_id=uid),
        broker_mark=None,
    )
    plan = ExitPlan(SCOPE, (selector,))
    honest = Reload(observed.data)
    honest_row, = plan.Estimate(overview_connector.PortfolioFromTInvestOverview(honest)).rows
    if reason is None:
        assert honest_row.result == EstimateExitProfit(selector.basis, selector.sale)
    else:
        assert honest_row.reasons == (reason,)

    edited = tuple(
        {**record, **change} if record["source_id"] == f"pool-{uid}" else record for record in honest.data["exit_holdings"]
    )
    forged = Reload({**honest.data, "exit_holdings": edited})
    assert QueryOverview(forged.data, Projection) == QueryOverview(honest.data, Projection)

    with pytest.raises(ValueError, match="exit holdings do not match the recorded observation"):
        overview_connector.PortfolioFromTInvestOverview(forged)

    forbidden = Mock(side_effect=AssertionError("offline replay opened the transport"))
    with pytest.raises(ValueError, match="exit holdings do not match the recorded observation"):
        overview_connector.ReadTInvestOverviewSnapshot(config, forbidden, snapshot=forged, include_exit_holdings=True)

    forbidden.assert_not_called()


@pytest.mark.parametrize("scope", [
    replace(SCOPE, account_id="another"), replace(SCOPE, environment=Environment.LIVE), replace(SCOPE, provider="other"),
])
def test_ForeignScopeFailsBeforeRead(monkeypatch: pytest.MonkeyPatch, scope: AccountRef) -> None:
    """Reject a changed provider, environment or account even for the same instrument ID."""

    captured = Record(monkeypatch, {})
    plan = ExitPlan(scope, (FIRST,))

    with (
        TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader,
        pytest.raises(ValueError, match="scope"),
    ):
        trader.EstimateExits(plan)

    with pytest.raises(ValueError, match="scope"):
        plan.Estimate(SNAPSHOT)

    assert not captured, "Invalid scope triggered a broker call"


def test_MutatedPlanFailsBeforeAccountDiscovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Revalidate retained nested evidence and account fields before acquiring transport."""

    captured = Record(monkeypatch, {})
    selection = replace(FIRST)
    plan = ExitPlan(SCOPE, (selection,))
    object.__setattr__(selection, "lots", 0)

    with (
        TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader,
        pytest.raises(ValueError, match="positive"),
    ):
        trader.EstimateExits(plan)

    account = AccountRef("t-invest", Environment.SANDBOX, SCOPE.account_id)
    plan = ExitPlan(account, (FIRST,))
    object.__setattr__(account, "account_id", "")

    with (
        TInvest(token="fixture-token", sandbox=True) as trader,
        pytest.raises(ValueError, match="account"),
    ):
        trader.EstimateExits(plan)

    class DerivedPlan(ExitPlan):
        pass

    with (
        TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader,
        pytest.raises(ValueError, match="scope"),
    ):
        trader.EstimateExits(DerivedPlan(SCOPE, (FIRST,)))

    assert not captured, "Invalid retained exit plan acquired transport"


@pytest.mark.parametrize("change", ["account", "lots"])
def test_ValidReplacementCannotRetargetPlan(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """Even a well-formed replacement must not retarget previously scoped evidence."""

    acquire = Mock(side_effect=AssertionError("A mutated plan acquired a transport"))
    monkeypatch.setattr("tksbrokerapi.tinvest._PortfolioTransport", acquire)
    account = replace(SCOPE, account_id="other" if change == "account" else SCOPE.account_id)
    plan = ExitPlan(account, (replace(FIRST),))

    if change == "account":
        object.__setattr__(plan.account, "account_id", SCOPE.account_id)

    else:
        object.__setattr__(plan.selections[0], "lots", 4)

    with TInvest(token="fixture-token", sandbox=True) as trader, pytest.raises(ValueError):
        trader.EstimateExits(plan, preview_fees=True)

    acquire.assert_not_called()


def test_TokenOnlyForeignPlanStopsAfterDiscovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discover the token account, but never read its holdings for another account's plan."""

    captured = Record(monkeypatch, {}, directory=AccountList(SCOPE.account_id))
    plan = ExitPlan(replace(SCOPE, account_id="another-account"), (FIRST,))

    with (
        TInvest(token="fixture-token", sandbox=True) as trader,
        pytest.raises(ValueError, match="selected account"),
    ):
        trader.EstimateExits(plan)

    assert len(captured) == 1
    assert (captured[0].url or "").endswith("UsersService/GetAccounts")


@pytest.mark.parametrize(("item", "reason"), [
    (replace(FIRST, basis=None), "missing_basis"),
    (replace(FIRST, basis=None, sale=replace(SALE, at=BASIS.at)), "incompatible_broker_mark"),
    (replace(FIRST, sale=None), "missing_price"),
    (replace(FIRST, basis=replace(BASIS, units=80)), "incompatible_basis"),
    (replace(FIRST, basis=replace(BASIS, at=LATER)), "incompatible_basis"),
    (replace(FIRST, basis=replace(BASIS, kind=InstrumentKind.FUND)), "incompatible_basis"),
    (replace(FIRST, basis=replace(BASIS, instrument_id="B")), "incompatible_basis"),
    (replace(FIRST, sale=replace(SALE, instrument_id="B")), "incompatible_sale"),
    (replace(FIRST, broker_mark=replace(MARK, instrument_id="B")), "incompatible_broker_mark"),
    (replace(FIRST, sale=replace(SALE, units=80)), "incompatible_evidence"),
    (replace(FIRST, sale=replace(SALE, origin=ExitOrigin.POSTED)), "expected_scenario_quote"),
    (replace(FIRST, sale=replace(SALE, origin=ExitOrigin.DEPTH)), "expected_scenario_quote"),
    (replace(FIRST, broker_mark=replace(MARK, at=LATER)), "incompatible_broker_mark"),
    (replace(FIRST, broker_mark=replace(MARK, at=BASIS.at - timedelta(days=1))), "incompatible_broker_mark"),
    (replace(FIRST, broker_mark=replace(MARK, profit_loss=Money(500, "USD"))), "incompatible_broker_mark"),
    (replace(FIRST, sale=replace(SALE, at=NOW - timedelta(hours=1))), "incompatible_broker_mark"),
    (replace(FIRST, instrument=NativeIdentifier("figi", "A")), "missing_position"),
    (replace(FIRST, lots=9), "insufficient_holding"),
    (replace(FIRST, lot_size=9), "incompatible_lot_size"),
    (replace(FIRST, sale=replace(SALE, fee_schedule=SaleFee("ended", Money(0, "RUB"), end=NOW.date()))),
     "fee_outside_window"),
    (replace(FIRST, basis=replace(BASIS, receipts=(
        ExitReceipt(NOW + timedelta(hours=1), "future", Money(1, "RUB"), Money(0, "RUB")),
    ))), "future_receipt"),
])
def test_IsolatedUnavailableRow(item: ExitSelection, reason: str) -> None:
    """Never infer missing inputs, price history, tradability or expected future receipts."""

    unavailable, valid = ExitPlan(SCOPE, (item, SECOND)).Estimate(SNAPSHOT).rows
    assert unavailable.status is ExitStatus.UNAVAILABLE and reason in unavailable.reasons, "Missing row diagnosis"
    assert unavailable.Fields()["estimated_pretax_profit_loss"] is None, "A partial row fabricated P&L"
    assert valid.status is ExitStatus.ESTIMATED and valid.result is not None, "One failure invalidated a valid peer"

    if reason == "incompatible_broker_mark":
        assert unavailable.Fields()["broker_profit_loss"] is None, "A rejected mark was still displayed"

    if reason in {"missing_price", "fee_outside_window"}:
        assert unavailable.broker_mark == MARK, "A failed scenario hid valid broker evidence"


def test_IncompleteAndAmbiguousHoldings() -> None:
    """Avoid guessing a lot size or combining distinct rows with the same identifier."""

    plan = ExitPlan(SCOPE, (FIRST,))
    missing = replace(SNAPSHOT, positions=(replace(HOLDING, lots=None),))
    repeated = replace(SNAPSHOT, positions=(HOLDING, HOLDING))
    assert plan.Estimate(missing).rows[0].reasons == ("missing_lots",), "Missing lots were inferred"
    assert plan.Estimate(repeated).rows[0].reasons == ("ambiguous_position",), "Duplicate holdings were combined"


def test_InvalidSelections() -> None:
    """Reject unsafe selection shapes before constructing a read plan."""

    with pytest.raises(ValueError, match="non-empty"):
        ExitPlan(SCOPE, ())

    with pytest.raises(ValueError, match="conflicting"):
        ExitPlan(SCOPE, (FIRST, replace(FIRST, sale=None)))

    with pytest.raises(ValueError, match="positive"):
        replace(FIRST, lot_size=0)

    with pytest.raises(ValueError, match="positive"):
        replace(FIRST, lots=True)


def test_UnnamespacedEvidenceCannotPriceDistinctNativeIdentifiers() -> None:
    """Do not reuse one raw evidence ID for distinct provider-native identities."""

    alternate = NativeIdentifier("figi", FIRST.instrument.value)
    variants = (
        replace(FIRST, instrument=alternate),
        replace(FIRST, instrument=alternate, sale=None, broker_mark=None),
        replace(FIRST, instrument=alternate, basis=None, broker_mark=None),
        replace(FIRST, instrument=alternate, basis=None, sale=None),
        replace(FIRST, instrument=alternate, basis=None, sale=None, broker_mark=None),
    )

    for item in variants:
        with pytest.raises(ValueError, match="unnamespaced evidence ID"):
            ExitPlan(SCOPE, (FIRST, item))


def test_ProjectRevalidatesRawIdentityCollisions() -> None:
    """Reject a retained plan whose native identity later collides by raw value."""

    second_identity = NativeIdentifier("figi", "B")
    second = replace(
        SECOND,
        instrument=second_identity,
        basis=replace(BASIS, instrument_id="B"),
        sale=replace(SALE, instrument_id="B"),
        broker_mark=None,
    )
    holding = replace(HOLDING, instrument=InstrumentRef("t-invest", second_identity))
    exits = ExitPlan(SCOPE, (FIRST, second)).Estimate(replace(SNAPSHOT, positions=(HOLDING, holding)))
    object.__setattr__(second_identity, "value", "A")

    with pytest.raises(ValueError, match="unnamespaced evidence ID"):
        exits.Project()


def test_StatefulTimezonesFailBeforeFinancialComparisons() -> None:
    """Never let a timezone callback change an observation after its UTC check."""

    class MovingZone(tzinfo):
        def __init__(self) -> None:
            self.calls = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.calls += 1
            return timedelta(0) if self.calls == 1 else timedelta(hours=-12)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    zone = MovingZone()
    snapshot = replace(SNAPSHOT)
    object.__setattr__(snapshot, "observed_at", NOW.replace(tzinfo=zone))

    with pytest.raises(ValueError, match="built-in fixed-offset"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(snapshot)

    assert zone.calls == 0, "The rejected observation invoked caller-controlled timezone code"

    for field in ("basis", "sale", "mark", "receipt"):
        zone = MovingZone()
        at = NOW.replace(tzinfo=zone)
        basis = BASIS
        sale = SALE
        mark = MARK

        if field == "basis":
            basis = replace(basis, at=at)
        elif field == "sale":
            sale = replace(sale, at=at)
        elif field == "mark":
            mark = replace(mark, at=at)
        else:
            basis = replace(basis, receipts=(ExitReceipt(at, "receipt", Money(1, "RUB"), Money(0, "RUB")),))

        with pytest.raises(ValueError, match="built-in fixed-offset"):
            ExitPlan(SCOPE, (replace(FIRST, basis=basis, sale=sale, broker_mark=mark),))

        assert zone.calls == 0, f"The rejected {field} clock invoked caller-controlled timezone code"


def test_FixedOffsetEvidenceIsDetachedInUtc() -> None:
    """Keep observation clocks in UTC and the sale date in its supplied offset."""

    moscow = timezone(timedelta(hours=3))
    receipt = ExitReceipt(
        (NOW - timedelta(hours=12)).astimezone(moscow), "receipt", Money(1, "RUB"), Money(0, "RUB"),
    )
    basis = replace(BASIS, at=BASIS.at.astimezone(moscow), receipts=(receipt,))
    sale = replace(SALE, at=SALE.at.astimezone(moscow))
    mark = replace(MARK, at=MARK.at.astimezone(moscow))
    plan = ExitPlan(SCOPE, (replace(FIRST, basis=basis, sale=sale, broker_mark=mark),))
    item = plan.selections[0]

    assert item.basis is not None and item.basis.at.tzinfo is UTC
    assert item.basis.receipts is not None and item.basis.receipts[0].at.tzinfo is UTC
    assert item.sale is not None and item.sale.at.isoformat() == sale.at.isoformat(), "The sale offset changed"
    assert item.broker_mark is not None and item.broker_mark.at.tzinfo is UTC

    fixed_zero = timezone(timedelta(0), "fixed-zero")
    exits = plan.Estimate(replace(SNAPSHOT, observed_at=NOW.astimezone(fixed_zero)))
    assert exits.snapshot.observed_at.tzinfo is UTC
    assert exits.rows[0].status is ExitStatus.ESTIMATED


@pytest.mark.parametrize(("sale_at", "active"), [
    ("2026-09-16T00:00:00+03:00", True),
    ("2026-09-17T00:00:00+03:00", False),
    ("2026-09-15T23:59:59.999999-03:00", False),
    ("2026-09-16T23:59:59.999999-03:00", True),
])
def test_TariffUsesSaleDateAtMidnight(monkeypatch: pytest.MonkeyPatch, sale_at: str, active: bool) -> None:
    """Match the direct fee calculation when the sale date differs from its UTC date."""

    at = datetime.fromisoformat(sale_at)
    schedule = SaleFee(
        "one day", Money(0, "RUB"), Decimal("0.01"), Decimal("0.01"), date(2026, 9, 16), date(2026, 9, 17),
    )
    sale = replace(SALE, at=at, fee_schedule=schedule)
    item = replace(FIRST, sale=sale)
    plan = ExitPlan(SCOPE, (item, item))
    payload = {**ACCOUNT, "positions": [{
        "instrumentUid": "A", "instrumentType": "share",
        "quantity": {"units": "80", "nano": 0}, "quantityLots": {"units": "8", "nano": 0},
    }]}
    captured = Record(monkeypatch, payload, directory=AccountList(SCOPE.account_id))
    clock = Mock()
    clock.now.return_value = NOW
    monkeypatch.setattr(portfolio, "datetime", clock)

    with TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader:
        exits = trader.EstimateExits(plan, preview_fees=active)

    row, = exits.rows
    assert row.result is not None, "A valid scenario lost its calculation"
    assert row.result == EstimateExitProfit(BASIS, sale, broker_mark=MARK), "Fee evaluation diverged from the direct API"
    assert row.result.sale_fee == (Money(55, "RUB") if active else None), "The tariff validity dates shifted"
    assert row.result.net_proceeds == (Money(5445, "RUB") if active else None), "Wrong net proceeds"
    assert (ExitReason.FEE_OUTSIDE_WINDOW in row.reasons) is (not active), "Tariff reason disagrees with validity"
    assert row.preview is None, "A supplied fee triggered preview"
    assert exits == plan.Estimate(exits.snapshot), "Offline replay changed the fee"
    assert exits.Project().data["rows"][0]["price_at"].tzinfo is UTC, "The projected instant lost UTC"
    assert sale.at is at and row.result.sale.at.isoformat() == sale_at, "The sale's evidence changed"
    assert (captured.pop(0).url or "").endswith("UsersService/GetAccounts"), "Account discovery route changed"
    AssertRequest(captured, "SandboxService/GetSandboxPortfolio", ACCOUNT)


def test_ExitPlanKeysDistinguishCivilDates() -> None:
    """Collapse equivalent same-day clocks while separating dates that can select another tariff."""

    at = datetime.fromisoformat("2026-09-16T00:00:00+03:00")
    local_sale = replace(SALE, at=at)
    local = replace(FIRST, sale=local_sale)
    same_day = replace(FIRST, sale=replace(SALE, at=at.astimezone(timezone(timedelta(hours=4)))))
    previous_day = replace(FIRST, sale=replace(SALE, at=at.astimezone(UTC)))
    local_plan = ExitPlan(SCOPE, (local, same_day))
    previous_plan = ExitPlan(SCOPE, (previous_day,))

    assert local_plan.selections == (local,), "Equivalent same-day evidence failed to deduplicate"
    assert local_plan == ExitPlan(SCOPE, (same_day,)), "Equivalent clock representations split the plan key"
    assert previous_plan not in {local_plan}, "Plans on different tariff dates share a key"

    with pytest.raises(ValueError, match="conflicting scenarios"):
        ExitPlan(SCOPE, (local, previous_day))

    object.__setattr__(local_sale, "at", at.astimezone(UTC))

    with pytest.raises(ValueError, match="changed after construction"):
        local_plan.Estimate(SNAPSHOT)


def test_OverviewClockIsDetachedWithoutCallbacks() -> None:
    """Reject callback clocks at the join and retain a built-in fixed offset only as UTC."""

    class MovingZone(tzinfo):
        def __init__(self) -> None:
            self.calls = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.calls += 1
            return timedelta(hours=6)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    positions = tuple({
        "instrument_id": uid, "source_id": uid, "asset": "share", "quantity": Decimal(80),
        "value": Decimal(8000), "currency": "RUB", "reserved_units": None, "metadata_resolved": True,
    } for uid in ("B", "A"))
    snapshot = {
        "provider": SCOPE.provider, "environment": SCOPE.environment, "account_id": SCOPE.account_id,
        "observed_at": NOW, "base_currency": "RUB", "nav": Decimal(16000),
        "source_ids": ("A", "B"), "positions": positions,
    }
    overview = QueryOverview(snapshot, Projection)
    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(SNAPSHOT)
    zone = MovingZone()
    callback_clock = datetime(2026, 9, 15, 17, tzinfo=zone)
    forged = Projection("overview", {**overview.data, "observed_at": callback_clock})
    zone.calls = 0

    with pytest.raises(ValueError, match="same observation"):
        exits.Project(forged)

    assert zone.calls == 0, "The rejected Overview invoked caller-controlled timezone code"

    moscow = timezone(timedelta(hours=3))
    fixed = Projection("overview", {**overview.data, "observed_at": NOW.astimezone(moscow)})
    enriched = exits.Project(fixed)
    assert enriched.data["observed_at"] == NOW
    assert enriched.data["observed_at"].tzinfo is UTC


def test_ForgedFrozenInputsAreRevalidatedBeforeIdentityIndexing() -> None:
    """Reject mutated nested scope, identity, quantity and selection evidence."""

    foreign = replace(HOLDING, instrument=InstrumentRef("t-invest", IDENTITY))
    object.__setattr__(foreign.instrument, "provider", "other")

    with pytest.raises(ValueError, match="another provider"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(foreign,)))

    malformed_id = NativeIdentifier("instrument_uid", "A")
    object.__setattr__(malformed_id, "namespace", "")
    malformed = replace(HOLDING, instrument=InstrumentRef("t-invest", malformed_id))

    with pytest.raises(ValueError, match="identifier namespace"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(malformed,)))

    invalid_quantity = replace(HOLDING)
    object.__setattr__(invalid_quantity, "quantity", Decimal("NaN"))

    with pytest.raises(ValueError, match="finite Decimal"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(invalid_quantity,)))

    invalid_kind = replace(HOLDING)
    object.__setattr__(invalid_kind, "kind", "share")

    with pytest.raises(TypeError, match="instrument kind"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(invalid_kind,)))

    mutable_positions = replace(SNAPSHOT)
    object.__setattr__(mutable_positions, "positions", [HOLDING])

    with pytest.raises(TypeError, match="normalized and immutable"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(mutable_positions)

    forged_selection = replace(FIRST)
    plan = ExitPlan(SCOPE, (forged_selection,))
    object.__setattr__(forged_selection, "lots", 0)

    with pytest.raises(ValueError, match="positive"):
        plan.Estimate(SNAPSHOT)

    forged_cost = Money(5000, "RUB")
    object.__setattr__(forged_cost, "amount", Decimal("NaN"))
    forged_basis = replace(BASIS, clean_cost=forged_cost)

    with pytest.raises(ValueError, match="finite"):
        ExitPlan(SCOPE, (replace(FIRST, basis=forged_basis),)).Estimate(SNAPSHOT)

    forged_price = Quotation(110, "RUB")
    object.__setattr__(forged_price, "value", Decimal("NaN"))

    with pytest.raises(ValueError, match="finite"):
        ExitPlan(SCOPE, (replace(FIRST, sale=replace(SALE, price=forged_price)),)).Estimate(SNAPSHOT)

    forged_profit = Money(500, "RUB")
    object.__setattr__(forged_profit, "currency", "rub")

    with pytest.raises(ValueError, match="canonical money"):
        ExitPlan(SCOPE, (replace(FIRST, broker_mark=replace(MARK, profit_loss=forged_profit)),)).Estimate(SNAPSHOT)

    integer_cost = Money(5000, "RUB")
    object.__setattr__(integer_cost, "amount", 5000)

    with pytest.raises(ValueError, match="canonical money"):
        ExitPlan(SCOPE, (replace(FIRST, basis=replace(BASIS, clean_cost=integer_cost)),)).Estimate(SNAPSHOT)

    integer_price = Quotation(110, "RUB")
    object.__setattr__(integer_price, "value", 110)

    with pytest.raises(ValueError, match="canonical quotation"):
        ExitPlan(SCOPE, (replace(FIRST, sale=replace(SALE, price=integer_price)),)).Estimate(SNAPSHOT)

    integer_fx = FxRate("RUB", "USD", 2)
    object.__setattr__(integer_fx, "rate", 2)

    with pytest.raises(ValueError, match="canonical FX"):
        ExitPlan(SCOPE, (replace(FIRST, sale=replace(SALE, fx=integer_fx)),)).Estimate(SNAPSHOT)

    malformed_basis = replace(BASIS)
    object.__setattr__(malformed_basis, "instrument_id", 1)

    with pytest.raises(ValueError, match="instrument ID"):
        ExitPlan(SCOPE, (replace(FIRST, basis=malformed_basis),)).Estimate(SNAPSHOT)

    malformed_sale = replace(SALE)
    object.__setattr__(malformed_sale, "origin", "scenario")

    with pytest.raises(TypeError, match="normalized origin"):
        ExitPlan(SCOPE, (replace(FIRST, sale=malformed_sale),)).Estimate(SNAPSHOT)

    malformed_evidence = replace(FIRST)
    malformed_plan = ExitPlan(SCOPE, (malformed_evidence,))
    object.__setattr__(malformed_evidence, "basis", object())

    with pytest.raises(TypeError, match="allocated exit basis"):
        malformed_plan.Estimate(SNAPSHOT)


def test_WhitespaceCannotChangeFinancialIdentityOrReplayDetection() -> None:
    """Reject non-canonical scope, instrument and evidence labels before indexing cash or holdings."""

    for scope in (
        AccountRef(" t-invest ", Environment.SANDBOX, SCOPE.account_id),
        AccountRef("t-invest", Environment.SANDBOX, f" {SCOPE.account_id} "),
    ):
        with pytest.raises(ValueError, match="canonical non-empty string"):
            ExitPlan(scope, (FIRST,))

    for identifier in (
        NativeIdentifier(" instrument_uid ", "A"), NativeIdentifier("instrument_uid", " A "),
    ):
        with pytest.raises(ValueError, match="canonical non-empty string"):
            ExitPlan(SCOPE, (replace(FIRST, instrument=identifier),))

    receipt = ExitReceipt(NOW, "posted", Money(10, "RUB"), Money(0, "RUB"))
    invalid = (
        replace(FIRST, basis=replace(BASIS, instrument_id=" A ")),
        replace(FIRST, basis=replace(BASIS, source=" allocated ")),
        replace(FIRST, sale=replace(SALE, instrument_id=" A ")),
        replace(FIRST, sale=replace(SALE, source=" hypothetical ")),
        replace(FIRST, broker_mark=replace(MARK, source=" observed ")),
        replace(FIRST, basis=replace(BASIS, receipts=(replace(receipt, source=" posted "),))),
        replace(FIRST, sale=replace(SALE, fee_schedule=SaleFee(" flat ", Money(3, "RUB")))),
    )

    for item in invalid:
        with pytest.raises(ValueError, match="canonical non-empty string"):
            ExitPlan(SCOPE, (item,))

    with pytest.raises(ValueError, match="duplicate receipt identity"):
        ExitPlan(SCOPE, (replace(FIRST, basis=replace(BASIS, receipts=(receipt, receipt))),))

    alias = NativeIdentifier("figi", " B ")
    aliased = replace(HOLDING, instrument=InstrumentRef("t-invest", IDENTITY, (alias,)))

    with pytest.raises(ValueError, match="canonical non-empty string"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(aliased,)))

    source = replace(HOLDING, source_id=" source ")

    with pytest.raises(ValueError, match="canonical non-empty string"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(source,)))

    instrument = InstrumentRef("t-invest", IDENTITY)
    provider = replace(HOLDING, instrument=instrument)
    provider_snapshot = replace(SNAPSHOT, positions=(provider,))
    object.__setattr__(instrument, "provider", " t-invest ")

    with pytest.raises(ValueError, match="canonical non-empty string"):
        ExitPlan(SCOPE, (FIRST,)).Estimate(provider_snapshot)


def test_ProjectRevalidatesRetainedSnapshotSelectionAndEvidence() -> None:
    """Never render a stale calculation after a forged mutation of retained frozen evidence."""

    selection = replace(FIRST)
    exits = ExitPlan(SCOPE, (selection,)).Estimate(SNAPSHOT)
    object.__setattr__(selection, "lots", 1)

    with pytest.raises(ValueError, match="changed after estimation"):
        exits.Project()

    position = replace(HOLDING)
    snapshot = replace(SNAPSHOT, positions=(position, SNAPSHOT.positions[1]))
    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(snapshot)
    object.__setattr__(position, "quantity", Decimal(40))

    with pytest.raises(ValueError, match="changed after estimation"):
        exits.Project()

    cost = Money(5000, "RUB")
    basis = replace(BASIS, clean_cost=cost)
    exits = ExitPlan(SCOPE, (replace(FIRST, basis=basis),)).Estimate(SNAPSHOT)
    object.__setattr__(cost, "amount", Decimal(4000))

    with pytest.raises(ValueError, match="changed after estimation"):
        exits.Project()

    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(SNAPSHOT)
    object.__setattr__(exits, "rows", list(exits.rows))

    with pytest.raises(TypeError, match="immutable tuple"):
        exits.Project()


def test_OverviewJoinRejectsPythonEqualityCoercion() -> None:
    """Require canonical identifiers and Decimal quantities before joining exit rows to Overview."""

    class LyingText(str):
        def __eq__(self, other: object) -> bool:
            return other == "A"

        def __hash__(self) -> int:
            return hash("A")

    positions = tuple({
        "instrument_id": uid, "source_id": uid, "asset": "share", "quantity": Decimal(80),
        "value": Decimal(8000), "currency": "RUB", "reserved_units": None, "metadata_resolved": True,
    } for uid in ("B", "A"))
    snapshot = {
        "provider": SCOPE.provider, "environment": SCOPE.environment, "account_id": SCOPE.account_id,
        "observed_at": NOW, "base_currency": "RUB", "nav": Decimal(16000),
        "source_ids": ("A", "B"), "positions": positions,
    }
    overview = QueryOverview(snapshot, Projection)
    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(SNAPSHOT)
    rows = [dict(row) for row in overview.data["positions"]]
    rows[0]["quantity"] = 80

    with pytest.raises(ValueError, match="does not match"):
        exits.Project(Projection("overview", {**overview.data, "positions": rows}))

    rows = [dict(row) for row in overview.data["positions"]]
    target = next(row for row in rows if row["instrument_id"] == "A")
    target["instrument_id"] = LyingText("X")

    with pytest.raises(TypeError, match="primary ID"):
        exits.Project(Projection("overview", {**overview.data, "positions": rows}))


def test_OptionalOverview() -> None:
    """Keep the original report byte-identical and refuse unsafe joins of two observations."""

    positions = tuple({
        "instrument_id": uid, "source_id": uid, "asset": "share", "quantity": Decimal(80),
        "value": Decimal(8000), "currency": "RUB", "reserved_units": None, "metadata_resolved": True,
    } for uid in ("B", "A"))
    snapshot = {
        "provider": SCOPE.provider, "environment": SCOPE.environment, "account_id": SCOPE.account_id,
        "observed_at": NOW, "base_currency": "RUB", "nav": Decimal(16000),
        "source_ids": ("A", "B"), "positions": positions,
    }
    default = QueryOverview(snapshot, Projection)
    before = SerializeProjection(default.name, default.data)
    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(SNAPSHOT)
    enriched = exits.Project(default)
    assert SerializeProjection(default.name, default.data) == before, "The default report changed"
    assert enriched.data == {**default.data, "exit_estimates": exits.Project().data["rows"]}, "Totals changed"
    assert "exit_estimates" not in default.data, "The default report exposed optional estimates"

    for changed in (
        {"observed_at": LATER}, {"account_id": "other"}, {"environment": Environment.LIVE},
        {"positions": (positions[0], {**positions[1], "quantity": Decimal(50)})},
        {"positions": (positions[0], {**positions[1], "currency": "USD"})},
        {"positions": (positions[0], {**positions[1], "instrument_id": "B"})},
    ):
        with pytest.raises(ValueError, match="Overview"):
            exits.Project(QueryOverview({**snapshot, **changed}, Projection))

    with pytest.raises(ValueError, match="Overview"):
        exits.Project(enriched)

    foreign = (positions[0], {**positions[1], "currency": "USD"})

    for partial in (replace(FIRST, basis=None), replace(FIRST, sale=None)):
        incomplete = ExitPlan(SCOPE, (partial,)).Estimate(SNAPSHOT)

        with pytest.raises(ValueError, match="denomination"):
            incomplete.Project(QueryOverview({**snapshot, "positions": foreign}, Projection))


def test_OverviewCashAlongsideSelectedShare() -> None:
    """Accept the Overview cash classification for currency holdings only."""

    cash = PortfolioPosition(
        InstrumentRef("t-invest", NativeIdentifier("figi", "RUB000UTSTOM")),
        InstrumentKind.CURRENCY, Decimal(500), source_id="cash-pool",
    )
    exits = ExitPlan(SCOPE, (FIRST,)).Estimate(replace(SNAPSHOT, positions=(HOLDING, cash)))
    share = {
        "instrument_id": "A", "source_id": "A", "asset": "share", "quantity": Decimal(80),
        "value": Decimal(8000), "currency": "RUB", "reserved_units": None, "metadata_resolved": True,
    }
    balance = {
        "instrument_id": "RUB000UTSTOM", "source_id": "cash-pool", "asset": "cash", "quantity": Decimal(500),
        "value": Decimal(500), "currency": "RUB", "reserved_units": Decimal(20), "metadata_resolved": False,
    }
    snapshot = {
        "provider": SCOPE.provider, "environment": SCOPE.environment, "account_id": SCOPE.account_id,
        "observed_at": NOW, "base_currency": "RUB", "nav": Decimal(8500),
        "source_ids": ("A", "cash-pool"), "positions": (balance, share),
    }
    overview = QueryOverview(snapshot, Projection)
    enriched = exits.Project(overview)
    assert enriched.data["positions"] == overview.data["positions"], "The cash reservation changed"
    assert enriched.data["totals"] == overview.data["totals"], "The estimate changed NAV"
    assert enriched.data["exit_estimates"] == exits.Project().data["rows"], "The selected exit was lost"

    for changed in ((balance, {**share, "asset": "cash"}), ({**balance, "asset": "share"}, share)):
        with pytest.raises(ValueError, match="does not match"):
            exits.Project(QueryOverview({**snapshot, "positions": changed}, Projection))


def test_OverviewSplitCashPoolsKeepTheIndependentExit() -> None:
    """Join distinct pools by source without making their shared listing selectable."""

    usd = NativeIdentifier("figi", "BBG0013HGFT4")
    cash = PortfolioPosition(
        InstrumentRef("t-invest", usd), InstrumentKind.CURRENCY, Decimal(2), source_id="cash-first",
    )
    holdings = (replace(HOLDING, source_id="shares"), cash, replace(cash, quantity=Decimal(3), source_id="cash-second"))
    plan = ExitPlan(SCOPE, (FIRST, ExitSelection(usd, 1, 1, None, None)))
    exits = plan.Estimate(replace(SNAPSHOT, positions=holdings))
    share = {
        "instrument_id": "A", "source_id": "shares", "asset": "share", "quantity": Decimal(80),
        "reserved_units": None, "currency": "RUB", "value": Decimal(8800), "metadata_resolved": True,
    }
    first = {
        "instrument_id": usd.value, "source_id": "cash-first", "asset": "cash", "quantity": Decimal(2),
        "reserved_units": None, "currency": "USD", "value": Decimal(160), "metadata_resolved": False,
    }
    second = {**first, "source_id": "cash-second", "quantity": Decimal(3), "value": Decimal(240)}
    saved = SerializeProjection("overview_snapshot", {
        "provider": SCOPE.provider, "environment": SCOPE.environment.value, "account_id": SCOPE.account_id,
        "observed_at": NOW, "base_currency": "RUB", "nav": Decimal(9200),
        "source_ids": ("shares", "cash-first", "cash-second"), "positions": (second, share, first),
    })
    overview = QueryOverview(DeserializeProjection(saved)["data"], Projection)

    combined = exits.Project(overview)
    assert combined.data["positions"] == overview.data["positions"]
    assert combined.data["exit_estimates"][0]["net_proceeds"] == Decimal(5497)
    assert exits.rows[1].reasons == ("ambiguous_position",)

    for changed in (
        (second, share, {**first, "source_id": "foreign"}),
        (second, share, {**first, "source_id": "cash-second"}),
        (second, share, {**first, "instrument_id": "foreign"}),
        ({**second, "source_id": "cash-first"}, share, {**first, "source_id": "cash-second"}),
    ):
        with pytest.raises(ValueError, match="Overview holding"):
            exits.Project(Projection("overview", {**overview.data, "positions": changed}))

    for ambiguous in (
        replace(holdings[2], source_id=None),
        replace(holdings[2], source_id="cash-first"),
        replace(holdings[2], instrument=InstrumentRef("t-invest", NativeIdentifier("instrument_uid", usd.value))),
    ):
        uncertain = plan.Estimate(replace(SNAPSHOT, positions=(*holdings[:2], ambiguous)))
        with pytest.raises(ValueError, match="ambiguous"):
            uncertain.Project(overview)


def test_BrokerFailureHasNoFallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed provider observation must fail without a second read or a write."""

    captured = Record(
        monkeypatch, {"accountId": "foreign", "positions": []}, directory=AccountList(SCOPE.account_id),
    )

    with (
        TInvest(token="fixture-token", accountId=SCOPE.account_id, sandbox=True) as trader,
        pytest.raises(ValueError, match="account"),
    ):
        trader.EstimateExits(ExitPlan(SCOPE, (FIRST, SECOND)))

    discovery = captured.pop(0)
    assert (discovery.url or "").endswith("UsersService/GetAccounts"), "Account discovery route changed"
    AssertRequest(captured, "SandboxService/GetSandboxPortfolio", ACCOUNT)


def test_HistoricalScenarioKeepsExplicitTime() -> None:
    """A prior assumption remains hypothetical and cannot silently use a later mark."""

    earlier = NOW - timedelta(hours=23)
    item = replace(FIRST, broker_mark=None, sale=replace(SALE, at=earlier))
    fields = ExitPlan(SCOPE, (item,)).Estimate(SNAPSHOT).rows[0].Fields()
    assert fields["price_at"] == earlier and fields["price_origin"] == "scenario", "Price timestamp changed"
    assert fields["broker_profit_loss"] is None, "A later observation entered the scenario"


def test_AmbiguousIdentities() -> None:
    """Reject duplicate sources and collisions involving primary identifiers."""

    first, second = SNAPSHOT.positions
    alias = NativeIdentifier("figi", "B")
    plan = ExitPlan(SCOPE, (FIRST,))
    aliased = replace(first, instrument=InstrumentRef("t-invest", IDENTITY, (alias,)))
    duplicate = (
        replace(aliased, source_id="same"),
        replace(second, source_id="same", instrument=InstrumentRef("t-invest", SECOND.instrument, (alias,))),
    )
    collision = (aliased, replace(second, instrument=InstrumentRef("t-invest", alias)))
    uid_collision = (first, replace(second, instrument=InstrumentRef("t-invest", IDENTITY)))
    uid_alias = (first, replace(second, instrument=InstrumentRef("t-invest", SECOND.instrument, (IDENTITY,))))

    for holdings in (duplicate, collision, uid_collision, uid_alias):
        row = plan.Estimate(replace(SNAPSHOT, positions=holdings)).rows[0]
        assert row.reasons == ("ambiguous_position",), "A second identity could double-count the same holding"


def test_TInvestExitEstimationsKeepDistinctUIDsWithOneFIGIAlias() -> None:
    alias = NativeIdentifier("figi", "shared-figi")
    positions = tuple(
        replace(row, source_id=f"pool-{row.instrument.primary.value}", instrument=replace(row.instrument, aliases=(alias,)))
        for row in reversed(SNAPSHOT.positions)
    )
    estimate = ExitPlan(SCOPE, (FIRST, SECOND)).Estimate(replace(SNAPSHOT, positions=positions))
    first, second = estimate.rows
    assert first.result == EstimateExitProfit(FIRST.basis, FIRST.sale, broker_mark=MARK)
    assert second.result == EstimateExitProfit(SECOND.basis, SECOND.sale)
    assert [row["instrument_id"] for row in estimate.Project().data["rows"]] == ["A", "B"]

    scope = replace(SCOPE, provider="fixture-broker")
    generic_positions = tuple(replace(row, instrument=replace(row.instrument, provider=scope.provider)) for row in positions)
    generic = ExitPlan(scope, (FIRST,)).Estimate(replace(SNAPSHOT, account=scope, positions=generic_positions))
    assert generic.rows[0].reasons == ("ambiguous_position",)


def test_SubMinorExitProjection():
    """Project exact selected units and all three cost components with one rounded profit."""

    basis = replace(FIRST.basis, clean_cost=Money("0.123", "RUB"), charges=OrderCharges(posted_fee=Money("0.234", "RUB")))
    sale = replace(
        SALE, price=Quotation("0.02816", "RUB"), tick=Quotation("0.00001", "RUB"),
        fee_schedule=SaleFee("flat", Money("0.345", "RUB")),
    )
    plan = ExitPlan(SCOPE, (replace(FIRST, basis=basis, sale=sale),))
    report = plan.Estimate(SNAPSHOT).Project()
    row, = DeserializeProjection(SerializeProjection(report.name, report.data))["data"]["rows"]
    assert row["assumed_price"] == Decimal("0.02816") and row["net_proceeds"] == Decimal("1.063")
    assert row["estimated_pretax_profit_loss"] == Decimal("0.706")
    assert str(row["rounded"]["values"]["estimated_pretax_profit_loss"]) == "0.71"
