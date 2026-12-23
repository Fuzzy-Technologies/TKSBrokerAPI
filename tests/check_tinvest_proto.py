"""Cross-check reviewed unary service names against a local provider contracts directory."""

import json
import re
import subprocess
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path

_PACKAGE = "tinkoff.public.invest.api.contract.v1"
_ORDER_METHODS = {
    "PostOrder": ("OrdersService", "PostSandboxOrder", "orders.proto", "PostOrderRequest", "PostOrderResponse"),
    "PostOrderAsync": (
        "OrdersService", "PostSandboxOrderAsync", "orders.proto", "PostOrderAsyncRequest", "PostOrderAsyncResponse",
    ),
    "GetOrderState": ("OrdersService", "GetSandboxOrderState", "orders.proto", "GetOrderStateRequest", "OrderState"),
    "GetOrders": ("OrdersService", "GetSandboxOrders", "orders.proto", "GetOrdersRequest", "GetOrdersResponse"),
    "ReplaceOrder": ("OrdersService", "ReplaceSandboxOrder", "orders.proto", "ReplaceOrderRequest", "PostOrderResponse"),
    "CancelOrder": ("OrdersService", "CancelSandboxOrder", "orders.proto", "CancelOrderRequest", "CancelOrderResponse"),
    "CancelOrders": ("OrdersService", "CancelSandboxOrders", "orders.proto", "CancelOrdersRequest", "CancelOrdersResponse"),
    "GetOrderPrice": ("OrdersService", "GetSandboxOrderPrice", "orders.proto", "GetOrderPriceRequest", "GetOrderPriceResponse"),
    "GetMaxLots": ("OrdersService", "GetSandboxMaxLots", "orders.proto", "GetMaxLotsRequest", "GetMaxLotsResponse"),
    "PostStopOrder": ("StopOrdersService", "PostSandboxStopOrder", "stoporders.proto", "PostStopOrderRequest", "PostStopOrderResponse"),
    "GetStopOrders": ("StopOrdersService", "GetSandboxStopOrders", "stoporders.proto", "GetStopOrdersRequest", "GetStopOrdersResponse"),
    "CancelStopOrder": (
        "StopOrdersService", "CancelSandboxStopOrder", "stoporders.proto", "CancelStopOrderRequest", "CancelStopOrderResponse",
    ),
}
_INT64_FIELDS = {"quantity", "lotsRequested", "lotsExecuted", "units", "buyMaxLots", "buyMaxMarketLots", "sellMaxLots"}
_ENUM_FIELDS = {
    "direction", "executionReportStatus", "orderType", "timeInForce", "priceType", "orderIdType",
    "expirationType", "stopOrderType", "status",
}
_TIMESTAMP_FIELDS = {"time", "orderDate", "executionTime", "createDate"}


def UnarySignatures(contracts: Path) -> dict[str, tuple[str, str]]:
    """Collect unary declarations and message types in the v1 package."""

    routes = {}

    for path in contracts.glob("*.proto"):
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)

        if not re.search(r"\bpackage\s+tinkoff\.public\.invest\.api\.contract\.v1\s*;", source):
            continue

        for service in re.split(r"\bservice\s+", source)[1:]:
            name, _ = service.split("{", 1)
            unary = r"\brpc\s+(\w+)\s*\(\s*([.\w]+)\s*\)\s*returns\s*\(\s*([.\w]+)\s*\)"
            routes.update({f"{name.strip()}/{method}": (request, response) for method, request, response in re.findall(unary, service)})

    return routes


