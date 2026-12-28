"""Audit long share trades from a reconciled ledger without reads or rendering."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
)
from typing import TypedDict

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.cost_evidence import EvidenceScope
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.ledger import (
    LEDGER_PRECISION,
    CurrencyTotal,
    Ledger,
    Movement,
    Posting,
    PostingKind,
    UnresolvedHistory,
)
from tksbrokerapi.projections import Projection


@dataclass(frozen=True, slots=True)
class ShareAuditInput:
    """Declare one share, its native currency and independent closing custody in units.

    Set history_complete only for a continuous execution history starting flat.
    The caller binds the provider, environment and asset class before evaluation.
    """

    scope: EvidenceScope
    instrument_id: str
    currency: str
    history_complete: bool
    expected_units: int

    def __post_init__(self) -> None:
        """Validate explicit evidence even when the ledger has no matching rows."""

        if not isinstance(self.scope, EvidenceScope) or type(self.history_complete) is not bool:
            raise TypeError("expected an evidence scope and a boolean history declaration")

        if type(self.expected_units) is not int or self.expected_units < 0:
            raise ValueError("expected nonnegative whole share units")

        key = self.instrument_id

        if not isinstance(key, str) or not key or key != key.strip():
            raise ValueError("expected a canonical share identifier")

        code = self.currency

        if not (
            isinstance(code, str) and len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()
        ):
            raise ValueError("expected an uppercase three-letter currency")


class _Trade(TypedDict):
    """One position episode with indices into the immutable event trail."""

    status: str
    rule: str
    event_indices: tuple[int, ...]
    missing_fee_orders: tuple[str, ...]
    opened_at: datetime
    closed_at: datetime | None
    holding_microseconds: int | None
    remaining_units: int
    profit: Decimal | None


def _Text(value: object, field: str) -> str:
    """Own one exact provider string instead of retaining a dynamic scalar shell."""

    if type(value) is not str or not value or value != value.strip():
        raise UnresolvedHistory(f"invalid {field}")

    return value


def _OptionalText(value: object, field: str) -> str | None:
    """Copy an optional exact provider string without coercion."""

    return None if value is None else _Text(value, field)


def _OwnedTime(value: object, field: str) -> datetime:
    """Normalize one exact aware timestamp to an owned UTC datetime."""

    if type(value) is not datetime or value.utcoffset() is None:
        raise UnresolvedHistory(f"invalid {field}")

    return value.astimezone(UTC)


def _OwnedScope(scope: object) -> EvidenceScope:
    """Reconstruct the complete account and observation scope once."""

    if not isinstance(scope, EvidenceScope):
        raise TypeError("expected an evidence scope")

    account = scope.account

    if not isinstance(account, AccountRef):
        raise TypeError("expected an account scope")

    provider = _Text(account.provider, "provider")
    account_id = _Text(account.account_id, "account")
    environment = account.environment

    if type(environment) is not Environment:
        raise UnresolvedHistory("invalid account environment")

    source = _Text(scope.source, "evidence source")
    revision = _OptionalText(scope.revision, "evidence revision")
    observed_value = scope.observed_at

    if type(observed_value) is not datetime or observed_value.utcoffset() != timedelta(0):
        raise UnresolvedHistory("observation time must be in UTC")

    observed_at = observed_value.astimezone(UTC)

    return EvidenceScope(
        AccountRef(provider, environment, account_id),
        source,
        observed_at,
        revision,
    )


def _OwnedPosting(posting: object) -> Posting:
    """Detach one posting and rerun ledger validation on its owned values."""

    if not isinstance(posting, Posting):
        raise UnresolvedHistory("invalid ledger posting")

    aliases = posting.instrument_aliases

    if type(aliases) is not tuple:
        raise UnresolvedHistory("instrument aliases must be immutable")

    owned_aliases: list[tuple[str, str]] = []

    for pair in aliases:
        if type(pair) is not tuple or len(pair) != 2:
            raise UnresolvedHistory("invalid instrument alias")

        owned_aliases.append((
            _Text(pair[0], "instrument alias namespace"),
            _Text(pair[1], "instrument alias"),
        ))

    kind = posting.kind

    if type(kind) is not PostingKind:
        raise UnresolvedHistory("invalid posting kind")

    accrued_in_payment = posting.accrued_in_payment

    if accrued_in_payment is not None and type(accrued_in_payment) is not bool:
        raise UnresolvedHistory("invalid accrued-interest treatment")

    units = posting.units

    if type(units) is not int:
        raise UnresolvedHistory("invalid posting units")

    payment, accrued = posting.payment, posting.accrued_interest

    if type(payment) is not Decimal or type(accrued) is not Decimal:
        raise UnresolvedHistory("invalid posting cash")

    namespace = _OptionalText(posting.instrument_namespace, "instrument namespace")

    return Posting(
        account_id=_Text(posting.account_id, "posting account"),
        order_key=_Text(posting.order_key, "order"),
        event_key=_Text(posting.event_key, "event"),
        operation_id=_Text(posting.operation_id, "source"),
        instrument_id=_Text(posting.instrument_id, "instrument"),
        occurred_at=_OwnedTime(posting.occurred_at, "posting time"),
        kind=kind,
        currency=_Text(posting.currency, "posting currency"),
        payment=Decimal(payment),
        units=units,
        accrued_interest=Decimal(accrued),
        accrued_in_payment=accrued_in_payment,
        instrument_namespace=namespace,
        instrument_aliases=tuple(owned_aliases),
    )


def _OwnedMovement(movement: object) -> Movement:
    """Detach a reconciled movement before validating or projecting it."""

    if not isinstance(movement, Movement):
        raise UnresolvedHistory("invalid ledger movement")

    source_ids = movement.source_ids

    if type(source_ids) is not tuple:
        raise UnresolvedHistory("movement sources must be immutable")

    clean, accrued, amount = movement.clean, movement.accrued, movement.amount

    if any(type(value) is not Decimal for value in (clean, accrued, amount)):
        raise UnresolvedHistory("invalid movement cash")

    lot_size = movement.lot_size

    if lot_size is not None and type(lot_size) is not int:
        raise UnresolvedHistory("invalid historical lot size")

    return Movement(
        _OwnedPosting(movement.posting),
        tuple(_Text(source, "movement source") for source in source_ids),
        Decimal(clean),
        Decimal(accrued),
        Decimal(amount),
        lot_size,
    )


def _OwnedLedger(ledger: object) -> Ledger:
    """Snapshot the entire reconciled ledger and validate only the snapshot."""

    if not isinstance(ledger, Ledger):
        raise TypeError("expected a reconciled ledger")

    movements, totals = ledger.movements, ledger.totals

    if type(movements) is not tuple or type(totals) is not tuple:
        raise UnresolvedHistory("ledger requires immutable movements and totals")

    owned_totals: list[CurrencyTotal] = []

    for total in totals:
        if not isinstance(total, CurrencyTotal):
            raise UnresolvedHistory("invalid ledger cash totals")

        clean, accrued, posted_fees, amount = total.clean, total.accrued, total.posted_fees, total.amount

        if any(type(value) is not Decimal for value in (clean, accrued, amount)) or (
            posted_fees is not None and type(posted_fees) is not Decimal
        ):
            raise UnresolvedHistory("invalid ledger cash totals")

        owned_totals.append(CurrencyTotal(
            _Text(total.currency, "ledger currency"),
            Decimal(clean),
            Decimal(accrued),
            None if posted_fees is None else Decimal(posted_fees),
            Decimal(amount),
        ))

    owned = Ledger(
        _Text(ledger.account_id, "ledger account"),
        tuple(_OwnedMovement(movement) for movement in movements),
        tuple(owned_totals),
    )
    owned.CheckCash()
    return owned


def _OwnedInput(request: object) -> ShareAuditInput:
    """Reconstruct an exact audit request before any selection or calculation."""

    if type(request) is not ShareAuditInput:
        raise TypeError("expected a share audit input")

    instrument_id = request.instrument_id
    currency = request.currency
    history_complete = request.history_complete
    expected_units = request.expected_units

    if type(instrument_id) is not str or type(currency) is not str:
        raise ValueError("expected exact share and currency identifiers")

    return ShareAuditInput(
        _OwnedScope(request.scope),
        instrument_id,
        currency,
        history_complete,
        expected_units,
    )


def _Identity(value: object) -> str:
    """Keep provider identifiers opaque, rejecting missing or padded values."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise UnresolvedHistory("invalid share identity")

    return value


