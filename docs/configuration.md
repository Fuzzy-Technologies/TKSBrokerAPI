# Connector configuration and diagnostics

The 2.x connector factory receives a session configuration for one account, environment and endpoint. It also receives settings and a separate credential hook. Neither module imports the legacy logger.

`Settings.Resolve(config, environ=env, overrides=options)` applies these layers in increasing priority.

1. Defaults use a 15-second timeout and informational diagnostics on standard error. There is no default account or log file.
2. The application supplies a mapping of declared settings.
3. The caller can supply `TKS_ACCOUNT_ID` and `TKS_LOG_LEVEL` in an environment mapping. Empty entries are ignored. The library never reads the process environment implicitly.
4. Explicit Python or CLI options win. Omit unspecified options. An explicit `account_id=None` clears the account.

`settings.Update(changes)` returns a new validated instance. Unknown names reject the entire update. The account ID and log path are omitted from its representation.

## Provider selection

`SelectConnector(provider, environment)` from `tksbrokerapi.connectors.discovery` requires both values and returns a structured selection with the exact environment, capability groups and operation names declared by the installed adapter. `AvailableConnectors()` returns immutable local descriptors. Neither call resolves credentials, opens a session or contacts a provider.

The one-shot CLI exposes the same local declarations as JSON. It never reads stdin:

```bash
tksbrokerapi --connectors
tksbrokerapi --connectors --provider t-invest --sandbox
```

The second command reports the selected `sandbox` environment. Invalid and repeated provider selectors are usage errors rather than prompts or fallbacks. Existing legacy commands still use T-Invest when `--provider` is omitted; pass `--provider t-invest` to select it explicitly.

Keep provider-owned options in `ProviderSettings` namespaces. `Namespace("memory")` returns only a recursively read-only `memory` mapping and cannot expose options stored under `t-invest`. Configuration values are restricted to plain JSON-shaped dictionaries, arrays and scalar values; dictionaries become read-only mappings and arrays become tuples. Arbitrary objects and mapping subclasses are rejected without invoking their copy or representation hooks. The container representation lists provider IDs but never values. Authentication remains separate, so discovery output cannot include tokens.

## Account discovery

The public `TInvest` facade takes an explicit token and sandbox flag. It prefers `accountId`, then `TKS_ACCOUNT_ID` in a mapping supplied as `environ=env`. It never reads the process environment. Omit both selectors for token-only discovery. Unlike an omitted key, an empty or padded selector is an error. On the first read even an explicit ID must match an accessible open account in the chosen environment. If the ID is stale the read stops.

For classic one-shot reports the equivalent order is `--account-id`, process `TKS_ACCOUNT_ID`, then token-only discovery. The following synthetic examples show selection output for `tksbrokerapi --sandbox --overview` when neither selector is set. Both read-only and full access count. No command reads stdin.

| Accessible open accounts | stderr | stdout |
| --- | --- | --- |
| Zero | `No accessible open account matches the request.` | No report |
| One | `Auto-selected account ***101. Only one open account is accessible with this token.` | Normal report output |
| Several | `Multiple accounts are accessible. Run --accounts and specify --account-id or TKS_ACCOUNT_ID.` | No report |

Use `--accounts` to list accounts without selecting one. Duplicate IDs, incomplete pages and provider failures return an unverified result. A failed selection exits with status 255. See the [migration guide](migration.md) and [ADR 0011](adr/0011-account-discovery.md).

## Credentials

`Authentication.TInvest(config, token=token, environ=env)` uses `TKS_API_TOKEN` only when `token` is omitted or `None`. Unlike the legacy client, an explicit empty token fails without switching credentials. Other providers supply `Authentication(config, provider, resolve)`, where the callable returns private HTTP headers. Call `auth.Headers(config)` inside the transport factory for the exact session that created the hook. A different configuration requires a fresh hook, even for an equal account. Keep these headers out of settings, exceptions and reports.

## Host integration

```python
from pathlib import Path

from tksbrokerapi.configuration import Settings
from tksbrokerapi.diagnostics import Diagnostics, RequestFailure

settings = Settings(log_level="debug", log_file=Path("connector.log"))

with Diagnostics(settings) as diagnostics:
    try:
        snapshot = diagnostics.Call(read_portfolio)

    except RequestFailure as error:
        report = error.Report()
```

Here `read_portfolio` is the application's bound operation. Place this boundary **outside** retry, reconciliation and provider error handling. It converts failures to a safe public error. Only the local correlation UUID and an available HTTP status enter the diagnostic report. The API accepts no raw log messages, URLs, request bodies, response bodies or exception text. The application remains responsible for any additional output it creates.

`quiet` silences both destinations. `info` records outcomes. `debug` also records request starts. Pass `stream=` to borrow a host stream instead of standard error. File output is opt-in and independent of report exports. Defaults are 5 MiB, four backups and a 64-event file buffer. A full buffer, an error, `Flush()` or `Close()` drains pending records. Closing rejects new calls and waits for admitted operations to finish. A close inside a callback defers cleanup to the last returning call. The borrowed stream stays open.
