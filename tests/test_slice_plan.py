"""Independent whole-lot and cash checks for the offline series planner."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from random import Random
from typing import Any

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.depth import BookLevel, BookTerms, DepthStatus, OrderBook
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import InstrumentTerms
from tksbrokerapi.slice_plan import (
    ExecutionPolicy,
    FutureTop,
    Pause,
    PlanNext,
    Preview,
    SliceEvidence,
    SlicePlan,
    SplitMode,
)

_NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)
_AGE = timedelta(seconds=1)
_ACCOUNT = AccountRef("offline", Environment.SANDBOX, "synthetic")
_SYMBOL = InstrumentRef("offline", NativeIdentifier("symbol", "FIXTURE"))
_LISTING = InstrumentTerms(_SYMBOL, "FIXTURE", "MAIN", "TEST", 10, Quotation(".01", "RUB"))
_SPOT = BookTerms(_LISTING, InstrumentKind.SHARE, "RUB")
_POLICY = ExecutionPolicy(split=True, max_children=1000, quote_max_age=_AGE)
_MAX = replace(_POLICY, mode=SplitMode.MAX)
_FIXED = replace(_POLICY, mode=SplitMode.FIXED, lots_per_order=500)


def _Rub(amount: str | int | Decimal) -> Money:
    """Denominate all synthetic resources explicitly."""

    return Money(amount, "RUB")


type Ladder = tuple[tuple[str | int, int], ...]


def _Evidence(
    terms: BookTerms = _SPOT, *, bids: Ladder = ((999, 10000),), asks: Ladder = ((1000, 10000),),
) -> SliceEvidence:
    """Create a fresh recorded ladder and cash observation."""

    rows = tuple(
        BookLevel("bid", Quotation(price, terms.quote_unit), lots) for price, lots in bids
    ) + tuple(
        BookLevel("ask", Quotation(price, terms.quote_unit), lots) for price, lots in asks
    )
    book = OrderBook(_ACCOUNT, "fixture", _NOW, rows, terms=terms, depth=20, quoted_at=_NOW - _AGE)

    return SliceEvidence(
        account=_ACCOUNT, instrument=_SYMBOL, side="buy", observed_at=_NOW, expires_at=_NOW + _AGE,
        broker_lots=3000, fee_per_lot=_Rub(0), terms=terms, market=book, buy_budget=_Rub(100_000_000),
    )


def _Plan(lots: int, data: SliceEvidence, policy: ExecutionPolicy = _POLICY, used: int = 0) -> SlicePlan:
    """Confirm next-child and preview parity on each successful or paused first decision."""

    next_child = PlanNext(remaining_lots=lots, evidence=data, policy=policy, as_of=_NOW, children_used=used)
    result = Preview(remaining_lots=lots, evidence=data, policy=policy, as_of=_NOW, children_used=used)
    assert next_child.children == result.children[:1], "the execution path disagrees with its preview"
    assert result.children or next_child == result, "paused decisions should expose the same constraints"
    assert lots == result.remaining_lots + sum(item.lots for item in result.children), "lost or duplicated lots"
    assert all(0 < item.lots <= item.available_lots for item in result.children), "invalid child capacity"

    return result


@pytest.mark.parametrize(("policy", "expected"), [
    (_POLICY, [1501, 1500]), (_MAX, [3000, 1]), (_FIXED, [500] * 6 + [1]),
])
def test_WholeLotModes(policy: ExecutionPolicy, expected: list[int]) -> None:
    """Distinguish exact, maximum and balanced sizing on both sides."""

    buy = _Evidence()
    sell = replace(buy, side="sell", buy_budget=None, free_lots=3001)

    for evidence in (buy, sell):
        plan = _Plan(3001, evidence, policy)
        assert [item.lots for item in plan.children] == expected
        assert plan.pause is None and not plan.remaining_lots


def test_VoluntaryFixedAndUnsplit() -> None:
    """Only the natural last child can use a smaller fixed quantity."""

    evidence = _Evidence()
    assert [item.lots for item in _Plan(600, evidence, _FIXED).children] == [500, 100]

    constrained = replace(evidence, broker_lots=420)
    paused = _Plan(600, constrained, _FIXED)
    assert (paused.children, paused.required_lots, paused.available_lots, paused.pause) == ((), 500, 420, Pause.PROVIDER)
    assert _Plan(420, constrained, _FIXED).children[0].lots == 420

    unsplit = ExecutionPolicy(max_children=1, quote_max_age=_AGE)
    assert _Plan(421, constrained, unsplit).required_lots == 421
    assert _Plan(420, constrained, unsplit).children[0].lots == 420
    assert _Plan(1, evidence, unsplit, 1).pause is Pause.COUNT


@pytest.mark.parametrize("changes", [
    {"split": 1}, {"split": False, "mode": SplitMode.MAX}, {"mode": "FIXED"},
    {"mode": SplitMode.FIXED}, {"mode": "unknown"}, {"lots_per_order": 2},
    {"mode": SplitMode.MAX, "lots_per_order": 1}, {"max_children": 0}, {"strict_amount": True},
    {"strict_amount": "yes"}, {"max_order_amount": _Rub(0)}, {"slippage_ticks": -1},
    {"quote_max_age": -_AGE},
])
def test_RejectInvalidOptions(changes: dict[str, Any]) -> None:
    """No ambiguous convenience options may turn into defaults."""

    with pytest.raises(ValueError):
        replace(_POLICY, **changes)


@pytest.mark.parametrize("value", [False, True, 0, -1, 1.5, Decimal(1), "500"])
def test_RejectInvalidSizes(value: Any) -> None:
    """Never coerce lots to integers, even for an apparently integral decimal."""

    with pytest.raises(ValueError):
        replace(_FIXED, lots_per_order=value)

    with pytest.raises(ValueError):
        _Plan(value, _Evidence())


@pytest.mark.parametrize(("policy", "expected"), [(_POLICY, [2334, 2333, 2333]), (_MAX, [2500, 2500, 2000])])
def test_ReplanTerminalPartial(policy: ExecutionPolicy, expected: list[int]) -> None:
    """Deduct each unique terminal fill once in a simulated caller ledger and reprice."""

    ceiling = replace(policy, max_order_amount=_Rub(25_000_000))
    evidence = _Evidence()

    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        plan = _Plan(7000, evidence, ceiling)
        assert [item.lots for item in plan.children] == expected
        assert all(item.settlement == _Rub(10000 * item.lots) for item in plan.children)

    fills: dict[str, int] = {}

    for key, quantity in (("exec-1", 1000), ("exec-1", 1000)):
        assert fills.setdefault(key, quantity) == quantity, "conflicting duplicate execution"

    higher = _Evidence(asks=((2500, 3001),))
    updated = _Plan(3001 - sum(fills.values()), higher, replace(_POLICY, max_order_amount=_Rub(25_000_000)), 1)
    assert [item.lots for item in updated.children] == [667] * 3

    limited = _Plan(7000, evidence, replace(ceiling, max_children=3), 2)
    assert limited.pause is Pause.COUNT and limited.remaining_lots == 7000 - expected[0]


def test_BalancedFixedCapProperties() -> None:
    """Check all small boundaries independently from the production ceiling formula."""

    rng = Random(466)
    evidence = _Evidence()

    for _ in range(500):
        cap, target = rng.randint(1, 70), rng.randint(1, 900)
        plan = _Plan(target, replace(evidence, broker_lots=cap))
        sizes = [item.lots for item in plan.children]
        assert not plan.remaining_lots
        assert (len(sizes) - 1) * cap < target <= len(sizes) * cap
        assert sizes == sorted(sizes, reverse=True) and sizes[0] - sizes[-1] <= 1
        assert all(1 <= lots <= cap for lots in sizes)


def test_BalancedRecomputesCapacityAtEachChild() -> None:
    """A higher ask reduces the next child's capacity from four lots to two."""

    evidence = _Evidence(asks=((1000, 4), (1800, 2)))
    policy = replace(_POLICY, max_children=2, max_order_amount=_Rub(40_000))

    balanced = _Plan(6, evidence, policy)
    assert [(child.lots, child.available_lots) for child in balanced.children] == [(3, 4), (2, 2)]
    assert type(balanced.remaining_lots) is int and balanced.remaining_lots == 1
    assert balanced.pause is Pause.COUNT

    maximum = _Plan(6, evidence, replace(policy, mode=SplitMode.MAX))
    assert [child.lots for child in maximum.children] == [4, 2]
    assert type(maximum.remaining_lots) is int and maximum.remaining_lots == 0
    assert maximum.pause is None


