"""Offline regressions for installed lifecycle isolation, ownership and ambiguous outcomes."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from installed_lifecycle import (
    ALL,
    CLOSE,
    FIRST,
    LIST,
    NATIVE_POSITIONS,
    OPEN,
    PAY,
    PREFIX,
    RECEIPT_PATH,
    SCRIPT,
    SYNTHETIC,
    TOTAL,
    Exercise,
    Index,
    Installed,
    Main,
    Offline,
    ReceiptFile,
    Row,
    Rub,
    Scope,
)

from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SANDBOX_METHODS,
    ValidateSandboxLifecycleMessage,
)


class Scenario:
    """Independent account model. Each fault is injected on exactly one operation."""

    def __init__(self, count: int, fault: str = "") -> None:
        """Start with any number of pre-existing accounts, including a closed one."""

        self.scope = Scope(name="this-run", fixture={})
        self.rows = {str(number): Row(str(number), "unrelated") for number in range(count)}

        if count > 1:
            self.rows["0"]["status"] = "ACCOUNT_STATUS_CLOSED"

        self.original = deepcopy(self.rows)
        self.balance = Decimal(0)
        self.fault = fault
        self.actions = []
        self.reads = 0

    def Directory(self) -> dict:
        """Return independent evidence on each read."""

        self.reads += 1

        return deepcopy(self.rows)

    def Open(self, cli: bool) -> str:
        """Return a controlled receipt independently of subsequent account discovery."""

        self.actions.append(("open", cli))
        self.rows["created"] = Row("created", self.scope.name)

        if self.fault == "lost-open":
            raise TimeoutError

        if self.fault == "old":
            return "0"

        if self.fault == "duplicate-name":
            self.rows["competing"] = Row("competing", self.scope.name)

        if self.fault == "wrong-name":
            self.rows["created"]["name"] = "other"

        if self.fault == "stale":
            del self.rows["created"]

        if self.fault == "read-only":
            self.rows["created"]["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"

        return "created"

    def Pay(self, amount: Decimal, expected: Decimal, cli: bool) -> None:
        """Model a completed payment even when its reply is lost."""

        assert self.scope.target == "created"
        self.actions.append(("pay", cli, amount))
        self.balance += amount
        assert self.balance == expected

        if self.fault == "lost-pay":
            raise TimeoutError

        if self.fault == "concurrent":
            self.rows["0"]["name"] = "concurrent"

    def Inspect(self, expected: Decimal) -> None:
        """Detect activity outside the two controlled deposits."""

        assert expected == self.balance

        if self.fault == "activity" and expected:
            raise RuntimeError("Unexpected activity")

    def Reports(self) -> None:
        """Interrupt after funding to exercise unconditional cleanup of a verified account."""

        assert self.balance == Decimal("102500.50")

        if self.fault == "report":
            raise KeyboardInterrupt

        if self.fault == "replaced":
            self.rows["created"]["name"] = "reassigned"

    def Close(self, cli: bool) -> None:
        """Record even a close whose acknowledgement cannot be verified."""

        assert self.scope.target == "created"
        self.actions.append(("close", cli))

        if self.fault == "still-open":
            return

        if self.fault == "archived":
            self.rows["created"]["status"] = "ACCOUNT_STATUS_CLOSED"

        else:
            del self.rows["created"]

        if self.fault == "lost-close":
            raise TimeoutError


@pytest.mark.parametrize("count", [0, 1, 4])
@pytest.mark.parametrize("reverse", [False, True])
def test_PreserveInventory(count: int, reverse: bool) -> None:
    """Verify exact funding and cleanup order in both directions, including shared sandboxes."""

    scenario = Scenario(count)
    Exercise(scenario, reverse=reverse)
    assert scenario.actions == [
        ("open", reverse), ("pay", reverse, Decimal("100000.00")),
        ("pay", not reverse, Decimal("2500.50")), ("close", not reverse),
    ], "The two deposits must preserve their individual amounts and invocation channels"
    assert scenario.balance == Decimal("102500.50"), "The two deposits did not reconcile to the required total"
    assert scenario.rows == scenario.original, "Cleanup changed unrelated accounts"
    assert not scenario.scope.pending


@pytest.mark.parametrize("fault", ["lost-open", "old", "duplicate-name", "wrong-name", "stale", "read-only"])
def test_NoCleanupWithoutProof(fault: str) -> None:
    """A name, pre-existing receipt, stale selection or ambiguous opening cannot authorize a write."""

    scenario = Scenario(3, fault)

    with pytest.raises((RuntimeError, TimeoutError)):
        Exercise(scenario)

    assert scenario.actions == [("open", False)]
    assert scenario.scope.pending and scenario.reads >= 2


@pytest.mark.parametrize(("fault", "count"), [
    ("lost-pay", 1), ("concurrent", 1), ("activity", 1), ("replaced", 2),
    ("lost-close", 2), ("still-open", 2),
])
def test_StopOnUncertainty(fault: str, count: int) -> None:
    """Reconcile read-only after interference or a missing reply, never retry a write."""

    scenario = Scenario(2, fault)

    with pytest.raises((RuntimeError, TimeoutError)):
        Exercise(scenario)

    actions = [item[0] for item in scenario.actions]
    assert actions.count("pay") == count
    assert actions.count("close") == int(fault in ("lost-close", "still-open"))
    assert scenario.scope.pending and scenario.reads >= 4


def test_CleanupAfterInterruption() -> None:
    """An interrupted report still closes exactly one freshly reverified idle account."""

    scenario = Scenario(3, "report")

    with pytest.raises(KeyboardInterrupt):
        Exercise(scenario)

    assert scenario.actions[-1] == ("close", True)
    assert scenario.rows == scenario.original and not scenario.scope.pending


def test_FunctionalIdleFailureAllowsOnlyFreshlyVerifiedCleanup(monkeypatch) -> None:
    """Keep the verified ID and recheck idleness without attempting either deposit."""

    scenario = Scenario(2)
    inspect = MagicMock(side_effect=[RuntimeError("First idle check failed"), None])
    monkeypatch.setattr(scenario, "Inspect", inspect)

    with pytest.raises(RuntimeError, match="First idle check failed"):
        Exercise(scenario)

    assert inspect.call_count == 2 and scenario.scope.first_idle_failed
    assert scenario.actions == [("open", False), ("close", True)]
    assert scenario.rows == scenario.original and not scenario.scope.pending


def test_ObservedInitialActivityLeavesOwnedAccountForReconciliation(monkeypatch) -> None:
    """A known activity conflict prevents cleanup even when identity is certain."""

    scenario = Scenario(1)

    def Conflicted(expected):
        """Mark a safety contradiction separately from the functional verdict."""

        assert expected == 0
        scenario.scope.activity_conflict = True
        raise RuntimeError("Unexpected activity")

    monkeypatch.setattr(scenario, "Inspect", Conflicted)

    with pytest.raises(RuntimeError, match="Unexpected activity"):
        Exercise(scenario)

    assert scenario.actions == [("open", False)]
    assert scenario.scope.pending and scenario.rows["created"]["id"] == "created"


@pytest.mark.parametrize("fault", [None, "legacy-missing", "native-missing", "foreign", "no-zero", "partial", "holding", "orders"])
def test_EmptyCashNeedsBothCompletePositionsAndScopedZeroNav(fault) -> None:
    """Match the connected empty-cash shape while guarding against incomplete or active variants."""

    from tksbrokerapi.cost_evidence import EvidenceStatus

    scope = Scope(initial={}, target="new", name="run")
    scope.Bind({"new": Row("new", scope.name)})
    client = Installed.__new__(Installed)
    client.scope = scope
    client.broker = MagicMock()
    legacy = client.broker.TinkoffBrokerServer.return_value
    positions = {"accountId": scope.target, "limitsLoadingInProgress": False, "money": [],
                 "blocked": [], "securities": [], "futures": [], "options": []}
    legacy.RequestPositions.return_value = dict(positions)
    portfolio = {"accountId": scope.target, "totalAmountPortfolio": Rub(Decimal(0)), "positions": []}
    legacy.RequestPortfolio.return_value = portfolio
    legacy.RequestPendingOrders.return_value = []
    legacy.RequestStopOrders.return_value = []
    account = SimpleNamespace(provider="t-invest", environment=SimpleNamespace(value="sandbox"), account_id=scope.target)
    result = SimpleNamespace(
        scope=SimpleNamespace(account=account, source=NATIVE_POSITIONS), status=EvidenceStatus.OBSERVED,
        value=SimpleNamespace(money=(), blocked_money=(), securities=(), futures=(), options=()),
    )

    def ReadPositions():
        """Retain the native wire response corresponding to the typed observation."""

        scope.native_positions = positions
        return result

    client.broker.TInvest.return_value.__enter__.return_value.ReadPositions.side_effect = ReadPositions

    if fault == "legacy-missing":
        legacy.RequestPositions.return_value.pop("money")
    elif fault == "native-missing":
        positions.pop("money")
    elif fault == "foreign":
        portfolio["accountId"] = "foreign"
    elif fault == "no-zero":
        portfolio.pop("totalAmountPortfolio")
    elif fault == "partial":
        portfolio["partial"] = True
    elif fault == "holding":
        portfolio["virtualPositions"] = [{"instrumentUid": "evidence-of-activity"}]
    elif fault == "orders":
        legacy.RequestStopOrders.return_value = [{"stopOrderId": "unexpected"}]

    if fault is None:
        assert client.Inspect(Decimal(0)) is True
        legacy.RequestPortfolio.assert_called_once_with()
        assert scope.expected_nav == TOTAL

    else:
        with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
            client.Inspect(Decimal(0))


@pytest.mark.parametrize(("delta", "allow_empty", "accepted"), [(None, True, True), (None, False, False), (False, True, False)])
def test_FirstPayUsesTheCrossCheckedZeroOnly(delta, allow_empty, accepted):
    """Keep the product's unknown delta distinct from a contradictory receipt."""

    scope = Scope(allow_empty_pay=allow_empty, target="new")
    client = Installed.__new__(Installed)
    client.scope = scope
    client.broker = MagicMock()

    def PayIn(**_arguments):
        """Simulate a single exact receipt after the transport consumed its permit."""

        scope.permit = None
        return SimpleNamespace(delta_matches=delta, balance=SimpleNamespace(currency="RUB", amount=FIRST))

    client.broker.TInvest.return_value.__enter__.return_value.SandboxPayIn.side_effect = PayIn

    if accepted:
        client.Pay(FIRST, FIRST, False)

    else:
        with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
            client.Pay(FIRST, FIRST, False)


