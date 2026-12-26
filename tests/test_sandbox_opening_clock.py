"""Verify sandbox opening against a separately observed provider timestamp."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import requests

from tksbrokerapi.account_discovery import AccountAccess
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest import sandbox_accounts
from tksbrokerapi.connectors.tinvest.accounts import DecodeAccounts
from tksbrokerapi.connectors.tinvest.sandbox_contract import SandboxUnresolved
from tksbrokerapi.tinvest import TInvest

_NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
_OPENED_AT = "2026-12-18T12:00:00.750805Z"
_NEW_ID = "synthetic-new"
_NAME = "Synthetic opening"
_GET = ("UsersService/GetAccounts", {"status": "ACCOUNT_STATUS_ALL"})
_OPEN = ("SandboxService/OpenSandboxAccount", {"name": _NAME})
_BEFORE = {
    "accounts": [{
        "id": "synthetic-prior", "name": "Existing", "status": "ACCOUNT_STATUS_OPEN",
        "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY", "openedDate": "2025-01-01T00:00:00Z",
    }],
}
_NEW = {
    "id": _NEW_ID, "name": _NAME, "status": "ACCOUNT_STATUS_OPEN",
    "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS", "openedDate": _OPENED_AT,
    "closedDate": "1970-01-01T00:00:00Z",
}
_AFTER = {"accounts": [*_BEFORE["accounts"], _NEW]}


class Clock:
    """Keep simulated UTC observations independent from monotonic timeout accounting."""

    def __init__(self) -> None:
        """Start the clock at the documented receipt-time reference."""

        self.wall = _NOW
        self.elapsed = 0.0
        self.sleep_moves_wall = True
        self.sleeps: list[float] = []

    def Monotonic(self) -> float:
        """Return elapsed time relative to the fixture's starting point."""

        return self.elapsed

    def Sleep(self, seconds: float) -> None:
        """Advance the fake clocks without waiting or rounding a request-count limit."""

        self.sleeps.append(seconds)
        self.Advance(seconds, move_wall=self.sleep_moves_wall)

    def Advance(self, seconds: float, *, move_wall: bool = True) -> None:
        """Move monotonic time and, optionally, the independent UTC reference."""

        self.elapsed += seconds

        if move_wall:
            self.wall += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Patch open-confirmation clocks and leave the general decoder's inputs explicit."""

    observed = Clock()

    class ObservedDateTime:
        """Supply the current fake UTC instant at the I/O boundary."""

        @classmethod
        def now(cls, tz: Any) -> datetime:
            """Reject a request for a non-UTC observation."""

            assert tz is UTC
            return observed.wall

    monkeypatch.setattr(sandbox_accounts, "datetime", ObservedDateTime)
    monkeypatch.setattr(sandbox_accounts, "monotonic", observed.Monotonic, raising=False)
    monkeypatch.setattr(sandbox_accounts, "sleep", observed.Sleep, raising=False)

    return observed


