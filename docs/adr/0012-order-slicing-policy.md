# ADR 0012 · Plan sequential order slices under one execution policy

**Proposed** · [Order-slicing decision](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/464) · [Parent outcome](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/463) · [Connector boundary](0001-connectors.md)

## Context

A large target may exceed a broker ceiling, current buying power, inventory or request budget. A smaller target may still be split voluntarily. Broker thresholds are configurable, currency-specific observations rather than constants. A local price estimate cannot prove a broker threshold, a fill or a final fee. Treating every remaining lot as permission to submit can overfill the target after a delayed acknowledgement or late fill.

Time in force answers how one limit child executes. Sizing policy answers how a series chooses children. Combining the two concepts, or accepting several overlapping convenience flags, creates contradictory requests and makes an omitted option indistinguishable from an unsafe fallback.

## Responsibilities

The provider-neutral planner accepts immutable evidence and returns decisions without I/O. It owns sizing arithmetic, the target invariant and typed stop reasons. It does not query one candidate at a time. An in-memory series coordinator reserves identities and maximum fillable quantities, dispatches at most one unresolved child and reconciles that child before advancing. It re-plans the confirmed remainder from fresh compatible evidence.

Connectors report scoped capabilities, enforceable limits, estimates, normalized status and fills with provenance, observation time, expiry and schema revision. They keep provider wire enums and amount layouts outside the core. The caller chooses strategy, supplies an `ExecutionPolicy`, approves continuation after uncertainty and independently reconciles a fresh process.

The reusable single-order `ExecutionBatch`, `BuyingPowerGate`, request-identity reconciliation and read-only order-cost evidence remain inputs. They do not by themselves authorize a series or prove capacity.

## Policy and order lifetime

Use one typed `ExecutionPolicy` for the whole series. Its conceptual fields are:

| Field | Meaning |
| --- | --- |
| `split` | `False` by default; `True` explicitly enables voluntary or required slicing |
| `mode` | `BALANCED` by default when enabled, or explicit `MAX` / `FIXED` |
| `lots_per_order` | Required only for `FIXED`; positive whole lots |
| `max_order_amount` | Optional per-child settlement-amount ceiling in its stated currency |
| `strict_amount` | Require connector proof that the per-child amount is enforceable before dispatch |
| `max_children` | Positive series bound independent of a provider request quota |
| `child_deadline` / `series_deadline` | Aware instants; neither implies order expiry |
| `pace` | Non-negative delay or rate policy applied only after terminal proof |
| `partial_fill_limit` / `no_progress_limit` | Explicit positive stop bounds; no hidden retry budget |
| `quote_max_age` / `slippage` | Freshness and quotation-unit baseline for indicative sizing |

`TimeInForce` belongs to each limit order and is separately typed as `DAY`, `FAK` or `FOK`. Omission on a new limit order means `DAY`. A market order has no time in force. `FAK` and `FOK` remain per-child semantics; the API rejects whole-series atomicity.

A replacement must preserve the reviewed time-in-force of the working child. If the broker state, original receipt or pinned schema cannot prove that value, replacement is blocked before dispatch; omission must not silently become `DAY`. A caller may cancel and reconcile explicitly, but cancellation intent is not proof that the original child is terminal.

Reject a policy when `split=False` is paired with a mode, fixed size or another slicing convenience argument. Reject `FIXED` without `lots_per_order`, a fixed size in another mode, duplicate policy fields supplied through legacy arguments, market time in force, contradictory deadlines and non-positive limits. Unsupported and unknown modes are distinct typed failures and make zero writes.

## Sizing rules

Compute in whole lots after taking the minimum of independently compatible constraints. Preserve each constraint and its unit in the decision rather than collapsing them into an unexplained number.

- `BALANCED` chooses the fewest feasible children under the current cap, then distributes the integer remainder to earlier children. At a cap of 3,000, 3,001 becomes 1,501 + 1,500.
- `MAX` chooses the largest feasible child first. The same target becomes 3,000 + 1.
- `FIXED` requests `min(remaining target, lots_per_order)`. Only the natural final remainder may be smaller. It never silently shrinks or switches modes. A requested 500 with only 420 currently feasible pauses before dispatch and exposes requested size, available size and reason.

`BALANCED` recomputes the cap after each child. It cannot guarantee the fewest children across changing prices. For example, buy six lots of ten shares with four lots offered at 1,000 RUB per share and two at 1,800 RUB. With a 40,000 RUB ceiling per child and a two-child limit, `BALANCED` takes 3 then 2 and pauses with one lot remaining. `MAX` takes 4 then 2 and completes the target.

Slicing may be enabled below broker limits. With `split=False`, one child is permitted only when every required constraint proves the whole target feasible. An unavailable or stale constraint is not infinity.

`max_order_amount` caps the estimated settlement amount of one child in settlement currency, including accrued interest when applicable. Show commissions separately. Reserve estimated commission exactly once in the total purchase budget, not in the per-child amount and not again after a fill. Strict enforcement rejects before sending unless the connector proves the bound. Never infer the broker's threshold calculation from a local estimate.

Keep these observations separate:

