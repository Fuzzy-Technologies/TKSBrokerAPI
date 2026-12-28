"""Exercise the daily sandbox guard at the prepared HTTP boundary with synthetic data."""

import json
import signal
import sys
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any
from unittest.mock import Mock, call

import pytest
from instrument_cache_fixtures import WriteCatalogueCache

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"
PREFIX = "https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
SANDBOX_TOKEN = "fixture-functional-sandbox-token"
LIVE_TOKEN = "fixture-functional-live-token"
OLD_ACCOUNT = "fixture-preexisting-account"
NEW_ACCOUNT = "fixture-new-account"
SECOND_ACCOUNT = "fixture-other-new-account"
PROVIDER_DETAIL = "fixture-private-provider-message"
LIST = "UsersService/GetAccounts"
OPEN = "SandboxService/OpenSandboxAccount"
FUND = "SandboxService/SandboxPayIn"
CLOSE = "SandboxService/CloseSandboxAccount"
PORTFOLIO = "OperationsService/GetPortfolio"
STOP_ORDERS = "StopOrdersService/GetStopOrders"
SANDBOX_STOP_ORDERS = "SandboxService/GetSandboxStopOrders"
POSITIONS = {"OperationsService/GetPositions", "SandboxService/GetSandboxPositions"}
LIFECYCLE_WRITES = {OPEN, FUND, CLOSE}
LIFECYCLE_CHECKS = ("sdk.inventory", "cli.open-account", "cli.pay-in", "sdk.funding", "cli.close-account", "sdk.cleanup")
POST_ORDER = "OrdersService/PostOrder"
POST_ASYNC = "SandboxService/PostSandboxOrderAsync"
READ_ORDER_BY_REQUEST = "SandboxService/GetSandboxOrderState"
CANCEL_ORDER = "OrdersService/CancelOrder"
ORDER_BODY = {
    "accountId": NEW_ACCOUNT, "instrumentId": "fixture-share-uid", "quantity": "1",
    "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
    "orderId": "70232c66-d570-4bf8-ac09-00aa7f753c39", "price": {"units": "10", "nano": 0},
}
ORDER_RECEIPT = {
    "orderId": "fixture-exchange-order", "orderRequestId": ORDER_BODY["orderId"],
    "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsRequested": "1", "lotsExecuted": "0",
    "figi": "BBG004730N88", "instrumentUid": ORDER_BODY["instrumentId"], "direction": ORDER_BODY["direction"],
    "orderType": ORDER_BODY["orderType"],
}


def _Rub(units: int) -> dict[str, object]:
    """Encode signed money units in the provider's JSON representation."""

    return {"currency": "rub", "units": str(units), "nano": 0}


def _Account(identifier: str, name: str, opened: str) -> dict[str, str]:
    """Provide one open, fully accessible UsersService account."""

    return {
        "id": identifier, "name": name, "type": "ACCOUNT_TYPE_TINKOFF",
        "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
        "openedDate": opened, "closedDate": "1970-01-01T00:00:00Z",
    }


class _Report:
    """Record cases at the reporting boundary without swallowing a failed action."""

    def __init__(self) -> None:
        """Keep successful and failed actions distinguishable from skips."""

        self.passed: list[str] = []
        self.failed: list[str] = []
        self.skipped: list[tuple[str, str]] = []

    def Run[T](self, key: str, fn: Callable[[], T], *, expected_error: bool = False) -> T:
        """Pass on the exact action result or failure to its caller."""

        try:
            result = fn()

        except BaseException:
            self.failed.append(key)
            raise

        self.passed.append(key)

        return result

    def Skip(self, key: str, reason: str) -> None:
        """Capture the reason supplied by the guard."""

        self.skipped.append((key, reason))


