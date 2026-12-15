# Estimate cash from visible order book depth

Use [EstimateDepth](../tksbrokerapi/depth.py) with one immutable observation
and an explicit UTC cutoff. A sale consumes the highest bids first. A purchase
consumes the lowest asks first. Both return positive clean cash for the
covered size before fees and accrued interest. A book describes visible
liquidity at one instant. Execution, inventory and permission to trade remain
unconfirmed.

## Offline example

The seller requests four lots of ten shares. The book covers only three.
Run this example with `python -B -m doctest docs/order-book-depth.md`.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment, InstrumentKind, InstrumentRef, NativeIdentifier
>>> from tksbrokerapi.domain.records import InstrumentTerms
>>> from tksbrokerapi.domain.money import Money, Quotation
>>> from tksbrokerapi.depth import BookLevel, BookTerms, EstimateDepth, EstimateLimit, OrderBook
>>> account = AccountRef("memory", Environment.SANDBOX, "fixture")
>>> symbol = InstrumentRef("memory", NativeIdentifier("symbol", "DEMO"))
>>> listing = InstrumentTerms(symbol, "DEMO", "MAIN", "EXAMPLE", 10, Quotation("0.01", "RUB"))
>>> terms = BookTerms(listing, InstrumentKind.SHARE, "RUB")
>>> stamp = datetime(2026, 12, 14, 11, 0, tzinfo=UTC)
>>> levels = (
...     BookLevel("bid", Quotation(100, "RUB"), 2),
...     BookLevel("bid", Quotation(99, "RUB"), 1),
...     BookLevel("ask", Quotation(102, "RUB"), 1),
... )
>>> book = OrderBook(account, "example", stamp, levels, terms=terms, depth=2, quoted_at=stamp)
>>> result = EstimateDepth(
...     account=account, terms=terms, side="sell", lots=4, book=book,
...     as_of=stamp + timedelta(seconds=1), max_age=timedelta(seconds=1),
... )
>>> print(result.status, result.covered_lots, result.uncovered_lots, result.covered_units)
insufficient_depth 3 1 30
>>> print(result.gross_cash.amount, result.spread_impact.amount, result.depth_slippage.amount)
2990 30 10
>>> print(result.reference_price.amount, result.spread_width.value, round(result.spread_pct, 10))
101 2 1.9801980198
>>> assumed = EstimateLimit(terms=terms, side="sell", lots=4, limit_price=Money(101, "RUB"))
>>> print(assumed.assumed_lots, assumed.gross_cash.amount)
4 4040

```

The observed proceeds equal $20 × 100 + 10 × 99 = 2990$ RUB. Starting
from the midpoint gives the same answer, $30 × 101 - 30 - 10 = 2990$ RUB.
For a purchase, add both impacts to the midpoint cost. For exit accounting,
pass the exact sell-side `gross_cash` and `covered_units` to the matching
acquisition slice. Deduct fees separately. Subtracting either impact from
the proceeds would count it twice. Weighted price divides gross cash by
covered units and can repeat. The limit scenario assumes a full fill at a
tick-valid cash price per security without using any book.

## Evidence and units

- The [read operation](../tksbrokerapi/connectors/order_book.py) dispatches
  once through a registered market data handler. Passing `snapshot=book`
  checks scope and depth without another call. No live transport is installed.
  See the [recording connector](../tests/test_order_book.py).
- The [T-Invest decoder](../tksbrokerapi/connectors/tinvest/order_book.py)
  requires matched UID or FIGI evidence, consistent aliases, explicit
  `priceCurrency`, depth and both arrays. According to the
  [market data FAQ](https://developer.tbank.ru/invest/services/quotes/faq_marketdata),
  each quantity is in lots. Shares and funds quote cash per unit. Bond
  prices use percent of current outstanding par. Supply positive nominal
  in settlement currency. FX, futures and options require different terms.
- Quote age starts at
  [orderbookTs](https://developer.tbank.ru/invest/services/quotes/marketdata),
  independent of last trade and receipt. Preserve the original timestamp
  and floor the exchange time to microseconds for conservative age checks.
  The age limit is inclusive. A response received after the cutoff cannot
  support a historical estimate.
- Missing, undated, future, stale, empty, one-sided, crossed, nonpositive
  and duplicate-level books have distinct statuses. A locked market is
  valid. Account, environment, listing, currency, lot size and supplied
  revision mismatches raise. The service never infers an account revision.
- Quoted width is best ask less best bid in native quotation units.
  `spread_pct` is 100 times width divided by midpoint, unchanged by
  conversion of both sides from percent of par to clean cash. This measure
  is independent of credit spreads, coupon margins and broker liquidity
  flags. Ratio calculations use at least 60 significant decimal digits.
