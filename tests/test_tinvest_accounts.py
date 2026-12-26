"""Verify pre-session GetAccounts mapping and resolver integration with synthetic JSON."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
    ResolveAccount,
    SelectionStatus,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest.accounts import DecodeAccounts

OBSERVED = datetime(2026, 12, 15, 10, tzinfo=UTC)
SANDBOX = Environment.SANDBOX
READ = {
    "id": "test-001", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    "type": "ACCOUNT_TYPE_TINKOFF", "name": "Private sample", "openedDate": "2025-01-02T03:04:05.123456789Z",
}
FULL = {"id": "0002", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"}
DENIED = dict(READ, id="test-003", accessLevel="ACCOUNT_ACCESS_LEVEL_NO_ACCESS")
OPENING = dict(READ, id="test-004", status="ACCOUNT_STATUS_NEW")
CLOSED = dict(READ, id="test-005", status="ACCOUNT_STATUS_CLOSED", closedDate="2026-03-01T10:00:00Z")


@pytest.mark.parametrize("environment", [Environment.LIVE, SANDBOX])
def test_UnfilteredDirectory(environment: Environment) -> None:
    """Keep the original order, display labels and token access even for ineligible rows."""

    rows = [dict(READ), FULL, DENIED, OPENING, CLOSED]
    directory = DecodeAccounts({"accounts": rows}, environment=environment, observed_at=OBSERVED)
    name = "Private sample"
    entries = (
        DirectoryEntry(AccountRef("t-invest", environment, "test-001"), True, AccountAccess.READ_ONLY, name),
        DirectoryEntry(AccountRef("t-invest", environment, "0002"), True, AccountAccess.FULL),
        DirectoryEntry(AccountRef("t-invest", environment, "test-003"), True, AccountAccess.NONE, name),
        DirectoryEntry(AccountRef("t-invest", environment, "test-004"), False, AccountAccess.READ_ONLY, name),
        DirectoryEntry(AccountRef("t-invest", environment, "test-005"), False, AccountAccess.READ_ONLY, name),
    )
    expected = AccountDirectory("t-invest", environment, entries, OBSERVED, True, "UsersService/GetAccounts")
    rows[0]["id"] = "changed"
    rows.clear()

    assert directory == expected, "Decoding filtered rows, lost provenance or retained the mutable payload"
    assert "test-001" not in repr(directory) and name not in repr(entries), "Account details leaked"


@pytest.mark.parametrize(("rows", "requested", "expected"), [
    ([], None, SelectionStatus.UNAVAILABLE),
    ([DENIED, OPENING, CLOSED], None, SelectionStatus.UNAVAILABLE),
    ([READ, DENIED, OPENING, CLOSED], None, SelectionStatus.SELECTED_AUTOMATIC),
    ([dict(READ, closedDate="1970-01-01T00:00:00Z")], None, SelectionStatus.SELECTED_AUTOMATIC),
    ([dict(READ, closedDate="1970-01-01T00:00:00.000000000+00:00")], None, SelectionStatus.SELECTED_AUTOMATIC),
    ([READ, FULL], None, SelectionStatus.SELECTION_REQUIRED),
    ([FULL, READ], "test-001", SelectionStatus.SELECTED_EXPLICIT),
    ([READ, CLOSED], "test-005", SelectionStatus.UNAVAILABLE),
    ([READ], "Private sample", SelectionStatus.UNAVAILABLE),
    ([READ, READ], "test-001", SelectionStatus.UNVERIFIED),
    ([READ, dict(READ, status="ACCOUNT_STATUS_CLOSED")], None, SelectionStatus.UNVERIFIED),
])
def test_SelectionEvidence(rows: list[dict[str, str]], requested: str | None, expected: SelectionStatus) -> None:
    """Require the resolver to see every row and preserve stable IDs across selection."""

    directory = DecodeAccounts({"accounts": rows}, environment=SANDBOX, observed_at=OBSERVED)
    selection = ResolveAccount(directory, provider="t-invest", environment=SANDBOX, account_id=requested)
    expected_account = AccountRef("t-invest", SANDBOX, "test-001") if expected in (
        SelectionStatus.SELECTED_AUTOMATIC, SelectionStatus.SELECTED_EXPLICIT,
    ) else None

    assert selection.status is expected and selection.account == expected_account, "Invalid account selection"
    foreign = ResolveAccount(directory, provider="t-invest", environment=Environment.LIVE, account_id=requested)

    assert foreign.status is SelectionStatus.UNVERIFIED and foreign.account is None, "Sandbox evidence crossed to live"


@pytest.mark.parametrize("payload", [
    None, [], {}, {"accounts": None}, {"accounts": ()}, {"accounts": [READ, None]},
    {"accounts": [READ], "code": 16}, {"accounts": [READ], "error": "private sample"},
    {"accounts": [READ], "hasNext": True}, {"accounts": [READ], "nextPageToken": "private sample"},
    {"accounts": [READ], "nextCursor": "private sample"}, {"accounts": [READ], "partial": True},
    {"accounts": [READ], "environment": "live"},
])
def test_UnsupportedEnvelope(payload: object) -> None:
    """Only an explicit array in the documented, unpaginated response proves completeness."""

    with pytest.raises(ValueError, match="unverified T-Invest account"):
        DecodeAccounts(payload, environment=SANDBOX, observed_at=OBSERVED)


@pytest.mark.parametrize("field", ["id", "status", "accessLevel"])
def test_MissingEvidence(field: str) -> None:
    """Malformed observations stay unverified even for an otherwise ineligible row."""

    row = {key: value for key, value in CLOSED.items() if key != field}

    with pytest.raises(ValueError, match="unverified T-Invest account entry"):
        DecodeAccounts({"accounts": [READ, row]}, environment=SANDBOX, observed_at=OBSERVED)


@pytest.mark.parametrize("changes", [
    {"id": None}, {"id": ""}, {"id": 2}, {"id": " padded "}, {"id": "bad\x00id"},
    {"name": []}, {"name": "private\nname"}, {"type": {}},
    {"status": "ACCOUNT_STATUS_UNSPECIFIED"}, {"status": "ACCOUNT_STATUS_ALL"}, {"status": "FUTURE_STATUS"},
    {"accessLevel": None}, {"accessLevel": "ACCOUNT_ACCESS_LEVEL_UNSPECIFIED"}, {"accessLevel": "FUTURE_ACCESS"},
    {"openedDate": "private sample"}, {"openedDate": "2025-01-01"}, {"openedDate": "2025-02-29T00:00:00Z"},
    {"closedDate": "2026-03-01T10:00:00Z"},
    {"closedDate": "1970-01-01T00:00:00.000000001Z"}, {"error": "private sample"}, {"code": 0},
    {"accountId": "foreign"}, {"access_level": "ACCOUNT_ACCESS_LEVEL_NO_ACCESS"},
])
def test_InvalidNeighbour(changes: dict[str, object]) -> None:
    """Never infer uniqueness by dropping an ambiguous row or return its private contents."""

    with pytest.raises(ValueError) as failure:
        DecodeAccounts({"accounts": [FULL, {**READ, **changes}]}, environment=SANDBOX, observed_at=OBSERVED)

    assert str(failure.value) == "unverified T-Invest account entry", "A malformed row leaked into diagnostics"
    assert failure.value.__context__ is None and failure.value.__cause__ is None, "A parser retained private fields"


@pytest.mark.parametrize("row", [
    dict(READ, openedDate="2026-01-01X12:00:00Z"),
    dict(READ, openedDate="2026-01-01T24:00:00Z"),
    dict(READ, closedDate="1969-12-31T24:00:00Z"),
    dict(CLOSED, closedDate="2026-01-01T24:00:00.000000001Z"),
    dict(READ, openedDate="2026-01-01T12:00:00.1234567890Z"),
    dict(CLOSED, openedDate="2026-10-10T12:00:00Z", closedDate="2026-09-10T12:00:00Z"),
    dict(CLOSED, closedDate="2025-01-02T03:04:05.123456788Z"),
])
def test_InconsistentAccountTimes(row: dict[str, str]) -> None:
    """Malformed dates and impossible lifetimes invalidate the entire snapshot."""

    with pytest.raises(ValueError, match="unverified T-Invest account entry"):
        DecodeAccounts({"accounts": [FULL, row]}, environment=SANDBOX, observed_at=OBSERVED)


@pytest.mark.parametrize(("row", "is_open"), [
    (dict(READ, openedDate="2030-01-01T12:00:00Z"), True),
    (dict(READ, openedDate="2026-12-15T10:00:00.000000001Z"), True),
    (dict(CLOSED, openedDate="2030-01-01T12:00:00Z", closedDate="2030-01-01T12:00:00.000000001Z"), False),
], ids=["future-open", "one-nanosecond-ahead", "future-closed"])
def test_SandboxUsesBrokerTimesWhileLiveKeepsObservationBoundary(row: dict[str, str], is_open: bool) -> None:
    """Keep valid broker chronology in sandbox and retain the established live clock check."""

    payload = {"accounts": [row]}
    directory = DecodeAccounts(payload, environment=SANDBOX, observed_at=OBSERVED)

    assert directory.entries[0].is_open is is_open, "Local skew changed the broker's sandbox account status"
    assert directory.observed_at == OBSERVED, "The local time still records when the observation was made"

    with pytest.raises(ValueError, match="unverified T-Invest account entry"):
        DecodeAccounts(payload, environment=Environment.LIVE, observed_at=OBSERVED)


def test_NanosecondLifetime() -> None:
    """Accept an exact observation boundary and a valid one-nanosecond lifetime."""

    rows = [
        dict(READ, openedDate="2026-12-15T10:00:00.0Z"),
        dict(CLOSED, closedDate="2025-01-02T03:04:05.123456790Z"),
    ]
    directory = DecodeAccounts({"accounts": rows}, environment=SANDBOX, observed_at=OBSERVED)
    selected = ResolveAccount(directory, provider="t-invest", environment=SANDBOX)

    assert selected.account == AccountRef("t-invest", SANDBOX, "test-001"), "A valid account boundary was rejected"


@pytest.mark.parametrize(("environment", "observed"), [
    ("sandbox", OBSERVED), (SANDBOX, None), (SANDBOX, OBSERVED.replace(tzinfo=None)),
    (SANDBOX, OBSERVED.astimezone(timezone(timedelta(hours=3)))),
])
def test_InvalidProvenance(environment: Any, observed: Any) -> None:
    """Validate scope and observation time even if no rows carry account references."""

    with pytest.raises(ValueError, match="environment and UTC observation"):
        DecodeAccounts({"accounts": []}, environment=environment, observed_at=observed)