def _Namespace(event: Posting, known: dict[str, str]) -> str | None:
    """Check optional native references against the primary and prior alias evidence."""

    primary = getattr(event, "instrument_namespace", None)
    aliases = getattr(event, "instrument_aliases", ())

    if type(aliases) is not tuple or (primary is None and aliases):
        raise UnresolvedHistory("expected immutable aliases with a primary namespace")

    if primary is None:
        return None

    namespace = _Identity(primary)
    prefix = f"{namespace}:"

    if not event.instrument_id.startswith(prefix):
        raise UnresolvedHistory("share identifier lacks its primary namespace")

    _Identity(event.instrument_id.removeprefix(prefix))
    seen = {namespace}

    for pair in aliases:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise UnresolvedHistory("expected an instrument alias pair")

        key, value = _Identity(pair[0]), _Identity(pair[1])

        if key in seen or known.setdefault(key, value) != value:
            raise UnresolvedHistory("conflicting share aliases")

        seen.add(key)

    return namespace


def _Select(ledger: Ledger, request: ShareAuditInput) -> list[Movement]:
    """Reject mixed snapshots and ambiguous identities before grouping orders."""

    if not isinstance(ledger, Ledger) or not isinstance(request, ShareAuditInput):
        raise TypeError("expected a reconciled ledger and share audit input")

    ledger.CheckCash()

    if ledger.account_id != request.scope.account.account_id:
        raise UnresolvedHistory("ledger account disagrees with audit scope")

    rows = [row for row in ledger.movements if row.posting.instrument_id == request.instrument_id]
    namespaces = set()
    aliases: dict[str, str] = {}
    sources: dict[str, tuple[str, PostingKind, str | None]] = {}

    for row in rows:
        event = row.posting

        if event.occurred_at.astimezone(UTC) > request.scope.observed_at:
            raise UnresolvedHistory("share evidence postdates the observation")

        if row.currency != request.currency or event.accrued_interest or event.accrued_in_payment is not None:
            raise UnresolvedHistory("expected single-currency share evidence without bond accruals")

        # A parent operation may cover split fills. Each charge needs independent evidence.
        owner = event.order_key, event.kind, event.event_key if event.kind is PostingKind.FEE else None

        for source in row.source_ids:
            if sources.setdefault(source, owner) != owner:
                raise UnresolvedHistory("operation evidence crosses orders, sides or fees")

        namespaces.add(_Namespace(event, aliases))

    if any(
        row.posting.instrument_id != request.instrument_id and not sources.keys().isdisjoint(row.source_ids)
        for row in ledger.movements
    ):
        raise UnresolvedHistory("operation evidence crosses instruments")

    if len(namespaces) > 1:
        raise UnresolvedHistory("ambiguous share namespace")

    return sorted(rows, key=lambda row: (
        row.posting.occurred_at.astimezone(UTC), row.posting.order_key, row.posting.kind, row.posting.event_key,
    ))


