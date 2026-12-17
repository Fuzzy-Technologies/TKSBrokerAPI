# Order replacement contract

`ReplacementService` makes a connector's replacement support explicit. A
connector declares either `native` or `cancel_repost`; discovery reads the
`Support` property and performs no transport operation.

Native replacement receives the original provider order ID, the superseded
idempotency key, the new idempotency key and the desired total lots in one
immutable `ReplaceRequest`. A lost or malformed reply is `unresolved` and is
never retried automatically. The result retains both keys for later
reconciliation.

The callback must return `NativeReplacementEvidence`. It names the provider's
atomic quantity semantics (`desired_total` or `working_remainder`), the exact
original fills accounted for by that operation, the wire quantity and whether
the mutation was attempted. A read performed before the mutation is not enough:
another fill can arrive between that read and the replace. The wire quantity
must equal either the portable target or its exact accounted remainder. Missing
or contradictory evidence is `unresolved`; it never becomes a guessed zero-fill
replacement.

Accounted fills also do not prove that the original order is terminal. If a
native mutation is skipped without exact terminal original-order evidence, the
result remains `unresolved` even when the fills equal or exceed the target. A
working order can still fill again. Native `completed` and `overfilled` outcomes
therefore remain unavailable until the contract carries terminal state evidence.

T-Invest must declare `cancel_repost`, not `native`. Its official API
[implementation note](https://github.com/Tinkoff/investAPI/issues/368#issuecomment-1424403472)
states that `ReplaceOrder` is sequential cancellation plus order creation and
is not a transaction. The current
[protocol](https://github.com/RussianInvestments/investAPI/blob/main/src/docs/contracts/orders.proto)
returns an ordinary `PostOrderResponse` for the new request; it carries no
terminal state or fills for the old order. Its `quantity` is therefore the new
working order quantity, not proof of the caller's total target. A pre-read is
also insufficient because another fill can arrive before cancellation. The
safe mapping is the explicit fallback below: cancel, reconcile the old order
to an exact terminal state, then post only the confirmed remainder.

The T-Invest fallback is restricted to working DAY limit orders. It requests
`GetOrderState` by an explicit exchange ID and asks for
`PRICE_TYPE_CURRENCY`, then posts the same exact price with
`PRICE_TYPE_CURRENCY` and `TIME_IN_FORCE_DAY`. This keeps bond and futures
read/write units stable. `OrderState` does not expose the original
time-in-force, so fill-and-kill and fill-or-kill orders cannot be reproduced by
this fallback and must not be passed to it. The caller must persist the
original submission's time-in-force and pass it through the required
`original_time_in_force` keyword; missing, unknown or non-DAY values fail
before transport.

The account is bound by the request because `OrderState` has no `accountId`
response field. The returned exchange `orderId` and original `orderRequestId`
must still match exactly. Both state reads and the repost acknowledgement
reject conflicting account, provider, environment or price-type metadata
when supplied. An explicitly incomplete or inconsistent response is unresolved.
A successful `PostOrderResponse` must echo the new
`orderRequestId`, the instrument, direction, requested lots and exact
`initialSecurityPrice` units, nanos and settlement currency. Missing or
contradictory evidence remains `unresolved`.

`initialSecurityPrice` supplies the exact per-security limit. The currency of
`executedOrderPrice`, when supplied, must agree with the limit currency. The
execution field describes an amount across executed lots in `OrderState` and
an average per security in `PostOrderResponse`. The repost uses the original
limit and the confirmed remaining lots. The initial and total cash amounts
must agree with the settlement currency. When an order or stage explicitly
identifies a share, all supplied stage prices must use that currency too.
The usual order response can omit the instrument class. A UID or FIGI alone
cannot establish stage price units, since bonds can report stages in points.
Always validate the stage account, identity and wire amount.
[T-Invest price fields](https://developer.tbank.ru/invest/intro/developer/table_order_currency)

The [order response contract](https://developer.tbank.ru/invest/services/orders/methods)
distinguishes the exchange ID (`orderId`) from the client idempotency
key (`orderRequestId`). In this cancel/repost path a reply that reuses the
cancelled exchange ID cannot confirm a new order. The account field is absent
from the declared response. If supplied as an extension it must match the
bound account. On a conflict, keep the confirmed original fills and intended
remainder. Reconcile using the new request key with
[`ORDER_ID_TYPE_REQUEST`](https://developer.tbank.ru/invest/api/orders-service-get-order-state).
An unresolved reply never authorizes another submission. Both the live and
sandbox paths require complete HTTP 200 replies. A cancelled terminal state
can resolve a lost cancellation receipt. A conflicting cancellation ID leaves
that receipt unknown even if the terminal state is conclusive.

If a cancellation or repost was attempted and the outcome remains unresolved,
`TinkoffBrokerServer.Paused` stays true. Further entries and replacements on
the same client are blocked. Use `ReconcileOrder` with the original request
key for an uncertain cancellation or the replacement key for a lost repost
receipt. A read alone cannot clear the pause. Check fills, positions and active
orders before starting a fresh trading session.

The fallback has three ordered stages:

1. request cancellation of the original order;
2. reconcile its cumulative fills and terminal state;
3. submit only `target_lots - filled_lots` with the new idempotency key.

A cancellation acknowledgement alone is not terminal evidence. A working,
partially filled, unknown or mismatched state returns `unresolved` and prevents
the second live order. If a third lot fills while cancellation of a five-lot
target is pending after two earlier fills, the reconciled replacement is two
lots. A full fill completes without a replacement. An overfill remains visible
and never triggers an automatic correction order.

`accepted` means only that the replacement mutation received a matching
provider order ID. `partial` additionally records fills atomically accounted
for by the native provider or confirmed by terminal fallback reconciliation.
`completed`, `rejected`, `unresolved` and `overfilled` are distinct outcomes.
No outcome estimates a fill or treats a lost reply as a rejection.
