"""Build read-only terminal rows from broker observations. Amounts are exact billionths."""

from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from unicodedata import combining, east_asian_width

from tksbrokerapi._portfolio import NANOS_PER_UNIT as N
from tksbrokerapi._portfolio import _CashInstrument, _CashNanos, _CurrencyCode

type Row = dict[str, Any]
MISSING = "—"
TYPES = {
    "currency": "Currencies", "share": "Shares", "bond": "Bonds", "etf": "Etf",
    "futures": "Futures", "option": "Options", "sp": "Sp",
}
BREAKDOWNS = ("type", "currency", "positions", "company", "sector", "country")


def Text(value: object) -> str:
    """Keep printable single-cell labels and reject control sequences."""

    if type(value) is not str or not value.strip() or not value.isprintable():
        return MISSING
    return "".join(c if not combining(c) and east_asian_width(c) not in ("W", "F") else "?" for c in value)


def Rows(value: object) -> list[Row]:
    """Only treat an array of objects as observations."""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, (list, tuple)) else []


def Unit(money: object) -> str:
    """Do not infer a currency from the account or the portfolio total."""

    return _CurrencyCode(money.get("currency", "")).upper() if isinstance(money, dict) else ""


def Instrument(kind: object) -> str:
    """Normalize provider instrument kinds without assuming a cash valuation for derivatives."""

    name = Text(kind).lower().removeprefix("instrument_type_")
    return {"future": "futures", "options": "option"}.get(name, name)


def Scoped(records: dict[str, Row], uid: str) -> Row:
    """Reject observations explicitly bound to another instrument."""

    item = records.get(uid)
    if uid and isinstance(item, dict) and item.get("instrumentUid", uid) == uid and item.get("uid", uid) == uid:
        return item
    return {}


@dataclass(frozen=True)
class Position:
    """One held or watched instrument in the price column's own units."""

    ticker: str
    uid: str
    kind: str
    name: str
    figi: str
    unit: str
    qty: int | None
    price: int | None
    pnl: int | None
    pct: Fraction | None
    value: Fraction | None
    denomination: str
    favorite: bool
    issuer: str = MISSING
    issuer_uid: str = MISSING
    sector: str = MISSING
    country: str = MISSING
    country_name: str = MISSING


def _Country(info: Row, ruble: bool) -> str:
    """Keep the same country-of-risk dimension as Overview, including the ruble cash fallback."""

    code = Text(info.get("countryOfRisk")).upper()
    if ruble and code == MISSING:
        return "RU"
    return code if len(code) == 2 and code.isascii() and code.isalpha() else MISSING


def _Position(ticker: str, uid: str, info: Row, item: Row, quote: Row | None) -> Position:
    """Use expectedYield as reported. Compute return only against a known cost in the same unit."""

    kind = Instrument(item.get("instrumentType") or info.get("instrumentType") or info.get("instrumentKind"))
    current = item.get("currentPrice")
    qty, price = _CashNanos(item.get("quantity")), _CashNanos(current)
    unit = denomination = Unit(current)
    value = pct = None
    profit = item.get("expectedYield")
    pnl = _CashNanos(profit) if unit and Unit(profit) in ("", unit) else None
    if kind == "currency":
        identity = {key: item[key] for key in ("ticker", "figi", "isoCurrencyName") if isinstance(item.get(key), str)}
        identity["instrumentUid"] = uid
        code = _CurrencyCode(identity.get("ticker", ""))
        nominal = Unit(info.get("nominal"))
        catalogue = {uid: {"uid": uid, "isoCurrencyName": nominal}} if uid and nominal else {}
        currency = _CashInstrument(identity, catalogue, {code})["isoCurrencyName"].upper()
        denomination = currency if not nominal or nominal == currency else ""
    if kind in ("currency", "share", "etf", "bond") and unit and qty is not None:
        average = item.get("averagePositionPrice")
        basis = _CashNanos(average)
        if qty and basis is not None and basis > 0 and Unit(average) == unit and pnl is not None:
            pct = Fraction(100 * N * pnl, abs(qty * basis))
        coupon = item.get("currentNkd")
        accrued = 0 if kind != "bond" else _CashNanos(coupon) if Unit(coupon) == unit else None
        if price is not None and price >= 0 and accrued is not None:
            value = Fraction(qty * (price + accrued), N)
    if quote is not None:
        price = _CashNanos(quote.get("price"))
        unit = "points" if kind in ("bond", "futures") else Unit(quote.get("price")) or unit or Unit(info) or "quote"
    issuer = info.get("issuer")
    issuer_info = issuer if isinstance(issuer, dict) else {}
    issuer_name = info.get("issuerName") or info.get("companyName") or issuer_info.get("name")
    return Position(
        ticker, uid, kind, Text(info.get("name") or item.get("name")), Text(info.get("figi") or item.get("figi")),
        unit, qty, price, pnl, pct, value, denomination, not item,
        Text(issuer_name).strip(), Text(info.get("issuerUid") or issuer_info.get("uid")),
        Text(info.get("sector")).strip().lower(), _Country(info, kind == "currency" and denomination == "RUB"),
        Text(info.get("countryOfRiskName")),
    )


