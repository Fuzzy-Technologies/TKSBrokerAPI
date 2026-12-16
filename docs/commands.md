# Share command descriptions and outcomes

The command registry gives Python, tokenized batch callers and in-memory hosts
one immutable description and validation path. It performs no connector
construction, output, prompt, process exit or signal handling. Hosts supply
application query functions that return existing `Projection` values.

```pycon
>>> from tksbrokerapi.command_registry import QueryCommandRegistry
>>> from tksbrokerapi.connectors.contract import Capability
>>> from tksbrokerapi.projections import Projection
>>> calls = []
>>> def Overview():
...     """Return one already normalized account view."""
...
...     calls.append(("overview", ()))
...     return Projection("overview", {"account": "fixture"})
>>> def Deals(days):
...     """Return one already normalized history view."""
...
...     calls.append(("deals", days))
...     return Projection("deals", {"days": days})
>>> commands = QueryCommandRegistry(Overview, Deals)
>>> result = commands.DispatchText("deals 30", (Capability.ACCOUNTS,))
>>> result.status.value, result.invocation.arguments, result.result.data
('ok', mappingproxy({'days': 30}), mappingproxy({'days': 30}))
>>> calls
[('deals', 30)]

```

`overview`, `--overview` and `-o` require `Capability.PORTFOLIO` and return an
`overview` projection. `deals`, `--deals` and `-d` require the account-scoped
capability and one positive lookback from 1 through 3,650 days. The current
T-Invest connector discovery does not advertise an account-history operation,
so a host using only that exact profile must return `unavailable` for `deals`.
The registry does not infer support from a legacy method.

Unknown names, malformed arguments and missing capabilities do not call a
handler. An application exception becomes a sanitized `failed` outcome, and a
later command can still run. Canonical names and aliases are case-sensitive;
registration refuses every collision. Invocation arguments are detached and
validated again so constructing a public value directly cannot bypass parsing.

## Classic CLI boundary

`RunCommandCLI` is exported by `tksbrokerapi.TKSBrokerAPI` for the classic
process adapter. Pass the same registry tokens and discovered capabilities,
plus an explicit projection renderer. A successful request writes only the
rendered projection to stdout and returns `0`. Invalid syntax writes the
sanitized registry error to stderr and returns the established usage status
`2`. Unavailable capabilities, application failures and renderer failures use
the classic command-failure status `255`. The adapter never prints both a
result and an error.

Rendering and stream selection remain outside the registry. A redirected CLI
therefore receives the same typed result as Python, batch and in-memory hosts,
while a terminal host may select its own styling. `KeyboardInterrupt` and
`SystemExit` propagate so the process host retains signal policy. The adapter
does not construct a connector, inspect an account, prompt or submit an order.

The current T-Invest profile admits `overview` through `PORTFOLIO` but still
withholds `deals`: profile discovery does not declare an account-history
operation.

## Offline query handlers

`OfflineQueryCommandRegistry` in `tksbrokerapi.query_commands` accepts two
caller-owned normalized sources. The overview source returns one snapshot for
the existing `QueryOverview` service. The deals source accepts the validated
lookback integer and returns normalized `Deal` rows for the existing
`QueryDeals` service. Factory construction and rejected capability admission
do not read either source. An admitted request reads its selected source once;
the application service returns the same immutable `Projection` used by
Python, batch, in-memory and CLI hosts.

This factory supports saved or in-memory data without choosing a connector,
credential, account or file. It deliberately does not redirect the classic
`Main`/`ParseArgs` `--overview` and `--deals` flags: those paths currently own
legacy live-client construction and legacy report formats, while the separate
`overview SNAPSHOT` command has a required path argument. Replacing either
contract would require an explicit source and migration decision. Real
connector-backed handlers and future shell and terminal adapters therefore
remain outside this slice.
