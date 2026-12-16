"""Cross-check reviewed unary service names against a local provider contracts directory."""

import json
import re
import subprocess
from argparse import ArgumentParser
from pathlib import Path


def UnaryRoutes(contracts: Path) -> set[str]:
    """Collect unary declarations in the v1 package, ignoring comments and stream methods."""

    routes: set[str] = set()

    for path in contracts.glob("*.proto"):
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)

        if not re.search(r"\bpackage\s+tinkoff\.public\.invest\.api\.contract\.v1\s*;", source):
            continue

        for service in re.split(r"\bservice\s+", source)[1:]:
            name = service.split("{", 1)[0].strip()
            unary = r"\brpc\s+(\w+)\s*\(\s*[.\w]+\s*\)\s*returns\s*\(\s*[.\w]+\s*\)"
            routes.update(f"{name}/{method}" for method in re.findall(unary, service))

    return routes


def _OrderText(fields: dict[str, object]) -> str:
    """Map the order fixtures' REST scalars to textproto without consulting the connector."""

    lines = []

    for key, value in fields.items():
        name = re.sub(r"(?<!^)([A-Z])", r"_\1", key).lower()

        if isinstance(value, dict):
            lines.append(f"{name} {{ {_OrderText(value)} }}")

        elif key in ("quantity", "lotsRequested", "lotsExecuted", "units"):
            if not isinstance(value, str) or not re.fullmatch(r"-?(0|[1-9][0-9]*)", value):
                raise ValueError(f"{key} must be a REST int64 string")

            lines.append(f"{name}: {value}")

        elif key in ("direction", "executionReportStatus", "orderType", "timeInForce", "priceType"):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z_0-9]*", value):
                raise ValueError(f"{key} must be a symbolic enum")

            lines.append(f"{name}: {value}")

        else:
            lines.append(f"{name}: {json.dumps(value)}")

    return " ".join(lines)


def CheckOrderFixtures(contracts: Path, compiler: str, includes: list[Path]) -> None:
    """Ask the provider's protobuf schema to encode the positive order examples."""

    files = sorted(Path(__file__).with_name("fixtures").glob("orders_*.json"))

    if not files:
        raise ValueError("no order contract fixtures found")

    for path in files:
        rpc = path.stem.removeprefix("orders_")
        examples = json.loads(path.read_text(encoding="utf-8"))

        if set(examples) != {rpc + "Request", rpc + "Response"}:
            raise ValueError(f"incomplete order example in {path.name}")

        for message, fields in examples.items():
            subprocess.run(
                [compiler, "--experimental_allow_proto3_optional", f"-I{contracts.resolve()}",
                 *(f"-I{folder.resolve()}" for folder in includes),
                 f"--encode=tinkoff.public.invest.api.contract.v1.{message}", "orders.proto"],
                input=_OrderText(fields).encode(), stdout=subprocess.DEVNULL, check=True,
            )
            print(f"Confirmed {message} against orders.proto")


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

    missing = reviewed - UnaryRoutes(args.contracts)

    if missing:
        parser.error(f"Missing unary RPCs in {args.contracts}: {sorted(missing)}")

    print(f"Confirmed {len(reviewed)} reviewed unary RPC names in {args.contracts}")

    if args.protoc:
        CheckOrderFixtures(args.contracts, args.protoc, args.includes)


if __name__ == "__main__":
    Main()
