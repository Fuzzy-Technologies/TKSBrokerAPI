# Reconcile a futures position

[`EstimateFuturesSettlement`](../tksbrokerapi/futures_settlement.py) measures
one opening cohort in a linear, point-quoted futures contract. The caller
supplies the account-scoped evidence and selects the contracts. The function
does no I/O. It shares the spot estimator's `ExitStatus`, `Performance`,
currency types and pre-tax conventions. The spot route still rejects futures.
Options and other instruments return `UNSUPPORTED` here.

## Run a two-contract example

Run `python -m doctest docs/futures-settlement.md` in the checkout.
The first settlement credits 80 RUB. A further 40 RUB remains before fees.
The provider confirmed the entry fee was zero, superseding an estimate of 3.

```pycon
>>> from dataclasses import replace
>>> from datetime import UTC, datetime, timedelta
>>> from tksbrokerapi.connectors.contract import InstrumentKind
>>> from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
>>> from tksbrokerapi.futures_settlement import (
...     EstimateFuturesSettlement, FuturesBasis, FuturesFee, FuturesPeriod,
...     FuturesPosition, FuturesSide, MarginPosting,
... )
>>> start = datetime(2026, 12, 9, 15, tzinfo=UTC)
>>> clearing, end, expiry = (start + timedelta(days=n) for n in (1, 2, 3))
>>> fee = FuturesFee("F", start, "entry", OrderCharges(Money(3, "RUB"), Money(0, "RUB")))
>>> basis = FuturesBasis("F", start, "allocated capital", Money(400, "RUB"))
>>> position = FuturesPosition(
...     instrument_id="F", kind=InstrumentKind.FUTURE, source="fill",
...     opened_at=start, as_of=end, expiry=expiry, side=FuturesSide.LONG,
...     contracts=2, entry=Quotation(100, "points"), currency="RUB",
...     history_complete=True, fees=(fee,),
... )
>>> first = FuturesPeriod(
...     instrument_id="F", source="clearing", start=start, end=clearing,
...     price=Quotation(102, "points"), tick=Quotation("0.5", "points"),
...     tick_value=Money(10, "RUB"), posted=(MarginPosting("F", clearing, "vm1", Money(80, "RUB")),),
... )
>>> last = replace(first, start=clearing, end=end, source="mark", price=Quotation(103, "points"), posted=())
>>> result = EstimateFuturesSettlement(position, (first, last), return_basis=basis)
>>> print(result.status, result.gross_price_change.amount, result.posted_variation_margin.amount)
estimated 120 80
>>> print(result.net_change.amount, result.exit_performance.return_percent, result.total_holding.return_percent)
40 10 30
>>> partial = EstimateFuturesSettlement(position, (replace(first, closed=1), last), return_basis=basis)
>>> print(partial.closed_change.amount, partial.open_change.amount, partial.net_change.amount)
40 60 20

```

## Supply the correct units

Follow the [T-Invest price convention](https://developer.tbank.ru/invest/intro/useful-info/points)
for the source field. Futures market data uses points. Operations amounts
are already cash. Never feed an Operations payment into a point quotation.
For each interval, divide the point change by the tick size and multiply
by the cash value of that tick, the active contract count and the side
sign (+1 long, −1 short). Both endpoints must lie on that interval's grid.
Supply whole contracts after resolving any lot conversion. Neither notional,
initial margin nor a comparison `BrokerMark` enters the gain.

## Establish coverage

- Bind one provider, account, environment and contract before calling.
  Supply a unique stable source ID for each economic cash leg, including
  a confirmed zero. The [T-Invest operations stream](https://developer.tbank.ru/invest/services/operations/operations_stream)
  can emit both instrument-level variation margin and a separate account
  total. Use only postings attributable to this contract. Exclude the
  aggregate and resolve repeated order fee revisions before valuation.
  A fee row carries both estimates and final evidence for one order. Supply
  all attributable fees, including any expected exit fee. No fee rows means
  unknown cost. An empty `posted` tuple confirms no posting at that boundary.
  A missing tuple leaves the unsettled result unknown.
- Use aware timestamps. Supply consecutive half-open terms from `opened_at`
  through `as_of`. Each interval starts at the preceding price. Split the
  path at every clearing, exit or change of tick terms or valuation FX.
  Mark history complete only after verifying all required boundaries
  against the applicable schedule. No exchange calendar is inferred.
- Attribute each signed variation posting once at its effective settlement
  boundary. Apply `closed` after the price movement. The remaining contracts
  carry their earlier gains. Stop the series at full exit. At expiry supply
  `terminal=True` with the final settlement, which closes the remaining
  contracts once. Later marks are invalid. New entries, reversals, delivery
  and separately timed conversion of delayed cash postings need other evidence.

## Interpret the estimate

Subtract posted variation from gross change to obtain `unsettled_change`.
Deduct attributable fees once to obtain `net_change`. The exit percentage
uses this residual gain. Total holding uses gross change less fees. Both
divide by the caller's dated capital amount. A missing or zero denominator
leaves percentages unavailable while preserving known cash. Neither result
predicts a break-even date or tax effect.

For another report currency, provide direct FX rates on each interval
at its end, each fee and the denominator at their observation times.
The report sums translated components. `native_at_exit` translates native
net change at the last rate. Adding `fx_revaluation` reconciles it to
the report's net change. A missing rate blocks only the currency report.

Check `status` and `reasons` before using any output. Even a terminal
calculation remains an estimate. Missing inputs or incompatible units
produce explicit limitations. Contradictions such as reused cash IDs,
invalid timestamps, off-grid prices and excessive closures raise errors.