class _Broker:
    """Model a disposable account and a separate pre-existing account behind requests."""

    def __init__(self, http: ModuleType) -> None:
        """Initialize an unfunded account that does not exist until Open completes."""

        self.http = http
        self.attempts: list[Any] = []
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.accounts = {OLD_ACCOUNT: _Account(OLD_ACCOUNT, "fixture-existing", "2025-01-02T03:04:05Z")}
        self.balance = 0
        self.order: dict[str, Any] | None = None
        self.open_id = NEW_ACCOUNT
        self.open_reply_id = NEW_ACCOUNT
        self.open_error: Exception | None = None
        self.open_extra_id: str | None = None
        self.close_error: Exception | None = None
        self.close_state = "absent"
        self.fund_error: Exception | None = None
        self.cancel_error: Exception | None = None
        self.async_error: Exception | None = None
        self.async_state_changes: dict[str, object] = {}
        self.remove_during_close = False
        self.overrides: dict[str, deque[object]] = defaultdict(deque)

    def Send(self, adapter: object, request: Any, **options: Any) -> Any:
        """Record the final request and serve exactly one synthetic wire response."""

        self.attempts.append(request)
        assert request.url is not None and request.url.startswith(PREFIX), "A request escaped the sandbox"
        assert request.method == "POST", "A broker request used an unapproved verb"
        assert request.headers["Authorization"] == f"Bearer {SANDBOX_TOKEN}", "Wrong sandbox credential"
        assert isinstance(request.body, str | bytes), "Expected a serialized request body"
        method = request.url.removeprefix(PREFIX)
        body = json.loads(request.body)
        self.calls.append((method, body, options))

        if method != LIST and method != OPEN:
            assert body.get("accountId") == self.open_id and self.open_id != OLD_ACCOUNT, "Existing account contents accessed"

        result = self.overrides[method].popleft() if self.overrides[method] else self.Reply(method, body)

        if isinstance(result, Exception):
            raise result

        status, payload, headers = result if isinstance(result, tuple) else (200, result, {})
        response = self.http.Response()
        response.request = request
        response.url = request.url
        response.status_code = status
        response.headers.update({"Content-Type": "application/json", **headers})
        response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        response._content_consumed = True

        return response

    def Reply(self, method: str, body: dict[str, Any]) -> object:
        """Act on this request using the documented response schema for its RPC."""

        if method == LIST:
            rows = list(self.accounts.values())

            if body != {"status": "ACCOUNT_STATUS_ALL"}:
                rows = [row for row in rows if row["status"] == "ACCOUNT_STATUS_OPEN"]

            return {"accounts": rows}

        if method == OPEN:
            assert set(body) == {"name"} and body["name"], "Creation needs a unique reconciliation name"
            opened = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            self.accounts[self.open_id] = _Account(self.open_id, body["name"], opened)

            if self.open_extra_id:
                self.accounts[self.open_extra_id] = _Account(self.open_extra_id, body["name"], opened)

            return self.open_error or {"accountId": self.open_reply_id}

        if method == FUND:
            assert body == {"accountId": self.open_id, "amount": _Rub(100_000)}, "Wrong funding target or amount"
            self.balance += 100_000

            return self.fund_error or {"balance": _Rub(self.balance)}

        if method == CLOSE:
            assert body == {"accountId": self.open_id}, "Wrong closure target"

            if self.close_state == "closed":
                self.accounts[self.open_id].update(
                    status="ACCOUNT_STATUS_CLOSED", closedDate=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                )

            elif self.close_state == "absent":
                self.accounts.pop(self.open_id)

            if self.remove_during_close:
                self.accounts.pop(OLD_ACCOUNT)

            return self.close_error or {}

        if method in POSITIONS:
            return {
                "accountId": self.open_id, "money": [_Rub(self.balance)], "blocked": [], "securities": [],
                "futures": [], "options": [],
                "limitsLoadingInProgress": False,
            }

        if method in {PORTFOLIO, "SandboxService/GetSandboxPortfolio"}:
            return {
                "accountId": self.open_id, "positions": [], "virtualPositions": [], "totalAmountCurrencies": _Rub(self.balance),
                "totalAmountPortfolio": _Rub(self.balance), "totalAmountShares": _Rub(0), "totalAmountBonds": _Rub(0),
                "totalAmountEtf": _Rub(0), "totalAmountFutures": _Rub(0), "expectedYield": {"units": "0", "nano": 0},
            }

        if method in {"OrdersService/GetOrders", "SandboxService/GetSandboxOrders"}:
            return {"orders": [self.order] if self.order else []}

        if method in {"StopOrdersService/GetStopOrders", "SandboxService/GetSandboxStopOrders"}:
            return {"stopOrders": []}

        if method == POST_ORDER:
            assert body == ORDER_BODY, "A different order body reached the broker"
            self.order = ORDER_RECEIPT.copy()

            return self.order

        if method == POST_ASYNC:
            assert body == ORDER_BODY | {"priceType": "PRICE_TYPE_CURRENCY"}, "Wrong async request"
            self.order = ORDER_RECEIPT.copy()

            return self.async_error or {
                "orderRequestId": body["orderId"], "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
            }

        if method == READ_ORDER_BY_REQUEST:
            assert body == {
                "accountId": NEW_ACCOUNT, "orderId": ORDER_BODY["orderId"], "orderIdType": "ORDER_ID_TYPE_REQUEST",
            }, "Uncertain async order was not reconciled by its original request ID"
            assert self.order is not None, "An unaccepted async order was read back"

            return self.order | self.async_state_changes

        if method == CANCEL_ORDER:
            assert self.order is not None, "Cancellation reached an inactive order"
            assert body == {"accountId": NEW_ACCOUNT, "orderId": self.order["orderId"]}, "Wrong exchange order ID"
            self.order = None

            return self.cancel_error or {"time": datetime.now(UTC).isoformat().replace("+00:00", "Z")}

        raise AssertionError(f"Unexpected sandbox RPC {method}")

    def Routes(self) -> list[str]:
        """Expose the ordered list of actual HTTP dispatches."""

        return [route for route, _, _ in self.calls]

    def Writes(self) -> list[str]:
        """Extract the attempted lifecycle mutations in broker order."""

        return [route for route in self.Routes() if route in LIFECYCLE_WRITES]


