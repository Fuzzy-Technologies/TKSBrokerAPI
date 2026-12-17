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
DIGESTS = {
    "sandbox.proto": PINNED_SCHEMA_SHA256,
    "google/api/field_behavior.proto": "377ef45acf115d44c52e6d6eb83438d71aae7657bad616e7f98e2722e104bdd3",
    "common.proto": "93cc988a3bb60315d17038ae2f498d6add4c23a9885187612acb927a392dd5b6",
    "operations.proto": "6ed74bbc8ce46bdbfe53dd4498f05b89053bd393f8113fde95b803b5bbf4ed3d",
    "orders.proto": "ed04bbffc26a018eca86106c40e7ecda4d20eb5e5f66ededcce95a46dadbb2b8",
    "stoporders.proto": "86f4faa3cd61dd33a2e2c3e515579797758e9e44716a96a7e01c86e2cedbd95f",
    "users.proto": "082671c4f65f0f322d0d5a8d3cabe35ba3d5ed51b25002f59a2641b5564dd69f",
}
MESSAGES = {
    "OpenSandboxAccountRequest": b'name: "QA"',
    "OpenSandboxAccountResponse": b'account_id: "sandbox-a"',
    "CloseSandboxAccountRequest": b'account_id: "sandbox-a"',
    "CloseSandboxAccountResponse": b"",
    "SandboxPayInRequest": b'account_id: "sandbox-a" amount { currency: "rub" units: 2500 nano: 500000000 }',
    "SandboxPayInResponse": b'balance { currency: "rub" units: 102500 nano: 500000000 }',
    "CancelOrdersRequest": (
        b'account_id: "sandbox-a" idempotency_key: "70232c66-d570-4bf8-ac09-00aa7f753c39" '
        b'instrument_ids: "TEST_TQBR" direction: ORDER_DIRECTION_BUY '
        b'order_id: "1c0c3f49-b40f-4d03-bbc4-b025937c6e19" order_id_type: ORDER_ID_TYPE_REQUEST'
    ),
    "CancelOrdersResponse": b'order_request_id: "70232c66-d570-4bf8-ac09-00aa7f753c39"',
    "PostOrderAsyncResponse": (
        b'order_request_id: "70232c66-d570-4bf8-ac09-00aa7f753c39" '
        b'execution_report_status: EXECUTION_REPORT_STATUS_NEW'
    ),
}


def CheckAsyncFields(source: str) -> None:
    """Check annotations independently of proto3 encoding, which permits omitted scalar values."""

    text = re.sub(r"//[^\n]*", "", source)
    message = re.search(r"\bmessage\s+PostOrderAsyncResponse\s*\{([^}]*)\}", text)

    if message is None:
        raise ValueError("Missing PostOrderAsyncResponse")

    fields = re.sub(r"\s+", "", message.group(1)).split(";")
    expected = {
        "stringorder_request_id=1[(google.api.field_behavior)=REQUIRED]",
        "OrderExecutionReportStatusexecution_report_status=2[(google.api.field_behavior)=REQUIRED]",
        "optionalstringtrade_intent_id=3",
    }

    if {entry for entry in fields if entry} != expected:
        raise ValueError("Review the pinned asynchronous key, status and optional intent before accepting the response")


def CheckSnapshot(root: Path) -> None:
    """Reject changed signatures, byte drift and new provider claims before compilation."""

    raw = (root / "sandbox.proto").read_bytes()
    pattern = r"^\s*rpc\s+(\w+)\s*\(\s*(\w+)\s*\)\s*returns\s*\(\s*(\w+)\s*\)"
    observed = re.findall(pattern, raw.decode("utf-8"), flags=re.MULTILINE)
    pinned = [(m.name, m.request, m.response) for m in SANDBOX_METHODS]

    if len(pinned) != 21 or sorted(observed) != sorted(pinned):
        raise ValueError(
            f"SandboxService signature drift ({len(observed)} RPCs), review {sorted(set(observed) ^ set(pinned))}. "
            "Check the provider release before updating the snapshot."
        )

    for name, digest in DIGESTS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name} SHA-256 mismatch. Verify the pinned revision and raw line endings.")

    CheckAsyncFields((root / "orders.proto").read_text(encoding="utf-8"))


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
        ("CancelOrdersRequest", b'order_request_id: "wrong"', b"order_request_id"),
        ("CancelOrdersResponse", b'idempotency_key: "wrong"', b"idempotency_key"),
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

    print("21 RPC signatures, 9 round trips, 4 invalid messages rejected. Async field annotations verified.")


if __name__ == "__main__":
    Main()
