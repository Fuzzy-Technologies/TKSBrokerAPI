# Order replacement contract

`ReplacementService` makes a connector's replacement support explicit. A
connector declares either `native` or `cancel_repost`; discovery reads the
`Support` property and performs no transport operation.

Native replacement receives the original provider order ID, the superseded
idempotency key, the new idempotency key and the desired total lots in one
immutable `ReplaceRequest`. A lost or malformed reply is `unresolved` and is
never retried automatically. The result retains both keys for later
reconciliation. The native adapter must translate the desired total into its
provider's quantity semantics. For example, an adapter for `ReplaceOrder` must
determine whether that API expects a new total or only the remaining working
quantity and must not silently pass the portable total through.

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
provider order ID. `partial` additionally records confirmed fills from the
original order. `completed`, `rejected`, `unresolved` and `overfilled` are
distinct outcomes. No outcome estimates a fill or treats a lost reply as a
rejection.
