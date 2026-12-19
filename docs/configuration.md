# Connector configuration and diagnostics

The 2.x connector factory receives a session configuration for one account, environment and endpoint. It also receives settings and a separate credential hook. Neither module imports the legacy logger.

`Settings.Resolve(config, environ=env, overrides=options)` applies these layers in increasing priority.

1. Defaults use a 15-second timeout and informational diagnostics on standard error. There is no default account or log file.
2. The application supplies a mapping of declared settings.
3. The caller can supply `TKS_ACCOUNT_ID` and `TKS_LOG_LEVEL` in an environment mapping. Empty entries are ignored. `Settings.Resolve` never reads the process environment implicitly.
4. Explicit Python or CLI options win. Omit unspecified options. An explicit `account_id=None` clears the account.

`settings.Update(changes)` returns a new validated instance. Unknown names reject the entire update. The account ID and log path are omitted from its representation.

## Provider selection

`SelectConnector(provider, environment)` from `tksbrokerapi.connectors.discovery` requires both values and returns a structured selection with the exact environment, capability groups and operation names declared by the installed adapter. `AvailableConnectors()` returns immutable local descriptors. Neither call resolves credentials, opens a session or contacts a provider.

The installed T-Invest connector factories expose bond and option details, portfolio reads, trading schedules and stream operations. These profiles cover low-level connector bindings only. The public `TInvest` client also provides account management, transaction history and order controls. Discovery leaves account permissions unknown. Each session still has to support the requested operation. The stream transport determines which channels it can deliver.

The one-shot CLI prints the same local declarations as JSON without reading stdin or resolving credentials, including when you request a log.

```bash
tksbrokerapi --connectors
tksbrokerapi --connectors --sandbox
tksbrokerapi --connectors --provider t-invest
tksbrokerapi --connectors --provider t-invest --sandbox
```

The first two commands list both `live` and `sandbox` for T-Invest. Without `--provider`, adding `--sandbox` leaves the directory unchanged. The third command selects only `live` and the fourth selects only `sandbox`.

Use `--connectors` once per invocation and keep it separate from other commands. A conflicting command or an unknown or repeated provider produces one `2 PLATFORM_USAGE` diagnostic on stderr and leaves stdout empty. Even with `--verbosity 10`, a successful discovery writes only JSON to stdout. Use `--log-file PATH` for debug records. Legacy commands default to T-Invest when you omit `--provider`.

Keep provider-owned options in `ProviderSettings` namespaces. `Namespace("memory")` returns only a recursively read-only `memory` mapping and cannot expose options stored under `t-invest`. Configuration values are restricted to plain JSON-shaped dictionaries, arrays and scalar values; dictionaries become read-only mappings and arrays become tuples. Arbitrary objects and mapping subclasses are rejected without invoking their copy or representation hooks. The container representation lists provider IDs but never values. Authentication remains separate, so discovery output cannot include tokens.

## Offline operation guide

Use `tksbrokerapi guide --provider t-invest --sandbox --text` for a compact directory. Add a task such as `portfolio` or its operation `read_portfolio` for the signature, defaults, result fields, units, errors and sample code. Omit `--text` for JSON. Select exactly one of `--sandbox` and `--live`. Looking up a topic never runs its example.

```python
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.guide import GuideStatus, OperationIndex

guide = OperationIndex("t-invest", Environment.SANDBOX, "portfolio")
assert guide["status"] is GuideStatus.AVAILABLE
assert guide["entries"][0]["result_fields"] == ["account", "observed_at", "positions"]
```

Schema 1 includes the installed package version. Connector entries describe the selected factory bindings. Separate local and facade examples have `connector_support: null`. A null `cli` means there is no direct one-shot equivalent. A portfolio report can include extra reads and calculations. Account permissions always remain `unknown`.

Read `status` even on exit 0. A well-formed query can return `unsupported` for a known operation without a binding, `unknown_operation` for a topic outside the guide, or `unknown_provider` for an uninstalled connector. Invalid command syntax exits 2. No lookup tries a different environment.

Only the `valuation` example runs independently of a session. Other examples use an existing connector session or an explicit account ID and T-Invest credentials. Treat `sandbox_mutation` and `live_order_submission` as writes. Use a fresh request UUID for a new order and reconcile an unresolved receipt with that same ID before any further action.

## Account discovery

The public `TInvest` facade requires an explicit `sandbox` flag. It prefers `accountId`, then `TKS_ACCOUNT_ID` in a mapping supplied as `environ=env`. It does not import an account ID from the process automatically. Omit both selectors for token-only discovery. Unlike an omitted key, an empty or padded selector is an error. On the first read even an explicit ID must match an accessible open account in the chosen environment. If the ID is stale the read stops.

For `TinkoffBrokerServer`, a nonempty `accountId` takes precedence over `TKS_ACCOUNT_ID`. The client reads this variable from the supplied `environ` mapping or, when omitted, from the process environment.

For classic one-shot reports the equivalent order is `--account-id`, process `TKS_ACCOUNT_ID`, then token-only discovery. The following synthetic examples show selection output for `tksbrokerapi --sandbox --overview` when neither selector is set. Both read-only and full access count. No command reads stdin.

| Accessible open accounts | stderr | stdout |
| --- | --- | --- |
| Zero | `No accessible open account matches the request.` | No report |
| One | `Auto-selected account ***101. Only one open account is accessible with this token.` | Normal report output |
| Several | `Multiple accounts are accessible. Run --accounts and specify --account-id or TKS_ACCOUNT_ID.` | No report |

Use `--accounts` to list accounts without selecting one. Duplicate IDs, incomplete pages and provider failures return an unverified result. An invalid local selection returns `6`. A failed directory read returns a [connector status](exit-codes.md). See the [migration guide](migration.md) and [ADR 0011](adr/0011-account-discovery.md).

## Credentials

Choose the environment first. The CLI and `TinkoffBrokerServer` default to live. `TInvest` requires `sandbox=True` or `sandbox=False`. `Authentication.TInvest` uses the session environment. Setting a variable never selects a mode.

| Environment | CLI                 | Default token source |
| ----------- | ------------------- | -------------------- |
| Sandbox     | `--sandbox`         | `TKS_SANDBOX_TOKEN`  |
| Live        | No `--sandbox` flag | `TKS_API_TOKEN`      |

Omit the token or pass Python `None` to use the default source. A Python `environ` mapping replaces the process environment for token lookup, even if the mapping is empty. A valid explicit `token=` or `--token` takes precedence for that invocation.

Tokens must be nonempty strings of printable ASCII characters without spaces. Missing or malformed values fail before the first request. No client swaps the variables or retries with another credential. See [sandbox migration](migration.md#sandbox-credentials).

Other providers supply `Authentication(config, provider, resolve)`, where the callable returns private HTTP headers. Call `auth.Headers(config)` inside the transport factory for the exact session that created the hook. A different configuration requires a fresh hook, even for an equal account. Keep these headers out of settings, exceptions and reports.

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