def _Cash(values: list[Decimal]) -> Decimal:
    """Sum signed native cash without inheriting the caller's decimal precision."""

    exact = Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])
    total = Decimal(0)

    for value in values:
        total = exact.add(total, value)

    return total


def _Episodes(rows: list[Movement], expected_units: int) -> list[_Trade] | str:
    """Return all episodes or the rule preventing a reliable partition."""

    fees: dict[str, list[int]] = defaultdict(list)

    for index, row in enumerate(rows):
        if row.posting.kind is PostingKind.FEE:
            fees[row.posting.order_key].append(index)

    trades: list[_Trade] = []
    fills: list[int] = []
    orders: set[str] = set()
    assigned: set[str] = set()
    units = 0
    previous: tuple[datetime, PostingKind] | None = None

    def Episode() -> _Trade:
        """Attach each order's posted charges once, irrespective of posting time."""

        opened = rows[fills[0]].posting.occurred_at.astimezone(UTC)
        closed = None if units else rows[fills[-1]].posting.occurred_at.astimezone(UTC)
        missing = tuple(sorted(orders - fees.keys()))
        indices = tuple(sorted(fills + [i for order in orders for i in fees.get(order, ())]))

        return {
            "status": "open" if units else "incomplete" if missing else "closed",
            "rule": "remaining_units" if units else "missing_posted_fee" if missing else "flat_to_flat",
            "event_indices": indices,
            "missing_fee_orders": missing,
            "opened_at": opened,
            "closed_at": closed,
            "holding_microseconds": None if closed is None else (closed - opened) // timedelta(microseconds=1),
            "remaining_units": units,
            "profit": None if units or missing else _Cash([rows[i].amount for i in indices]),
        }

    for index, row in enumerate(rows):
        event = row.posting

        if event.kind is PostingKind.FEE:
            continue

        instant = event.occurred_at.astimezone(UTC)

        if previous is not None and previous[0] == instant and previous[1] is not event.kind:
            return "ambiguous_execution_time"

        previous = instant, event.kind

        if event.order_key in assigned:
            return "order_spans_trades"

        orders.add(event.order_key)
        fills.append(index)
        units += event.units if event.kind is PostingKind.BUY else -event.units

        if units < 0:
            return "unmatched_sale"

        if units == 0:
            trades.append(Episode())
            assigned.update(orders)
            orders.clear()
            fills.clear()

    if units != expected_units:
        return "custody_mismatch"

    if fees.keys() - assigned - orders:
        return "unmatched_fee"

    if fills:
        trades.append(Episode())

    return trades