def test_FirstPayCannotUseAnEarlierOrIncompleteNativeObservation():
    """The last transport guard rejects missing native evidence before the only pay-in."""

    scope = Scope(initial={}, target="new", name="run", allow_empty_pay=True, fixture={})
    current = {"new": Row("new", scope.name)}
    scope.Bind(current)
    body = {"accountId": scope.target, "amount": Rub(FIRST)}

    for incomplete in (None, {"accountId": scope.target, "limitsLoadingInProgress": False}):
        scope.native_positions = incomplete
        scope.latest = deepcopy(current)
        scope.permit = (PAY, body)

        with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
            scope.Authorize(PAY, body)

    assert scope.cash == 0 and scope.permit is None


def test_PrivateReceiptSurvivesInterruptedVerification(tmp_path, monkeypatch, capsys):
    """Persist only the validated ID, name and UTC time before any directory verification."""

    tmp_path.chmod(0o700)
    receipt = tmp_path / "receipt.json"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv(RECEIPT_PATH, str(receipt))
    scope = Scope(connected=True, initial={}, fixture={})
    flushed = MagicMock(wraps=os.fsync)
    monkeypatch.setattr(os, "fsync", flushed)
    scope.permit = (OPEN, {"name": scope.name})
    headers = {"Authorization": f"Bearer {SYNTHETIC}"}

    with pytest.raises(KeyboardInterrupt), ReceiptFile(scope), scope.Transport(), requests.Session() as session:
        session.trust_env = False
        session.post(PREFIX + LIST, json=ALL, headers=headers)
        session.post(PREFIX + OPEN, json={"name": scope.name}, headers=headers)
        raise KeyboardInterrupt

    saved = json.loads(receipt.read_text(encoding="utf-8"))
    assert saved.keys() == {"account_id", "name", "acknowledged_at"}
    assert saved["account_id"] == "fresh-480" and saved["name"] == scope.name
    assert datetime.fromisoformat(saved["acknowledged_at"]).utcoffset().total_seconds() == 0
    assert scope.receipt_id == "fresh-480" and scope.target == "" and scope.owned is None
    assert os.name == "nt" or receipt.stat().st_mode & 0o777 == 0o600
    flushed.assert_called_once()
    assert capsys.readouterr() == ("", "")

    with pytest.raises(FileExistsError), ReceiptFile(Scope(connected=True)):
        pytest.fail("Existing private receipt was reopened")


