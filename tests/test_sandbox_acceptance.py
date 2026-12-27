"""Rehearse the manual sandbox runner without credentials or network access."""

import json
import os
import sys
from collections.abc import MutableMapping
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from order_contract_fixtures import OrderExample
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

HERE = Path(__file__).parent

if not (HERE / "sandbox_trade_smoke.py").exists() and (HERE / "test_installed_origin.py").is_file():
    pytest.skip("Installed distributions omit the manual sandbox scripts", allow_module_level=True)

import sandbox_matrix as matrix
import sandbox_trade_smoke as smoke
from tksbrokerapi import TKSBrokerAPI as broker


@pytest.mark.parametrize("flag", [None, "false", "1", "TRUE"])
def test_RequireExplicitTradeFlag(monkeypatch, flag):
    """Do not even construct a client without an exact manual opt-in."""

    if flag is None:
        monkeypatch.delenv("SANDBOX_TRADE", raising=False)

    else:
        monkeypatch.setenv("SANDBOX_TRADE", flag)

    factory = Mock(side_effect=AssertionError("unexpected client construction"))
    monkeypatch.setattr(smoke, "TinkoffBrokerServer", factory)

    with pytest.raises(RuntimeError, match="SANDBOX_TRADE"):
        smoke.main()

    factory.assert_not_called()


@pytest.mark.parametrize("original", [None, "", "ambient"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_AccountScopeIsolation(monkeypatch, original, interrupted):
    """Both account overrides must leave credentials and unrelated host updates alone, even on interruption."""

    values = {"SANDBOX_TRADE": "true", "TKS_API_TOKEN": "synthetic-live", "TKS_SANDBOX_TOKEN": "synthetic-sandbox"}
    accesses = []

    if original is not None:
        values["TKS_ACCOUNT_ID"] = original

    class Environment(MutableMapping):
        """Observe the runner's operations independently from the host's backing store."""

        def __getitem__(self, key):
            """Record names only, including reads made by a full environment snapshot."""

            accesses.append(("read", key))

            return values[key]

        def __setitem__(self, key, value):
            """Detect writes even when they put an unchanged value back."""

            accesses.append(("write", key))
            values[key] = value

        def __delitem__(self, key):
            """Detect temporary removal of unrelated settings."""

            accesses.append(("delete", key))
            del values[key]

        def __iter__(self):
            """Expose the same keys as the synthetic host."""

            return iter(values)

        def __len__(self):
            """Report the current size of the synthetic environment."""

            return len(values)

    def Rehearse(client):
        """Simulate host changes during the inner scope without running the acceptance matrix."""

        assert not values.get("TKS_ACCOUNT_ID"), "Startup inherited the caller's account"

        try:
            with smoke.TradeScope("temporary", set()):
                assert values.get("TKS_ACCOUNT_ID") == "temporary", "Trade scope lost its own account"
                values["TKS_SANDBOX_TOKEN"] = "rotated"
                values["OTHER_SETTING"] = "concurrent"

                if interrupted:
                    raise KeyboardInterrupt

        finally:
            assert not values.get("TKS_ACCOUNT_ID"), "Trade scope failed to restore the outer selection"

        return "PASS_SANDBOX"

    monkeypatch.setattr(smoke, "os", SimpleNamespace(environ=Environment(), devnull=os.devnull))
    monkeypatch.setattr(smoke, "import_module", Mock())
    monkeypatch.setattr(smoke, "TinkoffBrokerServer", Mock())
    monkeypatch.setattr(smoke, "RunAcceptance", Rehearse)

    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            smoke.main()

    else:
        assert smoke.main() == "PASS_SANDBOX", "The simulated acceptance status was lost"

    unexpected = [(op, key) for op, key in accesses if key not in {"SANDBOX_TRADE", "TKS_ACCOUNT_ID"}]
    assert not unexpected, f"Account overrides accessed unrelated variables: {unexpected}"
    assert values.get("TKS_ACCOUNT_ID") == original, "The caller's account was not restored"
    assert ("TKS_ACCOUNT_ID" in values) == (original is not None), "A missing account became an explicit setting"
    assert values.get("TKS_SANDBOX_TOKEN") == "rotated", "The runner undid a host credential rotation"
    assert values.get("OTHER_SETTING") == "concurrent", "The runner undid an unrelated host update"


def test_UncertainStopEndsSmokeBeforeNextBuy():
    """Never progress from an unverified stop to a limit buy."""

    client = Mock(server="https://sandbox-invest-public-api.tbank.ru/rest", accountId="temporary")
    client.SearchByFIGI.return_value = {"figi": "SBER", "step": 1, "currentPrice": {"lastPrice": 500}}
    client.SendAPIRequest.return_value = {"limitOrderAvailableFlag": True}
    client.BuyStop.side_effect = RuntimeError("unconfirmed stop")
    client.BuyLimit.side_effect = AssertionError("submitted another order")

    with pytest.raises(RuntimeError, match="unconfirmed stop"):
        smoke.exercise_order(client)

    client.BuyLimit.assert_not_called()


@pytest.mark.parametrize("change, envelope", [
    ({"accountId": "another"}, {}), ({"figi": "another"}, {}),
    ({"direction": "STOP_ORDER_DIRECTION_SELL"}, {}), ({"lotsRequested": "2"}, {}),
    ({"instrumentUid": "another"}, {}), ({"orderType": "STOP_ORDER_TYPE_STOP_LOSS"}, {}),
    ({"code": 7}, {}), ({}, {"hasNext": True}),
])
def test_UnverifiedStopReadbackPreventsNextOrder(change, envelope):
    """A returned stop ID requires readback consistent with the submitted instrument and terms."""

    client = Mock(server=smoke.SANDBOX, accountId="temporary", _order_submission_failed=False)
    instrument = {"figi": "SBER", "uid": "security", "step": 1, "currentPrice": {"lastPrice": 500}}
    active = {
        "stopOrderId": "expected", "figi": "SBER", "instrumentUid": "security", "direction": "STOP_ORDER_DIRECTION_BUY",
        "lotsRequested": "1", "orderType": "STOP_ORDER_TYPE_STOP_LIMIT", **change,
    }
    client.SearchByFIGI.return_value = instrument
    client.BuyStop.return_value = {"stopOrderId": "expected"}
    client.RequestStopOrders.return_value = [active]
    client.BuyLimit.side_effect = AssertionError("submitted after an unverified stop")
    client.SendAPIRequest.side_effect = [
        {"limitOrderAvailableFlag": True}, {"stopOrders": [active], **envelope}, {"stopOrders": []},
    ]

    with pytest.raises(RuntimeError, match="sandbox"):
        smoke.exercise_order(client)

    client.CloseOrders.assert_not_called()
    client.BuyLimit.assert_not_called()


@pytest.mark.parametrize("fields", [{}, {"instrumentUid": "security", "orderType": "STOP_ORDER_TYPE_STOP_LIMIT"}])
def test_VerifiedStopMayAdvanceAfterCancellation(fields):
    """The expected one-lot buy stop advances the smoke test only after valid absence readback."""

    client = Mock(server=smoke.SANDBOX, accountId="temporary", _order_submission_failed=False)
    client.SearchByFIGI.return_value = {"figi": "SBER", "uid": "security", "step": 1, "currentPrice": {"lastPrice": 500}}
    client.BuyStop.return_value = {"stopOrderId": "expected"}
    client.BuyLimit.side_effect = RuntimeError("reached the next scenario")
    active = {"stopOrderId": "expected", "figi": "SBER", "direction": "STOP_ORDER_DIRECTION_BUY", "lotsRequested": "1", **fields}
    client.SendAPIRequest.side_effect = [{"limitOrderAvailableFlag": True}, {"stopOrders": [active]}, {"stopOrders": []}]

    with pytest.raises(RuntimeError, match="reached the next scenario"):
        smoke.exercise_order(client)

    client.CloseOrders.assert_called_once_with(["expected"], allOrdersIDs=[], allStopOrdersIDs=["expected"])
    client.BuyLimit.assert_called_once()


@pytest.mark.parametrize("stop", [False, True])
def test_CancellationCannotConfirmAnotherIdentifier(monkeypatch, stop):
    """A contradictory cancel acknowledgement must stop trading without repeating the cancel."""

    field, service, suffix = ("stopOrderId", "StopOrdersService", "StopOrder") if stop else (
        "orderId", "OrdersService", "Order",
    )
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"time": "2026-01-02T03:04:05Z", field: "another"}).encode()
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", send)
    attempts = set()

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", attempts):
        for order_id in ("expected", "next"):
            with pytest.raises(RuntimeError):
                requests.post(smoke.PREFIX + f"{service}/Cancel{suffix}", json={"accountId": "temporary", field: order_id})

    send.assert_called_once()
    assert attempts == {(field, "expected")}, "A later cancellation got past the failed write"


