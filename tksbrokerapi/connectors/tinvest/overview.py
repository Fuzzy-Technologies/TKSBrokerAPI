"""Read T-Invest observations into a detached, read-only 2.x overview snapshot.

The portfolio supplies NAV and marks. Custody supplies native balances and
reservations. Sequential REST responses carry no common settlement revision,
so these observations can never establish an executable balance.
"""

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from hashlib import sha256
from typing import Any

from tksbrokerapi._portfolio import _CASH_FIGI_CODES, _CASH_TICKER_CODES
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.mapping import BindTInvest, _Count, _ExactTimestamp, _Text, _Uid
from tksbrokerapi.connectors.tinvest.portfolio import (
    _INSTRUMENT_KINDS,
    _PORTFOLIO_ROUTES,
    _PROVIDER,
    TInvestPortfolioTransport,
    _CheckPortfolioScope,
    _DecodeQuantity,
    _ValidateEndpoint,
)
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.domain.market import Conflict
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.rounding import POLICY_VERSION
from tksbrokerapi.overview import Positions, QueryOverview, ValuedHolding, _Identity, _SnapshotTime
from tksbrokerapi.projections import Projection

type _Row = Mapping[str, Any]
type _Read = Callable[[str, Mapping[str, str]], _Row]
_SPOT = {"share": "share", "etf": "fund", "bond": "bond"}
_ROW_AMOUNTS = {
    "positions": ("quantity", "quantityLots", "currentPrice", "currentNkd"),
    "events": ("payOneBond",),
}


def _Detach(value: Any) -> Any:
    """Copy JSON containers, including read-only mappings, before the next transport call."""

    if isinstance(value, Mapping):
        return {key: _Detach(item) for key, item in value.items()}

    if isinstance(value, list):
        return [_Detach(item) for item in value]

    return value


def _Rows(payload: _Row, field: str) -> list[_Row]:
    """Distinguish a confirmed empty list from a malformed or absent collection."""

    rows = payload.get(field)

    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise ValueError(f"T-Invest overview requires a {field} list")

    return rows


def _Money(row: _Row, field: str) -> Money:
    """Require a complete money value instead of replacing a missing amount with zero."""

    value = row.get(field)

    if not isinstance(value, Mapping):
        raise TypeError(f"T-Invest overview requires {field}")

    return DecodeMoney(value)


def _Balances(payload: _Row, field: str) -> dict[str, Decimal]:
    """Sum repeated native amounts without treating reserved money as extra cash."""

    amounts: defaultdict[str, Decimal] = defaultdict(Decimal)

    for row in _Rows(payload, field):
        value = DecodeMoney(row)

        if field == "blocked" and value.amount < 0:
            raise ValueError("negative cash reservation")

        amounts[value.currency] += value.amount

    return dict(amounts)


def _Matches(row: _Row, candidate: _Row, *, match_position: bool = True) -> bool:
    """Prefer the listing UID and verify any jointly reported aliases."""

    uid, candidate_uid = _Uid(row), _Uid(candidate)
    position, candidate_position = (
        (_Text(row, "positionUid"), _Text(candidate, "positionUid")) if match_position else (None, None)
    )

    if uid and candidate_uid and uid != candidate_uid:
        if position and position == candidate_position:
            raise ValueError("conflicting T-Invest identity")

        return False

    pairs = ((uid, candidate_uid), (_Text(row, "figi"), _Text(candidate, "figi")), (position, candidate_position))

    comparisons = {left == right for left, right in pairs if left and right}

    if len(comparisons) > 1:
        raise ValueError("conflicting T-Invest identity")

    return True in comparisons


