# ADR 0011 · Select an accessible account before binding the session

**Proposed** · [Owner decision](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/200#issuecomment-7728059456) · [Acceptance cases](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/422)

## Context

An application may know the credential and environment before it knows the account. A token can expose one of several accounts belonging to its owner. Creating a temporary account reference to discover the real one would break the [session boundary](0006-session-settings.md).

## Decision

Extend [ADR 0008](0008-broker-facade.md). Opening the client context fixes its provider, environment, endpoint and credential without performing I/O. On the first portfolio read, fetch the complete directory with that credential and endpoint. The adapter records stable IDs, open status, effective access, optional display names, observation time, source and completeness. The provider-neutral resolver verifies the whole snapshot before selecting anything.

Validate a requested native ID, preferring the explicit argument over configuration. Never substitute another account. With neither, count open accounts accessible to the token, including read-only access. Select exactly one and expose a masked notice. Return unavailable for zero, selection required for several and unverified for incomplete, contradictory or malformed evidence. Names and aliases cannot determine the binding.

Only success creates the immutable `AccountRef` binding in `SessionConfig`. Reuse the same transport and decision until context exit, including a failed selection. Open a new context to retry discovery. No process-wide directory cache, prompt or implicit change of environment is allowed.

## Consequences

Even a known ID needs an extra request. A directory outage blocks the read. This prevents a stale ID or partial response from routing a report to the wrong account. Selection grants no trading authority and preserves the [separate acceptance boundary](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183).

Python exposes `AccountSelection`. One-shot reports send notices and errors to stderr. [Structured command results](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/319), the [interactive shell](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/320) and [workspace](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/324) can consume these outcomes in 2.3. Prompting and persistent context belong there.
