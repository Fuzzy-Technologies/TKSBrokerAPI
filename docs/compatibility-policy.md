# TKSBrokerAPI compatibility policy

Use the [1.6.287 inventory](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/195) to review the transition to 2.0. Preserve the public `tksbrokerapi.TKSBrokerAPI` and `tksbrokerapi.TradeRoutines` import paths, supported entry points and CLI aliases. Document each deliberate 2.0 break and its replacement in the [migration guide](migration.md) tracked by [issue #197](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/197).

## Public behavior

| Surface | What callers can rely on |
| --- | --- |
| Python | Documented imports, signatures, subclass hooks, return types, errors, units and side effects |
| CLI | Commands, aliases, defaults, exit codes and machine-readable stdout |
| Configuration | Keys, environment variables, precedence, credential scope and account selection |
| Serialized data | Schema version, field meaning, types, units, precision, timestamps and missing values |

Apply the same rules to documented provider capabilities and extensions. Internal helpers, raw broker payloads and visual layout are outside this contract. A provider change that affects public behavior still needs a migration note.

## Release decisions

Use semantic versioning from 2.0.0 onward. Apply the highest required increment across all changes. Use these labels in both [release notes](../CHANGELOG.md) and migration guidance.

| Label | Release | Example |
| --- | --- | --- |
| Compatible | Patch for a fix that restores documented behavior | Correct a rendering error while preserving exported amounts. |
| Compatible | Minor for an optional addition | Add an opt-in report format and keep the existing default. |
| Deprecated | Minor for the first notice | Keep an old spelling working while recommending its replacement. |
| Breaking | Major for any incompatible change | Change a quantity from lots to units, remove an alias or change the default account. |

Version serialized schemas independently. Give incompatible data a new schema version. An opt-in schema can ship in a minor release while the existing default and readers remain supported. Changing the default incompatibly or dropping a supported reader requires a major release.

## Deprecation and migration

1. Introduce and test the replacement. Announce the affected contract, first deprecated version and earliest removal version. Warn on use through Python `DeprecationWarning` or CLI stderr. Keep machine output clean.
2. Keep the old behavior working throughout the current major series. For example, an option deprecated in 2.1.0 remains usable through all later 2.x releases. The earliest removal is 3.0.0.
3. Keep a compatibility shim only when it preserves meaning, precision and side effects. If translation would guess an account, unit or trading intent, require an explicit choice in the new major version.
4. Before release, record the old and new behavior, affected versions, replacement, runnable before-and-after example and expected result for each breaking change. Link the matching migration entry from the release notes. Check both versions against the same controlled inputs.

For an offline alias check, compare `python -m tksbrokerapi.TKSBrokerAPI -h` and `python -m tksbrokerapi.TKSBrokerAPI --help` in the same installation. Both must show the same help and exit successfully without credentials.
