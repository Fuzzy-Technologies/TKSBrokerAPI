"""Confine the installed CLI and SDK to one disposable T-Invest sandbox account."""

import os
import re
import signal
import sys
import time
from _thread import interrupt_main
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from threading import Lock, Timer, current_thread, main_thread
from types import FrameType
from typing import Protocol
from unittest.mock import patch
from uuid import uuid4

import requests

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi._portfolio import RUBLE_FIGI, _CashNanos
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.accounts import DecodeAccounts
from tksbrokerapi.connectors.tinvest.reads import _IsComplete
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.retry import IsRetryableTransportError
from tksbrokerapi.TKSEnums import TKS_METHOD_LIMITS
from tksbrokerapi.transport_errors import ParseSuccessPayload

SANDBOX = "https://sandbox-invest-public-api.tbank.ru/rest"
PREFIX = SANDBOX + "/tinkoff.public.invest.api.contract.v1."
INVENTORY = "UsersService/GetAccounts"
ALL = {"status": "ACCOUNT_STATUS_ALL"}
FUNDING = {"currency": "rub", "units": "100000", "nano": 0}
FIGI = "BBG004730N88"
APPLICATION_SECONDS = 480
CLEANUP_SECONDS = 100
READS = {
    "InstrumentsService": {"Shares", "Bonds", "Futures", "Etfs", "Currencies", "GetBondCoupons", "GetInstrumentBy"},
    "MarketDataService": {
        "GetCandles", "GetClosePrices", "GetLastPrices", "GetOrderBook", "GetTradingStatus", "GetTradingStatuses",
    },
    "UsersService": {"GetAccounts", "GetInfo", "GetMarginAttributes", "GetUserTariff"},
    "OperationsService": {"GetOperations", "GetPortfolio", "GetPositions", "GetWithdrawLimits"},
    "OrdersService": {"GetOrders", "GetOrderState"},
    "StopOrdersService": {"GetStopOrders"},
    "SandboxService": {
        "GetSandboxOrders", "GetSandboxOrderState", "GetSandboxPositions", "GetSandboxPortfolio",
        "GetSandboxOperations", "GetSandboxOperationsByCursor", "GetSandboxWithdrawLimits",
        "GetSandboxMaxLots", "GetSandboxOrderPrice", "GetSandboxStopOrders",
    },
}
LIFECYCLE = {"OpenSandboxAccount", "SandboxPayIn", "CloseSandboxAccount"}
SUBMIT = {"PostOrder", "PostStopOrder", "PostSandboxOrderAsync"}
CANCEL = {"CancelOrder", "CancelStopOrder", "CancelSandboxOrders"}
WRITES = {
    "SandboxService": LIFECYCLE | {"PostSandboxOrderAsync", "CancelSandboxOrders"},
    "OrdersService": {"PostOrder", "CancelOrder"},
    "StopOrdersService": {"PostStopOrder", "CancelStopOrder"},
}
ACTIVE = {
    "GetOrders": ("orders", "orderId"), "GetSandboxOrders": ("orders", "orderId"),
    "GetStopOrders": ("stopOrders", "stopOrderId"), "GetSandboxStopOrders": ("stopOrders", "stopOrderId"),
}


class Reporter(Protocol):
    """Run a named check and propagate failures to the cleanup boundary."""

    def Run[T](self, key: str, fn: Callable[[], T]) -> T:
        """Return the result of a successful check."""

        ...


class GuardError(RuntimeError):
    """A request or observation violated the sandbox contract."""


class TransportFailure(GuardError):
    """A network failure or HTTP status was terminal."""


class CleanupFailure(GuardError):
    """The account requires private read-only reconciliation before any further action."""


class DeadlineExceeded(GuardError):
    """The execution budget expired or the runner received a termination request."""


class _Interrupted(BaseException):
    """Escape SDK exception handlers without turning cancellation into a retry."""


def _Require(verified: bool) -> None:
    """Reject ambiguous evidence without including private data in diagnostics."""

    if not verified:
        raise GuardError


def _Identifier(value: object) -> str:
    """Reject malformed or decorated identifiers before using them as selectors."""

    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
        raise GuardError

    return value


