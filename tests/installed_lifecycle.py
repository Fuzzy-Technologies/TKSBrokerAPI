"""Exercise an installed sandbox account lifecycle. Offline unless explicitly authorized."""

import json
import multiprocessing
import os
import re
import runpy
import subprocess
import sys
import sysconfig
import traceback
from collections.abc import Iterator
from contextlib import ExitStack, chdir, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import distribution
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import requests

PREFIX = "https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
LIST = "UsersService/GetAccounts"
OPEN = "SandboxService/OpenSandboxAccount"
PAY = "SandboxService/SandboxPayIn"
CLOSE = "SandboxService/CloseSandboxAccount"
ALL = {"status": "ACCOUNT_STATUS_ALL"}
READS = {
    "OperationsService/GetPortfolio", "OperationsService/GetPositions", "OrdersService/GetOrders",
    "StopOrdersService/GetStopOrders", "SandboxService/GetSandboxPositions", "SandboxService/GetSandboxPortfolio",
}
CATALOGUE = {"InstrumentsService/" + key for key in ("Shares", "Bonds", "Currencies", "Etfs", "Futures")}
FIRST = Decimal("100000.00")
SECOND = Decimal("2500.50")
TOTAL = Decimal("102500.50")
SYNTHETIC = "offline-sandbox-480"
VARIABLES = ("TKS_SANDBOX_TOKEN", "TKS_API_TOKEN", "TKS_ACCOUNT_ID")
RECEIPT_PATH = "SANDBOX_LIFECYCLE_RECEIPT"
NATIVE_POSITIONS = "SandboxService/GetSandboxPositions"
POSITION_GROUPS = {"blocked", "securities", "futures", "options"}
SCRIPT = Path(__file__).resolve()


class BalanceMismatch(RuntimeError):
    """The typed positions balance differs from the idle fixture's verified RUB amount."""


def Require(verified: bool) -> None:
    """Fail without propagating private data or depending on enabled assertions."""

    if not verified:
        raise RuntimeError("Sandbox evidence incomplete")


def Rub(amount: Decimal) -> dict:
    """Encode synthetic nonnegative RUB amounts independently in units and nanounits."""

    return {"currency": "rub", "units": str(int(amount)), "nano": int((amount % 1) * 1_000_000_000)}


def Row(identifier: str, name: str) -> dict:
    """Build one synthetic fully accessible open account."""

    return {"id": identifier, "name": name, "status": "ACCOUNT_STATUS_OPEN",
            "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"}


def Index(payload: dict) -> dict:
    """Require one unambiguous full inventory. Preserve inactive IDs and all metadata."""

    Require(set(payload) == {"accounts"} and type(payload["accounts"]) is list)
    index = {}

    for row in payload["accounts"]:
        key = row["id"]
        Require(type(key) is str and bool(key) and key.strip() == key and key not in index)
        index[key] = row

    return index


def EmptyPositions(payload: object, account_id: str) -> bool:
    """Require an explicit empty cash list from a complete, idle account read."""

    return (
        type(payload) is dict and payload.get("accountId") == account_id
        and payload.get("brokerAccountId", account_id) == account_id
        and set(payload) <= {"accountId", "brokerAccountId", "money", "limitsLoadingInProgress"} | POSITION_GROUPS
        and payload.get("limitsLoadingInProgress") is False and payload.get("money") == []
        and all(payload.get(group, []) == [] for group in POSITION_GROUPS)
    )


def ProtectedCI() -> bool:
    """Allow the reviewed develop workflow to keep its receipt only in memory."""

    return (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("GITHUB_WORKFLOW_REF")
        == "Fuzzy-Technologies/TKSBrokerAPI/.github/workflows/python-package-ci-cd.yml@refs/heads/develop"
    )


