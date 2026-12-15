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

This contract intentionally does not choose semantics for T-Invest
`ReplaceOrder`. Its public field description says only “quantity of lots” and
does not establish how a partially filled original is accounted for. The
T-Invest adapter remains blocked until provider evidence or an owner decision
fixes that meaning. No adapter may silently pass the portable target through.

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