def _OrderField(key: str, value: object) -> str:
    """Convert one canonical REST field for validation by protoc."""

    name = re.sub(r"(?<!^)([A-Z])", r"_\1", key).lower()

    if isinstance(value, dict):
        return f"{name} {{ {_OrderText(value)} }}"

    if key in _INT64_FIELDS:
        if not isinstance(value, str) or not re.fullmatch(r"-?(0|[1-9][0-9]*)", value):
            raise ValueError(f"{key} must be a REST int64 string")

        return f"{name}: {value}"

    if key in _ENUM_FIELDS:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z_0-9]*", value):
            raise ValueError(f"{key} must be a symbolic enum")

        return f"{name}: {value}"

    if key in _TIMESTAMP_FIELDS:
        match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", value) if isinstance(value, str) else None

        if match is None:
            raise ValueError(f"{key} must be a UTC timestamp")

        delta = datetime.fromisoformat(match[1] + "Z") - datetime(1970, 1, 1, tzinfo=UTC)
        seconds = delta.days * 86400 + delta.seconds
        nanos = int((match[2] or "0").ljust(9, "0"))

        return f"{name} {{ seconds: {seconds} nanos: {nanos} }}"

    return f"{name}: {json.dumps(value)}"


def _OrderText(fields: dict[str, object]) -> str:
    """Map the order fixtures' REST objects and repeated fields to textproto."""

    lines = []

    for key, value in fields.items():
        if value == []:
            raise ValueError(f"Omit empty repeated field {key} so protoc can check every fixture field")

        lines.extend(_OrderField(key, item) for item in (value if isinstance(value, list) else [value]))

    return " ".join(lines)


def CheckOrderFixtures(contracts: Path, compiler: str, includes: list[Path]) -> None:
    """Ask the provider's protobuf schema to encode the positive order examples."""

    fixtures = sorted(Path(__file__).with_name("fixtures").glob("orders_*.json"))
    methods = {path.stem.removeprefix("orders_").partition("_")[0] for path in fixtures}
    signatures = UnarySignatures(contracts)

    if methods != _ORDER_METHODS.keys():
        raise ValueError(f"Unexpected or missing order fixtures: {sorted(methods ^ _ORDER_METHODS.keys())}")

    for path in fixtures:
        fixture = path.stem.removeprefix("orders_")
        rpc = fixture.partition("_")[0]
        service, sandbox_rpc, source, request, response = _ORDER_METHODS[rpc]
        examples = json.loads(path.read_text(encoding="utf-8"))

        for route in (f"{service}/{rpc}", f"SandboxService/{sandbox_rpc}"):
            if signatures.get(route) != (request, response):
                raise ValueError(f"Unexpected request/response declaration for {route}: {signatures.get(route)}")

        if set(examples) != {request, response}:
            raise ValueError(f"incomplete order example in {path.name}")

        for message, fields in examples.items():
            subprocess.run(
                [compiler, "--experimental_allow_proto3_optional", f"-I{contracts.resolve()}",
                 *(f"-I{folder.resolve()}" for folder in includes),
                 f"--encode={_PACKAGE}.{message}", source],
                input=_OrderText(fields).encode(), stdout=subprocess.DEVNULL, check=True,
            )
            print(f"Confirmed {fixture} {message} against {source}")


def Main() -> None:
    """Fail if any documented route is missing from the supplied local snapshot."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("contracts", type=Path)
    parser.add_argument("--protoc", help="also check the order fixtures with this local protobuf compiler")
    parser.add_argument("-I", dest="includes", type=Path, action="append", default=[], help="protobuf import root")
    args = parser.parse_args()
    matrix = Path(__file__).with_name("tinvest-compatibility.md").read_text(encoding="utf-8")
    reviewed = set(re.findall(r"^\| \[(\w+Service/\w+)\]", matrix, re.MULTILINE))

    if not reviewed:
        parser.error("Empty RPC matrix")

    missing = reviewed - UnarySignatures(args.contracts).keys()

    if missing:
        parser.error(f"Missing unary RPCs in {args.contracts}: {sorted(missing)}")

    print(f"Confirmed {len(reviewed)} reviewed unary RPC names in {args.contracts}")

    if args.protoc:
        CheckOrderFixtures(args.contracts, args.protoc, args.includes)


if __name__ == "__main__":
    Main()
