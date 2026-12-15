# Estimate the pre-tax result of a sale

`tksbrokerapi.exit_profit.EstimateExitProfit` prices one selected long position from immutable inputs. It reads no account, market, clock or network state. The result preserves the supplied evidence and assumptions. No order is placed.

## One bond

This example uses the [OFZ 26207 control](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370#issuecomment-7715586199). The two timestamps are scenario assumptions. The entry fee was observed. The future fee is an independent flat assumption. The sale quote is a percentage of the remaining principal.

```python
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import EstimateExitProfit, ExitBasis, ExitSale, SaleFee

basis = ExitBasis(
    instrument_id="RU000A0JS3W6", kind=InstrumentKind.BOND, units=1,
    at=datetime(2026, 12, 15, tzinfo=UTC), source="allocated entry",
    clean_cost=Money("992.20", "RUB"),
    charges=OrderCharges(posted_fee=Money("2.98", "RUB"), accrued_interest=Money("29.48", "RUB")),
    receipts=(),
)
sale = ExitSale(
    instrument_id=basis.instrument_id, units=1,
    at=datetime(2026, 12, 16, tzinfo=UTC), source="hypothetical sale",
    price=Quotation("99.176", "percent"), nominal=Money(1000, "RUB"),
    charges=OrderCharges(accrued_interest=Money("29.70", "RUB")),
    tick=Quotation("0.001", "percent"),
    fee_schedule=SaleFee("flat sale fee", Money("2.98", "RUB")),
)
result = EstimateExitProfit(basis, sale)

assert result.net_proceeds == Money("1018.48", "RUB"), "Check the exit accrual and commission"
assert result.exit_performance and result.exit_performance.profit_loss == Decimal("-6.18"), "Check the entry outlay"
assert result.break_even_price == Money("997.94", "RUB"), "Check the clean cash price per bond"
assert result.break_even_quote == Quotation("99.794", "percent"), "Check the percent-of-par grid"
```

## Input contract

Supply a full position or a previously allocated slice. The instrument identity and positive whole unit count must match on the entry, sale and optional `BrokerMark`. The caller verifies the provider, environment, account and completeness of that allocation. Keep all cash legs in one native currency. Each amount covers the selected units, except per-unit nominal and quoted prices. Use explicit zero accrual for bonds when known. Missing bond accrual makes the corresponding outlay or proceeds unavailable.

| `ExitOrigin` | `ExitSale.price` | Fee evidence |
| --- | --- | --- |
| `SCENARIO` | Per-unit `Quotation` in percent of outstanding par for bonds, otherwise the currency code | Single-price estimate or explicit tariff |
| `DEPTH` | Exact clean `Money` for covered sell units | Single-price estimate or explicit tariff |
| `POSTED` | Actual clean `Money` for the sold units | Posted fees required on both legs |

The execution price already reflects any spread and depth impact. Supply the covered units and exact gross cash directly. Reconstructing that cash from a rounded average can lose precision. `observed_spread` and the broker's profit mark are independent observations and never change proceeds.

A posted acquisition charge takes precedence over an estimate, including when the posted charge is zero. `acquisition_fee_origin` and `sale_fee_origin` identify the selected evidence. A preview prices only its own sale. A separate `SaleFee` prices hypothetical break-even ticks. Without a supported schedule, supply any available point estimate and leave the schedule absent.

## Cash and break-even

- Acquisition outlay equals clean acquisition cash plus paid accrued interest and the acquisition fee.
- Net proceeds equal clean sale cash plus sale accrued interest less the sale fee.
- Exit P&L equals net proceeds less acquisition outlay. Total holding P&L additionally includes distributions and principal returned through the sale instant, each counted once.
- Both percentages use acquisition outlay as denominator. Zero outlay leaves the percentage unavailable. These returns cover the holding period. Future accrual, annualized yield and tax calculations are outside the model.

For each attributed receipt, group income and returned principal under one unique source and payment instant. Use `receipts=()` for confirmed absence and `None` for unknown coverage. Scheduled payments do not establish receipt. The result exposes separate exit and holding statuses. Check `reasons` for unavailable fields even when the exit succeeded.

For a fixed fee, supply the amount as `SaleFee.minimum`. For a proportional assumption, for example `SaleFee("scenario", Money(0, "RUB"), Decimal("0.003"), Decimal("0.01"))`, apply the decimal fraction to clean cash, round half up to the specified decimal precision, then enforce the order minimum. The interval includes `start` and excludes `end`, using the calendar date in the supplied sale timestamp's offset.

`required_clean_cash` is the total clean cash required before tick adjustment, using the fee at the candidate for a variable tariff. `break_even_price` is the first feasible positive clean cash price per unit. `break_even_quote` expresses that price in the supplied tick unit. The solver reprices the fee at each candidate. Since the fee cannot decrease, every skipped tick must still fail. If 128 evaluations cannot establish a crossing, the result reports `unsupported_fee_schedule` and withholds the price.

## Currency and limits

Request a report with `report_currency="USD"` and supply directed `FxRate` values on the allocated basis, sale and each receipt at their respective times. Report P&L equals native P&L translated at exit plus the acquisition outlay times the change in exchange rate. Report percentages use the translated entry outlay. Missing FX blocks only the affected report totals.

The engine supports shares, funds, bonds and spot currency positions. Derivatives return `unsupported`. Incompatible currencies, quotation units, times or quantities raise `TypeError` or `ValueError`. Cash operations reject precision loss under the ledger's 80-digit arithmetic contract. Percentages follow `MeasurePerformance` at 34 significant digits.
