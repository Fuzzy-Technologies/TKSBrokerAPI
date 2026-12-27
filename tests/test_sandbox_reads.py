"""Verify provider-shared live/sandbox reads without broker side effects."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, localcontext
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests

import tksbrokerapi.tinvest as tinvest_facade
from tksbrokerapi.connectors.tinvest.reads import (
    CursorRequest,
    MaxLotsRequest,
    OperationsRequest,
)
from tksbrokerapi.cost_evidence import EvidenceStatus, PreviewRequest, TradeSide
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.tinvest import TInvest

ACCOUNT = "read-account"
TOKEN = "read-only-token"
START = datetime(2026, 12, 1, tzinfo=UTC)
INTERVAL = OperationsRequest(
    START, START + timedelta(days=1), instrument_id="instrument-A"
)
_CATALOGUE_GROUPS = ("Currencies", "Shares", "Bonds", "Etfs", "Futures")
_CATALOGUE_FIGI = "SYNTHFIGI001"
_CATALOGUE_UID = "00000000-0000-4000-8000-000000000311"
_CATALOGUE_ROW = {"figi": _CATALOGUE_FIGI, "uid": _CATALOGUE_UID, "ticker": "QA", "classCode": "QAEX", "lot": 1}


def _Money(units: str, nano: int = 0) -> dict[str, object]:
    return {"currency": "rub", "units": units, "nano": nano}


def _Responses(
    monkeypatch: pytest.MonkeyPatch, *, foreign: bool = False, preview_reply: Mapping[str, object] | None = None,
    catalogue: Mapping[str, list[dict]] | None = None, bond_detail: Mapping[str, object] | None = None,
) -> list[requests.PreparedRequest]:
    """Record exact prepared requests and serve route-specific immutable fixtures."""

    calls: list[requests.PreparedRequest] = []

    def Send(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        calls.append(request)
        route = (request.url or "").split(".")[-1]
        body = json.loads(request.body or b"{}")
        scope = (
            "other-account"
            if foreign and route != "UsersService/GetAccounts"
            else ACCOUNT
        )
        if route == "UsersService/GetAccounts":
            payload: object = {
                "accounts": [
                    {
                        "id": ACCOUNT,
                        "status": "ACCOUNT_STATUS_OPEN",
                        "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
                    }
                ]
            }
        elif route.endswith("Positions"):
            payload = {
                "accountId": scope,
                "money": [_Money("100")],
                "blocked": [_Money("0")],
                "limitsLoadingInProgress": False,
                "securities": [
                    {
                        "accountId": scope,
                        "instrumentUid": "instrument-A",
                        "figi": "FIGI-A",
                        "balance": "12",
                        "blocked": "0",
                    }
                ],
                "futures": [],
                "options": [],
            }
        elif route.endswith("OperationsByCursor"):
            cursor = body["cursor"]
            item = {
                "id": "operation-A",
                "brokerAccountId": scope,
                "type": "OPERATION_TYPE_BUY",
            }
            payload = (
                {
                    "accountId": scope,
                    "items": [item],
                    "hasNext": True,
                    "nextCursor": "next",
                }
                if cursor == ""
                else {
                    "accountId": scope,
                    "items": [
                        item,
                        {
                            "id": "operation-B",
                            "brokerAccountId": scope,
                            "type": "OPERATION_TYPE_SELL",
                        },
                    ],
                    "hasNext": False,
                }
            )
        elif route.endswith("Operations"):
            # In v1.55, only cursor items have brokerAccountId. The original
            # range response contains only an operations array.
            payload = {
                "operations": [
                    {
                        "id": "operation-A",
                        "operationType": "OPERATION_TYPE_BUY",
                    }
                ],
            }
        elif route.endswith("WithdrawLimits"):
            payload = {
                "accountId": scope,
                "money": [_Money("10", 1)],
                "blocked": [_Money("0")],
                "blockedGuarantee": [],
            }
        elif catalogue is not None and route.startswith("InstrumentsService/") and route.split("/")[1] in _CATALOGUE_GROUPS:
            assert body == {"instrumentStatus": "INSTRUMENT_STATUS_ALL"}
            payload = {"instruments": catalogue.get(route.split("/")[1], [])}
        elif route == "InstrumentsService/BondBy":
            payload = {"instrument": bond_detail if bond_detail is not None else {
                "figi": body["id"], "lot": 1, "currency": "rub",
                "nominal": {"units": "100" if body["id"] == "instrument-A" else "1000", "currency": "rub"},
            }}
        elif route.endswith("OrderPrice"):
            payload = preview_reply if preview_reply is not None else {
                "accountId": scope,
                "instrumentId": "instrument-A",
                "direction": "ORDER_DIRECTION_BUY",
                "lotsRequested": "2",
                "initialOrderAmount": _Money("20"),
                "totalOrderAmount": _Money("23"),
                "executedCommission": _Money("1"),
                "extraBond": {"aciValue": _Money("2")},
            }
        elif route.endswith("MaxLots"):
            payload = {
                "accountId": scope,
                "currency": "rub",
                "buyLimits": {
                    "accountId": scope,
                    "buyMaxLots": "7",
                    "buyMaxMarketLots": "6",
                    "buyMoneyAmount": {"units": "70", "nano": 1},
                },
                "buyMarginLimits": {
                    "accountId": scope,
                    "buyMaxLots": "17",
                    "buyMaxMarketLots": "16",
                    "buyMoneyAmount": {"units": "170", "nano": 2},
                },
                "sellLimits": {"accountId": scope, "sellMaxLots": "5"},
                "sellMarginLimits": {"accountId": scope, "sellMaxLots": "15"},
            }
        else:
            raise AssertionError(f"unexpected RPC {route}")
        response = requests.Response()
        response.request = request
        response.url = request.url or ""
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(payload).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    return calls


@pytest.mark.parametrize("sandbox", [False, True])
def test_PublicReadsHaveLiveSandboxParityAndNoWrites(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool
) -> None:
    """Check both credential variables on discovery and every subsequent page."""

    calls = _Responses(monkeypatch)
    preview = PreviewRequest("instrument-A", TradeSide.BUY, 2, Quotation("10", "percent"))
    environ = {
        "TKS_API_TOKEN": "unused-live" if sandbox else TOKEN,
        "TKS_SANDBOX_TOKEN": TOKEN if sandbox else "unused-sandbox",
    }

    with TInvest(sandbox=sandbox, accountId=ACCOUNT, environ=environ) as client:
        positions = client.ReadPositions()
        operations = client.ReadOperations(INTERVAL)
        cursor = client.ReadOperationsByCursor(
            CursorRequest(INTERVAL, limit=2, max_pages=3)
        )
        limits = client.ReadWithdrawLimits()
        price = client.ReadOrderPrice(preview)
        lots = client.ReadMaxLots(
            MaxLotsRequest("instrument-A", Quotation("10", "RUB"))
        )

    assert positions.status is EvidenceStatus.OBSERVED and positions.value is not None
    assert positions.value.money == (Money(100, "RUB"),)
    assert (
        positions.value.securities[0].balance == 12
        and positions.value.securities[0].blocked == 0
    )
    assert len(operations.items) == 1 and cursor.pages == 2 and len(cursor.items) == 2
    assert operations.scope.account.account_id == ACCOUNT
    assert dict(operations.items[0]) == {
        "id": "operation-A",
        "operationType": "OPERATION_TYPE_BUY",
    }
    assert limits.available == (Money("10.000000001", "RUB"),) and limits.blocked == (
        Money(0, "RUB"),
    )
    assert (
        price.estimated_fee == Money(1, "RUB")
        and price.accrued_interest == Money(2, "RUB")
        and lots.buy_max_lots == 7
        and lots.sell_max_lots == 5
    )
    assert lots.buy_money_amount == Money("70.000000001", "RUB")
    assert (
        lots.buy_margin_max_lots == 17
        and lots.buy_margin_max_market_lots == 16
        and lots.sell_margin_max_lots == 15
        and lots.buy_margin_money_amount == Money("170.000000002", "RUB")
    )

    rpc = [
        request
        for request in calls
        if not (request.url or "").endswith("UsersService/GetAccounts")
    ]
    expected_service = "SandboxService/GetSandbox" if sandbox else None
    assert all(
        request.method == "POST"
        and request.headers["Authorization"] == f"Bearer {TOKEN}"
        for request in calls
    )
    assert all(
        not any(
            word in (request.url or "")
            for word in ("PostOrder", "PayIn", "Withdraw", "CloseAccount")
        )
        or (request.url or "").endswith("WithdrawLimits")
        for request in calls
    )
    assert all(
        ("sandbox-invest-public-api" in (request.url or "")) is sandbox
        for request in calls
    )
    if expected_service:
        assert all(expected_service in (request.url or "") or (request.url or "").endswith("BondBy") for request in rpc)
    else:
        assert not any("SandboxService" in (request.url or "") for request in rpc)

    bodies = [json.loads(request.body or b"{}") for request in rpc]
    assert bodies[1]["figi"] == "instrument-A" and "instrumentId" not in bodies[1]
    assert bodies[2]["instrumentId"] == "instrument-A" and "figi" not in bodies[2]
    assert bodies[2]["cursor"] == "" and bodies[3]["cursor"] == "next"
    assert bodies[-1] == {
        "accountId": ACCOUNT,
        "instrumentId": "instrument-A",
        "price": {"units": "10", "nano": 0},
    }


@pytest.mark.parametrize("field", ["money", "blocked", "blockedGuarantee"])
@pytest.mark.parametrize("wire", [_Money("-1"), _Money("0", -1)])
def test_NegativeWithdrawalMoneyFailsClosed(
    monkeypatch: pytest.MonkeyPatch, field: str, wire: dict[str, object],
) -> None:
    """Availability and every reservation class must be nonnegative."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Negative(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxWithdrawLimits"):
            payload = json.loads(response.content)
            payload[field] = [wire]
            response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Negative)
    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="withdrawal money must be nonnegative"),
    ):
        client.ReadWithdrawLimits()
    assert len(calls) == 2


