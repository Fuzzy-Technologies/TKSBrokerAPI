# T-Invest REST compatibility

Reviewed 2026-12-13 for [client 02253bd](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/tree/02253bda1dd22bcb018b9891181059ade53ebc50).
The baseline has 23 package RPCs. The optional sandbox script adds five, including the
order lookup also used by [#174] for recovery. The [#169] adapter adds a distinct sandbox
portfolio RPC. With both changes the package calls 25 methods and the script adds four.
The optional [bond adapter](../tksbrokerapi/connectors/tinvest/bonds.py) adds two routes
on 2026-12-15 and reuses Bonds for a total of 27. The
[option adapter](../tksbrokerapi/connectors/tinvest/options.py) adds `OptionBy` and the
[schedule adapter](../tksbrokerapi/connectors/tinvest/calendar.py) adds
`TradingSchedules`, bringing the package total to 29 before sandbox management.
The [account adapter](../tksbrokerapi/connectors/tinvest/sandbox_accounts.py) adds OpenSandboxAccount and reuses GetAccounts.
The [pay-in adapter](../tksbrokerapi/connectors/tinvest/sandbox_pay_in.py) adds SandboxPayIn and GetSandboxPositions.
The [close adapter](../tksbrokerapi/connectors/tinvest/sandbox_close.py) adds CloseSandboxAccount.
The shared reads in [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) reuse the positions route and add eight routes.
[Order controls](test_sandbox_orders.py) add seven routes for a total of 48 package RPCs.
The [exit estimator](../docs/portfolio-exits.md) reuses both price preview routes.
It checks the echoed lots and applies the provisional aggregate fee once.
A configured rate entry, an example or a user-supplied URL passed to `SendAPIRequest` does not establish support.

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
- Classic catalogue requests use `instrumentStatus=INSTRUMENT_STATUS_ALL` and require
  a complete `instruments[]` list per section. Preserve distinct trading records and intersect
  ticker, `uid`, `figi` and `classCode` before checking availability [#172]. The old request **field** `figi` is deprecated on market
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
**Adapter** denotes a route of an optional 2.x connector.
No live or sandbox requests are required for this review.

| REST method | Status | Request, response and limits of support |
| --- | --- | --- |
| [InstrumentsService/Currencies](https://developer.tbank.ru/invest/api/instruments-service-currencies) | Partial | Catalogue → `nominal.currency`, `isoCurrencyName`. Default coverage can omit held currencies. Preserve unresolved holdings [#283]. |
| [InstrumentsService/Shares](https://developer.tbank.ru/invest/api/instruments-service-shares) | Partial | Catalogue → `lot`, `minPriceIncrement`, `classCode`. Refresh terms before sizing [#178]. |
| [InstrumentsService/Bonds](https://developer.tbank.ru/invest/api/instruments-service-bonds) | Partial | Legacy reporting defaults absent `klong`/`kshort` to zero. The 2.x adapter reads `instruments[]` once with explicit base/all status and optional dealer filter. See [field coverage](#bond-observations). |
| [InstrumentsService/BondBy](https://developer.tbank.ru/invest/api/instruments-service-bond-by) | Adapter | `idType` and `id` select instrument UID or FIGI → `instrument` with matching aliases. Ticker-only selection is unsupported. |
| [InstrumentsService/GetAssetBy](https://developer.tbank.ru/invest/api/instruments-service-get-asset-by) | Adapter | Explicit asset UID in `id` → `asset.uid` and optional `asset.security.bond`. No implicit enrichment on list/detail reads. |
| [InstrumentsService/Etfs](https://developer.tbank.ru/invest/api/instruments-service-etfs) | Partial | Catalogue → ETF identifiers and lot. A ticker alone cannot select a listing [#172]. |
| [InstrumentsService/Futures](https://developer.tbank.ru/invest/api/instruments-service-futures) | Partial | Catalogue → expiry and tick. Points alone cannot determine cash value [#179]. |
| [InstrumentsService/OptionBy](https://developer.tbank.ru/invest/api/instruments-service-option-by) | Adapter | `idType=INSTRUMENT_ID_TYPE_UID` and `id` → `instrument` with matching UID and any requested position UID. See [option terms](../docs/options.md#t-invest-mapping) for required fields and limits. |
| [InstrumentsService/GetBondCoupons](https://developer.tbank.ru/invest/api/instruments-service-get-bond-coupons) | Matched | `instrumentId`, `from`, `to` → `events[]` with `couponDate`, `couponType` and `payOneBond`. |
| [InstrumentsService/TradingSchedules](https://developer.tbank.ru/invest/api/instruments-service-trading-schedules) | Partial | Explicit `exchange`, `from` and `to` → the matching `exchanges[].days[]`. The typed adapter preserves venue dates, UTC session bounds and an unavailable missing venue. It rejects malformed, failed or incomplete responses and does not infer order eligibility [#90]. |
| [MarketDataService/GetOrderBook](https://developer.tbank.ru/invest/api/market-data-service-get-order-book) | Partial | `instrumentId`, `depth` → `asks`, `bids`, `lastPrice`. Classic `buy` maps to asks and `sell` to bids. Both ladders [decode nanounits before conversion to float](test_order_prices.py). Float precision still limits large values. Other classic price fields retain six-place rounding [#179]. |
| [MarketDataService/GetTradingStatus](https://developer.tbank.ru/invest/api/market-data-service-get-trading-status) | Matched | `instrumentId` → `tradingStatus`, `apiTradeAvailableFlag` and market/limit flags. A trading session alone does not grant account permission. |
| [MarketDataService/GetCandles](https://developer.tbank.ru/invest/api/market-data-service-get-candles) | Partial | `instrumentId`, `from`, `to`, `interval` → `candles[]`. Only 1/5/15 minutes, hour and day exposed. The provider also supports seconds and other intervals [#180]. |
| [OperationsService/GetPortfolio](https://developer.tbank.ru/invest/api/operations-service-get-portfolio) | Partial | `accountId` → `positions[]`, `quantity` in units. `quantityLots` and `averagePositionPricePt` are deprecated. Reconcile lot size [#178] and missing cash metadata [#283]. |
| [OperationsService/GetPositions](https://developer.tbank.ru/invest/api/operations-service-get-positions) | Partial | `accountId` → `money`, `blocked`, `securities`, `limitsLoadingInProgress`. Guard reservations and incomplete snapshots [#180]. |
| [OperationsService/GetWithdrawLimits](https://developer.tbank.ru/invest/api/operations-service-get-withdraw-limits) | Matched | `accountId` → `money`, `blocked`, `blockedGuarantee` by currency. |
| [OperationsService/GetOperations](https://developer.tbank.ru/invest/api/operations-service-get-operations) | Deprecated | `accountId`, `from`, `to` → `operations[]`. Migrate Deals to [GetOperationsByCursor](https://developer.tbank.ru/invest/api/operations-service-get-operations-by-cursor) with `items`, `hasNext`, `nextCursor` and replay checks [#180]. |
| [InstrumentsService/GetInstrumentBy](https://developer.tbank.ru/invest/api/instruments-service-get-instrument-by) | Partial | Confirm share FIGI, UID, currency, lot, tick, direction, eligibility and normal trading session before async orders. |
| [OrdersService/PostOrderAsync](https://developer.tbank.ru/invest/api/orders-service-post-order-async) | Partial | Submit once, then check state by the original UUID. |
| [OrdersService/CancelOrders](https://developer.tbank.ru/invest/api/orders-service-cancel-orders) | Partial | Send exact IDs once and check each state, including on an uncertain receipt. |
| [SandboxService/GetSandboxOrders](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-orders) | Partial | Preflight the regular order ID set, direction and instruments. |
| [SandboxService/GetSandboxOrderState](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-order-state) | Partial | Recover by request or exchange ID. Require consistent lots and status. |
| [SandboxService/PostSandboxOrderAsync](https://developer.tbank.ru/invest/api/sandbox-service-post-sandbox-order-async) | Partial | Submit once with a UUID. A trade intent is not a fill. |
| [SandboxService/CancelSandboxOrders](https://developer.tbank.ru/invest/api/sandbox-service-cancel-sandbox-orders) | Partial | One native batch, up to ten exact regular IDs. Check each resulting state. |
| [OrdersService/PostOrder](https://developer.tbank.ru/invest/api/orders-service-post-order) | Blocked | `instrumentId`, `accountId`, lot `quantity`, BUY/SELL `direction`, MARKET/LIMIT `orderType`, UUID `orderId`, limit `price` → exchange `orderId`, `executionReportStatus`, `lotsExecuted`. Bond limits send clean cash and futures limits send points. External settlement and recovery remain open [#177](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177). |
| [OrdersService/GetOrders](https://developer.tbank.ru/invest/api/orders-service-get-orders) | Partial | `accountId` → `orders[]`. [Overview](test_portfolio_allocations.py) displays [`ORDER_TYPE_BESTPRICE`](https://developer.tbank.ru/invest/services/orders/methods) and keeps unfamiliar enum names. Incomplete `initialSecurityPrice` gives no price or percentage. Zero stays distinct. Advanced filters are omitted. |
| [OrdersService/CancelOrder](https://developer.tbank.ru/invest/api/orders-service-cancel-order) | Matched | `accountId`, exchange `orderId` → `time`. A missing timestamp leaves cancellation unconfirmed [#174]. |
| [StopOrdersService/PostStopOrder](https://developer.tbank.ru/invest/api/stop-orders-service-post-stop-order) | Blocked | `instrumentId`, `accountId`, UUID `orderId`, lots, direction, `price`, `stopPrice`, `stopOrderType`, `expirationType` and dated `expireDate` → `stopOrderId`. TP/SL/stop-limit only. Both prices use points for bonds and futures. Confirm broker readback before operational use [#177](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177). |
| [StopOrdersService/GetStopOrders](https://developer.tbank.ru/invest/api/stop-orders-service-get-stop-orders) | Partial | `accountId` → `stopOrders[]`, `stopOrderId`, optional `expirationTime`. Overview converts bond book points to the reported stop currency only with matching nominal and settlement currencies [#180]. |
| [StopOrdersService/CancelStopOrder](https://developer.tbank.ru/invest/api/stop-orders-service-cancel-stop-order) | Matched | `accountId`, `stopOrderId` → `time`. Keep stop and exchange IDs distinct [#174]. |
| [UsersService/GetAccounts](https://developer.tbank.ru/invest/api/users-service-get-accounts) | Matched | List with `{}`. Discover with `status=ACCOUNT_STATUS_ALL` before binding. Verify `accounts[]` with `id`, `status` and `accessLevel`. Preserve the optional name. An open account may omit `closedDate`. |
| [UsersService/GetInfo](https://developer.tbank.ru/invest/api/users-service-get-info) | Matched | `{}` → `tariff`, `qualStatus`, `qualifiedForWorkWith`. |
| [UsersService/GetMarginAttributes](https://developer.tbank.ru/invest/api/users-service-get-margin-attributes) | Matched | `accountId` → `liquidPortfolio`, `startingMargin`, `minimalMargin`, `fundsSufficiencyLevel`. Account eligibility applies. |
| [UsersService/GetUserTariff](https://developer.tbank.ru/invest/api/users-service-get-user-tariff) | Partial | `{}` → `unaryLimits`, `streamLimits`. Displaying limits alone does not enforce them [#176]. |
| [OrdersService/GetOrderState](https://developer.tbank.ru/invest/api/orders-service-get-order-state) | Recovery | `accountId` and exchange `orderId` → `OrderState` including `stages`. To query by original key, send `orderIdType=ORDER_ID_TYPE_REQUEST` [#174]. |
| [OperationsService/GetOperationsByCursor](https://developer.tbank.ru/invest/api/operations-service-get-operations-by-cursor) | Adapter | Bounded public cursor history with account/instrument scope, overlap deduplication and repeated-cursor rejection [#477]. |
| [OrdersService/GetOrderPrice](https://developer.tbank.ru/invest/api/orders-service-get-order-price) | Adapter | Read-only limit preview with exact account, instrument, side, lots, price and typed monetary result [#477]. |
| [OrdersService/GetMaxLots](https://developer.tbank.ru/invest/api/orders-service-get-max-lots) | Adapter | Independent account/instrument/optional-price query preserving unavailable limits [#477]. |
| [SandboxService/GetSandboxPortfolio](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-portfolio) | Adapter | [#169] sends `accountId` and reads `positions[]` through the sandbox-specific method. Legacy sandbox mode uses OperationsService/GetPortfolio on the sandbox host. |
| [MarketDataService/GetTradingStatuses](https://developer.tbank.ru/invest/api/market-data-service-get-trading-statuses) | Smoke | Repeated `instrumentId` → `tradingStatuses[]` for sandbox instrument selection. |
| [SandboxService/GetSandboxOperations](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-operations) | Adapter | Shared bounded range history using the deprecated FIGI request contract [#477]. |
| [SandboxService/GetSandboxOperationsByCursor](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-operations-by-cursor) | Adapter | Shared bounded cursor history using instrument ID, deduplication and loop prevention [#477]. |
| [SandboxService/GetSandboxWithdrawLimits](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-withdraw-limits) | Adapter | Exact available, blocked and guarantee-blocked currency values [#477]. |
| [SandboxService/GetSandboxOrderPrice](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-order-price) | Adapter | Shared read-only order preview; never submits an order [#477]. |
| [SandboxService/GetSandboxMaxLots](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-max-lots) | Adapter | Shared buy/sell lot ceilings with no execution side effect [#477]. |
| [SandboxService/OpenSandboxAccount](https://developer.tbank.ru/invest/api/sandbox-service-open-sandbox-account) | Adapter | Optional `name` → new `accountId`. The facade verifies full access against a second fresh directory without changing the selection. |
| [SandboxService/SandboxPayIn](https://developer.tbank.ru/invest/api/sandbox-service-sandbox-pay-in) | Adapter | Explicit `accountId` and exact RUB `amount` → reported `balance`. One submission per call, including on response loss. |
| [SandboxService/GetSandboxPositions](https://developer.tbank.ru/invest/api/sandbox-service-get-sandbox-positions) | Adapter | Check `accountId`, `money`, `blocked` and complete limits before and after a deposit. No inferred zero for absent RUB. |
| [SandboxService/CloseSandboxAccount](https://developer.tbank.ru/invest/api/sandbox-service-close-sandbox-account) | Adapter | Explicit `accountId` → HTTP 200 and `{}`. Verify removal or closed status in a fresh directory. Never replay on uncertainty. |

## SandboxService contract

Reviewed 2026-12-16 for [#473]. The package inventory above continues to show
only routes that the current client or its isolated smoke helper actually uses.
The separate [21-row SandboxService contract](tinvest-sandbox-contract.md) records
every provider method, message types, public Python and CLI coverage, selected
host, permissions, side effects, retry policy, owner and offline test. The [1.55 contract artifact](https://repo.maven.apache.org/maven2/ru/tinkoff/piapi/java-sdk-grpc-contract/1.55/java-sdk-grpc-contract-1.55.jar)
(`ru.tinkoff.piapi:java-sdk-grpc-contract:1.55`) includes all 21 signatures.
Its `sandbox.proto` SHA-256 is `533a3e20ebb1f126a2b0e99879640d49497b0a8fc0a9cac8ee45b9cd1571fdb3`.
The shared order controls implement scoped `CancelSandboxOrders` for
[#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478).

## Bond observations

Reviewed 2026-12-15 against the [instrument schema](https://developer.tbank.ru/invest/services/instruments/methods).
The [recording transport tests](test_bond_terms.py) compare all 61 fields from
both list and detail responses with independent expected terms. These offline
checks do not establish which fields a particular user or environment receives.

| Evidence | Bond REST fields | Units and treatment |
| --- | --- | --- |
| Identity | `uid`, `figi`, `isin`, `ticker`, `classCode`, `name`, `positionUid`, `assetUid` | Require UID or FIGI. UID takes precedence. Tickers can repeat. |
| Venue and display | `exchange`, `realExchange`, `brand` | Preserve venue codes and optional `logoName`, `logoBaseColor`, `textColor`. |
| Issue | `bondType`, `issueKind`, `issueSize`, `issueSizePlan`, `placementPrice` | Preserve provider codes, int64 security counts and MoneyValue per bond. |
| Dates | `stateRegDate`, `placementDate`, `maturityDate`, `callDate`, `first1minCandleDate`, `first1dayCandleDate` | UTC. An offer date gives neither side nor price. |
| Principal | `currency`, `nominal`, `initialNominal`, `indexedNominalFlag`, `amortizationFlag`, `perpetualFlag` | Settlement currency is separate from each MoneyValue currency. Dated outstanding principal requires independently dated terms. |
| Coupons | `aciValue`, `couponQuantityPerYear`, `floatingCouponFlag`, `baseTypeName`, `rateSpreadPct` | Accrued cash per bond, payments per year and percent spread to a reference. No forward estimate. |
| Risk | `riskLevel`, `ratings`, `liquidityFlag`, `subordinatedFlag`, `countryOfRisk`, `countryOfRiskName`, `sector` | Broker level and agency revisions stay separate. Liquidity flag does not measure depth, market loss or rate sensitivity. |
| Eligibility | `requiredTests`, `forIisFlag`, `forQualInvestorFlag`, `blockedTcaFlag`, `weekendFlag`, `otcFlag` | Outstanding tests belong to a client. Deprecated weekend and historical OTC flags cannot authorize trading. |
| Trading | `lot`, `minPriceIncrement`, `tradingStatus`, `buyAvailableFlag`, `sellAvailableFlag`, `apiTradeAvailableFlag`, `shortEnabledFlag` | Securities per lot, percent-of-face increment, status and optional flags. |
| Margin | `klong`, `kshort`, `dlong`, `dshort`, `dlongMin`, `dshortMin`, `dlongClient`, `dshortClient` | Two coefficients and six ratios. Client terms stay in the same account scope. |

Every row inherits its operation, provider, account, environment and UTC capture
time from the observation. The optional effective timestamp is independent.
Missing values remain unavailable. False, zero and empty arrays are preserved.
The private `t-invest.bonds.v1` extension preserves the complete JSON response
including nulls, original timestamps, enum codes and unrecognized attributes.
Never copy it to a shared public cache or display it in a report.

- Risk codes 1, 2 and 3 or the corresponding symbolic levels map to Low,
  Moderate and High. Missing, null, unspecified (0) and unfamiliar values
  each report Unknown with a distinct quality label.
- Each rating retains `agencyName`, `ratingLevel`, `ratingDate`, `forecast`,
  `isUnderWatch` and `pressReleaseLink`. No agency data is reported when
  `ratings` is missing or empty. No sorting, averaging or link requests.
- The [four-instrument comparison](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386#issuecomment-7717456529)
  includes API Low, Moderate and High and corresponding web reliability labels.
  The two December OFZ observations have empty ratings. No paired mobile
  captures with matching ISIN, time and app version were available. T-Bank
  [describes several inputs to app stars](https://www.tbank.ru/invest/help/educate/high-risk/about/high-yield-bonds/).
  The relationship remains unverified. A synthetic disagreement leaves the
  API observation intact. No star conversion is supported.
- Optional `AssetBond` terms include borrower, interest kind, collateral, return
  conditions, tax flag, dates and nominal currency. Keep `currentNominal` and
  `nominal` separate from listing values. Missing currency remains unknown.
  Asset `issueSize` is a quotation of aggregate value. `issueSizePlan` counts
  securities. No currency is inferred for the aggregate or placement quote.
  Empty supplement rows and unsupported operations remain distinct.

## Bond regression and release risks

For one bond in the same nominal and settlement currency, face value 800 and a 97.5
point quote give **780 clean**. The [conversion rules](https://developer.tbank.ru/invest/intro/useful-info/points)
also cover differing currencies. The classic client rejects a bond limit that would need FX conversion.

Reviewed 2026-12-17 against [release 1.55](https://developer.tbank.ru/invest/release/latest).
The [field table](https://developer.tbank.ru/invest/intro/developer/table_order_currency)
specifies currency for bond limits and points for futures limits and both bond and
futures stops. The conversion guide above lists settlement currency for both
stop inputs. The [stop request schema](https://developer.tbank.ru/invest/api/stop-orders-service-post-stop-order)
explicitly allows points for these two classes. The client chooses `PRICE_TYPE_POINT`
for both stops and futures limits, and `PRICE_TYPE_CURRENCY` for bond limits.
Conflicting price conventions and missing point increments block submission.
[PostOrder responses](https://developer.tbank.ru/invest/services/orders/methods)
report the exchange order ID and executed lots. [PostStopOrder responses](https://developer.tbank.ru/invest/services/stop-orders/stoporders)
identify the stop. Confirm activation and prices separately. A recorded request
alone cannot prove broker interpretation.

| Field | Fixture value | Unit |
| --- | ---: | --- |
| PostOrder limit `price` and returned `initialSecurityPrice` | 780 | Clean settlement currency |
| GetOrderState `initialSecurityPrice` | 97.5 | Points. The currency field alone does not establish cash units. |
| PostStopOrder `price` and `stopPrice` | 97.5 | Points |
| GetStopOrders `price` and `stopPrice` | 780 | Settlement currency |
| GetOrderState `stages[].price` | 97.5 | Points, even in a MoneyValue |
| GetOrderState `executedOrderPrice` | 783 | Settlement currency including 3 of accrued interest |

For active orders, Overview reads the [ask for a buy and the bid for a sell](https://developer.tbank.ru/invest/services/quotes/marketdata).
It exposes `currentPriceUnit` and `initialPriceUnit` separately. Both bond and
futures books quote points. [GetOrders](https://developer.tbank.ru/invest/services/orders/methods)
and GetOrderState both return OrderState records, but the provider table only
defines initial price units for GetOrderState. The [synthetic cases](test_portfolio_allocations.py)
retain the reported value and currency, mark the initial unit as unverified
and withhold the percentage for bonds and futures. For currency pairs the
nominal scale is unverified, so the report withholds the book unit and percentage.

[Active reservations](test_pending_reservations.py) use only the remaining lots
of new and partially filled orders. Inconsistent status, counts or direction
block closes for that FIGI. Missing FIGIs, repeated order IDs and conflicting
catalogue identities require a new snapshot before closing. The [OrderState
and OrderStage fields](https://developer.tbank.ru/invest/services/orders/methods)
use lots for both `lotsExecuted` and stage `quantity`. Supplied stages must
reconcile before a close. An empty GetPositions response can be valid but
cannot authorize a security or futures close. Legacy blocked-only records
can constrain a holding without an active order. With an active order, an
explicit free balance is required. A standalone book read can match an
explicit FIGI with a previously unknown UID. Ordering still requires the
reported UID to agree with the local catalogue.

The [wire test](test_tinvest_compatibility.py) sends method-specific **caller inputs**
through the real order builders to a recording transport. It checks prepared JSON and
reads synthetic replies. The caller supplies the appropriate unit for each method.
A direct comparison of a book price of 97.5 with a listed stop of 780 gives −87.5% instead of 0%.
The [Overview regression](test_portfolio_allocations.py) checks that the same ask
and stop produce 780 and 0% for a buy. A bid of 96.525 gives 772.20 and −1% for
a sell. An unavailable comparison keeps the stop and omits the percentage [#180].
Keep accrued interest separate from clean price and
fees [#179]. OrderStage quantity counts lots in the pinned schema, while stream
OrderTrade quantity counts units. Do not use a later lot size to reconstruct a fill.

Before release, exercise precision and price-unit validation [#179], identity changes
[#178], lost acknowledgments [#174], failures and throttling [#176], and overlapping
operation pages [#180] in the [connector suite](test_TInvestREST.py) and [#173].
The [provider warns](https://developer.tbank.ru/invest/services/operations/operations_problems)
that operation IDs may change. The legacy method cannot be replaced by a URL edit.
Release 1.55 adds optional client information, stop retention on position close and
bulk cancellation. The first two remain outside this subset.

## Shared order controls

Use `TInvest(sandbox=..., accountId=...)` with an explicit ID. Each control
requests fresh account evidence. Both write operations require full access and
a fresh canonical UUID. Persist that UUID before sending. Never submit again
after a timeout. Reconcile with `ReconcileOrder(order_id, id_type="request")`
or supply an exchange ID with `id_type="exchange"`.

- `PostOrderAsync` takes a request UUID, Buy or Sell, a FIGI or UID, lots and
  an optional Decimal limit in settlement currency per instrument. It does
  no tick rounding. This path requires a verified share, an exact positive
  price increment, non-margin lot capacity and normal trading permission for
  the selected order type. Each submission rechecks instrument terms, market
  status and current account limits. Bonds, derivatives, instruments requiring
  qualification or tests, and unverified terms are unsupported under
  [#177](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177).
  The [asynchronous acknowledgement](https://developer.tbank.ru/invest/services/orders/async)
  requires the exact request key and explicit status. The intent ID is optional.
  Only the observed order state establishes fills. A best-price-only session
  cannot authorize a market or limit order.
- `CancelOrders` takes a fresh cancellation UUID, Buy or Sell, and an exact
  tuple of one to ten regular order IDs in one namespace. Optional instrument
  selectors (up to ten FIGIs or UIDs) must match the selected instruments.
  The client checks instruments locally because the provider leaves the
  combination of filter arrays unspecified. The native request sends only
  the verified order ID array and direction. No account-wide, instrument-only
  or stop cancellation is available through this command.
- Each result keeps the acknowledgement separate from observed states in
  input order. Missing or conflicting states remain unresolved. Check executed
  lots even on cancelled orders. A late fill can change the position.
- Existing `Trade`, `Order`, listing and single cancellation commands retain
  their shared routes. Native replacement stays unavailable in both modes
  until [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109)
  and [#236](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/236)
  establish DAY eligibility, final-fill accounting and stale-state guards.
  No implicit cancel and repost.

Use `tksbrokerapi orders --help` for the shared CLI. The following syntax
uses placeholders. The submit and cancel commands change sandbox orders.
Omitting `--sandbox` selects live mode. Use `state` for read-only recovery.
The [exit codes](../docs/exit-codes.md) distinguish a verified rejection (63),
an unresolved write (64), denied access (65) and partial cancellation after a
late fill (70). A reporting or cleanup failure after an observed successful write
returns 9 with a recovery notice. Check every state before placing another order.

```text
tksbrokerapi orders --sandbox --account-id ID submit UUID Buy FIGI 1 --limit PRICE
tksbrokerapi orders --sandbox --account-id ID state request UUID
tksbrokerapi orders --sandbox --account-id ID cancel NEW_UUID Buy exchange ID1 ID2
```

## Updating this review

Run `python -m pytest --disable-socket -q tests/test_tinvest_compatibility.py`.
The runtime inventory checks installed Python RPC paths, including dynamic instrument
methods. The separate sandbox inventory parses the helper in a checkout without running
it. A missing helper fails in the checkout. Offline wheel staging [#183] excludes those
scripts, so only that inventory check skips there. The runtime and wire tests still run.

Extract the protobuf sources and their imports from the [provider's 1.55 contract artifact](https://repo.maven.apache.org/maven2/ru/tinkoff/piapi/java-sdk-grpc-contract/1.55/java-sdk-grpc-contract-1.55.jar)
into a local directory. Run `python tests/check_tinvest_proto.py /path/to/contracts`
for the 49 RPC names using only the standard library. The older 1.43 snapshot
predates `CancelOrders` and `CancelSandboxOrders`.

```bash
python tests/check_tinvest_proto.py /path/to/contracts --protoc protoc
```

The checker verifies regular and sandbox signatures for PostOrder, PostOrderAsync,
GetOrderState, GetOrders, ReplaceOrder, CancelOrder, CancelOrders, GetOrderPrice,
GetMaxLots, PostStopOrder, GetStopOrders and CancelStopOrder. It compiles the corresponding synthetic request and response
pairs, including basic market, minimal market and resting limit acknowledgements.
GetOrderState returns `OrderState`, which includes `stages`. PostOrder and ReplaceOrder
return `PostOrderResponse`, whose execution quantity is `lotsExecuted`.
The HTTP tests replay the schema-checked examples and independently verify scope,
lot counts, identifiers, price units and missing versus explicit zero fees.
Legacy extensions and deliberately invalid responses stay in separate cases.
Update the reviewed revision, release, limits, statuses, linked issues and wire
fixtures when changing the connector. Confirm deprecations, enums and field semantics against the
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
[#473]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/473

[#477]: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477
