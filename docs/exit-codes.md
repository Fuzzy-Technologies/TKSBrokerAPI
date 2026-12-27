# CLI exit codes in 2.0

[Русский](ru/exit-codes.md) · [Migration](migration.md)

Capture the integer immediately after the command. A failure diagnostic on stderr starts with the number and symbol shown here. Only `0` means success. Local errors use `1–59`, integrations use `60–119`. Only the entries below are assigned. Keep `120–255` available for the runtime, shell and container launcher. Handle unknown statuses separately.

Before dispatch, an off-grid price returns `2`. Check the tick in the request units. Bond limits use clean money per bond. Bond stops and futures prices use points. A disabled side, a disabled order type or an unavailable lot size returns `6`. Check BUY or SELL availability for the primary and protective orders. An unresolved write still returns `64`. Never replay it.

A logging error alone cannot tell you whether the broker received an order. If an earlier build printed `UnicodeEncodeError` on Windows, check the original order, position and active stops before taking further action. Redirected CP1251 output now keeps confirmation text and IDs even when it cannot display the icons.

| Code | Symbol | Source | Command | Example | Next action | Retry |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `OK` | Command | `--buy` | Accepted, unfilled | Check execution separately | No replay |
| 1 | `PLATFORM_ERROR` | Platform | `--list` | Unexpected exception | Inspect diagnostics | Manual |
| 2 | `PLATFORM_USAGE` | Arguments | `--buy 0` | Invalid lots | Fix arguments | After correction |
| 5 | `PLATFORM_CREDENTIALS_MISSING` | Configuration | `--accounts` | Unset token | Check the selected environment | After correction |
| 6 | `PLATFORM_CONTEXT_INVALID` | Configuration | `--deals` | Several accounts | Select an explicit ID | After selection |
| 8 | `PLATFORM_INVALID_DATA` | Input | `overview` | Malformed snapshot | Verify schema and data | After correction |
| 9 | `PLATFORM_IO_ERROR` | File or stream | `overview` | File unavailable | Fix the path or output | Only repeat the report |
| 10 | `PLATFORM_PARTIAL` | Local steps | `--close-orders` | Some targets absent | Check each order | No batch replay |
| 60 | `CONNECTOR_ERROR` | Connector | `--overview` | Unexpected HTTP status | Check service and setup | Manual |
| 61 | `CONNECTOR_NETWORK_ERROR` | Network | `--deals` | Connection failed | Check connectivity | Safe reads only |
| 63 | `BROKER_REJECTED` | Broker | `--buy` | Definitive refusal | Review request | No automatic retry |
| 64 | `CONNECTOR_WRITE_UNRESOLVED` | Write | `--buy` | Lost receipt | Reconcile by read-only lookup | Never replay automatically |
| 65 | `BROKER_ACCESS_DENIED` | Broker | `--accounts` | HTTP 403 | Check permissions | After correction |
| 67 | `CONNECTOR_TIMEOUT` | Transport | `--limits` | Read deadline exceeded | Check service health | Back off on safe reads |
| 68 | `CONNECTOR_INVALID_RESPONSE` | Protocol | `--overview` | Duplicate accounts | Verify provider evidence | Safe reads only |
| 69 | `BROKER_RATE_LIMITED` | Broker | `--deals` | HTTP 429 | Respect provider delay | Deferred reads only |
| 70 | `CONNECTOR_PARTIAL` | External steps | `--buy` | Incomplete execution evidence or protection | Inspect confirmed fills and stops | No batch replay |
| 71 | `BROKER_UNAVAILABLE` | Broker | `--overview` | HTTP 503 | Check service status | Deferred reads only |

A valid empty read, help and version return zero. Submission success confirms acceptance only. A partial fill alone does not mean a failed batch. An unresolved write takes priority over subsequent errors. Never submit again based solely on a status. Verify the affected account, request and broker state first. A failed export cannot undo a confirmed trade.

For a classic market or limit submission, an initial connection timeout returns `67`. A complete HTTP 401 or 403 denial returns `65`, and a complete HTTP 429 denial returns `69`. An interrupted reply, malformed body or conflicting order evidence leaves the result unresolved (`64`).

