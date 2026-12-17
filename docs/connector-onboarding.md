# Add a portfolio connector

Start with the [portable example](../tests/connector_template/) and the
[connector contract](connector-contract.md). The example implements contract
version 1 for TKSBrokerAPI 2.x. Its only provider, `sample-ledger`, reads a
local synthetic snapshot. It needs no SDK, credentials, network or account.
The [architecture decision](adr/0001-connectors.md) keeps provider formats
inside each adapter.

## Run the starter

From a checkout with Python 3.14 or 3.15 and the test dependencies installed,
run the following commands.

```bash
python -m tests.connector_template.replay
python -m pytest -q --disable-socket tests/test_connector_template.py
python -m pytest -q -s --disable-socket tests/test_connector_template.py::test_QualifyPortfolio
```

The replay prints `Read 3 positions`. The last test prints a
[`portfolio-v1` scorecard](provider-scorecard.md) after checking the read,
unsupported operation and cleanup. Expect `missing_required` to be empty
and only `read_portfolio` to be supported.

To try the same template outside this repository, install a reviewed 2.x
wheel and copy the entire `tests/connector_template` directory to a separate
workspace. Run `python -m connector_template.replay` from its parent.
For the tests, copy `tests/contracts` and `tests/test_connector_template.py`
beside that directory. Run `python -m pytest -q --disable-socket test_connector_template.py`.
The wheel supplies the library. The template and test helpers stay in the
checkout so they cannot register an example provider in an installation.

## Replace the provider boundary

1. Choose a stable public provider ID. Record the contract version, supported
   environments and endpoint rules, native account and instrument namespaces,
   optional dependencies and their versions. Link the provider's source
   specification and the date checked. Describe units, timestamp semantics,
   partial responses and supported operations for each environment.
2. Rename the copied package and adjust imports in the
   [qualification test](../tests/test_connector_template.py). Keep the
   [adapter](../tests/connector_template/adapter.py) independent of test
   helpers and other brokers. In this repository a production adapter belongs
   under `tksbrokerapi/connectors/<provider>/`. Leave synthetic transports,
   responses and configuration under tests.
3. Replace the [session fixture](../tests/connector_template/fixtures/session.toml).
   The four keys identify the provider, environment, native account ID and
   endpoint. The sample permits only `fixture://sample-ledger/sandbox`.
   Validate the selected scope before opening a transport. Use separate
   [authentication and settings](configuration.md) for a real connection.
   Never place credentials or actual account data in the template.
4. Implement the two transport methods and inject a factory into
   `OpenPortfolio`. Give the factory its own validated, equivalent
   `SessionConfig`, while the session keeps a separate owned scope. Never pass
   or retain the caller-owned configuration or account shells. Bind
   authentication to the factory's owned instance. Release partially opened
   resources if the factory fails. On success the session owns cleanup.
   [BrokerClient](client-lifecycle.md) opens the session on entry and
   closes it on exit. A failed read must never switch endpoints.
5. Replace the [response fixture](../tests/connector_template/fixtures/portfolio.json)
   and update the decoder together. Scope each response to the selected
   account. Reject incomplete pages, errors and ambiguous identities.
   Reject repeated JSON keys at every level before decoding rows. Preserve
   unknown asset classes. A complete empty response is valid.

The sample's [replay transport](../tests/connector_template/replay.py)
resolves both files relative to its own location. These mappings describe
the synthetic format only.

| Wire field           | Contract value                                                 |
| -------------------- | -------------------------------------------------------------- |
| ledger               | Native account ID within the given provider and environment    |
| as_of                | UTC observation in the exact format YYYY-MM-DDTHH:MM:SSZ      |
| complete             | Explicit boolean confirmation of a complete document           |
| holdings[].code      | Unique string ID in the asset_code namespace                   |
| holdings[].category  | equity maps to SHARE, pool to FUND, otherwise retain raw class |
| holdings[].units     | Signed decimal string in instrument units                      |
| holdings[].lots      | Optional signed decimal string in lots, absent means unknown   |

Identifiers must be printable and unpadded. This fixture reports fractional
lots, so present units and lots must agree on direction and zero balances.
When changing providers, verify how the provider reports residual units.

## Declare and verify capabilities

Bind the published `READ_PORTFOLIO` key. A newly constructed key with the
same name cannot substitute for it. A capability group indicates at least
one operation. Consumers check the exact key with `Supports`. Set every
row in `CLAIMS` for each environment, including costs, schedules and
extensions. Use a bound key for support, `Gap.NOT_IMPLEMENTED` for pending
adapter work and `Gap.UNSUPPORTED` for deliberate exclusions. A sandbox
portfolio read grants no sandbox account-management operations.

Keep the [shared read check](../tests/contracts/connectors.py) and
[scorecard validation](../tests/contracts/scorecard.py). If you implement
`LIST_ACCOUNTS`, replace the unsupported witness with a genuinely absent
operation and test account discovery separately. Add a behavioural fixture
for every new claim. Exercise route isolation, local rejection with zero
transport calls, one successful request, signed fractional quantities,
missing lots, timeouts, exactly one cleanup and rejection after closure.

Run the shared regressions as well as the new adapter tests.

```bash
python -m pytest -q --disable-socket tests/contracts tests/test_connector_contract.py tests/test_client.py tests/test_architecture.py
```

Record the revision, Python and package versions, test results, skips and
sanitized JSON per environment. Exclude account IDs, endpoints and raw
payloads from published evidence. A passing fixture demonstrates offline
conformance only. Follow the [separate acceptance process](test-layers.md)
for any claim about external provider access.
