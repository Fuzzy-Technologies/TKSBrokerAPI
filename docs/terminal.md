# Use the interactive terminal

[Русский](ru/terminal.md) · [2.3 milestone](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestone/12)

Use a combined development build containing the [command](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/503), [workspace](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/501) and panels below. Check `shell --help` for the modes in your build. The 1.x CLI and earlier 2.x wheels do not include this preview.

## Start offline

Install the candidate wheel in a fresh Python 3.14 or 3.15 environment. Run these commands in a real terminal with at least 80 columns and 24 lines. Demo mode needs no account, token or optional UI package.

```console
tksbrokerapi shell --help
tksbrokerapi shell --demo
```

Look for `DEMO | SANDBOX`, a masked synthetic account and `READ ONLY`. The simulated token's full rights cannot enable trading. The workspace stays disconnected. Account aliases and real broker sessions are unavailable here. The data in the independent examples do not describe one reconciled portfolio.

A single `tks>` prompt stays at the bottom. Type a command and press Enter. The screen refreshes in place on input and resize, with no background market connection. Press F1 for help and Esc to clear the draft or go back.

With an empty prompt, Tab cycles views. With text, Tab completes a command. Try typing `de`, pressing Tab and then Enter. Up and Down recall successful navigation commands or move the selection in a panel. Ctrl+R searches the session history. Press Enter to copy a match for editing, then Enter again to run it. Right accepts a muted suggestion in color mode.

Use `tksbrokerapi shell --demo --line` for the plain scrolling interface. It also starts automatically on basic terminals. In line mode, type the names of navigation commands and press Enter. No full-screen keys are required.

| Try in order | What to look for |
| --- | --- |
| `help`, `overview`, `depth`, `orders`, `history`, `back` | Two AAA units worth 200 RUB, top of book, empty orders, an example fill and the previous view. Shortcuts are `?`, `1`, `2`, `3`, `4` and `esc`. |
| `:` | Open the palette. In full-screen mode press Down, then Enter to copy a command. Press Esc to clear it. |
| [`chart`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/504), `home`, `l`, `+`, `i`, `r` | Inspect candles, move right, zoom, switch the overlay and reset. B/S mark fills and ? marks a gap. SMA2 needs two consecutive bars. |
| [`monitor`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/508), `pause`, `refresh`, `resume`, `refresh`, `refresh` | The bid starts at 99 RUB. Resume shows 100, a gap marks the retained quote STALE, then a fresh bid of 102 appears. POLL is simulated. Zero reserved and unavailable (n/a) are distinct. |
| [`reports`](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/506), `show calendar`, `show operations`, `show positions` | See the BBB coupon, unavailable fee and reserved quantity. Also try `show orders`, `show allocation` and `show report`. |
| `exit` | End the session. EOF also exits. Ctrl+C interrupts with status 130. |

`history` displays synthetic transactions. The full-screen editor keeps a bounded list of recognized commands in memory for this session only. Your terminal may retain its own input. Never paste secrets. Restart the demo to reset its state.

## Choose a profile

Use `2n`, `3n` or `4n` instead of a number to enter a replacement token even if the corresponding variable is set. To disambiguate a favorite by venue, use `fav SBER:TQBR` or select a result under Search.

```console
tksbrokerapi shell
```

The profile picker runs outside the full-screen workspace. Type a number and press Enter. Press Enter at the empty prompt to quit. In an open session, `mode` returns to the picker when it is safe to leave. Check the environment, masked account and effective permissions in the header after every change.

| Profile | Token | Account | Effect |
| --- | --- | --- | --- |
| 1 · DEMO | None | Synthetic | Offline sample data |
| 2 · READ ONLY | `TKS_READONLY_TOKEN` | `TKS_ACCOUNT_ID` required | Read a real account |
| 3 · SANDBOX | `TKS_SANDBOX_TOKEN` | `TKS_SANDBOX_ACCOUNT_ID` optional | Practice with virtual funds |
| 4 · LIVE | `TKS_TRADING_TOKEN` | `TKS_ACCOUNT_ID` required | **Orders can use real money** |

Each profile reads only its own token. The picker hides input when asking for a missing token or required account ID. Enter a token only in that prompt. Keep secrets and account identifiers out of commands, screenshots and logs.

By default, newly entered values last for one session. On Windows or WSL with Windows PowerShell available, the picker may offer to save a new token after verification. Press Enter for session-only use. Typing `SAVE` stores the token in the **Windows user environment**, including when initiated from WSL. **Other applications can read it.** This does not save account IDs or set Linux shell variables. Restart the Windows terminal or IDE after changing its inherited environment. In WSL, set the variables in Linux or explicitly forward them.

### Strict read-only launch

Use this shortcut only when you intend to contact T-Invest. It requires a VT terminal and both `TKS_READONLY_TOKEN` and `TKS_ACCOUNT_ID` in the launching environment. The token must expose exactly one open account with read-only access and its ID must match exactly. A trading token, a different account or extra accounts fail verification. There is no fallback to `TKS_API_TOKEN`. Redirection and `--line` are unsupported.

```console
tksbrokerapi shell --live-read-only
```

