# Model money market fund income and costs

`EstimateFundPath` evaluates one chosen fund and quantity in the native
currency. Supply a valuation instant and increasing UTC endpoints. Each
endpoint is a separate scenario from that same valuation. A later point
neither inherits nor compounds an earlier point's forecast. All amounts
are pre-tax. The function reads no clock, broker or account state.

## Reproduce the one-kopeck control

Run `python -B -m doctest docs/fund-economics.md` from the checkout.
The example uses a synthetic quote and two explicit fee assumptions.
The assumed annual return at the final point is a decimal fraction.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from decimal import Decimal
>>> from dataclasses import replace
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment, InstrumentKind
>>> from tksbrokerapi.cost_evidence import Evidence, EvidenceScope, EvidenceStatus
>>> from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
>>> from tksbrokerapi.exit_profit import ExitBasis, SaleFee
>>> from tksbrokerapi.fund_economics import (
...     EstimateFundPath, FundCompounding, FundExpenses, FundIncome,
...     FundPoint, FundPrice, FundRate, FundScenario,
... )
>>> at = datetime(2026, 12, 15, 12, tzinfo=UTC)
>>> day = timedelta(days=1)
>>> account = AccountRef("memory", Environment.SANDBOX, "fixture")
>>> scope = EvidenceScope(account, "fixture", at)
>>> zero = Money(0, "RUB")
>>> basis = ExitBasis("symbol:TMON@", InstrumentKind.FUND, 1, at - day, "purchase",
...                   Money("169.59", "RUB"), OrderCharges(posted_fee=zero), receipts=())
>>> bid = Quotation("169.58", "RUB")
>>> opening = Evidence(EvidenceStatus.OBSERVED, scope, bid)
>>> rate = FundRate(basis.instrument_id, opening, Decimal(0), None, 365, FundCompounding.SIMPLE)
>>> spot = FundPoint(at, "bid", FundPrice(bid), FundExpenses.INCLUDED, FundIncome.REINVESTED)
>>> flat = replace(spot, at=at + day, source="zero return", path=rate)
>>> growth = replace(spot, at=at + 2 * day, source="assumed return",
...                  path=replace(rate, annual_rate=Decimal("0.0365")))
>>> scenario = FundScenario(scope=scope, basis=basis, points=(spot, flat, growth),
...                         sale_fees=(SaleFee("assumed waiver", zero),), tick=Quotation("0.01", "RUB"))
>>> results = EstimateFundPath(scenario).results
>>> [r.holding.profit_loss for r in results] == [Decimal("-0.01"), Decimal("-0.01"), Decimal("0.023916")]
True
>>> [r.recovered for r in results]
[False, False, True]
>>> results[0].exit.break_even_price
Money(amount=Decimal('169.59'), currency='RUB')

```

The example shows the outcome at three endpoints. A positive final result
does not identify the first eligible exit date. An earlier untested date
could already cover the costs.

## Search an explicit exit calendar

Use `FundBreakEvenPlan` and `EstimateFundBreakEvenDays` from
`tksbrokerapi.fund_break_even` only after declaring the complete eligible
exit calendar. Each `FundExitWindow` contains one exit date and its explicit
settlement date. Settlement dates may coincide but must never move backward,
even for an exit without a projection. The adapter matches the independent
`FundProjection` endpoints by UTC calendar date. It never creates an
intermediate endpoint, market calendar or settlement delay.

An eligible date without a matching result remains a gap and blocks a later
profit from being described as the first crossing. A `FundReason` marks an
unavailable point. For complete results, add posted income, forecast cash
distributions and returned principal to net sale proceeds, then subtract
the acquisition outlay. Count each amount once and keep returned principal
separate from income. The adapter checks this sum against the fund holding
profit without reading a provider or placing an order.

## Query exact exit dates

Extend the example above with a lower bid on day three. The first crossing
on day two still stands. Query by calendar date or by days from valuation,
including zero. A missing point leaves other requested dates intact.

```pycon
>>> from tksbrokerapi.break_even import EstimateBreakEvenDays, EstimateExitAt, EstimateExitHorizons
>>> from tksbrokerapi.fund_break_even import AdaptFundBreakEven, FundBreakEvenPlan, FundExitWindow
>>> later = replace(spot, at=at + 3 * day, source="lower bid scenario")
>>> projection = EstimateFundPath(replace(scenario, points=(*scenario.points, later)))
>>> windows = tuple(FundExitWindow((at + n * day).date(), (at + (n + 1) * day).date()) for n in range(4))
>>> path = AdaptFundBreakEven(FundBreakEvenPlan(
...     projection=projection, name="four exits", horizon_end=later.at.date(),
...     settlement_assumption="synthetic T+1", source="fixture", eligible_exits=windows,
... ))
>>> EstimateBreakEvenDays(path).elapsed_calendar_days
2
>>> exits = EstimateExitHorizons(path, (0, 2, later.at.date()))
>>> [row.net_result.amount > 0 for row in exits]
[False, True, False]
>>> EstimateExitAt(path, 3).net_result
Money(amount=Decimal('-0.01'), currency='RUB')