def test_MatrixStopsOnFirstFailure(monkeypatch, tmp_path, capsys):
    """Abort the whole matrix before a second CLI call, without printing broker data."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SANDBOX_TRADE", "true")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "temporary")
    client = Mock(server="https://sandbox-invest-public-api.tbank.ru/rest", accountId="temporary")
    command = Mock(side_effect=AssertionError("private reply"))
    monkeypatch.setattr(matrix.api, "Main", command)

    with pytest.raises(RuntimeError, match="catalog"):
        matrix.RunMatrix(client, Mock())

    command.assert_called_once()
    assert "private reply" not in capsys.readouterr().out


def test_MissingYamlBeforeFirstRequest(monkeypatch):
    """A missing example dependency must not leave a temporary account behind."""

    monkeypatch.setenv("SANDBOX_TRADE", "true")
    monkeypatch.setitem(sys.modules, "yaml", None)
    factory = Mock()
    monkeypatch.setattr(smoke, "TinkoffBrokerServer", factory)

    with pytest.raises(ModuleNotFoundError):
        smoke.main()

    factory.assert_not_called()


@pytest.fixture
def sandbox(monkeypatch):
    """Record each lifecycle call and supply the two consecutive open-account inventories."""

    monkeypatch.setenv("SANDBOX_TRADE", "true")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "ambient")
    monkeypatch.setattr(smoke.time, "sleep", Mock())
    monkeypatch.setattr(smoke, "uuid4", Mock(return_value=Mock(hex="123456789012")))
    monkeypatch.setattr(smoke, "exercise_order", Mock())
    monkeypatch.setattr(smoke.runpy, "run_path", Mock(return_value={"RunMatrix": Mock(return_value=True)}))
    client = Mock(server=smoke.SANDBOX)
    client.history = []
    client.iList = {"Shares": {
        "SBER": {"figi": smoke.SMOKE_FIGI, "uid": "uid-primary"},
        "ANOTHER": {"figi": "OTHER-FIGI", "uid": "uid-other"},
    }}
    client.existing_replies = {
        "GetPortfolio": {"positions": []}, "GetPositions": {"securities": []},
        "GetOrders": {"orders": []}, "GetStopOrders": {"stopOrders": []},
    }
    previous = {"id": "previous", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": smoke.FULL_ACCESS}
    new = {
        "id": "temporary", "status": "ACCOUNT_STATUS_OPEN",
        "name": "TKSBrokerAPI test 123456789012", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
    }
    cash = {"currency": "rub", "units": "100000", "nano": 0}
    verified = {"accounts": [previous, new]}
    client.replies = {
        "GetAccounts": [
            {"accounts": [previous]}, verified, deepcopy(verified), deepcopy(verified), deepcopy(verified), {"accounts": [previous]},
        ],
        "OpenSandboxAccount": [{"accountId": "temporary"}],
        "SandboxPayIn": [{"balance": cash}],
        "GetPortfolio": [{"accountId": "temporary", "totalAmountPortfolio": deepcopy(cash)} for _ in range(2)],
        "GetPositions": [{"securities": [], "blocked": []} for _ in range(2)],
        "GetOrders": [{"orders": []} for _ in range(3)],
        "GetStopOrders": [{"stopOrders": []} for _ in range(3)],
        "CancelOrder": [{"time": "2026-01-02T03:04:05Z"}],
        "CancelStopOrder": [{"time": "2026-01-02T03:04:05Z"}],
        "CloseSandboxAccount": [{}],
    }

    def Send(url, *, reqType, _internalBody, strict):
        """Refuse unexpected writes, retries, identities and non-strict transport use."""

        assert url.startswith(smoke.PREFIX) and reqType == "POST" and strict
        method = url.rsplit("/", 1)[-1]
        client.history.append((method, _internalBody))

        if method == "GetAccounts":
            assert _internalBody == {"status": "ACCOUNT_STATUS_ALL"}

        elif _internalBody.get("accountId") == "previous":
            assert _internalBody == {"accountId": "previous", **(
                {"status": "STOP_ORDER_STATUS_ACTIVE"} if method == "GetStopOrders" else {}
            )}

            return client.existing_replies[method]

        elif method != "OpenSandboxAccount":
            assert _internalBody["accountId"] == "temporary"

        reply = client.replies[method].pop(0)

        if isinstance(reply, Exception):
            raise reply

        return reply

    client.SendAPIRequest.side_effect = Send

    return client


@pytest.fixture
def owned_orders(monkeypatch):
    """Provide already verified write identities to isolate cleanup behavior."""

    evidence = smoke.TradeEvidence()
    monkeypatch.setattr(smoke, "TradeEvidence", Mock(return_value=evidence))

    return evidence.owned


def test_DisposableAccountRoundTrip(sandbox, monkeypatch, tmp_path, capsys):
    """Verify closure despite delayed account snapshots and remove reports after the job."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(smoke, "import_module", Mock())
    monkeypatch.setattr(smoke, "TinkoffBrokerServer", Mock(return_value=sandbox))
    accounts = sandbox.replies["GetAccounts"]
    accounts[1]["accounts"][1].update(
        accountId="temporary", brokerAccountId="temporary", closedDate="1970-01-01T00:00:00.000000000+00:00",
    )
    sandbox.replies["SandboxPayIn"][0]["balance"].update(brokerAccountId="temporary")
    sandbox.replies["GetOrders"][0].update(nextCursor="")
    accounts.insert(1, accounts[0])
    accounts.insert(-1, accounts[2])
    closed = dict(accounts[2]["accounts"][1], status=smoke.CLOSED)
    accounts[-1] = {"accounts": [*accounts[-1]["accounts"], closed]}
    folders = []

    def Report(client, rpc, *, expected_rejection, allowed_instruments):
        """Exercise private outputs and check the account and working directory boundary."""

        assert client.accountId == os.environ["TKS_ACCOUNT_ID"] == "temporary"
        assert allowed_instruments == {(smoke.SMOKE_FIGI, "uid-primary"), ("OTHER-FIGI", "uid-other")}
        folders.append(Path.cwd())
        Path("report.md").write_text("private", encoding="utf-8")
        print("private")

        return True

    smoke.runpy.run_path.return_value["RunMatrix"].side_effect = Report
    assert smoke.main() == "PASS_SANDBOX"
    assert len(folders) == 1 and not folders[0].exists()
    assert os.environ["TKS_ACCOUNT_ID"] == "ambient" and Path.cwd() == tmp_path
    assert "private" not in capsys.readouterr().out
    assert [name for name, _ in sandbox.history][:6] == [
        "GetAccounts", "GetPortfolio", "GetPositions", "GetOrders", "GetStopOrders", "OpenSandboxAccount",
    ]
    assert [name for name, _ in sandbox.history][-3:] == ["CloseSandboxAccount", "GetAccounts", "GetAccounts"]
    smoke.exercise_order.assert_called_once_with(sandbox, frozenset({(smoke.SMOKE_FIGI, "uid-primary"), ("OTHER-FIGI", "uid-other")}))


@pytest.mark.parametrize(("method", "key", "row"), [
    ("GetPortfolio", "positions", {"figi": smoke.SMOKE_FIGI}),
    ("GetPositions", "securities", {"instrumentUid": "uid-primary"}),
    ("GetOrders", "orders", {"orderId": "held-order", "figi": smoke.SMOKE_FIGI}),
    ("GetStopOrders", "stopOrders", {"stopOrderId": "held-stop", "instrumentUid": "uid-primary"}),
])
def test_ExistingInstrumentPreventsEveryMutation(sandbox, method, key, row, capsys):
    """Block the required instrument using either stable identity before account creation."""

    sandbox.existing_replies[method][key] = [row]

    with pytest.raises(RuntimeError, match="test instrument overlaps an existing account"):
        smoke.RunAcceptance(sandbox)

    assert {name for name, _ in sandbox.history} == {"GetAccounts", *sandbox.existing_replies}
    smoke.exercise_order.assert_not_called()
    assert capsys.readouterr() == ("", ""), "Preflight printed private account or instrument data"


@pytest.mark.parametrize(("method", "reply"), [
    ("GetPortfolio", {}), ("GetPortfolio", {"positions": [{"ticker": "SBER"}]}),
    ("GetPortfolio", {"positions": [], "isConsistent": False}),
    ("GetPortfolio", {"positions": [{"figi": "OTHER-FIGI", "partial": True}]}),
    ("GetPortfolio", {"positions": [{"figi": "OTHER-FIGI", "instrumentUid": "foreign"}]}),
    ("GetPositions", {"securities": [], "limitsLoadingInProgress": True}),
    ("GetPositions", {"securities": [], "options": [{"figi": "figi", "brokerAccountId": "foreign"}]}),
    ("GetOrders", {"orders": [{"orderId": "held", "figi": "OTHER-FIGI"}] * 2}),
    ("GetStopOrders", {"stopOrders": [], "nextCursor": "more"}),
])
def test_IncompleteExistingInventoryPreventsEveryMutation(sandbox, method, reply):
    """Treat ambiguous scope, identity and pagination as failed preflight evidence."""

    sandbox.existing_replies[method] = reply

    with pytest.raises(RuntimeError, match="sandbox"):
        smoke.RunAcceptance(sandbox)

    assert all(name in {"GetAccounts", *sandbox.existing_replies} for name, _ in sandbox.history)
    smoke.exercise_order.assert_not_called()