@dataclass
class Scope:
    """Bind the initial inventory and one receipt to the only permissible mutation target."""

    name: str = field(default_factory=lambda: "tks-" + uuid4().hex[:20])
    initial: dict | None = None
    target: str = ""
    owned: dict | None = None
    latest: dict | None = None
    permit: tuple[str, dict] | None = None
    pending: bool = False
    fixture: dict | None = None
    cash: Decimal = Decimal(0)
    calls: int = 0
    connected: bool = False
    empty_fixture: bool = False
    allow_empty_pay: bool = False
    native_positions: dict | None = None
    expected_nav: Decimal = TOTAL
    first_idle_failed: bool = False
    activity_conflict: bool = False
    receipt_fd: int | None = field(default=None, repr=False)
    receipt_id: str | None = field(default=None, repr=False)

    def Verify(self, current: dict, *, closed: bool = False) -> None:
        """Reject any concurrent change, ambiguous identity or stale ownership proof."""

        others = current.copy()
        own = others.pop(self.target, None)
        Require(self.initial is not None and others == self.initial)
        Require(all(row.get("name") != self.name for row in others.values()))

        if self.target:
            Require(self.target not in self.initial)

            if closed and own is None:
                return

            Require(own is not None and own["id"] == self.target and own.get("name") == self.name)

            if closed:
                Require(own["status"] == "ACCOUNT_STATUS_CLOSED")

            else:
                from tksbrokerapi.connectors.tinvest.accounts import _UNSET_CLOSE, _Instant

                Require(self.owned is not None and own == self.owned)
                Require(own["status"] == "ACCOUNT_STATUS_OPEN")
                Require(own.get("accessLevel") == "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS")

                try:
                    closed_at = _Instant(own.get("closedDate"))

                except (TypeError, ValueError):
                    raise RuntimeError("Sandbox evidence incomplete") from None

                Require(closed_at in (None, _UNSET_CLOSE))

    def Bind(self, current: dict) -> None:
        """Pin the complete row for the receipt ID so later checks also detect replacement."""

        Require(self.owned is None and self.target in current)
        self.owned = current[self.target].copy()
        self.Verify(current)

    def RecordOpen(self, payload: dict) -> None:
        """Retain the strict provider receipt independently of subsequent account discovery."""

        from tksbrokerapi.connectors.tinvest.sandbox_contract import ValidateSandboxLifecycleMessage

        ValidateSandboxLifecycleMessage("OpenSandboxAccount", payload, response=True)
        identifier = payload["accountId"]
        Require(self.receipt_id is None and self.initial is not None and identifier not in self.initial)

        if self.receipt_fd is not None:
            record = {
                "account_id": identifier, "name": self.name, "acknowledged_at": datetime.now(UTC).isoformat(),
            }
            data = (json.dumps(record, ensure_ascii=True) + "\n").encode("utf-8")
            Require(os.write(self.receipt_fd, data) == len(data))
            os.fsync(self.receipt_fd)

        self.receipt_id = identifier

    def Authorize(self, route: str, body: dict) -> None:
        """Consume exactly one planned write after the client's own fresh directory read."""

        if route == LIST:
            Require(body in ({}, ALL))

        elif route in CATALOGUE:
            Require("accountId" not in body)

        elif route in READS:
            Require(bool(self.target) and body == {"accountId": self.target})

        else:
            Require(self.permit == (route, body) and self.latest is not None)
            self.permit = None
            self.Verify(self.latest)
            self.latest = None

            if route == OPEN:
                Require(not self.target and body == {"name": self.name})

            else:
                Require(route in (PAY, CLOSE) and bool(self.target) and body["accountId"] == self.target)

                if route == PAY and self.allow_empty_pay:
                    before = self.native_positions
                    Require(type(before) is dict)
                    Require(EmptyPositions(before, self.target) or (
                        before.get("money") == [Rub(Decimal(0))]
                        and EmptyPositions({**before, "money": []}, self.target)
                    ))

    def Simulate(self, route: str, body: dict) -> dict:
        """Serve the installed clients from one stateful in-memory account directory."""

        rows = self.fixture
        Require(rows is not None)

        if route in CATALOGUE:
            # A cache refresh can fall on either side of midnight UTC.
            return {"instruments": [{"ticker": "DEMO"}] if route == "InstrumentsService/Shares" else []}

        if route == LIST:
            return {"accounts": list(rows.values())}

        if route == OPEN:
            rows["fresh-480"] = {**Row("fresh-480", self.name), "closedDate": "1970-01-01T00:00:00.000000000+00:00"}

            return {"accountId": "fresh-480"}

        if route == CLOSE:
            del rows[self.target]

            return {}

        if route == PAY:
            amount = body["amount"]
            self.cash += Decimal(amount["units"]) + Decimal(amount["nano"]).scaleb(-9)

            return {"balance": Rub(self.cash)}

        if route.endswith("Positions"):
            return {
                "accountId": self.target, "money": [] if self.empty_fixture and not self.cash else [Rub(self.cash)], "blocked": [],
                "limitsLoadingInProgress": False,
            }

        if route.endswith("Portfolio"):
            return {
                "accountId": self.target, "positions": [], "totalAmountCurrencies": Rub(self.cash),
                "totalAmountPortfolio": Rub(self.cash),
                "totalAmountShares": Rub(Decimal(0)), "totalAmountBonds": Rub(Decimal(0)),
                "totalAmountEtf": Rub(Decimal(0)), "totalAmountFutures": Rub(Decimal(0)),
                "expectedYield": {"units": "0", "nano": 0},
            }

        Require(route in ("OrdersService/GetOrders", "StopOrdersService/GetStopOrders"))

        return {}

    @contextmanager
    def Transport(self) -> Iterator[None]:
        """Check each prepared request including CLI traffic. Offline requests never reach an adapter."""

        original = requests.adapters.HTTPAdapter.send

        def Send(adapter, request, **options):
            """Check identity, route, body and current scope before any possible I/O."""

            self.calls += 1
            Require(request.method == "POST" and request.url.startswith(PREFIX))
            token = SYNTHETIC if self.fixture is not None else os.environ["TKS_SANDBOX_TOKEN"]
            Require(request.headers["Authorization"] == f"Bearer {token}")
            route = request.url.removeprefix(PREFIX)
            body = json.loads(request.body)
            self.Authorize(route, body)
            full_inventory = route == LIST and body == ALL

            if full_inventory:
                # An interrupted refresh cannot leave an older snapshot eligible for a write.
                self.latest = None

            if route == NATIVE_POSITIONS:
                self.native_positions = None

            if self.fixture is None:
                Require(self.connected and os.environ.get("SANDBOX_LIFECYCLE") == "true" and bool(token.strip()))
                Require("TKS_API_TOKEN" not in os.environ and "TKS_ACCOUNT_ID" not in os.environ)
                Require(options.get("verify") not in (False, None))
                response = original(adapter, request, **options)

            else:
                response = requests.Response()
                response.status_code = 200
                response.request = request
                response.url = request.url
                response.headers["Content-Type"] = "application/json"
                response._content = json.dumps(self.Simulate(route, body)).encode()
                response._content_consumed = True

            Require(response.status_code == 200 and "Content-Range" not in response.headers)

            if full_inventory:
                self.latest = Index(response.json())

            if route == OPEN and self.connected:
                from tksbrokerapi.transport_errors import ParseSuccessPayload

                self.RecordOpen(ParseSuccessPayload(response.content, status_code=response.status_code))

            if route == NATIVE_POSITIONS:
                self.native_positions = response.json()

            if route in ("OperationsService/GetPortfolio", "SandboxService/GetSandboxPortfolio"):
                payload = response.json()
                Require(payload.get("accountId", self.target) == self.target)
                Require(payload.get("brokerAccountId", self.target) == self.target)

                if self.expected_nav == 0 and payload.get("totalAmountPortfolio") not in (None, Rub(Decimal(0))):
                    self.activity_conflict = True

                Require(payload.get("totalAmountPortfolio") == Rub(self.expected_nav))

            if route in ("OrdersService/GetOrders", "StopOrdersService/GetStopOrders"):
                key = "stopOrders" if route.endswith("StopOrders") else "orders"
                payload = response.json()
                # An empty ProtoJSON message can omit its only repeated field.
                Require(type(payload) is dict)
                Require(payload.get("accountId", self.target) == self.target)

                if isinstance(payload.get(key), list) and payload[key]:
                    self.activity_conflict = True

                Require(not payload or (set(payload) <= {key, "accountId"} and payload.get(key) == []))

            return response

        with ExitStack() as stack:
            stack.enter_context(patch.object(requests.adapters.HTTPAdapter, "send", Send))

            if self.fixture is not None:
                for name in ("connect", "connect_ex"):
                    stack.enter_context(patch("socket.socket." + name, side_effect=RuntimeError("Offline only")))

            yield