```

## Supply the evidence

Bind the allocated [exit basis](exit-profit.md) to the account, fund and
units before calling. It must include only receipts through valuation.
Use `receipts=()` for verified absence or `None` for unknown coverage.
A posted entry fee, including zero, takes precedence over an estimate.
Resolve historical orders with `ResolveCommission` and allocate the posted
fee to the selected units upstream. Supply `entry_fees` for a planned buy
at valuation with neither fee present. It cannot reprice an older purchase.

Supply `sale_fees` independently. Each `SaleFee` applies from its inclusive
start date to its exclusive end date in UTC. A zero minimum and zero rate
express an explicit exemption. A proportional fee uses the entire order's
clean cash, rounds half up and then applies its minimum. Multiple active
windows on the same side are ambiguous. A dated `sale_override` replaces
the sell tariff within its window only. A gap leaves the charge unknown.

## Choose a path for each endpoint

- **Rate**. Supply an observed sell quote per unit in the valuation
  account at the same instant and revision when specified. Use actual UTC
  calendar days and a fixed denominator of 360 or 365. A gross annual rate
  requires a nonnegative annual expense fraction. Subtract that fraction
  before growth. An included rate already reflects the expense. For rate
  `r`, days `d` and denominator `b`, simple growth is `r * d / b` and
  daily growth is `(1 + r / b) ** d - 1`. Multiply by the opening quote.
  Keep the exact fraction through multiplication by the held units.
  Use `quantum` only for an explicitly prescribed per-unit settlement
  rule (half even). It defaults to `None`. With cash treatment pay the positive change at
  the endpoint. A loss reduces the price. With reinvestment the entire
  change stays in the price.
- **Price**. Supply a terminal sell quote per unit. For a gross quote,
  provide the cumulative expense in money per unit to deduct from it.
  An included quote is already adjusted. With cash treatment, supply the
  cumulative additional payout per unit after valuation and through the
  endpoint, including a confirmed zero. Never supply a separate payout
  for reinvested income. An explicit quote needs no yield assumption.
- **Depth**. Supply a [sell estimate](order-book-depth.md) at valuation,
  with the exact `namespace:value` key, units, account and currency.
  Use included expenses and reinvested income for this immediate exit.
  The function checks the original book again. Only complete current
  depth supplies total cash. Spread and slippage are already reflected.
  No liquidity is assumed for an uncovered quantity or a later date.

## Read the result

The projection retains its input. Each result references its dated point.
`net_value` includes the sale and forecast payout after fund costs, before
trading fees. For gross inputs, `gross_value` includes both before expenses
and `expense_drag` is their difference. For expense-adjusted inputs both
gross value and drag remain unknown. Published expense metadata is retained.

`exit` keeps the standard sale proceeds, fees, break-even price and prior
receipts. `holding` adds the separate `forecast_payout` once. The return
denominator is acquisition outlay. `recovered` is unknown when evidence is
incomplete. Inspect `reason`, `exit.reasons` and the supplied evidence
status. Contradictions raise an exception.

Cash arithmetic follows the ledger's 80-digit limit. Rate calculations
use exact fractions. Three units each gaining one third of a ruble yield
exactly one ruble. When only the aggregate is a finite decimal, the sale
uses total cash with origin `fund_forecast`. When even a required aggregate
cannot enter the decimal exit engine exactly, `settlement_required` preserves
the rational `exact_rate_change` and its currency-dependent display copy
`rounded_rate_change`. The latter is never reused to infer a sale or fee.

To bound integer expansion,
forecast operands allow up to 80 decimal digits and absolute exponent
1,000. The daily power estimate allows up to 1,000,000 bits for each
integer component. Larger forecasts raise `ValueError`. A projected quote
is a scenario value. The tick constrains the exit break-even calculation
and does not establish a fill or entitlement to a payment.
