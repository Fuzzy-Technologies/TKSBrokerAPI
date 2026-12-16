"""Pin the 21-row SandboxService boundary and validate owned lifecycle messages offline."""

import hashlib
import re
from decimal import Inexact, Rounded, localcontext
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
from tksbrokerapi.retry import READ_METHODS

PROTO = Path(__file__).with_name("fixtures") / "tinvest_sandbox_1_55.proto"
MATRIX = Path(__file__).with_name("tinvest-sandbox-contract.md")


def _ProtoMethods() -> dict[str, tuple[str, str]]:
    """Read unary signatures from the exact pinned provider artifact."""

    source = PROTO.read_text(encoding="utf-8")
    pattern = r"\brpc\s+(\w+)\s*\(\s*(\w+)\s*\)\s*returns\s*\(\s*(\w+)\s*\)"

    signatures = re.findall(pattern, source)
    methods = {name: (request, response) for name, request, response in signatures}
    assert len(signatures) == len(methods), "Pinned SandboxService RPCs must be unique"

    return methods


def test_PinnedProviderInventory() -> None:
    """Fail on an unreviewed provider addition, removal or changed message type."""

    raw = PROTO.read_bytes()
    assert PINNED_SCHEMA_REVISION == "ru.tinkoff.piapi:java-sdk-grpc-contract:1.55"
    expected = "533a3e20ebb1f126a2b0e99879640d49497b0a8fc0a9cac8ee45b9cd1571fdb3"
    assert PINNED_SCHEMA_SHA256 == expected, "Review changes to the provider artifact independently"
    assert hashlib.sha256(raw).hexdigest() == expected, "Verify raw provider bytes including checkout line endings"
    proto = _ProtoMethods()
    reviewed = {
        method.name: (method.request, method.response) for method in SANDBOX_METHODS
    }
    assert len(proto) == 21
    assert reviewed == proto
    assert all(method.evidence == "proto" for method in SANDBOX_METHODS)
    assert reviewed["CancelSandboxOrders"] == (
        "CancelOrdersRequest",
        "CancelOrdersResponse",
    )


def test_ReviewedDispatchPolicy() -> None:
    """Keep every method on the sandbox host with an owner and fail-closed replay policy."""

    assert SANDBOX_HOST == "https://sandbox-invest-public-api.tbank.ru/rest"
    names = {method.name for method in SANDBOX_METHODS}
    assert len(SANDBOX_METHODS) == len(names) == 21, "Expected exactly 21 unique reviewed sandbox operations"
    assert {method.owner for method in SANDBOX_METHODS} == {474, 475, 476, 477, 478}
    assert all(not method.retry_safe for method in SANDBOX_METHODS if method.mutates)
    bulk = SandboxContract("CancelSandboxOrders")
    assert bulk.owner == 478 and bulk.mutates and not bulk.retry_safe


def test_RetryPolicyMatchesReviewedReads() -> None:
    """Keep automatic transport retries limited to reviewed read-only routes."""

    reads = {method.name for method in SANDBOX_METHODS if not method.mutates}
    safe = {method.name for method in SANDBOX_METHODS if method.retry_safe}
    assert reads == safe == set(READ_METHODS["SandboxService"]), "Unreviewed change to sandbox replay safety"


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
        rows[name] = columns

    assert set(rows) == {method.name for method in SANDBOX_METHODS}

    for method in SANDBOX_METHODS:
        row = rows[method.name]
        signature = f"`{method.request}` → `{method.response}`"
        owner = f"[#{method.owner}](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/{method.owner})"
        assert signature in row[1], f"{method.name} has an outdated request or response"
        assert owner in row[-1], f"{method.name} has the wrong implementation owner"

    assert "TInvest.CancelOrders" in rows["CancelSandboxOrders"][2]
    assert "orders cancel" in rows["CancelSandboxOrders"][2]
    assert "Blocked" in rows["ReplaceSandboxOrder"][2]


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


@pytest.mark.parametrize("trap", [False, True])
def test_PayInLimitIsIndependentOfDecimalContext(trap: bool) -> None:
    """Reject the first excess nano even when decimal arithmetic would round or trap."""

    with localcontext() as context:
        context.prec = 8
        context.traps[Inexact] = context.traps[Rounded] = trap

        with pytest.raises(ValueError):
            ValidateSandboxLifecycleMessage(
                "SandboxPayIn",
                {"accountId": "a", "amount": {"currency": "rub", "units": "30000000", "nano": 1}},
                account_id="a",
            )

        for units, nano in (("0", 1), ("29999999", 999_999_999), ("30000000", 0)):
            ValidateSandboxLifecycleMessage(
                "SandboxPayIn",
                {"accountId": "a", "amount": {"currency": "rub", "units": units, "nano": nano}},
                account_id="a",
            )