def test_ReceiptNeverRecordsAnExistingAccount(tmp_path, monkeypatch):
    """A returned ID already in the initial inventory is not evidence of creation."""

    tmp_path.chmod(0o700)
    receipt = tmp_path / "receipt.json"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv(RECEIPT_PATH, str(receipt))
    scope = Scope(connected=True, initial={"old": Row("old", "unrelated")})

    with ReceiptFile(scope), pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
        scope.RecordOpen({"accountId": "old"})

    assert receipt.read_bytes() == b"" and scope.receipt_id is None


def test_ProtectedCIForbidsReceiptFile(tmp_path, monkeypatch):
    """Continue the approved workflow using memory only and reject incidental file configuration."""

    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "Fuzzy-Technologies/TKSBrokerAPI/.github/workflows/python-package-ci-cd.yml@refs/heads/develop")
    monkeypatch.delenv(RECEIPT_PATH, raising=False)
    scope = Scope(connected=True, initial={})

    with ReceiptFile(scope):
        scope.RecordOpen({"accountId": "temporary"})

    assert scope.receipt_id == "temporary" and scope.receipt_fd is None
    monkeypatch.setenv(RECEIPT_PATH, str(tmp_path / "forbidden"))

    with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"), ReceiptFile(scope):
        pytest.fail("CI attempted to create a receipt file")

    assert list(tmp_path.iterdir()) == []