def _Directory(payload: dict) -> dict[str, dict]:
    """Reuse the wheel's strict account contract and reject duplicate identities."""

    DecodeAccounts(payload, environment=Environment.SANDBOX, observed_at=datetime.now(UTC))
    rows = {_Identifier(row["id"]): row.copy() for row in payload["accounts"]}
    _Require(len(rows) == len(payload["accounts"]))

    return rows


def _Rub(value: object) -> int:
    """Require one exact RUB amount in billionths, including explicit zero components."""

    amount = _CashNanos(value)
    _Require(
        isinstance(value, dict) and set(value) == {"currency", "units", "nano"}
        and value["currency"] in ("RUB", "rub") and isinstance(value["units"], str)
        and re.fullmatch(r"0|-?[1-9][0-9]{0,18}", value["units"]) is not None
    )

    if amount is None:
        raise GuardError

    return amount


def _Idle(method: str, payload: dict, account: str, expected: int | None) -> int:
    """Prove a cash-only wallet or portfolio with no holdings, reservations or loading limits."""

    _Require(payload.get("accountId") == account)

    if method.endswith("Positions"):
        blocked = payload.get("blocked")
        cash = payload.get("money")
        _Require(payload.get("limitsLoadingInProgress") is False and isinstance(cash, list) and len(cash) <= 1)
        _Require(isinstance(blocked, list) and (not blocked or len(blocked) == 1 and _Rub(blocked[0]) == 0))
        _Require(all(payload.get(group, []) == [] for group in ("securities", "futures", "options")))
        amount = _Rub(cash[0]) if cash else 0

    else:
        amount = _Rub(payload.get("totalAmountPortfolio"))
        _Require(all(payload.get(group, []) == [] for group in ("virtualPositions", "blocked", "blockedGuarantee")))

        for key, value in payload.items():
            if key.startswith("totalAmount"):
                _Require(_Rub(value) == (amount if key in {"totalAmountCurrencies", "totalAmountPortfolio"} else 0))

        rows = payload.get("positions")
        _Require(isinstance(rows, list) and len(rows) <= 1)

        if rows:
            row = rows[0]
            _Require(
                row.get("instrumentType") == "currency" and row.get("figi") == RUBLE_FIGI
                and row.get("blocked", False) is False and _CashNanos(row.get("quantity")) == amount
                and all(_CashNanos(row[key]) == 0 for key in ("blockedLots", "blockedQuantity") if key in row)
                and all(_Rub(row[key]) == 0 for key in ("varMargin", "varMarginSettled") if key in row)
            )

    _Require(expected is None or amount == expected)

    return amount


def _Exchange(
    send: Callable, adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest,
    options: dict, read: bool, deadline: float, accept: Callable[[requests.Response], bool],
    acquire: Callable[[], None],
) -> requests.Response:
    """Share one retry budget between transient transport errors and a write still settling on the broker."""

    _Require(adapter.max_retries.total == 0 and bool(options.get("verify")))
    timeout = options.get("timeout") or 15
    _Require(type(timeout) in (int, float) and timeout > 0)
    options["proxies"] = {}

    for delay in ((0, 3, 5) if read else (0,)):
        if time.monotonic() + delay >= deadline:
            raise DeadlineExceeded

        if delay:
            time.sleep(delay)

        acquire()
        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise DeadlineExceeded

        options["timeout"] = min(remaining, 15, timeout)

        try:
            response = send(adapter, request, **options)
            _Require("Content-Range" not in response.headers)

            if response.status_code not in (408, 429, 500, 502, 503, 504) and accept(response):
                return response

            response.close()

        except requests.RequestException as error:
            if not IsRetryableTransportError(error):
                break

    raise TransportFailure