@pytest.mark.parametrize("field", ["buyLimits", "buyMarginLimits"])
@pytest.mark.parametrize("wire", [{"units": "-1", "nano": 0}, {"units": "0", "nano": -1}])
def test_NegativeMaximumLotsBuyingPowerFailsClosed(
    monkeypatch: pytest.MonkeyPatch, field: str, wire: dict[str, object],
) -> None:
    """Regular and margin buying-power quotations cannot be negative."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Negative(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxMaxLots"):
            payload = json.loads(response.content)
            payload[field]["buyMoneyAmount"] = wire
            response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Negative)
    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="buying power must be nonnegative"),
    ):
        client.ReadMaxLots(MaxLotsRequest("instrument-A"))
    assert len(calls) == 2


def test_ZeroAndNanoReadMoneyPreservesExactCurrencyEvidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep exact zero/nano amounts and each response currency after sign checks."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Exact(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        route = request.url or ""
        payload = json.loads(response.content)
        if route.endswith("GetSandboxWithdrawLimits"):
            payload["money"] = [{"currency": "usd", "units": "0", "nano": 0}]
            payload["blocked"] = [{"currency": "eur", "units": "0", "nano": 1}]
            payload["blockedGuarantee"] = [
                {"currency": "cny", "units": "0", "nano": 999_999_999},
            ]
        elif route.endswith("GetSandboxMaxLots"):
            payload["currency"] = "usd"
            payload["buyLimits"]["buyMoneyAmount"] = {"units": "0", "nano": 0}
            payload["buyMarginLimits"]["buyMoneyAmount"] = {"units": "0", "nano": 1}
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Exact)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        limits = client.ReadWithdrawLimits()
        lots = client.ReadMaxLots(MaxLotsRequest("instrument-A"))

    assert limits.available[0].currency == "USD"
    assert limits.available[0].amount.as_tuple() == Money("0.000000000", "USD").amount.as_tuple()
    assert limits.blocked == (Money("0.000000001", "EUR"),)
    assert limits.blocked_guarantee == (Money("0.999999999", "CNY"),)
    assert lots.buy_money_amount is not None and lots.buy_money_amount.currency == "USD"
    assert lots.buy_money_amount.amount.as_tuple() == Money("0.000000000", "USD").amount.as_tuple()
    assert lots.buy_margin_money_amount == Money("0.000000001", "USD")
    assert len(calls) == 3


def test_ForeignScopeFailsClosedBeforeReturningData(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _Responses(monkeypatch, foreign=True)
    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="another account"),
    ):
        client.ReadPositions()
    assert len(calls) == 2


def test_LoadingPositionsAreTypedUnavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Loading(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxPositions"):
            response._content = json.dumps(
                {"accountId": ACCOUNT, "limitsLoadingInProgress": True}
            ).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Loading)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        result = client.ReadPositions()
    assert (
        result.status is EvidenceStatus.UNAVAILABLE
        and result.value is None
        and result.reason
    )
    assert len(calls) == 2


def test_SignedShortBalancePreservesNonnegativeReservations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sandbox short positions are signed while blocked units remain nonnegative."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Short(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxPositions"):
            payload = json.loads(response.content)
            payload["securities"][0]["balance"] = "-2"
            response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Short)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        result = client.ReadPositions()
    assert result.value is not None
    assert result.value.securities[0].balance == -2
    assert result.value.securities[0].blocked == 0
    assert len(calls) == 2


@pytest.mark.parametrize(("field", "value"), [
    ("blocked", "-1"),
    ("balance", str(-(2**63) - 1)),
    ("balance", str(2**63)),
    ("balance", True),
])
def test_InvalidPositionCountsFailClosed(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    """Reservations stay nonnegative and balances stay within signed int64."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Invalid(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxPositions"):
            payload = json.loads(response.content)
            payload["securities"][0][field] = value
            response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Invalid)
    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError),
    ):
        client.ReadPositions()
    assert len(calls) == 2


