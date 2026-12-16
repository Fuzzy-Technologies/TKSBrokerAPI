"""Export only allowlisted fields of the current read model, independent of presentation and account IDs."""

from decimal import Decimal
from fractions import Fraction

from tksbrokerapi._portfolio import _CashNanos
from tksbrokerapi.terminal_positions import Allocation, Positions, Row, Rows, Text, Unit
from tksbrokerapi.terminal_tables import _Number


def _Value(value: int | Fraction | None) -> Decimal | None:
    raw = _Number(value)
    return Decimal(raw) if raw != "—" else None


def _Money(value: object) -> Row:
    return {"amount": _Value(_CashNanos(value)), "currency": Unit(value) or None}


def Holdings(
    portfolio: Row, instruments: dict[str, Row], symbols: dict[str, str], grouped: bool, sort: str, breakdown: str = "",
) -> Row:
    """Reuse the portfolio's native units and exact NAV reconciliation, independently of column visibility."""

    if not portfolio:
        raise ValueError
    total = portfolio.get("totalAmountPortfolio")
    positions = Positions("overview", portfolio, symbols, prices={}, instruments=instruments, grouped=grouped, sort=sort)
    if breakdown:
        groups = Allocation(portfolio, positions, breakdown)
        nav = _CashNanos(total)
        if not groups or not nav:
            raise ValueError
        return {"breakdown": breakdown, "nav": _Money(total), "rows": [
            {"group": key, "amount": _Value(value), "currency": Unit(total),
             "weight_percent": Decimal(round(value * 10000 / nav)).scaleb(-2)}
            for key, value in sorted(groups.items(), key=lambda pair: pair[1], reverse=True)
        ]}
    blocked = {item["instrumentUid"]: item.get("blockedLots") for item in Rows(portfolio.get("positions"))
               if item.get("instrumentUid")}
    return {"nav": _Money(total), "cash": _Money(portfolio.get("totalAmountCurrencies")), "rows": [
        {"ticker": row.ticker, "instrument_uid": row.uid, "figi": row.figi, "kind": row.kind,
         "quantity": _Value(row.qty), "blocked_lots": blocked.get(row.uid), "price": _Value(row.price),
         "currency": row.unit, "value": _Value(row.value), "expected_yield": _Value(row.pnl)}
        for row in positions
    ]}


def Payments(events: list[Row]) -> Row:
    """Preserve unknown payments, keeping the per-bond unit explicit."""

    return {"rows": [
        {"ticker": event["symbol"], "instrument_uid": event["uid"], "date": event["date"],
         "event": "maturity" if event.get("maturity") else "coupon", "per_bond": _Money(event.get("amount"))}
        for event in events
    ]}


def ActivityRows(view: str, items: list[Row]) -> Row:
    """Keep row order. Omit broker payloads, account IDs, client references and private order IDs."""

    rows: list[Row] = []
    for item in items:
        row: Row = {"ticker": Text(item.get("ticker")), "instrument_uid": Text(item.get("instrumentUid")),
                    "figi": Text(item.get("figi"))}
        if view == "history":
            row.update(date=item.get("date"), operation=Text(item.get("type")),
                       payment=_Money(item.get("payment")), fee=_Money(item.get("commission")),
                       quantity=item.get("quantity"))
        else:
            row.update(direction=Text(item.get("direction")), requested_lots=item.get("lotsRequested"),
                       filled_lots=item.get("lotsExecuted"), date=item.get("orderDate") or item.get("createDate"),
                       price=_Money(item.get("stopPrice" if view == "stops" else "initialSecurityPrice")))
        rows.append(row)
    return {"source_view": view, "rows": rows}