class Scope:
    """Hold private receipts, one-use permissions and the verified binding for this process only."""

    trading = True  # Scenarios check the selected instrument's session before asking for a write.

    def __init__(self) -> None:
        """Start unbound. The adapter guard must precede even SDK catalogue initialization."""

        token = os.environ.get("TKS_SANDBOX_TOKEN", "")
        _Require(bool(token) and token.isascii() and token.isprintable() and " " not in token)
        _Require(not {"TKS_API_TOKEN", "TKS_ACCOUNT_ID", "TKS_SANDBOX_ACCOUNT_ID"}.intersection(os.environ))
        self._bearer = "Bearer " + token
        self._name = "tks-" + uuid4().hex[:24]
        self._deadline = time.monotonic() + APPLICATION_SECONDS
        self._interrupted = False
        self._failed: type[GuardError] | None = None
        self._permit: tuple[str, str] | None = None
        self._initial: dict[str, dict] | None = None
        self._latest: dict[str, dict] | None = None
        self._owned: dict = {}
        self._receipt = ""
        self._lifecycle: set[str] = set()
        self._requests: set[str] = set()
        self._orders: dict[tuple[str, str], dict] = {}
        self._cancelled: set[tuple[str, str]] = set()
        self._pending: dict | None = None
        self._limits: dict[str, deque[float]] = {}
        self._lock = Lock()
        self._conflict = False
        self._ready = False
        self.client: broker.TinkoffBrokerServer
        self.single_account = False
        self.calls: list[tuple[str, int, dict]] = []
        self.attempts: list[str] = []

    @property
    def account(self) -> str:
        """Expose only the pinned temporary ID to scenarios."""

        return self._owned.get("id", "")

    def rpc(self, method: str, **body: object) -> dict:
        """Send a strict sandbox RPC through the same installed client and adapter as the CLI."""

        _Require(self.client.server == SANDBOX)

        return self.client.SendAPIRequest(PREFIX + method, reqType="POST", _internalBody=body, strict=True)

    def _Accounts(self, rows: dict[str, dict], *, full: bool) -> None:
        """Check every directory observation, including the CLI's own pre-write refresh."""

        if self._initial is None:
            _Require(full and all(row.get("name") != self._name for row in rows.values()))
            # A runner killed before its finalizer may leave an unresolved run. Never accumulate or adopt such accounts.
            if any(row["status"] != "ACCOUNT_STATUS_CLOSED" and re.fullmatch(r"tks-[a-f0-9]{24}", row.get("name") or "")
                   for row in rows.values()):
                raise CleanupFailure

            self._initial = rows

        others = self._initial

        if not full:
            others = {key: row for key, row in others.items() if row["status"] == "ACCOUNT_STATUS_OPEN"}

        _Require(all(rows.get(key) == row for key, row in others.items()))
        fresh = rows.keys() - others.keys()
        opening = "OpenSandboxAccount" in self._lifecycle
        closing = "CloseSandboxAccount" in self._lifecycle
        _Require(len(fresh) <= int(opening))

        if fresh:
            key = next(iter(fresh))
            row = rows[key]
            _Require(key not in self._initial and row.get("name") == self._name and row.get("openedDate") is not None)
            _Require(row["accessLevel"] == "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")
            _Require(not self._receipt or key == self._receipt)

            if closing and row["status"] == "ACCOUNT_STATUS_CLOSED":
                _Require(key == self.account and row["openedDate"] == self._owned["openedDate"])

            else:
                _Require(row["status"] == "ACCOUNT_STATUS_OPEN" and (not self._owned or row == self._owned))

        else:
            _Require(not self._owned or closing)

        if full:
            self._latest = rows

    def _Bind(self) -> None:
        """Require one new open row under the random name and an unchanged baseline."""

        self.rpc(INVENTORY, **ALL)
        _Require(self._initial is not None and self._latest is not None)
        added = self._latest.keys() - self._initial.keys()
        _Require(len(added) == 1)
        self._owned = self._latest[added.pop()].copy()
        self.client.accountId = self.account
        self.single_account = not any(row["status"] == "ACCOUNT_STATUS_OPEN" for row in self._initial.values())

    def _Authorize(self, service: str, method: str, body: dict) -> bool:
        """Bind exact service, RPC, account and write intent before allowing any I/O."""

        read = method in READS.get(service, ())
        _Require(read or method in WRITES.get(service, ()))
        _Require(not {"account_id", "broker_account_id", "brokerAccountId", "accountIds"}.intersection(body))

        # The installed client parallelizes catalogue, history and price reads only.
        if current_thread() is not main_thread():
            _Require(read and service in {"InstrumentsService", "MarketDataService"})

        if service in {"MarketDataService", "InstrumentsService"} or method in {"GetAccounts", "GetInfo", "GetUserTariff"}:
            _Require("accountId" not in body)

            if method == "GetAccounts":
                _Require(body in ({}, ALL))

                if body == ALL:
                    self._latest = None

        elif method != "OpenSandboxAccount":
            _Require(bool(self.account) and self.account == body.get("accountId"))

        if method in {"GetOrderState", "GetSandboxOrderState"}:
            order = _Identifier(body.get("orderId"))
            namespace = body.get("orderIdType", "ORDER_ID_TYPE_EXCHANGE")

            if namespace == "ORDER_ID_TYPE_REQUEST":
                _Require(order in self._requests)

            else:
                _Require(namespace == "ORDER_ID_TYPE_EXCHANGE" and ("orderId", order) in self._orders)

        if read:
            return True

        _Require(self._permit is not None and self._permit[0] == method and not self._conflict)
        target = self._permit[1]
        self._permit = None

        if method in LIFECYCLE:
            _Require(method not in self._lifecycle and self._latest is not None)
            ValidateSandboxLifecycleMessage(method, body, account_id=self.account or None)

            if method == "OpenSandboxAccount":
                _Require(body == {"name": self._name} and self._latest == self._initial)

            else:
                _Require(self._latest.get(self.account) == self._owned)

                if method == "SandboxPayIn":
                    _Require(self.account == self._receipt and body["amount"] == FUNDING)

            self._lifecycle.add(method)

        else:
            self._OrderRequest(method, body, target)

        return False

    def _OrderRequest(self, method: str, body: dict, target: str) -> None:
        """Consume the exact submitted key or exchange selector once, including across CLI instances."""

        _Require(self._pending is None)

        if method in SUBMIT:
            fields = {"instrumentId", "quantity", "orderId", "direction", "accountId"}
            _Require(body.get("instrumentId") == target and body.get("quantity") in ("1", "2"))

            if method == "PostStopOrder":
                fields.update({"price", "stopPrice", "expirationType", "stopOrderType"})
                _Require(body.get("direction") in ("STOP_ORDER_DIRECTION_BUY", "STOP_ORDER_DIRECTION_SELL"))
                _Require(body.get("expirationType") == "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL")
                _Require(body.get("stopOrderType") in {
                    "STOP_ORDER_TYPE_STOP_LIMIT", "STOP_ORDER_TYPE_STOP_LOSS", "STOP_ORDER_TYPE_TAKE_PROFIT",
                })

            else:
                fields.add("orderType")
                _Require(body.get("direction") in ("ORDER_DIRECTION_BUY", "ORDER_DIRECTION_SELL"))
                _Require(body.get("orderType") in ("ORDER_TYPE_MARKET", "ORDER_TYPE_LIMIT"))

                if body["orderType"] == "ORDER_TYPE_LIMIT":
                    fields.add("price")

                if method == "PostSandboxOrderAsync":
                    fields.add("priceType")
                    _Require(
                        body.get("priceType") == "PRICE_TYPE_CURRENCY" and body["orderType"] == "ORDER_TYPE_LIMIT"
                        and body["direction"] == "ORDER_DIRECTION_BUY" and body["quantity"] == "1"
                    )

            _Require(body.keys() == fields)

            for price in ("price", "stopPrice"):
                if price in fields:
                    value = body[price]
                    _Require(set(value) == {"units", "nano"} and (_CashNanos(value) or 0) > 0)

            request = _Identifier(body.get("orderId"))
            _Require(request not in self._requests)
            self._requests.add(request)
            self._pending = body

            return

        field = "stopOrderId" if method == "CancelStopOrder" else "orderId"
        key = field, target
        _Require(key in self._orders and key not in self._cancelled)

        if method == "CancelSandboxOrders":
            request = _Identifier(body.get("idempotencyKey"))
            _Require(request not in self._requests and request != target)
            _Require(body == {
                "accountId": self.account, "orderId": [target], "orderIdType": "ORDER_ID_TYPE_EXCHANGE",
                "direction": self._orders[key]["direction"], "idempotencyKey": request,
            })
            self._requests.add(request)

        else:
            _Require(body == {"accountId": self.account, field: target})

        self._cancelled.add(key)

    def _ObserveOrder(self, row: dict, field: str, *, submitted: bool = False, active: bool = False) -> None:
        """Bind a broker ID to the request once and reject unrelated active rows before cancellation."""

        key = field, _Identifier(row.get(field))
        stop = field == "stopOrderId"
        _Require(("orderId" if stop else "stopOrderId") not in row)

        if submitted:
            _Require(self._pending is not None and key not in self._orders)
            _Require(key[1] not in self._requests)

            if "priceType" in self._pending:
                _Require(row.get("orderRequestId") == self._pending["orderId"])

            request = self._pending

        else:
            _Require(key in self._orders)
            request = self._orders[key]

        _Require(
            row.get("orderRequestId", request["orderId"]) == request["orderId"]
            and row.get("figi", FIGI) == FIGI and row.get("instrumentUid", request["instrumentId"]) == request["instrumentId"]
            and row.get("instrumentId", request["instrumentId"]) == request["instrumentId"]
            and row.get("uid", request["instrumentId"]) == request["instrumentId"]
            and row.get("direction", request["direction"]) == request["direction"]
            and broker._OrderLotsMatch(row, request["quantity"], stop=stop)
        )

        if active:
            _Require({"direction", "lotsRequested", "figi"} <= row.keys())
            # Legacy stop rows may omit the UID. The bound stop ID, FIGI, side and size must still match.
            _Require(stop or "instrumentUid" in row)
            _Require(stop or row.get("executionReportStatus") in {
                "EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
            })

        if submitted:
            self._orders[key] = request
            self._pending = None

    def _Orders(self, method: str, body: dict, reply: dict) -> None:
        """Require a confirmed acknowledgement, including async intent recovery by the original key."""

        if method in ACTIVE:
            group, field = ACTIVE[method]
            rows = reply.get(group, [])
            _Require(not reply or group in reply and reply.keys() <= {group, "accountId", "brokerAccountId"})
            _Require(isinstance(rows, list) and len({row[field] for row in rows}) == len(rows))

            for row in rows:
                self._ObserveOrder(row, field, active=True)

        elif method in SUBMIT:
            if method != "PostStopOrder":
                _Require(reply.get("executionReportStatus") in {
                    "EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_FILL", "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
                })

            if method == "PostSandboxOrderAsync":
                _Require(reply.get("orderRequestId") == body["orderId"])

            else:
                self._ObserveOrder(reply, "stopOrderId" if method == "PostStopOrder" else "orderId", submitted=True)

        elif method in {"GetOrderState", "GetSandboxOrderState"}:
            field = "orderRequestId" if body.get("orderIdType") == "ORDER_ID_TYPE_REQUEST" else "orderId"
            _Require(reply.get(field) == body["orderId"])

            if self._pending is not None:
                _Require(
                    field == "orderRequestId" and body["orderId"] == self._pending["orderId"]
                    and {"lotsRequested", "direction", "instrumentUid", "figi"} <= reply.keys()
                    and reply.get("orderType") == self._pending["orderType"]
                )

            self._ObserveOrder(reply, "orderId", submitted=self._pending is not None)

        elif method == "CancelSandboxOrders":
            _Require(reply == {"orderRequestId": body["idempotencyKey"]})

        elif method in CANCEL:
            field = "stopOrderId" if method == "CancelStopOrder" else "orderId"
            _Require(broker._CancellationMatches(reply, self.account, field, body[field]))

    def _Evidence(self, method: str, body: dict, reply: dict) -> None:
        """Check lifecycle and account evidence before the installed client can consume it."""

        _Require(_IsComplete(reply) and "code" not in reply and "error" not in reply)

        if method == "GetAccounts":
            self._Accounts(_Directory(reply), full=body == ALL)

            return

        if method in LIFECYCLE:
            ValidateSandboxLifecycleMessage(method, reply, response=True)

            if method == "OpenSandboxAccount":
                account = _Identifier(reply["accountId"])
                _Require(self._initial is not None and account not in self._initial)
                self._receipt = account

            if method == "SandboxPayIn":
                _Require(_Rub(reply["balance"]) == _Rub(FUNDING))

            return

        if "accountId" not in body:
            return

        _Require(broker._OrderRecordMatches(reply, self.account))

        for group in ("orders", "stopOrders", "positions", "securities", "operations", "items"):
            rows = reply.get(group, [])
            _Require(isinstance(rows, list) and all(broker._OrderRecordMatches(row, self.account) for row in rows))

        if self._permit and self._permit[0] == "SandboxPayIn" and method in {"GetSandboxPositions", "GetSandboxPortfolio"}:
            _Idle(method, reply, self.account, 0)

        self._Orders(method, body, reply)

    def _Send(
        self, send: Callable, adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, options: dict,
    ) -> requests.Response:
        """Validate prepared HTTPS requests and retain strict response evidence only in private memory."""

        self._Check()
        _Require(request.method == "POST" and request.url.startswith(PREFIX))
        _Require(request.headers.get("Authorization") == self._bearer and "Host" not in request.headers)
        service, method = request.url.removeprefix(PREFIX).split("/")
        body = ParseSuccessPayload(request.body, status_code=200)
        read = self._Authorize(service, method, body)

        def Accept(response: requests.Response) -> bool:
            """Keep ambiguous evidence terminal, including when a CLI catches the underlying exception."""

            status = response.status_code
            margin = method == "GetMarginAttributes" and status == 400

            if status != 200 and not margin:
                response.close()

                raise TransportFailure

            raw = response.content

            try:
                reply = ParseSuccessPayload(raw, status_code=200)

                if margin:
                    _Require(reply.get("code") == 3 and reply.get("description") == "30051")

                else:
                    self._Evidence(method, body, reply)

                    if self._Settling(method, reply):
                        return False

            except CleanupFailure:
                raise

            except Exception:  # noqa: BLE001 - malformed contract evidence cannot authorize later writes.
                if method in {"GetAccounts", "GetOrderState", "GetSandboxOrderState"} | LIFECYCLE | SUBMIT or method in ACTIVE:
                    self._conflict = True

                raise GuardError from None

            self.calls.append((method, status, reply))

            return True

        def Attempt(*args, **kwargs) -> requests.Response:
            """Record the adapter boundary independently of authorization and accepted evidence."""

            self.attempts.append(method)

            return send(*args, **kwargs)

        return _Exchange(Attempt, adapter, request, options, read, self._deadline, Accept, lambda: self._Throttle(method))

    def _Throttle(self, method: str) -> None:
        """Share a rolling minute across CLI instances, SDK clients, sandbox aliases and retries."""

        key = method.replace("GetSandbox", "Get")
        limit = TKS_METHOD_LIMITS.get(key, TKS_METHOD_LIMITS["default"])

        with self._lock:
            window = self._limits.setdefault(key, deque(maxlen=limit))

            if len(window) == limit:
                wait = window[0] + 60 - time.monotonic()

                if wait > 0:
                    if time.monotonic() + wait >= self._deadline:
                        raise DeadlineExceeded

                    time.sleep(wait)

            window.append(time.monotonic())

    def _Settling(self, method: str, reply: dict) -> bool:
        """Only a complete but stale observation of a dispatched change qualifies for another read."""

        if method == "GetAccounts" and self._latest is not None:
            if "CloseSandboxAccount" in self._lifecycle:
                return self._latest.get(self.account) == self._owned

            return bool(self._receipt and not self._owned and self._receipt not in self._latest)

        if method in ACTIVE:
            group, field = ACTIVE[method]

            return any((field, row[field]) in self._cancelled for row in reply.get(group, []))

        if method == "GetSandboxPositions" and "SandboxPayIn" in self._lifecycle and not self._ready:
            amount = _Idle(method, reply, self.account, None)
            _Require(amount in (0, _Rub(FUNDING)))

            return amount == 0

        return False

    def _Check(self) -> None:
        """Keep even an SDK-suppressed terminal failure fatal and prevent retries from another layer."""

        if self._failed is not None:
            raise self._failed

        if self._interrupted or time.monotonic() >= self._deadline:
            raise DeadlineExceeded

    @contextmanager
    def Transport(self) -> Iterator[None]:
        """Install the same guard before constructing every client, including CLI command sessions."""

        send = requests.adapters.HTTPAdapter.send

        def Bound(adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options) -> requests.Response:
            """Latch terminal failures without retaining request exceptions or response text."""

            try:
                return self._Send(send, adapter, request, options)

            except GuardError as error:
                self._failed = type(error)

            except Exception:  # noqa: BLE001 - response and CLI details must not leave the private process.
                self._failed = GuardError

            raise self._failed

        with patch.object(requests.adapters.HTTPAdapter, "send", Bound):
            yield

    def _Active(self) -> set[tuple[str, str]]:
        """Only validated, current and owned exchange IDs can authorize a cancellation."""

        orders = self.rpc("OrdersService/GetOrders", accountId=self.account)
        stops = self.rpc("StopOrdersService/GetStopOrders", accountId=self.account, status="STOP_ORDER_STATUS_ACTIVE")

        return {("orderId", row["orderId"]) for row in orders.get("orders", [])} | {
            ("stopOrderId", row["stopOrderId"]) for row in stops.get("stopOrders", [])
        }

    @contextmanager
    def Write(self, method: str, target: dict | str) -> Iterator[None]:
        """Allow exactly one order on the selected SBER listing or one cancellation by confirmed exchange ID."""

        _Require(self._ready and self._permit is None and self._pending is None)
        self.rpc(INVENTORY, **ALL)

        if method in SUBMIT:
            _Require(isinstance(target, dict))
            uid = _Identifier(target.get("uid"))
            rows = [
                row for row in self.client.iList["Shares"].values()
                if row.get("figi") == FIGI and row.get("classCode") == "TQBR" and row.get("ticker") == "SBER"
            ]
            _Require(len(rows) == 1 and rows[0]["uid"] == uid and target.get("figi") == FIGI)

        else:
            _Require(method in CANCEL)
            uid = _Identifier(target)
            field = "stopOrderId" if method == "CancelStopOrder" else "orderId"
            _Require((field, uid) in self._Active() and (field, uid) not in self._cancelled)

        self._permit = method, uid

        try:
            yield
            self._Check()
            _Require(self._permit is None and self._pending is None)

        finally:
            self._permit = None

    def _Command(self, method: str, *args: str) -> str:
        """Execute the wheel's console entry point once and verify its exit, output and consumed permission."""

        self._latest = None
        self._permit = method, self.account
        output, errors = StringIO(), StringIO()

        try:
            with (
                patch.object(sys, "argv", ["tksbrokerapi", "--sandbox", *args]),
                redirect_stdout(output), redirect_stderr(errors),
            ):
                try:
                    broker.Main()

                except SystemExit as result:
                    self._Check()
                    _Require(result.code == 0 and not errors.getvalue() and self._permit is None)

                else:
                    raise GuardError

        finally:
            self._permit = None

        return output.getvalue().strip()

    def _Inspect(self, expected: int | None) -> int:
        """Reconcile idle cash, portfolio and both order inventories before funding or closing."""

        wallet = self.rpc("OperationsService/GetPositions", accountId=self.account)
        portfolio = self.rpc("OperationsService/GetPortfolio", accountId=self.account)
        amount = _Idle("GetPositions", wallet, self.account, expected)
        _Idle("GetPortfolio", portfolio, self.account, amount)
        _Require(not self._Active())

        return amount

    def _Inventory(self) -> None:
        """Check catalogue startup and pin the complete existing directory before any mutation."""

        self.client = broker.TinkoffBrokerServer(sandbox=True)
        self.client.retry = 0
        self.client._strict_order_receipts = True
        self.rpc(INVENTORY, **ALL)
        self._Check()

    def _Open(self) -> None:
        """Compare real CLI output with both the wire receipt and independently observed new row."""

        result = self._Command("OpenSandboxAccount", "--open-account", "--account-name", self._name)
        _Require(result == self._receipt and bool(result))
        self._Bind()
        _Require(self.account == result)

    def _Pay(self) -> None:
        """Submit one exact virtual RUB deposit only after independently proving the new wallet idle."""

        self._Inspect(0)
        result = self._Command("SandboxPayIn", "--account-id", self.account, "--pay-in", FUNDING["units"])
        _Require(result == FUNDING["units"] + " RUB")

    def _Close(self) -> None:
        """Require one explicit CLI close for the pinned ID without replaying a lost response."""

        result = self._Command("CloseSandboxAccount", "--account-id", self.account, "--close-account", "--confirm-close")
        _Require(result == "Closed sandbox account " + self.account)

    def Start(self, report: Reporter) -> None:
        """Authorize trading only after the open receipt, funding and independent cash readback agree."""

        report.Run("sdk.inventory", self._Inventory)
        report.Run("cli.open-account", self._Open)
        report.Run("cli.pay-in", self._Pay)
        report.Run("sdk.funding", lambda: self._Inspect(_Rub(FUNDING)))
        self._ready = True

    def Cleanup(self, report: Reporter) -> bool:
        """Reconcile a lost open by unique name for cleanup only. Never replay a cancellation or close."""

        self._failed = None
        self._permit = None
        self._Bind()

        if self._pending is not None and "orderType" in self._pending and not self._conflict:
            self.rpc(
                "SandboxService/GetSandboxOrderState", accountId=self.account,
                orderId=self._pending["orderId"], orderIdType="ORDER_ID_TYPE_REQUEST",
            )

        _Require(not self._conflict and self._pending is None)

        for field, identifier in sorted(self._Active() - self._cancelled):
            stop = field == "stopOrderId"
            method = "CancelStopOrder" if stop else "CancelOrder"
            service = "StopOrdersService" if stop else "OrdersService"

            with self.Write(method, identifier):
                self.rpc(service + "/" + method, accountId=self.account, **{field: identifier})

        amount = self._Inspect(None)

        if not self._orders:
            _Require(amount in (0, _Rub(FUNDING)) and (not self._ready or amount == _Rub(FUNDING)))

        acknowledged = True

        try:
            report.Run("cli.close-account", self._Close)

        except Exception:  # noqa: BLE001 - a failed close command is distinct from an unverified cleanup.
            acknowledged = False

        finally:
            # Even a lost acknowledgement gets an independent readback, never another close.
            self._failed = None
            self.rpc(INVENTORY, **ALL)
            _Require("CloseSandboxAccount" in self._lifecycle and self._latest is not None)
            _Require(self.account not in self._latest or self._latest[self.account]["status"] == "ACCOUNT_STATUS_CLOSED")

        return acknowledged


