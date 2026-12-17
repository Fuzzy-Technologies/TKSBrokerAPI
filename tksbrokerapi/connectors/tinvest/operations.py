"""Verify previously collected T-Invest operation pages against independent posting evidence.

An operation ID identifies a row in one response, not an execution across
services. Only the supplied evidence establishes stable order and event keys,
per-fill allocations, execution times and the treatment of accrued interest.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import (
    Context,
    Decimal,
    DecimalException,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)

from tksbrokerapi.connectors.tinvest.mapping import _Count, _Required, _Text
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.connectors.tinvest.reads import _IsComplete
from tksbrokerapi.domain.money import Money
from tksbrokerapi.ledger import (
    LEDGER_PRECISION,
    Ledger,
    LotPeriod,
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)

type _Row = Mapping[str, object]
type _Execution = tuple[datetime, int]
type _Trade = tuple[_Execution, Money | None]
type _Allocation = tuple[frozenset[str], _Trade]
type _Trades = dict[str, _Allocation]
_KINDS = {
    "OPERATION_TYPE_BUY": PostingKind.BUY,
    "OPERATION_TYPE_SELL": PostingKind.SELL,
    "OPERATION_TYPE_BROKER_FEE": PostingKind.FEE,
}
_ASSETS = {"bond": 1, "share": 2, "currency": 3, "etf": 4}
_TRADE_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6}0{0,3})?(?:Z|[+-]\d{2}:[0-5]\d)", re.ASCII,
)


def _Record(value: object, account_id: str, *, cursor_page: bool = False) -> _Row:
    """Reject explicit error markers and scope changes at every consumed level."""

    if not isinstance(value, Mapping) or "error" in value or "code" in value:
        raise UnresolvedHistory("invalid operation record")

    if not _IsComplete(value, cursor_page=cursor_page):
        raise UnresolvedHistory("incomplete operation record")

    if any(value.get(field, account_id) != account_id for field in ("accountId", "brokerAccountId")):
        raise UnresolvedHistory("unexpected operation account")

    return value


def _Items(account_id: str, pages: Iterable[tuple[str | None, _Row]]) -> Iterable[_Row]:
    """Require one contiguous, explicitly terminated cursor chain for the selected account."""

    expected = None
    seen: set[str] = set()
    complete = False

    for pair in pages:
        if complete or not isinstance(pair, tuple) or len(pair) != 2 or pair[0] != expected:
            raise UnresolvedHistory("unexpected operations cursor")

        page = _Record(pair[1], account_id, cursor_page=True)
        rows, has_next = page.get("items"), page.get("hasNext")

        if not isinstance(rows, list) or type(has_next) is not bool:
            raise UnresolvedHistory("missing operations or completion status")

        for value in rows:
            item = _Record(value, account_id)

            if item.get("brokerAccountId") != account_id:
                raise UnresolvedHistory("unexpected operation account")

            yield item

        complete = not has_next

        if not complete:
            expected = _Required(page, "nextCursor")

            if expected in seen:
                raise UnresolvedHistory("repeated operations cursor")

            seen.add(expected)

    if not complete:
        raise UnresolvedHistory("incomplete operations window")


def _CheckTrades(info: object, matches: list[Posting]) -> _Trades:
    """Match trades to stable event groups by independently verified time and units."""

    account_id = matches[0].account_id
    trades = _Record(info, account_id).get("trades")

    if not isinstance(trades, list) or len(trades) != len(matches):
        raise UnresolvedHistory("incomplete trade breakdown")

    observed: dict[str, _Trade] = {}

    for value in trades:
        trade = _Record(value, account_id)
        number = _Required(trade, "num")
        units = _Count(trade, "quantity", positive=True)
        stamp = _Required(trade, "date")

        if number in observed or units is None:
            raise UnresolvedHistory("duplicate trade or unsupported quantity")

        if not _TRADE_TIME.fullmatch(stamp):
            raise UnresolvedHistory("unsupported trade timestamp or precision")

        instant = datetime.fromisoformat(stamp)
        price = DecodeMoney(_Record(trade["price"], account_id)) if "price" in trade else None
        observed[number] = (instant.astimezone(UTC), units), price

    expected: defaultdict[_Execution, set[str]] = defaultdict(set)

    for row in matches:
        expected[row.occurred_at, row.units].add(row.event_key)

    actual = Counter(execution for execution, _ in observed.values())

    if actual != {execution: len(events) for execution, events in expected.items()}:
        raise UnresolvedHistory("trade times or quantities differ from allocations")

    groups = {execution: frozenset(events) for execution, events in expected.items()}

    return {number: (groups[trade[0]], trade) for number, trade in observed.items()}


def _CheckOperation(item: _Row, matches: list[Posting]) -> _Trades:
    """Compare booked cash and executed units without reconstructing either from a displayed price."""

    account_id = matches[0].account_id
    instrument = _Required(item, "instrumentUid")
    figi = _Text(item, "figi")

    if len({row.order_key for row in matches}) != 1:
        raise UnresolvedHistory("ambiguous order")

    money = DecodeMoney(_Record(item.get("payment"), account_id))

    if any(row.NativeInstrument("instrument_uid") != instrument or row.currency != money.currency for row in matches):
        raise UnresolvedHistory("operation instrument or currency differs from evidence")

    if figi is not None and any(row.NativeInstrument("figi") not in (None, figi) for row in matches):
        raise UnresolvedHistory("operation FIGI differs from evidence")

    if sum((row.payment for row in matches), Decimal(0)) != money.amount:
        raise UnresolvedHistory("operation payment differs from posted allocations")

    if "accruedInt" in item:
        interest = DecodeMoney(_Record(item["accruedInt"], account_id))
        amount = sum((row.accrued_interest for row in matches), Decimal(0))

        if interest.currency != money.currency or interest.amount.copy_abs() != amount:
            raise UnresolvedHistory("accrued interest differs from evidence")

    if matches[0].kind is PostingKind.FEE:
        if len(matches) != 1 or any(
            _Count(item, field) not in (None, 0) for field in ("quantity", "quantityDone", "quantityRest")
        ):
            raise UnresolvedHistory("ambiguous broker charge")

        if "tradesInfo" in item and _Record(item["tradesInfo"], account_id).get("trades") != []:
            raise UnresolvedHistory("broker charge contains execution evidence")

        return {}

    asset = _Required(item, "instrumentType")

    if asset not in _ASSETS:
        raise UnresolvedHistory("unsupported instrument for cash reconciliation")

    kind = item.get("instrumentKind", 0)

    if type(kind) not in (int, str) or kind not in (
        0, "INSTRUMENT_TYPE_UNSPECIFIED", _ASSETS[asset], f"INSTRUMENT_TYPE_{asset.upper()}",
    ):
        raise UnresolvedHistory("conflicting instrument type")

    executed = _Count(item, "quantityDone", positive=True)
    requested = _Count(item, "quantity", positive=True)
    remaining = _Count(item, "quantityRest")

    if executed is None or executed != sum(row.units for row in matches):
        raise UnresolvedHistory("unconfirmed execution quantity")

    if requested is None and remaining:
        raise UnresolvedHistory("remaining units have no requested quantity")

    if requested is not None and (requested < executed or remaining is not None and requested != executed + remaining):
        raise UnresolvedHistory("conflicting execution quantities")

    if asset == "bond" and any(type(row.accrued_in_payment) is not bool for row in matches):
        raise UnresolvedHistory("bond requires explicit accrued interest treatment")

    if asset != "bond" and any(row.accrued_interest for row in matches):
        raise UnresolvedHistory("accrued interest requires a bond")

    if "tradesInfo" in item:
        return _CheckTrades(item["tradesInfo"], matches)

    if len(matches) > 1:
        raise UnresolvedHistory("split operation requires a trade breakdown")

    return {}


def _CheckDistinctBindings(choices: list[frozenset[str]]) -> None:
    """Require a different candidate event for every trade in one observed breakdown."""

    assigned: list[str | None] = [None] * len(choices)
    owners: dict[str, int] = {}

    for index in range(len(choices)):
        # A previous choice can move to another candidate to free an event.
        pending = [index]
        predecessors: dict[str, int] = {}
        free = None

        for contender in pending:
            for event in choices[contender] - predecessors.keys():
                predecessors[event] = contender
                owner = owners.get(event)

                if owner is None:
                    free = event
                    break

                pending.append(owner)

            if free is not None:
                break

        if free is None:
            raise UnresolvedHistory("order trades do not have distinct allocations")

        while free is not None:
            contender = predecessors[free]
            owners[free] = contender
            free, assigned[contender] = assigned[contender], free


def ReconcileTInvestOperations(
    account_id: str, pages: Iterable[tuple[str | None, _Row]], *, evidence: Iterable[Posting],
    lot_history: Iterable[LotPeriod] = (),
) -> Ledger:
    """Check one filtered GetOperationsByCursor window without contacting a broker.

    Supply (sent cursor, response) pairs starting with None. Each executed
    purchase, sale or separate broker charge requires independent Posting
    records for this account, with the instrument UID and observed operation
    ID. Link revised IDs to the same stable keys in that evidence. The
    commission field of a purchase is never treated as another posted fee.
    Unsupported or unmatched rows and incomplete pages raise UnresolvedHistory.
    """

    try:
        ledger = ReconcileLedger(account_id, evidence, lot_history=lot_history)
        index: defaultdict[tuple[PostingKind, str], list[Posting]] = defaultdict(list)

        for movement in ledger.movements:
            for source_id in movement.source_ids:
                index[movement.posting.kind, source_id].append(movement.posting)

        unmatched = set(index)
        details: dict[tuple[PostingKind, str], _Trades] = {}
        allocations: dict[tuple[str, str], _Allocation] = {}
        operation_prices: dict[tuple[str, frozenset[str]], Money] = {}
        execution_prices: dict[tuple[str, str], tuple[frozenset[str], Counter[Money | None]]] = {}

        with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
            for item in _Items(account_id, pages):
                kind = _KINDS.get(_Required(item, "type"))

                if kind is None or item.get("state") != "OPERATION_STATE_EXECUTED":
                    raise UnresolvedHistory("expected an executed purchase, sale or broker charge")

                key = kind, _Required(item, "id")

                if key not in index:
                    raise UnresolvedHistory("no independent posting evidence for operation")

                matches = index[key]
                trades = _CheckOperation(item, matches)
                order = matches[0].order_key

                if kind is not PostingKind.FEE and "price" in item:
                    # An operation price describes the whole group. A subset can have a different price.
                    group = order, frozenset(row.event_key for row in matches)
                    price = DecodeMoney(_Record(item["price"], account_id))

                    if operation_prices.setdefault(group, price) != price:
                        raise UnresolvedHistory("conflicting operation price for the same executions")

                if kind is PostingKind.FEE and (parent := _Text(item, "parentOperationId")):
                    for side in (PostingKind.BUY, PostingKind.SELL):
                        related = index.get((side, parent))

                        if related and related[0].order_key != order:
                            raise UnresolvedHistory("broker charge refers to a different known order")

                if details.setdefault(key, trades) != trades:
                    raise UnresolvedHistory("inconsistent trade breakdown on replay")

                prices: defaultdict[frozenset[str], Counter[Money | None]] = defaultdict(Counter)

                for number, (events, trade) in trades.items():
                    binding = order, number
                    previous_events, previous_trade = allocations.get(binding, (events, trade))
                    common = events & previous_events

                    if not common or trade != previous_trade:
                        raise UnresolvedHistory("one order trade points to distinct allocations")

                    allocations[binding] = common, trade
                    prices[events][trade[1]] += 1

                for events, values in prices.items():
                    # A uniform price is attributable to each fill. Distinct prices can only
                    # be compared as a group when their execution times and units coincide.
                    uniform = len(values) == 1
                    observed = Counter(values.keys()) if uniform else values

                    for event in events:
                        scope = frozenset({event}) if uniform else events
                        previous_scope, previous_prices = execution_prices.setdefault((order, event), (scope, observed))

                        if previous_scope != scope:
                            raise UnresolvedHistory("ambiguous trade price for overlapping executions")

                        if previous_prices != observed:
                            raise UnresolvedHistory("trade values changed under revised identifiers")

                unmatched.discard(key)

        if unmatched:
            raise UnresolvedHistory("posting evidence is absent from the operations window")

        for key, trades in details.items():
            order = index[key][0].order_key
            original = [events for events, _ in trades.values()]
            narrowed = [allocations[order, number][0] for number in trades]

            if original != narrowed:
                _CheckDistinctBindings(narrowed)

        return ledger

    except UnresolvedHistory:
        raise

    except (TypeError, ValueError, OverflowError, DecimalException):
        raise UnresolvedHistory("invalid operation or posting evidence") from None