def test_ExplicitClosedRow() -> None:
    """Accept an archived record only with explicit matching identity and CLOSED status."""

    scenario = Scenario(1, "archived")
    Exercise(scenario)
    assert not scenario.scope.pending and scenario.rows["created"]["status"] == "ACCOUNT_STATUS_CLOSED"


@pytest.mark.parametrize("stamp", ["1970-01-01T00:00:00.000000000+00:00", "1970-01-01T00:00:00.000Z"])
def test_AlternateEpochStillProvesAnOpenAccount(stamp: str) -> None:
    """Use the provider's unset close time with either valid UTC encoding."""

    scope = Scope(initial={}, target="new", name="run")
    current = {"new": {**Row("new", scope.name), "closedDate": stamp}}
    scope.Bind(current)
    scope.Verify(current)
    assert scope.owned == current["new"]


@pytest.mark.parametrize("stamp", ["1970-01-01T00:00:00.000000001Z", "1970-01-01T00:00:00+01:00", "invalid"])
def test_RejectInconsistentOpenAccountCloseDate(stamp: str) -> None:
    """A different instant or malformed date cannot verify the close target."""

    scope = Scope(initial={}, target="new", name="run")
    current = {"new": {**Row("new", scope.name), "closedDate": stamp}}

    with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
        scope.Bind(current)


