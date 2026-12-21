# Owner decision on terminal trading and independent live acceptance

**Implementation approved.** The owner has authorized development of
sandbox and live order controls for the terminal. The earlier 2.3 decision
kept all live accounts read-only. This update changes the development scope.
The explicit read-only profile still prohibits writes.

**Independent live acceptance — unverified (NO_GO).** No live submission,
replacement or cancellation is authorized by this decision. Use synthetic
adapters for tests. Never run a real-money check automatically or through
CI. A separate, explicit decision from the owner is required for any manual
live acceptance on the owner's workstation.

## Review record

Copy this record into the private owner review. Keep raw evidence local.
Publish only the outcome and the fixed blocker codes below.

| Field | Initial entry |
| --- | --- |
| Owner | Project owner, Tim |
| Reviewed candidate | Full immutable commit SHA and package digest pending |
| Evidence | Offline sandbox replay requested in [#336](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/336) |
| Open risks | Identity drift, uncertain acknowledgements, stale buying power and uncovered fills |
| Outstanding actions | Attach sanitized evidence, check every gate and obtain a dated owner decision |
| Live acceptance | NO_GO pending evidence and separate owner authorization |

## Required evidence

Mark a gate passed only with direct evidence for the same candidate. Missing,
expired, contradictory or inapplicable evidence leaves the gate open. Any
open gate means `NO_GO`. Report every open code. If all pass, record
`PROPOSE_FOLLOW_UP` and request a separately scoped owner decision.

| Blocker | What the reviewer must verify locally |
| --- | --- |
| REVISION | Installed package, reviewed code and acceptance record identify the same revision. |
| ACCOUNT_COUNT | Discovery returns exactly one permitted open account and no other account. |
| IDENTITY | Provider, live environment, verified owner and stable account identity match the explicit authorization. A matching alias alone is insufficient. |
| ACCESS | Effective permissions match the approved scope. A full-access token alone cannot authorize an acceptance run. The read-only profile rejects it. |
| UNRESOLVED | All requests, cancellations, executions and fees reconcile with current broker evidence. |
| RECOVERY | Restart before send and after a lost reply preserves the request key. Recovery uses reads only. |
| FUNDING | Every fill retires earlier buying power. Available funds, reservations and any required collateral cover all current fills. |
| EXPOSURE | No protection failure or unresolved exposure remains. A balance refresh cannot clear this gate. |
| OWNER | The owner explicitly approves considering a separate manual acceptance plan for this candidate. |

## Stop and reconcile

Stop on a scope change, missing evidence, uncertain response or new fill.
Look up submissions by their original request key and cancellations by the
scoped broker order ID. A lookup miss leaves the request unresolved. Never
resubmit on a timeout. Reconcile confirmed fills, remaining lots, posted
fees and accepted protection separately. Respect request limits when refreshing
positions. Leave any protective failure to the operator without an automatic
close or a move to another instrument. See the [owner's decision on fills](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177#issuecomment-7679908420).

## Synthetic review

Start with every gate evidenced on a fictional candidate. Change just the
listed facts and record the expected result without contacting a broker.

| Change | Outcome | Open codes |
| --- | --- | --- |
| None | PROPOSE_FOLLOW_UP | None |
| Two visible accounts | NO_GO | ACCOUNT_COUNT |
| Same alias at a different provider | NO_GO | IDENTITY |
| Missing acknowledgement and missing restart plan | NO_GO | UNRESOLVED, RECOVERY |
| Partial fill with a rejected stop and fresh funds | NO_GO | EXPOSURE |
| Owner decision absent | NO_GO | OWNER |

Any future live acceptance requires separate explicit authorization on the
owner's workstation. Keep [CI within its test boundaries](test-layers.md)
under [#183](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183).
Never include account IDs, balances, credentials or provider payloads in the
review record, CI or public results.
