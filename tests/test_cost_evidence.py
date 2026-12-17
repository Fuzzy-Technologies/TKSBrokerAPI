"""Verify provider-neutral cost evidence and T-Invest preview normalization offline."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    PortfolioSnapshot,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.cost_evidence import (
    PREVIEW_ORDER_COST,
    READ_COST_EVIDENCE,
    CommissionEvidence,
    CommissionHistory,
    CommissionPage,
    DecodeTInvestOrderPreview,
    Evidence,
    EvidenceScope,
    EvidenceStatus,
    FeeFinality,
    ObservedCommissionRate,
    PortfolioCostEvidence,
    PreviewRequest,
    ReplayCommissionHistory,
    ResolveCommission,
    TariffEvidence,
    TradeSide,
)
from tksbrokerapi.domain.money import Money, Quotation

_ACCOUNT = AccountRef("t-invest", Environment.LIVE, "fixture-account")
_OTHER = AccountRef("memory", Environment.LIVE, "fixture-account")
_TIME = datetime(2026, 12, 15, tzinfo=UTC)
_SCOPE = EvidenceScope(_ACCOUNT, "GetOrderPrice", _TIME, "preview-1")
_REQUEST = PreviewRequest("bond", TradeSide.SELL, 2, Quotation("99.2", "percent"))


def _Wire(amount: str, currency: str = "rub") -> dict[str, object]:
    """Encode a positive decimal as T-Invest integer billionths."""

    value = Decimal(amount)
    units = int(value)
    return {"units": str(units), "nano": int((value - units) * Decimal(1_000_000_000)), "currency": currency}


def _Fee(
    event: str,
    revision: int,
    amount: str | None,
    finality: FeeFinality,
    *,
    replaces: str | None = None,
    account: AccountRef = _ACCOUNT,
) -> CommissionEvidence:
    """Create one normalized synthetic fee observation."""

    return CommissionEvidence(
        account,
        "order",
        event,
        revision,
        None if amount is None else Money(amount, "RUB"),
        finality,
        _TIME + timedelta(seconds=revision),
        replaces,
    )


@pytest.mark.parametrize("side", [TradeSide.BUY, TradeSide.SELL])
def test_PreviewAggregateIsNotDoubleCounted(side: TradeSide) -> None:
    """Keep the aggregate estimate independent of its diagnostic components."""

    request = replace(_REQUEST, side=side)
    preview = DecodeTInvestOrderPreview(
        request,
        {
            "initialOrderAmount": _Wire("1984.4"),
            "totalOrderAmount": _Wire("1991.36"),
            "executedCommission": _Wire("5.96"),
            "serviceCommission": _Wire("1"),
            "dealCommission": _Wire("4.96"),
            "aciValue": _Wire("1"),
            # A converted equivalent is intentionally ignored, not charged again.
            "executedCommissionRub": _Wire("5.96"),
        },
        _SCOPE,
    )

    assert preview.request.side is side
    assert preview.EstimatedCharge == Money("5.96", "RUB")
    assert sum((row.amount.amount for row in preview.components), Decimal(0)) == Decimal("5.96")
    assert preview.total_amount == Money("1991.36", "RUB")
    assert preview.accrued_interest == Money("1", "RUB")


@pytest.mark.parametrize(
    ("payload", "error", "message"),
    [
        ({}, TypeError, "initialOrderAmount"),
        ({"code": 5}, RuntimeError, "preview error"),
        (
            {
                "initialOrderAmount": _Wire("1"),
                "totalOrderAmount": _Wire("1"),
                "executedCommission": {"units": "1", "nano": -1, "currency": "RUB"},
            },
            ValueError,
            "consistent integer billionths",
        ),
        (
            {
                "initialOrderAmount": _Wire("1", "USD"),
                "totalOrderAmount": _Wire("1", "RUB"),
                "executedCommission": _Wire("0", "RUB"),
            },
            ValueError,
            "one settlement currency",
        ),
    ],
)
def test_UnsupportedOrMalformedPreviewFailsClosed(
    payload: dict[str, object], error: type[Exception], message: str
) -> None:
    """Do not manufacture a usable preview from errors or ambiguous wire money."""

    with pytest.raises(error, match=message):
        DecodeTInvestOrderPreview(_REQUEST, payload, _SCOPE)

    with pytest.raises(ValueError, match="T-Invest account"):
        DecodeTInvestOrderPreview(_REQUEST, payload, replace(_SCOPE, account=_OTHER))


def test_MissingFifoAndEvidenceStatesRemainDistinct() -> None:
    """A sandbox-shaped missing FIFO value is not a zero acquisition price."""

    portfolio_scope = replace(_SCOPE, source="GetPortfolio")
    average = Evidence(EvidenceStatus.OBSERVED, portfolio_scope, Money("990", "RUB"), Decimal("0.9"))
    missing_fifo = Evidence[Money](EvidenceStatus.UNAVAILABLE, portfolio_scope, reason="provider omitted FIFO")
    unsupported = Evidence[Money](EvidenceStatus.UNSUPPORTED, portfolio_scope, reason="provider capability absent")
    stale = Evidence[Quotation](EvidenceStatus.STALE, portfolio_scope, reason="outside valuation window")
    row = PortfolioCostEvidence(
        "bond",
        average,
        missing_fifo,
        Evidence(EvidenceStatus.OBSERVED, portfolio_scope, Money("29.70", "RUB")),
        stale,
        Evidence(EvidenceStatus.OBSERVED, portfolio_scope, Quotation("12.5", "percent")),
    )

    assert row.fifo_price.value is None and row.fifo_price.status is EvidenceStatus.UNAVAILABLE
    assert unsupported.status is EvidenceStatus.UNSUPPORTED and unsupported.value is None
    assert row.expected_yield.status is EvidenceStatus.STALE and row.expected_yield.value is None

    with pytest.raises(ValueError, match="cannot expose"):
        Evidence(EvidenceStatus.UNAVAILABLE, portfolio_scope, Money(0, "RUB"))
    with pytest.raises(ValueError, match="requires a value"):
        Evidence[Money](EvidenceStatus.OBSERVED, portfolio_scope)
    with pytest.raises(ValueError, match="coherent scope"):
        replace(row, fifo_price=replace(missing_fifo, scope=replace(portfolio_scope, revision="other")))


def test_OverlappingPaginatedHistoryAndReplacement() -> None:
    """Deduplicate an exact overlap while preserving a later replacement posting."""

    provisional = _Fee("provisional", 1, "0", FeeFinality.PROVISIONAL)
    posted = _Fee("posted", 2, "0.30", FeeFinality.POSTED)
    replacement = _Fee("replacement", 3, "0.31", FeeFinality.POSTED, replaces="posted")
    history = ReplayCommissionHistory(
        _ACCOUNT,
        (
            CommissionPage(None, "page-2", True, (provisional, posted)),
            CommissionPage("page-2", None, False, (posted, replacement)),
        ),
    )

    assert history.rows == (provisional, posted, replacement)
    assert history.duplicate_events == ("posted",)
    assert history.Latest("order") == replacement
    for invalid in ("", " order ", 1, None):
        with pytest.raises(ValueError, match="canonical order key"):
            history.Latest(invalid)  # type: ignore[arg-type]


def test_ReplacementOrderDoesNotDependOnProviderRows() -> None:
    """Validate the complete graph after collecting an unordered provider page."""

    posted = _Fee("posted", 2, "0.30", FeeFinality.POSTED)
    replacement = _Fee("replacement", 3, "0.31", FeeFinality.POSTED, replaces="posted")
    history = ReplayCommissionHistory(
        _ACCOUNT, (CommissionPage(None, None, False, (replacement, posted)),)
    )

    assert history.Latest("order") == replacement


def test_ReplacementCycleFailsClosed() -> None:
    """A complete page cannot make two observations replace each other."""

    first = _Fee("first", 1, "0.30", FeeFinality.POSTED, replaces="second")
    second = _Fee("second", 2, "0.31", FeeFinality.POSTED, replaces="first")

    with pytest.raises(ValueError, match="cycle"):
        ReplayCommissionHistory(_ACCOUNT, (CommissionPage(None, None, False, (first, second)),))


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            (
                _Fee("first", 1, "0.30", FeeFinality.POSTED, replaces="second"),
                _Fee("second", 2, "0.31", FeeFinality.POSTED, replaces="first"),
            ),
            "cycle",
        ),
        (
            (
                _Fee("first", 1, "0.30", FeeFinality.POSTED),
                _Fee("second", 1, "0.31", FeeFinality.POSTED),
            ),
            "one order revision",
        ),
    ],
)
def test_DirectHistoryRejectsMalformedGraph(
    rows: tuple[CommissionEvidence, ...], message: str
) -> None:
    """Do not let direct construction bypass replay graph invariants."""

    with pytest.raises(ValueError, match=message):
        CommissionHistory(_ACCOUNT, rows, ())


@pytest.mark.parametrize(
    ("pages", "message"),
    [
        ((), "completed first page"),
        ((CommissionPage(None, "next", True, ()),), "ended before completion"),
        (
            (CommissionPage(None, "next", True, ()), CommissionPage("wrong", None, False, ())),
            "cursor chain",
        ),
        (
            (CommissionPage(None, None, False, (_Fee("event", 1, "1", FeeFinality.POSTED, account=_OTHER),)),),
            "another account",
        ),
        (
            (
                CommissionPage(None, "next", True, (_Fee("event", 1, "1", FeeFinality.POSTED),)),
                CommissionPage("next", None, False, (_Fee("event", 1, "2", FeeFinality.POSTED),)),
            ),
            "changed an existing event",
        ),
        (
            (
                CommissionPage(
                    None,
                    None,
                    False,
                    (_Fee("a", 1, "1", FeeFinality.POSTED), _Fee("b", 1, "1", FeeFinality.POSTED)),
                ),
            ),
            "one order revision",
        ),
    ],
)
def test_IncompleteOrContradictoryHistoryFailsClosed(
    pages: tuple[CommissionPage, ...], message: str
) -> None:
    """Do not select the final page or silently replace contradictory history."""

    with pytest.raises(ValueError, match=message):
        ReplayCommissionHistory(_ACCOUNT, pages)


def test_CommissionCurrencyCannotChangeWithinAnOrder() -> None:
    """Reject a converted equivalent or later estimate as another denomination."""

    rub = _Fee("rub", 1, "1", FeeFinality.PROVISIONAL)
    usd = replace(_Fee("usd", 2, "2", FeeFinality.POSTED, replaces="rub"), amount=Money("2", "USD"))

    with pytest.raises(ValueError, match="changes currency"):
        ReplayCommissionHistory(_ACCOUNT, (CommissionPage(None, None, False, (rub, usd)),))

    history = ReplayCommissionHistory(_ACCOUNT, (CommissionPage(None, None, False, (rub,)),))
    with pytest.raises(ValueError, match="estimate changes"):
        ResolveCommission(history, "order", estimate=Money("2", "USD"))
    with pytest.raises(ValueError, match="scenario changes"):
        ResolveCommission(
            history, "order", scenario_rate=Decimal("0.001"), notional=Money("100", "USD")
        )


def test_HistoryCursorsAreCanonical() -> None:
    """Whitespace cannot create a second cursor identity or bypass chain checks."""

    with pytest.raises(ValueError, match="request cursor"):
        CommissionPage(" next ", None, False, ())


def test_FeeFinalityOverridesTariffAndScenario() -> None:
    """A current tariff or scenario cannot replace an explicit historical charge."""

    posted = _Fee("posted", 2, "3", FeeFinality.POSTED)
    newer_provisional = _Fee("newer-provisional", 3, "4", FeeFinality.PROVISIONAL)
    history = ReplayCommissionHistory(
        _ACCOUNT, (CommissionPage(None, None, False, (posted, newer_provisional)),)
    )
    tariff = TariffEvidence("premium", replace(_SCOPE, source="GetInfo"))

    assert tariff.name == "premium"
    assert ResolveCommission(
        history,
        "order",
        estimate=Money("4", "RUB"),
        scenario_rate=Decimal("0.00025"),
        notional=Money("1000", "RUB"),
    ) is posted

    empty = ReplayCommissionHistory(_ACCOUNT, (CommissionPage(None, None, False, ()),))
    assert ResolveCommission(empty, "order", estimate=Money("4", "RUB")) == Money("4", "RUB")
    assert ResolveCommission(
        empty, "order", scenario_rate=Decimal("0.00025"), notional=Money("1000", "RUB")
    ) == Money("0.25000", "RUB")

    with pytest.raises(ValueError, match="order key"):
        ResolveCommission(history, " order ", estimate=Money("4", "RUB"))


def test_HistoricalControlRatesAreObservations() -> None:
    """Reproduce anonymized 2022 and 2026 fee cohorts without declaring a tariff."""

    dated_exemption = (Money(0, "RUB"), Money("1000", "RUB"))
    cohort = (
        *((Money("0.25", "RUB"), Money("1000", "RUB")) for _ in range(10)),
        *((Money("0.40", "RUB"), Money("1000", "RUB")) for _ in range(8)),
        *((Money("3.00", "RUB"), Money("1000", "RUB")) for _ in range(2)),
    )
    rates = tuple(ObservedCommissionRate(*row) for row in cohort)

    assert rates.count(Decimal("0.00025")) == 10
    assert rates.count(Decimal("0.0004")) == 8
    assert rates.count(Decimal("0.003")) == 2
    assert Decimal("0.003") / Decimal("0.00025") == 12
    assert ObservedCommissionRate(*dated_exemption) == 0


def test_UnsupportedCostCapabilityMakesZeroRequests() -> None:
    """Reject absent cost evidence through local discovery before connector I/O."""

    snapshot = PortfolioSnapshot(_OTHER, _TIME, ())
    read = Mock(return_value=snapshot)
    config = SessionConfig(_OTHER, "memory://portfolio")

    with ConnectorSession(config, (READ_PORTFOLIO.Bind(read),)) as connector:
        assert not connector.Supports(READ_COST_EVIDENCE)
        assert not connector.Supports(PREVIEW_ORDER_COST)

        with pytest.raises(UnsupportedOperation) as missing:
            connector.Invoke(READ_COST_EVIDENCE, None)

        with pytest.raises(UnsupportedOperation) as preview:
            connector.Invoke(PREVIEW_ORDER_COST, _REQUEST)

        assert missing.value.operation == "read_cost_evidence"
        assert preview.value.operation == "preview_order_cost"
        assert missing.value.capability.value == preview.value.capability.value == "costs"
        read.assert_not_called()
        assert connector.Invoke(READ_PORTFOLIO, None) == snapshot, "The registered reader must remain usable"
        read.assert_called_once_with(None)


@pytest.mark.parametrize(
    ("event", "amount", "finality", "expected"),
    [
        ("missing", None, FeeFinality.PROVISIONAL, None),
        ("zero", "0", FeeFinality.PROVISIONAL, Money(0, "RUB")),
        ("confirmed-zero", "0", FeeFinality.POSTED, Money(0, "RUB")),
        ("changed", "0.31", FeeFinality.POSTED, Money("0.31", "RUB")),
    ],
)
def test_MissingProvisionalAndConfirmedZeroRemainDistinct(
    event: str, amount: str | None, finality: FeeFinality, expected: Money | None,
) -> None:
    """Keep missing and provisional observations distinct and let only posted fees override estimates."""

    observation = _Fee(event, 0, amount, finality)
    history = ReplayCommissionHistory(_ACCOUNT, (CommissionPage(None, None, False, (observation,)),))
    resolved = ResolveCommission(history, "order")
    assert isinstance(resolved, CommissionEvidence), "Replay lost the fee observation"
    assert resolved.event_key == event and resolved.finality is finality, "Fee identity or finality changed"
    assert resolved.amount == expected, "Replay changed the observed fee amount"
    estimate = Money("4", "RUB")
    preferred = ResolveCommission(history, "order", estimate=estimate)
    assert preferred == (observation if finality is FeeFinality.POSTED else estimate), "Wrong fee precedence"


@pytest.mark.parametrize(
    "operation",
    [
        lambda: CommissionEvidence(_ACCOUNT, "order", "posted", 1, None, FeeFinality.POSTED, _TIME),
        lambda: PreviewRequest("bond", TradeSide.BUY, 0, Quotation(1, "RUB")),
        lambda: EvidenceScope(_ACCOUNT, "source", _TIME.replace(tzinfo=None)),
        lambda: Evidence(EvidenceStatus.OBSERVED, _SCOPE, Money(1, "RUB"), Decimal("1.1")),
    ],
)
def test_InvalidCostEvidenceIsRejected(operation: Callable[[], object]) -> None:
    """Fail before an invalid state can reach exit analytics."""

    with pytest.raises((TypeError, ValueError)):
        operation()