@pytest.mark.parametrize(("route", "field"), [
    ("OrdersService/GetOrders", "orders"), ("StopOrdersService/GetStopOrders", "stopOrders"),
])
def test_ProbeAcceptsOnlyCompleteEmptyOrderShapes(route: str, field: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept omitted repeated fields only as an empty provider message for this target."""

    scope = Scope(target="new", fixture={})
    post = {"accountId": scope.target}
    headers = {"Authorization": f"Bearer {SYNTHETIC}"}

    with scope.Transport(), requests.Session() as session:
        session.trust_env = False

        for empty in ({}, {field: []}, {field: [], "accountId": scope.target}):
            monkeypatch.setattr(scope, "Simulate", MagicMock(return_value=empty))
            assert session.post(PREFIX + route, json=post, headers=headers).json() == empty

        for bad in (
            [], {"accountId": scope.target}, {field: None}, {field: [{}]}, {field: [], "accountId": "other"},
            {field: [], "hasNext": True}, {field: [], "error": "failed"},
        ):
            monkeypatch.setattr(scope, "Simulate", MagicMock(return_value=bad))
            with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
                session.post(PREFIX + route, json=post, headers=headers)


@pytest.mark.parametrize("payload", [
    {}, {"accounts": [], "hasNext": True}, {"accounts": [{"id": " "}]},
    {"accounts": [Row("same", "one"), Row("same", "two")]},
])
def test_RejectAmbiguousDirectory(payload: dict) -> None:
    """Reject partial, missing, blank or duplicate identity evidence before creation."""

    with pytest.raises(RuntimeError):
        Index(payload)


def test_OfflineCatalogueRefresh() -> None:
    """A new UTC day can trigger catalogue reads without authorizing any account operation."""

    scope = Scope(fixture={})
    for kind in ("Shares", "Bonds", "Currencies", "Etfs", "Futures"):
        route = f"InstrumentsService/{kind}"
        scope.Authorize(route, {})
        assert scope.Simulate(route, {}) == {"instruments": [{"ticker": "DEMO"}] if kind == "Shares" else []}
        with pytest.raises(RuntimeError):
            scope.Authorize(route, {"accountId": "unexpected"})

    assert scope.fixture == {} and scope.permit is None


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_OfflineDiagnosticLines(ending, monkeypatch, capsys) -> None:
    """Keep only the runner line numbers from a failing child on Windows and POSIX."""

    failure = subprocess.CompletedProcess([], 1, b"", b"private fixture" + ending + b"PROBE 31,12" + ending)
    monkeypatch.setattr(subprocess, "run", MagicMock(return_value=failure))
    with pytest.raises(RuntimeError, match="Offline case failed"):
        Offline()

    assert capsys.readouterr().err == "Offline case --forward failed at runner lines 31,12\n"


def test_LastBoundaryBlocksReplay() -> None:
    """The actual HTTP guard requires fresh evidence, the exact receipt ID and one permit."""

    scope = Scope(initial={}, fixture={"new": Row("new", "run")}, target="new", name="run")
    scope.Bind(scope.fixture)
    body = {"accountId": "new"}
    scope.permit = (CLOSE, body)
    headers = {"Authorization": f"Bearer {SYNTHETIC}"}

    with scope.Transport(), requests.Session() as session:
        session.trust_env = False

        with pytest.raises(RuntimeError):
            session.post(PREFIX + CLOSE, json=body, headers=headers)

        scope.latest = deepcopy(scope.fixture)

        with pytest.raises(RuntimeError):
            session.post(PREFIX + CLOSE, json={"accountId": "other"}, headers=headers)

        with pytest.raises(RuntimeError):
            session.post(PREFIX + CLOSE, json=body, headers={"Authorization": "Bearer offline-live-480"})

        with pytest.raises(RuntimeError):
            session.post("https://example.invalid/" + CLOSE, json=body, headers=headers)

        assert session.post(PREFIX + CLOSE, json=body, headers=headers).json() == {}

        with pytest.raises(RuntimeError):
            session.post(PREFIX + CLOSE, json=body, headers=headers)

    assert scope.fixture == {}


def test_FailedInventoryReadRevokesTheLastWriteProof(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timeout on a fresh inventory read invalidates an earlier successful snapshot."""

    scope = Scope(initial={}, fixture={"new": Row("new", "run")}, target="new", name="run")
    scope.Bind(scope.fixture)
    body = {"accountId": scope.target}
    scope.permit = (CLOSE, body)
    headers = {"Authorization": f"Bearer {SYNTHETIC}"}
    simulate = scope.Simulate

    def InterruptedInventory(route: str, payload: dict) -> dict:
        """Time out only the next inventory read and leave the write observable."""

        if route == LIST:
            raise requests.Timeout

        return simulate(route, payload)

    with scope.Transport(), requests.Session() as session:
        session.trust_env = False
        assert session.post(PREFIX + LIST, json=ALL, headers=headers).status_code == 200
        monkeypatch.setattr(scope, "Simulate", InterruptedInventory)

        with pytest.raises(requests.Timeout):
            session.post(PREFIX + LIST, json=ALL, headers=headers)

        with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
            session.post(PREFIX + CLOSE, json=body, headers=headers)

    assert scope.fixture == {"new": Row("new", "run")}


@pytest.mark.parametrize(("account", "amount"), [
    ("old-target", "102500.50"),
    ("target", "1102500.50"),
    ("target", "-102500.50"),
    ("target", "0.00"),
])
def test_OverviewChecksNamedFields(account: str, amount: str) -> None:
    """An unrelated RUB row or matching account suffix cannot certify the installed overview."""

    client = MagicMock()
    client.scope.target = "target"
    client.broker.TInvest.return_value.__enter__.return_value.ReadPortfolio.return_value.account = SimpleNamespace(
        account_id="target", environment=SimpleNamespace(value="sandbox"),
    )
    client.CLI.return_value = (
        f"* **Account ID:** [{account}]\n* **Portfolio cost:** {amount} RUB\n"
        "* **Current total portfolio cost:** 102500.50 RUB"
    )

    with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
        Installed.Reports(client)

    client.CLI.assert_called_once_with("--account-id", "target", "--overview")


@pytest.mark.parametrize("route", ["OperationsService/GetPortfolio", "SandboxService/GetSandboxPortfolio"])
def test_NanounitPortfolioMismatch(route: str) -> None:
    """A rounded CLI amount cannot hide a contradictory broker total on either portfolio route."""

    scope = Scope(target="new", fixture={}, cash=TOTAL + Decimal("0.000000001"))
    headers = {"Authorization": f"Bearer {SYNTHETIC}"}

    with scope.Transport(), requests.Session() as session:
        session.trust_env = False

        with pytest.raises(RuntimeError, match="Sandbox evidence incomplete"):
            session.post(PREFIX + route, json={"accountId": scope.target}, headers=headers)

    assert scope.calls == 1, "A contradictory portfolio must not be retried"


def test_ContractInventoryAndCap() -> None:
    """Keep 21 owned operations, including the four lifecycle calls and an exact per-call cap."""

    methods = {method.name: method.owner for method in SANDBOX_METHODS}
    assert len(SANDBOX_METHODS) == len(methods) == 21
    lifecycle = {name: owner for name, owner in methods.items() if owner not in (477, 478)}
    assert lifecycle == {
        "GetSandboxAccounts": 474, OPEN.split("/")[1]: 474, PAY.split("/")[1]: 475, CLOSE.split("/")[1]: 476,
    }
    limit = {"accountId": "fixture", "amount": Rub(Decimal("30000000"))}
    ValidateSandboxLifecycleMessage("SandboxPayIn", limit, account_id="fixture")
    limit["amount"]["nano"] = 1

    with pytest.raises(ValueError):
        ValidateSandboxLifecycleMessage("SandboxPayIn", limit, account_id="fixture")


def test_ManualRunRequiresBothGuards(monkeypatch: pytest.MonkeyPatch) -> None:
    """No invocation with a lone flag or leaked live configuration can reach the client."""

    monkeypatch.delenv("SANDBOX_LIFECYCLE", raising=False)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", SYNTHETIC)
    scope = Scope()

    with pytest.raises(RuntimeError):
        Main("--authorized-sandbox", scope)

    monkeypatch.setenv("SANDBOX_LIFECYCLE", "true")
    monkeypatch.setenv("TKS_API_TOKEN", "offline-live-480")

    with pytest.raises(RuntimeError):
        Main("--authorized-sandbox", scope)

    assert not scope.connected and scope.calls == 0


def test_InstalledLifecycle() -> None:
    """Run the full offline subprocess check only where the package and lifecycle have landed."""

    if (SCRIPT.parent.parent / "tksbrokerapi").is_dir():
        pytest.skip("The installed matrix stages tests without package sources.")

    before = dict(os.environ)
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), "--offline"], capture_output=True, timeout=900, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == b"PASS_OFFLINE_LIFECYCLE"
    assert not result.stderr and dict(os.environ) == before