@contextmanager
def ReceiptFile(scope: Scope) -> Iterator[None]:
    """Reserve one private absolute operator path before any connected work."""

    if not scope.connected:
        yield

        return

    location = os.environ.get(RECEIPT_PATH)

    if os.environ.get("CI") == "true" or os.environ.get("GITHUB_ACTIONS") == "true":
        Require(location is None and ProtectedCI())
        yield

        return

    Require(bool(location))
    path = Path(location)
    Require(path.is_absolute())
    folder = path.parent.resolve()
    Require(not folder.is_relative_to(SCRIPT.parent.parent))

    # Windows inherits the ACL of the operator's private directory.
    if os.name != "nt":
        directory = folder.stat()
        Require(directory.st_uid == os.getuid() and directory.st_mode & 0o077 == 0)

    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    scope.receipt_fd = descriptor

    try:
        yield

    finally:
        scope.receipt_fd = None
        os.close(descriptor)


def Launcher() -> Path:
    """Locate the installed console script belonging to the interpreter under test."""

    path = Path(sysconfig.get_path("scripts")) / ("tksbrokerapi.exe" if os.name == "nt" else "tksbrokerapi")
    Require(path.is_file())

    return path


def Command(scope: Scope, args: tuple[str, ...]) -> tuple[Scope, str]:
    """Run the packaged launcher in a fresh process with the same guarded transport."""

    output, errors = StringIO(), StringIO()
    before = tuple(os.environ.get(key) for key in VARIABLES)
    sys.argv = [str(Launcher()), "--sandbox", *args]

    with redirect_stdout(output), redirect_stderr(errors), scope.Transport():
        try:
            runpy.run_path(sys.argv[0], run_name="__main__")

        except SystemExit as result:
            Require(result.code == 0)

        else:
            raise RuntimeError("Missing CLI exit status")

    Require(before == tuple(os.environ.get(key) for key in VARIABLES))
    Require(not errors.getvalue() and scope.permit is None)

    return scope, output.getvalue().strip()