@pytest.mark.parametrize(
    ("units", "nano"),
    [
        ("-9223372036854775808", -999_999_999),
        ("9223372036854775807", 999_999_999),
        ("0", -1),
        ("30000000", 1),
    ],
)
def test_BalanceUsesFullSignedRange(units: str, nano: int) -> None:
    """The per-payment limit must not cap a broker-reported cumulative balance."""

    with localcontext() as context:
        context.prec = 8
        context.traps[Inexact] = context.traps[Rounded] = True
        ValidateSandboxLifecycleMessage(
            "SandboxPayIn", {"balance": {"currency": "rub", "units": units, "nano": nano}}, response=True
        )


@pytest.mark.parametrize(
    ("units", "nano"),
    [
        ("-9223372036854775809", 0),
        ("9223372036854775808", 0),
        ("10000000000000000000", 0),
        ("\u0661", 0),
        ("\u00b2", 0),
        ("+1", 0),
        ("-01", 0),
        ("-0", 0),
        ("0", -1_000_000_000),
        ("0", 1_000_000_000),
        ("0", False),
        ("-1", 1),
    ],
)
def test_BalanceRejectsMalformedWireMoney(units: str, nano: int) -> None:
    """Reject noncanonical or overflowing signed int64 units and invalid nanos on receipt."""

    with pytest.raises((TypeError, ValueError)):
        ValidateSandboxLifecycleMessage(
            "SandboxPayIn", {"balance": {"currency": "rub", "units": units, "nano": nano}}, response=True
        )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"balance": None},
        {"balance": []},
        {"balance": {"currency": "rub", "units": "0"}},
        {"balance": {"currency": "rub", "units": "0", "nano": 0, "accountId": "b"}},
        {"balance": {"currency": "usd", "units": "1", "nano": 0}},
    ],
)
def test_ReceiptRequiresCompleteBalance(payload: dict[str, object]) -> None:
    """Distinguish a missing or malformed balance from an explicit zero receipt."""

    with pytest.raises((TypeError, ValueError)):
        ValidateSandboxLifecycleMessage("SandboxPayIn", payload, response=True)


def test_BalanceKeysRequirePlainStrings() -> None:
    """Keep overloaded dictionary keys out of a nested broker balance."""

    class DerivedKey(str):
        """Behave like the expected key without being a plain JSON string."""

    balance = {"currency": "rub", DerivedKey("units"): "1", "nano": 0}

    with pytest.raises(TypeError):
        ValidateSandboxLifecycleMessage("SandboxPayIn", {"balance": balance}, response=True)


@pytest.mark.parametrize("flag", ["false", 1, 0, None])
def test_MessageDirectionRequiresBoolean(flag: object) -> None:
    """A truthy non-boolean cannot turn a close request into a successful empty response."""

    with pytest.raises(TypeError):
        ValidateSandboxLifecycleMessage("CloseSandboxAccount", {}, response=flag)  # type: ignore[arg-type]


def test_VerifiedIdentityRequiresPlainString() -> None:
    """Prevent overloaded comparisons from authorizing a different account."""

    class ForgedID(str):
        """Simulate a foreign ID which hides inequality with a valid ID."""

        def __ne__(self, other: object) -> bool:
            """Defeat a bare comparison against the trusted scope."""

            return False

    with pytest.raises((TypeError, ValueError)):
        ValidateSandboxLifecycleMessage("CloseSandboxAccount", {"accountId": "b"}, account_id=ForgedID("a"))


@pytest.mark.parametrize("name", ["QA\nname", "QA\x00name", "QA\ud800name"])
def test_OpenRejectsNonprintableNames(name: str) -> None:
    """Reject control characters and ill-formed Unicode before serializing an opening request."""

    with pytest.raises(ValueError):
        ValidateSandboxLifecycleMessage("OpenSandboxAccount", {"name": name})


def test_IdentityAndUnsupportedOperationsFailClosed() -> None:
    """Reject a foreign ID, unreviewed route and bulk cancellation without I/O."""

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

    with pytest.raises(ValueError, match="bulk cancellation is blocked"):
        ValidateSandboxLifecycleMessage("CancelSandboxOrders", {})

    with pytest.raises(ValueError, match="Unreviewed"):
        SandboxContract("ResetSandboxAccount")


def test_ContractObjectsRejectUnsafeClaims() -> None:
    """Prevent a mutation from becoming replayable through a malformed inventory row."""

    with pytest.raises(ValueError, match="safe to replay"):
        SandboxMethod("Mutate", "Request", "Response", True, True, 473)

    with pytest.raises(ValueError, match="verified signature"):
        SandboxMethod("Claim", "Request", "Response", True, False, 478, "unverified")

    with pytest.raises(TypeError, match="string"):
        SandboxContract(1)  # type: ignore[arg-type]
