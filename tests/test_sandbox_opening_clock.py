"""Verify sandbox creation and discovery against complete broker lifecycle evidence."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import requests

from tksbrokerapi.account_discovery import AccountAccess
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest import sandbox_accounts
from tksbrokerapi.connectors.tinvest.sandbox_contract import SandboxUnresolved
from tksbrokerapi.domain.money import Money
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


@pytest.mark.parametrize("opening", [
    "2026-12-17T12:00:00Z", "2026-12-18T11:59:54Z", "2026-12-18T12:00:00.000000001Z",
    "2026-12-18T12:00:02.143Z", "2026-12-18T12:00:06Z", "2026-12-19T12:00:00Z",
])
def test_OpeningAcceptsBrokerStateWithoutUTCAlignment(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, opening: str,
) -> None:
    """An internally consistent broker row confirms creation at any local clock offset."""

    clock.sleep_moves_wall = False
    after = {"accounts": [{**_NEW, "openedDate": opening}, *_BEFORE["accounts"]]}
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, after)

    with TInvest(sandbox=True, token="fixture") as client:
        account = client.OpenSandboxAccount(name=_NAME)
        assert client.Selection is None, "Opening changed the portfolio selection"

    assert account == AccountRef("t-invest", Environment.SANDBOX, _NEW_ID), "The target must match the receipt"
    assert [call for call, _ in calls] == [_GET, _OPEN, _GET], "A visible receipt target needs only one confirmation read"
    assert not clock.sleeps, "Opening must never wait for the local clock to catch up"


def test_DirectoryAndFundingUseTheSameBrokerState(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
    """A freshly opened account is immediately visible to discovery and to a separate funding context."""

    clock.sleep_moves_wall = False
    after = {"accounts": [*_BEFORE["accounts"], {**_NEW, "openedDate": "2026-12-19T12:00:00Z"}]}
    account_body = {"accountId": _NEW_ID}
    empty = {"currency": "rub", "units": "0", "nano": 0}
    funded = {**empty, "units": "1"}
    positions_call = ("SandboxService/GetSandboxPositions", account_body)
    deposit_call = ("SandboxService/SandboxPayIn", account_body | {"amount": funded})
    calls = Record(
        monkeypatch, _BEFORE, account_body, after, after, after, account_body | {"money": [empty]},
        {"balance": funded}, account_body | {"money": [funded]},
    )

    with TInvest(sandbox=True, token="fixture") as client:
        account = client.OpenSandboxAccount(name=_NAME)
        observed = client.GetAccounts().entries[-1]
        assert observed.account == account and observed.is_open and observed.access is AccountAccess.FULL

    with TInvest(sandbox=True, token="fixture") as client:
        receipt = client.SandboxPayIn(accountId=account.account_id, amount=Decimal(1))
        assert receipt.balance == Money("1", "RUB") and receipt.delta_matches is True

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET, _GET, _GET, positions_call, deposit_call, positions_call]
    assert not clock.sleeps, "Later discovery and funding must use provider status immediately"


@pytest.mark.parametrize("delayed_reads", [1, 2])
def test_OpeningRefreshesOnlyAnUnchangedDirectory(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, delayed_reads: int,
) -> None:
    """An unchanged complete directory may briefly lag behind an accepted opening."""

    clock.sleep_moves_wall = False
    after = {"accounts": [*_BEFORE["accounts"], {**_NEW, "openedDate": "2026-12-19T12:00:00Z"}]}
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, *([_BEFORE] * delayed_reads), after)

    with TInvest(sandbox=True, token="fixture") as client:
        account = client.OpenSandboxAccount(name=_NAME)
        assert account == AccountRef("t-invest", Environment.SANDBOX, _NEW_ID)

    expected_calls = [_GET, _OPEN, *([_GET] * (delayed_reads + 1))]
    assert [call for call, _ in calls] == expected_calls, "Only read-only directory checks may follow the receipt"
    assert all(0 < timeout <= 5 for _, timeout in calls[2:]), "Directory reads must remain within the network budget"
    assert clock.elapsed < 5 and clock.wall == _NOW, "Propagation does not depend on clock alignment"


@pytest.mark.parametrize("baseline", [_BEFORE, {"accounts": []}], ids=["existing", "empty"])
def test_OpeningStopsWhenUnchangedDirectoryStaysEmptyOfReceipt(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, baseline: dict,
) -> None:
    """Two failed refreshes leave the exact receipt ID unresolved without another opening."""

    calls = Record(monkeypatch, baseline, {"accountId": _NEW_ID}, baseline, baseline, baseline, _AFTER)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET, _GET, _GET], "The directory refresh count must be bounded"


@pytest.mark.parametrize("elapsed", [5, 5.001], ids=["at-deadline", "after-deadline"])
def test_OpeningDirectoryResponseConsumesNetworkBudget(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, elapsed: float,
) -> None:
    """A correct broker row delivered at or beyond the network deadline cannot confirm opening."""

    def Expired() -> dict:
        """Deliver a scoped directory only after spending the network budget."""

        clock.Advance(elapsed)

        return _AFTER

    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, Expired)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, _GET], "The exhausted deadline cannot start another read"
    assert not clock.sleeps, "No wait can fit after the deadline"


@pytest.mark.parametrize("invalid", [
    "wrong-id", "missing-name", "wrong-name", "closed", "read-only", "malformed-date", "missing-date",
    "closed-date", "extra-account", "changed-baseline", "missing-baseline", "duplicate-id", "partial", "pending",
])
@pytest.mark.parametrize("delayed", [False, True], ids=["first-observation", "after-unchanged-read"])
def test_OpeningStopsOnConflictingDirectory(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, invalid: str, delayed: bool,
) -> None:
    """An unchanged directory can be refreshed, while contradictory evidence terminates verification."""

    observed = deepcopy(_AFTER)
    original, new = observed["accounts"]

    match invalid:
        case "wrong-id":
            new["id"] = "different"
        case "missing-name":
            del new["name"]
        case "wrong-name":
            new["name"] = "Different"
        case "closed":
            new.update(status="ACCOUNT_STATUS_CLOSED", closedDate=_OPENED_AT)
        case "read-only":
            new["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_READ_ONLY"
        case "malformed-date":
            new["openedDate"] = "2026-12-18T12:00:00.0000000001Z"
        case "missing-date":
            del new["openedDate"]
        case "closed-date":
            new["closedDate"] = _OPENED_AT
        case "extra-account":
            observed["accounts"].append({**original, "id": "other-concurrent-account"})
        case "changed-baseline":
            original["openedDate"] = "2025-01-02T00:00:00Z"
        case "missing-baseline":
            observed["accounts"].remove(original)
        case "duplicate-id":
            observed["accounts"].append(new.copy())
        case "partial":
            observed["nextPageToken"] = "extra"
        case "pending":
            new["status"] = "ACCOUNT_STATUS_NEW"

    lag = [_BEFORE] if delayed else []
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, *lag, observed, _AFTER)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, *([_GET] * (len(lag) + 1))], "A conflict enabled another read or opening"
    assert len(clock.sleeps) <= len(lag), "Conflicting evidence must never cause a retry delay"


@pytest.mark.parametrize("delayed", [False, True], ids=["first-observation", "after-unchanged-read"])
def test_ConfirmationDenialDoesNotReclassifyAcceptedOpening(
    monkeypatch: pytest.MonkeyPatch, clock: Clock, delayed: bool,
) -> None:
    """Keep the original accepted write unresolved when a confirmation read is refused."""

    reads = [_BEFORE, 403] if delayed else [403]
    calls = Record(monkeypatch, _BEFORE, {"accountId": _NEW_ID}, *reads)

    with TInvest(sandbox=True, token="fixture") as client, pytest.raises(SandboxUnresolved, match="creation unresolved"):
        client.OpenSandboxAccount(name=_NAME)

    assert [call for call, _ in calls] == [_GET, _OPEN, *([_GET] * len(reads))]
    assert len(clock.sleeps) <= int(delayed), "A confirmation refusal must stop read-only refresh"
