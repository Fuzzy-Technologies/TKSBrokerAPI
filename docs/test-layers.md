# Test layers

Run the offline layers from a clean checkout after installing the development dependencies. The PR test command is `python -m pytest -q --disable-socket tests`. It needs no broker account, credential or account file.

| Layer | Entry point | Evidence |
| --- | --- | --- |
| Unit | `python -m pytest -q --disable-socket tests/test_TKSEnums.py tests/test_TradeRoutines.py -k "not Performance"` | Local constants and numerical behavior |
| Mock transport | `python -m pytest -q --disable-socket tests/test_TInvestREST.py tests/test_position_transport.py` | Prepared requests, failure handling and reservation reads against fixtures |
| Connector contract | `python -m pytest -q --disable-socket tests/contracts` | Local discovery, unsupported operations, one supported read and synthetic access checks |
| Sandbox heartbeat | Scheduled `sandbox-alive.yml` or its separate manual dispatch | Read-only account discovery on the fixed sandbox host |
| Sandbox integration | Manually dispatch the package workflow on a reviewed ref with `sandbox_accounts` selected | Sandbox-only account and catalogue checks. The separate `sandbox_trade` option requires a fresh dispatch on `develop` and changes a disposable sandbox account. |
| Live read policy | `python -m pytest -q --disable-socket tests/contracts/test_access.py tools/test_live_readonly_ci.py` | Synthetic scope and response checks. Connected qualification requires separate authorization. |
| Live order acceptance | Owner workstation only | Reconcile an independently authorized action using the original request key and confirmed broker state. No live trading credential or order belongs in CI. |

## Parallel offline runs

Install `requirements-dev.txt` or the `dev` extra. A full `python -m pytest -q --disable-socket tests` run uses up to four local worker processes. Idle workers take queued cases from busy ones. Each worker limits numerical thread pools to one thread. Wheel and source checks use separate environments, and the quality job merges branch data from all workers.

- Use `-n 0` for a serial baseline. Interactive `--pdb`, `--trace` and uncaptured `-s` runs stay serial by default. Select a file, node, keyword or marker for a focused serial run.
- Use `-n 2` to choose a worker count explicitly. For local pytest-cov runs, pass `-n auto` so coverage starts in distributed mode.
- Run elapsed-time checks separately on an idle machine with `python -m pytest -q --disable-socket -n 0 --run-performance -m performance tests`.
- Use `tmp_path` for mutable files. Keep shared fixtures immutable and restore process state with `monkeypatch`. Concurrent pytest invocations need distinct report paths, cache directories and any explicit `--basetemp` paths.

## Checking provider messages

