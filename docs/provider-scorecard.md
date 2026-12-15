# Portfolio connector scorecard

The `portfolio-v1` profile records what a [connector session](connector-contract.md) exposes for one provider and environment. The same [offline workflow](../tests/test_connector_contract.py) exercises the T-Invest adapter on two synthetic routes and the in-memory connector with local symbols. The label `live` selects a simulated route. All three fixtures run without credentials or network access.

## Publish the evidence

Run from a checkout with the test dependencies installed.

```bash
git rev-parse HEAD
python --version
python -m pytest -q --disable-socket tests/contracts tests/test_connector_contract.py
python -m pytest -q -s --disable-socket tests/test_connector_contract.py::test_PortfolioWorkflow
```

The last command prints one JSON object per successful fixture. Keep each complete object with the revision, Python version, artifact identity if installed, test totals and any skips in the release review. A failed test or a missing provider/environment record leaves that case unqualified.

## Read the matrix

| Capability           | Profile  | T-Invest live   | T-Invest sandbox | Memory live |
| -------------------- | -------- | --------------- | ---------------- | ----------- |
| Portfolio read       | Required | supported       | supported        | supported   |
| Market data          | Optional | not_implemented | not_implemented  | unsupported |
| Instruments          | Optional | not_implemented | not_implemented  | unsupported |
| Accounts             | Optional | not_implemented | not_implemented  | unsupported |
| Orders               | Optional | not_implemented | not_implemented  | unsupported |
| Execution            | Optional | not_implemented | not_implemented  | unsupported |
| Sandbox management   | Optional | unsupported     | not_implemented  | unsupported |
| Schedules            | Optional | not_implemented | not_implemented  | unsupported |
| Streaming            | Optional | not_implemented | not_implemented  | unsupported |
| Provider extensions  | Optional | unsupported     | unsupported      | unsupported |

- **supported** identifies a bound operation in `operations`. The current fixtures all expose `read_portfolio`. Verify every operation needed by a consumer independently.
- **not_implemented** records an adapter gap. For example, the portfolio adapter binds no `list_accounts` operation. Other SDK surfaces and broker APIs have their own coverage.
- **unsupported** records an intentional exclusion. Memory implements only the reference read. Live sessions must exclude sandbox management. Neither portfolio fixture defines provider extensions.

Sandbox portfolio access and sandbox account management are separate capabilities. A timeout, an empty response or a missing test cannot establish either gap. Schedules and extensions are reporting rows. Use actual operation keys under a declared contract group.

## Qualify another connector

1. Build an isolated fixture per environment. Bind an immutable provider and account scope. Use synthetic identifiers and a recording transport. Declare each row explicitly with an operation key or a [gap](../tests/contracts/scorecard.py).
2. Exercise `READ_PORTFOLIO` and verify account, identifiers, signed quantities, lot units and UTC observation time. Check local discovery, rejection of an unavailable operation without transport calls, route isolation and single cleanup. A second call after closure must fail.
3. Exercise every claimed optional operation against a fixture. Pass the session and claims to `PortfolioScorecard`. Assert an empty `missing_required` list. Keep the exact key for a shared operation. A matching name alone cannot bind it.
4. Publish sanitized JSON only after the behavioural checks pass. Use stable public provider and operation names. Keep credentials, account IDs, endpoints and response bodies out of the evidence. Run [separate acceptance](test-layers.md) for any claim about actual provider access or trading.
