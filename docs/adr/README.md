# Architecture decisions

The [design brief](../architecture.md) describes the system. Each architecture decision record (ADR) explains one choice that affects several components or public contracts.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7321f7119c41b3e24b7ab1e288b82a54cc3c86d0/docs/adr/0001-connectors.md) | One trading workflow across providers | Accepted |
| [0002](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7321f7119c41b3e24b7ab1e288b82a54cc3c86d0/docs/adr/0002-target-probability.md) | Preserve the terminal target estimate | Accepted |
| [0003](0003-snapshot-views.md) | Derive reports from one account snapshot | Accepted |
| [0004](0004-monetary-values.md) | Preserve monetary units through conversion and export | Accepted |
| [0005](0005-test-boundaries.md) | Separate offline checks from broker access | Accepted |
| [0006](0006-session-settings.md) | Scope settings and authentication to a session | Accepted |
| [0007](0007-public-contracts.md) | Version public behavior and document replacements | Accepted |
| [0008](0008-broker-facade.md) | Open a T-Invest session and read a portfolio through a public facade | Accepted |
| [0010](0010-critical-risk-evidence.md) | Withhold fuzzy risk scores when critical evidence is unreliable | Accepted |
| [0015](0015-currency-rounding.md) | Round monetary results by currency and reconcile NAV independently | Accepted |
| [0016](0016-broker-reconciliation.md) | Separate broker account facts from analytics and risk decisions | Accepted |

[ADR 0014](0014-reference-provider.md) · Evaluate OANDA Practice as the second portfolio connector · **Proposed**

The [architecture issue](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/168) records acceptance of 0001 and 0002. Their links and the [original brief](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7321f7119c41b3e24b7ab1e288b82a54cc3c86d0/docs/architecture.md) preserve the reviewed versions from [PR #277](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/277).

[PR #361](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/361) records the project owner’s acceptance of 0003 through 0007. The [owner decision in #200](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/200#issuecomment-7713175325) makes the first usable facade mandatory for 2.0.

ADR 0009 is reserved by the proposed bond-yield decision in [PR #409](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/409). The [owner decision in #394](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/394#issuecomment-7727323669) accepts ADR 0010's fail-closed public risk boundary while leaving the model and weights under research.

[ADR 0011](0011-account-discovery.md) proposes the pre-session account selection boundary for [#422](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/422). It extends the public facade in ADR 0008.

## Record a decision

Use the next number and a short filename. Start with **Proposed**. In English, describe the context, decision and consequences in one or two screens. Identify a trade-off and link the responsible issue and evidence. Record **Accepted** after owner agreement. If a later decision replaces it, mark the earlier record **Superseded** and link both directions. Keep implementation details, tests and sanitized results with their issues and pull requests.

[Issue #194](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/194) holds the audit baseline and reconciliation by original finding number. Keep the revision, status, evidence and follow-up issue there. Acceptance of an ADR and verification of a released implementation are separate events.

## Pending financial decision

[0009 · Price dated bond payments at settlement](0009-bond-yields.md) · Proposed for [bond pricing](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/383). [PR #361](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/361) holds ADR 0008.
