# T-Invest sandbox contract

Reviewed 2026-12-16 for [issue #473](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/473).
The provider artifact is
[`sandbox.proto` at `3eaf23a`](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/sandbox.proto),
Git blob `06c19fda435ecacd5bca4c56615df529e4a78a49`, SHA-256
`361cb39aae58cc2e7d5349f39b9ff57a1151d71b9c3b9cbf344f17b058deb404`.
It declares 20 unary methods. The provider portal separately advertises
[`CancelSandboxOrders`](https://developer.tbank.ru/invest/api/sandbox-service-cancel-sandbox-orders),
giving the 21-row baseline requested by the owner. No current machine-readable
provider artifact declares that extra request or response. It therefore remains
blocked; a client-side loop must not be presented as native bulk cancellation.

Every route below is a JSON `POST` to
`https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1.SandboxService/<method>`.
Only a sandbox credential is valid. There is no live fallback. Account-scoped
reads require access to that account. Funding and closure additionally require
an explicit ID verified in the same environment. Standard CI uses synthetic
fixtures and never opens a broker connection.

## Capability matrix

`Planned` means the row has an owner but no completed 2.x public binding on this
baseline. `Shared` means the user-facing behavior must reuse the normal account,
portfolio, history or order contract. `Adapter` identifies an existing 2.x read.
`Blocked` forbids dispatch. Only read-only rows are safe to retry, subject to the
normal bounded transport policy. A lost mutation reply is unresolved, not success.

| RPC | Schema | Public Python / CLI coverage | Permission | Request → response | Effect / retry | Owner / offline test |
| --- | --- | --- | --- | --- | --- | --- |
| `OpenSandboxAccount` | `OpenSandboxAccountRequest` → `OpenSandboxAccountResponse` | Planned `TInvest.OpenSandboxAccount`; `--open-account --account-name` | Sandbox token; no bound account | optional `name` → `accountId` | Creates account; never replay | [#474](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/474) / `test_sandbox_accounts.py` |
| `GetSandboxAccounts` | `GetAccountsRequest` → `GetAccountsResponse` | Planned shared `TInvest.GetAccounts`; `--accounts` | Sandbox token; no bound account | account status filter → `accounts[]` | Read-only; bounded retry | [#474](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/474) / `test_sandbox_accounts.py` |
| `CloseSandboxAccount` | `CloseSandboxAccountRequest` → `CloseSandboxAccountResponse` | Planned `TInvest.CloseSandboxAccount`; `--close-account --confirm-close` | Explicit verified sandbox ID | `accountId` → empty response | Closes selected account; never replay | [#476](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/476) / `test_sandbox_close.py` |
| `PostSandboxOrder` | `PostOrderRequest` → `PostOrderResponse` | Planned shared order submission; existing legacy API is not 2.x coverage | Bound sandbox account with trade access | instrument, lots, side, type, idempotency key, optional price → receipt | Places order; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `PostSandboxOrderAsync` | `PostOrderAsyncRequest` → `PostOrderAsyncResponse` | Planned shared async submission; no CLI binding yet | Bound sandbox account with trade access | order fields and idempotency key → accepted async receipt | Places order; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `ReplaceSandboxOrder` | `ReplaceOrderRequest` → `PostOrderResponse` | Planned shared replacement from [#462](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/462); no CLI binding yet | Explicit bound account and original order | account/order IDs, new idempotency key, lots and price → replacement receipt | Replaces order; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrders` | `GetOrdersRequest` → `GetOrdersResponse` | Planned shared active-order read; overview is not full coverage | Bound sandbox account | `accountId` plus optional filters → `orders[]` | Read-only; bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `CancelSandboxOrder` | `CancelOrderRequest` → `CancelOrderResponse` | Planned shared single cancellation | Explicit bound account and order ID | account/order IDs → cancellation time | Cancels one order; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrderState` | `GetOrderStateRequest` → `OrderState` | Planned shared reconciliation from [#443](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/443) | Bound sandbox account | account/order ID and ID type → order state and fills | Read-only reconciliation; bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrderPrice` | `GetOrderPriceRequest` → `GetOrderPriceResponse` | Planned shared preview from [#461](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/461); no CLI binding | Bound sandbox account | account, instrument, side, lots and price → provisional totals and fees | Read-only estimate; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPositions` | `PositionsRequest` → `PositionsResponse` | Planned shared positions read; overview is not full coverage | Bound sandbox account | `accountId` → money, securities, futures and options | Read-only; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperations` | `OperationsRequest` → `OperationsResponse` | Planned deprecated shared history compatibility; cursor API preferred | Bound sandbox account | account, interval, state and instrument filter → `operations[]` | Read-only; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperationsByCursor` | `GetOperationsByCursorRequest` → `GetOperationsByCursorResponse` | Planned shared paged history | Bound sandbox account | account, interval, cursor, limit and filters → items, cursor, `hasNext` | Read-only page; bounded retry with overlap checks | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPortfolio` | `PortfolioRequest` → `PortfolioResponse` | Adapter `TInvest.ReadPortfolio`; CLI `--overview` | Verified bound sandbox account | account and optional currency → portfolio totals and positions | Read-only; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_tinvest_facade.py` |
| `SandboxPayIn` | `SandboxPayInRequest` → `SandboxPayInResponse` | Planned `TInvest.SandboxPayIn`; `--pay-in` | Explicit verified sandbox ID | `accountId`, positive RUB `MoneyValue` ≤ 30,000,000 → broker balance | Credits virtual funds; never replay | [#475](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/475) / `test_sandbox_pay_in.py` |
| `GetSandboxWithdrawLimits` | `WithdrawLimitsRequest` → `WithdrawLimitsResponse` | Planned shared withdrawal-limit read; does not enable withdrawal | Bound sandbox account | `accountId` → available and blocked money | Read-only; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxMaxLots` | `GetMaxLotsRequest` → `GetMaxLotsResponse` | Planned shared max-lots estimate | Bound sandbox account | account, instrument and price → buy/sell limits | Read-only estimate; bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `PostSandboxStopOrder` | `PostStopOrderRequest` → `PostStopOrderResponse` | Planned shared stop submission | Bound sandbox account with trade access | instrument, lots, side, prices, type, expiry and idempotency key → stop ID | Places stop; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `GetSandboxStopOrders` | `GetStopOrdersRequest` → `GetStopOrdersResponse` | Planned shared active-stop read | Bound sandbox account | `accountId` plus status filter → `stopOrders[]` | Read-only; bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `CancelSandboxStopOrder` | `CancelStopOrderRequest` → `CancelStopOrderResponse` | Planned shared stop cancellation | Explicit bound account and stop ID | account/stop IDs → cancellation time | Cancels one stop; never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `CancelSandboxOrders` | Portal-only `CancelOrdersRequest` → `CancelOrdersResponse`; absent from pinned schema | Blocked; no native Python or CLI claim and no client-side emulation | Unknown until machine-readable contract is pinned | Unverified | Dispatch blocked | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / schema discrepancy test |

## Schema guard

[`sandbox_contract.py`](../tksbrokerapi/connectors/tinvest/sandbox_contract.py) is
an inert inventory, not a transport. Its tests parse the pinned provider service
and fail on any unreviewed addition, removal or changed message type. The owned
lifecycle validator distinguishes an absent field from zero, rejects malformed
`MoneyValue`, foreign account IDs, non-RUB or excessive funding and the
portal-only method before dispatch. Shared message validation remains with each
normal connector operation; #477 and #478 must pin their imported schemas and
synthetic wire fixtures before enabling those routes.

No automated check in this file is independent functional acceptance. Sandbox
mutation remains restricted to a separately authorized owner run under #183.