@pytest.mark.parametrize("route", ["OrdersService/PostOrder", "StopOrdersService/PostStopOrder"])
def test_SecondaryInstrumentIsBlockedByEitherIdentity(sandbox, monkeypatch, route):
    """Keep a selector or strategy from sending a second instrument held in an existing account."""

    sandbox.existing_replies["GetPortfolio"]["positions"] = [{"instrumentUid": "uid-other"}]
    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)

    def Submit(client, allowed_instruments):
        """Attempt a trade by FIGI on the verified temporary account."""

        assert allowed_instruments == {(smoke.SMOKE_FIGI, "uid-primary")}
        requests.post(smoke.PREFIX + route, json={"accountId": client.accountId, "instrumentId": "OTHER-FIGI"})

    smoke.exercise_order.side_effect = Submit

    with pytest.raises(RuntimeError, match="instrument scope violation"):
        smoke.RunAcceptance(sandbox)

    transport.assert_not_called()
    assert [body for name, body in sandbox.history if name == "CloseSandboxAccount"] == [{"accountId": "temporary"}]


@pytest.mark.parametrize(("group", "field"), [("Bonds", "securities"), ("Futures", "futures")])
@pytest.mark.parametrize("source", ["GetPositions", "GetPortfolio", "GetOrders", "GetStopOrders"])
@pytest.mark.parametrize("by_figi", [True, False])
def test_ExcludeBondAndFutureByBothAliases(sandbox, group, field, source, by_figi):
    """Keep only the unoccupied listing, even when both instruments share a ticker."""

    sandbox.iList[group] = {
        "first": {"ticker": "SAME", "figi": "reserved", "uid": "uid-held"},
        "second": {"ticker": "SAME", "figi": "available", "uid": "uid-free"},
        "unknown": {"ticker": "SAME", "figi": "no-uid"},
    }
    key, extra = {
        "GetPositions": (field, {}),
        "GetPortfolio": ("positions", {}),
        "GetOrders": ("orders", {"orderId": "regular"}),
        "GetStopOrders": ("stopOrders", {"stopOrderId": "stop"}),
    }[source]
    identity = {"figi": "reserved"} if by_figi else {"instrumentUid": "uid-held"}
    sandbox.existing_replies[source][key] = [{**identity, **extra}]
    scope = smoke.ProtectedInstrumentScope(sandbox, smoke.Accounts(sandbox))

    assert scope["available"] == scope["uid-free"] == ("available", "uid-free")
    assert not scope.keys() & {"reserved", "uid-held", "no-uid", "SAME"}
    assert [name for name, _ in sandbox.history] == [
        "GetAccounts", "GetPortfolio", "GetPositions", "GetOrders", "GetStopOrders",
    ]


@pytest.mark.parametrize("uid", ["uid-other", "uid-new"])
def test_RejectCrossClassInstrumentAliases(sandbox, uid):
    """An existing share pair cannot also identify a bond, even with a different UID."""

    sandbox.iList["Bonds"] = {"BD": {"figi": "OTHER-FIGI", "uid": uid}}
    with pytest.raises(RuntimeError, match="Ambiguous sandbox instrument"):
        smoke.ProtectedInstrumentScope(sandbox, smoke.Accounts(sandbox))

    assert [name for name, _ in sandbox.history] == ["GetAccounts"]


def test_FocusedCandidatesDoNotWidenTheSmokeRun(sandbox):
    """The ordinary smoke runner must still restrict submissions to shares and ETFs."""

    sandbox.iList["Bonds"] = {"BD": {"figi": "bond", "uid": "uid-bond"}}
    sandbox.iList["Futures"] = {"FT": {"figi": "future", "uid": "uid-future"}}
    assert smoke.RunAcceptance(sandbox) == "PASS_SANDBOX"
    expected = frozenset({(smoke.SMOKE_FIGI, "uid-primary"), ("OTHER-FIGI", "uid-other")})
    smoke.exercise_order.assert_called_once_with(sandbox, expected)


def test_EmptyOrderMessagesCompleteTheLifecycle(sandbox):
    """Protobuf JSON can omit repeated active-order fields when no orders exist."""

    for method in ("GetOrders", "GetStopOrders"):
        sandbox.existing_replies[method] = {}
        sandbox.replies[method] = [{} for _ in range(3)]

    assert smoke.RunAcceptance(sandbox) == "PASS_SANDBOX"


@pytest.mark.parametrize("key, field", [("orders", "orderId"), ("stopOrders", "stopOrderId")])
@pytest.mark.parametrize("metadata", [{"accountId": "temporary"}, {"isConsistent": True}])
def test_OrderListMetadataAloneCannotConfirmAbsence(key, field, metadata):
    """Accept omitted repeated fields only in an empty protobuf object."""

    with pytest.raises(RuntimeError, match="Incomplete sandbox active order inventory"):
        smoke.OrderRows(metadata, key, field, "temporary")

    assert smoke.OrderRows({}, key, field, "temporary") == {}
    assert smoke.OrderRows({key: [], **metadata}, key, field, "temporary") == {}


def test_MatrixFiltersCandidatesBeforeRequestingMarketData():
    """Require both pinned identities and retain the existing multiple-unit lot rules."""

    valid = {
        "figi": "allowed-figi", "uid": "allowed-uid", "currency": "rub", "lot": 10,
        "apiTradeAvailableFlag": True, "buyAvailableFlag": True, "sellAvailableFlag": True,
        "minPriceIncrement": {"units": "0", "nano": 10_000_000},
    }
    other = {**valid, "figi": "excluded-figi", "uid": "excluded-uid"}
    changed = {**valid, "uid": "foreign-uid"}
    small = {**valid, "figi": "small-figi", "uid": "small-uid", "lot": 1}
    catalogue = {"Shares": {"OTHER": other, "CHANGED": changed, "VALID": valid}, "Etfs": {"SMALL": small}}
    allowed = frozenset({("allowed-figi", "allowed-uid"), ("small-figi", "small-uid")})

    assert matrix.MultiLotCandidates(catalogue, allowed) == [valid]