def _CashIdentity(
    row: _Row, catalogue: tuple[_Row, ...], balances: dict[str, Decimal], shared_figis: set[str],
) -> tuple[str | None, _Row]:
    """Recover a missing cash listing from verified identifiers, never from row order or price."""

    figi, uid = _Text(row, "figi"), _Uid(row)
    shared = figi is not None and figi in shared_figis
    matches = [
        item for item in catalogue
        if (not shared or uid and _Uid(item)) and _Matches(row, item, match_position=False)
    ]
    metadata = matches[0] if len(matches) == 1 else {}
    ticker = _Text(row, "ticker")
    nominal = metadata.get("nominal", {})

    if not isinstance(nominal, Mapping):
        raise TypeError("invalid currency nominal")

    candidates = (
        None if shared else _CASH_FIGI_CODES.get(figi or ""),
        _CASH_TICKER_CODES.get(ticker or "") or (ticker if ticker in balances else None),
        _Text(row, "isoCurrencyName"), _Text(metadata, "isoCurrencyName"), _Text(nominal, "currency"),
    )
    codes = {Money(0, code).currency for code in candidates if code}

    if len(codes) > 1:
        raise ValueError("conflicting T-Invest currency identifiers")

    return next(iter(codes), None), metadata


def _HoldingIdentity(row: _Row) -> tuple[str, str]:
    """Validate all aliases before selecting the custody source and listing identifiers."""

    uid, figi, source = _Uid(row), _Text(row, "figi"), _Text(row, "positionUid")

    if uid is None and figi is None:
        raise ValueError("T-Invest holding requires an instrument UID or FIGI")

    instrument = _Identity(uid or figi)

    return _Identity(source or instrument), instrument


def _Holding(
    row: _Row, catalogue: tuple[_Row, ...], balances: dict[str, Decimal], rates: dict[str, Decimal], shared_figis: set[str],
) -> ValuedHolding:
    """Identify a holding and collect same-response FX marks before pricing any securities."""

    source, instrument = _HoldingIdentity(row)
    units = _DecodeQuantity(row.get("quantity"))
    kind = _Text(row, "instrumentType")
    mark = _Money(row, "currentPrice") if row.get("currentPrice") is not None else None

    if kind in (None, "currency"):
        code, metadata = _CashIdentity(row, catalogue, balances, shared_figis)

        if code or kind == "currency":
            rate = None

            if code == "RUB":
                rate = Decimal(1)

                if mark is not None and (mark.currency != "RUB" or mark.amount != rate):
                    raise ValueError("invalid RUB cash mark")

            elif code and mark is not None and mark.currency == "RUB" and mark.amount > 0:
                rate = mark.amount

                if rates.setdefault(code, rate) != rate:
                    raise ValueError("conflicting cash conversion rates")

            return ValuedHolding(
                source, instrument, "cash", code, units, None, units * rate if rate else None,
                bool(metadata and code), _Text(metadata, "countryOfRisk"), "cash",
            )

    asset = _INSTRUMENT_KINDS[kind].value if kind in _INSTRUMENT_KINDS else "unknown"

    return ValuedHolding(
        source, instrument, asset,
        mark.currency if mark and asset != "unknown" else None, units, None, None, False,
    )


def _SpotValue(row: _Row, holding: ValuedHolding, rates: dict[str, Decimal]) -> Decimal | None:
    """Use only known spot prices, same-currency accrued coupons and observed FX rates."""

    if row.get("instrumentType") not in _SPOT or holding.currency not in rates:
        return None

    price = _Money(row, "currentPrice").amount

    if holding.asset == "bond":
        if row.get("currentNkd") is None:
            return None

        accrual = _Money(row, "currentNkd")

        if accrual.currency != holding.currency:
            raise ValueError("bond price and coupon currencies differ")

        price += accrual.amount

    return holding.quantity * price * rates[holding.currency]


def _CustodyMatches(row: _Row, item: _Row) -> bool:
    """Distinguish two custody pools of one instrument before comparing listing aliases."""

    source, pool = _Text(row, "positionUid"), _Text(item, "positionUid")

    if source and pool and source != pool:
        return False

    return _Matches(row, item)


def _CheckCustody(rows: list[_Row], holdings: list[ValuedHolding], limits: _Row) -> None:
    """Require explicit zero balances and reservations on unmatched custody rows."""

    for field, asset in (("securities", None), ("futures", "future"), ("options", "option")):
        if field not in limits:
            continue

        candidates = [
            row for row, holding in zip(rows, holdings, strict=True)
            if holding.asset == "unknown" or (holding.asset in _SPOT.values() if asset is None else holding.asset == asset)
        ]

        for item in _Rows(limits, field):
            if any(_CustodyMatches(row, item) for row in candidates):
                continue

            # A balance can be short. Do not net it against a positive reservation.
            if any(
                key not in item or _DecodeQuantity({"units": item[key], "nano": 0})
                for key in ("balance", "blocked")
            ):
                raise ValueError("unmatched custody balance or reservation")


