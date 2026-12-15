# Test layers

Run the offline layers from a clean checkout after installing the development dependencies. The PR test command is `python -m pytest -q --disable-socket tests`. It needs no broker account, credential or account file.

| Layer | Entry point | Evidence |
| --- | --- | --- |
| Unit | `python -m pytest -q --disable-socket tests/test_TKSEnums.py tests/test_TradeRoutines.py -k "not Performance"` | Local constants and numerical behavior |
| Mock transport | `python -m pytest -q --disable-socket tests/test_TInvestREST.py tests/test_position_transport.py` | Prepared requests, failure handling and reservation reads against fixtures |
| Connector contract | `python -m pytest -q --disable-socket tests/contracts` | Local discovery, unsupported operations, one supported read and synthetic access checks |
| Sandbox heartbeat | Scheduled `sandbox-alive.yml` or its separate manual dispatch | Read-only account discovery on the fixed sandbox host |
| Sandbox integration | Manually dispatch the package workflow on a reviewed ref with `sandbox_accounts` selected | Sandbox-only account and catalogue checks. The separate `sandbox_trade` option requires a fresh dispatch on `develop` and changes a disposable sandbox account. |
| Live read policy | `python -m pytest -q --disable-socket tests/contracts/test_access.py` | Offline simulation only. This branch contains no live job. |
| Live order acceptance | Owner workstation only | Reconcile an independently authorized action using the original request key and confirmed broker state. No live trading credential or order belongs in CI. |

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

The synthetic probe requires a trusted, monotonically increasing revision for the entire audit. A connector must increment it on every session, credential or route change, even when it restores the original value. A counter reset on reconnect or supplied by the caller cannot prove isolation. A real job must also bind the route and credential for the duration of each read. A revision mismatch can invalidate a result but cannot undo a request.

The sandbox heartbeat uses `TKS_SANDBOX_TOKEN` only. A missing credential or failed sandbox call ends that check. No layer may switch to a different environment on failure.

## Owner workstation read check

Start with `python -I -B tests/live_readonly.py --dry-run` from the checkout. This uses synthetic replies without a broker connection or credentials. `PASS_DRY_RUN_SCOPE` covers the account policy only. `PASS_DRY_RUN_OVERVIEW` also exercises the installed 2.x Overview bridge.

Only the owner may proceed on a dedicated local terminal. Use a clean, reviewed commit already integrated into a freshly fetched `origin/develop` or `origin/master`. Independently verify the full commit ID and artifact checksum before running any code. Install the matching wheel and its dependencies in a fresh virtual environment. Check the expected `PASS_DRY_RUN_OVERVIEW` result. Never use a PR checkout, shared session, terminal recorder or CI runner. Leave TLS debugging and custom trust settings off.

Set the shell variable `reviewed_sha` to the independently approved full commit ID. Enter the immutable account ID and its dedicated read-only token at the hidden prompts. Never supply a trading token, put credentials on the command line or paste them into an issue.

```bash
python -I -B tests/live_readonly.py --live-read-only "$reviewed_sha"
```

The check requires exactly one open account from `GetAccounts(status=ACCOUNT_STATUS_ALL)`, including closed accounts in the inventory. It verifies the ID and read-only access before `GetPortfolio`, then reads `GetPositions` once. The SDK projects those replies in memory. `PASS_READ_ONLY_OVERVIEW` requires a positive, fully valued portfolio, matching account and NAV, available reservation detail and no unallocated balances. An empty portfolio, an unsupported nonzero derivative or an unmatched security stops the check. A missing RUB row may be supplied by custody alongside other portfolio positions when the resulting NAV reconciles. Sequential reads remain unverified for trading. This check covers neither Deals nor settlement, affordability or collateral.

`PASS_READ_ONLY_OVERVIEW` confirms consistency within the API replies. It cannot confirm agreement with a terminal or statement.

### Optional independent holdings check

On the same trusted workstation, open the broker's own view for the approved account. Proceed only if it independently shows **every** currency and security, total units including reservations, and the exact reserved units. Skip this check if the view rounds amounts, shows only lots or tickers, or omits reservations. Choose this command **instead of** the ordinary read for a single three-request check.

```bash
python -I -B tests/live_readonly.py --live-read-only "$reviewed_sha" --compare-holdings
```

After the account ID and before the token, type the reference directly at the hidden prompt. A synthetic example is `CASH:RUB:500.25:0,FIGI:BBG000000001:10:2`. Each entry gives the kind, uppercase currency code or 12-character FIGI, total units, and reserved units. Include explicit zeros. Use nonnegative amounts, up to nine fractional digits for cash, whole units for securities, commas between entries and no spaces. The entire line must fit in 2048 characters. Never use a file, pipe, shell argument or clipboard history for private input.

`PASS_READ_ONLY_HOLDINGS` additionally confirms an exact match of the entered holdings and reservations, regardless of order. It does not compare the terminal's prices, NAV or valuation time. Duplicate identities, multiple pools for one instrument and incomplete evidence cannot pass. `FAIL_INPUT` can indicate malformed input. `FAIL_HOLDINGS` means the independent comparison could not be confirmed. Neither result reveals which position differed.

Stop on any `FAIL_*` code. Check the revision and installation for `FAIL_REVISION` or `FAIL_SDK`, the terminal and token scope for input or access errors, and the broker's own account view for incomplete holdings, unsettled reservations or changing valuations. Do not retry automatically or elevate permissions. Share only the fixed code and public build revision. No order action is part of this check.
