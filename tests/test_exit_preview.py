"""Verify opt-in limit previews at the HTTP boundary and during offline replay."""

import json
import tracemalloc
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns
from typing import Any
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests

from tksbrokerapi.client import BrokerClient
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentKind,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest import portfolio, preview
from tksbrokerapi.cost_evidence import (
    PREVIEW_ORDER_COST,
    EvidenceScope,
    OrderPricePreview,
    PreviewRequest,
    TradeSide,
)
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import ExitBasis, ExitSale, FeeOrigin
from tksbrokerapi.portfolio_exit import ExitPlan, ExitSelection, PreviewIssue
from tksbrokerapi.tinvest import TInvest

_NOW = datetime(2026, 12, 15, 11, tzinfo=UTC)
_SCOPE = AccountRef("t-invest", Environment.SANDBOX, "fixture-account")
_BASIS = ExitBasis(
    "A", InstrumentKind.SHARE, 20, _NOW - timedelta(days=1), "allocated",
    Money(2000, "RUB"), OrderCharges(posted_fee=Money(2, "RUB")), receipts=(),
)
_SALE = ExitSale(
    "A", 20, _NOW + timedelta(hours=1), "scenario", Quotation("110.25", "RUB"), OrderCharges(),
)
_ITEM = ExitSelection(NativeIdentifier("instrument_uid", "A"), 2, 10, _BASIS, _SALE)
_PLAN = ExitPlan(_SCOPE, (_ITEM, _ITEM))
_REQUEST = PreviewRequest("A", TradeSide.SELL, 2, Quotation("110.25", "RUB"))


def _Cash(units: str, currency: str = "rub") -> dict[str, object]:
    """Return one exact MoneyValue."""

    return {"currency": currency, "units": units, "nano": 0}