| Evidence | Unit and use |
| --- | --- |
| Configured provider threshold | Settlement currency per child; connector provenance required |
| Child sizing estimate | Lots, units, quotation and settlement currency at one observation time |
| Enforceable ceiling | Whole lots or settlement amount, explicitly guaranteed by the connector |
| Total buy budget | Settlement currency across remaining target, commission reserved once |
| Sell inventory | Available whole lots after reservations; never a cash budget |
| Collateral | Connector-defined margin unit; never substituted for cash or inventory |
| Request budget | Calls per interval and remaining quota; never an order-size ceiling |

Reject stale quotations, mismatched currency or quotation units, foreign accounts/instruments and estimates outside their declared session. For bonds, include applicable accrued interest in settlement estimates. Slippage is measured from the named quotation baseline; it cannot convert an indicative market estimate into a hard cap.

## Capability matrix

The planner requires a capability row matching provider, environment, instrument class, side, market/session and order kind. Missing, stale, contradictory or schema-only evidence is `UNKNOWN`, not support. The initial T-Invest proposal is intentionally fail-closed:

| Provider | Environment | Instrument / side | Session | Market child | Limit `DAY` | Limit `FAK` | Limit `FOK` | Required evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T-Invest v1 | Live | Share, bond, fund, currency / buy or sell | Regular weekday | Conditional | Conditional | Conditional | Conditional | Trading status, lot/tick, current capacity and pinned request/response schema |
| T-Invest v1 | Sandbox | Share, bond, fund, currency / buy or sell | Regular weekday | Conditional | Conditional | Conditional | Conditional | Same checks; schema similarity does not establish sandbox parity |
| T-Invest v1 | Live or sandbox | Derivative / either side | Any | Conditional | Conditional | Conditional | Unsupported | Reject FOK before dispatch; no synthetic emulation |
| T-Invest v1 | Live or sandbox | Any / either side | Weekend trading | Conditional | Conditional | Conditional | Unsupported | Reject FOK before dispatch; re-check current trading status |
| Other or unverified connector | Any | Any / either side | Any | Unknown | Unknown | Unknown | Unknown | A dated connector declaration and fixtures are required |

`Conditional` means the wire mode exists but the current row still needs scoped session evidence. It is not a default account capability. `GetMaxLots` may provide a current capacity observation. `GetOrderPrice` may provide a limit-order estimate. Neither proves the user's configured confirmation threshold or a fill. Verify request and response independently against the pinned T-Invest `orders.proto` revision `3eaf23a25f598fe483c913184acdbd9132bc68d2`; do not accept a matching response shape as proof that the request was valid.

## Series transitions

Before a write, reserve a unique request identity and the child's maximum fillable lots in the running series. Maintain:

$$
\text{confirmed unique lots} + \text{maximum additional lots still fillable by active or unresolved children} \le \text{target lots}.
$$

For a working child, keep its reservation until terminal proof, then advance only from the confirmed remainder. Cancellation intent is not terminal proof: late fills still reduce the remainder. A protection rejection, an ambiguous acknowledgement, an incompatible status, an exhausted deadline or a no-progress bound freezes new submissions and exposes confirmed, reserved, unresolved and unprotected lots separately.

For example, reserve one 500-lot child, dispatch once, reconcile its exchange/request identity and accept a terminal 300-lot fill plus 200-lot cancellation before planning the remaining 700 lots. If the acknowledgement is lost, retain all 500 as potentially fillable. Perform no second write. If a required protection check rejects or cannot prove its scope, perform no order write and freeze the series with a typed protection stop. Reconciliation may replace uncertainty with terminal evidence, but resumption still requires the caller's explicit decision. Never blind-retry, synthesize FAK/FOK, place an offsetting trade or bypass missing protection.

## State lifetime

The coordinator and reservations live only in memory for the running script. A handled network failure retains the same state. A process crash loses it while a broker order may remain active. A fresh process starts idle and performs no lookup, cancellation, recovery or submission automatically.

A plain per-run state object is preferred. Passing caller-owned state explicitly between steps is acceptable when the same validations apply. Inject clocks and ID sequences for reproducible traces and keep live request keys unique. A caller may retain IDs externally for manual lookup, but this release has no persistence adapter, restore API, cross-process deduplication or exactly-once promise.

## Acceptance evidence

The fixture at `tests/fixtures/order_slicing_policy.json` records buy and sell paths, omitted options, voluntary limit and market `BALANCED`, `MAX`, exact `FIXED`, insufficient capacity, invalid combinations, FOK restrictions, replacement without time-in-force evidence, an unprovable strict amount, protection failure, terminal partial fill plus cancellation and an ambiguous write. Each case names expected children or a typed stop and the exact write count. Python and CLI implementations must consume the same future domain decision; neither may recalculate sizing in presentation code.

Offline acceptance uses injected observations, clocks and IDs. Verify request and response fixtures separately against the dated pinned schema. Broker-backed sandbox acceptance remains separately authorized under ADR 0005 and cannot replace the offline zero-write controls.

## Consequences

The conservative evidence contract can pause a series that the broker might have accepted. That is preferred to silent shrinking, overfill or an unprovable monetary ceiling. Sequential children cannot provide whole-series atomicity. A crash requires manual external reconciliation. Connector adapters carry more explicit capability and provenance data, while strategies receive one stable series result instead of provider-specific thresholds.

The two owner-approved decisions in #464—exact `FIXED` sizing and `max_order_amount` settlement semantics—are recorded above. The complete ADR remains proposed until owner review. Implementation, sandbox exercise and release acceptance remain separate work.