class Installed:
    """Use a new facade context for each action and spawned processes for all console commands."""

    def __init__(self, scope: Scope) -> None:
        """Check package provenance and the lifecycle surface before authorizing any operation."""

        from tksbrokerapi import TKSBrokerAPI as broker

        origin = distribution("tksbrokerapi").locate_file("tksbrokerapi/TKSBrokerAPI.py")
        Require(Path(broker.__file__).resolve() == Path(origin).resolve())
        Launcher()

        for method in (
            "GetAccounts", "OpenSandboxAccount", "SandboxPayIn", "ReadPositions", "ReadPortfolio", "CloseSandboxAccount",
        ):
            Require(callable(getattr(broker.TInvest, method, None)))

        self.scope = scope
        self.broker = broker

    def CLI(self, *args: str) -> str:
        """Wait for one command only. Never resubmit a timed-out child operation."""

        with multiprocessing.get_context("spawn").Pool(1) as pool:
            result = pool.apply_async(Command, (self.scope, args))
            updated, output = result.get(timeout=120)

        self.scope.fixture = updated.fixture
        self.scope.cash = updated.cash
        self.scope.latest = updated.latest
        self.scope.permit = updated.permit

        return output

    def Directory(self) -> dict:
        """Cross-check the typed account directory with the complete original response."""

        self.scope.latest = None

        with self.broker.TInvest(sandbox=True) as client:
            directory = client.GetAccounts()

        rows = self.scope.latest
        Require(rows is not None and directory.complete and directory.provider == "t-invest")
        Require(directory.environment.value == "sandbox" and len(directory.entries) == len(rows))
        Require({entry.account.account_id for entry in directory.entries} == set(rows))

        return rows

    def Open(self, cli: bool) -> str:
        """Request exactly one new ID using the unique name of this run."""

        scope = self.scope
        scope.latest = None
        scope.permit = (OPEN, {"name": scope.name})

        if cli:
            return self.CLI("--open-account", "--account-name", scope.name)

        with self.broker.TInvest(sandbox=True) as client:
            return client.OpenSandboxAccount(name=scope.name).account_id

    def Pay(self, amount: Decimal, expected: Decimal, cli: bool) -> None:
        """Compare the exact broker-reported RUB receipt and its independent change check."""

        scope = self.scope
        scope.latest = None
        scope.native_positions = None
        scope.permit = (PAY, {"accountId": scope.target, "amount": Rub(amount)})

        if cli:
            value, currency = self.CLI("--account-id", scope.target, "--pay-in", str(amount)).split()
            Require(currency == "RUB" and Decimal(value) == expected)

        else:
            with self.broker.TInvest(sandbox=True) as client:
                result = client.SandboxPayIn(accountId=scope.target, amount=amount)

            independently_zero = scope.allow_empty_pay and amount == expected == FIRST
            Require(result.delta_matches is True or (independently_zero and result.delta_matches is None))
            Require(result.balance.currency == "RUB")
            Require(result.balance.amount == expected)

        Require(scope.permit is None)

    def Inspect(self, expected: Decimal) -> bool:
        """Verify idle cash and absence of holdings, active orders and reservations before proceeding."""

        from tksbrokerapi.connectors.tinvest.reads import _IsComplete
        from tksbrokerapi.cost_evidence import EvidenceStatus
        from tksbrokerapi.domain.money import Money

        scope = self.scope
        key = scope.target
        legacy = self.broker.TinkoffBrokerServer(sandbox=True, accountId=key)
        evidence = legacy.RequestPositions()
        Require(evidence.get("accountId") == key and evidence.get("brokerAccountId", key) == key)
        Require(set(evidence) <= {
            "accountId", "brokerAccountId", "money", "limitsLoadingInProgress",
        } | POSITION_GROUPS)
        Require(evidence.get("limitsLoadingInProgress", False) is False)
        legacy_empty = expected == 0 and EmptyPositions(evidence, key)
        legacy_cash = evidence.get("money")

        if any(evidence.get(group, []) != [] for group in POSITION_GROUPS) or (
            legacy_cash is not None and legacy_cash != [Rub(expected)] and not legacy_empty
        ):
            scope.activity_conflict = True

        Require(not scope.activity_conflict)
        Require(legacy_empty or (legacy_cash == [Rub(expected)] and type(legacy_cash[0]["nano"]) is int))
        scope.native_positions = None

        with self.broker.TInvest(sandbox=True, accountId=key) as client:
            positions = client.ReadPositions()

        account = positions.scope.account
        Require(account.provider == "t-invest" and account.environment.value == "sandbox" and account.account_id == key)
        Require(positions.scope.source == NATIVE_POSITIONS)
        Require(positions.status is EvidenceStatus.OBSERVED and positions.value is not None)
        value = positions.value

        if value.blocked_money or value.securities or value.futures or value.options:
            scope.activity_conflict = True
            raise RuntimeError("Sandbox evidence incomplete")

        if legacy_empty:
            if value.money and value.money != (Money(Decimal(0), "RUB"),):
                scope.activity_conflict = True

            Require(not value.money and EmptyPositions(scope.native_positions, key))
            Require(scope.owned is not None and scope.initial is not None and key not in scope.initial)
            scope.expected_nav = Decimal(0)

            try:
                portfolio = legacy.RequestPortfolio()

            finally:
                scope.expected_nav = TOTAL

            Require(_IsComplete(portfolio))
            Require(portfolio.get("accountId") == key and portfolio.get("brokerAccountId", key) == key)
            Require(portfolio.get("totalAmountPortfolio") == Rub(Decimal(0)))
            Require(type(portfolio["totalAmountPortfolio"]["nano"]) is int)

            if any(portfolio.get(group, []) != [] for group in ("positions", "virtualPositions")) or any(
                value != Rub(Decimal(0)) for field, value in portfolio.items() if field.startswith("totalAmount")
            ):
                scope.activity_conflict = True
                raise RuntimeError("Sandbox evidence incomplete")

        elif value.money != (Money(expected, "RUB"),):
            scope.activity_conflict = True
            raise BalanceMismatch("Unexpected sandbox cash balance")

        Require(legacy.RequestPendingOrders() == [] and legacy.RequestStopOrders() == [])

        return legacy_empty

    def Reports(self) -> None:
        """Read the selected portfolio through both public interfaces before cleanup."""

        key = self.scope.target

        with self.broker.TInvest(sandbox=True, accountId=key) as client:
            snapshot = client.ReadPortfolio()

        Require(snapshot.account.account_id == key and snapshot.account.environment.value == "sandbox")
        report = self.CLI("--account-id", key, "--overview")
        Require(re.findall(r"\*\*Account ID:\*\* ([^\r\n]*)", report) == [f"[{key}]"])
        Require(re.findall(r"\*\*Portfolio cost:\*\* ([^\r\n]*)", report) == [f"{TOTAL} RUB"])

    def Close(self, cli: bool) -> None:
        """Authorize one explicit close after an independent ownership check."""

        scope = self.scope
        scope.latest = None
        scope.permit = (CLOSE, {"accountId": scope.target})

        if cli:
            receipt = self.CLI("--account-id", scope.target, "--close-account", "--confirm-close")
            Require(receipt == f"Closed sandbox account {scope.target}")

        else:
            with self.broker.TInvest(sandbox=True) as client:
                client.CloseSandboxAccount(accountId=scope.target)

        Require(scope.permit is None)