@pytest.fixture(name="sandbox")
def _Sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[ModuleType, _Broker, _Report, Mock]:
    """Set synthetic credentials and patch the wire before the implementation is imported."""

    http = pytest.importorskip("requests", reason="The sandbox guard requires the package's runtime dependencies")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", SANDBOX_TOKEN)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("TKS_SANDBOX_ACCOUNT_ID", raising=False)
    WriteCatalogueCache(tmp_path / "dump.sandbox.json", {"Shares": {"SBER": {
        "figi": "BBG004730N88", "uid": "fixture-share-uid", "classCode": "TQBR", "lot": 10,
        "currency": "rub", "minPriceIncrement": {"units": "0", "nano": 10_000_000},
        "apiTradeAvailableFlag": True, "buyAvailableFlag": True, "sellAvailableFlag": True,
    }}})
    broker = _Broker(http)
    monkeypatch.setattr(http.adapters.HTTPAdapter, "send", broker.Send)
    sleep = Mock()
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.syspath_prepend(str(SCRIPTS))

    return import_module("functional.guard"), broker, _Report(), sleep


def test_OnlyTheProvenFreshAccountIsFundedAndClosed(sandbox: tuple[ModuleType, _Broker, _Report, Mock]) -> None:
    """Require independent pre- and post-write reads and preserve the pre-existing inventory."""

    guard, broker, report, sleep = sandbox
    existing = broker.accounts.copy()

    with guard.Sandbox(report) as scope:
        assert scope.account == NEW_ACCOUNT, "The configured existing account won over the new account"
        assert scope.single_account is False, "The existing account must prevent account-wide scenarios"
        assert broker.Writes() == [OPEN, FUND], "Open and fund must each dispatch exactly once before scenarios"
        assert broker.balance == 100_000
        funded = broker.Routes()[broker.Routes().index(FUND) + 1:]
        assert POSITIONS.intersection(funded) and PORTFOLIO in funded, "No independent funded readback before scenarios"

    routes = broker.Routes()
    assert broker.Writes() == [OPEN, FUND, CLOSE], "The lifecycle replayed or skipped a write"
    assert broker.accounts == existing, "The baseline inventory changed during cleanup"
    assert broker.calls[0][:2] == (LIST, {"status": "ACCOUNT_STATUS_ALL"}), "No complete pre-creation inventory"
    assert LIST in routes[routes.index(OPEN) + 1:routes.index(FUND)], "Funding proceeded before ownership was observed"
    assert LIST in routes[routes.index(CLOSE) + 1:], "The closure acknowledgment had no directory readback"
    assert all(0 < options["timeout"] <= 15 for _, _, options in broker.calls), "An HTTP dispatch had no finite timeout"
    assert {"cli.open-account", "cli.pay-in", "cli.close-account"} <= set(report.passed)
    assert not report.failed
    sleep.assert_not_called()