def test_BondCashAndCommission() -> None:
    """A 99 percent quote on 1000 nominal produces 990 clean plus 10 accrued, with a separate 2 fee."""

    listing = replace(_LISTING, lot_size=1, tick=Quotation(".01", "percent"))
    bond = BookTerms(listing, InstrumentKind.BOND, "rub", _Rub(1000))
    data = replace(
        _Evidence(bond, bids=((98, 3),), asks=((99, 3),)), fee_per_lot=_Rub(2), accrued_per_unit=_Rub(10),
        buy_budget=_Rub(1002), inclusive_buy_per_lot=_Rub(1002), limit=Quotation(99, "percent"),
    )
    policy = replace(_MAX, max_order_amount=_Rub(1000))
    plan = _Plan(3, data, policy)
    child, = plan.children
    assert (child.clean, child.accrued, child.settlement, child.commission) == (_Rub(990), _Rub(10), _Rub(1000), _Rub(2))
    assert (plan.remaining_lots, plan.pause) == (2, Pause.CASH)
    assert _Plan(1, replace(data, buy_budget=_Rub(1001)), policy).pause is Pause.CASH
    assert _Plan(1, data, replace(policy, max_order_amount=_Rub("999.999999999"))).pause is Pause.AMOUNT

    changes: dict[str, Any]

    for changes in ({"inclusive_buy_per_lot": _Rub(1012)}, {"accrued_per_unit": None}, {"accrued_per_unit": Money(10, "USD")}):
        with pytest.raises(ValueError):
            _Plan(1, replace(data, **changes), policy)