def test_NewOverlapAfterFundingPreventsTrading(sandbox):
    """Recheck the original accounts after funding and before every scenario starts."""

    send = sandbox.SendAPIRequest.side_effect

    def Fund(url, **kwargs):
        """Insert a position between the first and second read-only observations."""

        if url.endswith("/SandboxPayIn"):
            sandbox.existing_replies["GetPortfolio"]["positions"] = [{"instrumentUid": "uid-primary"}]

        return send(url, **kwargs)

    sandbox.SendAPIRequest.side_effect = Fund

    with pytest.raises(RuntimeError, match="test instrument overlaps an existing account"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_not_called()
    assert [body for name, body in sandbox.history if name == "CloseSandboxAccount"] == [{"accountId": "temporary"}]


@pytest.mark.parametrize("method, key, row", [
    ("GetPortfolio", "positions", {"instrumentType": "share", "figi": "unexpected"}),
    ("GetPositions", "securities", {"figi": "unexpected", "blocked": "1"}),
])
def test_NewHoldingsPreventTradingAndClosure(sandbox, method, key, row):
    """A matching funded NAV cannot authorize trading or closure over foreign holdings."""

    sandbox.replies[method][0][key] = [row]

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_not_called()
    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


@pytest.mark.parametrize("method, key, row", [
    ("GetPortfolio", "positions", {"instrumentType": "share", "figi": "late"}),
    ("GetPortfolio", "positions", {"instrumentType": "currency", "blockedLots": {"units": "1", "nano": 0}}),
    ("GetPositions", "blocked", {"currency": "rub", "units": "1", "nano": 0}),
    ("GetPositions", "futures", {"instrumentUid": "late", "blocked": "1"}),
])
def test_LateHoldingsPreventClosingAnOtherwiseIdleAccount(sandbox, method, key, row):
    """Closing requires fresh proof that there are no holdings or reservations beyond cash."""

    sandbox.replies[method][1][key] = [row]

    with pytest.raises(RuntimeError, match="Unverified sandbox holdings or reservations"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_called_once()
    assert [name for name, _ in sandbox.history][-2:] == ["GetPortfolio", "GetPositions"]
    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


@pytest.mark.parametrize("method, key, field", [
    ("GetOrders", "orders", "orderId"), ("GetStopOrders", "stopOrders", "stopOrderId"),
])
def test_ForeignOrderPreventsCancellationAndClosure(sandbox, method, key, field):
    """A disposable account does not establish ownership of an unknown order on it."""

    sandbox.replies[method][1] = {key: [{field: "foreign"}]}

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


def test_ConflictingRequestIdentityPreventsCleanup(sandbox, owned_orders):
    """Matching exchange IDs do not authorize cancellation of a contradictory active row."""

    owned_orders["orderId", "same"] = "expected-request"
    sandbox.replies["GetOrders"][1] = {"orders": [{"orderId": "same", "orderRequestId": "other-request"}]}

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


@pytest.mark.parametrize("route", ["OrdersService/PostOrder", "StopOrdersService/PostStopOrder"])
@pytest.mark.parametrize("lost", [True, False])
def test_UnboundSubmissionPreventsClosureEvenWithEmptyLists(sandbox, monkeypatch, route, lost):
    """Empty active lists cannot resolve a submission without a receipt bound to this run."""

    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({
        smoke.SUBMISSIONS[route]: "exchange", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
    }).encode()
    transport = Mock(side_effect=requests.Timeout()) if lost else Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)

    def Submit(client, allowed_instruments):
        """Submit once and allow the transaction receipt to be lost."""

        requests.post(smoke.PREFIX + route, json={
            "accountId": client.accountId, "instrumentId": smoke.SMOKE_FIGI, "orderId": "request", "quantity": "1",
        })

    smoke.exercise_order.side_effect = Submit

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    transport.assert_called_once()
    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


@pytest.mark.parametrize("row", [
    {"name": "foreign"}, {"status": "ACCOUNT_STATUS_CLOSED"}, {"id": "previous"}, {"closedDate": "2026-01-01"},
    {"accountId": "previous"}, {"brokerAccountId": "previous"}, {"code": 7}, {"error": {}},
    {"accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}, {"accessLevel": "ACCOUNT_ACCESS_LEVEL_NO_ACCESS"},
])
def test_UnverifiedAccountNeverMutated(sandbox, row):
    """A forged open reply or an ambiguous inventory authorizes neither funding nor closure."""

    sandbox.replies["GetAccounts"][1]["accounts"][1].update(row)

    with pytest.raises(RuntimeError):
        smoke.RunAcceptance(sandbox)

    assert [name for name, _ in sandbox.history][-2:] == ["OpenSandboxAccount", "GetAccounts"]


@pytest.mark.parametrize("reply", [
    {"accountId": "previous"}, {"accountId": " "}, {"accountId": "temporary", "brokerAccountId": "previous"},
    {}, TimeoutError(),
])
def test_UnknownOpenCannotBeReplayed(sandbox, reply):
    """Do not guess a new account ID or mutate an existing account after ambiguous creation."""

    sandbox.replies["OpenSandboxAccount"] = [reply]

    with pytest.raises((RuntimeError, TimeoutError)):
        smoke.RunAcceptance(sandbox)

    assert [name for name, _ in sandbox.history].count("OpenSandboxAccount") == 1
    assert sandbox.history[-1][0] == "OpenSandboxAccount"


def test_InterruptedTradeCancelsBothNamespacesAndVerifiesClosure(sandbox, owned_orders):
    """The cleanup target stays pinned even if the trading client selects a different account."""

    def Interrupted(client, allowed_instruments):
        """Interrupt the scenario after two confirmed submissions and an account change."""

        client.accountId = "previous"

        raise TimeoutError("lost ack")

    smoke.exercise_order.side_effect = Interrupted
    owned_orders.update({("orderId", "same"): "entry-request", ("stopOrderId", "same"): "stop-request"})
    sandbox.replies["GetOrders"][1] = {"orders": [{"orderId": "same"}]}
    sandbox.replies["GetStopOrders"][1] = {"stopOrders": [{"stopOrderId": "same"}]}

    with pytest.raises(TimeoutError):
        smoke.RunAcceptance(sandbox)

    smoke.runpy.run_path.assert_not_called()
    assert [call for call in sandbox.history if call[0].startswith("Cancel")] == [
        ("CancelStopOrder", {"accountId": "temporary", "stopOrderId": "same"}),
        ("CancelOrder", {"accountId": "temporary", "orderId": "same"}),
    ]
    assert [name for name, _ in sandbox.history][-7:] == [
        "GetAccounts", "GetOrders", "GetStopOrders", "GetPortfolio", "GetPositions", "CloseSandboxAccount", "GetAccounts",
    ]


@pytest.mark.parametrize("orders", [
    {"unexpected": []}, {"orders": {}}, {"orders": [], "hasNext": True}, {"orders": [{"orderId": " "}]},
    {"orders": [], "hasNext": 0}, {"orders": [], "nextPageToken": False},
    {"orders": [{"orderId": "a", "accountId": "previous"}]}, {"orders": [{"orderId": "a"}] * 2},
    {"orders": [{"orderId": "a", "brokerAccountId": "previous"}]}, {"orders": [], "nextCursor": "more"},
])
def test_FailClosedOnIncompleteOrderInventory(sandbox, orders):
    """Neither cancel unknown orders nor accept incomplete lists as proof of cleanup."""

    sandbox.replies["GetOrders"][1] = orders

    with pytest.raises(RuntimeError):
        smoke.RunAcceptance(sandbox)

    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)


@pytest.mark.parametrize("reply", [
    TimeoutError(), {}, {"time": "yesterday"}, {"code": 3},
    {"time": "2026-01-02T03:04:05Z", "orderId": "another"},
])
def test_UnknownCancelCannotBeReplayed(sandbox, owned_orders, reply):
    """Allow closure only after a read proves the cancelled order is gone."""

    owned_orders["orderId", "pending"] = "entry-request"
    sandbox.replies["GetOrders"][1] = {"orders": [{"orderId": "pending"}]}
    sandbox.replies["CancelOrder"] = [reply]

    with pytest.raises((RuntimeError, TimeoutError)):
        smoke.RunAcceptance(sandbox)

    assert [name for name, _ in sandbox.history][-8:] == [
        "CancelOrder", "GetAccounts", "GetOrders", "GetStopOrders", "GetPortfolio", "GetPositions", "CloseSandboxAccount", "GetAccounts",
    ]


def test_StuckStopPreventsAccountClosure(sandbox, owned_orders):
    """Use bounded reads and no repeated mutations for an apparently successful cancellation."""

    owned_orders["stopOrderId", "pending"] = "stop-request"
    sandbox.replies["GetStopOrders"][1:] = [{"stopOrders": [{"stopOrderId": "pending"}]}] * 6
    sandbox.replies["GetOrders"].extend([{"orders": []}] * 4)

    with pytest.raises(RuntimeError, match="remain active"):
        smoke.RunAcceptance(sandbox)

    names = [name for name, _ in sandbox.history]
    assert names.count("CancelStopOrder") == 1
    assert sum(name == "GetStopOrders" and body["accountId"] == "temporary" for name, body in sandbox.history) == 7
    assert "CloseSandboxAccount" not in names


@pytest.mark.parametrize("attempt", range(1, 7))
def test_ClosureReadbackBudget(sandbox, attempt):
    """Retry reads up to five times without repeating an account mutation."""

    accounts = sandbox.replies["GetAccounts"]
    accounts[-1:-1] = [accounts[1]] * (attempt - 1)

    if attempt <= 5:
        assert smoke.RunAcceptance(sandbox) == "PASS_SANDBOX"

    else:
        with pytest.raises(RuntimeError, match="closure unconfirmed"):
            smoke.RunAcceptance(sandbox)

    names = [name for name, _ in sandbox.history]
    assert names[names.index("CloseSandboxAccount"):] == ["CloseSandboxAccount"] + ["GetAccounts"] * min(attempt, 5)
    assert smoke.time.sleep.call_count == min(attempt - 1, 4), "Unexpected wait before or after a read"


@pytest.mark.parametrize("failure", ["timeout", "lost-previous", "closed-previous", "reduced-access", "malformed-reply", "partial"])
def test_UnconfirmedAccountClosureCannotPass(sandbox, failure):
    """Closing is single-shot. Readback must preserve the previous sandbox account."""

    accounts = sandbox.replies["GetAccounts"]

    if failure == "timeout":
        sandbox.replies["CloseSandboxAccount"] = [TimeoutError()]

    elif failure == "malformed-reply":
        sandbox.replies["CloseSandboxAccount"] = [{"success": False}]

    elif failure == "lost-previous":
        accounts[-1] = {"accounts": []}

    elif failure == "closed-previous":
        accounts[-1]["accounts"][0] = dict(accounts[0]["accounts"][0], status=smoke.CLOSED)

    elif failure == "reduced-access":
        accounts[-1]["accounts"][0] = dict(accounts[0]["accounts"][0], accessLevel="ACCOUNT_ACCESS_LEVEL_READ_ONLY")

    else:
        accounts[-1]["partial"] = True

    with pytest.raises((TimeoutError, RuntimeError)):
        smoke.RunAcceptance(sandbox)

    names = [name for name, _ in sandbox.history]
    assert names.count("CloseSandboxAccount") == 1 and names[-1] == "GetAccounts"


@pytest.mark.parametrize("index", [3, 4])
@pytest.mark.parametrize("change", ["lost-access", "wrong-name", "duplicate-name", "partial"])
def test_CleanupRequiresFreshOwnership(sandbox, owned_orders, index, change):
    """Neither stale ownership nor earlier permissions authorize cancellation or closure."""

    inventory = sandbox.replies["GetAccounts"][index]
    row = inventory["accounts"][1]

    if change == "lost-access":
        row["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"

    elif change == "wrong-name":
        row["name"] = "Another sandbox account"

    elif change == "duplicate-name":
        inventory["accounts"].append(dict(row, id="another"))

    else:
        inventory["partial"] = True

    sandbox.replies["GetOrders"][1] = {"orders": [{"orderId": "pending"}]}
    owned_orders["orderId", "pending"] = "entry-request"

    with pytest.raises(RuntimeError):
        smoke.RunAcceptance(sandbox)

    names = [name for name, _ in sandbox.history]
    assert "CloseSandboxAccount" not in names and names[-1] == "GetAccounts"
    assert names.count("CancelOrder") == index - 3


@pytest.mark.parametrize(("route", "status", "partial", "raw"), [
    ("SandboxService/CloseSandboxAccount", 200, False, b"{}"),
    ("SandboxService/CloseSandboxAccount", 200, False, b""),
    ("SandboxService/CloseSandboxAccount", 200, True, b"{}"),
    ("SandboxService/CloseSandboxAccount", 201, False, b"{}"),
    ("SandboxService/CloseSandboxAccount", 204, False, b"{}"),
    ("SandboxService/CloseSandboxAccount", 206, False, b"{}"),
    ("SandboxService/OpenSandboxAccount", 206, False, b'{"accountId":"temporary"}'),
    ("SandboxService/SandboxPayIn", 200, True, b'{"balance":{"units":"100000","nano":0,"currency":"rub"}}'),
    ("OperationsService/GetPortfolio", 206, False, b'{"positions":[]}'),
    ("OperationsService/GetPositions", 200, True, b'{"securities":[]}'),
    ("OrdersService/GetOrders", 206, False, b'{"orders":[]}'),
    ("StopOrdersService/GetStopOrders", 200, True, b'{"stopOrders":[]}'),
    ("OrdersService/CancelOrder", 202, False, b'{"time":"2026-01-02T03:04:05Z"}'),
    ("StopOrdersService/CancelStopOrder", 200, True, b'{"time":"2026-01-02T03:04:05Z"}'),
    ("OrdersService/PostOrder", 206, False, b'{"orderId":"regular","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW"}'),
    ("StopOrdersService/PostStopOrder", 200, True, b'{"stopOrderId":"stop"}'),
])
def test_SandboxRequiresCompleteHttp200(monkeypatch, tmp_path, route, status, partial, raw):
    """Partial but valid JSON must not certify funding, an idle account or a successful cleanup."""

    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache)
    sent = []

    def Send(adapter, request, **kwargs):
        """Supply a complete JSON document with potentially incomplete HTTP evidence."""

        sent.append((request.url, json.loads(request.body)))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = status
        response._content = raw
        response._content_consumed = True

        if partial:
            response.headers["Content-Range"] = "bytes 0-1/4"

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    client = smoke.TinkoffBrokerServer(token="synthetic", accountId="temporary", defaultCache=str(cache), sandbox=True)
    body = {"name": "temporary"} if route.endswith("OpenSandboxAccount") else {"accountId": "temporary"}

    if route.endswith("SandboxPayIn"):
        body["amount"] = {"units": "100000", "nano": 0, "currency": "rub"}

    elif route.endswith("CancelOrder"):
        body["orderId"] = "regular"

    elif route.endswith("CancelStopOrder"):
        body["stopOrderId"] = "stop"

    if route.endswith(("PostOrder", "PostStopOrder")):
        body.update(orderId="request", instrumentId="DEMO", quantity="1")

        with pytest.raises(TransportError) as failure:
            client.SendAPIRequest(smoke.PREFIX + route, reqType="POST", _internalBody=body)

        assert failure.value.kind is TransportErrorKind.INVALID_PAYLOAD, "Partial submission must remain unresolved"

    elif status == 200 and not partial and raw == b"{}":
        assert smoke.rpc(client, route, **body) == {}, "A complete close acknowledgement must be accepted"

    else:
        with pytest.raises(RuntimeError):
            smoke.rpc(client, route, **body)

    assert sent == [(smoke.PREFIX + route, body)], "The original RPC was skipped, changed or replayed"


@pytest.mark.parametrize(("endpoint", "body"), [
    ("https://example.invalid/OrdersService/PostOrder", {"accountId": "temporary"}),
    (smoke.PREFIX + "OrdersService/PostOrder", {"accountId": "previous"}),
    (smoke.PREFIX + "OperationsService/GetPortfolio", {"accountId": "previous"}),
    (smoke.PREFIX + "UsersService/GetMarginAttributes", {"accountId": "previous"}),
    (smoke.PREFIX + "SandboxService/CloseSandboxAccount", {"accountId": "temporary"}),
    (smoke.PREFIX + "OrdersService/ReplaceOrder", {"accountId": "temporary"}),
    (smoke.PREFIX + "OrdersService/PostOrder", {"accountId": "temporary", "brokerAccountId": "previous"}),
])
def test_ScopeViolationDisablesFollowingOrder(monkeypatch, endpoint, body):
    """Use real prepared requests, but never reach a network adapter, even after a swallowed error."""

    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set()):
        with pytest.raises(RuntimeError):
            requests.post(endpoint, json=body)

        with pytest.raises(RuntimeError):
            requests.post(smoke.PREFIX + "OrdersService/PostOrder", json={"accountId": "temporary"})

    transport.assert_not_called()