def test_MissingSandboxTokenCannotUseConfiguredLiveCredentials(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail before any HTTP dispatch when only a live token is available."""

    guard, broker, report, _ = sandbox
    monkeypatch.delenv("TKS_SANDBOX_TOKEN")
    monkeypatch.setenv("TKS_API_TOKEN", LIVE_TOKEN)

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        pytest.fail("A live token authorized a sandbox run")

    assert not broker.attempts


def test_RealLifecycleReportUsesOnlyPublicResults(sandbox: tuple[ModuleType, _Broker, _Report, Mock]) -> None:
    """Compose the guard with its real reporter and verify lifecycle output redaction."""

    guard, broker, _, _ = sandbox
    reporting = import_module("functional.reporting")
    report = reporting.Report(LIFECYCLE_CHECKS, "2.0.391", "stable")

    with guard.Sandbox(report):
        assert broker.Writes() == [OPEN, FUND]

    data = report.Finish()
    assert {row["key"]: row["status"] for row in data["rows"]} == dict.fromkeys(LIFECYCLE_CHECKS, "PASS")
    markdown, html = reporting.Render(data)
    public = json.dumps(data) + markdown + html
    assert all(value not in public for value in (SANDBOX_TOKEN, NEW_ACCOUNT, OLD_ACCOUNT, PROVIDER_DETAIL))


def test_UnclosedAccountFromAnInterruptedRunBlocksAnotherCreation(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock],
) -> None:
    """Stop at inventory when a prior run may have left its disposable account open."""

    guard, broker, report, sleep = sandbox
    stale = _Account(OLD_ACCOUNT, "tks-0123456789abcdef01234567", "2025-01-02T03:04:05Z")
    broker.accounts[OLD_ACCOUNT] = stale.copy()

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        pytest.fail("Another sandbox account was permitted after unresolved cleanup")

    assert [entry[:2] for entry in broker.calls] == [(LIST, {"status": "ACCOUNT_STATUS_ALL"})]
    assert broker.accounts == {OLD_ACCOUNT: stale}
    assert report.failed == ["sdk.inventory"]
    sleep.assert_not_called()


def test_AlreadyClosedAccountFromAnotherRunDoesNotBlockCreation(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock],
) -> None:
    """Keep archived temporary account metadata intact while testing a fresh account."""

    guard, broker, report, _ = sandbox
    closed = _Account(OLD_ACCOUNT, "tks-0123456789abcdef01234567", "2025-01-02T03:04:05Z") | {
        "status": "ACCOUNT_STATUS_CLOSED", "closedDate": "2025-01-03T03:04:05Z",
    }
    broker.accounts[OLD_ACCOUNT] = closed.copy()

    with guard.Sandbox(report) as scope:
        assert scope.account == NEW_ACCOUNT and scope.single_account is True

    assert broker.Writes() == [OPEN, FUND, CLOSE]
    assert broker.accounts == {OLD_ACCOUNT: closed}


@pytest.mark.parametrize("name", ["TKS_API_TOKEN", "TKS_ACCOUNT_ID", "TKS_SANDBOX_ACCOUNT_ID"])
def test_UnexpectedCredentialsOrAccountConfigNeverReachesTransport(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """Keep the worker authentication and account scope entirely isolated from configuration."""

    guard, broker, report, _ = sandbox
    monkeypatch.setenv(name, OLD_ACCOUNT)

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        pytest.fail("Unexpected account configuration authorized a sandbox run")

    assert not broker.attempts


def test_ScenarioInvokesRealReadThroughGuard(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], tmp_path: Path,
) -> None:
    """Read an account index through the installed --accounts alias and verify the report."""

    guard, broker, report, _ = sandbox
    scenarios = import_module("functional.scenarios")
    destination = tmp_path / "fixture-accounts.md"

    with guard.Sandbox(report) as scope:
        observed = len(broker.calls)
        scenarios.CLI(scope, "--accounts", "--output", str(destination))
        assert destination.is_file(), "The CLI scenario did not render its requested report"
        rendered = destination.read_text(encoding="utf-8")
        assert "User accounts" in rendered and NEW_ACCOUNT in rendered
        assert broker.Routes()[observed:] == [LIST], "The accounts CLI did more than read the directory"
        assert broker.Writes() == [OPEN, FUND]


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_TransientReadsRetryWithThreeAndFiveSecondDelays(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], status: int,
) -> None:
    """Allow only the same scoped read to repeat within the specified retry budget."""

    guard, broker, report, sleep = sandbox

    with guard.Sandbox(report) as scope:
        start = len(broker.calls)
        broker.overrides[PORTFOLIO].extend([(status, {"message": PROVIDER_DETAIL}, {})] * 2)
        result = scope.rpc(PORTFOLIO, accountId=NEW_ACCOUNT)
        assert result["positions"] == []
        assert [entry[:2] for entry in broker.calls[start:]] == [(PORTFOLIO, {"accountId": NEW_ACCOUNT})] * 3
        assert sleep.call_args_list == [call(3), call(5)]

    assert broker.Writes() == [OPEN, FUND, CLOSE]


def test_RateLimitedStopOrderReadRemainsAccountScoped(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock],
) -> None:
    """Retry quota responses only as the identical active-stop inventory read."""

    guard, broker, report, sleep = sandbox
    body = {"accountId": NEW_ACCOUNT, "status": "STOP_ORDER_STATUS_ACTIVE"}

    with guard.Sandbox(report) as scope:
        start = len(broker.calls)
        broker.overrides[STOP_ORDERS].extend([(429, {"message": PROVIDER_DETAIL}, {})] * 2)
        assert scope.rpc(STOP_ORDERS, **body) == {"stopOrders": []}
        assert [entry[:2] for entry in broker.calls[start:]] == [(STOP_ORDERS, body)] * 3

    assert sleep.call_args_list == [call(3), call(5)]
    assert broker.Writes() == [OPEN, FUND, CLOSE]


def test_StopOrderQuotaCountsAliasesAndRetriesOverOneMinute(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the shared provider quota across REST aliases and each actual HTTP attempt."""

    guard, broker, report, sleep = sandbox
    now = 100.0
    attempted: list[float] = []

    def Advance(seconds: float) -> None:
        """Advance only the monotonic clock so the test never waits on the quota."""

        nonlocal now
        now += seconds

    def Record(adapter: object, request: Any, **options: Any) -> Any:
        """Timestamp provider requests including failures and cleanup traffic."""

        if request.url in {PREFIX + STOP_ORDERS, PREFIX + SANDBOX_STOP_ORDERS}:
            attempted.append(now)

        return broker.Send(adapter, request, **options)

    monkeypatch.setattr(guard.time, "monotonic", lambda: now)
    monkeypatch.setattr(broker.http.adapters.HTTPAdapter, "send", Record)
    sleep.side_effect = Advance

    with guard.Sandbox(report) as scope:
        broker.overrides[SANDBOX_STOP_ORDERS].extend([(429, {"message": PROVIDER_DETAIL}, {})] * 2)

        for _ in range(12):
            for method in (STOP_ORDERS, SANDBOX_STOP_ORDERS):
                assert scope.rpc(method, accountId=NEW_ACCOUNT, status="STOP_ORDER_STATUS_ACTIVE") == {"stopOrders": []}

    assert len(attempted) >= 28, "The test did not exceed the combined quota"
    assert all(last - first >= 60 for first, last in zip(attempted, attempted[25:], strict=False)), (
        "More than 25 stop inventory dispatches went through in a rolling 60-second window"
    )
    assert broker.Writes() == [OPEN, FUND, CLOSE]


@pytest.mark.parametrize("failure", ["exhausted", "timeout", "forbidden", "tls", "contract", "redirect"])
def test_ReadFailureClassification(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], failure: str,
) -> None:
    """Stop immediately on permissions, TLS, redirects and malformed successful replies."""

    guard, broker, report, sleep = sandbox
    cases = {
        "exhausted": [(503, {"message": PROVIDER_DETAIL}, {})] * 3,
        "timeout": [broker.http.Timeout(PROVIDER_DETAIL)] * 3,
        "forbidden": [(403, {"message": PROVIDER_DETAIL}, {})],
        "tls": [broker.http.exceptions.SSLError(PROVIDER_DETAIL)],
        "contract": [b'{"positions": [], "positions": []}'],
        "redirect": [(302, {}, {"Location": "https://invest-public-api.tbank.ru/rest/"})],
    }

    with pytest.raises(RuntimeError), guard.Sandbox(report) as scope:
        start = len(broker.calls)
        broker.overrides[PORTFOLIO].extend(cases[failure])

        with pytest.raises(RuntimeError):
            scope.rpc(PORTFOLIO, accountId=NEW_ACCOUNT)

        expected = 3 if failure in {"exhausted", "timeout"} else 1
        assert broker.Routes()[start:] == [PORTFOLIO] * expected
        assert sleep.call_args_list == ([call(3), call(5)] if expected == 3 else [])

    assert broker.Writes() == [OPEN, FUND, CLOSE]