def _Record(
    monkeypatch: pytest.MonkeyPatch, *, patch: dict[str, object] | None = None,
    at: datetime = _NOW, kind: str = "share", preview_wire: tuple[int, bytes] | None = None,
    bond_terms: dict[str, object] | None = None,
) -> list[requests.PreparedRequest]:
    """Return independent responses for each read. Reject every other operation."""

    calls: list[requests.PreparedRequest] = []

    for module, stamp in ((portfolio, _NOW), (preview, at)):
        clock = Mock()
        clock.now.return_value = stamp
        monkeypatch.setattr(module, "datetime", clock)

    def Send(adapter: object, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Record the final request without opening a socket."""

        calls.append(request)
        route = (request.url or "").split(".")[-1]
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        body: dict[str, object]

        if route == "UsersService/GetAccounts":
            body = {"accounts": [{
                "id": _SCOPE.account_id, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
            }]}
        elif route in {"OperationsService/GetPortfolio", "SandboxService/GetSandboxPortfolio"}:
            body = {"accountId": _SCOPE.account_id, "positions": [{
                "instrumentUid": "A", "instrumentType": kind, "quantity": {"units": "20", "nano": 0},
                "quantityLots": {"units": "2", "nano": 0},
            }]}
        elif route == "InstrumentsService/BondBy":
            body = {"instrument": bond_terms if bond_terms is not None else {
                "uid": "A", "figi": "A", "lot": 10, "currency": "rub", "nominal": _Cash("125"),
            }}
        else:
            assert route in {"OrdersService/GetOrderPrice", "SandboxService/GetSandboxOrderPrice"}
            body = {
                "initialOrderAmount": _Cash("2205"), "totalOrderAmount": _Cash("2202"),
                "executedCommission": _Cash("3"), "executedCommissionRub": _Cash("3"),
                "serviceCommission": _Cash("1"), "dealCommission": _Cash("2"), "lotsRequested": "2",
                **(patch or {}),
            }

        response = requests.Response()
        response.request = request
        response.url = request.url or ""
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        response._content_consumed = True

        if preview_wire is not None and route.endswith("OrderPrice"):
            response.status_code, response._content = preview_wire

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    return calls


@pytest.mark.parametrize("side", tuple(TradeSide))
@pytest.mark.parametrize("sandbox", [False, True])
def test_PreviewLimit(monkeypatch: pytest.MonkeyPatch, side: TradeSide, sandbox: bool) -> None:
    """Verify exact payload, official origin and separate live and sandbox routes."""

    calls = _Record(monkeypatch)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=sandbox) as client:
        value = client.PreviewOrderCost(replace(_REQUEST, side=side))

    assert value.estimated_fee == Money(3, "RUB")
    assert value.scope.account.environment is (Environment.SANDBOX if sandbox else Environment.LIVE)
    assert value.scope.observed_at == _NOW
    route = "SandboxService/GetSandboxOrderPrice" if sandbox else "OrdersService/GetOrderPrice"
    host = "sandbox-invest-public-api" if sandbox else "invest-public-api"
    recorded = [item for item in calls if not (item.url or "").endswith("UsersService/GetAccounts")]
    assert len(recorded) == 1
    assert recorded[0].url == f"https://{host}.tbank.ru/rest/tinkoff.public.invest.api.contract.v1.{route}"
    assert isinstance(recorded[0].body, (bytes, str))
    assert json.loads(recorded[0].body) == {
        "accountId": _SCOPE.account_id, "instrumentId": "A", "quantity": "2",
        "direction": f"ORDER_DIRECTION_{side.value.upper()}", "price": {"units": "110", "nano": 250000000},
    }


def test_AutomaticSelectionScopesPreview(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind a token-only preview to the one verified account before dispatch."""

    calls = _Record(monkeypatch)

    with TInvest(token="fixture-token", sandbox=True) as client:
        value = client.PreviewOrderCost(_REQUEST)
        selection = client.Selection

    assert selection is not None and selection.account == _SCOPE
    assert value.scope.account == _SCOPE
    assert [(call.url or "").split(".")[-1] for call in calls] == [
        "UsersService/GetAccounts", "SandboxService/GetSandboxOrderPrice",
    ]


@pytest.mark.parametrize("method", ["PreviewOrderCost", "ReadOrderPrice"])
def test_PreviewDetachesBeforeAccountDiscovery(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """Account discovery cannot change the instrument, lot count or price sent later."""

    calls = _Record(monkeypatch)
    send = requests.adapters.HTTPAdapter.send
    original = replace(_REQUEST, limit_price=Quotation("110.25", "RUB"))

    def Discover(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any,
    ) -> requests.Response:
        """Change the caller's object before the broker returns its account directory."""

        if (request.url or "").endswith("UsersService/GetAccounts"):
            object.__setattr__(original, "instrument_id", "B")
            object.__setattr__(original, "lots", 3)
            object.__setattr__(original.limit_price, "value", Quotation(120, "RUB").value)

        return send(adapter, request, **options)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Discover)

    with TInvest(token="fixture-token", sandbox=True) as client:
        value = getattr(client, method)(original)

    assert len(calls) == 2 and original.lots == 3, "The discovery callback did not run exactly once"
    assert isinstance(calls[1].body, (bytes, str))
    payload = json.loads(calls[1].body)
    assert payload["instrumentId"] == "A" and payload["quantity"] == "2", "Discovery changed the order preview"
    assert payload["price"] == {"units": "110", "nano": 250000000}, "Discovery changed the limit"
    assert value.request == _REQUEST, "The returned evidence lost the original request"


@pytest.mark.parametrize("bond", [None, {}, {"aciValue": None}, {"nominalConversionRate": {"units": "1", "nano": 0}}])
def test_BondPreviewRequiresObservedAccrual(monkeypatch: pytest.MonkeyPatch, bond: object) -> None:
    """A matching total cannot substitute for explicit accrued interest, including zero."""

    calls = _Record(monkeypatch, patch={"extraBond": bond})
    request = replace(_REQUEST, limit_price=Quotation("88.2", "percent"))

    with TInvest(token="fixture-token", sandbox=True) as client, pytest.raises(ValueError, match="extraBond"):
        client.PreviewOrderCost(request)

    assert len(calls) == 3, "Incomplete evidence led to additional reads"


def test_PreviewSnapshotsRequestAndAccountBeforeTransport() -> None:
    """A transport callback cannot retarget the request or returned account scope."""

    account = AccountRef("t-invest", Environment.SANDBOX, "fixture-account")
    config = SessionConfig(account, "https://sandbox.invalid")
    request = PreviewRequest("A", TradeSide.SELL, 2, Quotation("110.25", "RUB"))
    calls: list[tuple[str, dict[str, object]]] = []

    def Post(url: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((url, dict(payload)))
        object.__setattr__(account, "account_id", "other-account")
        object.__setattr__(request, "instrument_id", "B")
        object.__setattr__(request, "lots", 3)
        object.__setattr__(request, "limit_price", Quotation("120", "RUB"))

        return {
            "initialOrderAmount": _Cash("2205"), "totalOrderAmount": _Cash("2202"),
            "executedCommission": _Cash("3"), "executedCommissionRub": _Cash("3"),
            "lotsRequested": "2",
        }

    value = preview.ReadOrderPrice(config, request, Post)

    assert calls == [(
        (
            "https://sandbox.invalid/tinkoff.public.invest.api.contract.v1."
            "SandboxService/GetSandboxOrderPrice"
        ),
        {
            "accountId": "fixture-account", "instrumentId": "A", "quantity": "2",
            "direction": "ORDER_DIRECTION_SELL", "price": {"units": "110", "nano": 250000000},
        },
    )]
    assert value.request == PreviewRequest("A", TradeSide.SELL, 2, Quotation("110.25", "RUB"))
    assert value.scope.account == AccountRef("t-invest", Environment.SANDBOX, "fixture-account")


def test_PreviewRejectsStatefulResponseMappingBeforeConsumption() -> None:
    """Provider response mappings must not change between validation and decoding."""

    class StatefulResponse(dict[str, object]):
        pass

    config = SessionConfig(_SCOPE, "https://sandbox.invalid")

    def Post(url: str, payload: dict[str, object]) -> dict[str, object]:
        assert url and payload

        return StatefulResponse({
            "initialOrderAmount": _Cash("2205"), "totalOrderAmount": _Cash("2202"),
            "executedCommission": _Cash("3"), "lotsRequested": "2",
        })

    with pytest.raises(TypeError, match="exact T-Invest order preview object"):
        preview.ReadOrderPrice(config, _REQUEST, Post)


def test_OfficialLimitMessages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compare the prepared request and decoded response with independently checked messages."""

    path = Path(__file__).with_name("fixtures") / "orders_GetOrderPrice.json"
    contract = json.loads(path.read_text(encoding="utf-8"))
    calls = _Record(monkeypatch, patch=contract["GetOrderPriceResponse"], bond_terms={
        "figi": "A", "lot": 1, "currency": "rub", "nominal": {"units": "1000", "currency": "rub"},
    })
    request = PreviewRequest("A", TradeSide.BUY, 2, Quotation("99.22", "percent"))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        value = client.PreviewOrderCost(request)

    assert isinstance(calls[-1].body, (bytes, str))
    assert json.loads(calls[-1].body) == contract["GetOrderPriceRequest"]
    assert value.accrued_interest == Money(1, "RUB") and value.estimated_fee == Money("5.96", "RUB")
    assert value.request == request and value.request.limit_price == Quotation("99.22", "percent")


def test_OneEstimateAndOfflineProjection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single provisional fee covers both duplicate selections and all future renders."""

    calls = _Record(monkeypatch)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)

    before = len(calls)
    row, = exits.rows
    assert isinstance(row.preview, OrderPricePreview) and row.preview.request == _REQUEST
    assert row.result is not None and row.result.sale_fee_origin is FeeOrigin.ESTIMATE
    assert row.result.sale_fee == Money(3, "RUB")
    assert row.result.acquisition_fee == Money(2, "RUB")
    assert row.result.net_proceeds == Money(2202, "RUB")
    assert row.result.break_even_quote is None
    assert "_exit_context" not in asdict(row.preview.request)
    assert row.preview.scope.observed_at < _SALE.at
    original, = _PLAN.Estimate(exits.snapshot).rows
    assert original.WithPreview(exits.snapshot, row.preview) == row

    rescheduled = replace(_ITEM, sale=replace(_SALE, at=_SALE.at + timedelta(minutes=30)))
    alternative, = ExitPlan(_SCOPE, (rescheduled,)).Estimate(exits.snapshot).rows
    rejected = alternative.WithPreview(exits.snapshot, row.preview)
    assert rejected.preview is PreviewIssue.INVALID
    assert alternative.WithPreview(exits.snapshot, deepcopy(row.preview)).preview is PreviewIssue.INVALID
    assert rejected.result is not None and rejected.result.clean_sale == Money(2205, "RUB")
    assert rejected.result.net_proceeds is None

    tomorrow = replace(_ITEM, sale=replace(_SALE, at=_NOW + timedelta(days=1)))
    later, = ExitPlan(_SCOPE, (tomorrow,)).Estimate(exits.snapshot).rows
    assert later.WithPreview(exits.snapshot, row.preview).preview is PreviewIssue.STALE
    assert _SALE.charges.estimated_fee is None
    assert exits.Project() == exits.Project()
    assert _PLAN.Estimate(exits.snapshot).rows[0].preview is None
    assert len(calls) == before
    assert [item.url.split(".")[-1] for item in calls if item.url and "UsersService" not in item.url] == [
        "SandboxService/GetSandboxPortfolio", "SandboxService/GetSandboxOrderPrice",
    ]


def test_RetainedPreviewMutationCannotRewriteProjection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the original preview independent when matching retained results are forged later."""

    calls = _Record(monkeypatch)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)

    before = len(calls)
    original = exits.Project()
    row, = exits.rows
    assert isinstance(row.preview, OrderPricePreview)
    object.__setattr__(row.preview, "estimated_fee", Money(4, "RUB"))
    object.__setattr__(row.preview, "total_amount", Money(2201, "RUB"))
    plain, = _PLAN.Estimate(exits.snapshot).rows
    forged = plain.WithPreview(exits.snapshot, row.preview)
    object.__setattr__(row, "result", forged.result)
    object.__setattr__(row, "status", forged.status)
    object.__setattr__(row, "reasons", forged.reasons)

    with pytest.raises(ValueError, match="retained preview evidence changed"):
        exits.Project()

    assert original.data["rows"][0]["sale_fee"] == Money(3, "RUB").amount
    assert len(calls) == before


def test_RescheduledFacadeEstimateReadsAnotherPreview(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow a fresh quote for a changed sale time without reusing the prior scenario's evidence."""

    calls = _Record(monkeypatch)
    later = replace(_ITEM, sale=replace(_SALE, at=_SALE.at + timedelta(minutes=30)))
    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        original, = client.EstimateExits(_PLAN, preview_fees=True).rows
        changed, = client.EstimateExits(ExitPlan(_SCOPE, (later,)), preview_fees=True).rows

    assert isinstance(original.preview, OrderPricePreview) and isinstance(changed.preview, OrderPricePreview)
    assert changed.result is not None and changed.result.net_proceeds == Money(2202, "RUB")
    assert [(call.url or "").rsplit("/", 1)[-1] for call in calls] == [
        "GetAccounts", "GetSandboxPortfolio", "GetSandboxOrderPrice", "GetSandboxPortfolio", "GetSandboxOrderPrice",
    ]


@pytest.mark.parametrize(("patch", "issue"), [
    ({"executedCommission": {**_Cash("3"), "accountId": "foreign"}}, PreviewIssue.INVALID),
    ({"executedCommission": {**_Cash("3"), "lotsRequested": "3"}}, PreviewIssue.INVALID),
    ({"executedCommissionRub": _Cash("4")}, PreviewIssue.INVALID),
    ({"executedCommissionRub": _Cash("-3")}, PreviewIssue.INVALID),
    ({"executedCommissionRub": _Cash("3", "usd")}, PreviewIssue.INVALID),
    ({"executedCommissionRub": {**_Cash("3"), "nano": 1_000_000_000}}, PreviewIssue.INVALID),
    ({"totalOrderAmount": {**_Cash("2202"), "brokerAccountId": "foreign"}}, PreviewIssue.INVALID),
    ({"price": {"units": "110", "nano": 250000000, "currency": "usd"}}, PreviewIssue.INVALID),
    ({"quantity": "3"}, PreviewIssue.INVALID), ({"isConsistent": False}, PreviewIssue.INVALID),
    ({"extraBond": {"aciValue": _Cash("1")}}, PreviewIssue.INVALID),
    ({"extraBond": {}}, PreviewIssue.INVALID), ({"totalOrderAmount": _Cash("1")}, PreviewIssue.INVALID),
    ({"extraFuture": {"initialMargin": _Cash("1")}}, PreviewIssue.INVALID),
    ({"lotsRequested": "3"}, PreviewIssue.INVALID), ({"lotsRequested": None}, PreviewIssue.INVALID),
    ({"accountId": "B"}, PreviewIssue.INVALID), ({"environment": "live"}, PreviewIssue.INVALID),
    ({"direction": "ORDER_DIRECTION_BUY"}, PreviewIssue.INVALID), ({"instrumentId": "B"}, PreviewIssue.INVALID),
    ({"price": {"units": "110", "nano": 0}}, PreviewIssue.INVALID), ({"partial": True}, PreviewIssue.INVALID),
    ({"initialOrderAmount": _Cash("2204")}, PreviewIssue.INVALID),
    ({"executedCommission": None}, PreviewIssue.INVALID), ({"executedCommission": _Cash("3", "usd")}, PreviewIssue.INVALID),
    ({"error": "private provider message"}, PreviewIssue.UNAVAILABLE),
])
def test_UnknownIsNotFree(
    monkeypatch: pytest.MonkeyPatch, patch: dict[str, object], issue: PreviewIssue,
) -> None:
    """Preserve independent components on incomplete, inconsistent or failed previews."""

    calls = _Record(monkeypatch, patch=patch)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)

    row, = exits.rows
    assert row.preview is issue and issue.value in row.reasons
    assert row.result is not None and row.result.clean_sale == Money(2205, "RUB")
    assert row.result.sale_fee is None and row.result.net_proceeds is None
    assert "private provider message" not in str(exits.Project())
    assert sum("OrderPrice" in (call.url or "") for call in calls) == 1


