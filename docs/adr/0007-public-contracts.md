# ADR 0007 · Version public behavior and document replacements

**Proposed** · [Compatibility policy](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/196) · [Migration guide](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/197)

## Context

A valid import or accepted CLI flag can conceal changes to units, credentials, outputs or side effects. An unchanged file extension can also conceal a different machine-readable schema.

## Decision

Use the [1.6.287 inventory](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/281) as the migration baseline. Preserve supported import paths, entry points and CLI aliases. Record intentional 2.0 changes with their old behavior, new behavior and a runnable replacement.

Within 2.x, use patch releases for compatible fixes and minor releases for compatible additions. Announce deprecations before removal in a major release. Version [serialized contracts](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/255) independently. Verify the supported [runtime matrix](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/185) against built distributions.

## Consequences

Compatibility checks cover behavior and units alongside names. Keep a shim only when it preserves the documented meaning. An unsafe legacy default needs explicit migration guidance.