@pytest.mark.parametrize("route", [
    PORTFOLIO, OPEN, FUND, CLOSE, "OrdersService/PostOrder", "UsersService/GetMarginAttributes",
    "OperationsService/UnknownMethod",
])
def test_RejectsExistingAccountAndUnapprovedOperationsBeforeDispatch(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], route: str,
) -> None:
    """Existing identity and unapproved operations are both invalid even on the sandbox host."""

    guard, broker, report, _ = sandbox

    with pytest.raises(RuntimeError), guard.Sandbox(report) as scope:
        observed = len(broker.attempts)

        with pytest.raises(RuntimeError):
            scope.rpc(route, accountId=OLD_ACCOUNT)

        assert len(broker.attempts) == observed, "Unapproved account scope reached the adapter"

    assert broker.Writes() == [OPEN, FUND, CLOSE]


@pytest.mark.parametrize(("url", "verb"), [
    (PREFIX.replace("sandbox-", "") + PORTFOLIO, "POST"),
    (PREFIX + PORTFOLIO + "?accountId=fixture-preexisting-account", "POST"),
    (PREFIX + PORTFOLIO, "GET"),
])
def test_RejectsTransportOutsideExactSandboxContract(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], url: str, verb: str,
) -> None:
    """Verify app-wide containment at the prepared request boundary."""

    guard, broker, report, _ = sandbox

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        observed = len(broker.attempts)

        with pytest.raises(RuntimeError):
            broker.http.request(verb, url, json={"accountId": NEW_ACCOUNT},
                                headers={"Authorization": f"Bearer {SANDBOX_TOKEN}"})

        assert len(broker.attempts) == observed, "Unapproved transport reached the adapter"


def test_ScenarioFailureStillClosesTheFreshAccount(sandbox: tuple[ModuleType, _Broker, _Report, Mock]) -> None:
    """Run cleanup as the scenario exception leaves the context."""

    guard, broker, report, _ = sandbox

    with pytest.raises(ValueError, match="fixture scenario failure"), guard.Sandbox(report):
        raise ValueError("fixture scenario failure")

    assert broker.Writes() == [OPEN, FUND, CLOSE]
    assert set(broker.accounts) == {OLD_ACCOUNT}
    assert broker.Routes()[-1] == LIST


@pytest.mark.parametrize("unix_alarm", [True, False] if hasattr(signal, "SIGALRM") else [False])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_TerminationCancelsAnOwnedOrderAndRetainsCleanupBudget(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], monkeypatch: pytest.MonkeyPatch,
    unix_alarm: bool, signum: signal.Signals,
) -> None:
    """Exercise the installed handlers with and without a Unix alarm, including repeated cancellation."""

    guard, broker, report, _ = sandbox
    existing = broker.accounts.copy()
    alarm = Mock()
    monkeypatch.setattr(signal, "alarm", alarm, raising=False)
    signals = [signal.SIGINT, signal.SIGTERM]

    if unix_alarm:
        signals.append(signal.SIGALRM)

    else:
        monkeypatch.delattr(signal, "SIGALRM", raising=False)

    previous = {sig: signal.getsignal(sig) for sig in signals}
    reply = broker.Reply

    def Interrupt() -> None:
        """Deliver a cancellation to the actual handler without signaling the test runner."""

        handler = signal.getsignal(signum)
        assert callable(handler) and handler is not previous[signum], "No cleanup-aware handler was installed"
        handler(signum, None)

    def Reply(method: str, body: dict[str, Any]) -> object:
        """Send another cancellation after the closure was dispatched."""

        if method == CLOSE:
            Interrupt()

        return reply(method, body)

    monkeypatch.setattr(broker, "Reply", Reply)

    try:
        with pytest.raises(guard.DeadlineExceeded), guard.Sandbox(report) as scope:
            instrument = {"uid": ORDER_BODY["instrumentId"], "figi": ORDER_RECEIPT["figi"]}

            with scope.Write("PostOrder", instrument):
                assert scope.rpc(POST_ORDER, **ORDER_BODY) == ORDER_RECEIPT

            Interrupt()
            pytest.fail("Cancellation returned to the scenario")

        assert all(signal.getsignal(sig) == prior for sig, prior in previous.items()), "The guard leaked a signal handler"

    finally:
        for sig, prior in previous.items():
            signal.signal(sig, prior)

    writes = LIFECYCLE_WRITES | {POST_ORDER, CANCEL_ORDER}
    assert [route for route in broker.Routes() if route in writes] == [OPEN, FUND, POST_ORDER, CANCEL_ORDER, CLOSE]
    assert broker.order is None and broker.accounts == existing, "Cancellation changed the original account inventory"
    assert broker.calls[-1][:2] == (LIST, {"status": "ACCOUNT_STATUS_ALL"}), "No independent closure readback after cancellation"
    assert "sdk.cleanup" in report.passed and not report.failed

    if unix_alarm:
        assert alarm.call_args_list == [call(480), call(100), call(0)]

    else:
        alarm.assert_not_called()


