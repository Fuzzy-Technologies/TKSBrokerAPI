# Test layers

Run the offline layers from a clean checkout after installing the development dependencies. The PR test command is `python -m pytest -q --disable-socket tests`. It needs no broker account, credential or account file.

| Layer | Entry point | Evidence |
| --- | --- | --- |
| Unit | `python -m pytest -q --disable-socket tests/test_TKSEnums.py tests/test_TradeRoutines.py -k "not Performance"` | Local constants and numerical behavior |
| Mock transport | `python -m pytest -q --disable-socket tests/test_TInvestREST.py tests/test_position_transport.py` | Prepared requests, failure handling and reservation reads against fixtures |
| Connector contract | `python -m pytest -q --disable-socket tests/contracts` | Local discovery, unsupported operations, one supported read and synthetic access checks |
| Sandbox heartbeat | Scheduled `sandbox-alive.yml` or its separate manual dispatch | Read-only account discovery on the fixed sandbox host |
| Sandbox integration | Manually dispatch the package workflow on a reviewed ref with `sandbox_accounts` selected | Sandbox-only account and catalogue checks. The separate `sandbox_trade` option changes a disposable sandbox account. |
| Live read policy | `python -m pytest -q --disable-socket tests/contracts/test_access.py` | Offline simulation only. This branch contains no live job. |
| Live order acceptance | Owner workstation only | Reconcile an independently authorized action using the original request key and confirmed broker state. No live trading credential or order belongs in CI. |

## Parallel offline runs

Install `requirements-dev.txt` or the `dev` extra. A full `python -m pytest -q --disable-socket tests` run uses up to four local worker processes. Idle workers take queued cases from busy ones. Each worker limits numerical thread pools to one thread. Wheel and source checks use separate environments, and the quality job merges branch data from all workers.

- Use `-n 0` for a serial baseline. Interactive `--pdb`, `--trace` and uncaptured `-s` runs stay serial by default. Select a file, node, keyword or marker for a focused serial run.
- Use `-n 2` to choose a worker count explicitly. For local pytest-cov runs, pass `-n auto` so coverage starts in distributed mode.
- Run elapsed-time checks separately on an idle machine with `python -m pytest -q --disable-socket -n 0 --run-performance -m performance tests`.
- Use `tmp_path` for mutable files. Keep shared fixtures immutable and restore process state with `monkeypatch`. Concurrent pytest invocations need distinct report paths, cache directories and any explicit `--basetemp` paths.

## Adding a provider

Use `contracts.connectors.ExerciseRead` inside the contract suite with a fixture session, one supported read, one unsupported operation, its expected exception class and a send counter. Pass actual operation keys. Assert the resulting snapshot against an independent fixture. The helper verifies local discovery and rejection followed by exactly one read. Keep sandbox and live entry points outside test discovery.

## Separate manual authorization

The policy fixtures do not authorize a real run. A separate trusted read-only job must establish the following facts independently of PR code and dispatch inputs.

1. An owner approves a reviewed commit on the trusted branch. Run only the reviewed checkout. Use a protected `live-read-only` environment and a dedicated read-only credential. Never expose it to PR code, the scheduled heartbeat or a sandbox job.
2. Resolve one approved provider, environment and immutable account ID. Reject missing or ambiguous scope. Aliases, display names and equal IDs at another broker or in another environment carry no authority.
3. Call `GetAccounts(status=ACCOUNT_STATUS_ALL)`. Require exactly one open account with the approved ID and `ACCOUNT_ACCESS_LEVEL_READ_ONLY`. Reject extra entries including closed accounts, incomplete results, changed scope and broader access before any portfolio request.
4. Only then read that account's portfolio. Stop on any mismatch or transport error. Emit only a fixed pass/fail code. Do not retain identifiers, account data, credentials, reports, logs, artifacts or step summaries.
5. After completion, independently verify zero artifacts, no step summary and complete job coverage. Each job must still be visible with HTTP 200 while its removed log returns HTTP 404. Missing permissions or missing jobs do not establish deletion.

The synthetic probe requires a trusted, monotonically increasing revision for the entire audit. A connector must increment it on every session, credential or route change, even when it restores the original value. A counter reset on reconnect or supplied by the caller cannot prove isolation. A real job must also bind the route and credential for the duration of each read. A revision mismatch can invalidate a result but cannot undo a request.

The sandbox heartbeat uses `TKS_SANDBOX_TOKEN` only. A missing credential or failed sandbox call ends that check. No layer may switch to a different environment on failure.