def Exercise(client: Installed, *, reverse: bool = False) -> None:
    """Prove ownership before cleanup. Unknown writes leave only a read-only reconciliation path."""

    scope = client.scope
    Require(not reverse or scope.fixture is not None)
    scope.initial = client.Directory()
    scope.Verify(scope.initial)
    scope.pending = True
    acknowledged_balance = None
    uncertain_write = False

    try:
        scope.target = client.Open(reverse)
        Require(bool(scope.target) and scope.target.strip() == scope.target and scope.permit is None)
        Require(not scope.connected or scope.receipt_id == scope.target)
        scope.Bind(client.Directory())
        acknowledged_balance = Decimal(0)

        try:
            scope.allow_empty_pay = client.Inspect(acknowledged_balance) is True

        except (Exception, KeyboardInterrupt):
            scope.first_idle_failed = True
            raise

        for amount, use_cli in ((FIRST, reverse), (SECOND, not reverse)):
            scope.Verify(client.Directory())
            expected = acknowledged_balance + amount
            uncertain_write = True

            try:
                client.Pay(amount, expected, use_cli)

            finally:
                scope.allow_empty_pay = False

            uncertain_write = False
            acknowledged_balance = expected
            client.Inspect(acknowledged_balance)

        Require(acknowledged_balance == TOTAL)
        client.Reports()

    finally:
        try:
            if acknowledged_balance is not None and not uncertain_write and not scope.activity_conflict:
                scope.Verify(client.Directory())
                client.Inspect(acknowledged_balance)
                client.Close(not reverse)
                scope.Verify(client.Directory(), closed=True)
                scope.pending = False

        finally:
            if scope.pending:
                scope.permit = None
                # Read only. A matching name or a changed directory cannot replace a missing receipt.
                client.Directory()