@pytest.mark.parametrize(("wire", "issue"), [
    ((200, b"{invalid json"), PreviewIssue.INVALID),
    ((206, b"{}"), PreviewIssue.INVALID),
    ((403, b"{}"), PreviewIssue.UNAVAILABLE),
])
def test_PreviewDistinguishesInvalidPayloadFromUnavailableResponse(
    monkeypatch: pytest.MonkeyPatch, wire: tuple[int, bytes], issue: PreviewIssue,
) -> None:
    """Keep the known sale proceeds and report the reason a wire reply cannot establish a fee."""

    calls = _Record(monkeypatch, preview_wire=wire)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)

    row, = exits.rows
    assert row.preview is issue and issue.value in row.reasons
    assert row.result is not None and row.result.clean_sale == Money(2205, "RUB")
    assert row.result.sale_fee is None and row.result.net_proceeds is None
    assert exits.Project() == exits.Project()
    assert [(call.url or "").rsplit("/", 1)[-1] for call in calls] == [
        "GetAccounts", "GetSandboxPortfolio", "GetSandboxOrderPrice",
    ]


@pytest.mark.parametrize("error", [{"code": 13}, {"error": "private provider message"}])
def test_PreviewPriceWithEmbeddedError(monkeypatch: pytest.MonkeyPatch, error: dict[str, object]) -> None:
    """A matching numerical echo cannot override an error in the same record."""

    price = {"units": "110", "nano": 250_000_000, **error}
    calls = _Record(monkeypatch, patch={"price": price})

    with TInvest(token="fixture-token", sandbox=True) as client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)

    row, = exits.rows
    assert row.preview in (PreviewIssue.INVALID, PreviewIssue.UNAVAILABLE), "Accepted an error as a fee preview"
    assert row.result is not None and row.result.clean_sale == Money(2205, "RUB"), "Lost the independent price"
    assert row.result.sale_fee is None and row.result.net_proceeds is None, "An unverified charge affected proceeds"
    assert "private provider message" not in str(exits.Project()), "Provider details escaped in the projection"
    assert len(calls) == 3, "A failed preview repeated a read or triggered a write"