def _ReservedSecurity(
    row: _Row, holding: ValuedHolding, custody: list[_Row], rows: list[_Row],
) -> Decimal | None:
    """Accept an unambiguous unit reservation only if free plus blocked agrees with units."""

    matches = [item for item in custody if _CustodyMatches(row, item)]

    if len(matches) != 1 or matches[0].get("exchangeBlocked") or holding.quantity < 0:
        return None

    if sum(_CustodyMatches(other, matches[0]) for other in rows) != 1:
        return None

    balance, blocked = _Count(matches[0], "balance"), _Count(matches[0], "blocked")

    if balance is None or blocked is None or balance + blocked != holding.quantity:
        return None

    return Decimal(blocked)


def _Holdings(
    rows: list[_Row], limits: _Row, catalogue: tuple[_Row, ...],
) -> tuple[tuple[ValuedHolding, ...], dict[str, dict[str, Decimal]]]:
    """Check original identities and native balances independently of the valuation total."""

    if not any(field in limits for field in ("money", "securities", "futures", "options")):
        raise ValueError("missing T-Invest custody evidence")

    available = limits.get("limitsLoadingInProgress") is False
    balances = _Balances(limits, "money") if available and "money" in limits else {}
    blocked = _Balances(limits, "blocked") if available and "blocked" in limits else None
    securities = _Rows(limits, "securities") if available and "securities" in limits else []
    rates = {"RUB": Decimal(1)}
    figi_uids: defaultdict[str, set[str]] = defaultdict(set)

    for row in (*rows, *catalogue):
        uid, figi = _Uid(row), _Text(row, "figi")

        if uid and figi:
            figi_uids[figi].add(uid)

    shared_figis = {figi for figi, uids in figi_uids.items() if len(uids) > 1}
    holdings = [_Holding(row, catalogue, balances, rates, shared_figis) for row in rows]

    if available:
        _CheckCustody(rows, holdings, limits)

    counts: Counter[str | None] = Counter()
    denominations: dict[tuple[str, str], str] = {}
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)

    for row, item in zip(rows, holdings, strict=True):
        if item.asset != "cash":
            continue

        counts[item.currency] += 1

        if item.currency:
            uid = _Uid(row)
            key = ("uid" if uid else "figi", item.instrument_id)

            if denominations.setdefault(key, item.currency) != item.currency:
                raise ValueError("conflicting T-Invest currency identifiers")

            totals[item.currency] += item.quantity

    # GetPortfolio supplies gross units. GetPositions may report that same
    # amount or the free part. Reconcile native units before assigning reserves.
    for code in balances.keys() & totals.keys():
        if balances[code] == totals[code]:
            continue

        if blocked is None or code not in blocked or balances[code] + blocked[code] != totals[code]:
            raise ValueError("portfolio and custody cash quantities disagree")

    for index, (row, item) in enumerate(zip(rows, holdings, strict=True)):
        if item.asset != "cash":
            holdings[index] = replace(
                item, value=_SpotValue(row, item, rates),
                reserved_units=_ReservedSecurity(row, item, securities, rows) if item.asset in _SPOT.values() else None,
            )

        elif blocked is not None and item.currency in balances and counts[item.currency] == 1:
            reserved = blocked.get(item.currency, Decimal(0))

            if not reserved or reserved <= item.quantity:
                holdings[index] = replace(item, reserved_units=blocked.pop(item.currency, Decimal(0)))

    # Unmatched balances may refer to a source with unknown denomination.
    # Preserve that evidence separately without counting another position.
    ambiguous = None in counts or any(item.asset == "unknown" for item in holdings)
    unassigned = {}

    for code, units in balances.items():
        if code in counts or not (units or (blocked and blocked.get(code))):
            continue

        if ambiguous:
            unassigned[code] = units
            continue

        source = f"GetPositions:{code.lower()}"
        # Without a portfolio row the custody amount alone cannot distinguish
        # free from gross. Keep a positive reserve separate from this observation.
        reserve = Decimal(0) if blocked is not None and not blocked.get(code) else None

        holdings.append(ValuedHolding(
            source, source, "cash", code, units, reserve,
            units if code == "RUB" and reserve is not None else None, False, sector="cash",
        ))

    if len({item.source_id for item in holdings}) != len(holdings):
        raise ValueError("duplicate T-Invest holding identity")

    evidence = {}

    if unassigned:
        evidence["unallocated_cash_balances"] = unassigned

    if remaining := {code: amount for code, amount in (blocked or {}).items() if amount}:
        evidence["unallocated_cash_reservations"] = remaining

    return tuple(holdings), evidence