def Positions(
    view: str, portfolio: Row, symbols: dict[str, str], prices: dict[str, Row], instruments: dict[str, Row],
    grouped: bool, sort: str,
) -> list[Position]:
    """Keep unavailable sort keys last and preserve the original order of ties."""

    names = {uid: Text(ticker) for ticker, uid in symbols.items()}
    items = Rows(portfolio.get("positions"))
    positions = []
    if view == "monitor":
        held = {row["instrumentUid"]: row for row in items if type(row.get("instrumentUid")) is str}
        for ticker, uid in symbols.items():
            positions.append(_Position(Text(ticker), uid, Scoped(instruments, uid), held.get(uid, {}), Scoped(prices, uid)))
    else:
        for row in items:
            identity = row.get("instrumentUid")
            uid = identity if isinstance(identity, str) else ""
            info = Scoped(instruments, uid)
            ticker = names.get(uid) or Text(row.get("ticker") or info.get("ticker") or row.get("figi"))
            positions.append(_Position(ticker, uid, info, row, None))
    field = sort.removeprefix("-")
    if field in ("ticker", "type", "qty", "price", "pnl", "pct", "name", "value"):
        key = "kind" if field == "type" else field
        present = [row for row in positions if getattr(row, key) not in (None, MISSING)]
        missing = [row for row in positions if getattr(row, key) in (None, MISSING)]
        positions = sorted(present, key=lambda row: getattr(row, key), reverse=sort.startswith("-")) + missing
    if grouped and field != "type":
        positions.sort(key=lambda row: row.kind)
    return positions


def _Issuers(rows: list[Position]) -> dict[str, str]:
    """Group issues by explicit issuer UID, distinguishing equal names without printing identifiers."""

    names: dict[str, str] = {}
    for row in rows:
        if row.issuer != MISSING and row.issuer_uid != MISSING:
            names.setdefault(row.issuer_uid, row.issuer)
    labels = {}
    used = {row.issuer for row in rows if row.issuer_uid == MISSING}
    for uid, name in sorted(names.items()):
        label = name
        index = 1
        while label in used:
            index += 1
            label = f"{name} ({index})"
        used.add(label)
        labels[uid] = label
    return labels


def _Group(row: Position, breakdown: str, issuers: dict[str, str]) -> str:
    """Classify once per dimension. Unresolved attribution never removes a known amount."""

    if breakdown == "currency":
        return row.denomination
    if breakdown == "country":
        return row.country if row.country != MISSING else "Unknown"
    if breakdown in ("company", "sector"):
        if row.kind == "currency":
            return "Cash"
        label = row.sector if breakdown == "sector" else issuers.get(row.issuer_uid, row.issuer)
        if label == MISSING:
            return "Unknown"
        return label if label not in ("Cash", "Cash delta", "Unknown") else f"{label} (issuer)"
    return row.ticker


def Allocation(portfolio: Row, rows: list[Position], breakdown: str) -> dict[str, Fraction]:
    """Reconcile to NAV before showing weights. Cash quotes already include the FX conversion."""

    total = portfolio.get("totalAmountPortfolio")
    nav, base = _CashNanos(total), Unit(total)
    if nav is None or nav <= 0 or not base:
        return {}
    headers = {"totalAmount" + suffix: kind for kind, suffix in TYPES.items()}
    reported: dict[str, Fraction] = {}
    for key, money in portfolio.items():
        if key == "totalAmountPortfolio" or not key.startswith("totalAmount"):
            continue
        value = _CashNanos(money)
        if key not in headers or value is None or Unit(money) != base:
            return {}
        reported[headers[key]] = Fraction(value)
    if breakdown == "type":
        return reported if sum(reported.values()) == nav else {}
    items = portfolio.get("positions")
    if breakdown == "position":
        breakdown = "positions"
    if breakdown not in BREAKDOWNS or not isinstance(items, (tuple, list)) or len(rows) != len(items):
        return {}
    rates = {base: N}
    for row in rows:
        if row.kind == "currency":
            if not row.denomination or row.unit != base or not row.price or row.price < 0:
                return {}
            if rates.setdefault(row.denomination, row.price) != row.price:
                return {}
    result: dict[str, Fraction] = {}
    observed: dict[str, Fraction] = {}
    seen = set()
    issuers = _Issuers(rows) if breakdown == "company" else {}
    for row in rows:
        identity = row.uid or row.figi
        if identity == MISSING or identity in seen or row.value is None or row.unit not in rates:
            return {}
        seen.add(identity)
        amount = row.value * rates[row.unit] / N
        key = _Group(row, breakdown, issuers)
        if not key or key == MISSING or (breakdown == "positions" and key in result):
            return {}
        result[key] = result.get(key, Fraction()) + amount
        observed[row.kind] = observed.get(row.kind, Fraction()) + amount
    if sum(reported.values()) != nav or any(observed.get(key, 0) != value for key, value in reported.items()
                                            if key != "currency"):
        return {}
    # Keep the broker's exact aggregate. Never hide an FX valuation difference or redistribute it.
    delta = reported.get("currency", Fraction()) - observed.get("currency", Fraction())
    if delta:
        if "currency" not in observed or "currency" not in reported or "Cash delta" in result:
            return {}
        result["Cash delta"] = delta
    return result if sum(result.values()) == nav else {}