@pytest.mark.parametrize("stop", [False, True])
def test_TradeScopeCannotCancelForeignOrderWithSameId(monkeypatch, stop):
    """The same ID from an acknowledgement in the other namespace gives no cancellation authority."""

    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)
    method = "StopOrdersService/CancelStopOrder" if stop else "OrdersService/CancelOrder"
    field = "stopOrderId" if stop else "orderId"
    other_field = "orderId" if stop else "stopOrderId"
    evidence = smoke.TradeEvidence(owned={(other_field, "same"): "confirmed-request"})

    with pytest.raises(RuntimeError, match="ownership unverified"), smoke.TradeScope("temporary", set(), evidence=evidence):
        requests.post(smoke.PREFIX + method, json={"accountId": "temporary", field: "same"})

    transport.assert_not_called()


@pytest.mark.parametrize("extra", [
    {"orderIdType": "ORDER_ID_TYPE_REQUEST"}, {"orderIdType": None}, {"orderIdType": "ORDER_ID_TYPE_UNSPECIFIED"},
    {"order_id_type": "ORDER_ID_TYPE_REQUEST"}, {"account_id": "foreign"}, {"order_id": "foreign"},
])
def test_CancellationCannotSwitchExchangeIdNamespace(monkeypatch, extra):
    """An exchange ID grants no authority when the wire message selects another identity."""

    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence(owned={("orderId", "owned"): "known-request"})
    attempts = set()

    with pytest.raises(RuntimeError, match="Invalid sandbox cancellation scope"), smoke.TradeScope(
        "temporary", attempts, evidence=evidence,
    ):
        requests.post(smoke.PREFIX + "OrdersService/CancelOrder", json={"accountId": "temporary", "orderId": "owned", **extra})

    transport.assert_not_called()
    assert not attempts, "An invalid payload was recorded as a cancellation attempt"


def test_DuplicateAccountCannotReachCancellationTransport(monkeypatch):
    """Reject ambiguity before a JSON member can override the account checked by the guard."""

    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence(owned={("orderId", "owned"): "known-request"})

    with pytest.raises(RuntimeError, match="Invalid sandbox request body"), smoke.TradeScope("temporary", set(), evidence=evidence):
        requests.post(smoke.PREFIX + "OrdersService/CancelOrder", data='{"accountId":"other","accountId":"temporary","orderId":"owned"}')

    transport.assert_not_called()


@pytest.mark.parametrize("alias", ["account_id", "order_id", "order_id_type", "instrument_id"])
def test_SubmissionRejectsCriticalProtoJsonAliases(monkeypatch, alias):
    """The provider must receive exactly the account and instrument seen by the local guard."""

    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence()
    body = {"accountId": "temporary", "instrumentId": "figi", "orderId": "request", "quantity": "1", alias: "different"}

    with pytest.raises(RuntimeError, match="Invalid sandbox request body"), smoke.TradeScope(
        "temporary", set(), {"figi": ("figi", "uid")}, evidence=evidence,
    ):
        requests.post(smoke.PREFIX + "OrdersService/PostOrder", json=body)

    transport.assert_not_called()
    assert not evidence.unresolved and not evidence.request_ids


def test_TradeScopeLatchesConflictingActiveOrder(monkeypatch):
    """A conflicting request key in GetOrders blocks the following cancellation at transport."""

    response = requests.Response()
    response.status_code = 200
    response._content = b'{"orders":[{"orderId":"same","orderRequestId":"foreign-request"}]}'
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence(owned={("orderId", "same"): "confirmed-request"})

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set(), evidence=evidence):
        with pytest.raises(RuntimeError, match="ownership unverified"):
            requests.post(smoke.PREFIX + "OrdersService/GetOrders", json={"accountId": "temporary"})

        with pytest.raises(RuntimeError, match="account scope violation"):
            requests.post(smoke.PREFIX + "OrdersService/CancelOrder", json={"accountId": "temporary", "orderId": "same"})

    assert evidence.unresolved
    transport.assert_called_once()


