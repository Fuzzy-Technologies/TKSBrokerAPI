"""Check the maintained REST inventory against the installed package without a broker."""

import ast
import json
import re
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker

PREFIX = "/tinkoff.public.invest.api.contract.v1."
MATRIX = Path(__file__).with_name("tinvest-compatibility.md")
SANDBOX_MATRIX = Path(__file__).with_name("tinvest-sandbox-contract.md")


def Matrix() -> dict[str, str]:
    """Require one reviewed row and its corresponding official REST reference per RPC."""

    rows = {}

    for line in MATRIX.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ["):
            continue

        link, status, contract = (column.strip() for column in line.split("|")[1:-1])
        route = link.split("]")[0][1:]
        slug = re.sub(r"(?<=[a-z])(?=[A-Z])", "-", route).replace("/", "-").lower()
        assert link == f"[{route}](https://developer.tbank.ru/invest/api/{slug})", line
        assert status in {"Matched", "Partial", "Blocked", "Deprecated", "Smoke", "Recovery", "Adapter"}, line
        assert route not in rows and contract, f"Duplicate or empty entry for {route}"
        rows[route] = status

    return rows


def RuntimeRoutes(source: str) -> set[str]:
    """Resolve literal REST paths and the guarded catalogue expansion. Reject opaque sends."""

    routes = set()
    tree = ast.parse(source)
    paths = sends = dispatches = 0
    wrappers = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_DispatchOrder"]
    assert len(wrappers) <= 1, "Ambiguous order dispatch"

    def Calls(node: ast.AST, name: str) -> bool:
        """Identify a transport call or a call to the shared order dispatcher."""

        return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name

    if wrappers:
        forwarded = [node for node in ast.walk(wrappers[0]) if Calls(node, "SendAPIRequest")]
        assert len(forwarded) == 1 and ast.unparse(forwarded[0].args[0]) == "url", "Review order URL forwarding"

    for node in ast.walk(tree):
        if Calls(node, "_DispatchOrder"):
            assert wrappers and len(node.args) == 4, "Review order dispatch"
            dispatches += 1

        if Calls(node, "SendAPIRequest"):
            sends += 1
            assert any(arg.arg == "reqType" and ast.literal_eval(arg.value) == "POST" for arg in node.keywords), (
                f"Review REST verb at line {node.lineno}"
            )

        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue

        if re.fullmatch(r"[A-Za-z]+Service/\w+", node.value):
            # Connector adapters keep complete route names in environment-specific maps.
            routes.add(node.value)

        if not node.value.startswith(PREFIX) or node.value == PREFIX:
            continue

        paths += 1
        route = node.value.removeprefix(PREFIX)

        if route == "InstrumentsService/{}":
            routes.update(route.format(kind) for kind in broker.TKS_INSTRUMENTS)

        else:
            assert re.fullmatch(r"[A-Za-z]+Service/\w+", route), f"Resolve dynamic REST path {route}"
            routes.add(route)

    if wrappers:
        assert dispatches, "Unused order transport"
        sends += dispatches - 1  # Count each caller in place of the single forwarded send.

    assert sends == paths, f"Review {sends} transport calls and {paths} RPC paths"

    return routes


def test_CompatibilityInventory():
    """Compare installed runtime RPCs with the matrix, including optional connector features."""

    runtime = set()
    package = Path(broker.__file__).parent

    for path in package.rglob("*.py"):
        runtime.update(RuntimeRoutes(path.read_text(encoding="utf-8")))

    rows = Matrix()
    expected = {route for route, status in rows.items() if status not in {"Smoke", "Recovery", "Adapter"}}

    if hasattr(broker.TinkoffBrokerServer, "ReconcileOrder"):
        expected.add("OrdersService/GetOrderState")

    if (package / "connectors/tinvest/portfolio.py").is_file():
        expected.add("SandboxService/GetSandboxPortfolio")

    if (package / "connectors/tinvest/bonds.py").is_file():
        expected.update({"InstrumentsService/BondBy", "InstrumentsService/GetAssetBy"})

    option_route = "InstrumentsService/OptionBy"
    assert rows.get(option_route) == "Adapter", f"Keep the optional {option_route} contract in {MATRIX.name}"

    if (package / "connectors/tinvest/options.py").is_file():
        expected.add(option_route)

    if (package / "connectors/tinvest/sandbox_accounts.py").is_file():
        expected.add("SandboxService/OpenSandboxAccount")

    if (package / "connectors/tinvest/reads.py").is_file():
        expected.update({
            "OperationsService/GetOperationsByCursor",
            "OrdersService/GetMaxLots",
            "OrdersService/GetOrderPrice",
            "SandboxService/GetSandboxMaxLots",
            "SandboxService/GetSandboxOperations",
            "SandboxService/GetSandboxOperationsByCursor",
            "SandboxService/GetSandboxOrderPrice",
            "SandboxService/GetSandboxPositions",
            "SandboxService/GetSandboxWithdrawLimits",
        })

    if (package / "connectors/tinvest/sandbox_pay_in.py").is_file():
        expected.update({"SandboxService/SandboxPayIn", "SandboxService/GetSandboxPositions"})

    if (package / "connectors/tinvest/sandbox_close.py").is_file():
        expected.add("SandboxService/CloseSandboxAccount")

    if (package / "connectors/tinvest/order_replacement.py").is_file():
        expected.update({
            "SandboxService/CancelSandboxOrder",
            "SandboxService/GetSandboxOrderState",
            "SandboxService/PostSandboxOrder",
        })

    assert runtime == expected, f"Update {MATRIX.name} for the installed client's RPCs"
    summary = re.findall(
        r"for a total of (\d+) package RPCs\.",
        MATRIX.read_text(encoding="utf-8"),
    )
    assert summary == [str(len(runtime))], f"Update the package RPC total in {MATRIX.name}"


def test_SandboxHelperInventory():
    """Inspect helper source in a checkout without importing or executing it."""

    helper = MATRIX.with_name("sandbox_trade_smoke.py")

    if not helper.is_file():
        root = MATRIX.parent.parent
        assert not (root / ".git").exists() and not (root / ".github/workflows").exists(), (
            f"Missing sandbox helper in checkout: {helper}"
        )
        pytest.skip("Offline wheel staging excludes sandbox scripts. Run this inventory check in the source checkout.")

    smoke = set()

    for node in ast.walk(ast.parse(helper.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "rpc":
            smoke.add(ast.literal_eval(node.args[1]))

    rows = Matrix()
    required = {route for route, status in rows.items() if status in {"Smoke", "Recovery"}}
    required.update({
        "SandboxService/OpenSandboxAccount", "SandboxService/SandboxPayIn", "SandboxService/CloseSandboxAccount",
    })
    assert required <= smoke <= rows.keys(), f"Review sandbox RPCs in {MATRIX.name}"


def test_SandboxContractIndex() -> None:
    """Keep the complete sandbox review linked from the established compatibility matrix."""

    overview = MATRIX.read_text(encoding="utf-8")
    contract = SANDBOX_MATRIX.read_text(encoding="utf-8")
    assert f"[21-row SandboxService contract]({SANDBOX_MATRIX.name})" in overview
    assert "ru.tinkoff.piapi:java-sdk-grpc-contract:1.55" in overview
    assert contract.count("\n| `") == 21
    assert "CancelSandboxOrders` | `CancelOrdersRequest` → `CancelOrdersResponse` | Shared `TInvest.CancelOrders`" in contract


def test_BondWireUnits(tmp_path, monkeypatch):
    """Use method-specific caller units. Read the resulting fill and stop without a network."""

    monkeypatch.chdir(tmp_path)
    cash = {"units": "780", "nano": 0}
    points = {"units": "97", "nano": 500_000_000}
    bond = {
        "ticker": "BOND", "figi": "TEST-BOND", "type": "Bonds", "currency": "rub", "lot": 1,
        "nominal": {"units": "800", "nano": 0, "currency": "rub"}, "step": 0.01,
        "minPriceIncrement": {"units": "0", "nano": 10_000_000},
    }
    cache = tmp_path / "catalogue.json"
    cache.write_text(json.dumps({"Bonds": {"BOND": bond}}), encoding="utf-8")
    calls = []
    replies = {
        "OrdersService/PostOrder": {
            "orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
            "initialSecurityPrice": dict(cash, currency="rub"), "aciValue": {"currency": "rub", "units": "3", "nano": 0},
        },
        "StopOrdersService/PostStopOrder": {"stopOrderId": "stop-id"},
        "StopOrdersService/GetStopOrders": {
            "stopOrders": [{"stopOrderId": "stop-id", "price": dict(cash, currency="rub"), "stopPrice": dict(cash, currency="rub")}],
        },
        "OrdersService/GetOrderState": {
            "orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
            "stages": [{"price": dict(points, currency="rub"), "quantity": "1", "tradeId": "trade"}],
            "executedOrderPrice": {"currency": "rub", "units": "783", "nano": 0},
        },
    }

    def Send(session, request, **kwargs):
        """Record prepared JSON and respond with deterministic broker-shaped data."""

        url = urlsplit(request.url)
        route = url.path.removeprefix("/rest" + PREFIX)
        calls.append((request.method, url.hostname, route, json.loads(request.body)))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(replies[route]).encode()

        return response

    monkeypatch.setattr(requests.Session, "send", Send)
    client = broker.TinkoffBrokerServer(token="fixture", accountId="test", defaultCache=str(cache), sandbox=True)
    client.ticker = "BOND"
    client.retry = 0
    monkeypatch.setattr(client, "SearchByTicker", lambda **kwargs: bond)
    receipt = client.BuyLimit(lots=1, targetPrice=780.0)
    client.SellStop(lots=1, targetPrice=97.5, limitPrice=97.5, stopType="Limit")
    listed, = client.RequestStopOrders()
    state = client.SendAPIRequest(
        client.server + PREFIX + "OrdersService/GetOrderState", reqType="POST",
        _internalBody={"orderId": receipt["orderId"], "accountId": client.accountId},
    )
    assert [route for _, _, route, _ in calls] == list(replies)
    assert all(verb == "POST" and host == "sandbox-invest-public-api.tbank.ru" for verb, host, _, _ in calls)
    limit, stop, _, readback = [body for _, _, _, body in calls]
    assert limit["quantity"] == stop["quantity"] == "1"
    assert limit["price"] == cash
    assert stop["price"] == stop["stopPrice"] == points
    assert limit.get("priceType", "PRICE_TYPE_CURRENCY") == "PRICE_TYPE_CURRENCY"
    assert stop.get("priceType", "PRICE_TYPE_POINT") == "PRICE_TYPE_POINT"
    assert readback["orderId"] == state["orderId"] != limit["orderId"]
    assert listed["price"] == listed["stopPrice"] == receipt["initialSecurityPrice"]
    stage, = state["stages"]
    quote = Decimal(stage["price"]["units"]) + Decimal(stage["price"]["nano"]) / 10**9
    clean = quote * Decimal(bond["nominal"]["units"]) / 100
    assert clean == Decimal(limit["price"]["units"]) == 780
    assert clean + Decimal(receipt["aciValue"]["units"]) == Decimal(state["executedOrderPrice"]["units"])