@contextmanager
def Sandbox(report: Reporter) -> Iterator[Scope]:
    """Run with an eight-minute application budget and 100 seconds reserved for cleanup."""

    _Require(current_thread() is main_thread())
    scope = Scope()
    boundary = sys._getframe().f_code
    alarm = getattr(signal, "SIGALRM", None)
    timer: Timer | None = None
    armed = False
    cleaning = False
    terminated = False

    def StopTimer() -> None:
        """Join any in-flight watchdog callback while its signal handler is still installed."""

        nonlocal timer

        if timer is not None:
            timer.cancel()
            timer.join()
            timer = None

    def Arm(seconds: int) -> None:
        """Set both the transport cutoff and the platform watchdog for this phase."""

        nonlocal timer
        scope._deadline = time.monotonic() + seconds

        if alarm is not None:
            signal.alarm(seconds)

        else:
            worker = Timer(seconds, interrupt_main)
            worker.daemon = True
            worker.start()
            timer = worker

    def Interrupt(signum: int, frame: FrameType | None) -> None:
        """Preserve the cleanup window when termination interrupts a CLI command or SDK call."""

        nonlocal armed, terminated
        terminated = True
        expired = signum == alarm or (
            alarm is None and signum == signal.SIGINT and time.monotonic() >= scope._deadline
        )

        if not cleaning:
            scope._interrupted = True

        # A handler that raises on entry to the generator's finally suite can skip that suite entirely.
        if armed and (frame is None or frame.f_code is not boundary) and (not cleaning or expired):
            armed = False

            raise _Interrupted

    def Cleanup() -> bool:
        """Keep the final deadline check inside the recorded cleanup outcome."""

        nonlocal armed

        try:
            armed = True
            acknowledged = scope.Cleanup(report)
            scope._Check()

            return acknowledged

        finally:
            armed = False

    watched = (signal.SIGINT, signal.SIGTERM) if alarm is None else (signal.SIGINT, signal.SIGTERM, alarm)
    previous = {}

    try:
        for sig in watched:
            previous[sig] = signal.signal(sig, Interrupt)

        with scope.Transport():
            try:
                Arm(APPLICATION_SECONDS)
                armed = True
                scope._Check()
                scope.Start(report)
                yield scope
                scope._Check()

            finally:
                armed = False
                cleaning = True
                StopTimer()
                scope._interrupted = False
                Arm(CLEANUP_SECONDS)

                if "OpenSandboxAccount" in scope._lifecycle:
                    try:
                        acknowledged = report.Run("sdk.cleanup", Cleanup)

                    except BaseException:  # noqa: BLE001 - cleanup must always be recorded as unresolved on interruption.
                        raise CleanupFailure from None

                    _Require(acknowledged)

        if terminated:
            raise DeadlineExceeded

    except _Interrupted:
        raise DeadlineExceeded from None

    finally:
        StopTimer()

        if alarm is not None:
            signal.alarm(0)

        for sig, prior in previous.items():
            signal.signal(sig, prior)

        scope.calls.clear()
        scope.attempts.clear()
