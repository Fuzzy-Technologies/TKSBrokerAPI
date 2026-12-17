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

## Choosing a regression test

Start with the incorrect outcome a user could observe. Use the closest existing test module that reaches that boundary. These examples are starting points for review. The collection command `python -m pytest -q --disable-socket --collect-only tests` lists the current cases, including opt-in performance tests.

| Risk or contract | Product modules | Example in `tests/` | Independent check |
| --- | --- | --- | --- |
| Wrong account or environment | `account_discovery`, `tinvest` | `test_cli_account_discovery.py::test_NoImplicitTradingOrDiscovery` | Explicit account selection and zero unauthorized requests |
| Unsupported provider operation | `connectors/contract`, `client` | `contracts/test_connectors.py::test_ProviderNeutralRead` | One supported read, no traffic for discovery or rejection |
| Uncertain sandbox write | `_sandbox_cli`, `connectors/tinvest/sandbox_pay_in` | `test_sandbox_pay_in.py::test_UnknownOutcomeRequiresReconciliation` | One payment attempt and a separate balance read |
| Wrong size, direction or price | `TKSBrokerAPI`, `domain/money` | `test_order_prices.py::test_CliOrderPayload` | Compare the prepared route, side, lot string and nanounits with the CLI inputs |
| Truncated or stale book | `TKSBrokerAPI`, `depth` | `test_cli_patch.py::test_CliPriceDepth`, `test_depth.py::test_WholeLotReference` | Exact requested depth and a separate whole-lot calculation |
| Stale holdings or reservations | `instrument_cache`, `_portfolio`, `TKSBrokerAPI` | `test_critical_regressions.py::test_RepeatedCloseAndExplicitCancellation` | Count free units after each read, cancellation and sale |
| Replayed write or false acknowledgement | `http_transport`, `retry`, `_cli_status` | `test_cli_exit_codes.py::test_ClassicPostOrderFailureEvidence` | One write, a fixed status per response and no private diagnostics |
| Partial fills during replacement | `execution`, `order_replacement` | `test_order_replacement.py::test_LateFillReducesFallbackReplacementQuantity` | Subtract confirmed fills from the original target |
| Duplicated cash or charges | `ledger`, `cost_basis`, `exit_profit` | `test_cost_basis.py::test_FifoAndAverageReconcileEveryMinorUnit` | Match acquisition cost, allocated fees and residual holdings in minor units |
| Mispriced instruments | `bond_calendar`, `fund_economics`, `futures_settlement` | `test_bond_calendar.py::test_PortfolioUnitsAndExport`, `test_futures_settlement.py::test_SignedSettlementAndTypedExit` | Check units, entitlement dates and signed cash against a hand ledger |
| Out-of-order history or events | `connectors/history`, `series_alignment`, `connectors/streams` | `test_history_download.py::test_CompletionOrderCannotChangeTheClose`, `test_streams.py::test_OverflowInvalidatesOnlyLaggingConsumer` | Replay a different arrival order and isolate delayed readers |
| Invented analytics | `TradeRoutines`, `timeframes` | `test_TradeRoutines.py::TestTradeRoutinesMethods::test_VolatilityPositive` | Hand-summed squared deviations and the selected degrees of freedom |
| Reversed fuzzy decisions | `TradeRoutines` | `test_TradeRoutines.py` | Evaluate all 25 risk/reach pairs against each documented policy, including neutral Med/Med |
| Changed account state during refresh | `buying_power`, `execution` | `test_execution.py` | No dispatch after a competing claim or fill. An executed stop invalidates funds again |
| Accidental liquidation | `TKSBrokerAPI` | `test_sdk_close_all.py` | Check cancellation IDs before the fresh snapshot, free lots, direction, exempt currencies and no further action on failed discovery |
| Net value hides unknown marks | `overview`, `exit_profit`, `futures_settlement` | `test_overview.py`, `test_exit_profit.py`, `test_futures_settlement.py` | Signed buckets, unpriced notes, each receipt's own FX rate and reversal after clearing |
| Incorrect cash statement | `Deals` | `test_critical_regressions.py` | Reconcile signed RUB and USD movements and displayed columns to separate statement balances |
| Offsetting report errors | `overview`, `projections`, `presentation` | `test_overview_integration.py::test_OffsettingErrorsAcrossExports` | Verify each bucket in independent output formats, even when the totals agree |

Keep release tooling (`tools/test_*.py`), research (`research/`), explicit example and connector checks (`tests/example_workflows.py`, `tests/contract_tinvest_2x.py`) and installed-package provenance separate from the default collection. Run the relevant layer when changing its contract.

Run `python -I tools/check_qa_mutations.py` separately to replay selected faults in isolated copies. Each group needs a clean baseline with identical case IDs. Inspect each detected failure and report surviving faults separately from skipped or invalid runs.

### Writing and reviewing cases

1. Name the violated contract in `test_PascalCase`. Keep synthetic state local to the test. Record calls at the last boundary needed to observe the fault. For invalid input, assert the specific failure and absence of side effects. Keep assertions outside exception handlers.
2. Derive expected values from a hand calculation, a small independent model or a literal fixture. A receipt that echoes the submitted quantity cannot verify the requested size. Check the original intent against the outgoing payload.
3. Keep explicit boundary and incident cases. For priced CLI orders, `test_CliOrderPairs` verifies every pair of side, order kind, lot count, command spelling and price notation. Market orders omit the target price and have their own default-size cases. For dependent factors, enumerate legal combinations first and compare the selected pairs with that projection. Test forbidden combinations separately.
4. Use local seeded generators and report the seed through the pytest node ID. Replay one example with `python -m pytest -q --disable-socket 'tests/test_order_prices.py::test_ExactPriceAndAdjacentNanounits[0]'`. The oracle multiplies integer ticks, splits the result into units and nanounits and rejects both adjacent off-grid prices. Reduce any new failure to a named example.
5. Verify the selected test on clean code, then change one behavior in a disposable copy. For example, cap CLI depth at two and rerun `tests/test_cli_patch.py::test_CliPriceDepth[five-levels]`. Require the assertion to show two requested levels instead of five. Import errors, empty selections and timeouts provide no evidence of detection. Record the revision, edit, node ID and result in the review.
6. Before replacing a duplicate, compare typed inputs, setup, sequence, observed boundary and expected outcome. Retain every distinct case and rerun its fault checks. Two tests that detect the same size error can still cover different contracts, such as a single prepared order and a sequence of instrument switches.