def _Orders(payload: _Row) -> tuple[_Row, ...]:
    """Project active exchange orders in lots without assigning their size as a cash reserve."""

    mapper = BindTInvest()
    result = []
    seen = set()

    for row in _Rows(payload, "orders"):
        order = mapper.Order(row)
        mapper.OpenOrder(order)
        order_id = _Identity(order.order_id)
        instrument_id = _Identity(order.instrument.primary.value)

        if order_id in seen:
            raise ValueError("duplicate active order identity")

        seen.add(order_id)
        result.append({
            "order_id": order_id, "instrument_id": instrument_id,
            "side": order.side, "status": order.status,
            "requested_lots": order.requested_lots, "filled_lots": order.filled_lots,
        })

    return tuple(result)


def _BondListings(rows: list[_Row], limits: _Row) -> dict[str, _Row]:
    """Link observed bond aliases before any optional requests can reuse the response buffers."""

    bonds = [row for row in rows if row.get("instrumentType") == "bond"]
    aliases = [(_Uid(row), _Text(row, "figi")) for row in bonds]
    held_uids = {uid for uid, _ in aliases if uid}

    if bonds and limits.get("limitsLoadingInProgress") is False and "securities" in limits:
        aliases.extend(
            (_Uid(row) or _Uid(item), _Text(row, "figi") or _Text(item, "figi"))
            for item in _Rows(limits, "securities") for row in bonds if _CustodyMatches(row, item)
        )

    figis: dict[str, str] = {}
    uids: defaultdict[str, set[str]] = defaultdict(set)

    for uid, figi in aliases:
        if uid and figi:
            if figis.setdefault(uid, figi) != figi:
                raise ValueError("conflicting T-Invest bond identity")

            uids[figi].add(uid)

    listings: dict[str, _Row] = {}

    for row in bonds:
        uid, figi = _Uid(row), _Text(row, "figi")

        if uid:
            listings[uid] = {"instrumentUid": uid, "figi": figis.get(uid)}

        elif figi:
            matches = uids.get(figi, set())

            if len(matches) > 1:
                raise ValueError("ambiguous T-Invest bond identity")

            uid = next(iter(matches), None)
            # A custody-only UID may guide the request, but replay needs the portfolio's ID.
            held_id = uid if uid and uid in held_uids else figi
            listings[uid or figi] = {"instrumentUid": uid, "figi": figi, "held_id": held_id}

        else:
            raise ValueError("bond calendar requires an instrument UID or FIGI")

    return listings


def _Calendar(read: _Read, listings: Mapping[str, _Row], start: datetime, end: datetime) -> tuple[_Row, ...]:
    """Read each held bond schedule once and retain per-bond amounts."""

    result = []
    seen = set()

    for instrument, aliases in listings.items():
        payload = read("InstrumentsService/GetBondCoupons", {
            "instrumentId": instrument, "from": start.isoformat(), "to": end.isoformat(),
        })

        for event in _Rows(payload, "events"):
            number = _Count(event, "couponNumber", positive=True)
            stamp = _ExactTimestamp(event, "couponDate")

            if number is None or stamp is None or not start <= stamp <= end:
                raise ValueError("missing or out-of-period coupon")

            if (instrument, number) in seen or not _Matches(aliases, event, match_position=False):
                raise ValueError("duplicate or unrelated bond coupon")

            seen.add((instrument, number))
            value = _Money(event, "payOneBond")

            if value.amount < 0:
                raise ValueError("negative bond coupon")

            result.append({
                "instrument_id": aliases.get("held_id", instrument), "coupon_number": number,
                "coupon_date": stamp,
                "amount_per_bond": value.amount, "currency": value.currency,
            })

    return tuple(result)


