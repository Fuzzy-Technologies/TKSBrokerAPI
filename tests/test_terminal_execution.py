"""Confirm single-use reviews against synthetic, in-memory T-Invest responses."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.terminal_execution import Execution

type Row = dict[str, Any]


def _Value(units: int) -> Row:
    """Supply whole synthetic RUB units."""

    return {"units": str(units), "nano": 0, "currency": "rub"}


_ITEM = {
    "ticker": "AAA", "uid": "a", "lot": 10, "currency": "rub", "instrumentType": "share",
    "apiTradeAvailableFlag": True, "buyAvailableFlag": True, "sellAvailableFlag": True,
    "minPriceIncrement": _Value(1),
}
_LEG = {"kind": "limit", "side": "buy", "lots": 1, "price": Decimal(100), "stop": None}
_ROW = {"instrumentUid": "a", "orderId": "o", "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
        "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsRequested": "3", "lotsExecuted": "0"}


class _Market:
    """Record every write attempt without creating sockets or loading secrets."""

    mode = "sandbox"
    account_id = "synthetic-123"
    max_lots = 5
    status = "NEW"
    item = _ITEM
    allowed = True

    def __init__(self) -> None:
        """Isolate calls and snapshots per test."""

        self.sent: list[tuple[str, Row]] = []
        self.rows = [_ROW.copy()]
        self.checks: list[str] = []

    def Verify(self) -> AccountDirectory:
        """Return one explicitly scoped synthetic directory."""

        env = Environment(self.mode)
        account = AccountRef("fixture", env, self.account_id)
        entry = DirectoryEntry(account, True, AccountAccess.FULL if self.allowed else AccountAccess.READ_ONLY)
        return AccountDirectory("fixture", env, (entry,), datetime.now(UTC), True, "offline")

    def Instrument(self, uid: str) -> Row:
        """Require one exact native identity."""

        assert uid == "a"
        return self.item

    def Activity(self, view: str) -> list[Row]:
        """Simulate a changing order list."""

        return self.rows

    def Book(self, uid: str) -> Row:
        """Supply one current level for the market reference."""

        return {"instrumentUid": uid, "asks": [{"price": _Value(100), "quantity": "10"}]}

    def Check(self, route: str, body: Row) -> Row:
        """Provide independent quantities and cash for each scoped preflight."""

        self.checks.append(route)
        if route == "MarketDataService/GetTradingStatus":
            return {"instrumentUid": "a", "apiTradeAvailableFlag": True,
                    "limitOrderAvailableFlag": True, "marketOrderAvailableFlag": True}
        if route == "OrdersService/GetMaxLots":
            return {"buyLimits": {"buyMaxLots": self.max_lots, "buyMaxMarketLots": self.max_lots,
                                  "buyMoneyAmount": _Value(2000)}, "buyMarginLimits": {"buyMaxLots": 999}}
        if route == "OperationsService/GetPositions":
            return {"money": [_Value(2000)], "blocked": []}
        if route == "OrdersService/GetOrderPrice":
            return {"lotsRequested": "1", "executedCommission": _Value(2),
                    "initialOrderAmount": _Value(1000), "totalOrderAmount": _Value(1002)}
        assert route == "OrdersService/GetOrderState"
        if body.get("orderIdType") == "ORDER_ID_TYPE_REQUEST":
            return self._Reply(body["orderId"])
        return {"orderId": body["orderId"], "executionReportStatus": "EXECUTION_REPORT_STATUS_CANCELLED"}

    def _Reply(self, key: str) -> Row:
        """Model a partial or definitive execution state."""

        return {"orderId": "broker", "direction": "ORDER_DIRECTION_BUY", "orderRequestId": key,
                "instrumentUid": "a", "lotsRequested": "1", "lotsExecuted": int(self.status == "FILL"),
                "executionReportStatus": "EXECUTION_REPORT_STATUS_" + self.status}

    def Submit(self, route: str, body: Row) -> Row:
        """Record a possible write before simulating a lost response."""

        self.sent.append((route, body))
        if self.status == "LOST":
            raise TimeoutError("sensitive diagnostic")
        if "Cancel" in route:
            return {"time": "2026-01-02T03:04:05Z"}
        if route == "StopOrdersService/PostStopOrder":
            return {"stopOrderId": "native-stop", "orderRequestId": body["orderId"]}
        return self._Reply(str(body.get("idempotencyKey", body["orderId"])))


def _Run(gate: Execution, word: str, *, plan: tuple[Row, ...] = (_LEG,), orders: tuple[Row, ...] = ()) -> str:
    """Use only the public command worker and terminal display."""

    gate.Handle(word, symbol="AAA", instrument=_ITEM, book={}, plan=plan, orders=orders)
    screen = "\n".join(gate.Render(96, 20, lang="en"))
    assert "synthetic" not in screen and "sensitive" not in screen
    return screen


def _Code(frame: str) -> str:
    """Extract a single explicit operator action from a complete visible review."""

    code = re.search(r"send [0-9]{6}", frame)
    assert code is not None, frame
    return code[0]


def test_ConfirmEachChild(tmp_path: Path) -> None:
    """No series auto-dispatch. Repeated confirmation cannot reuse the same grant."""

    port = _Market()
    gate = Execution(port, journal=tmp_path / "test.db")
    plan = (_LEG, _LEG)
    frame = _Run(gate, "review", plan=plan)
    assert "Child 1/2" in frame and "1000" in frame and not port.sent
    code = _Code(frame)
    _Run(gate, code, plan=plan)
    _Run(gate, code, plan=plan)
    assert len(port.sent) == 1 and port.sent[0][1]["confirmMarginTrade"] is False
    second = _Run(gate, "review", plan=plan)
    assert "Child 2/2" in second and port.checks.count("OrdersService/GetMaxLots") == 3
    port.max_lots = 0
    _Run(gate, _Code(second), plan=plan)
    assert len(port.sent) == 1


def test_FailClosedReviews(tmp_path: Path) -> None:
    """Reject expired, invalidated, changed and unauthorized proposals before writing."""

    port = _Market()
    now = [0.0]
    gate = Execution(port, journal=tmp_path / "test.db", clock=lambda: now[0])
    code = _Code(_Run(gate, "review"))
    now[0] = 45
    _Run(gate, code)
    code = _Code(_Run(gate, "review"))
    gate.Invalidate()
    _Run(gate, code)
    code = _Code(_Run(gate, "review"))
    _Run(gate, code, plan=(dict(_LEG, lots=2),))
    code = _Code(_Run(gate, "review"))
    port.allowed = False
    _Run(gate, code)
    port.allowed = True
    code = _Code(_Run(gate, "review"))
    port.item = dict(_ITEM, lot=2)
    _Run(gate, code)
    port.mode = "readonly"
    _Run(gate, "review")
    assert not port.sent


def test_RecoverWithoutReplay(tmp_path: Path) -> None:
    """Resume a missing response by the original key only, across a fresh controller."""

    port = _Market()
    path = tmp_path / "journal.db"
    gate = Execution(port, journal=path)
    port.status = "LOST"
    assert "reconcile" in _Run(gate, _Code(_Run(gate, "review")))
    assert port.account_id.encode() not in path.read_bytes()
    restarted = Execution(port, journal=path)
    assert "reconcile" in _Run(restarted, "review")
    port.status = "PARTIALLYFILL"
    assert "reconcile" in _Run(restarted, "reconcile")
    assert "reconcile" in _Run(restarted, "review")
    port.status = "FILL"
    assert "FILL" in _Run(restarted, "reconcile") and len(port.sent) == 1

def test_NativeKind(tmp_path: Path) -> None:
    """Preserve native limit and stop fields and prohibit incidental margin use."""

    for kind in ("market", "stop", "take-profit", "stop-limit"):
        _NativeKind(tmp_path, kind)


def _NativeKind(tmp_path: Path, kind: str) -> None:
    """Run each kind in a separate simulation."""

    port = _Market()
    gate = Execution(port, journal=tmp_path / f"{kind}.db")
    plan = (dict(_LEG, kind=kind, price=Decimal(100) if kind == "stop-limit" else None,
                 stop=Decimal(100) if kind != "market" else None),)
    _Run(gate, _Code(_Run(gate, "review", plan=plan)), plan=plan)
    route, body = port.sent[0]
    assert body["confirmMarginTrade"] is False
    if kind == "market":
        assert route == "OrdersService/PostOrder" and "price" not in body
    else:
        assert route == "StopOrdersService/PostStopOrder" and body["stopPrice"]["units"] == "100"
        assert ("price" in body) == (kind == "stop-limit")


def test_NativeCancellationAndAmendment(tmp_path: Path) -> None:
    """Recheck the displayed order identity. A changed row must never redirect a write."""

    port = _Market()
    gate = Execution(port, journal=tmp_path / "test.db")
    code = _Code(_Run(gate, "revoke 1", orders=(_ROW,)))
    port.rows = [dict(_ROW, orderId="other")]
    _Run(gate, code)
    assert not port.sent
    port.rows = [_ROW]
    _Run(gate, _Code(_Run(gate, "revoke 1", orders=(_ROW,))))
    assert port.sent[0] == ("OrdersService/CancelOrder", {"orderId": "o"})
    _Run(gate, _Code(_Run(gate, "amend 1 1 100", orders=(_ROW,))))
    assert port.sent[1][0] == "OrdersService/ReplaceOrder"
    assert port.sent[1][1]["orderId"] == "o" and port.sent[1][1]["idempotencyKey"] != "o"
    active = dict(_ROW, status="STOP_ORDER_STATUS_ACTIVE", stopOrderId="stop-one")
    port.rows = [active]
    _Run(gate, _Code(_Run(gate, "revoke stop 1", orders=(active,))))
    assert port.sent[2] == ("StopOrdersService/CancelStopOrder", {"stopOrderId": "stop-one"})


def test_BondStopPointUnitsAndFreshCosts(tmp_path: Path) -> None:
    """Keep ACI separate, preserve trigger points and reject another quantity's estimate."""

    class _Bond(_Market):
        """Return synthetic money for one bond priced at 97.5 points."""

        quantity = 1

        def __init__(self) -> None:
            """Set the synthetic bond's outstanding nominal and point tick."""

            super().__init__()
            self.item = dict(_ITEM, instrumentType="bond", lot=1, nominal=_Value(800),
                             minPriceIncrement={"units": "0", "nano": 10000000})

        def Check(self, route: str, body: Row) -> Row:
            """Provide the nested accrued-interest field in settlement currency."""

            if route == "OrdersService/GetOrderPrice":
                assert body["price"] == {"units": "780", "nano": 0}
                return {"lotsRequested": self.quantity, "initialOrderAmount": _Value(780),
                        "extraBond": {"aciValue": _Value(2)}, "executedCommission": _Value(1),
                        "totalOrderAmount": _Value(783)}
            return super().Check(route, body)

    port = _Bond()
    gate = Execution(port, journal=tmp_path / "test.db")
    leg = dict(_LEG, kind="stop", price=None, stop=Decimal("97.5"))

    def Run(command: str) -> str:
        """Render the review using the actual selected bond terms."""

        gate.Handle(command, symbol="AAA", instrument=port.item, book={}, plan=(leg,))
        return "\n".join(gate.Render(96, 20, lang="en"))

    frame = Run("review")
    assert "Accrued 2 RUB" in frame and "97.5 pts" in frame and "780" in frame
    port.quantity = 3
    Run(_Code(frame))
    assert not port.sent
    port.quantity = 1
    Run(_Code(Run("review")))
    assert port.sent[0][1]["stopPrice"] == {"units": "97", "nano": 500000000}
    assert port.sent[0][1]["priceType"] == "PRICE_TYPE_POINT"
