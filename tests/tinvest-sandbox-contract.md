# T-Invest sandbox contract

Reviewed 2026-12-16 for [issue #473](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/473).
The [provider service index](https://developer.tbank.ru/invest/api/sandbox-service)
and [request and response reference](https://developer.tbank.ru/invest/intro/developer/sandbox/methods)
list 21 methods. [Release 1.55](https://developer.tbank.ru/invest/release/latest)
adds bulk cancellation to the sandbox. The [1.55 provider artifact](https://repo.maven.apache.org/maven2/ru/tinkoff/piapi/java-sdk-grpc-contract/1.55/java-sdk-grpc-contract-1.55.jar)
(`ru.tinkoff.piapi:java-sdk-grpc-contract:1.55`, published 2026-12-09)
confirms all 21 signatures. The [older 1.43 archive](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/sandbox.proto)
covers only 20. The package uses the v1 service name in both releases.

| File | SHA-256 |
| --- | --- |
| java-sdk-grpc-contract-1.55.jar | `f214a76af55d5ff36a8e231d02cf23d90519e134ac108b0ef591d0bce16ed023` |
| sandbox.proto | `533a3e20ebb1f126a2b0e99879640d49497b0a8fc0a9cac8ee45b9cd1571fdb3` |
| orders.proto | `ed04bbffc26a018eca86106c40e7ecda4d20eb5e5f66ededcce95a46dadbb2b8` |

The [bulk cancellation request](https://developer.tbank.ru/invest/api/sandbox-service-cancel-sandbox-orders)
requires `accountId` and `idempotencyKey` (UID, up to 36 characters). It accepts
`instrumentIds` and `orderId` arrays (up to 10 each), `direction` and `orderIdType`.
The [shared response](https://developer.tbank.ru/invest/services/orders/methods)
returns `orderRequestId` (`order_request_id` in the proto). The acknowledgement
identifies the request. Each order still requires reconciliation.
[#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478)
owns the scope checks and dispatch. See [scoped native batch behavior](tinvest-compatibility.md#shared-order-controls).

## Routing and account boundaries

Select the [sandbox host](https://developer.tbank.ru/invest/intro/developer/sandbox/url_difference)
`https://sandbox-invest-public-api.tbank.ru/rest` before any I/O. Use JSON
`POST /tinkoff.public.invest.api.contract.v1.<service>/<method>` on this host.
The RPC column names provider capabilities under `SandboxService`. A shared
route named below uses the same sandbox host. The existing
[compatibility matrix](tinvest-compatibility.md) tracks the legacy routes.
Test helpers do not establish public support. No live fallback is permitted.

Follow [session settings](../docs/adr/0006-session-settings.md),
[facade ownership](../docs/adr/0008-broker-facade.md) and
[account discovery](../docs/adr/0011-account-discovery.md). Under
[#481](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/481), an omitted
token resolves only from `TKS_SANDBOX_TOKEN` in sandbox and only from
`TKS_API_TOKEN` in live mode. An explicit valid value wins for that invocation.
Both modes keep one public operation and argument set for shared capabilities.

The Python facade and [CLI](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/479)
implement listing, opening, funding and explicit closure. Use exactly one action per command.

- `GetAccounts() -> AccountDirectory` and `--accounts` return scoped entries
  without selecting a default. Only a complete, current directory may authorize selection.
- `OpenSandboxAccount(name: str | None = None) -> AccountRef` and
  `--open-account [--account-name NAME]` work with zero accounts. Verify the
  returned `account_id` against a fresh directory. Names never authorize writes.
- `SandboxPayIn(*, accountId: str, amount: Decimal, currency: str = "RUB")`
  returns a receipt with the broker's exact `balance` and currency. The
  CLI action is `--account-id ID --pay-in AMOUNT`. Enforce
  [the RUB cap](https://developer.tbank.ru/invest/intro/developer/sandbox) per request.
  A later intentional deposit credits the same account again. Compare two fresh
  positions snapshots with the receipt. `delta_matches` is true for agreement,
  false for a discrepancy, and `None` for incomplete observations. Missing RUB
  is unknown. A matching delta alone cannot prove who changed the balance.
- `CloseSandboxAccount(*, accountId: str)` and
  `--account-id ID --close-account --confirm-close` confirm the selected ID
  is no longer open after HTTP 200 and an empty JSON object. Up to three
  read-only directory checks verify closure and the other open accounts.
  A lost acknowledgment stays unresolved even after removal. A successful
  or uncertain close retires the affected binding and blocks further deposits
  and close attempts for that ID in the same context. Use `GetAccounts()`
  for reconciliation. Ending the context only releases local resources.

All three mutations require explicit sandbox mode. Funding and closure require
a caller-supplied ID and a fresh check of provider, environment, open state and
write access. A configured or inferred ID cannot grant permission. Reject invalid
input, missing credentials and unavailable capabilities locally. Reject access or
identity conflicts before writing. Distinguish broker rejection from an unknown
outcome after dispatch. Reconcile the latter by reading state, never by replaying
a mutation. The CLI reports failures on stderr with a nonzero exit and no secrets.
An open prints the returned ID. A deposit prints the broker balance in RUB.
A warning on stderr explains a discrepancy or incomplete balance observations.
A close prints the confirmed ID. The CLI never prompts for an account or infers
consent from a stored ID. Use the full option names.

The [CLI exit-code reference](../docs/exit-codes.md) defines the account management
statuses and explains how to migrate wrappers from the sandbox draft.

Standard CI uses synthetic fixtures only. See `test_sandbox_cli.py` and
`test_sandbox_cli_failures.py` for exact commands, outcomes and redaction checks.

## Capability matrix

`Planned` means the row has an owner but no completed 2.x public binding on this
baseline. `Shared` means the user-facing behavior must reuse the normal account,
portfolio, history or order contract. `Adapter` identifies an existing 2.x operation.
`Blocked` forbids dispatch. Only read-only rows are safe to retry, subject to the
normal bounded transport policy. A lost mutation reply is unresolved, not success.

| RPC | Schema | Public Python / CLI coverage | Permission | Request → response | Effect / retry | Owner / offline test |
| --- | --- | --- | --- | --- | --- | --- |
| `OpenSandboxAccount` | `OpenSandboxAccountRequest` → `OpenSandboxAccountResponse` | Adapter `TInvest.OpenSandboxAccount`, CLI `--open-account [--account-name NAME]` | Sandbox token, no bound account | optional `name` → `accountId` | Creates account, never replay | [#474](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/474) / `test_sandbox_accounts.py` |
| `GetSandboxAccounts` | `GetAccountsRequest` → `GetAccountsResponse` | Shared `TInvest.GetAccounts`, existing `--accounts` via `UsersService/GetAccounts` | Sandbox token, no bound account | account status filter → `accounts[]` | Read-only, bounded retry | [#474](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/474) / `test_sandbox_accounts.py` |
| `CloseSandboxAccount` | `CloseSandboxAccountRequest` → `CloseSandboxAccountResponse` | Adapter `TInvest.CloseSandboxAccount`, CLI `--close-account --confirm-close` | Explicit verified sandbox ID | `accountId` → empty response and verified directory | Closes selected account, never replay | [#476](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/476) / `test_sandbox_close.py` |
| `PostSandboxOrder` | `PostOrderRequest` → `PostOrderResponse` | DAY limit fallback in `TinkoffBrokerServer.ReplaceOrder`. Shared `Trade` / `Order`, `--trade` / `--order` use `OrdersService/PostOrder` | Bound sandbox account with trade access | instrument, lots, side, type, idempotency key, optional price → receipt | Places order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478), [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109) / `test_sandbox_orders.py`, `test_tinvest_order_replacement.py` |
| `PostSandboxOrderAsync` | `PostOrderAsyncRequest` → `PostOrderAsyncResponse` | Shared `TInvest.PostOrderAsync`, `orders submit` for verified shares only [#177](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177) | Bound sandbox account with trade access | order fields and idempotency key → accepted async receipt | Places order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `ReplaceSandboxOrder` | `ReplaceOrderRequest` → `PostOrderResponse` | Blocked native operation. [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109) uses explicit cancellation, state reconciliation and repost for DAY limit orders. | Explicit bound account and original order | account/order IDs, new idempotency key, lots and price → replacement receipt | Non-atomic cancellation and order creation | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478), [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109) / `test_sandbox_orders.py`, `test_tinvest_order_replacement.py` |
| `GetSandboxOrders` | `GetOrdersRequest` → `GetOrdersResponse` | Native batch preflight and shared `RequestPendingOrders`, `--overview-orders` via `OrdersService/GetOrders` | Bound sandbox account | `accountId` plus optional filters → `orders[]` | Read-only, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `CancelSandboxOrder` | `CancelOrderRequest` → `CancelOrderResponse` | DAY limit fallback in `TinkoffBrokerServer.ReplaceOrder`. Shared `CloseOrders`, `--cancel-order` use `OrdersService/CancelOrder` | Explicit bound account and order ID | account/order IDs → cancellation time | Cancels one order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478), [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109) / `test_sandbox_orders.py`, `test_tinvest_order_replacement.py` |
| `GetSandboxOrderState` | `GetOrderStateRequest` → `OrderState` | Shared `TInvest.ReconcileOrder`, `orders state`, legacy `ReconcileOrder` and the DAY replacement fallback | Bound sandbox account | account/order ID and ID type → order state and fills | Read-only reconciliation, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478), [#109](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/109) / `test_sandbox_orders.py`, `test_tinvest_order_replacement.py` |
| `GetSandboxOrderPrice` | `GetOrderPriceRequest` → `GetOrderPriceResponse` | Adapter `TInvest.ReadOrderPrice`, no dedicated CLI | Bound sandbox account | account, instrument, side, lots and price → provisional totals and fees | Read-only estimate, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPositions` | `PositionsRequest` → `PositionsResponse` | Adapter `TInvest.ReadPositions`, also used for pay-in evidence via the same RPC. Legacy `RequestPositions`, `--overview` via `OperationsService/GetPositions` | Explicit verified or bound sandbox account | `accountId` → money, securities, futures and options | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperations` | `OperationsRequest` → `OperationsResponse` | Adapter `TInvest.ReadOperations`. Legacy `Deals`, `--deals` via `OperationsService/GetOperations` (deprecated) | Bound sandbox account | account, interval, state and instrument filter → `operations[]` with request-bound scope (no account echo in v1.55) | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperationsByCursor` | `GetOperationsByCursorRequest` → `GetOperationsByCursorResponse` | Adapter `TInvest.ReadOperationsByCursor`, no dedicated CLI | Bound sandbox account | account, interval, cursor, limit and filters → items with required `brokerAccountId`, cursor, `hasNext` | Read-only page, bounded retry with overlap checks | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPortfolio` | `PortfolioRequest` → `PortfolioResponse` | Adapter `TInvest.ReadPortfolio` via `SandboxService/GetSandboxPortfolio`, legacy `--overview` uses `OperationsService/GetPortfolio` | Verified bound sandbox account | account and optional currency → portfolio totals and positions | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_tinvest_facade.py` |
| `SandboxPayIn` | `SandboxPayInRequest` → `SandboxPayInResponse` | Adapter `TInvest.SandboxPayIn`, CLI `--pay-in` | Explicit verified sandbox ID | `accountId`, positive RUB `MoneyValue` ≤ 30,000,000 → broker balance | Credits virtual funds, never replay | [#475](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/475) / `test_sandbox_pay_in.py` |
| `GetSandboxWithdrawLimits` | `WithdrawLimitsRequest` → `WithdrawLimitsResponse` | Adapter `TInvest.ReadWithdrawLimits`. Legacy `RequestLimits`, `--limits` via `OperationsService/GetWithdrawLimits` | Bound sandbox account | `accountId` → available and blocked money | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxMaxLots` | `GetMaxLotsRequest` → `GetMaxLotsResponse` | Adapter `TInvest.ReadMaxLots`, no dedicated CLI | Bound sandbox account | account, instrument and price → buy/sell limits | Read-only estimate, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `PostSandboxStopOrder` | `PostStopOrderRequest` → `PostStopOrderResponse` | Shared `Order`, `--buy-stop` / `--sell-stop` via `StopOrdersService/PostStopOrder` | Bound sandbox account with trade access | instrument, lots, side, prices, type, expiry and idempotency key → stop ID | Places stop, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxStopOrders` | `GetStopOrdersRequest` → `GetStopOrdersResponse` | Shared `RequestStopOrders`, `--overview-orders` via `StopOrdersService/GetStopOrders` | Bound sandbox account | `accountId` plus status filter → `stopOrders[]` | Read-only, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `CancelSandboxStopOrder` | `CancelStopOrderRequest` → `CancelStopOrderResponse` | Shared `CloseOrders`, `--cancel-order` via `StopOrdersService/CancelStopOrder` | Explicit bound account and stop ID | account/stop IDs → cancellation time | Cancels one stop, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `CancelSandboxOrders` | `CancelOrdersRequest` → `CancelOrdersResponse` | Shared `TInvest.CancelOrders`, `orders cancel` with explicit scoped IDs | Explicit bound account with trade access | Account, key and filters → `orderRequestId` | One native write, never replay, reconcile every target | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `check_sandbox_proto.py`, `test_sandbox_orders.py` |

## Schema guard

Verify the JAR digest above, then extract the original LF files
`sandbox.proto`, `common.proto`, `operations.proto`, `orders.proto`,
`stoporders.proto`, `users.proto` and `google/api/field_behavior.proto`.
Supply the standard Google protobuf imports in the same root.
Run `python -m tests.check_sandbox_proto /path/to/contracts` from the checkout.
Pass `--protoc /path/to/protoc` to select the compiler (tested with libprotoc 35.1).
The optional check verifies seven extracted file hashes, 21 service signatures,
six lifecycle, two bulk and one asynchronous message round trips, and four malformed controls.
The checker also inspects the asynchronous field annotations directly.
The [archived schema](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/orders.proto)
requires `order_request_id` and `execution_report_status`, with optional
`trade_intent_id`. The [current method table](https://developer.tbank.ru/invest/services/orders/methods)
lists all three. The [sandbox REST example](https://developer.tbank.ru/invest/api/sandbox-service-post-sandbox-order-async)
omits the status. Such a response remains unconfirmed and triggers only a state read.
Run the optional checker against the pinned 1.55 files before claiming artifact-level parity.
A changed snapshot requires review. This adds no CI dependency.

[`sandbox_contract.py`](../tksbrokerapi/connectors/tinvest/sandbox_contract.py)
records provider signatures without opening a transport. Tests reject additions,
removals and type changes. The lifecycle validator distinguishes missing fields
from zero and rejects malformed money, foreign account IDs, non-RUB or excessive
funding and bulk cancellation. The owning connectors validate shared operations.

No automated check in this file is independent functional acceptance. Sandbox
mutation remains restricted to a separately authorized owner run under #183.