def _CouponPeriod(value: tuple[datetime, datetime] | None) -> tuple[datetime, datetime] | None:
    """Normalize one explicit observation window without consulting the system clock."""

    if value is None:
        return None

    if not isinstance(value, tuple) or len(value) != 2 or not all(
        isinstance(time, datetime) and time.utcoffset() is not None for time in value
    ):
        raise ValueError("expected an aware coupon period")

    period = value[0].astimezone(UTC), value[1].astimezone(UTC)

    if period[0] >= period[1]:
        raise ValueError("expected an increasing coupon period")

    return period


def _ExitHoldings(rows: list[_Row], holdings: tuple[ValuedHolding, ...]) -> tuple[_Row, ...]:
    """Retain the lot and listing evidence omitted from the default valued holdings."""

    result = []

    for row, holding in zip(rows, holdings[:len(rows)], strict=True):
        uid, figi = _Uid(row), _Text(row, "figi")
        if uid is None and figi is None:
            raise ValueError("T-Invest exit holding requires an instrument UID or FIGI")

        lots = row.get("quantityLots")
        result.append({
            "source_id": holding.source_id,
            "namespace": "instrument_uid" if uid else "figi",
            "figi_alias": figi if uid else None,
            "lots": None if lots is None else _DecodeQuantity(lots),
        })

    # Custody can contribute a cash row with no broker listing or observed lot count.
    result.extend({
        "source_id": holding.source_id, "namespace": "custody_currency", "figi_alias": None, "lots": None,
    } for holding in holdings[len(rows):])

    return tuple(result)