## Navigate connected views

Type the number or command and press Enter. F1 opens help. F2 toggles local time and UTC. F3 switches English and Russian. Set `NO_COLOR` before launch to disable color.

| Key | Command | What to check |
| --- | --- | --- |
| 1 | `overview` | Open P/L and return by position. Try `group`, `sort pnl`, `sort -pnl` for descending order and `figi`. |
| 2 | `depth` | Use Up or Down to select a ticker, then Enter to open its book. Or enter `depth TICKER`. Bond amounts exclude accrued interest. |
| 3 | `orders` | Inspect open orders and stops. |
| 4 | `history` | Review recent account operations. |
| 5 | `monitor` | Watch last trades. Δ% compares the last price with the previous daily close. Volume is in lots. |
| 6 | `allocation` | Use `allocation type`, `allocation currency` or `allocation positions`. Unreconciled weights are unavailable. |
| 7 | `account` | Check the active account and permissions. |
| 8 | `search` | Use `find TEXT` and manage session favorites with `fav TICKER` or `unfav TICKER`. |
| 9 | `calendar` | Inspect the payment calendar. |
| 0 | `trade` | Check the profile and review the ticket before any action. |

Portfolio P/L uses the broker's `expectedYield`. The return divides it by the absolute cost from average position price and quantity in the same currency. This is separate from the daily move in `monitor`. A dash means information is unavailable. A recent feed update may carry an older last trade.

For streaming, install the optional `terminal` extra (`websockets>=15,<17`) from a clean checkout of the same candidate.

```console
python -m pip install ".[terminal]"
```

The feed label distinguishes streaming for up to 30 non-currency instruments from polling about every 3 seconds. Portfolio data refresh about once a minute. Allow at least 5 seconds between manual `refresh` requests. Use `pause` to suspend the feed and account reads, then `resume` to reconnect.

## Review a ticket

Select an instrument first. Try `buy 1 market`, `sell 2 limit 100`, `sell 2 stop 97`, `sell 2 stop-limit 97 96` or `sell 2 take-profit 105`. Quantities are in lots. Use `grid buy 2 levels 100 99 97` for two lots at each of three prices and `split buy 11 4 limit 100` for parts of 4, 4 and 3 lots. These commands prepare a local preview. Leaving the ticket discards it.

**Simulation.** In the paper ticket, `confirm` runs a one-time simulation against a book snapshot. It never submits a broker order. `status` shows local results and `clear` discards the preview. Simulated stops remain staged. Paper transactions do not change the account portfolio.

**Sandbox or live.** Check the environment, account, instrument, side, lots, price and order type on every review.

| Action | Prepare for review |
| --- | --- |
| New ticket | `review` prepares one child order. Each subsequent child needs a fresh review. |
| Cancellation | Use `revoke N` for an order or `revoke stop N` for a stop. Match the displayed row number N to the instrument and remaining lots. |
| Replacement | `amend N LOTS PRICE` applies to an unfilled limit order. |

`abort` discards a pending review. Only `send CODE` authorizes that specific request. Use the displayed one-time code within 45 seconds. In LIVE this can affect real funds. If the result is uncertain, stop and use `reconcile` to check the original request. Check orders, stops and fills before taking further action. Never repeat a send after an uncertain response.

[Order recovery](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/510) uses synthetic adapters in tests. The [owner decision](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/511) permits implementation. Independent live-order acceptance is still unverified. Do not send real orders to test the terminal.

## Export from Python

Run once in an empty writable directory on a filesystem that supports hard links. Existing files are preserved. The report uses the same snapshot as the view. Choose console, Markdown, HTML, JSON, YAML, XML, CSV or XLSX by lowercase name. [Chart exports](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/509) support CSV or static HTML. The bounds are inclusive source indices, independent of zoom. Profit refers to the complete chart snapshot.

```python
from pathlib import Path

from tksbrokerapi.chart_export import ExportChart
from tksbrokerapi.terminal_chart import DemoChart
from tksbrokerapi.terminal_reports import DemoReports

reports = DemoReports()
reports.Select("calendar")
reports.Export("json", Path("calendar.json"))
ExportChart(DemoChart(), Path("range.csv"), first=14, last=28)
```

## Platforms and troubleshooting

| Offline demo | Qualification |
| --- | --- |
| Windows 11 ConPTY and Ubuntu 24.04 WSL2 PTY | [Full-screen and line modes](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/512) on Python 3.14 and 3.15 |
| Linux Docker | [Core demo in a PTY](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/507) in a local image only |
| macOS, physical terminal applications, clipboard and screen readers | Unverified |

For a local Docker candidate with the CLI entry point, run `docker run --rm --pull=never --network=none -it IMAGE shell --demo` with its local image name or ID. The published image is outside this preview.

If input or output is redirected, the demo exits with status 2. Use `shell --help` or the [batch interface](migration.md) in pipelines. If controls are disabled, enlarge the terminal. If a panel is absent from help, check your build. The [toolkit proposal](adr/0013-terminal-prototypes.md) leaves the choice of an external UI library open. [Performance experiments](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/493) do not establish native latency guarantees.
