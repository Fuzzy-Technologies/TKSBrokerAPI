# Exact order prices

The CLI reads decimal text directly. For Python use `Decimal` or decimal strings
when a last digit matters. The legacy float input uses its shortest round-trip
decimal text. Digits already lost in binary arithmetic cannot be recovered.

The client checks the grid and the provider's nine fractional digits before
submission. It never rounds an off-grid order automatically. A positive price
rounded to zero by an explicit adapter policy is rejected.

## Bond prices

Supply a price per bond in the unit of the selected method. The client sends
`PRICE_TYPE_CURRENCY` for a bond limit and `PRICE_TYPE_POINT` for a bond stop.
For futures, both limits and stops use `PRICE_TYPE_POINT`. The provider
[field table](https://developer.tbank.ru/invest/intro/developer/table_order_currency)
and [conversion guide](https://developer.tbank.ru/invest/intro/useful-info/points)
disagree on stop defaults. The [request](https://developer.tbank.ru/invest/api/stop-orders-service-post-stop-order)
sets the unit explicitly. Broker confirmation of both stop fields is still pending.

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

A supplied `type`, `instrumentType` or `instrumentKind` must identify the
same supported class as the other fields. This also applies before a market
entry. Older hand-built cash catalogues without any of these fields retain
their legacy behavior. Always supply the class for bonds and futures.

## Check both protective orders

When the fill breakdown reconciles, `Trade`, `Buy` and `Sell` submit take profit
first when both stops are requested. A refusal or an uncertain result ends the
sequence immediately. This includes an explicit invalid-argument refusal. The
client does not send the remaining stop, repeat the entry or close the position.
The CLI returns a nonzero exit code.

### Choose how to handle missing fill details

For a classic market entry without TP or SL, a consistent full fill with an
explicit matching `lotsExecuted` completes without another request. The
[submission receipt](https://developer.tbank.ru/invest/api/orders-service-post-order)
does not include individual executions. With protection requested, the client
uses the exchange order ID to read [the original order](https://developer.tbank.ru/invest/api/orders-service-get-order-state)
in the same account and environment. It checks `OrderState.stages` against
the confirmed lots before placing stops. A partial fill cannot increase the
protected quantity beyond the executed lots.

Pass the keyword-only `fill_protection_policy` to `TinkoffBrokerServer` for
`Trade`, `Buy` and `Sell`, or to `ExecutionBatch` for `Execute`. Both constructors
accept the strings below or a `FillProtectionPolicy` member from
`tksbrokerapi.execution`. Both policies apply the normal protection rules when
the breakdown reconciles.

| Policy | Coherent aggregate fill with no breakdown |
| --- | --- |
| `protect_then_pause` (default) | Allows one already validated, requested protective order sized to the confirmed filled lots, then pauses. If both stops were requested, the client chooses take profit. |
| `strict_halt` | Pauses before sending any protective order. |

In the classic client both policies require an explicit `lotsExecuted` before any
protection. Neither the requested quantity nor the sum of individual executions
can replace it. A repeated broker order ID, including on a refusal, requires
reconciliation. See the [CLI outcomes](exit-codes.md).

An absent or empty `OrderState.stages` means the broker supplied no execution
details. For requested protection, use the policy above. A legacy adapter
that adds an explicit empty breakdown to a positive submission receipt
supplies invalid evidence. Invalid or contradictory evidence pauses even
an unprotected entry. The confirmed aggregate quantity remains visible.
A multi-instrument close or a close restricted by reservations still pauses
on missing details. If the aggregate acknowledgement itself
is invalid or conflicts with the request, the order outcome stays unresolved and
the client or batch blocks further order submissions.

A change of account, endpoint, instrument identity, lot size or price terms
between the entry and the protective order stops the sequence. The entry
remains visible and unconfirmed protection does not count as coverage.

Check `Paused` and reconcile the original order, fills and active stops before
opening a fresh session. The `Trade` receipt describes the entry. After a
confirmed fill, the pause warning reports the filled lots and the outcome of
each requested stop. For example, `TP acknowledged, SL not submitted` means the
broker acknowledged take profit and the client did not send a stop loss.
An `unconfirmed` stop may still exist. Check the broker's active stops before
taking further action.

With `ExecutionBatch`, inspect `FilledLots`, `ExposedLots` and `UnresolvedLots`.
A balance refresh alone cannot reconcile the order.

## Verify the account before continuing

If a reply carries `accountId` or `brokerAccountId`, each supplied identifier
must match the selected account. This applies to order and stop acknowledgements,
order state lookups, active order lists and cancellations. Even one contradictory
row or embedded error in an active list prevents cancellation. A continuation
token or cursor also blocks cancellation, even when `hasNext` is false.
A cancellation requires a timestamp. The broker may omit the order identifier.
If supplied, it must match both the identifier and the order type being
cancelled. A conflicting account, a different ID or a stop ID on a regular
cancellation stops the sequence before the next request.

For `--close-orders`, a duplicate target is a usage error (2). An ID shared
by a regular and a stop order blocks the entire request (6). A missing target
ends the sequence with 6, or 10 after a confirmed cancellation. An uncertain
write takes priority (64), including after a prior success. Reconcile the
affected order before issuing another command.

## Check buying power before each purchase

### Classic close commands

`CloseTrades`, `CloseAllTrades` and `CloseAll` stop before a buy to cover a short
after a fill on either side in the same batch. They have no independent settlement
source for reconciling available and blocked funds against fills and checking
current futures collateral. With a later buy pending after a full fill, the client
sets `Paused` and the CLI returns `70` (`CONNECTOR_PARTIAL`). A partial fill
ends the close sequence and the CLI also returns `70`. Reconcile completed fills,
funds and collateral before starting a fresh close for the remaining lots.

### Классические команды закрытия

`CloseTrades`, `CloseAllTrades` и `CloseAll` останавливаются перед покупкой для
закрытия шорта, если в том же пакете уже была исполнена покупка или продажа.
Для продолжения нужны независимая сверка доступных и заблокированных средств
с исполнениями и проверка текущего гарантийного обеспечения по фьючерсам.
После полного исполнения перед следующей покупкой клиент устанавливает `Paused`,
а CLI возвращает `70` (`CONNECTOR_PARTIAL`). Частичное исполнение завершает пакет
с тем же кодом CLI. Перед новой командой сверьте исполнения, средства и обеспечение,
затем укажите оставшиеся позиции.

### ExecutionBatch

The 2.x `ExecutionBatch` accepts a shared `BuyingPowerGate` per provider, environment
and account. Enable `require_funding=True` to check even the first buy. This example
records a synthetic two-lot fill without reading an account or sending an order.

```pycon
>>> from unittest.mock import Mock
>>> from tksbrokerapi.buying_power import BuyingPowerGate
>>> from tksbrokerapi.tinvest_buying_power import TInvestPositionsReader
>>> account = "sandbox/example"
>>> reader = TInvestPositionsReader(account, "RUB", journal=Mock(), read=Mock(), settlement=Mock())
>>> gate = BuyingPowerGate(account, reader, require_funding=True)
>>> gate.Invalidate(account=account, executions=(("a", 1), ("b", 1)), filled_lots=2)
2
>>> gate.Current, gate.Halted
(False, False)

```

Replace the mocks with trusted sources. Supply each match once, either through
`Receipt.executions` with `Receipt.account` or as an external notification above.
Each match advances both counters. An accepted stop advances only the reservation
revision. The journal and independent settlement statement must agree on every
execution ID, signed net movement and posted fee in billionths. Record a confirmed
zero explicitly. Leave an unallocated fee unresolved.

Pass `funding=` to `ExecutionBatch.Execute` with an `OrderFunding` bound to the same
order object, account, currency and revision. Include an expiry and the maximum
cash debit in major units, including fees and accrued interest. The gate checks
this amount against unblocked cash. It cannot derive the debit from a quotation
or verify that the sources are independent. Futures require `futures=True` and
separate collateral excluding any cash counted above. Strict sessions reject a
sale with a protective buy before entry.

After dispatch finishes, check the fill and protection separately. A pending
or unresolved fee can be checked with `ReconcileFee`. A newer observation for
the same order retires older amounts even when its currency is disputed. Wait
for a later consistent posting to confirm a charge or an explicit zero.
An observation received at or after the deadline can only set the minimum
revision for a subsequent read. To confirm the fee, read that revision or a
newer one within a fresh time budget.

Update the journal and settlement evidence, then call `gate.Refresh()`.
`gate.Current` reports revision coverage. Checking `batch.Paused` also expires
that coverage at the earliest deadline for positions, settlement or collateral,
without reading the broker. Refresh the evidence before continuing. A refresh
alone cannot approve a purchase. If `gate.Halted` remains true, reconcile the
original request, fills and active stops manually before opening a fresh session.
Never replay the order.