def Missing(client: Installed, sandbox: bool) -> None:
    """Check that the other mode's synthetic variable cannot authorize even the first request."""

    api = client.broker
    key = "TKS_SANDBOX_TOKEN" if sandbox else "TKS_API_TOKEN"
    Require(key not in os.environ and client.scope.fixture is not None)

    for constructor in (api.TInvest, api.TinkoffBrokerServer):
        try:
            if constructor is api.TInvest:
                with constructor(sandbox=sandbox) as session:
                    session.GetAccounts()

            else:
                constructor(sandbox=sandbox).RequestAccounts()

        except RuntimeError as error:
            Require(key in str(error))

        else:
            raise RuntimeError("Credential unexpectedly accepted")

    sys.argv = [str(Launcher()), *(["--sandbox"] if sandbox else []), "--accounts"]
    errors = StringIO()

    with redirect_stderr(errors):
        try:
            runpy.run_path(sys.argv[0], run_name="__main__")

        except SystemExit as result:
            Require(result.code != 0 and key in errors.getvalue())

        else:
            raise RuntimeError("Missing CLI exit status")

    Require(client.scope.calls == 0)


def Boundary(client: Installed) -> None:
    """Exercise the per-call limit on the public Python path with synthetic funds only."""

    scope = client.scope
    Require(scope.fixture == {})
    scope.initial = client.Directory()
    scope.target = client.Open(False)
    scope.Bind(client.Directory())
    limit = Decimal("30000000")
    client.Pay(limit, limit, False)
    calls = scope.calls

    with client.broker.TInvest(sandbox=True) as session:
        try:
            session.SandboxPayIn(accountId=scope.target, amount=Decimal("30000000.000000001"))

        except ValueError:
            Require(scope.calls == calls)

        else:
            raise RuntimeError("Excessive funding accepted")

    client.Close(False)