@pytest.mark.parametrize("field", ["accountId", "brokerAccountId"])
@pytest.mark.parametrize("nested", [False, True])
def test_RangeRejectsContradictoryAccountExtensions(
    monkeypatch: pytest.MonkeyPatch, field: str, nested: bool
) -> None:
    """Reject explicit cross-account data even on the legacy route without an account echo."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Foreign(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        """Add one conflicting scope at the envelope or operation level."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("GetSandboxOperations"):
            payload = json.loads(response.content)
            target = payload["operations"][0] if nested else payload
            target[field] = "other-account"
            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Foreign)

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="another account"),
    ):
        client.ReadOperations(INTERVAL)

    assert len(calls) == 2, "A foreign result triggered another request"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("count", [999, 1000])
def test_RangeRejectsProviderCeiling(monkeypatch: pytest.MonkeyPatch, sandbox: bool, count: int) -> None:
    """A saturated legacy response cannot establish completeness."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Reply(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Return a valid response at or below the documented provider limit."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("Operations"):
            response._content = json.dumps({"operations": [{"id": str(n)} for n in range(count)]}).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Reply)

    with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
        if count == 999:
            assert len(client.ReadOperations(INTERVAL).items) == count
        else:
            with pytest.raises(ValueError, match="ReadOperationsByCursor"):
                client.ReadOperations(INTERVAL)

    assert len(calls) == 2


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("extra", "error"), [
    pytest.param({"figi": ""}, "", id="empty-figi"),
    pytest.param({"figi": "other-instrument"}, "another FIGI", id="foreign-figi"),
    pytest.param({"date": "2026-12-01T00:00:00Z"}, "", id="first-instant"),
    pytest.param({"date": "2026-12-02T03:00:00.000000000+03:00"}, "", id="last-instant"),
    pytest.param({"date": "2026-11-30T23:59:59.999999999Z"}, "outside", id="before-window"),
    pytest.param({"date": "2026-12-02T00:00:00.000000001Z"}, "outside", id="after-window"),
    pytest.param({"date": "2026-12-01T12:00:00"}, "timestamp", id="timezone-missing"),
])
def test_RangeChecksSuppliedFigiAndDate(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, extra: dict[str, str], error: str,
) -> None:
    """Check operation evidence without requiring fields that may be absent from the reply."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Reply(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Supply fields from the range Operation contract."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("Operations"):
            payload = json.loads(response.content)
            payload["operations"][0].update(extra)
            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Reply)

    with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
        if error:
            with pytest.raises(ValueError, match=error):
                client.ReadOperations(INTERVAL)
        else:
            assert len(client.ReadOperations(INTERVAL).items) == 1

    assert len(calls) == 2