@pytest.mark.parametrize("cleanup_expires", [False, True])
def test_PortableWatchdogsSeparateApplicationAndCleanupDeadlines(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], monkeypatch: pytest.MonkeyPatch, cleanup_expires: bool,
) -> None:
    """Advance portable watchdogs explicitly to test expiration without wall-clock sleeps."""

    guard, broker, report, _ = sandbox
    existing = broker.accounts.copy()
    previous = signal.getsignal(signal.SIGINT)
    monkeypatch.delattr(signal, "SIGALRM", raising=False)
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(time, "monotonic", clock)
    watchdogs: list[tuple[float, Callable[[], None], Mock]] = []

    def Timer(interval: float, callback: Callable[[], None]) -> Mock:
        """Hold the scheduled callback until the scenario explicitly advances the clock."""

        timer = Mock()
        watchdogs.append((interval, callback, timer))

        return timer

    monkeypatch.setattr(guard, "Timer", Timer, raising=False)
    reply = broker.Reply

    def Reply(method: str, body: dict[str, Any]) -> object:
        """Expire cleanup after closure was accepted but before independent evidence returns."""

        response = reply(method, body)

        if cleanup_expires and method == CLOSE:
            clock.return_value += 100
            watchdogs[1][1]()
            pytest.fail("Cleanup resumed after its deadline")

        return response

    monkeypatch.setattr(broker, "Reply", Reply)
    failure = guard.CleanupFailure if cleanup_expires else guard.DeadlineExceeded

    try:
        with pytest.raises(failure), guard.Sandbox(report):
            handler = signal.getsignal(signal.SIGINT)
            assert callable(handler) and handler is not previous, "The portable watchdog cannot interrupt the private worker"
            assert len(watchdogs) == 1, "There must be only one watchdog before cleanup"
            clock.return_value += 480
            watchdogs[0][1]()
            pytest.fail("The application resumed after its deadline")

        assert signal.getsignal(signal.SIGINT) == previous, "The watchdog leaked its signal handler"

    finally:
        signal.signal(signal.SIGINT, previous)

    assert [interval for interval, _, _ in watchdogs] == [480, 100], "Cleanup did not receive an independent time budget"

    for _, _, timer in watchdogs:
        timer.start.assert_called_once()
        timer.cancel.assert_called_once()

    assert broker.Writes() == [OPEN, FUND, CLOSE] and broker.accounts == existing

    if cleanup_expires:
        assert "sdk.cleanup" in report.failed and "sdk.cleanup" not in report.passed
        assert broker.Routes()[-1] == CLOSE, "Expired cleanup attempted an extra broker operation"

    else:
        assert "sdk.cleanup" in report.passed
        assert broker.calls[-1][:2] == (LIST, {"status": "ACCOUNT_STATUS_ALL"})


def test_TerminationAtTheScenarioBoundaryStillClosesTheFreshAccount(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock],
) -> None:
    """Deliver termination in the real context generator immediately after its final scenario check."""

    guard, broker, report, _ = sandbox
    existing = broker.accounts.copy()
    context = guard.Sandbox(report)
    boundary = context.gen.gi_frame
    prior_trace = sys.gettrace()
    checked = interrupted = False

    def Trace(frame: FrameType, event: str, _value: object) -> Callable | None:
        """Select the control-flow edge after the checkpoint returns without fixed source lines."""

        nonlocal checked, interrupted

        if frame is boundary:
            if event == "line" and checked and not interrupted:
                interrupted = True
                handler = signal.getsignal(signal.SIGTERM)
                assert callable(handler), "No cancellation handler at the scenario boundary"
                handler(signal.SIGTERM, frame)

            return Trace

        if frame.f_back is boundary and frame.f_code is checkpoint:
            checked = checked or event == "return"

            return Trace

        return None

    try:
        with pytest.raises(guard.DeadlineExceeded), context as scope:
            checkpoint = scope._Check.__func__.__code__
            sys.settrace(Trace)

    finally:
        sys.settrace(prior_trace)

    assert interrupted, "The test did not interrupt the transition to cleanup"
    assert broker.Writes() == [OPEN, FUND, CLOSE] and broker.accounts == existing
    assert broker.calls[-1][:2] == (LIST, {"status": "ACCOUNT_STATUS_ALL"})
    assert "sdk.cleanup" in report.passed