def NegativeControl(client: Installed) -> None:
    """Change one nanounit on the typed route only. Legacy evidence must still match."""

    scope = client.scope
    Require(scope.fixture == {} and not scope.connected)
    scope.target = "idle-480"
    scope.fixture[scope.target] = Row(scope.target, scope.name)
    scope.cash = TOTAL
    simulate = scope.Simulate

    def Contradiction(route: str, body: dict) -> dict:
        """Leave the legacy balance, account and currency intact."""

        payload = simulate(route, body)

        if route == "SandboxService/GetSandboxPositions":
            payload["money"][0]["nano"] += 1

        return payload

    client.Inspect(TOTAL)

    with patch.object(scope, "Simulate", Contradiction):
        try:
            client.Inspect(TOTAL)

        except BalanceMismatch:
            return

    raise RuntimeError("The installed client accepted a contradictory positions balance")


def Offline() -> None:
    """Discard caller credentials before starting any synthetic client in a child process."""

    for mode in ("--forward", "--reverse", "--limit", "--mismatch", "--missing-sandbox", "--missing-live"):
        environment = {key: value for key, value in os.environ.items() if not key.startswith(("TKS_", "SANDBOX_"))}

        if mode != "--missing-sandbox":
            environment["TKS_SANDBOX_TOKEN"] = SYNTHETIC

        if mode in ("--missing-sandbox", "--reverse"):
            environment.update(TKS_API_TOKEN="offline-live-480", TKS_ACCOUNT_ID="configured-live-480")

        result = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), mode], env=environment,
            capture_output=True, timeout=600, check=False,
        )

        if result.returncode or result.stdout.strip() != b"PASS_FIXTURE" or result.stderr:
            # Only the selected synthetic case and local runner line numbers may reach CI logs.
            locations = re.search(rb"^PROBE ([0-9,]+)\r?$", result.stderr, re.MULTILINE)
            detail = locations[1].decode("ascii") if locations else "unavailable"
            print(f"Offline case {mode} failed at runner lines {detail}", file=sys.stderr)

            raise RuntimeError("Offline case failed")