_CURSOR_UID = "11111111-2222-4333-8444-555555555555"
_CURSOR_FIGI = "BBG000000001"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("cursor", ["", "next"], ids=["first", "later"])
@pytest.mark.parametrize(("instrument", "extra", "error"), [
    pytest.param(_CURSOR_UID, {"date": "2026-11-30T23:59:59.999999999Z"}, "outside", id="before-start"),
    pytest.param(_CURSOR_UID, {"date": "2026-12-02T03:00:00.000000001+03:00"}, "outside", id="after-end"),
    pytest.param(None, {"date": "2026-12-01T12:00:00"}, "timestamp", id="naive"),
    pytest.param(_CURSOR_UID, {"instrumentUid": "11111111-2222-4333-8444-555555555556"}, "instrument", id="uid"),
    pytest.param(_CURSOR_FIGI, {"figi": "BBG000000002"}, "instrument", id="figi"),
    pytest.param("ABC_DEF_TQBR", {"ticker": "ABC_XYZ"}, "instrument", id="ticker"),
    pytest.param("ABC_DEF_TQBR", {"classCode": "TQTF"}, "instrument", id="class"),
    pytest.param(_CURSOR_UID, {"instrumentId": "foreign"}, "instrument", id="extension"),
    pytest.param(None, {"state": "OPERATION_STATE_CANCELED"}, "state", id="state"),
    pytest.param(_CURSOR_UID, {"instrumentId": _CURSOR_UID}, "", id="matching-uid"),
    pytest.param(_CURSOR_FIGI, {"date": "2026-12-01T00:00:00Z"}, "", id="matching-figi"),
    pytest.param("ABC_DEF_TQBR", {"date": "2026-12-01T23:59:59.999999999Z"}, "", id="matching-ticker"),
    pytest.param(None, {"instrumentId": _CURSOR_UID}, "", id="unfiltered"),
])
def test_CursorChecksEachPageBeforeContinuing(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, cursor: str, instrument: str | None,
    extra: dict[str, str], error: str,
) -> None:
    """Reject a contradictory operation before following its cursor or returning a partial window."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send
    interval = OperationsRequest(START, INTERVAL.to_time, instrument_id=instrument)

    def Reply(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Keep the repeated first operation identical and vary only the selected page's new row."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("OperationsByCursor"):
            payload = json.loads(response.content)
            body = json.loads(request.body or b"{}")

            for row in payload["items"]:
                row.update(
                    instrumentUid=_CURSOR_UID, figi=_CURSOR_FIGI, ticker="ABC_DEF", classCode="TQBR",
                    state="OPERATION_STATE_EXECUTED", date="2026-12-02T03:00:00.000000000+03:00",
                )

                if row["id"] == ("operation-B" if cursor else "operation-A"):
                    row.update(extra)

            if error and body["cursor"] == cursor:
                payload.update(hasNext=True, nextCursor="forbidden")

            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Reply)

    with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
        request = CursorRequest(interval, limit=2, max_pages=3)

        if error:
            with pytest.raises(ValueError, match=error):
                client.ReadOperationsByCursor(request)

        else:
            result = client.ReadOperationsByCursor(request)
            assert [row["id"] for row in result.items] == ["operation-A", "operation-B"], "Lost a valid boundary row"

    bodies = [json.loads(call.body or b"{}") for call in calls[1:]]
    expected = [""] if error and not cursor else ["", "next"]
    assert [body["cursor"] for body in bodies] == expected, "Read continued past invalid evidence"
    assert all(
        "instrumentId" not in body if instrument is None else body.get("instrumentId") == instrument
        for body in bodies
    ), "The cursor filter changed"


@pytest.mark.parametrize("missing", ["positions", "operation", "operation-later"])
def test_MissingAccountScopeFailsClosed(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """A response cannot inherit account identity from the outbound request."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Unscoped(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        route = request.url or ""
        payload = json.loads(response.content)

        if missing == "positions" and route.endswith("GetSandboxPositions"):
            payload.pop("accountId")

        elif missing == "operation" and route.endswith(
            "GetSandboxOperationsByCursor"
        ):
            for item in payload["items"]:
                item.pop("brokerAccountId")

        elif missing == "operation-later" and route.endswith(
            "GetSandboxOperationsByCursor"
        ) and json.loads(request.body or b"{}")["cursor"]:
            for item in payload["items"]:
                item.pop("brokerAccountId")

        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Unscoped)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        with pytest.raises(ValueError, match="account scope"):
            if missing == "positions":
                client.ReadPositions()
            else:
                client.ReadOperationsByCursor(CursorRequest(INTERVAL, max_pages=3))
    assert len(calls) == (3 if missing == "operation-later" else 2)


@pytest.mark.parametrize("patch", [
    {"lotsRequested": None},
    {"lotsRequested": True},
    {"lotsRequested": "3"},
    {"quantity": 2.0},
    {"isPartial": True},
    {"partial": True},
    {"isConsistent": False},
    {"provider": "elsewhere"},
    {"environment": "live"},
    {"extraBond": {"aciValue": {**_Money("0"), "accountId": "other-account"}}},
    {"extraBond": {"aciValue": _Money("0"), "code": 3}},
    {"executedCommissionRub": _Money("2")},
    {"totalOrderAmount": _Money(str(2**63))},
    {"extraBond": False},
    {"aciValue": None, "extraBond": {"aciValue": _Money("2")}},
    {
        "aciValue": _Money("1"),
        "extraBond": {"aciValue": _Money("2")},
    },
])
def test_InvalidOrderPreviewFailsClosed(
    monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]
) -> None:
    """Require exact lots and one unambiguous nested bond accrued-interest value."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Invalid(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        response = original(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxOrderPrice"):
            payload = json.loads(response.content)
            payload.update(patch)

            if "lotsRequested" in patch and patch["lotsRequested"] is None:
                payload.pop("lotsRequested", None)

            response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Invalid)
    request = PreviewRequest(
        "instrument-A", TradeSide.BUY, 2, Quotation("10", "percent")
    )
    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises((TypeError, ValueError, RuntimeError)),
    ):
        client.ReadOrderPrice(request)
    assert len(calls) == 3


def test_PreviewRejectsBooleanQuantity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A true flag cannot corroborate one requested lot."""

    reply = {
        "initialOrderAmount": _Money("2000"),
        "totalOrderAmount": _Money("2003"),
        "executedCommission": _Money("3"),
        "lotsRequested": "1",
        "quantity": True,
    }
    calls = _Responses(monkeypatch, preview_reply=reply)
    request = PreviewRequest("instrument-A", TradeSide.BUY, 1, Quotation("10", "RUB"))

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="quantity"),
    ):
        client.ReadOrderPrice(request)

    assert len(calls) == 2, "The rejected preview dispatched an extra request"


