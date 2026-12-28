# Trailing exit recovery

`TrailingExitSimulation` is a deterministic offline checkpoint for the narrow
boundary after `TrailingState` reports `TRIGGER`. The analytical trigger says
only that a normalized quote touched the calculated level. It does not prove
that a broker stop activated or that any quantity filled.

The host supplies an explicitly linked `ChildEvidence` revision. If a
three-lot child has one confirmed fill and two lots still working, recovery
retains exactly that state and proposes no replacement. Restoring the immutable
checkpoint or replaying the same revision has the same result.

Only a terminal cancellation may produce an `ExitIntent`, and its quantity is
the original position minus all cumulative confirmed fills. The intent has a
deterministic request ID and remains pending. A later unparented child is
accepted only when its request ID and quantity match that intent exactly.

The checkpoint records a cancellation and its pending intent together.
Recovery rejects a missing latest observation, a pending proposal for a
working child or a replacement that skips an intent generation. Removing
both the pending intent and its history cannot turn a cancellation into a
new proposal on restart. If a replacement itself arrives already cancelled,
its acknowledgement and the next proposal share a single transition.

Unknown state, another parent stop, another account or instrument, decreasing
fills, changed quantities, conflicting revisions and a second child while the
first still works cannot authorize another exit. They halt recovery or raise a
validation error before an intent is returned.

Child state is monotonic for one exchange order identity. A working child may
become partial, filled, cancelled or explicitly unknown. A partial child cannot
return to working. Filled and cancelled states are terminal; a later revision
may repeat the same terminal state but cannot revive or reinterpret the child.
This remains true after a cancellation has produced a pending replacement.

## Limits

This slice does not place or cancel stops, call a connector, authenticate
evidence, retry transport, read custody, reserve inventory or choose an
adaptive estimator. It does not implement the complete #238 workflow. Stop
activation transport, pre-trigger replacement, sandbox checks and provider
payload mapping remain follow-up work. Any returned intent is a pure proposal,
not an acknowledgement, fill or permission to trade.