For a classic `--buy`, `--sell` or `--trade` without TP or SL, a matching `FILL` with an explicit executed count equal to the requested lots returns `0` and leaves the client active. For example, a one-lot buy with `lotsExecuted="1"` needs no extra lookup. `PostOrderResponse` has no `stages` field. The withdrawn 2.0.380 build could return `70` in this case even though the order filled.

With TP or SL, the client can read the original exchange order through `GetOrderState` to check the fills before sending protection. On `64` or `70`, stop the sequence. Check that order, the position and active stops in the same account and environment. Never repeat the original entry based on its exit code. See [protection rules](order-prices.md#choose-how-to-handle-missing-fill-details).

A reply that reuses a broker order ID already associated with another submission on the same client is unresolved (`64`), including a reply that reports rejection. A full-fill reply without `lotsExecuted` leaves execution evidence incomplete (`70`). A partial-fill reply without the count leaves the write unresolved (`64`). Both missing-count replies pause the client before any protection can be sent.

For an ambiguous ticker or FIGI, check the candidates and quote examples on stderr. Verify the class and currency, then use `--uid` with the instrument UID. Use the exit status for automation. The CLI never waits for keyboard input.

For instrument reports, `8` means no target could be selected. With `10`, the report contains the resolved targets and stderr names the omissions. An invalid provider response can give `68` or, for a partial report, `70`. A known instrument with no quotes or coupon events can still return `0` with an explicit empty result. A previous file can remain in place. Its existence alone never confirms a refresh.

## Update a 1.6 wrapper

Replace checks for `1` or `255` with a nonzero check and explicit handling for recoverable cases. A classic rejection formerly reported as `1` now returns `63`, while an inconclusive receipt formerly reported as `1` or `255` returns `64`. A malformed search in Python returns `2` instead of `255`. A log or snapshot file error formerly reported as `2` returns `9`. A malformed snapshot returns `8`. Account selection formerly used `255`. Use `6` for local selection, or the specific connector code for failed discovery.

A close request for named positions formerly returned `0` when it skipped missing targets. It now returns `6` when all targets are missing, or `10` when at least one close request is accepted and another target is missing. A named position with no available lots also counts as an unavailable target. Inconsistent position data gives `68`, or `70` alongside a confirmed close. A repeated cancellation ID gives `2` before the command reads or cancels any orders. An unresolved write stops the sequence with `64`. A close accepted but still awaiting execution stops a multi-position sequence with `70` if another close remains. An invalid `--close-all` scope returns `2` before dispatch.

For the sandbox account draft, replace rejection code `3` with `63`, unresolved outcome `4` with `64` and missing credential `255` with `5`. Codes `3` and `4` remain unassigned. HTTP 401 and 403 return `65` and HTTP 429 returns `69` for both discovery and a refused mutation. An interrupted denial or a refusal with conflicting execution evidence leaves a write unresolved (`64`). A definite business refusal returns `63`. A timeout before submission returns `67`. A timeout awaiting the receipt or required confirmation returns `64`.

These offline examples use an absent file and expect `9`.

```bash
status=0
tksbrokerapi overview missing.json || status=$?
printf '%s\n' "$status"
```

```powershell
tksbrokerapi overview missing.json
$status = $LASTEXITCODE
Write-Output $status
```

```python
import subprocess

result = subprocess.run(["tksbrokerapi", "overview", "missing.json"], capture_output=True)
status = result.returncode
assert status == 9, "Expected an absent file"
```

The same contract covers `python -m tksbrokerapi`, `python -m tksbrokerapi.TKSBrokerAPI`, the offline `python -m tksbrokerapi.overview` entry and the container command. Python `Main(**kwargs)` returns the integer. SDK methods retain typed results and exceptions. Interactive commands keep separate session state. The history scheduler reports each cycle in its log and continues after individual failures. Ctrl+C stops the scheduler normally with zero. Other commands propagate interruption. An external kill may replace the status entirely.
