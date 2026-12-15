# Connector configuration and diagnostics

The 2.x connector factory receives a session configuration for one account, environment and endpoint. It also receives settings and a separate credential hook. Neither module imports the legacy logger.

`Settings.Resolve(config, environ=env, overrides=options)` applies these layers in increasing priority.

1. Defaults use a 15-second timeout and informational diagnostics on standard error. There is no default account or log file.
2. The application supplies a mapping of declared settings.
3. The caller can supply `TKS_ACCOUNT_ID` and `TKS_LOG_LEVEL` in an environment mapping. Empty entries are ignored. The library never reads the process environment implicitly.
4. Explicit Python or CLI options win. Omit unspecified options. An explicit `account_id=None` clears the account.

`settings.Update(changes)` returns a new validated instance. Unknown names reject the entire update. The account ID and log path are omitted from its representation.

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
