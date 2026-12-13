# Owning a connector session

Use `tksbrokerapi.client.BrokerClient` to decide when the application acquires a session, refreshes the instrument catalogue and releases the connection. Creating a client only stores its callbacks. Reading a portfolio does not require a catalogue refresh or create report files.

The factory owns configuration and authentication. Bind the account, environment and endpoint once when constructing the factory. For a T-Invest portfolio connector, the factory can be `lambda: OpenTInvestPortfolio(config, open_transport)`. The client needs no copy of these settings.

```python
from tksbrokerapi.client import BrokerClient


def ReadPortfolio(open_session, read_portfolio):
    """Run a bound portfolio operation and release the session before returning."""

    with BrokerClient(open_session) as client:
        return client.Invoke(read_portfolio, None)
```

Pass the connector's `READ_PORTFOLIO` key as `read_portfolio`. Entering the context calls `Connect()`. An explicit `Connect()` is also supported and reuses an open session. A failed factory must release any resources it acquired before failing. The caller decides whether to try connecting again.

For a catalogue, supply `load_instruments=lambda session, force: cache.Load(lambda: fetch(session), force=force)`. Only `LoadInstruments()` or `LoadInstruments(force=True)` invokes this callback. The returned dictionary is a private snapshot. Scope the cache to the provider and environment.

- A client serializes its synchronous operations. Separate clients can run concurrently. Requests, targets and output paths stay with the caller.
- The client never retries an operation. Closing stops admission, drains any active call and releases the session once. A closed client cannot reconnect. A callback can request deferred closure without losing its result. Check `CleanupFailed` if deferred cleanup fails.
- Host code controls diagnostics and exports around these calls. Importing the client does not import the legacy logger or chart package. The 1.x `TinkoffBrokerServer` path retains its existing initialization behavior.