@pytest.mark.parametrize("lost_cancel", [False, True])
def test_ConfirmedOrderIsCancelledOnceAndAnUncertainCancelIsNotReplayed(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], lost_cancel: bool,
) -> None:
    """Use contract-shaped receipts and exchange IDs to reconcile the exact owned active order."""

    guard, broker, report, sleep = sandbox

    if lost_cancel:
        broker.cancel_error = broker.http.Timeout(PROVIDER_DETAIL)

    def Exercise() -> None:
        """Submit one known request and leave its active limit order to cleanup."""

        with guard.Sandbox(report) as scope:
            instrument = {"uid": ORDER_BODY["instrumentId"], "figi": ORDER_RECEIPT["figi"]}

            with scope.Write("PostOrder", instrument):
                assert scope.rpc(POST_ORDER, **ORDER_BODY) == ORDER_RECEIPT

            if lost_cancel:
                with scope.Write("CancelOrder", ORDER_RECEIPT["orderId"]):
                    scope.rpc(CANCEL_ORDER, accountId=NEW_ACCOUNT, orderId=ORDER_RECEIPT["orderId"])

    if lost_cancel:
        with pytest.raises(RuntimeError):
            Exercise()

    else:
        Exercise()

    writes = LIFECYCLE_WRITES | {POST_ORDER, CANCEL_ORDER}
    assert [route for route in broker.Routes() if route in writes] == [OPEN, FUND, POST_ORDER, CANCEL_ORDER, CLOSE]
    assert broker.order is None and set(broker.accounts) == {OLD_ACCOUNT}
    sleep.assert_not_called()


def test_SameInstrumentOrderCannotBeSentWithoutWritePermit(sandbox: tuple[ModuleType, _Broker, _Report, Mock]) -> None:
    """A correctly scoped order still requires explicit one-shot write authorization."""

    guard, broker, report, _ = sandbox

    with pytest.raises(RuntimeError), guard.Sandbox(report) as scope:
        scope.rpc(POST_ORDER, **ORDER_BODY)

    assert POST_ORDER not in broker.Routes(), "An unapproved write reached the broker"
    assert broker.Writes() == [OPEN, FUND, CLOSE]


@pytest.mark.parametrize("conflict", [None, "instrument", "lots", "request-id"])
def test_LostAsyncReceiptUsesOriginalRequestIdBeforeCleanup(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], conflict: str | None,
) -> None:
    """Resolve an uncertain async write using read-only proof and never replay the submission."""

    guard, broker, _, _ = sandbox
    report = import_module("functional.reporting").Report((*LIFECYCLE_CHECKS, "cli.orders.submit"), "2.0.391", "stable")
    broker.async_error = broker.http.Timeout(PROVIDER_DETAIL)
    broker.async_state_changes = {
        None: {}, "instrument": {"instrumentUid": "fixture-foreign-uid"}, "lots": {"lotsRequested": "2"},
        "request-id": {"orderRequestId": "fixture-foreign-request-id"},
    }[conflict]

    def Submit() -> None:
        """Dispatch the approved asynchronous limit order once from the active scope."""

        instrument = {"uid": ORDER_BODY["instrumentId"], "figi": ORDER_RECEIPT["figi"]}

        with scope.Write("PostSandboxOrderAsync", instrument):
            scope.rpc(POST_ASYNC, **ORDER_BODY, priceType="PRICE_TYPE_CURRENCY")

    with pytest.raises(RuntimeError), guard.Sandbox(report) as scope:
        report.Run("cli.orders.submit", Submit)

    expected_state_read = {
        "accountId": NEW_ACCOUNT, "orderId": ORDER_BODY["orderId"], "orderIdType": "ORDER_ID_TYPE_REQUEST",
    }
    assert [body for route, body, _ in broker.calls if route == READ_ORDER_BY_REQUEST] == [expected_state_read]
    writes = LIFECYCLE_WRITES | {POST_ASYNC, CANCEL_ORDER}
    observed = [route for route in broker.Routes() if route in writes]
    statuses = {row["key"]: row["status"] for row in report.Finish()["rows"]}
    assert statuses["cli.orders.submit"] == "FAIL", "An uncertain submission was reported as acknowledged"

    if conflict is None:
        assert observed == [OPEN, FUND, POST_ASYNC, CANCEL_ORDER, CLOSE]
        assert broker.order is None and set(broker.accounts) == {OLD_ACCOUNT}
        assert statuses["sdk.cleanup"] == "PASS"

    else:
        assert observed == [OPEN, FUND, POST_ASYNC], "Conflicting async evidence authorized a mutation"
        assert statuses["sdk.cleanup"] == "FAIL"


