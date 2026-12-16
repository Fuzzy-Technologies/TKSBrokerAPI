# T-Invest sandbox contract

Reviewed 2026-12-16 for [issue #473](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/473).
The [provider service index](https://developer.tbank.ru/invest/api/sandbox-service)
and [request and response reference](https://developer.tbank.ru/invest/intro/developer/sandbox/methods)
list 21 methods. The archived 1.43
[`sandbox.proto` at `3eaf23a`](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/sandbox.proto),
Git blob `06c19fda435ecacd5bca4c56615df529e4a78a49`, SHA-256
`361cb39aae58cc2e7d5349f39b9ff57a1151d71b9c3b9cbf344f17b058deb404`,
declares 20. The [release page](https://developer.tbank.ru/invest/release/latest)
showed 1.55 at review. The archive alone cannot establish the latest v1 schema.

The [bulk cancellation request](https://developer.tbank.ru/invest/api/sandbox-service-cancel-sandbox-orders)
requires `accountId` and `idempotencyKey` (UID, up to 36 characters). It lists
`instrumentIds` and `orderId` filters (up to 10 each), `direction` and `orderIdType`.
The [shared response](https://developer.tbank.ru/invest/services/orders/methods)
identifies the request via `order_request_id`. An acknowledgement does not prove
that each order was cancelled. [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478)
must pin and verify the current provider definition in both directions before
enabling native bulk dispatch. Neither a cancellation loop nor the cancel-and-repost
sequence in [#462](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/462)
proves native bulk or replacement support.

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

| Exit | Account management outcome |
| --- | --- |
| 0 | Confirmed result. Review any balance warning. |
| 2 | Invalid input, incompatible actions or logging setup failure. |
| 3 | Explicit provider refusal. |
| 4 | Unresolved write. Reconcile read-only before any further action. |
| 255 | Credential, verification or client failure. Check state before continuing. |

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
| `PostSandboxOrder` | `PostOrderRequest` → `PostOrderResponse` | Shared `Trade` / `Order`, `--trade` / `--order` via `OrdersService/PostOrder` | Bound sandbox account with trade access | instrument, lots, side, type, idempotency key, optional price → receipt | Places order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `PostSandboxOrderAsync` | `PostOrderAsyncRequest` → `PostOrderAsyncResponse` | Planned shared async submission, no current CLI | Bound sandbox account with trade access | order fields and idempotency key → accepted async receipt | Places order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `ReplaceSandboxOrder` | `ReplaceOrderRequest` → `PostOrderResponse` | Planned native replacement, no current CLI | Explicit bound account and original order | account/order IDs, new idempotency key, lots and price → replacement receipt | Replaces order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrders` | `GetOrdersRequest` → `GetOrdersResponse` | Shared `RequestPendingOrders`, `--overview-orders` via `OrdersService/GetOrders` | Bound sandbox account | `accountId` plus optional filters → `orders[]` | Read-only, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `CancelSandboxOrder` | `CancelOrderRequest` → `CancelOrderResponse` | Shared `CloseOrders`, `--cancel-order` via `OrdersService/CancelOrder` | Explicit bound account and order ID | account/order IDs → cancellation time | Cancels one order, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrderState` | `GetOrderStateRequest` → `OrderState` | Shared `ReconcileOrder` via `OrdersService/GetOrderState`, no dedicated CLI | Bound sandbox account | account/order ID and ID type → order state and fills | Read-only reconciliation, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_orders.py` |
| `GetSandboxOrderPrice` | `GetOrderPriceRequest` → `GetOrderPriceResponse` | Planned shared preview from [#461](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/461), no CLI binding | Bound sandbox account | account, instrument, side, lots and price → provisional totals and fees | Read-only estimate, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPositions` | `PositionsRequest` → `PositionsResponse` | Adapter checks pay-in evidence in `test_sandbox_pay_in.py`. Shared `RequestPositions`, `--overview` via `OperationsService/GetPositions` | Explicit verified or bound sandbox account | `accountId` → money, securities, futures and options | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperations` | `OperationsRequest` → `OperationsResponse` | Shared `Deals`, `--deals` via `OperationsService/GetOperations` (deprecated) | Bound sandbox account | account, interval, state and instrument filter → `operations[]` | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxOperationsByCursor` | `GetOperationsByCursorRequest` → `GetOperationsByCursorResponse` | Planned shared cursor history, no current CLI | Bound sandbox account | account, interval, cursor, limit and filters → items, cursor, `hasNext` | Read-only page, bounded retry with overlap checks | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxPortfolio` | `PortfolioRequest` → `PortfolioResponse` | Adapter `TInvest.ReadPortfolio` via `SandboxService/GetSandboxPortfolio`, legacy `--overview` uses `OperationsService/GetPortfolio` | Verified bound sandbox account | account and optional currency → portfolio totals and positions | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_tinvest_facade.py` |
| `SandboxPayIn` | `SandboxPayInRequest` → `SandboxPayInResponse` | Adapter `TInvest.SandboxPayIn`, CLI `--pay-in` | Explicit verified sandbox ID | `accountId`, positive RUB `MoneyValue` ≤ 30,000,000 → broker balance | Credits virtual funds, never replay | [#475](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/475) / `test_sandbox_pay_in.py` |
| `GetSandboxWithdrawLimits` | `WithdrawLimitsRequest` → `WithdrawLimitsResponse` | Shared `RequestLimits`, `--limits` via `OperationsService/GetWithdrawLimits` | Bound sandbox account | `accountId` → available and blocked money | Read-only, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `GetSandboxMaxLots` | `GetMaxLotsRequest` → `GetMaxLotsResponse` | Planned shared max-lots estimate, no current CLI | Bound sandbox account | account, instrument and price → buy/sell limits | Read-only estimate, bounded retry | [#477](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/477) / `test_sandbox_reads.py` |
| `PostSandboxStopOrder` | `PostStopOrderRequest` → `PostStopOrderResponse` | Shared `Order`, `--buy-stop` / `--sell-stop` via `StopOrdersService/PostStopOrder` | Bound sandbox account with trade access | instrument, lots, side, prices, type, expiry and idempotency key → stop ID | Places stop, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `GetSandboxStopOrders` | `GetStopOrdersRequest` → `GetStopOrdersResponse` | Shared `RequestStopOrders`, `--overview-orders` via `StopOrdersService/GetStopOrders` | Bound sandbox account | `accountId` plus status filter → `stopOrders[]` | Read-only, bounded retry | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `CancelSandboxStopOrder` | `CancelStopOrderRequest` → `CancelStopOrderResponse` | Shared `CloseOrders`, `--cancel-order` via `StopOrdersService/CancelStopOrder` | Explicit bound account and stop ID | account/stop IDs → cancellation time | Cancels one stop, never replay after uncertain reply | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / `test_sandbox_stops.py` |
| `CancelSandboxOrders` | Portal-only `CancelOrdersRequest` → `CancelOrdersResponse`, absent from pinned schema | Blocked, no native Python or CLI claim and no client-side emulation | Explicit bound account with trade access, pending schema verification | account, key and filters → request acknowledgement (portal only) | Dispatch blocked | [#478](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/478) / schema discrepancy test |

## Schema guard

For an independent check, use a local copy of the pinned provider contracts
with original LF bytes and their Google imports under the same root. Run
`python -m tests.check_sandbox_proto /path/to/contracts` from the checkout.
Pass `--protoc /path/to/protoc` to select the compiler (tested with libprotoc 3.13).
This checks the supplied service inventory, hashes of `sandbox.proto` and
`common.proto`, six lifecycle message round trips and two malformed controls.
A changed snapshot requires review. This optional check adds no CI dependency.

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