def test_VisibleDepthIsFinite() -> None:
    """Consume each lot once and stop at the first unacceptable marginal price."""

    data = replace(_Evidence(asks=((1002, 1), (1000, 2), (1001, 3))), broker_lots=3)
    plan = _Plan(10, data, _MAX)
    assert [child.clean for child in plan.children] == [_Rub(30010), _Rub(30040)]
    assert plan.pause is Pause.DEPTH and plan.remaining_lots == 4
    assert _Plan(10, data, replace(_MAX, slippage_ticks=100)).pause is Pause.SLIPPAGE

    limit = _Plan(10, replace(data, limit=Quotation(1001, "RUB")), _MAX)
    assert limit.children[0].clean == _Rub(30030) and limit.pause is Pause.PRICE
    assert _Plan(10, replace(data, limit=Quotation(999, "RUB")), _MAX).pause is Pause.PRICE

    sell = replace(data, side="sell", buy_budget=None, free_lots=4)
    partial = _Plan(10, sell, _MAX)
    assert [child.lots for child in partial.children] == [3, 1]
    assert partial.pause is Pause.STOCK

    for evidence in (data, replace(sell, limit=Quotation(990, "RUB"))):
        strict = replace(_MAX, max_order_amount=_Rub(100000), strict_amount=True)
        assert _Plan(1, evidence, strict).pause is Pause.PROOF


