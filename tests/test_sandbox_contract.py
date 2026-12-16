"""Pin the 21-row SandboxService boundary and validate owned lifecycle messages offline."""

import hashlib
import re
from pathlib import Path

import pytest

from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    PINNED_SCHEMA_REVISION,
    PINNED_SCHEMA_SHA256,
    SANDBOX_HOST,
    SANDBOX_METHODS,
    SandboxContract,
    SandboxMethod,
    ValidateSandboxLifecycleMessage,
)

PROTO = Path(__file__).with_name("fixtures") / "tinvest_sandbox_1_43.proto"
MATRIX = Path(__file__).with_name("tinvest-sandbox-contract.md")


def _ProtoMethods() -> dict[str, tuple[str, str]]:
    """Read unary signatures from the exact pinned provider artifact."""

    source = PROTO.read_text(encoding="utf-8")
    pattern = r"\brpc\s+(\w+)\s*\(\s*(\w+)\s*\)\s*returns\s*\(\s*(\w+)\s*\)"

    return {
        name: (request, response)
        for name, request, response in re.findall(pattern, source)
    }


def test_PinnedProviderInventory() -> None:
    """Fail on an unreviewed provider addition, removal or changed message type."""

    raw = PROTO.read_bytes()
    assert PINNED_SCHEMA_REVISION == "3eaf23a25f598fe483c913184acdbd9132bc68d2"
    assert hashlib.sha256(raw).hexdigest() == PINNED_SCHEMA_SHA256
    proto = _ProtoMethods()
    reviewed = {
        method.name: (method.request, method.response) for method in SANDBOX_METHODS
    }
    assert len(proto) == 20 and len(reviewed) == 21
    assert set(reviewed) - set(proto) == {"CancelSandboxOrders"}
    assert {name: reviewed[name] for name in proto} == proto
    assert reviewed["CancelSandboxOrders"] == (
        "CancelOrdersRequest",
        "CancelOrdersResponse",
    )


def test_ReviewedDispatchPolicy() -> None:
    """Keep every method on the sandbox host with an owner and fail-closed replay policy."""

    assert SANDBOX_HOST == "https://sandbox-invest-public-api.tbank.ru/rest"
    assert len({method.name for method in SANDBOX_METHODS}) == 21
    assert {method.owner for method in SANDBOX_METHODS} == {474, 475, 476, 477, 478}
    assert all(not method.retry_safe for method in SANDBOX_METHODS if method.mutates)
    portal_only = [
        method for method in SANDBOX_METHODS if method.evidence == "portal-only"
    ]
    assert [method.name for method in portal_only] == ["CancelSandboxOrders"]


def test_DocumentedCoverageHasNoUnownedGap() -> None:
    """Require one complete documented row for every reviewed contract method."""

    rows = {}

    for line in MATRIX.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `"):
            continue

        columns = [column.strip() for column in line.split("|")[1:-1]]
        name = columns[0].strip("`")
        assert len(columns) == 7 and all(columns), line
        assert name not in rows, f"Duplicate SandboxService row: {name}"
        assert (
            "https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/" in columns[-1]
        )
        rows[name] = columns

    assert set(rows) == {method.name for method in SANDBOX_METHODS}
    assert "Blocked" in rows["CancelSandboxOrders"][2]


def test_LifecycleSchemaAcceptsDistinctAbsentAndZero() -> None:
    """Accept reviewed shapes while preserving optional names, zero balance and explicit identity."""

    ValidateSandboxLifecycleMessage("OpenSandboxAccount", {})
    ValidateSandboxLifecycleMessage("OpenSandboxAccount", {"name": "QA portfolio"})
    ValidateSandboxLifecycleMessage(
        "OpenSandboxAccount", {"accountId": "sandbox-a"}, response=True
    )
    ValidateSandboxLifecycleMessage(
        "CloseSandboxAccount", {"accountId": "sandbox-a"}, account_id="sandbox-a"
    )
    ValidateSandboxLifecycleMessage("CloseSandboxAccount", {}, response=True)
    ValidateSandboxLifecycleMessage(
        "SandboxPayIn",
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "2500", "nano": 500_000_000},
        },
        account_id="sandbox-a",
    )
    ValidateSandboxLifecycleMessage(
        "SandboxPayIn",
        {"balance": {"currency": "RUB", "units": "0", "nano": 0}},
        response=True,
    )
    ValidateSandboxLifecycleMessage(
        "SandboxPayIn",
        {"balance": {"currency": "RUB", "units": "-1", "nano": -500_000_000}},
        response=True,
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"accountId": "sandbox-a"},
        {"amount": {"currency": "rub", "units": "1", "nano": 0}},
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "0", "nano": 0},
        },
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "usd", "units": "1", "nano": 0},
        },
        {"accountId": "sandbox-a", "amount": {"currency": "rub", "units": "1"}},
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "1", "nano": True},
        },
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "1", "nano": -1},
        },
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "30000001", "nano": 0},
        },
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "NaN", "nano": 0},
        },
        {
            "accountId": "sandbox-a",
            "amount": {"currency": "rub", "units": "01", "nano": 0},
        },
    ],
)
def test_PayInRejectsMalformedOrUnsafePayload(payload: dict[str, object]) -> None:
    """Reject absent, zero, unsupported, excessive and malformed amounts before dispatch."""

    with pytest.raises((TypeError, ValueError)):
        ValidateSandboxLifecycleMessage("SandboxPayIn", payload, account_id="sandbox-a")


def test_IdentityAndPortalDiscrepancyFailClosed() -> None:
    """Reject a foreign ID, unreviewed route and the portal-only bulk method without I/O."""

    with pytest.raises(ValueError, match="conflicts"):
        ValidateSandboxLifecycleMessage(
            "SandboxPayIn",
            {
                "accountId": "sandbox-b",
                "amount": {"currency": "rub", "units": "1", "nano": 0},
            },
            account_id="sandbox-a",
        )

    with pytest.raises(ValueError, match="verified account"):
        ValidateSandboxLifecycleMessage(
            "SandboxPayIn",
            {
                "accountId": "sandbox-a",
                "amount": {"currency": "rub", "units": "1", "nano": 0},
            },
        )

    with pytest.raises(ValueError, match="verified account"):
        ValidateSandboxLifecycleMessage(
            "CloseSandboxAccount", {"accountId": "sandbox-a"}
        )

    with pytest.raises(ValueError, match="portal-only"):
        ValidateSandboxLifecycleMessage("CancelSandboxOrders", {})

    with pytest.raises(ValueError, match="Unreviewed"):
        SandboxContract("ResetSandboxAccount")


def test_ContractObjectsRejectUnsafeClaims() -> None:
    """Prevent a mutation from becoming replayable through a malformed inventory row."""

    with pytest.raises(ValueError, match="safe to replay"):
        SandboxMethod("Mutate", "Request", "Response", True, True, 473)

    with pytest.raises(TypeError, match="string"):
        SandboxContract(1)  # type: ignore[arg-type]
