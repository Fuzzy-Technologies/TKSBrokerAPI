# Provider evidence mapping for trailing recovery

`ChildOrderObservation` is a pure, immutable boundary between a provider
adapter and `TrailingExitSimulation`. The adapter supplies an already
normalized `OrderUpdate`, the exact account, a monotonic provider revision,
the reported parent stop identifier and the currently working lots. Mapping
does not call a connector, inspect credentials, read an account or place,
cancel or replace an order.

`MapChildEvidence` binds every observation to the recovery checkpoint before
constructing `ChildEvidence`. Account and instrument must match exactly and
belong to one provider. A long trailing position accepts only a sell child; a
short position accepts only a buy child. The initial child must name the
triggered stop. An unparented replacement is accepted only when its request ID
and requested lots match the persisted pending `ExitIntent`. Later revisions
must match the acknowledged replacement's request ID, order ID and quantity.

| Normalized provider status | Recovery state |
|---|---|
| `active` | `WORKING` |
| `partial` | `PARTIAL` |
| `filled` | `FILLED` |
| `cancelled` | `CANCELLED` |
| `unknown` | `UNKNOWN` |

Identifiers and quantities must be explicit. The existing recovery contracts
then reject contradictory status/quantity combinations, decreasing fills,
changed child identity, conflicting or older revisions and a new child that
appears before the previous child becomes terminal. An exact duplicate is an
idempotent replay. An explicit `unknown` observation remains unknown and halts
recovery; disappearance is never interpreted as a fill or cancellation.

`ApplyChildObservation` only composes this mapper with the existing immutable
recovery reducer. A returned `ExitIntent` is still an offline proposal. This
slice provides no provider decoder, transport delivery, cancellation call,
retry, clock, sandbox operation or authority to trade.

T-Invest `GetOrders` and `GetOrderState` rows can supply the normalized order
identity, request identity, instrument, side, status and requested/executed
lots. The documented row does not supply a trusted monotonic revision or an
exact link from an exchange child back to the triggered stop. Consequently no
T-Invest trailing decoder is assembled here. Response order, timestamps,
request IDs and `requested - executed` arithmetic are not substitutes for
missing revision or parent evidence. A future adapter must receive those facts
from an independently authenticated correlation/checkpoint contract.