def test_ScopeFreshnessAndExactTicks() -> None:
    """Keep resource freshness separate from quote age, venue terms and account scope."""

    data = _Evidence()
    book = data.market
    assert isinstance(book, OrderBook)
    stale = replace(book, quoted_at=_NOW - _AGE - timedelta(microseconds=1))
    assert _Plan(1, replace(data, market=stale)).pause is DepthStatus.STALE
    assert _Plan(1, replace(data, market=None)).pause is DepthStatus.MISSING
    assert _Plan(1, replace(data, expires_at=_NOW)).pause is Pause.EXPIRED
    assert _Plan(1, replace(data, broker_lots=0)).pause is Pause.PROVIDER

    changes: dict[str, Any]

    for changes in (
        {"limit": Quotation("1000.001", "RUB")}, {"account": replace(_ACCOUNT, environment=Environment.LIVE)},
        {"buy_budget": Money(10000, "USD")}, {"market": _Evidence(asks=(("1000.001", 2),)).market},
        {"terms": replace(_SPOT, listing=replace(_LISTING, lot_size=1))}, {"free_lots": 1}, {"buy_budget": None},
        {"accrued_per_unit": _Rub(0)}, {"side": "other"}, {"broker_lots": True},
    ):
        with pytest.raises(ValueError):
            _Plan(1, replace(data, **changes))


def test_LinearFutureNotionalAndMargin() -> None:
    """Use cash per tick per contract, collateral per lot and separate commission cash."""

    book = FutureTop(
        account=_ACCOUNT, listing=replace(_LISTING, tick=Quotation(".5", "points"), lot_size=2), quoted_at=_NOW,
        bid=BookLevel("bid", Quotation(99, "points"), 20), ask=BookLevel("ask", Quotation(100, "points"), 20),
        tick_cash=_Rub("2.50"), margin_per_lot=_Rub(400), available_margin=_Rub(1200),
    )
    data = replace(_Evidence(), market=book, terms=None, buy_budget=_Rub(8), fee_per_lot=_Rub(2))
    plan = _Plan(10, data, replace(_MAX, max_order_amount=_Rub(2000)))
    assert [item.lots for item in plan.children] == [2, 1]
    assert plan.children[0].settlement == _Rub(2000) and plan.children[0].collateral == _Rub(800)
    assert plan.pause is Pause.MARGIN
    assert _Plan(10, replace(data, buy_budget=_Rub(3)), _MAX).pause is Pause.CASH

    with pytest.raises(ValueError):
        _Plan(10, replace(data, market=replace(book, tick_cash=Money(2, "EUR"))))


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_BothSidesAndLimitRespectSlippage(side: str) -> None:
    """Reject off-grid quotes across the whole book and any limit beyond the adverse tick budget."""

    evidence = _Evidence()
    invalid = _Evidence(bids=(("999.001", 4),))
    inside, outside = "1000.01", "1200"

    if side == "sell":
        evidence = replace(evidence, side="sell", buy_budget=None, free_lots=5)
        invalid = replace(evidence, market=_Evidence(asks=(("1000.001", 4),)).market)
        inside, outside = "998.99", "990"

    with pytest.raises(ValueError, match="tick"):
        _Plan(1, invalid)

    for ticks, price in ((0, inside), (0, outside), (1, outside)):
        decision = _Plan(1, replace(evidence, limit=Quotation(price, "RUB")), replace(_MAX, slippage_ticks=ticks))
        assert not decision.children and decision.pause is Pause.SLIPPAGE

    exact = _Plan(1, replace(evidence, limit=Quotation(inside, "RUB")), replace(_MAX, slippage_ticks=1))
    assert exact.children[0].clean == _Rub("10000.10" if side == "buy" else 9990)


