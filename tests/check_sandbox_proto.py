"""Check a local T-Invest v1 snapshot offline with python -m tests.check_sandbox_proto."""

import hashlib
import re
import subprocess
from argparse import ArgumentParser
from pathlib import Path

from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    PINNED_SCHEMA_SHA256,
    SANDBOX_METHODS,
)

PACKAGE = "tinkoff.public.invest.api.contract.v1"
COMMON_SHA256 = "2eb887eb9001aa6ece1ed2d61ea7384d342dc88e2fabec37390d338f386d94f9"
MESSAGES = {
    "OpenSandboxAccountRequest": b'name: "QA"',
    "OpenSandboxAccountResponse": b'account_id: "sandbox-a"',
    "CloseSandboxAccountRequest": b'account_id: "sandbox-a"',
    "CloseSandboxAccountResponse": b"",
    "SandboxPayInRequest": b'account_id: "sandbox-a" amount { currency: "rub" units: 2500 nano: 500000000 }',
    "SandboxPayInResponse": b'balance { currency: "rub" units: 102500 nano: 500000000 }',
}


def CheckSnapshot(root: Path) -> None:
    """Reject changed signatures, byte drift and new provider claims before compilation."""

    raw = (root / "sandbox.proto").read_bytes()
    pattern = r"^\s*rpc\s+(\w+)\s*\(\s*(\w+)\s*\)\s*returns\s*\(\s*(\w+)\s*\)"
    observed = re.findall(pattern, raw.decode("utf-8"), flags=re.MULTILINE)
    pinned = [(m.name, m.request, m.response) for m in SANDBOX_METHODS if m.evidence == "proto"]

    if len(pinned) != 20 or sorted(observed) != sorted(pinned):
        raise ValueError(
            f"SandboxService signature drift ({len(observed)} RPCs), review {sorted(set(observed) ^ set(pinned))}. "
            "CancelSandboxOrders stays blocked pending review."
        )

    for name, data, digest in (
        ("sandbox.proto", raw, PINNED_SCHEMA_SHA256),
        ("common.proto", (root / "common.proto").read_bytes(), COMMON_SHA256),
    ):
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{name} SHA-256 mismatch. Verify the pinned revision and raw line endings.")


def CheckMessages(root: Path, protoc: str) -> None:
    """Use protobuf text and wire formats, independently of the REST JSON validator."""

    command = [protoc, "-I", str(root), "--experimental_allow_proto3_optional", str(root / "sandbox.proto")]

    for name, sample in MESSAGES.items():
        wire = subprocess.run(
            [*command, f"--encode={PACKAGE}.{name}"], input=sample, stdout=subprocess.PIPE, check=True
        ).stdout
        decoded = subprocess.run(
            [*command, f"--decode={PACKAGE}.{name}"], input=wire, stdout=subprocess.PIPE, check=True
        ).stdout

        if decoded.split() != sample.split():
            raise ValueError(f"Unexpected protobuf round trip for {name}")

    for name, invalid, marker in (
        ("CloseSandboxAccountResponse", b'account_id: "sandbox-a"', b"account_id"),
        ("SandboxPayInRequest", b'amount { currency: "rub" units: 9223372036854775808 }', b"out of range"),
    ):
        result = subprocess.run(
            [*command, f"--encode={PACKAGE}.{name}"], input=invalid, capture_output=True, check=False
        )

        if result.returncode != 1 or marker not in result.stderr.lower():
            raise ValueError(f"Expected protoc to reject malformed {name}")


def Main() -> None:
    """Run the optional local check with provider and Google imports under one root."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("contracts", type=Path)
    parser.add_argument("--protoc", default="protoc")
    args = parser.parse_args()

    try:
        CheckSnapshot(args.contracts)
        CheckMessages(args.contracts, args.protoc)

    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))

    print("20 RPC signatures, 6 lifecycle round trips, 2 invalid messages rejected. CancelSandboxOrders blocked.")


if __name__ == "__main__":
    Main()