def test_LostCancelFollowedByStaleListNeverReplaysTheRequest(sandbox, monkeypatch, owned_orders):
    """Observe the original order once more, then its disappearance, without cancelling twice."""

    transport = Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(requests.Session, "send", transport)
    owned_orders["stopOrderId", "pending"] = "stop-request"
    sandbox.replies["GetStopOrders"][1] = {"stopOrders": [{"stopOrderId": "pending"}]}

    def Cancel(client, allowed_instruments):
        """Start the one cancellation that later loses its acknowledgement."""

        requests.post(smoke.PREFIX + "StopOrdersService/CancelStopOrder",
                      json={"accountId": client.accountId, "stopOrderId": "pending"})

    smoke.exercise_order.side_effect = Cancel

    with pytest.raises(requests.Timeout):
        smoke.RunAcceptance(sandbox)

    transport.assert_called_once()
    assert not any(name.startswith("Cancel") for name, _ in sandbox.history)
    assert [name for name, _ in sandbox.history][-6:] == [
        "GetOrders", "GetStopOrders", "GetPortfolio", "GetPositions", "CloseSandboxAccount", "GetAccounts",
    ]


def test_ReportingCaseNeverAllowsOrders(monkeypatch, tmp_path):
    """Even a command masking the blocked submission with a successful report must fail."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SANDBOX_TRADE", "true")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "temporary")
    client = Mock(server=smoke.SANDBOX, accountId="temporary")
    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)

    def UnexpectedWrite():
        """Simulate a regression that tries to trade during an instrument catalogue read."""

        with pytest.raises(RuntimeError):
            requests.post(smoke.PREFIX + "OrdersService/PostOrder", json={"accountId": "temporary"})

        Path("qa-catalog.md").write_text("SBER " * 8, encoding="utf-8")

        raise SystemExit(0)

    monkeypatch.setattr(matrix.api, "Main", UnexpectedWrite)

    with pytest.raises(RuntimeError, match="catalog"):
        matrix.RunMatrix(client, Mock())

    transport.assert_not_called()


def test_MatrixChecksLotsAgainstCliStderr(monkeypatch):
    """Use the real CLI and prove invalid lots fail before startup or HTTP."""

    factory = Mock(side_effect=AssertionError("unexpected client construction"))
    monkeypatch.setattr(matrix.api, "TinkoffBrokerServer", factory)

    def Invoke(*args, expected):
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", *args])

        with pytest.raises(SystemExit) as result:
            matrix.api.Main()

        assert result.value.code == expected

    positions = Mock(return_value=0)
    matrix.RejectInvalidLots(Invoke, positions)
    assert positions.call_count == 2
    factory.assert_not_called()


@pytest.mark.parametrize("response", [{"orderId": "foreign"}, {"accountId": "foreign", "orderId": "confirmed"}])
def test_UnrelatedOrderStateCannotConfirmFill(response):
    """The account and exchange order must match before the next submission."""

    client = Mock(server=smoke.SANDBOX)
    client.SendAPIRequest.return_value = response

    with pytest.raises(RuntimeError, match="Unexpected sandbox"):
        smoke.rpc(client, "OrdersService/GetOrderState", accountId="temporary", orderId="confirmed")


def test_FundingRequiresIntactInventory(sandbox):
    """Stop before payment if a previously known account disappears."""

    sandbox.replies["GetAccounts"][1]["accounts"].pop(0)

    with pytest.raises(RuntimeError, match="Existing sandbox accounts"):
        smoke.RunAcceptance(sandbox)

    assert "SandboxPayIn" not in [method for method, _ in sandbox.history]
    smoke.exercise_order.assert_not_called()


@pytest.mark.parametrize("method", ["GetAccounts", "GetPortfolio", "GetStopOrders"])
@pytest.mark.parametrize("change", [{"nextPageToken": False}, {"nextCursor": "more"}, {"nextCursor": None}])
def test_AmbiguousPaginationStopsBeforeFirstTrade(sandbox, method, change):
    """Do not confuse a false-like page token with a complete collection."""

    sandbox.replies[method][0].update(change)

    with pytest.raises(RuntimeError, match="Incomplete sandbox response|ownership unverified"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_not_called()


@pytest.mark.parametrize(("method", "field", "conflict"), [
    ("SandboxPayIn", None, {"brokerAccountId": "previous"}),
    ("SandboxPayIn", "balance", {"accountId": "previous"}),
    ("GetPortfolio", "totalAmountPortfolio", {"brokerAccountId": "previous"}),
    ("GetPortfolio", "totalAmountPortfolio", {"error": {}}),
    ("GetPortfolio", None, {"positions": [{"brokerAccountId": "previous"}]}),
    ("GetPortfolio", None, {"positions": [{"quantity": {"accountId": "previous"}}]}),
])
def test_RejectConflictingFundingEvidence(sandbox, method, field, conflict):
    """Matching RUB totals cannot authorize trading against contradictory account evidence."""

    reply = sandbox.replies[method][0]
    (reply[field] if field else reply).update(conflict)

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_not_called()
    calls = [name for name, _ in sandbox.history]
    assert calls.count("SandboxPayIn") == 1, "The runner retried a funding request"
    assert "CloseSandboxAccount" not in calls, "Contradictory funding evidence authorized closure"


def test_AmbiguousFundingStopsBeforeFirstTrade(sandbox):
    """Boolean zero is invalid evidence of virtual funding."""

    sandbox.replies["SandboxPayIn"][0]["balance"]["nano"] = False

    with pytest.raises(RuntimeError, match="ownership unverified"):
        smoke.RunAcceptance(sandbox)

    smoke.exercise_order.assert_not_called()


@pytest.mark.parametrize(("status", "data"), [
    (307, b"{}"), (408, b"{}"), (503, b"{}"), (200, b"{"), (200, b"{}"),
    (200, b'{"orderId":"one","accountId":"other"}'), (200, b'{"orderId":"one","code":7}'),
    (200, b'{"orderId":"one","brokerAccountId":"other","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW"}'),
    (200, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW","lotsExecuted":"1"}'),
    (200, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_FILL","lotsExecuted":"0"}'),
    (200, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_FILL","lotsExecuted":"2"}'),
    (200, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_FILL","lotsRequested":"2"}'),
    (200, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_PARTIALLYFILL","lotsExecuted":"1"}'),
])
def test_UnverifiedReplyBlocksSubsequentSubmission(monkeypatch, status, data):
    """Even if the application catches an uncertain response, no second order reaches the wire."""

    response = requests.Response()
    response.status_code = status
    response._content = data
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set()):
        for key in ("first", "second"):
            with pytest.raises(RuntimeError):
                requests.post(smoke.PREFIX + "OrdersService/PostOrder",
                              json={"accountId": "temporary", "orderId": key, "quantity": "1"})

    transport.assert_called_once()


@pytest.mark.parametrize(("route", "status", "raw"), [
    ("OrdersService/PostOrder", 206, b'{"orderId":"one","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW"}'),
    ("StopOrdersService/PostStopOrder", 200, b'{"stopOrderId":"stop"}'),
    ("StopOrdersService/PostStopOrder", 400, b'{"code":3}'),
    ("OrdersService/GetOrders", 200, b'{"orders":[]}'),
])
def test_PartialResponseStopsTradeScope(monkeypatch, route, status, raw):
    """Hold the trading latch even when the CLI catches a partial reply and tries another write."""

    response = requests.Response()
    response.status_code = status
    response._content = raw

    if status != 206:
        response.headers["Content-Range"] = f"bytes 0-{len(raw) - 1}/{len(raw) + 1}"

    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    body = {"accountId": "temporary"}

    if route in smoke.WRITES:
        body.update(orderId="first", quantity="1")

    if status == 400:
        body.update(direction="STOP_ORDER_DIRECTION_BUY", stopOrderType="STOP_ORDER_TYPE_STOP_LOSS")

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set()) as allow:
        with allow(), pytest.raises(RuntimeError, match="Incomplete sandbox response"):
            requests.post(smoke.PREFIX + route, json=body)

        with pytest.raises(RuntimeError, match="scope violation"):
            requests.post(smoke.PREFIX + "OrdersService/PostOrder", json={"accountId": "temporary"})

    transport.assert_called_once()


@pytest.mark.parametrize(("route", "status", "data"), [
    ("StopOrdersService/PostStopOrder", 200, b'{"stopOrderId":"stop"}'),
    ("OrdersService/PostOrder", 200, b'{"orderId":"id","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW"}'),
    ("OrdersService/CancelOrder", 200, b'{"time":"2026-01-02T03:04:05Z"}'),
])
def test_ExpectedOrderReply(route, status, data):
    """Allow normal accepted writes and confirmed cancellations."""

    response = requests.Response()
    response.status_code = status
    response._content = data
    smoke.CheckWrite(route, {"accountId": "temporary", "orderId": "id", "quantity": "1"}, response)


@pytest.mark.parametrize(("change", "omit"), [
    ({"figi": "other"}, ()), ({"direction": "ORDER_DIRECTION_SELL"}, ()), ({"lotsRequested": "2"}, ()),
    ({"instrumentUid": "different"}, ()), ({"instrumentUid": ""}, ()), ({"instrumentUid": None}, ()),
    ({}, ("direction",)), ({}, ("lotsRequested",)), ({}, ("direction", "lotsRequested")),
])
def test_WrongFillCannotAuthorizeRoundTrip(change, omit):
    """A matching order identifier alone cannot justify a sale."""

    client = Mock(server=smoke.SANDBOX, accountId="temporary", _order_submission_failed=False)
    client.Buy.return_value = {"orderId": "expected"}
    client.Buy.__name__ = "Buy"
    state = {
        "orderId": "expected", "figi": "expected", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
        "lotsExecuted": "1", "direction": "ORDER_DIRECTION_BUY", "lotsRequested": "1", **change,
    }

    for field in omit:
        del state[field]

    client.SendAPIRequest.side_effect = [{"marketOrderAvailableFlag": True}, state]

    with pytest.raises(RuntimeError):
        smoke.market_round_trip(client, {"figi": "expected", "uid": "security"})

    client.Sell.assert_not_called()


@pytest.mark.parametrize("fields", [{}, {"instrumentUid": "security"}])
def test_SingleLotReadbackMatchesBothSides(fields):
    """Keep local checks out of the wire payload and handle legitimate multi-lot acknowledgements."""

    client = Mock(server=smoke.SANDBOX, accountId="temporary", _order_submission_failed=False)
    client.Buy.__name__, client.Sell.__name__ = "Buy", "Sell"
    client.Buy.return_value, client.Sell.return_value = {"orderId": "BUY"}, {"orderId": "SELL"}
    client.SendAPIRequest.side_effect = [
        {"marketOrderAvailableFlag": True},
        *[{"orderId": side, "figi": "expected", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
           "lotsExecuted": "1", "lotsRequested": "1", "direction": "ORDER_DIRECTION_" + side, **fields} for side in ("BUY", "SELL")],
    ]
    smoke.market_round_trip(client, {"figi": "expected", "uid": "security"})
    assert [call.kwargs["_internalBody"] for call in client.SendAPIRequest.call_args_list[1:]] == [
        {"accountId": "temporary", "orderId": side} for side in ("BUY", "SELL")
    ]
    smoke.CheckLots({"executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "lotsExecuted": "1"}, "2")


def test_UserInfoOnlyOnSingleAccount(sandbox):
    """A multi-account user-info report would read other accounts' margins. Record that omission."""

    active = {"id": "temporary", "status": "ACCOUNT_STATUS_OPEN"}
    other = dict(active, id="previous")
    read = Mock(side_effect=[{"accounts": [active]}, {"accounts": [other, active]}, {"accounts": [other]}])
    assert matrix.SingleAccount(sandbox, read, "temporary") is True
    assert matrix.SingleAccount(sandbox, read, "temporary") is False

    with pytest.raises(RuntimeError):
        matrix.SingleAccount(sandbox, read, "temporary")

    for flag in ({"hasNext": 0}, {"nextPageToken": False}):
        with pytest.raises(RuntimeError):
            matrix.SingleAccount(sandbox, Mock(return_value={"accounts": [active], **flag}), "temporary")

    smoke.runpy.run_path.return_value["RunMatrix"].return_value = False
    assert smoke.RunAcceptance(sandbox) == "PASS_SANDBOX_SKIP_USER_INFO_MULTI_ACCOUNT"