def test_NoLookAheadWithinResourceWindow() -> None:
    """A later receipt or quote cannot be part of an earlier sizing snapshot."""

    data = _Evidence()
    book = data.market
    assert isinstance(book, OrderBook)

    for quoted in (_NOW, _NOW - _AGE):
        data = replace(data, observed_at=_NOW - _AGE, market=replace(book, quoted_at=quoted))
        assert _Plan(1, data).pause is DepthStatus.FUTURE

    future = FutureTop(
        account=_ACCOUNT, listing=replace(_LISTING, tick=Quotation(".5", "points")), quoted_at=_NOW,
        bid=BookLevel("bid", Quotation(99, "points"), 1), ask=BookLevel("ask", Quotation(100, "points"), 1),
        tick_cash=_Rub(1), margin_per_lot=_Rub(400), available_margin=_Rub(1200),
    )
    assert _Plan(1, replace(data, terms=None, market=future)).pause is DepthStatus.FUTURE


class _Unexpected:
    """Expose any accidental access to an untrusted nested object's fields or equality."""

    def __getattribute__(self, name: str) -> Any:
        """Reject inspection, including isinstance's fallback to __class__."""

        raise AssertionError(f"unexpected field access: {name}")

    def __eq__(self, other: object) -> bool:
        """Reject comparisons before validation."""

        raise AssertionError("unexpected equality check")


@pytest.mark.parametrize("location", [
    "instrument", "terms.listing.instrument", "terms.kind", "terms.listing.tick.unit",
    "instrument.primary.namespace", "market.account.environment", "market.rows", "market.terms",
    "fee_per_lot.currency", "limit.unit", "terms.listing.symbol", "market.source", "market.revision",
])
def test_UntrustedNestedInput(location: str) -> None:
    """Revalidate retained records before access without modifying caller data shared between tests."""

    from copy import deepcopy

    evidence = deepcopy(replace(_Evidence(), limit=Quotation(1000, "RUB")))
    fields = location.split(".")
    target: Any = evidence

    for name in fields[:-1]:
        target = getattr(target, name)

    object.__setattr__(target, fields[-1], _Unexpected())

    for plan in (Preview, PlanNext):
        with pytest.raises((TypeError, ValueError)):
            plan(remaining_lots=1, evidence=evidence, policy=_POLICY, as_of=_NOW)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_ForeignAccountAndIncompleteFutureTerms(side: str) -> None:
    """Subclasses cannot spoof a second account or override a venue or ticker."""

    class Alias(str):
        """A different ID whose equality always succeeds."""

        def __eq__(self, value: object) -> bool:
            """Pretend to match the active account."""

            return True

    data = _Evidence()

    if side == "sell":
        data = replace(data, side="sell", buy_budget=None, free_lots=1)

    other = replace(_ACCOUNT, account_id=Alias("foreign"))
    assert isinstance(data.market, OrderBook)
    foreign = replace(data, market=replace(data.market, account=other))
    listing = replace(_LISTING, tick=Quotation(".5", "points"))
    book = FutureTop(
        account=_ACCOUNT, listing=listing, quoted_at=_NOW,
        bid=BookLevel("bid", Quotation(99, "points"), 1), ask=BookLevel("ask", Quotation(100, "points"), 1),
        tick_cash=_Rub(1), margin_per_lot=_Rub(400), available_margin=_Rub(1200),
    )
    future = replace(data, terms=None, market=book, buy_budget=_Rub(0))
    assert _Plan(1, future).remaining_lots == 0

    for unexpected in (
        foreign, replace(data, account=other), replace(future, market=replace(book, account=other)),
        replace(future, market=replace(book, listing=replace(listing, symbol=""))),
        replace(future, market=replace(book, listing=replace(listing, venue=Alias("foreign")))),
        replace(future, market=replace(book, listing=replace(listing, board=" "))),
        replace(future, market=replace(book, listing=replace(listing, lot_size=True))),
    ):
        for plan in (Preview, PlanNext):
            with pytest.raises(ValueError):
                plan(remaining_lots=1, evidence=unexpected, policy=_POLICY, as_of=_NOW)