@pytest.mark.parametrize("sandbox", [False, True])
def test_PreviewMoneyIgnoresCallerDecimalContext(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """Decode the exact int64/nano pair for each returned MoneyValue."""

    reply = {
        "initialOrderAmount": _Money("2000", 2),
        "totalOrderAmount": _Money("2003", 5),
        "executedCommission": _Money("3", 1),
        "serviceCommission": _Money("1", 1),
        "extraBond": {"aciValue": _Money("0", 1)},
        "lotsRequested": "2",
    }
    calls = _Responses(monkeypatch, preview_reply=reply)
    request = PreviewRequest("instrument-A", TradeSide.BUY, 2, Quotation("1000.000000001", "percent"))

    with localcontext(prec=4), TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
        result = client.ReadOrderPrice(request)

    assert result.clean_amount == Money("2000.000000002", "RUB"), "The clean amount lost a nanounit"
    assert result.total_amount == Money("2003.000000005", "RUB"), "The total amount lost precision"
    assert result.estimated_fee == Money("3.000000001", "RUB"), "The aggregate fee lost a nanounit"
    assert result.components[0].amount == Money("1.000000001", "RUB"), "A fee component lost a nanounit"
    assert result.accrued_interest == Money("0.000000001", "RUB"), "The bond accrual lost a nanounit"
    assert len(calls) == 3, "A single bond preview dispatched an extra request"


@pytest.mark.parametrize(("instrument", "lots", "unit"), [
    (" instrument-A", 1, "RUB"),
    ("instrument-A", 2**63, "RUB"),
    ("instrument-A", 1, "rub"),
])
def test_InvalidPreviewFieldsFailBeforeDiscovery(
    monkeypatch: pytest.MonkeyPatch, instrument: str, lots: int, unit: str,
) -> None:
    """Reject noncanonical identifiers, quantities and units before creating a transport."""

    def Bound(access: object) -> None:
        """Fail if an invalid preview reaches the discovery boundary."""

        pytest.fail("Invalid preview attempted account discovery")

    monkeypatch.setattr(tinvest_facade._PortfolioAccess, "_Bound", Bound)
    request = PreviewRequest(instrument, TradeSide.BUY, lots, Quotation("10", unit))

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="invalid T-Invest preview quantity or instrument|canonical price unit"),
    ):
        client.ReadOrderPrice(request)


def _ReadPreview(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, details: Mapping[str, object], *, unit: str = "percent",
    total: str = "2003", side: TradeSide = TradeSide.BUY,
) -> Money | None:
    """Capture both actual routes and request fields against a synthetic two-lot response."""

    route = "SandboxService/GetSandboxOrderPrice" if sandbox else "OrdersService/GetOrderPrice"
    percent = unit == "percent"
    reply = {
        "initialOrderAmount": _Money("2000"),
        "totalOrderAmount": _Money(total),
        "executedCommission": _Money("3"),
        "lotsRequested": "2",
        **details,
    }

    calls = _Responses(monkeypatch, preview_reply=reply)
    request = PreviewRequest("BOND", side, 2, Quotation(100, unit))

    try:
        with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
            result = client.ReadOrderPrice(request)

    finally:
        assert len(calls) == (3 if percent else 2), "unexpected I/O"
        assert (calls[0].url or "").endswith("UsersService/GetAccounts"), "incorrect account service"
        if percent:
            assert (calls[1].url or "").endswith("InstrumentsService/BondBy"), "missing bond terms"
        assert (calls[-1].url or "").endswith(route), "incorrect price service"
        body = calls[-1].body
        assert isinstance(body, (bytes, str)), "missing JSON body"
        assert json.loads(body) == {
            "accountId": ACCOUNT,
            "instrumentId": "BOND",
            "price": {"units": "1000" if percent else "100", "nano": 0},
            "direction": "ORDER_DIRECTION_BUY" if side is TradeSide.BUY else "ORDER_DIRECTION_SELL",
            "quantity": "2",
        }, "the submitted preview differs from the requested limit"

    assert result.request == request, "the preview lost its request scope"

    return result.accrued_interest


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("details", "total"), [
    ({}, "2003"),
    ({}, "2005"),
    ({"extraBond": None}, "2003"),
    ({"extraBond": {}}, "2003"),
    ({"extraBond": {"aciValue": None}}, "2003"),
    ({"extraBond": {"aciValue": {}}}, "2003"),
    ({"extraBond": {"nominalConversionRate": {"units": "1", "nano": 0}}}, "2003"),
    ({"aciValue": _Money("0")}, "2003"),
    ({"aciValue": _Money("2"), "extraBond": {}}, "2005"),
    ({"extraBond": {"aciValue": _Money("0")}, "extraFuture": {}}, "2003"),
    ({"extraBond": {"aciValue": _Money("0")}, "aciValue": _Money("2")}, "2003"),
    ({"extraBond": {"aciValue": dict(_Money("0"), currency="usd")}}, "2003"),
    ({"extraBond": {"aciValue": _Money("-1")}}, "2003"),
    ({"extraBond": {"aciValue": _Money(str(2**63))}}, "2003"),
    ({"extraBond": {"aciValue": _Money("0", 1_000_000_000)}}, "2003"),
])
def test_BondPreviewRequiresNestedAccrual(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, details: Mapping[str, object], total: str,
) -> None:
    """A matching total or an unexplained residual cannot supply missing bond evidence."""

    with pytest.raises((TypeError, ValueError)):
        _ReadPreview(monkeypatch, sandbox, details, total=total)


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("side", [TradeSide.BUY, TradeSide.SELL])
def test_BondPreviewPreservesExplicitZero(monkeypatch: pytest.MonkeyPatch, sandbox: bool, side: TradeSide) -> None:
    """A zero accrual is an observation on either side of the book."""

    details = {"extraBond": {"aciValue": {"currency": "rub"}, "nominalConversionRate": {"units": "0", "nano": 0}}}
    total = "2003" if side is TradeSide.BUY else "1997"
    assert _ReadPreview(monkeypatch, sandbox, details, side=side, total=total) == Money(0, "RUB"), "zero ACI was lost"


@pytest.mark.parametrize("sandbox", [False, True])
def test_BondPreviewKeepsAccrualOnce(monkeypatch: pytest.MonkeyPatch, sandbox: bool) -> None:
    """The provider value survives exactly once with a consistent optional extension."""

    details = {"extraBond": {"aciValue": _Money("2")}, "price": {"units": "1000"}}
    assert _ReadPreview(monkeypatch, sandbox, details, total="2005") == Money(2, "RUB"), "ACI changed with lot count"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("clean", ["98", "980"])