def QueryShareAudit(ledger: Ledger, request: ShareAuditInput) -> Projection:
    """Evaluate one share in memory and return the immutable share.audit v1 projection.

    Count flat-to-flat cycles. Report elapsed time and pre-tax profit after posted
    fees in the requested currency. Reject invalid scope or cash and expose
    incomplete evidence as a rule outcome. No mark, estimate or FX is inferred.
    """

    request = _OwnedInput(request)
    ledger = _OwnedLedger(ledger)
    rows = _Select(ledger, request)
    episodes = _Episodes(rows, request.expected_units) if request.history_complete else "incomplete_history"
    trades = [] if isinstance(episodes, str) else episodes
    durations = [trade["holding_microseconds"] for trade in trades if trade["holding_microseconds"] is not None]
    profits = [trade["profit"] for trade in trades if trade["profit"] is not None]
    count = len(durations)
    total = _Cash(profits) if count and len(profits) == count else None
    mean = Context(prec=34, rounding=ROUND_HALF_EVEN, traps=[InvalidOperation, Overflow])
    rule = episodes if isinstance(episodes, str) else "closed_cycles"

    if len(profits) < count:
        rule = "missing_posted_fee"

    scope = request.scope

    currency_rule = CurrencyRule(request.currency)
    mean_profit = mean.divide(total, Decimal(count)) if total is not None else None

    return Projection("share.audit", {
        "schema_version": 1,
        "provider": scope.account.provider,
        "environment": scope.account.environment,
        "account_id": ledger.account_id,
        "source": scope.source,
        "revision": scope.revision,
        "observed_at": scope.observed_at,
        "instrument_id": request.instrument_id,
        "currency": request.currency,
        "expected_units": request.expected_units,
        "history_complete": request.history_complete,
        "events": tuple({
            "instrument_namespace": getattr(row.posting, "instrument_namespace", None),
            "instrument_aliases": tuple(sorted(getattr(row.posting, "instrument_aliases", ()))),
            "order_key": row.posting.order_key,
            "kind": row.posting.kind,
            "event_key": row.posting.event_key,
            "source_ids": tuple(sorted(row.source_ids)),
            "occurred_at": row.posting.occurred_at.astimezone(UTC),
            "units": row.posting.units,
            "amount": row.amount,
        } for row in rows),
        "trades": trades,
        "rounded": {
            "rule": currency_rule.Fields(),
            "values": {
                "total_profit": currency_rule.Round(total),
                "mean_profit": currency_rule.RoundMean(total, count) if total is not None else None,
            },
            "trade_profits": tuple(currency_rule.Round(trade["profit"]) for trade in trades),
        },
        "summary": {
            "status": "ok" if rule == "closed_cycles" else "incomplete",
            "rule": rule,
            "closed_count": None if isinstance(episodes, str) else count,
            "mean_holding_seconds": mean.divide(Decimal(sum(durations)), Decimal(count * 1_000_000)) if count else None,
            "total_profit": total,
            "mean_profit": mean_profit,
        },
    })