def test_MarketableStopCannotAcceptForeignRejection():
    """A provider rejection is expected only for a request on the current account."""

    reply = requests.Response()
    reply.status_code = 400
    reply._content = b'{"code":3,"brokerAccountId":"previous"}'
    body = {
        "accountId": "temporary", "direction": "STOP_ORDER_DIRECTION_BUY",
        "quantity": "1", "stopOrderType": "STOP_ORDER_TYPE_STOP_LOSS",
    }

    with pytest.raises(RuntimeError):
        smoke.CheckWrite("StopOrdersService/PostStopOrder", body, reply, allow_rejection=True)


@pytest.mark.parametrize("payload", [
    b'{"code":7,"code":3}',
    b'{"code":3,"accountId":"foreign","accountId":"temporary"}',
    b'{"code":3,"details":{"reason":"unknown","reason":"invalid"}}',
    b'{"code":3,"details":NaN}',
    b'{"code":3,"details":1e9999}',
])
def test_AmbiguousMarketableStopRefusalHaltsTrading(monkeypatch, payload):
    """An ambiguous refusal must latch the failure even if the CLI catches it."""

    response = requests.Response()
    response.status_code = 400
    response._content = payload
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    body = {
        "accountId": "temporary", "direction": "STOP_ORDER_DIRECTION_BUY",
        "quantity": "1", "stopOrderType": "STOP_ORDER_TYPE_STOP_LOSS",
    }

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set()) as allow:
        with allow(), pytest.raises(RuntimeError, match="Ambiguous sandbox rejection"):
            requests.post(smoke.PREFIX + "StopOrdersService/PostStopOrder", json=body)

        with pytest.raises(RuntimeError, match="scope violation"):
            requests.post(smoke.PREFIX + "OrdersService/PostOrder", json={"accountId": "temporary"})

    transport.assert_called_once()


@pytest.mark.parametrize("extra", [{"error": {"stopOrderId": "uncertain"}}, {"details": [{"orderId": "uncertain"}]}])
def test_NestedOrderEvidenceKeepsStopUnresolved(monkeypatch, extra):
    """A 400/3 outside the reviewed simple envelope cannot resolve a submission."""

    response = requests.Response()
    response.status_code = 400
    response._content = json.dumps({"code": 3, **extra}).encode()
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence()
    body = {
        "accountId": "temporary", "direction": "STOP_ORDER_DIRECTION_BUY", "orderId": "this-request",
        "quantity": "1", "stopOrderType": "STOP_ORDER_TYPE_STOP_LOSS",
    }

    with pytest.raises(RuntimeError, match="Ambiguous sandbox rejection"), smoke.TradeScope(
        "temporary", set(), evidence=evidence,
    ) as allow, allow():
        requests.post(smoke.PREFIX + "StopOrdersService/PostStopOrder", json=body)

    transport.assert_called_once()
    assert evidence.unresolved and not evidence.owned


@pytest.mark.parametrize("payload", [{"code": 3}, {"code": 3, "message": "invalid argument", "details": []}])
def test_MarketableStopRejectionIsSingleUse(monkeypatch, payload):
    """The specific 400/3 reply is fatal outside the one authorized matrix case."""

    response = requests.Response()
    response.status_code = 400
    response._content = json.dumps(payload).encode()
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    url = smoke.PREFIX + "StopOrdersService/PostStopOrder"
    body = {
        "accountId": "temporary", "direction": "STOP_ORDER_DIRECTION_BUY",
        "quantity": "1", "stopOrderType": "STOP_ORDER_TYPE_STOP_LOSS",
    }

    with pytest.raises(RuntimeError):
        smoke.CheckWrite("StopOrdersService/PostStopOrder", body, response)

    with pytest.raises(RuntimeError, match="request failed"), smoke.TradeScope("temporary", set()) as allow, allow():
        assert requests.post(url, json=body) is response

        with pytest.raises(RuntimeError):
            requests.post(url, json=body)

    assert transport.call_count == 2


@pytest.fixture
def actual_order_builder(monkeypatch, tmp_path):
    """Run the classic client with a synthetic receipt below the smoke request guard."""

    monkeypatch.chdir(tmp_path)
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "uid": "different", "lot": 1, "currency": "rub", "step": 0.01}
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument}})
    client = smoke.TinkoffBrokerServer(token="synthetic", accountId="temporary", defaultCache=str(cache), sandbox=True)
    client.ticker = "DEMO"
    client._strict_order_receipts = True
    client.GetCurrentPrices = Mock(return_value={"closePrice": None, "lastPrice": None})
    sent = []

    def Build(receipt):
        def Send(adapter, request, **kwargs):
            """Return the provider fixture with the original client request ID."""

            body = json.loads(request.body)
            sent.append((request.url.rsplit("/", 1)[-1], body["instrumentId"], body["direction"]))
            data = {
                **receipt, "orderRequestId": body["orderId"],
            }

            if request.url.endswith("/PostOrder"):
                data.update(instrumentUid=instrument["uid"], figi=instrument["figi"])

            response = requests.Response()
            response.request = request
            response.url = request.url
            response.status_code = 200
            response._content = json.dumps(data).encode()
            response._content_consumed = True

            return response

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

        return client, instrument, sent

    return Build


