# ADR 0006 · Scope settings and authentication to a session

**Proposed** · [Configuration and diagnostics](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/199)

## Context

Multiple clients can share one interpreter. Global streams, unrestricted attribute updates or credentials reused across endpoints can make one client's behavior depend on another.

## Decision

Resolve declared settings in increasing priority from defaults, application configuration, explicitly supplied environment values and explicit call options. Validate updates as a whole. Obtain authentication material through a provider hook bound to the selected session. A missing credential or failed login must never switch environments.

Let the host control diagnostics. Use standard error by default. Keep rotated files opt-in and separate from report exports. Preserve safe status and correlation fields while excluding headers, raw responses and exception text.

## Consequences

A new scope requires fresh authentication. Redaction limits remote debugging detail. Buffered destinations need bounded capacity and a final flush. See [configuration tests](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/301) and [client lifecycle](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/170).