@pytest.mark.parametrize("hours", [-1, 2])
def test_ObservationWindow(monkeypatch: pytest.MonkeyPatch, hours: int) -> None:
    """Do not reuse a fee from before the portfolio read or after the hypothetical sale."""

    _Record(monkeypatch, at=_NOW + timedelta(hours=hours))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        row, = client.EstimateExits(_PLAN, preview_fees=True).rows

    assert row.preview is PreviewIssue.STALE
    assert row.result is not None and row.result.net_proceeds is None


@pytest.mark.parametrize(("hours", "offset", "eligible"), [(1, 13, True), (13, -13, False)])
def test_PreviewUsesUtcDate(
    monkeypatch: pytest.MonkeyPatch, hours: int, offset: int, eligible: bool,
) -> None:
    """Keep preview eligibility on the UTC valuation date across local midnight."""

    calls = _Record(monkeypatch)
    at = (_NOW + timedelta(hours=hours)).astimezone(timezone(timedelta(hours=offset)))
    sale = replace(_SALE, at=at)
    plan = ExitPlan(_SCOPE, (replace(_ITEM, sale=sale),))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        exits = client.EstimateExits(plan, preview_fees=True)

    row, = exits.rows
    expected_routes = ["UsersService/GetAccounts", "SandboxService/GetSandboxPortfolio"]

    if eligible:
        expected_routes.append("SandboxService/GetSandboxOrderPrice")
        assert isinstance(row.preview, OrderPricePreview), "A local date change rejected a same-day UTC preview"
        assert row.result is not None and row.result.net_proceeds == Money(2202, "RUB"), "Wrong preview proceeds"

    else:
        assert row.preview is PreviewIssue.STALE, "A same local date admitted a preview for a future UTC date"

    assert exits.Project() == exits.Project(), "Replay changed UTC preview eligibility"
    assert sale.charges.estimated_fee is None, "Applying the preview changed the original scenario"
    assert [(call.url or "").split(".")[-1] for call in calls] == expected_routes, "Unexpected read or write"