def test_ContradictoryImmediateAsyncStateCannotAuthorizeCleanupWrites(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock],
) -> None:
    """Keep a rejected order-state observation from becoming a binding usable by cleanup."""

    guard, broker, report, _ = sandbox
    broker.async_state_changes = {"instrumentUid": "fixture-foreign-uid"}
    instrument = {"uid": ORDER_BODY["instrumentId"], "figi": ORDER_RECEIPT["figi"]}

    with pytest.raises(RuntimeError), guard.Sandbox(report) as scope, scope.Write("PostSandboxOrderAsync", instrument):
        scope.rpc(POST_ASYNC, **ORDER_BODY, priceType="PRICE_TYPE_CURRENCY")
        scope.rpc(READ_ORDER_BY_REQUEST, accountId=NEW_ACCOUNT, orderId=ORDER_BODY["orderId"], orderIdType="ORDER_ID_TYPE_REQUEST")

    assert broker.Routes().count(READ_ORDER_BY_REQUEST) == 1, "Contradictory evidence should block further order-state reads"
    writes = LIFECYCLE_WRITES | {POST_ASYNC, CANCEL_ORDER}
    assert [route for route in broker.Routes() if route in writes] == [OPEN, FUND, POST_ASYNC], (
        "A rejected state response still authorized cancellation or closure"
    )
    assert "sdk.cleanup" in report.failed


def test_LostOpenIsReconciledAndClosedWithoutFundingOrReplay(sandbox: tuple[ModuleType, _Broker, _Report, Mock]) -> None:
    """A unique fresh account can be reclaimed after an uncertain creation acknowledgment."""

    guard, broker, report, sleep = sandbox
    broker.open_error = broker.http.Timeout(PROVIDER_DETAIL)

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        pytest.fail("Uncertain creation authorized the functional scenario")

    assert broker.Writes() == [OPEN, CLOSE], "Uncertain creation retried, was funded, or skipped owned cleanup"
    assert set(broker.accounts) == {OLD_ACCOUNT}
    assert report.failed == ["cli.open-account"]
    assert broker.Routes()[-1] == LIST
    sleep.assert_not_called()


@pytest.mark.parametrize("reconciliation", ["foreign-receipt", "same-name-ambiguity"])
def test_ConflictingCreationCannotAuthorizeFundingOrClosure(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], reconciliation: str,
) -> None:
    """A reused account ID or ambiguous creation name never authorizes another mutation."""

    guard, broker, report, _ = sandbox

    if reconciliation == "foreign-receipt":
        broker.open_reply_id = OLD_ACCOUNT

    else:
        broker.open_extra_id = SECOND_ACCOUNT

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        pytest.fail("Conflicting ownership authorized the functional scenario")

    assert broker.Writes() == [OPEN]
    assert OLD_ACCOUNT in broker.accounts
    assert broker.Routes()[-1] == LIST


@pytest.mark.parametrize("closed_state", ["closed", "absent"])
def test_LostCloseReceiptFailsCliButPassesIndependentlyVerifiedCleanup(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], closed_state: str,
) -> None:
    """Keep the command's lost receipt distinct from conclusive independent cleanup evidence."""

    guard, broker, _, sleep = sandbox
    report = import_module("functional.reporting").Report(LIFECYCLE_CHECKS, "2.0.391", "stable")
    old = broker.accounts[OLD_ACCOUNT].copy()
    broker.close_error = broker.http.Timeout(PROVIDER_DETAIL)
    broker.close_state = closed_state

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        assert broker.Writes() == [OPEN, FUND]

    statuses = {row["key"]: row["status"] for row in report.Finish()["rows"]}
    assert statuses == dict.fromkeys(LIFECYCLE_CHECKS, "PASS") | {"cli.close-account": "FAIL"}
    assert broker.Writes() == [OPEN, FUND, CLOSE], "The lost acknowledgment triggered a replay"
    assert broker.accounts[OLD_ACCOUNT] == old
    assert broker.accounts.get(NEW_ACCOUNT, {"status": "ACCOUNT_STATUS_CLOSED"})["status"] == "ACCOUNT_STATUS_CLOSED"
    assert broker.calls[-1][:2] == (LIST, {"status": "ACCOUNT_STATUS_ALL"})
    sleep.assert_not_called()


@pytest.mark.parametrize("uncertain", ["fund", "close-still-open", "unrelated-account-disappeared"])
def test_FailedMutationOrClosureReadbackNeverReportsSuccessOrReplays(
    sandbox: tuple[ModuleType, _Broker, _Report, Mock], uncertain: str,
) -> None:
    """Read back an uncertain mutation and fail if acknowledgment or old inventory was lost."""

    guard, broker, report, sleep = sandbox

    if uncertain == "fund":
        broker.fund_error = broker.http.Timeout(PROVIDER_DETAIL)

    elif uncertain == "close-still-open":
        broker.close_error = broker.http.Timeout(PROVIDER_DETAIL)
        broker.close_state = "open"

    else:
        broker.remove_during_close = True

    with pytest.raises(RuntimeError), guard.Sandbox(report):
        assert uncertain != "fund", "An uncertain deposit authorized further scenarios"

    assert broker.Writes() == [OPEN, FUND, CLOSE], "A conditional cleanup mutation was replayed or omitted"
    assert broker.Routes()[-1] == LIST
    expected_key = "cli.pay-in" if uncertain == "fund" else "sdk.cleanup"
    assert expected_key in report.failed

    if uncertain == "close-still-open":
        assert broker.accounts[NEW_ACCOUNT]["status"] == "ACCOUNT_STATUS_OPEN"
        assert "cli.close-account" in report.failed

    else:
        assert NEW_ACCOUNT not in broker.accounts
        sleep.assert_not_called()
