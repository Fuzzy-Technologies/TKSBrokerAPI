# Try the terminal in demo or read-only mode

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

`history` displays synthetic transactions. The full-screen editor keeps a bounded list of recognized commands in memory for this session only. Your terminal may retain its own input. Never paste secrets. Restart the demo to reset its state. [Order recovery](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/510) is tested separately with synthetic adapters. The [decision on live order execution](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/511) remains NO_GO.

## Inspect a real account

Only use `--live-read-only` if your build lists it and you intend to contact T-Invest. It requires an interactive terminal with VT support. Redirection, `--line` and `--demo` are unavailable in this mode.

To enable streaming, install the optional `terminal` extra (`websockets>=15,<17`) from a clean checkout of the same candidate. Skip this step to use polling.

```console
python -m pip install ".[terminal]"
```

1. Provide `TKS_READONLY_TOKEN` and `TKS_ACCOUNT_ID` in the environment of the process that starts the CLI. Keep both values out of commands, logs and screenshots.
2. The token must give read-only access to exactly one open account. Its ID must match `TKS_ACCOUNT_ID` exactly. The terminal does not use `TKS_API_TOKEN` as a fallback, grant access, accept a trading token or switch accounts.
3. On Windows, start the CLI from a shell that already has both variables. After changing user environment settings, reopen the parent terminal or IDE. In WSL, set both variables in the Linux environment that launches the CLI. Windows user variables are not automatically available there unless explicitly forwarded.

```console
tksbrokerapi shell --live-read-only
```

Check the masked account and read-only mode in the header. If verification fails, exit and check the environment and account permissions. Never print the raw token or account ID for diagnosis.

| Input | Result |
| --- | --- |
| `1`, `2`, `3` or `4`, then Enter | Open the portfolio, order book, open orders or transaction history. Orders and history are for inspection only. |
| Up or Down, then Enter | Select a portfolio ticker and open its book. |
| `depth TICKER` | Replace `TICKER` with a symbol in this portfolio. Other symbols are unavailable. |
| `monitor`, `pause`, `resume`, `refresh` | View quotes for the watchlist, pause or resume the view and request an update. A last trade can be old even after a refresh. |
| `help`, `exit` | Open help with the project logo or end the session. Set `NO_COLOR` before launch for monochrome output. |

The feed label shows how quotes arrive. Streaming covers up to 30 non-currency instruments in the portfolio. When streaming is unavailable, the terminal polls for snapshots about every 3 seconds. Portfolio data refresh about once a minute. Allow at least 5 seconds between manual refresh requests. Pausing suspends the stream and account reads. Check the last trade time separately from the connection status.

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