def _ExitHoldingsChecksum(
    account: AccountRef, observed_at: datetime, holdings: tuple[ValuedHolding, ...], evidence: tuple[_Row, ...],
) -> str:
    """Record consistency of the observed scope, holdings and exit fields in one checksum."""

    values = (
        account.provider, account.environment.value, account.account_id, observed_at.isoformat(),
        tuple(
            (
                holding.source_id, holding.instrument_id, holding.asset, str(holding.quantity),
                row["namespace"], row["figi_alias"], None if row["lots"] is None else str(row["lots"]),
            ) for holding, row in zip(holdings, evidence, strict=True)
        ),
    )
    return sha256(json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def PortfolioFromTInvestOverview(snapshot: Projection) -> PortfolioSnapshot:
    """Recover normalized holdings from an opt-in Overview observation without I/O.

    Accept the original snapshot or its versioned JSON round trip. Missing
    reported lots stay unknown. Custody-only cash has no listing or lot count.
    The saved checksum checks consistency between blocks. Trust in the saved
    file's origin is established separately.
    """

    if type(snapshot) is not Projection or snapshot.name != "overview_snapshot":
        raise TypeError("expected a T-Invest Overview snapshot")

    data = snapshot.data
    environment, account_id = data.get("environment"), data.get("account_id")
    if (
        type(data.get("provider")) is not str or data["provider"] != _PROVIDER
        or type(environment) is not str or type(account_id) is not str
    ):
        raise ValueError("expected a T-Invest Overview account scope")

    account = AccountRef(_PROVIDER, Environment(environment), _Identity(account_id))
    observed_at = _SnapshotTime(data.get("observed_at")).astimezone(UTC)
    evidence = data.get("exit_holdings")

    if type(evidence) is not tuple:
        raise ValueError("the Overview snapshot requires opt-in exit holdings")

    holdings = Positions(data)
    if len(holdings) != len(evidence):
        raise ValueError("exit holdings do not cover the Overview positions")

    positions = []
    for holding, row in zip(holdings, evidence, strict=True):
        if not isinstance(row, Mapping) or row.keys() != {"source_id", "namespace", "figi_alias", "lots"}:
            raise ValueError("invalid Overview exit holding fields")

        source_id, namespace, alias, lots = (row[key] for key in ("source_id", "namespace", "figi_alias", "lots"))
        if (
            type(source_id) is not str or type(holding.source_id) is not str or source_id != holding.source_id
            or type(holding.instrument_id) is not str or type(holding.asset) is not str
            or type(holding.quantity) is not Decimal
            or type(namespace) is not str or namespace not in ("instrument_uid", "figi", "custody_currency")
            or (alias is not None and (type(alias) is not str or namespace != "instrument_uid"))
            or (lots is not None and (type(lots) is not Decimal or not lots.is_finite()))
            or (namespace == "custody_currency" and (
                holding.asset != "cash" or source_id != holding.instrument_id or lots is not None
            ))
        ):
            raise ValueError("exit holding does not match the Overview position")

        kind = InstrumentKind.CURRENCY if holding.asset == "cash" else InstrumentKind(holding.asset)
        instrument = InstrumentRef(
            _PROVIDER, NativeIdentifier(namespace, holding.instrument_id),
            () if alias is None else (NativeIdentifier("figi", _Identity(alias)),),
        )
        positions.append(PortfolioPosition(instrument, kind, holding.quantity, lots, source_id=source_id))

    checksum = data.get("exit_holdings_checksum")
    if type(checksum) is not str or checksum != _ExitHoldingsChecksum(account, observed_at, holdings, evidence):
        raise ValueError("exit holdings do not match the recorded observation")

    return PortfolioSnapshot(account, observed_at, tuple(positions))


def _ReplayOverview(
    config: SessionConfig,
    snapshot: Projection,
    *,
    include_orders: bool,
    coupon_period: tuple[datetime, datetime] | None,
    include_exit_holdings: bool,
) -> Projection:
    """Validate immutable supplied evidence under the same scope and selection with zero reads."""

    if not isinstance(snapshot, Projection) or snapshot.name != "overview_snapshot":
        raise TypeError("expected an overview snapshot projection")

    data = snapshot.data
    account = config.account
    observed_at = data.get("observed_at")

    if (
        data.get("base_currency") != "RUB"
        or data.get("conflict") != Conflict.UNVERIFIED.value
        or data.get("provider") != account.provider
        or data.get("environment") != account.environment.value
        or data.get("account_id") != account.account_id
        or data.get("include_orders") is not include_orders
        or data.get("coupon_period") != coupon_period
        or (data.get("orders") is not None) != include_orders
        or (data.get("calendar") is not None) != (coupon_period is not None)
        or ("exit_holdings" in data) != include_exit_holdings
        or ("exit_holdings_checksum" in data) != include_exit_holdings
    ):
        raise ValueError("overview evidence does not match the session and selection")

    if not isinstance(observed_at, datetime) or observed_at.utcoffset() != timedelta(0):
        raise ValueError("overview evidence requires a UTC observation time")

    # Re-run the provider-neutral invariants. The result is deliberately
    # discarded so replay returns the original immutable evidence object.
    QueryOverview(data, lambda _name, fields: fields)

    if include_exit_holdings:
        PortfolioFromTInvestOverview(snapshot)

    return snapshot


def ReadTInvestOverviewSnapshot(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
    *,
    currency_catalogue: Iterable[Mapping[str, Any]] = (),
    include_orders: bool = False,
    coupon_period: tuple[datetime, datetime] | None = None,
    snapshot: Projection | None = None,
    include_exit_holdings: bool = False,
) -> Projection:
    """Read portfolio and custody once under a fixed endpoint and close the owned transport.

    Each optional currency catalogue row identifies a listing by figi or uid,
    with isoCurrencyName or nominal.currency and optionally countryOfRisk.
    Cash, shares, funds and bonds use exact RUB marks. Missing prices and unsupported valuations stay
    unknown. Unassigned native balances and reservations are kept separately
    when allocating them to individual sources would be ambiguous.
    An optional GetOrders read covers exchange orders only. An explicit aware
    interval requests a per-bond coupon schedule for each held bond. A supplied
    immutable snapshot with the same account and selection is replayed with zero
    transport calls. Unrequested blocks remain null. Account errors, malformed replies and conflicting
    balances fail the read without a retry or a change of environment.

    Set include_exit_holdings to retain observed lots and native aliases for
    offline exit estimates on the same observation. This makes no extra requests.

    Pass the result's data to QueryOverview with Projection or serialize its
    name and data with SerializeProjection for the offline overview command.
    """

    if config.account.provider != _PROVIDER or type(include_orders) is not bool:
        raise ValueError("expected a T-Invest account and explicit boolean order selection")

    if type(include_exit_holdings) is not bool:
        raise ValueError("include_exit_holdings must be a boolean")

    _ValidateEndpoint(config)
    _Identity(config.account.account_id)
    catalogue = tuple(currency_catalogue)

    if not all(isinstance(item, Mapping) for item in catalogue):
        raise ValueError("expected currency catalogue rows")

    coupon_period = _CouponPeriod(coupon_period)

    if snapshot is not None:
        if catalogue:
            raise ValueError("supplied overview evidence cannot be enriched")

        return _ReplayOverview(
            config, snapshot, include_orders=include_orders, coupon_period=coupon_period,
            include_exit_holdings=include_exit_holdings,
        )

    account = config.account
    endpoint = config.endpoint.rstrip("/") + "/tinkoff.public.invest.api.contract.v1."
    transport = transport_factory(config)

    def Read(route: str, body: Mapping[str, str]) -> _Row:
        """Reject foreign account evidence or an error response before enrichment."""

        payload = transport.Post(endpoint + route, body)

        if not isinstance(payload, Mapping):
            raise TypeError("T-Invest overview response must be an object")

        try:
            _CheckPortfolioScope(config, payload, "totalAmountPortfolio", envelope=True)

            for key in ("positions", "money", "blocked", "securities", "futures", "options", "orders", "events"):
                if key in payload:
                    for row in _Rows(payload, key):
                        _CheckPortfolioScope(config, row, *_ROW_AMOUNTS.get(key, ()))

        except RuntimeError:
            raise ValueError("invalid overview response") from None

        return payload

    try:
        portfolio = Read(_PORTFOLIO_ROUTES[account.environment], {"accountId": account.account_id})
        observed_at = datetime.now(UTC)
        nav = _Money(portfolio, "totalAmountPortfolio")

        if nav.currency != "RUB":
            raise ValueError("expected totalAmountPortfolio in RUB")

        rows = [_Detach(row) for row in _Rows(portfolio, "positions")]
        sources = tuple(_HoldingIdentity(row)[0] for row in rows)

        if len(set(sources)) != len(sources):
            raise ValueError("duplicate T-Invest holding identity")

        limits = Read("OperationsService/GetPositions", {"accountId": account.account_id})

        if portfolio.get("positions") != rows:
            raise ValueError("the original holdings changed during enrichment")

        with localcontext(Context(prec=96, traps=[Inexact, InvalidOperation, Overflow])):
            holdings, evidence = _Holdings(rows, limits, catalogue)

        if sources != tuple(item.source_id for item in holdings[:len(rows)]):
            raise ValueError("the original holdings changed during enrichment")

        exit_evidence = {}
        if include_exit_holdings:
            exit_holdings = _ExitHoldings(rows, holdings)
            exit_evidence = {
                "exit_holdings": exit_holdings,
                "exit_holdings_checksum": _ExitHoldingsChecksum(account, observed_at, holdings, exit_holdings),
            }

        listings = _BondListings(rows, limits) if coupon_period is not None else {}
        orders = _Orders(Read("OrdersService/GetOrders", {"accountId": account.account_id})) if include_orders else None
        calendar = _Calendar(Read, listings, *coupon_period) if coupon_period is not None else None

        return Projection("overview_snapshot", {
            "currency_policy_version": POLICY_VERSION,
            "provider": account.provider, "environment": account.environment.value, "account_id": account.account_id,
            "observed_at": observed_at, "conflict": Conflict.UNVERIFIED, "nav": nav.amount, "base_currency": nav.currency,
            "include_orders": include_orders, "coupon_period": coupon_period,
            "source_ids": sources + tuple(item.source_id for item in holdings[len(rows):]),
            "positions": tuple(asdict(item) for item in holdings),
            "orders": orders, "calendar": calendar, **evidence, **exit_evidence,
        })

    finally:
        transport.Close()
