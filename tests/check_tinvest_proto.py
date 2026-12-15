"""Cross-check reviewed unary service names against a local provider contracts directory."""

import re
from argparse import ArgumentParser
from pathlib import Path


def UnaryRoutes(contracts: Path) -> set[str]:
    """Collect unary declarations in the v1 package, ignoring comments and stream methods."""

    routes = set()

    for path in contracts.glob("*.proto"):
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)

        if not re.search(r"\bpackage\s+tinkoff\.public\.invest\.api\.contract\.v1\s*;", source):
            continue

        for service in re.split(r"\bservice\s+", source)[1:]:
            name = service.split("{", 1)[0].strip()
            unary = r"\brpc\s+(\w+)\s*\(\s*[.\w]+\s*\)\s*returns\s*\(\s*[.\w]+\s*\)"
            routes.update(f"{name}/{method}" for method in re.findall(unary, service))

    return routes


def Main() -> None:
    """Fail if any documented route is missing from the supplied local snapshot."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("contracts", type=Path)
    args = parser.parse_args()
    matrix = Path(__file__).with_name("tinvest-compatibility.md").read_text(encoding="utf-8")
    reviewed = set(re.findall(r"^\| \[(\w+Service/\w+)\]", matrix, re.MULTILINE))

    if not reviewed:
        parser.error("Empty RPC matrix")

    missing = reviewed - UnaryRoutes(args.contracts)

    if missing:
        parser.error(f"Missing unary RPCs in {args.contracts}: {sorted(missing)}")

    print(f"Confirmed {len(reviewed)} reviewed unary RPC names in {args.contracts}")


if __name__ == "__main__":
    Main()
