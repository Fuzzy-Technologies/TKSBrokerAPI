# ADR 0005 · Separate offline checks from broker access

**Accepted** · [Deterministic tests](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/182) · [Test layers](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183)

## Context

A green test run may import a checkout while claiming to exercise an installed wheel. Network access, host paths and timing thresholds also make regressions hard to reproduce.

## Decision

Run normal PR checks offline with synthetic data, controlled clocks, isolated files and deterministic seeds. Select benchmarks separately. In artifact checks, verify the imported package location inside the test process and reject imports from the checkout.

Keep broker access in distinct, explicitly authorized workflows. The scheduled heartbeat can use only the sandbox. Never expose live credentials to PR code or place live orders in CI.

## Consequences

Local and hosted checks can replay identical inputs. Offline results establish fixture behavior. Actual provider compatibility still requires separate acceptance. See the [offline harness](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/280) and [runtime matrix](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/291).
