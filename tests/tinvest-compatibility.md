# T-Invest REST compatibility

Reviewed 2026-12-13 for [client 02253bd](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/tree/02253bda1dd22bcb018b9891181059ade53ebc50).
The baseline has 23 package RPCs. The optional sandbox script adds five, including the
order lookup also used by [#174] for recovery. The [#169] adapter adds a distinct sandbox
portfolio RPC. With both changes the package calls 25 methods and the script adds four. A configured rate entry, an example
or a user-supplied URL passed to `SendAPIRequest` does not establish support.

Use the method links below and the [provider release notes](https://developer.tbank.ru/invest/release/latest)
(1.55 at review) for current behavior. The [public proto snapshot](https://github.com/RussianInvestments/investAPI/tree/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts)
is **1.43**. It confirms the service and message names but predates changes including
the deprecation notice on `GetOperations`. The v1 package in REST paths remains valid.

## Shared contract

- Send JSON POST with `Authorization: Bearer <token>` and the selected account's access rights.
  Use the [REST endpoints](https://developer.tbank.ru/invest/intro/developer/protocols/)
  `https://invest-public-api.tbank.ru/rest/` or `https://sandbox-invest-public-api.tbank.ru/rest/`,
  then `tinkoff.public.invest.api.contract.v1.` and the exact route below. Never fall back to
  production after a sandbox error. Use credentials and account IDs for the chosen environment.
  The [sandbox](https://developer.tbank.ru/invest/intro/developer/sandbox/url_difference)
  accepts these ordinary services. Sandbox results do not prove execution or fees in production.
- REST int64 fields use decimal strings. Quotation holds `units` and integer `nano`.
  MoneyValue adds `currency`. The RPC and instrument determine the price unit, even with a
  currency field. All request times are UTC. A failed request cannot prove a zero balance
  or empty order list. Preserve the status and distinguish a lost acknowledgment [#174], [#176].
- Catalogue requests share `instrumentStatus=INSTRUMENT_STATUS_UNSPECIFIED` and read
  `instruments[]`. The legacy ticker key can collide across trading boards. Retain `uid`,
  `figi` and `classCode` [#172]. The old request **field** `figi` is deprecated on market
  data, order submission and coupon lookups. A FIGI **value** in `instrumentId` remains
  supported. For example, GetOrderBook also accepts a UID or `ticker_classCode`.
- The [published limits](https://developer.tbank.ru/invest/intro/intro/limits) are dynamic
  across accounts. At review the per-minute service budgets were instruments 200, users 100,
  market data 600, operations 200, orders 300, stops 50 and sandbox 200. Separate entries
  include Shares/Bonds/Etfs/Futures at 15/min, GetOrders 200/min, GetStopOrders 60/min,
  CancelOrder 300/min and PostOrder 15/s. The provider recommends at most 50 requests/s
  across an IP. Check actual tariff and server feedback. Local per-method counters with
  fallback 50/min can exceed both the special catalogue cap and aggregate budgets [#176].

## RPC inventory

**Matched** covers the listed subset by schema inspection. **Partial** records a limited
selection or a mapping gap. **Blocked** marks an unsafe use case pending the linked work.
**Deprecated** is an upstream warning. **Smoke** denotes test helpers only. **Recovery**
marks an existing sandbox read also available when `ReconcileOrder` is installed.
**Adapter** denotes an RPC of the separately installed 2.x portfolio connector.
No live or sandbox requests are required for this review.

| REST method | Status | Request, response and limits of support |
| --- | --- | --- |
| [InstrumentsService/Currencies](https://developer.tbank.ru/invest/api/instruments-service-currencies) | Partial | Catalogue → `nominal.currency`, `isoCurrencyName`. Default coverage can omit held currencies. Preserve unresolved holdings [#283]. |
| [InstrumentsService/Shares](https://developer.tbank.ru/invest/api/instruments-service-shares) | Partial | Catalogue → `lot`, `minPriceIncrement`, `classCode`. Refresh terms before sizing [#178]. |
| [InstrumentsService/Bonds](https://developer.tbank.ru/invest/api/instruments-service-bonds) | Partial | Catalogue → current `nominal`, `aciValue` and tick. Legacy reporting defaults absent deprecated `klong`/`kshort` to zero. Do not infer risk eligibility [#172]. |
| [InstrumentsService/Etfs](https://developer.tbank.ru/invest/api/instruments-service-etfs) | Partial | Catalogue → ETF identifiers and lot. A ticker alone cannot select a listing [#172]. |
| [InstrumentsService/Futures](https://developer.tbank.ru/invest/api/instruments-service-futures) | Partial | Catalogue → expiry and tick. Points alone cannot determine cash value [#179]. |
| [InstrumentsService/GetBondCoupons](https://developer.tbank.ru/invest/api/instruments-service-get-bond-coupons) | Matched | `instrumentId`, `from`, `to` → `events[]` with `couponDate`, `couponType` and `payOneBond`. |
| [MarketDataService/GetOrderBook](https://developer.tbank.ru/invest/api/market-data-service-get-order-book) | Partial | `instrumentId`, `depth` → `asks`, `bids`, `lastPrice`. Legacy `buy` maps to asks and `sell` to bids. Six-place rounding loses smaller ticks [#179]. |
| [MarketDataService/GetTradingStatus](https://developer.tbank.ru/invest/api/market-data-service-get-trading-status) | Matched | `instrumentId` → `tradingStatus`, `apiTradeAvailableFlag` and market/limit flags. A trading session alone does not grant account permission. |
| [MarketDataService/GetCandles](https://developer.tbank.ru/invest/api/market-data-service-get-candles) | Partial | `instrumentId`, `from`, `to`, `interval` → `candles[]`. Only 1/5/15 minutes, hour and day exposed. The provider also supports seconds and other intervals [#180]. |
| [OperationsService/GetPortfolio](https://developer.tbank.ru/invest/api/operations-service-get-portfolio) | Partial | `accountId` → `positions[]`, `quantity` in units. `quantityLots` and `averagePositionPricePt` are deprecated. Reconcile lot size [#178] and missing cash metadata [#283]. |
| [OperationsService/GetPositions](https://developer.tbank.ru/invest/api/operations-service-get-positions) | Partial | `accountId` → `money`, `blocked`, `securities`, `limitsLoadingInProgress`. Guard reservations and incomplete snapshots [#180]. |
| [OperationsService/GetWithdrawLimits](https://developer.tbank.ru/invest/api/operations-service-get-withdraw-limits) | Matched | `accountId` → `money`, `blocked`, `blockedGuarantee` by currency. |
| [OperationsService/GetOperations](https://developer.tbank.ru/invest/api/operations-service-get-operations) | Deprecated | `accountId`, `from`, `to` → `operations[]`. Migrate Deals to [GetOperationsByCursor](https://developer.tbank.ru/invest/api/operations-service-get-operations-by-cursor) with `items`, `hasNext`, `nextCursor` and replay checks [#180]. |
| [OrdersService/PostOrder](https://developer.tbank.ru/invest/api/orders-service-post-order) | Blocked | `instrumentId`, `accountId`, lot `quantity`, BUY/SELL `direction`, MARKET/LIMIT `orderType`, UUID `orderId`, limit `price` → exchange `orderId`, `executionReportStatus`, `lotsExecuted`. Guard price units and precision [#179], ambiguous fills [#174]. |
| [OrdersService/GetOrders](https://developer.tbank.ru/invest/api/orders-service-get-orders) | Partial | `accountId` → `orders[]`. Legacy Overview indexes `orderType` directly and lacks `ORDER_TYPE_BESTPRICE` [#172]. Filter options omitted. |
| [OrdersService/CancelOrder](https://developer.tbank.ru/invest/api/orders-service-cancel-order) | Matched | `accountId`, exchange `orderId` → `time`. A missing timestamp leaves cancellation unconfirmed [#174]. |
| [StopOrdersService/PostStopOrder](https://developer.tbank.ru/invest/api/stop-orders-service-post-stop-order) | Blocked | `instrumentId`, `accountId`, UUID `orderId`, lots, direction, `price`, `stopPrice`, `stopOrderType`, `expirationType` and dated `expireDate` → `stopOrderId`. Legacy supports TP/SL/stop-limit. Bond inputs need points [#179]. |
| [StopOrdersService/GetStopOrders](https://developer.tbank.ru/invest/api/stop-orders-service-get-stop-orders) | Blocked | `accountId` → `stopOrders[]`, `stopOrderId`, optional `expirationTime`. Overview compares returned bond cash to book points [#180]. |
| [StopOrdersService/CancelStopOrder](https://developer.tbank.ru/invest/api/stop-orders-service-cancel-stop-order) | Matched | `accountId`, `stopOrderId` → `time`. Keep stop and exchange IDs distinct [#174]. |
| [UsersService/GetAccounts](https://developer.tbank.ru/invest/api/users-service-get-accounts) | Matched | `{}` → `accounts[]`, `id`, `type`, `status`, `accessLevel`. Open accounts may omit `closedDate`. |
| [UsersService/GetInfo](https://developer.tbank.ru/invest/api/users-service-get-info) | Matched | `{}` → `tariff`, `qualStatus`, `qualifiedForWorkWith`. |
| [UsersService/GetMarginAttributes](https://developer.tbank.ru/invest/api/users-service-get-margin-attributes) | Matched | `accountId` → `liquidPortfolio`, `startingMargin`, `minimalMargin`, `fundsSufficiencyLevel`. Account eligibility applies. |
| [UsersService/GetUserTariff](https://developer.tbank.ru/invest/api/users-service-get-user-tariff) | Partial | `{}` → `unaryLimits`, `streamLimits`. Displaying limits alone does not enforce them [#176]. |
| [OrdersService/GetOrderState](https://developer.tbank.ru/invest/api/orders-service-get-order-state) | Recovery | `accountId` and exchange `orderId` → `OrderState` including `stages`. To query by original key, send `orderIdType=ORDER_ID_TYPE_REQUEST` [#174]. |
| [SandboxService/GetSandboxPortfolio](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-portfolio) | Adapter | [#169] sends `accountId` and reads `positions[]` through the sandbox-specific method. Legacy sandbox mode uses OperationsService/GetPortfolio on the sandbox host. |
| [MarketDataService/GetTradingStatuses](https://developer.tbank.ru/invest/api/market-data-service-get-trading-statuses) | Smoke | Repeated `instrumentId` → `tradingStatuses[]` for sandbox instrument selection. |
| [SandboxService/OpenSandboxAccount](https://developer.tbank.ru/invest/api/sandbox-service-open-sandbox-account) | Smoke | `name` → temporary `accountId`. |
| [SandboxService/SandboxPayIn](https://developer.tbank.ru/invest/api/sandbox-service-sandbox-pay-in) | Smoke | `accountId`, `amount` in currency → `balance`. |
| [SandboxService/CloseSandboxAccount](https://developer.tbank.ru/invest/api/sandbox-service-close-sandbox-account) | Smoke | Temporary `accountId` → successful empty response. |

## Bond regression and release risks

For one bond in the same nominal and settlement currency, face value 800 and a 97.5
point quote give **780 clean**. The [conversion rules](https://developer.tbank.ru/invest/intro/useful-info/points)
also cover differing currencies. Follow the [field table](https://developer.tbank.ru/invest/intro/developer/table_order_currency)
when `priceType` is omitted.

| Field | Fixture value | Unit |
| --- | ---: | --- |
| PostOrder limit `price` and returned `initialSecurityPrice` | 780 | Clean settlement currency |
| PostStopOrder `price` and `stopPrice` | 97.5 | Points |
| GetStopOrders `price` and `stopPrice` | 780 | Settlement currency |
| GetOrderState `stages[].price` | 97.5 | Points, even in a MoneyValue |
| GetOrderState `executedOrderPrice` | 783 | Settlement currency including 3 of accrued interest |

The [wire test](test_tinvest_compatibility.py) sends method-specific **caller inputs**
through the real order builders to a recording transport. It checks prepared JSON and
reads synthetic replies. It does not certify automatic price conversion. At the baseline
the same number passed to both builders is forwarded unchanged. Also, a direct comparison
of a book price of 97.5 with a listed stop of 780 gives −87.5% instead of 0%.
Normalize before comparing [#180]. Keep accrued interest separate from clean price and
fees [#179]. OrderStage quantity counts lots in the pinned schema, while stream
OrderTrade quantity counts units. Do not use a later lot size to reconstruct a fill.

Before release, exercise precision and price-unit validation [#179], identity changes
[#178], lost acknowledgments [#174], failures and throttling [#176], and overlapping
operation pages [#180] in the [connector suite](test_TInvestREST.py) and [#173].
The [provider warns](https://developer.tbank.ru/invest/services/operations/operations_problems)
that operation IDs may change. The legacy method cannot be replaced by a URL edit.
Release 1.55 adds optional client information, stop retention on position close and
bulk cancellation. These are outside this client subset.

## Updating this review

Run `python -m pytest --disable-socket -q tests/test_tinvest_compatibility.py`.
The runtime inventory checks installed Python RPC paths, including dynamic instrument
methods. The separate sandbox inventory parses the helper in a checkout without running
it. A missing helper fails in the checkout. Offline wheel staging [#183] excludes those
scripts, so only that inventory check skips there. The runtime and wire tests still run.

For a local snapshot, run
`python tests/check_tinvest_proto.py /path/to/investAPI/src/docs/contracts`.
This optional name check requires only the standard library. It does not validate field
semantics or use the network. Update the reviewed revision, release, limits, statuses,
linked issues and wire fixtures
when changing the connector. Confirm deprecations, enums and field semantics against the
current REST pages even if an older proto still declares the RPC.

[#169]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169
[#172]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/172
[#173]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/173
[#174]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/174
[#176]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/176
[#178]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/178
[#179]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/179
[#180]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/180
[#183]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/183
[#283]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/283