def test_BondAtNinetyEightPercent(monkeypatch: pytest.MonkeyPatch, sandbox: bool, clean: str) -> None:
    """Replay the reported scale error and the corrected 1,000 RUB nominal on both preview routes."""

    bond = {**_CATALOGUE_ROW, "currency": "rub", "nominal": _Money("1000")}
    calls = _Responses(
        monkeypatch, catalogue={"Bonds": [bond]}, bond_detail=bond,
        preview_reply={
            "initialOrderAmount": {"currency": "rub", "units": clean},
            "totalOrderAmount": _Money("987"),
            "executedCommission": _Money("3"), "lotsRequested": "1",
            "extraBond": {"aciValue": _Money("10"), "nominalConversionRate": {"units": "0", "nano": 0}},
        },
    )
    request = PreviewRequest(_CATALOGUE_FIGI, TradeSide.SELL, 1, Quotation(98, "percent"))

    with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client:
        if clean == "980":
            result = client.ReadOrderPrice(request)
            assert result.request == request and result.clean_amount == Money(980, "RUB")
            assert result.total_amount == Money(987, "RUB") and result.estimated_fee == Money(3, "RUB")
            assert result.accrued_interest == Money(10, "RUB") and result.nominal_conversion_rate is None
        else:
            with pytest.raises(ValueError, match="clean amount"):
                client.ReadOrderPrice(request)

    assert [call.url.rsplit("/", 1)[-1] for call in calls if call.url] == [
        "GetAccounts", *_CATALOGUE_GROUPS, "BondBy", "GetSandboxOrderPrice" if sandbox else "GetOrderPrice",
    ]
    assert json.loads(calls[-2].body) == {"idType": "INSTRUMENT_ID_TYPE_UID", "id": _CATALOGUE_UID}
    assert json.loads(calls[-1].body)["instrumentId"] == _CATALOGUE_UID
    assert json.loads(calls[-1].body)["price"] == {"units": "980", "nano": 0}


@pytest.mark.parametrize("operation", ["ReadOrderPrice", "ReadMaxLots"])
@pytest.mark.parametrize("shared", [False, True])
def test_TypedPriceAndCapacityRequireUniqueFIGI(monkeypatch, operation, shared):
    preview = operation == "ReadOrderPrice"
    rival = dict(_CATALOGUE_ROW, uid="00000000-0000-4000-8000-000000000312", lot=10)
    calls = _Responses(
        monkeypatch, catalogue={"Shares": [_CATALOGUE_ROW], "Etfs": [rival] if shared else []},
        preview_reply={
            "initialOrderAmount": _Money("10"), "totalOrderAmount": _Money("11"),
            "executedCommission": _Money("1"), "lotsRequested": "1",
        },
    )
    price = Quotation(10, "RUB")
    request = (PreviewRequest(_CATALOGUE_FIGI, TradeSide.BUY, 1, price) if preview
               else MaxLotsRequest(_CATALOGUE_FIGI, price))

    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        read = getattr(client, operation)
        if shared:
            with pytest.raises(ValueError):
                read(request)
        else:
            result = read(request)
            if preview:
                assert result.request == request and result.total_amount == Money(11, "RUB")
            else:
                assert result.buy_max_lots == 7 and result.sell_max_lots == 5

    routes = ["GetAccounts", *_CATALOGUE_GROUPS]
    if not shared:
        routes.append("GetSandboxOrderPrice" if preview else "GetSandboxMaxLots")
        body = json.loads(calls[-1].body)
        assert body["instrumentId"] == _CATALOGUE_UID
        assert body["price"] == {"units": "10", "nano": 0}
    assert [call.url.rsplit("/", 1)[-1] for call in calls if call.url] == routes


@pytest.mark.parametrize("echo", [None, {}, {"units": "77", "nano": 0}, {"units": "100", "nano": 1},
                                  {"units": "100", "nano": False}, _Money("100")])
def test_OrderPreviewRejectsInvalidPriceExtension(monkeypatch: pytest.MonkeyPatch, echo: object) -> None:
    """Only an exact Quotation may corroborate a limit when an extension echoes it."""

    with pytest.raises((TypeError, ValueError)):
        _ReadPreview(monkeypatch, True, {"extraBond": {"aciValue": _Money("0")}, "price": echo})


def test_CashPreviewHasNoBondAccrual(monkeypatch: pytest.MonkeyPatch) -> None:
    """A regular cash quote has no bond field and does not synthesize a zero."""

    assert _ReadPreview(monkeypatch, False, {}, unit="RUB") is None, "a cash quote acquired synthetic ACI"


def test_CashPreviewRejectsFuturesEvidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Futures evidence belongs to a points quote."""

    with pytest.raises(ValueError, match="futures extension"):
        _ReadPreview(monkeypatch, False, {"extraFuture": {}}, unit="RUB")


def test_SandboxFuturesPreviewKeepsNotionalSeparateFromMargin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replay the public BRF7 notional with synthetic margin, total and fee evidence."""

    # Apply the cash per tick from the same observation as the public BRF7 bid.
    # The preview wire contract carries neither tick terms nor their observation time.
    points = Decimal("88.67")
    notional = Money(points / Decimal("0.01") * Decimal("8.32852"), "RUB")
    reply = {
        "lotsRequested": "1",
        "initialOrderAmount": _Money("73848", 986_840_000),
        "totalOrderAmount": _Money("15002", 500_000_000),
        "executedCommission": _Money("2", 500_000_000),
        "extraFuture": {"initialMargin": _Money("15000")},
    }
    calls = _Responses(monkeypatch, preview_reply=reply)
    request = PreviewRequest("00000000-0000-4000-8000-000000000001", TradeSide.SELL, 1, Quotation(points, "points"))

    with localcontext(prec=4), TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        result = client.ReadOrderPrice(request)

    route = "SandboxService/GetSandboxOrderPrice"
    assert len(calls) == 2 and (calls[0].url or "").endswith("UsersService/GetAccounts"), "Unexpected sandbox I/O"
    assert calls[1].method == "POST" and calls[1].url == (
        f"https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1.{route}"
    ), "The preview left the sandbox price route"
    body = calls[1].body
    assert isinstance(body, (bytes, str)), "The preview request has no JSON body"
    assert json.loads(body) == {
        "accountId": ACCOUNT, "instrumentId": request.instrument_id, "quantity": "1",
        "direction": "ORDER_DIRECTION_SELL", "price": {"units": "88", "nano": 670_000_000},
    }, "The requested points or lot count changed on the wire"
    assert result.request == request and result.scope.source == route, "The preview lost its request scope"
    assert result.clean_amount == notional == Money("73848.98684", "RUB"), "The contract notional changed"
    assert result.total_amount == Money("15002.5", "RUB"), "The provider total was reconstructed from the notional"
    assert result.EstimatedCharge == Money("2.5", "RUB"), "Collateral must stay outside the fee estimate"


