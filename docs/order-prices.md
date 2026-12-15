# Exact order prices

The CLI reads decimal text directly. For Python use `Decimal` or decimal strings
when a last digit matters. The legacy float input uses its shortest round-trip
decimal text. Digits already lost in binary arithmetic cannot be recovered.

The client checks the grid and the provider's nine fractional digits before
submission. It never rounds an off-grid order automatically. A positive price
rounded to zero by an explicit adapter policy is rejected.

## Bond prices

With the default [T-Invest field units](https://developer.tbank.ru/invest/intro/developer/table_order_currency),
the caller supplies the value per bond in the unit of the selected method.

| Call | Caller input | Validation step |
| --- | --- | --- |
| BuyLimit, SellLimit, Order with Limit | Clean settlement currency | Point tick × current nominal / 100 |
| BuyStop, SellStop, Order with Stop | Both trigger and limit in points | Original point tick |
| Buy, Sell, Trade | Protective TP and SL in points | Original point tick |

The CLI equivalents follow the same rules. A 97.5 point quote on nominal 800
gives a clean limit of 780 and a stop trigger of 97.5. At a 0.01 point tick,
the cash step is 0.08. A limit of 780.01 is off grid. With nominal 125 and the
same point tick, a 97.51 quote gives a valid limit of 121.8875.

The limit builder converts the tick only. It never guesses the input unit or
adds accrued interest or fees. Use `CleanBondValue(Quotation("97.5", "percent"),
Money("800", "RUB"))` to calculate the clean amount for one bond. Use current
`nominal`, including any amortization. Do not substitute `initialNominal`.
A missing point tick prevents validation. A missing or nonpositive nominal or
a nominal currency different from the settlement currency prevents a limit
order. Cross-currency bond conversion requires an explicit FX policy.

A read can use different units. Bond `GetStopOrders` prices return in cash
while `GetOrderState.stages[].price` is in points. Compare only after conversion
to a common unit. The order builder leaves read-side interpretation to the caller.