@pytest.mark.parametrize("side", ["Buy", "Sell"])
@pytest.mark.parametrize("kind", ["", "Limit", "Stop"])
def test_ActualOrderBuilderUsesUIDAndCorrectDirection(actual_order_builder, side, kind):
    """Exercise all package paths with a distinct UID, exchange ID and request key."""

    stop = kind == "Stop"
    expected = ("STOP_" if stop else "") + "ORDER_DIRECTION_" + side.upper()
    identifier = "stopOrderId" if stop else "orderId"
    receipt = {identifier: "exchange"}

    if not stop:
        receipt.update(
            executionReportStatus="EXECUTION_REPORT_STATUS_FILL", lotsRequested="1", lotsExecuted="1", direction=expected,
        )

    client, instrument, sent = actual_order_builder(receipt)
    figi, uid = instrument["figi"], instrument["uid"]

    evidence = smoke.TradeEvidence()

    with smoke.TradeScope("temporary", set(), {uid: (figi, uid)}, evidence=evidence):
        result = getattr(client, side + kind)(lots=1, **({"targetPrice": 1} if kind else {}))

    assert result[identifier] == "exchange"
    if not stop:
        assert (result["figi"], result["instrumentUid"]) == (figi, uid)
    assert evidence.owned == {(identifier, "exchange"): result["orderRequestId"]} and not evidence.unresolved
    assert not client.Paused and not client._order_submission_failed
    assert sent == [("PostStopOrder" if stop else "PostOrder", uid, expected)]


@pytest.mark.parametrize("identity", [
    {"instrumentId": "SYNTHETIC"}, {"instrumentId": "foreign"}, {"instrumentId": "selected", "figi": "foreign"},
])
def test_TradeScopeRejectsAnUnverifiedInstrumentDispatch(monkeypatch, identity):
    transport = Mock()
    monkeypatch.setattr(requests.Session, "send", transport)

    with pytest.raises(RuntimeError, match="instrument scope"), smoke.TradeScope(
        "temporary", set(), {"selected": ("SYNTHETIC", "selected")}, evidence=smoke.TradeEvidence(),
    ):
        requests.post(smoke.PREFIX + "OrdersService/PostOrder", json={"accountId": "temporary", **identity})

    transport.assert_not_called()


@pytest.mark.parametrize("stop", [False, True])
def test_ActualCancellationSendsOnlyConfirmedExchangeId(monkeypatch, actual_order_builder, stop):
    """Run the classic client's real cancellation path under the exact wire guard."""

    client, _, _ = actual_order_builder({})
    field = "stopOrderId" if stop else "orderId"
    route = "StopOrdersService/CancelStopOrder" if stop else "OrdersService/CancelOrder"
    body = {"accountId": "temporary", field: "owned"}
    sent = []

    def Send(adapter, request, **kwargs):
        """Record the prepared request one layer below TradeScope."""

        sent.append((request.url, json.loads(request.body)))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response._content = b'{"time":"2026-01-02T03:04:05Z"}'
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    evidence = smoke.TradeEvidence(owned={(field, "owned"): "known-request"})
    attempts = set()

    with smoke.TradeScope("temporary", attempts, evidence=evidence):
        client.CloseOrders(["owned"], allOrdersIDs=[] if stop else ["owned"], allStopOrdersIDs=["owned"] if stop else [])

    assert sent == [(smoke.PREFIX + route, body)] and attempts == {(field, "owned")}
    assert not client._order_submission_failed


def test_ExplicitExchangeIdTypeIsAllowed(monkeypatch):
    """Allow the explicit exchange selector and preserve it in the prepared request."""

    response = requests.Response()
    response.status_code = 200
    response._content = b'{"time":"2026-01-02T03:04:05Z","orderId":"owned"}'
    transport = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", transport)
    evidence = smoke.TradeEvidence(owned={("orderId", "owned"): "known-request"})
    body = {"accountId": "temporary", "orderId": "owned", "orderIdType": "ORDER_ID_TYPE_EXCHANGE"}

    with smoke.TradeScope("temporary", set(), evidence=evidence):
        assert requests.post(smoke.PREFIX + "OrdersService/CancelOrder", json=body) is response

    transport.assert_called_once()
    assert json.loads(transport.call_args.args[1].body) == body


@pytest.mark.parametrize("foreign", [None, "figi", "instrumentUid"])
def test_MarketRoundTripReconcilesEachStageFreeAcknowledgement(monkeypatch, actual_order_builder, foreign):
    """Replay both market fills and independently verify each exchange order before continuing."""

    client, instrument, _ = actual_order_builder({})
    figi, uid = instrument["figi"], instrument["uid"]
    expected_routes = [
        "MarketDataService/GetTradingStatus", "OrdersService/PostOrder", "OrdersService/GetOrderState",
        "OrdersService/PostOrder", "OrdersService/GetOrderState",
    ]
    calls = []
    fills = {}
    reconciled = []
    held = 0

    def Send(adapter, request, **kwargs):
        """Return canonical receipts and track the synthetic position below the request guard."""

        nonlocal held
        route = request.url.removeprefix(smoke.PREFIX)
        body = json.loads(request.body)
        assert route == expected_routes[len(calls)], "The round trip read, submitted or replayed an unexpected operation"
        calls.append(route)

        if route == "MarketDataService/GetTradingStatus":
            assert body == {"instrumentId": uid}
            reply = {"marketOrderAvailableFlag": True, "figi": figi, "instrumentUid": uid}

        elif route == "OrdersService/PostOrder":
            if fills:
                assert reconciled == ["buy-order"] and held == 1, "A sale occurred before the purchase was independently confirmed"
                side, exchange_id, change = "SELL", "sell-order", -1

            else:
                side, exchange_id, change = "BUY", "buy-order", 1

            assert body == {
                "accountId": "temporary", "instrumentId": uid, "orderType": "ORDER_TYPE_MARKET",
                "direction": f"ORDER_DIRECTION_{side}", "quantity": "1", "orderId": body["orderId"],
            }, "A market entry changed account, instrument, price type, side or size"
            reply = OrderExample("PostOrder")["PostOrderResponse"]
            reply.update(orderId=exchange_id, orderRequestId=body["orderId"], direction=body["direction"], figi=figi, instrumentUid=uid)
            fills[exchange_id] = reply
            held += change

        else:
            exchange_id = "sell-order" if reconciled else "buy-order"
            assert body == {"accountId": "temporary", "orderId": exchange_id}, "Readback targeted another exchange order"
            reply = OrderExample("GetOrderState")["OrderState"]
            reply.update(fills[exchange_id])
            reply["stages"][0]["tradeId"] = f"fill-{exchange_id}"
            if foreign:
                reply[foreign] = "foreign"
            reconciled.append(exchange_id)

        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response._content = json.dumps(reply).encode()
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    evidence = smoke.TradeEvidence()

    with smoke.TradeScope("temporary", set(), {uid: (figi, uid)}, evidence=evidence):
        if foreign:
            with pytest.raises(RuntimeError, match="instrument"):
                smoke.market_round_trip(client, instrument)
            assert calls == expected_routes[:3] and reconciled == ["buy-order"] and held == 1
            assert len(evidence.request_ids) == 1
            return

        smoke.market_round_trip(client, instrument)

    assert calls == expected_routes and reconciled == ["buy-order", "sell-order"], "Both original fills require readback"
    assert held == 0 and not client.Paused and not client._order_submission_failed, "The round trip left open exposure or a pause"
    assert len(evidence.request_ids) == 2 and not evidence.unresolved, "Mutations share a request key or lack a receipt"
    assert evidence.owned == {("orderId", key): row["orderRequestId"] for key, row in fills.items()}, "Exchange IDs lost their original request keys"


def test_ExplicitZeroRubBeforeTradingAndClosure(sandbox):
    """Accept the observed zero reservation twice while retaining all ownership checks."""

    for snapshot in sandbox.replies["GetPositions"]:
        snapshot["blocked"] = [{"currency": "rub", "units": "0", "nano": 0}]

    smoke.RunAcceptance(sandbox)
    smoke.exercise_order.assert_called_once()
    assert [body for name, body in sandbox.history if name == "CloseSandboxAccount"] == [{"accountId": "temporary"}]


@pytest.mark.parametrize("stage", [0, 1])
@pytest.mark.parametrize("change", ["absent", "null", "duplicate", "foreign", "bool", "nano", "extra", "partial"])
def test_UnverifiedReservationStopsTemporaryAccount(sandbox, stage, change):
    """No mutation may follow missing, ambiguous or nonzero reservation evidence."""

    snapshot = sandbox.replies["GetPositions"][stage]
    row = {"currency": "rub", "units": "0", "nano": 0}

    if change == "absent":
        del snapshot["blocked"]

    else:
        snapshot["blocked"] = {
            "null": None, "duplicate": [row, row], "foreign": [dict(row, currency="usd")],
            "bool": [dict(row, nano=False)], "nano": [dict(row, nano=1)],
            "extra": [dict(row, accountId="foreign")], "partial": [{"currency": "rub", "units": "0"}],
        }[change]

    with pytest.raises(RuntimeError, match="ownership unverified|Unverified sandbox holdings"):
        smoke.RunAcceptance(sandbox)

    assert smoke.exercise_order.call_count == stage
    assert not any(name.startswith(("Cancel", "CloseSandboxAccount")) for name, _ in sandbox.history)