def QueryShareAuditTable(ledger: Ledger, requests: tuple[ShareAuditInput, ...]) -> Projection:
    """Aggregate same-scope share audits without combining currencies or recalculating trades.

    Each row is copied from the accepted ``share.audit`` projection. Open and
    incomplete cycles remain explicit. Rendering, FX conversion and broker I/O
    are outside this query.
    """

    if type(requests) is not tuple or not requests:
        raise TypeError("expected a nonempty immutable sequence of share audit inputs")

    owned_ledger = _OwnedLedger(ledger)
    owned_requests = tuple(_OwnedInput(request) for request in requests)
    scope = owned_requests[0].scope

    if any(request.scope != scope for request in owned_requests[1:]):
        raise UnresolvedHistory("share audit table inputs require one evidence scope")

    keys = [request.instrument_id for request in owned_requests]

    if len(set(keys)) != len(keys):
        raise UnresolvedHistory("share audit table inputs must use unique instruments")

    rows = []

    for request in sorted(owned_requests, key=lambda item: (item.currency, item.instrument_id)):
        audit = QueryShareAudit(owned_ledger, request)
        summary = audit.data["summary"]
        trades = audit.data["trades"]
        rounded = audit.data["rounded"]
        events = audit.data["events"]

        if (
            not isinstance(summary, Mapping) or not isinstance(trades, tuple)
            or not isinstance(rounded, Mapping) or not isinstance(events, tuple)
        ):
            raise UnresolvedHistory("share audit projection does not match schema v1")

        statuses = tuple(
            trade.get("status") for trade in trades if isinstance(trade, Mapping)
        )

        if len(statuses) != len(trades):
            raise UnresolvedHistory("share audit projection contains an invalid trade")

        incomplete = statuses.count("incomplete")

        if summary.get("status") == "incomplete" and not incomplete:
            incomplete = 1

        values = rounded.get("values")

        if not isinstance(values, Mapping):
            raise UnresolvedHistory("share audit projection lacks rounded summary values")

        rows.append({
            "instrument_id": request.instrument_id,
            "currency": request.currency,
            "expected_units": request.expected_units,
            "history_complete": request.history_complete,
            "status": summary.get("status"),
            "rule": summary.get("rule"),
            "closed_count": summary.get("closed_count"),
            "open_count": statuses.count("open"),
            "incomplete_count": incomplete,
            "mean_holding_seconds": summary.get("mean_holding_seconds"),
            "total_profit": summary.get("total_profit"),
            "mean_profit": summary.get("mean_profit"),
            "rounded_total_profit": values.get("total_profit"),
            "rounded_mean_profit": values.get("mean_profit"),
            "event_count": len(events),
        })

    return Projection("share.audit.table", {
        "schema_version": 1,
        "provider": scope.account.provider,
        "environment": scope.account.environment,
        "account_id": owned_ledger.account_id,
        "source": scope.source,
        "revision": scope.revision,
        "observed_at": scope.observed_at,
        "rows": tuple(rows),
    })