def test_NoImplicitPreview(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip defaults, invalid holdings, historical quotes and explicitly known zero fees."""

    calls = _Record(monkeypatch)
    known = replace(_SALE, charges=OrderCharges(estimated_fee=Money(0, "RUB")))
    past = replace(_SALE, at=_NOW - timedelta(minutes=1))
    future = replace(_SALE, at=_NOW + timedelta(days=1))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        with pytest.raises(TypeError):
            client.EstimateExits(_PLAN, preview_fees=1)  # type: ignore[arg-type]

        assert not calls
        assert client.EstimateExits(_PLAN).rows[0].preview is None

        for item in (
            replace(_ITEM, sale=known), replace(_ITEM, sale=past), replace(_ITEM, sale=future), replace(_ITEM, lots=3),
        ):
            row, = client.EstimateExits(ExitPlan(_SCOPE, (item,)), preview_fees=True).rows

            if item.sale is known:
                assert row.result is not None and row.result.sale_fee == Money(0, "RUB")
            elif item.sale in (past, future):
                assert row.preview is PreviewIssue.STALE

    assert not any("OrderPrice" in (call.url or "") for call in calls)


@pytest.mark.parametrize("reply", ["absent", "other", "buy", "clock", "zero", "unsupported"])
def test_MemoryPreview(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    """Check normalized results from a second transport without trusting its operation binding."""

    calls = _Record(monkeypatch)
    client = TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True)

    with client:
        snapshot = client.ReadPortfolio()

    before = len(calls)
    scope = replace(_SCOPE, account_id="other") if reply == "other" else _SCOPE
    request = replace(_REQUEST, side=TradeSide.BUY) if reply == "buy" else _REQUEST
    price = Money(2205, "RUB")
    stamp = _NOW.replace(tzinfo=ZoneInfo("UTC")) if reply == "clock" else _NOW
    value = OrderPricePreview(request, EvidenceScope(scope, "memory", stamp), price, price, Money(0, "RUB"))
    reader = Mock(return_value=None if reply == "absent" else value)
    operations = [READ_PORTFOLIO.Bind(lambda _: snapshot)]

    if reply != "unsupported":
        operations.append(PREVIEW_ORDER_COST.Bind(reader))

    session = ConnectorSession(SessionConfig(_SCOPE, "memory://portfolio"), operations)
    monkeypatch.setattr(client, "_client", BrokerClient(lambda: session))

    with client:
        exits = client.EstimateExits(_PLAN, preview_fees=True)
        row, = exits.rows
        assert row.result is not None

        if reply == "zero":
            assert row.result.net_proceeds == price and row.result.sale_fee == Money(0, "RUB")
        elif reply == "unsupported":
            assert row.preview is PreviewIssue.UNSUPPORTED
            reader.assert_not_called()
        else:
            assert row.preview is PreviewIssue.INVALID and row.result.sale_fee is None

            with pytest.raises((TypeError, ValueError)):
                client.PreviewOrderCost(_REQUEST)

    assert len(calls) == before
    assert exits.Project() == exits.Project()


_BOND_SALE = replace(_SALE, nominal=Money(125, "RUB"), price=Quotation("88.2", "percent"))
_BOND_ITEM = replace(
    _ITEM,
    basis=replace(_BASIS, kind=InstrumentKind.BOND, charges=replace(_BASIS.charges, accrued_interest=Money(5, "RUB"))),
    sale=_BOND_SALE,
)


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("aci", ["1", "20"])
@pytest.mark.parametrize("supplied", [False, True])
def test_BondUsesOneAccrual(monkeypatch: pytest.MonkeyPatch, sandbox: bool, aci: str, supplied: bool) -> None:
    """Reconcile either per-bond or aggregate ACI against one clean total and commission."""

    calls = _Record(monkeypatch, kind="bond", patch={
        "extraBond": {"aciValue": {"currency": "rub", "units": aci}, "nominalConversionRate": {}},
        "totalOrderAmount": _Cash("2222"),
        "price": {"units": "110", "nano": 250_000_000},
    })
    sale = replace(_BOND_SALE, charges=OrderCharges(accrued_interest=Money(20, "RUB") if supplied else None))
    item = replace(_BOND_ITEM, sale=sale)
    scope = replace(_SCOPE, environment=Environment.SANDBOX if sandbox else Environment.LIVE)
    plan = ExitPlan(scope, (item, item))

    with TInvest(token="fixture-token", accountId=scope.account_id, sandbox=sandbox) as client:
        exits = client.EstimateExits(plan, preview_fees=True)

    row, = exits.rows
    before = len(calls)
    assert isinstance(row.preview, OrderPricePreview) and row.preview.accrued_interest == Money(aci, "RUB")
    assert row.preview.nominal_conversion_rate is None
    assert row.preview.request.limit_price == Quotation("88.2", "percent")
    assert row.result is not None and row.result.net_proceeds == Money(2222, "RUB")
    assert row.result.sale.charges.accrued_interest == Money(20, "RUB")
    assert row.result.sale_fee == Money(3, "RUB")
    assert exits.Project() == exits.Project()
    assert plan.Estimate(exits.snapshot).rows[0].preview is None and len(calls) == before
    assert [call.url.rsplit("/", 1)[-1] for call in calls if call.url] == [
        "GetAccounts", "GetSandboxPortfolio" if sandbox else "GetPortfolio", "BondBy",
        "GetSandboxOrderPrice" if sandbox else "GetOrderPrice",
    ]
    assert json.loads(calls[-2].body) == {"idType": "INSTRUMENT_ID_TYPE_UID", "id": "A"}
    assert json.loads(calls[-1].body) == {
        "accountId": scope.account_id, "instrumentId": "A", "quantity": "2",
        "direction": "ORDER_DIRECTION_SELL", "price": {"units": "110", "nano": 250_000_000},
    }


@pytest.mark.parametrize("drift", [
    {"uid": "foreign"}, {"instrumentUid": "foreign"}, {"instrumentId": "foreign"}, {"currency": "usd"},
    {"lot": 2}, {"lot": True}, {"nominal": _Cash("100")}, {"nominal": _Cash("125", "usd")},
    {"nominal": {"currency": "rub", "units": True}}, {"accountId": "foreign"},
    {"provider": "foreign"}, {"environment": "live"}, {"partial": True},
    {"instrumentType": "share"}, {"instrumentKind": 3}, {"instrumentKind": True},
])
def test_BondTermsDriftStopsBeforeOrderPrice(monkeypatch: pytest.MonkeyPatch, drift: dict[str, object]) -> None:
    """Reject current terms that fail to identify and price the selected holdings."""

    calls = _Record(monkeypatch, kind="bond", bond_terms={
        "uid": "A", "lot": 10, "currency": "rub", "nominal": _Cash("125"), **drift,
    })

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        row, = client.EstimateExits(ExitPlan(_SCOPE, (_BOND_ITEM,)), preview_fees=True).rows

    assert row.preview is PreviewIssue.INVALID and row.result is not None and row.result.net_proceeds is None
    assert [call.url.rsplit("/", 1)[-1] for call in calls if call.url] == ["GetAccounts", "GetSandboxPortfolio", "BondBy"]


@pytest.mark.parametrize("invalid", [
    {"initialOrderAmount": {"currency": "rub", "units": "220", "nano": 500_000_000}},
    {"instrumentId": "foreign"},
    {"totalOrderAmount": _Cash("2223")},
    {"extraBond": {"nominalConversionRate": {}}},
    {"extraBond": {"aciValue": _Cash("20"), "nominalConversionRate": {"nano": -1}}},
    {"extraBond": {"aciValue": _Cash("20"), "nominalConversionRate": {"nano": False}}},
    {"serviceCommission": _Cash("4")},
])
def test_BondPreviewWithholdsContradictoryEvidence(monkeypatch: pytest.MonkeyPatch, invalid: dict[str, object]) -> None:
    """An echoed foreign instrument, wrong unit basis or inconsistent cash cannot establish a fee."""

    calls = _Record(monkeypatch, kind="bond", patch={
        "extraBond": {"aciValue": _Cash("20"), "nominalConversionRate": {"units": "0", "nano": 0}},
        "totalOrderAmount": _Cash("2222"), **invalid,
    })

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        row, = client.EstimateExits(ExitPlan(_SCOPE, (_BOND_ITEM,)), preview_fees=True).rows

    assert row.preview is PreviewIssue.INVALID and row.result is not None and row.result.net_proceeds is None
    assert row.result.clean_sale == Money(2205, "RUB")
    assert len(calls) == 4


def test_BondNoTermsReadWithoutPreview(monkeypatch: pytest.MonkeyPatch) -> None:
    """A default, explicit fee and offline replay need only the existing portfolio evidence."""

    calls = _Record(monkeypatch, kind="bond")
    supplied = replace(_BOND_ITEM, sale=replace(
        _BOND_SALE, charges=OrderCharges(estimated_fee=Money(0, "RUB"), accrued_interest=Money(20, "RUB")),
    ))
    plan = ExitPlan(_SCOPE, (supplied,))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        default = client.EstimateExits(ExitPlan(_SCOPE, (_BOND_ITEM,)))
        priced = client.EstimateExits(plan, preview_fees=True)

    assert default.rows[0].preview is None
    assert priced.rows[0].result is not None and priced.rows[0].result.net_proceeds == Money(2225, "RUB")
    assert plan.Estimate(priced.snapshot).Project() == priced.Project()
    assert [call.url.rsplit("/", 1)[-1] for call in calls if call.url] == [
        "GetAccounts", "GetSandboxPortfolio", "GetSandboxPortfolio",
    ]


def test_BondPreviewRejectsConflictingScenarioAccrual(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the original accrual and withhold the fee when the corroborated order ACI differs."""

    calls = _Record(monkeypatch, kind="bond", patch={
        "extraBond": {"aciValue": _Cash("1")}, "totalOrderAmount": _Cash("2222"),
    })
    item = replace(_BOND_ITEM, sale=replace(_BOND_SALE, charges=OrderCharges(accrued_interest=Money(19, "RUB"))))

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        row, = client.EstimateExits(ExitPlan(_SCOPE, (item,)), preview_fees=True).rows

    assert row.preview is PreviewIssue.INVALID and row.result is not None and row.result.net_proceeds is None
    assert row.result.sale.charges.accrued_interest == Money(19, "RUB") and row.result.sale_fee is None
    assert len(calls) == 4


def test_UnboundAndInvalidOperationsDoNotRead(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unsupported operation must not invoke a portfolio fallback."""

    calls = _Record(monkeypatch)
    config = SessionConfig(_SCOPE, "memory://portfolio")

    with ConnectorSession(config, ()) as session, pytest.raises(UnsupportedOperation):
        session.Invoke(PREVIEW_ORDER_COST, _REQUEST)

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        for bad in (replace(_REQUEST, lots=2 ** 63), replace(_REQUEST, limit_price=Quotation("0.0000000001", "RUB"))):
            with pytest.raises(ValueError):
                client.PreviewOrderCost(bad)

    assert not calls, "Invalid requests must fail before account discovery"


def test_ExitReadTrace(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Report one fixed batch without treating machine-dependent timings as assertions."""

    calls = _Record(monkeypatch)
    send = requests.adapters.HTTPAdapter.send
    portfolio = json.dumps({
        "accountId": _SCOPE.account_id,
        "positions": [
            {
                "instrumentUid": uid, "instrumentType": "share",
                "quantity": {"units": "20", "nano": 0}, "quantityLots": {"units": "2", "nano": 0},
            }
            for uid in ("A", "B", *(f"unselected-{i}" for i in range(198)))
        ],
    }).encode()

    def Batch(
        adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any,
    ) -> requests.Response:
        """Supply the same 200 holdings in every mode."""

        response = send(adapter, request, **options)
        if (request.url or "").endswith("GetSandboxPortfolio"):
            response._content = portfolio
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Batch)
    second = replace(
        _ITEM, instrument=NativeIdentifier("instrument_uid", "B"),
        basis=replace(_BASIS, instrument_id="B"), sale=replace(_SALE, instrument_id="B"),
    )
    plan = ExitPlan(_SCOPE, (_ITEM, second, _ITEM))
    expected = ["GetAccounts", "GetSandboxPortfolio"]
    results = []

    snapshot = exits = None
    for mode in ("default", "exits", "preview", "replay"):
        calls.clear()
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()

        try:
            baseline, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            start = perf_counter_ns()

            if mode == "replay":
                assert exits is not None and exits.Project() == exits.Project()
            else:
                with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
                    if mode == "default":
                        snapshot = client.ReadPortfolio()
                    else:
                        exits = client.EstimateExits(plan, preview_fees=mode == "preview")
                        assert exits.snapshot == snapshot and len(exits.rows) == 2

            elapsed = perf_counter_ns() - start
            peak = tracemalloc.get_traced_memory()[1] - baseline
        finally:
            if not tracing:
                tracemalloc.stop()

        trace = [(item.url or "").rsplit("/", 1)[-1] for item in calls]
        assert trace == ([] if mode == "replay" else expected + (["GetSandboxOrderPrice"] * 2 if mode == "preview" else []))
        if mode == "preview":
            assert [json.loads(item.body)["instrumentId"] for item in calls[2:]] == ["A", "B"]
            assert all(row.result and row.result.net_proceeds == Money(2202, "RUB") for row in exits.rows)
        results.append({"mode": mode, "calls": trace, "elapsed_ns": elapsed, "peak_bytes": peak})

    with capsys.disabled():
        print("\nExitReadTrace " + json.dumps({"holdings": 200, "selected": 2, "runs": results}))


def test_NativeCommissionComponents(monkeypatch):
    """The broker's full-precision aggregate stays distinct from the service and deal components."""

    charge = dict(_Cash("0"), nano=702_000_000)
    _Record(monkeypatch, patch={
        "executedCommission": charge, "executedCommissionRub": charge,
        "dealCommission": dict(_Cash("0"), nano=345_000_000),
        "serviceCommission": dict(_Cash("0"), nano=357_000_000),
        "totalOrderAmount": dict(_Cash("2204"), nano=298_000_000),
    })

    with TInvest(token="fixture-token", accountId=_SCOPE.account_id, sandbox=True) as client:
        value = client.PreviewOrderCost(_REQUEST)

    assert value.estimated_fee == Money("0.702", "RUB")
    assert value.total_amount == Money("2204.298", "RUB")
    assert sum(row.amount.amount for row in value.components) == Decimal("0.702")