@pytest.mark.parametrize("unit", ["RUB", "points"])
def test_OtherQuoteConventionsRejectBondEvidence(monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    """Bond evidence cannot be attached to a cash or futures quote."""

    with pytest.raises(ValueError, match="non-bond"):
        _ReadPreview(monkeypatch, False, {"extraBond": {"aciValue": _Money("0")}}, unit=unit)


@pytest.mark.parametrize(("continuation", "expected"), [
    pytest.param("", [""], id="missing"),
    pytest.param("repeat", ["", "repeat"], id="same"),
])
def test_CursorLoopOrMissingContinuationFailsClosed(
    monkeypatch: pytest.MonkeyPatch, continuation: str, expected: list[str],
) -> None:
    """A missing continuation fails on page one. A loop requires actually following the first cursor."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Loop(
        adapter: object, request: requests.PreparedRequest, **options: Any
    ) -> requests.Response:
        """Serve a missing cursor or the same nonempty continuation on both pages."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("GetSandboxOperationsByCursor"):
            response._content = json.dumps(
                {
                    "accountId": ACCOUNT,
                    "items": [],
                    "hasNext": True,
                    "nextCursor": continuation,
                }
            ).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Loop)

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="cursor"),
    ):
        client.ReadOperationsByCursor(CursorRequest(INTERVAL, max_pages=3))

    assert [(call.url or "").split(".")[-1] for call in calls] == [
        "UsersService/GetAccounts", *(["SandboxService/GetSandboxOperationsByCursor"] * len(expected)),
    ], "Pagination stopped on the wrong page or sent an unrelated request"
    assert [json.loads(call.body or b"{}")["cursor"] for call in calls[1:]] == expected, "Wrong continuation sent"


def test_RequestValidationPerformsNoIO(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _Responses(monkeypatch)
    with pytest.raises(ValueError, match="increasing"):
        OperationsRequest(START, START)
    with pytest.raises(ValueError, match="page bound"):
        CursorRequest(INTERVAL, max_pages=0)
    with pytest.raises(ValueError, match="positive"):
        MaxLotsRequest("instrument-A", Quotation(0, "RUB"))

    with pytest.raises(ValueError, match="currency"):
        MaxLotsRequest("instrument-A", Quotation(10, "invalid"))
    assert calls == []


def test_HistoryRejectsUnknownStateBeforeBinding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject unsupported provider enum names before attempting discovery."""

    calls = _Responses(monkeypatch)
    interval = OperationsRequest(START, START + timedelta(days=1))
    object.__setattr__(interval, "state", "OPERATION_STATE_UNKNOWN")

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="operation state"),
    ):
        client.ReadOperations(interval)

    assert calls == [], "An unknown provider enum triggered account discovery"


@pytest.mark.parametrize(("mode", "extra"), [
    ("range", {"hasNext": True, "nextCursor": "another-page"}),
    ("cursor", {"nextPageToken": "another-page"}),
    ("cursor", {"isPartial": True}),
    ("oversized", {}),
])
def test_RejectIncompleteHistoryBeforeContinuing(
    monkeypatch: pytest.MonkeyPatch, mode: str, extra: dict[str, object],
) -> None:
    """A response must respect the selected history contract and requested batch limit."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Invalid(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any,
    ) -> requests.Response:
        """Change the first history envelope without adding extra transport calls."""

        response = original(adapter, request, **options)
        body = json.loads(request.body or b"{}")

        if "GetSandboxOperations" in (request.url or "") and not body.get("cursor"):
            payload = json.loads(response.content) | extra

            if mode == "oversized":
                payload["items"].append({"id": "operation-C", "brokerAccountId": ACCOUNT})

            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Invalid)

    with (
        TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client,
        pytest.raises(ValueError, match="incomplete|page limit"),
    ):
        if mode == "range":
            client.ReadOperations(INTERVAL)

        else:
            client.ReadOperationsByCursor(CursorRequest(INTERVAL, limit=1))

    assert len(calls) == 2, "Invalid history caused another provider request"


@pytest.mark.parametrize(
    ("operation", "payload"),
    [
        (tinvest_facade._READ_POSITIONS, object()),
        (tinvest_facade._READ_OPERATIONS, None),
        (tinvest_facade._READ_CURSOR, None),
        (tinvest_facade._READ_WITHDRAW, object()),
        (tinvest_facade._READ_ORDER_PRICE, None),
        (tinvest_facade._READ_MAX_LOTS, None),
    ],
)
def test_InvalidFacadeReadFailsBeforeBinding(
    monkeypatch: pytest.MonkeyPatch, operation: object, payload: object,
) -> None:
    """Reject invalid request shapes before transport creation or account discovery."""

    bound: list[bool] = []

    def Bound(access: object) -> object:
        bound.append(True)
        raise AssertionError("invalid request attempted account binding")

    monkeypatch.setattr(tinvest_facade._PortfolioAccess, "_Bound", Bound)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        with pytest.raises(TypeError, match="Invalid T-Invest read request"):
            client._access.Invoke(operation, payload)

    assert bound == []