def Main(mode: str, scope: Scope) -> str:
    """Isolate all reports. Only a separate flag and explicit opt-in enable sandbox I/O."""

    if mode == "--offline":
        Require(sys.flags.isolated and __debug__)
        Offline()

        return "PASS_OFFLINE_LIFECYCLE"

    if mode == "--authorized-sandbox":
        Require(os.environ.get("SANDBOX_LIFECYCLE") == "true")
        Require(bool(os.environ.get("TKS_SANDBOX_TOKEN", "").strip()))
        Require("TKS_API_TOKEN" not in os.environ and "TKS_ACCOUNT_ID" not in os.environ)
        Require(sys.flags.isolated and __debug__)
        scope.connected = True

    else:
        Require(sys.flags.isolated and __debug__)
        Require(mode in ("--forward", "--reverse", "--limit", "--mismatch", "--missing-sandbox", "--missing-live"))
        scope.fixture = {"old": Row("old", "existing"), "other": Row("other", "existing")} if mode == "--reverse" else {}
        scope.empty_fixture = mode == "--forward"

    before = tuple(os.environ.get(key) for key in VARIABLES)

    with (
        ReceiptFile(scope), TemporaryDirectory() as work, chdir(work), open(os.devnull, "w") as sink,
        redirect_stdout(sink), redirect_stderr(sink), scope.Transport(),
    ):
        if scope.fixture is not None and mode != "--reverse":
            catalogue = Path("dump.sandbox.json")
            catalogue.write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")

            if mode == "--mismatch":
                # Exercise a stale UTC snapshot as well as a cold start in --reverse.
                os.utime(catalogue, (0, 0))

        client = Installed(scope)

        if scope.connected:
            help_text = client.CLI("--help")
            Require(all(flag in help_text for flag in (
                "--sandbox", "--open-account", "--pay-in", "--close-account", "--confirm-close", "--overview",
            )))

        if mode.startswith("--missing-"):
            Missing(client, mode == "--missing-sandbox")

        elif mode == "--mismatch":
            NegativeControl(client)

        elif mode == "--limit":
            Boundary(client)

        else:
            Exercise(client, reverse=mode == "--reverse")

    Require(before == tuple(os.environ.get(key) for key in VARIABLES))

    return "PASS_SANDBOX_LIFECYCLE" if scope.connected else "PASS_FIXTURE"


if __name__ == "__main__":
    state = Scope()

    try:
        Require(len(sys.argv) == 2)
        outcome = Main(sys.argv[1], state)

    except (Exception, KeyboardInterrupt, SystemExit) as failure:
        if state.fixture is not None:
            frames = traceback.extract_tb(failure.__traceback__)
            numbers = [str(frame.lineno) for frame in frames if Path(frame.filename).resolve() == SCRIPT]
            print("PROBE " + ",".join(numbers), file=sys.stderr)

        if state.connected and not ProtectedCI() and state.first_idle_failed:
            if state.pending:
                raise SystemExit("FAIL_LIFECYCLE_INITIAL_IDLE_UNRESOLVED_CLEANUP") from None

            raise SystemExit("FAIL_LIFECYCLE_INITIAL_IDLE") from None

        if state.pending:
            raise SystemExit("FAIL_LIFECYCLE_UNRESOLVED_CLEANUP") from None

        raise SystemExit("FAIL_LIFECYCLE") from None

    print(outcome)