def Record(monkeypatch: pytest.MonkeyPatch, *replies: object) -> list[tuple[tuple[str, dict], float]]:
    """Replay only the scripted HTTP responses and retain the actual request timeouts."""

    calls = []
    responses = iter(replies)

    def Send(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Dispatch a prepared REST payload to the offline fixture."""

        assert request.url and request.url.startswith(
            "https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
        )
        assert request.method == "POST"
        assert isinstance(request.body, bytes)
        calls.append(((request.url.rsplit(".v1.", 1)[-1], json.loads(request.body)), options["timeout"]))
        payload = next(responses)

        if callable(payload):
            payload = payload()

        reply = requests.Response()
        reply.status_code = payload if type(payload) is int else 200
        reply.request = request
        reply.url = request.url
        reply._content = json.dumps(payload if reply.status_code == 200 else {"message": "provider fixture"}).encode("utf-8")
        reply._content_consumed = True

        return reply

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    return calls


@pytest.mark.parametrize(("offset", "valid"), [(30_000, False), (136_000, False), (750_804, False), (750_805, True), (750_806, True)])
@pytest.mark.parametrize("environment", [Environment.SANDBOX, Environment.LIVE])
def test_GeneralDirectoryStrictlyUsesObservedUTC(offset: int, valid: bool, environment: Environment) -> None:
    """Reproduce the microsecond boundary in the ordinary directory decoder."""

    observed = _NOW + timedelta(microseconds=offset)

    if not valid:
        with pytest.raises(ValueError, match="unverified"):
            DecodeAccounts(_AFTER, environment=environment, observed_at=observed)

        return

    directory = DecodeAccounts(_AFTER, environment=environment, observed_at=observed)
    assert directory.entries[-1].account.account_id == _NEW_ID
    assert directory.entries[-1].access is AccountAccess.FULL


@pytest.mark.parametrize(("opening", "wait"), [
    (_OPENED_AT, 0.750805), ("2026-12-18T12:00:00.000000001Z", 0.000001),
    ("2026-12-18T12:00:01.617Z", 1.617), ("2026-12-18T12:00:02.124Z", 2.124),
    ("2026-12-18T12:00:02.143Z", 2.143),
])
def test_OpenReconfirmsSameReceiptAfterUTCCatchup(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, opening: str, wait: float,
) -> None:
    """Replay a legitimate skew and verify one bounded read after actual wall-clock catchup."""

    after = deepcopy(_AFTER)
    after["accounts"][-1]["openedDate"] = opening
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, after, {"accounts": list(reversed(after["accounts"]))})

    with TInvest(sandbox=True, token="fixture") as client:
        account = client.OpenSandboxAccount(name=_NAME)
        assert client.Selection is None

    assert account == AccountRef("t-invest", Environment.SANDBOX, _NEW_ID)
    assert [call for call, _ in calls] == [_GET, _OPEN, _GET, _GET]
    assert clock.sleeps == pytest.approx([wait])
    assert [timeout for _, timeout in calls] == pytest.approx([15, 15, 5, 5 - wait])


def test_FirstDirectoryReadConsumesTheOpeningBudget(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    """The skew check cannot spend a fresh timeout after a slow directory response."""

    def Delayed() -> dict:
        """Consume most of the opening confirmation budget before seeing the target."""

        clock.Advance(4.5)
        return {"accounts": [*_BEFORE["accounts"], {**_NEW, "openedDate": "2026-12-18T12:00:05.001Z"}]}

    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, Delayed)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET], "A first read exhausted the remaining catchup budget"
    assert calls[-1][1] == pytest.approx(5), "The initial confirmation read must use the shared budget"
    assert not clock.sleeps, "No catchup wait can fit before the original timeout"


@pytest.mark.parametrize("invalid", [
    "wrong-id", "missing-name", "wrong-name", "closed", "read-only", "malformed-date", "large-offset",
    "deadline-offset", "closed-date", "extra-account", "changed-baseline", "missing-baseline", "duplicate-id",
    "unexpected-envelope", "pending",
])
def test_ConflictingFirstDirectoryNeverStartsWait(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, invalid: str,
) -> None:
    """A future date cannot excuse a different account or conflicting directory evidence."""

    after = deepcopy(_AFTER)
    original, new = after["accounts"]

    match invalid:
        case "wrong-id":
            new["id"] = "different"
        case "missing-name":
            del new["name"]
        case "wrong-name":
            new["name"] = "Different"
        case "closed":
            new["status"] = "ACCOUNT_STATUS_CLOSED"
        case "read-only":
            new["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"
        case "malformed-date":
            new["openedDate"] = "2026-12-18T12:00:00.0000000001Z"
        case "large-offset":
            new["openedDate"] = "2026-12-18T12:00:05.000001Z"
        case "deadline-offset":
            new["openedDate"] = "2026-12-18T12:00:05Z"
        case "closed-date":
            new["closedDate"] = _OPENED_AT
        case "extra-account":
            after["accounts"].append({**original, "id": "other-concurrent-account"})
        case "changed-baseline":
            original["status"] = "ACCOUNT_STATUS_CLOSED"
        case "missing-baseline":
            after["accounts"].remove(original)
        case "duplicate-id":
            after["accounts"].append(new.copy())
        case "unexpected-envelope":
            after["nextPageToken"] = "extra"
        case "pending":
            new["status"] = "ACCOUNT_STATUS_NEW"

    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, after)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET]
    assert clock.sleeps == []


@pytest.mark.parametrize("change", ["date", "permission", "missing", "extra", "existing-date", "deadline", "late"])
def test_FreshReconfirmationMayNotChangeObservedEvidence(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, change: str,
) -> None:
    """Reject changed, absent or late evidence even after the clock reaches the opening."""

    fresh = deepcopy(_AFTER)

    match change:
        case "date":
            fresh["accounts"][-1]["openedDate"] = "2026-12-18T12:00:00.750804Z"
        case "permission":
            fresh["accounts"][-1]["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"
        case "missing":
            fresh["accounts"].pop()
        case "extra":
            fresh["accounts"].append({**fresh["accounts"][0], "id": "other-concurrent-account"})
        case "existing-date":
            fresh["accounts"][0]["openedDate"] = "2025-01-02T00:00:00Z"

    def Reread() -> dict:
        """Model a final HTTP response that may arrive after the deadline."""

        if change in {"deadline", "late"}:
            end = 5 if change == "deadline" else 5.001
            clock.Advance(end - clock.elapsed)

        return fresh

    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, _AFTER, Reread)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET, _GET]
    assert clock.sleeps == pytest.approx([0.750805])


def test_NoRereadWhenWallClockDoesNotReachOpening(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    """Require actual UTC catchup before requesting another directory."""

    clock.sleep_moves_wall = False
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, _AFTER)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET]
    assert clock.sleeps == pytest.approx([0.750805])


@pytest.mark.parametrize("stage", ["first", "fresh"])
def test_ConfirmationDenialDoesNotReclassifyAcceptedOpening(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, stage: str,
) -> None:
    """Keep the original accepted write unresolved when a confirmation read is refused."""

    reads = [403] if stage == "first" else [_AFTER, 403]
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, *reads)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, *([_GET] * len(reads))]
    assert clock.sleeps == pytest.approx([0.750805] if stage == "fresh" else [])