def test_MalformedFacadeReadFailsBeforeBinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revalidate exact request graphs before any account or transport work."""

    class Text(str):
        pass

    class ForgedInterval(OperationsRequest):
        pass

    class ForgedQuotation(Quotation):
        pass

    class MutableZone(tzinfo):
        def utcoffset(self, value: datetime | None) -> timedelta:
            return timedelta()

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta()

    reversed_interval = OperationsRequest(START, START + timedelta(days=1))
    object.__setattr__(reversed_interval, "to_time", START)
    zero_cursor = CursorRequest(INTERVAL)
    object.__setattr__(zero_cursor, "limit", 0)
    zero_lots = PreviewRequest(
        "instrument-A", TradeSide.BUY, 2, Quotation("10", "RUB")
    )
    object.__setattr__(zero_lots, "lots", 0)
    empty_instrument = MaxLotsRequest("instrument-A")
    object.__setattr__(empty_instrument, "instrument_id", "")
    custom_zone = OperationsRequest(
        datetime(2026, 12, 1, tzinfo=MutableZone()),
        datetime(2026, 12, 2, tzinfo=MutableZone()),
    )
    candidates = (
        (tinvest_facade._READ_OPERATIONS, reversed_interval),
        (tinvest_facade._READ_CURSOR, zero_cursor),
        (tinvest_facade._READ_ORDER_PRICE, zero_lots),
        (tinvest_facade._READ_MAX_LOTS, empty_instrument),
        (tinvest_facade._READ_OPERATIONS, custom_zone),
        (
            tinvest_facade._READ_CURSOR,
            CursorRequest(ForgedInterval(START, START + timedelta(days=1))),
        ),
        (
            tinvest_facade._READ_ORDER_PRICE,
            PreviewRequest(
                "instrument-A",
                TradeSide.BUY,
                1,
                ForgedQuotation("10", "RUB"),
            ),
        ),
        (tinvest_facade._READ_MAX_LOTS, MaxLotsRequest(Text("instrument-A"))),
    )
    bound: list[bool] = []

    def Bound(access: object) -> object:
        bound.append(True)
        raise AssertionError("malformed request attempted account binding")

    monkeypatch.setattr(tinvest_facade._PortfolioAccess, "_Bound", Bound)
    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        for operation, payload in candidates:
            with pytest.raises((TypeError, ValueError)):
                client._access.Invoke(operation, payload)

    assert bound == []


@pytest.mark.parametrize("wire", [_Money("-1"), _Money("0", -1)])
def test_RejectNegativePositionReserves(monkeypatch: pytest.MonkeyPatch, wire: dict[str, object]) -> None:
    """Reject negative cash reservations while preserving signed balances."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Negative(adapter: Any, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Replace only the reserved cash in a valid positions response."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith("GetSandboxPositions"):
            payload = json.loads(response.content)
            payload["blocked"] = [wire]
            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Negative)

    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        with pytest.raises(ValueError, match="nonnegative"):
            client.ReadPositions()

    assert len(calls) == 2, "A rejected position snapshot must not trigger more reads"


def test_ReadPricePrecisionBeforeDiscovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject fractions of a nanounit before binding the account."""

    calls = _Responses(monkeypatch)
    price = Quotation("1.0000000001", "RUB")

    with TInvest(token=TOKEN, sandbox=True, accountId=ACCOUNT) as client:
        with pytest.raises(ValueError, match="billionths"):
            client.ReadMaxLots(MaxLotsRequest("instrument-A", price))

        with pytest.raises(ValueError, match="billionths"):
            client.ReadOrderPrice(PreviewRequest("instrument-A", TradeSide.BUY, 1, price))

    assert not calls, "Unrepresentable prices must fail before discovery"


def test_HistoryUsesAbsoluteTimeAcrossClockChanges() -> None:
    """Compare actual instants during a fold and reject skipped local times."""

    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
    second = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
    interval = OperationsRequest(first, second)
    assert interval.to_time.astimezone(UTC) - interval.from_time.astimezone(UTC) == timedelta(minutes=30)

    with pytest.raises(ValueError, match="increasing"):
        OperationsRequest(second, first)

    for fold in (0, 1):
        gap = datetime(2026, 3, 8, 2, 30, tzinfo=zone, fold=fold)

        with pytest.raises(ValueError, match="nonexistent"):
            OperationsRequest(gap, first)


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize(("route", "field", "extra"), [
    ("Positions", "", {"isPartial": True}),
    ("Positions", "securities", {"isConsistent": False}),
    ("Positions", "", {"isPartial": 0}),
    ("Positions", "", {"provider": "unrelated"}),
    ("WithdrawLimits", "", {"environment": "unrelated"}),
    ("WithdrawLimits", "", {"isConsistent": False}),
    ("WithdrawLimits", "blocked", {"partial": True}),
    ("WithdrawLimits", "", {"nextCursor": "more"}),
    ("MaxLots", "buyMarginLimits", {"hasNext": True}),
    ("MaxLots", "", {"instrumentId": "instrument-B"}),
    ("MaxLots", "sellLimits", {"instrumentId": "instrument-B"}),
    ("MaxLots", "", {"price": {"units": "10", "nano": 1}}),
    ("MaxLots", "", {"currency": "usd"}),
])
def test_RejectInconsistentReadEvidence(
    monkeypatch: pytest.MonkeyPatch, sandbox: bool, route: str, field: str, extra: dict[str, object],
) -> None:
    """Reject explicit contradictions even when all balances and ceilings look usable."""

    calls = _Responses(monkeypatch)
    original = requests.adapters.HTTPAdapter.send

    def Contradiction(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any,
    ) -> requests.Response:
        """Alter the selected response, leaving account discovery intact."""

        response = original(adapter, request, **options)

        if (request.url or "").endswith(route):
            payload = json.loads(response.content)
            record = payload[field] if field else payload

            if isinstance(record, list):
                record = record[0]

            record.update(extra)
            response._content = json.dumps(payload).encode()

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Contradiction)

    with TInvest(token=TOKEN, sandbox=sandbox, accountId=ACCOUNT) as client, pytest.raises(ValueError):
        if route == "Positions":
            client.ReadPositions()

        elif route == "WithdrawLimits":
            client.ReadWithdrawLimits()

        else:
            client.ReadMaxLots(MaxLotsRequest("instrument-A", Quotation("10", "RUB")))

    assert len(calls) == 2 and (calls[-1].url or "").endswith(route)