Run `python -m pytest -q --disable-socket tests/contracts tests/test_tinvest_compatibility.py` and the affected transport tests. Inspect the prepared request and assert the resulting values or error, including the number of calls. Follow the [review protocol](../DEVELOPMENT_PROTOCOL.md#connector-review-and-functional-acceptance) for contradictory replies and uncertain writes.

Use a pinned local copy of the provider contracts. The command `python tests/check_tinvest_proto.py /path/to/contracts` checks RPC names only. On revisions containing the [order fixture checker](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/4f8b807b2701856c17d822aae1b63f6c84500619/tests/check_tinvest_proto.py), add `--protoc protoc` and an `-I` directory for each additional import root. Record the messages actually checked. Compiling examples verifies their protobuf structure. Test REST serialization and agreement with the request separately.

## Adding a provider

Use `contracts.connectors.ExerciseRead` inside the contract suite with a fixture session, one supported read, one unsupported operation, its expected exception class and a send counter. Pass actual operation keys. Assert the resulting snapshot against an independent fixture. The helper verifies local discovery and rejection followed by exactly one read. Keep sandbox and live entry points outside test discovery.

## Separate manual authorization

The policy fixtures do not authorize a real run. A separate trusted read-only job must establish the following facts independently of PR code and dispatch inputs.

1. An owner approves a reviewed commit on the trusted branch. Run only the reviewed checkout. Use a protected `live-read-only` environment and a dedicated read-only credential. Never expose it to PR code, the scheduled heartbeat or a sandbox job.
2. Resolve one approved provider, environment and immutable account ID. Reject missing or ambiguous scope. Aliases, display names and equal IDs at another broker or in another environment carry no authority.
3. Call `GetAccounts(status=ACCOUNT_STATUS_ALL)`. Require exactly one open account with the approved ID and `ACCOUNT_ACCESS_LEVEL_READ_ONLY`. Reject extra entries including closed accounts, incomplete results, changed scope and broader access before any portfolio request.
4. Only then read that account's portfolio. Stop on any mismatch or transport error. Emit only a fixed pass/fail code. Do not retain identifiers, account data, credentials, reports, logs, artifacts or step summaries.
5. After completion, independently verify zero artifacts, no step summary and complete job coverage. Each job must still be visible with HTTP 200 while its removed log returns HTTP 404. Missing permissions or missing jobs do not establish deletion.

The candidate `live-read-only.yml` requires a fresh manual dispatch with the full reviewed SHA on protected `master`. The owner independently verifies that the `live-read-only` environment restricts deployment to that branch and requires their approval with admin bypass disabled. If self-review is blocked, a separate authorized maintainer dispatches the reviewed SHA. Store `TKS_QUALIFICATION_LIVE_READ_TOKEN` and `TKS_QUALIFICATION_LIVE_ACCOUNT_ID` exclusively in that environment. Keep those names absent from repository and organization secrets.

The job checks the owner's approval for this run and the exact checkout before requesting the account inventory and portfolio. `PASS_LIVE_READ_ONLY` confirms scope and receipt of a scoped portfolio. Stop on any `FAIL_*` code. A second owner-side check removes and verifies the logs after any completed run. Share only the fixed code, public revision and confirmation that cleanup passed.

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

Run `python -I tools/check_qa_mutations.py` separately to replay selected faults in isolated copies.
This includes cursor boundaries, conflicting execution evidence, ambiguous writes, cancellation and protective stops.
The runner starts up to four independent pytest processes. Use `--workers 1` for a serial comparison
or supply a single name, for example `cursor-extra-nanosecond`. The output follows declaration order.
Each group needs a passing baseline with the same unique case IDs. Every failure must match the diagnostic
declared for that mutation. Unrelated failures are errors. The runner reports a missing, ambiguous or
uncompilable edit as `invalid`, an unchanged source as `equivalent` and an expired run as `timeout`.
A changed source that passes the same tests is a survivor pending review. Only `killed` counts as detection.

For cursor history, `tests/test_cursor_filters.py` projects 240 legal combinations of state, instrument,
page, UTC offset and conflicting field onto 99 feasible pairs. The 16 selected rows cover all 99.
An absent instrument filter or wildcard state cannot contradict the corresponding field.
Replay `cursor-forced-executed` to check that the requested state reaches the provider.

### Writing and reviewing cases

1. Name the violated contract in `test_PascalCase`. Keep synthetic state local to the test. Record calls at the last boundary needed to observe the fault. For invalid input, assert the specific failure and absence of side effects. Keep assertions outside exception handlers.
2. Derive expected values from a hand calculation, a small independent model or a literal fixture. A receipt that echoes the submitted quantity cannot verify the requested size. Check the original intent against the outgoing payload.
3. Keep explicit boundary and incident cases. For priced CLI orders, `test_CliOrderPairs` verifies every pair of side, order kind, lot count, command spelling and price notation. Market orders omit the target price and have their own default-size cases. For dependent factors, enumerate legal combinations first and compare the selected pairs with that projection. Test forbidden combinations separately.
4. Use local seeded generators and report the seed through the pytest node ID. Replay one example with `python -m pytest -q --disable-socket 'tests/test_order_prices.py::test_ExactPriceAndAdjacentNanounits[0]'`. The oracle multiplies integer ticks, splits the result into units and nanounits and rejects both adjacent off-grid prices. Reduce any new failure to a named example.
5. Verify the selected test on clean code, then change one behavior in a disposable copy. For example, cap CLI depth at two and rerun `tests/test_cli_patch.py::test_CliPriceDepth[five-levels]`. Require the assertion to show two requested levels instead of five. Import errors, empty selections and timeouts provide no evidence of detection. Record the revision, edit, node ID and result in the review.
6. Before replacing a duplicate, compare typed inputs, setup, sequence, observed boundary and expected outcome. Retain every distinct case and rerun its fault checks. Two tests that detect the same size error can still cover different contracts, such as a single prepared order and a sequence of instrument switches.

## Owner workstation read check

Start with `python -I -B tests/live_readonly.py --dry-run` from the checkout. This uses synthetic replies without a broker connection or credentials. `PASS_DRY_RUN_SCOPE` covers the account policy only. `PASS_DRY_RUN_OVERVIEW` also exercises the installed 2.x Overview bridge.

Only the owner may proceed on a dedicated local terminal. Use a clean, reviewed commit already integrated into a freshly fetched `origin/develop` or `origin/master`. Independently verify the full commit ID and artifact checksum before running any code. Install the matching wheel and its dependencies in a fresh virtual environment. Check the expected `PASS_DRY_RUN_OVERVIEW` result. Never use a PR checkout, shared session, terminal recorder or CI runner. Leave TLS debugging and custom trust settings off.

Set the shell variable `reviewed_sha` to the independently approved full commit ID. Enter the immutable account ID and its dedicated read-only token at the hidden prompts. Never supply a trading token, put credentials on the command line or paste them into an issue.

```bash
python -I -B tests/live_readonly.py --live-read-only "$reviewed_sha"
```

The check requires exactly one open account from `GetAccounts(status=ACCOUNT_STATUS_ALL)`, including closed accounts in the inventory. It verifies the ID and read-only access before `GetPortfolio`, then reads `GetPositions` once. The SDK projects those replies in memory. `PASS_READ_ONLY_OVERVIEW` requires a positive, fully valued portfolio, matching account and NAV, available reservation detail and no unallocated balances. An empty portfolio, an unsupported nonzero derivative or an unmatched security stops the check. A missing RUB row may be supplied by custody alongside other portfolio positions when the resulting NAV reconciles. Sequential reads remain unverified for trading. This check covers neither Deals nor settlement, affordability or collateral.

With complete evidence, an exact NAV match produces `PASS_READ_ONLY_OVERVIEW`. A nonzero difference strictly below one reporting-currency minor unit produces `PASS_READ_ONLY_OVERVIEW_BELOW_MINOR_UNIT`. The [ADR 0015](adr/0015-currency-rounding.md) classification uses the unrounded difference. A difference of one minor unit or more, an unverifiable valuation or missing coverage fails the check. Neither success code proves agreement with a terminal or statement.

### Optional independent holdings check

The corresponding success codes are `PASS_READ_ONLY_HOLDINGS` and `PASS_READ_ONLY_HOLDINGS_BELOW_MINOR_UNIT`. Both require exact quantities and reservations. The suffix describes only the SDK's NAV comparison. It never relaxes a cash, quantity, fee or reservation check.

On the same trusted workstation, open the broker's own view for the approved account. Proceed only if it independently shows **every** currency and security, total units including reservations, and the exact reserved units. Skip this check if the view rounds amounts, shows only lots or tickers, or omits reservations. Choose this command **instead of** the ordinary read for a single three-request check.

```bash
python -I -B tests/live_readonly.py --live-read-only "$reviewed_sha" --compare-holdings
```

After the account ID and before the token, type the reference directly at the hidden prompt. A synthetic example is `CASH:RUB:500.25:0,FIGI:BBG000000001:10:2`. Each entry gives the kind, uppercase currency code or 12-character FIGI, total units, and reserved units. Include explicit zeros. Use nonnegative amounts, up to nine fractional digits for cash, whole units for securities, commas between entries and no spaces. The entire line must fit in 2048 characters. Never use a file, pipe, shell argument or clipboard history for private input.

`PASS_READ_ONLY_HOLDINGS` additionally confirms an exact match of the entered holdings and reservations, regardless of order. It does not compare the terminal's prices, NAV or valuation time. Duplicate identities, multiple pools for one instrument and incomplete evidence cannot pass. `FAIL_INPUT` can indicate malformed input. `FAIL_HOLDINGS` means the independent comparison could not be confirmed. Neither result reveals which position differed.

Stop on any `FAIL_*` code. Check the revision and installation for `FAIL_REVISION` or `FAIL_SDK`, the terminal and token scope for input or access errors, and the broker's own account view for incomplete holdings, unsettled reservations or changing valuations. Do not retry automatically or elevate permissions. Share only the fixed code and public build revision. No order action is part of this check.
