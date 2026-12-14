# T-Invest contract checks

The [JSON responses](tinvest_unary.json) contain synthetic identifiers, amounts and
quota values. The field names and types follow the
[public 1.43 proto snapshot](https://github.com/RussianInvestments/investAPI/tree/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts).
They cover the subset used by this client. Compare current method definitions
and the compatibility inventory in #171 before changing a fixture.

| Response | Message |
| --- | --- |
| GetPortfolio and GetSandboxPortfolio | operations.proto, PortfolioResponse |
| GetPositions | operations.proto, PositionsResponse |
| GetOrders | orders.proto, GetOrdersResponse |
| GetStopOrders | stoporders.proto, GetStopOrdersResponse |
| GetTradingStatus | marketdata.proto, GetTradingStatusResponse |
| GetWithdrawLimits | operations.proto, WithdrawLimitsResponse |
| GetUserTariff | users.proto, GetUserTariffResponse |

Keep int64 fields as strings and nano as an integer. The deprecated
`quantityLots` appears on one holding only to exercise compatibility. A missing
lot count remains unknown. The stop order response uses `orderType` while the
submission request uses `stopOrderType`.

The normal installed-wheel PR suite discovers the unary checks. Run them offline
with `python -m pytest -q --disable-socket tests/test_tinvest_contract.py`.
Each failure identifies the method or route. Check the prepared JSON, response
envelope and public return type independently before updating an expectation.

Run the assembled 2.x check with
`python -m pytest -q --disable-socket tests/contract_tinvest_2x.py` after combining
#169, #172, #174–176, #179 and #253. Missing dependencies fail collection.
The 2.x adapter selects the sandbox-specific portfolio RPC. The legacy client
uses the ordinary operations RPC on the sandbox host. Both use a recording
adapter. The quota check evaluates the retry decision without sleeping or
resending the request. Rename this module to `test_tinvest_2x.py` when these
dependencies land together so normal collection includes the assembled check.

For a separate optional read-only sandbox check, use the existing
`Python Package CI/CD` manual workflow with `sandbox_accounts` enabled and
`sandbox_trade` disabled. It requires the repository sandbox secret and reads
the catalog and accounts. Neither offline command needs a token or account.
