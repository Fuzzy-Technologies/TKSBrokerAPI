"""Project bond obligations against complete, already normalized portfolio observations.

Volume counts individual securities, including fractional long quantities. Lots can
change independently and never multiply units again. Payments is the hypothetical
gross amount at that volume. Only an explicit record snapshot supports entitlement.
Only posted cash supports a credit, even after an issuer reports a cured default.

>>> from datetime import UTC, datetime
>>> from tksbrokerapi.connectors.contract import Environment
>>> from tksbrokerapi.presentation.serialization import SerializeProjection, DeserializeProjection
>>> account = AccountRef("memory", Environment.SANDBOX, "demo")
>>> bond = InstrumentRef("memory", NativeIdentifier("uid", "issue-1"))
>>> today = PortfolioPosition(bond, InstrumentKind.BOND, Decimal(5), Decimal(1))
>>> record = PortfolioPosition(bond, InstrumentKind.BOND, Decimal(2), Decimal(1))
>>> holding = PortfolioSnapshot(account, datetime(2026, 12, 15, tzinfo=UTC), (today,))
>>> earlier = PortfolioSnapshot(account, datetime(2026, 12, 1, tzinfo=UTC), (record,))
>>> coupon = BondObligation(bond, "c1", date(2026, 12, 12), "coupon", "RUB", Money(10, "RUB"), date(2026, 12, 1))
>>> view = QueryBondCalendar(holding, [coupon], record_snapshots=[earlier])
>>> row = DeserializeProjection(SerializeProjection(view.name, view.data))["data"]["rows"][0]
>>> row["Volume"], row["Payments"], row["gross_entitlement"], row["credited"]
(Decimal('5'), Decimal('50'), Decimal('20'), None)
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow
from typing import Literal

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
)
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.ledger import LEDGER_PRECISION
from tksbrokerapi.projections import Projection

type _Key = tuple[NativeIdentifier, str]
type _Amounts = dict[str, Decimal | None]
type _Holdings = dict[NativeIdentifier, Decimal]
type _Owners = dict[NativeIdentifier, NativeIdentifier]
type _Claims = dict[NativeIdentifier, set[NativeIdentifier]]


def _Label(value: str) -> None:
    """Require a stable identifier or an explicit issuer status."""

    if type(value) is not str or not value or value != value.strip():
        raise ValueError("expected a nonempty calendar label without surrounding whitespace")


def _CheckCash(value: Money) -> None:
    """Require nonnegative per-security amounts and posted credits."""

    if type(value) is not Money or value.amount < 0:
        raise ValueError("expected nonnegative money")


def _CheckInstrument(value: InstrumentRef) -> None:
    """Revalidate a provider-owned identity before it enters a financial key."""

    if (
        type(value) is not InstrumentRef or type(value.provider) is not str
        or type(value.primary) is not NativeIdentifier or type(value.aliases) is not tuple
        or any(type(alias) is not NativeIdentifier for alias in value.aliases)
    ):
        raise TypeError("expected a normalized instrument reference")

    if not value.provider or value.provider != value.provider.strip():
        raise ValueError("expected canonical instrument provider text")

    InstrumentRef.__post_init__(value)

    for alias in (value.primary, *value.aliases):
        if type(alias.namespace) is not str or type(alias.value) is not str:
            raise TypeError("expected canonical native identifier text")

        if (
            not alias.namespace or alias.namespace != alias.namespace.strip()
            or not alias.value or alias.value != alias.value.strip()
        ):
            raise ValueError("expected canonical native identifier text")

        NativeIdentifier.__post_init__(alias)


def _CheckAccount(value: AccountRef) -> None:
    """Revalidate the provider, environment and opaque account identity."""

    if (
        type(value) is not AccountRef or type(value.provider) is not str
        or type(value.environment) is not Environment or type(value.account_id) is not str
    ):
        raise TypeError("expected a normalized account reference")

    if (
        not value.provider or value.provider != value.provider.strip()
        or not value.account_id or value.account_id != value.account_id.strip()
    ):
        raise ValueError("expected canonical account identity text")

    AccountRef.__post_init__(value)


def _CheckSnapshot(value: PortfolioSnapshot) -> None:
    """Revalidate a complete account observation and every nested position."""

    if (
        type(value) is not PortfolioSnapshot or type(value.account) is not AccountRef
        or type(value.observed_at) is not datetime
    ):
        raise TypeError("expected a complete account portfolio")

    if value.observed_at.tzinfo is not UTC:
        raise ValueError("portfolio observation time must use datetime.UTC")

    _CheckAccount(value.account)

    if type(value.positions) is not tuple:
        raise TypeError("portfolio positions must be an immutable tuple")

    for position in value.positions:
        if (
            type(position) is not PortfolioPosition or type(position.kind) is not InstrumentKind
            or type(position.quantity) is not Decimal
            or (position.lots is not None and type(position.lots) is not Decimal)
        ):
            raise TypeError("expected normalized positions")

        _CheckInstrument(position.instrument)
        PortfolioPosition.__post_init__(position)

    PortfolioSnapshot.__post_init__(value)


def _CheckMoney(value: Money) -> None:
    """Reject a forged monetary shell instead of repairing it in place."""

    if (
        type(value) is not Money or type(value.amount) is not Decimal
        or type(value.currency) is not str or Money(value.amount, value.currency) != value
    ):
        raise ValueError("expected canonical money")

    _CheckCash(value)


def _CheckCurrency(value: str) -> None:
    """Require the already-normalized currency stored in published evidence."""

    if type(value) is not str:
        raise ValueError("expected a canonical obligation currency")

    try:
        canonical = Money(0, value).currency

    except (TypeError, ValueError) as error:
        raise ValueError("expected a canonical obligation currency") from error

    if canonical != value:
        raise ValueError("expected a canonical obligation currency")


def _CopyIdentifier(value: NativeIdentifier) -> NativeIdentifier:
    """Detach a validated native identity from caller-owned frozen shells."""

    if type(value) is not NativeIdentifier:
        raise TypeError("expected a canonical native identifier")

    if type(value.namespace) is not str or type(value.value) is not str:
        raise TypeError("expected canonical native identifier text")

    if (
        not value.namespace or value.namespace != value.namespace.strip()
        or not value.value or value.value != value.value.strip()
    ):
        raise ValueError("expected canonical native identifier text")

    NativeIdentifier.__post_init__(value)

    return NativeIdentifier(value.namespace, value.value)


def _CopyInstrument(value: InstrumentRef) -> InstrumentRef:
    """Detach a validated provider identity and all aliases."""

    _CheckInstrument(value)

    return InstrumentRef(
        value.provider,
        _CopyIdentifier(value.primary),
        tuple(_CopyIdentifier(alias) for alias in value.aliases),
    )


def _CopyAccount(value: AccountRef) -> AccountRef:
    """Detach a validated account scope from later iterable side effects."""

    _CheckAccount(value)

    return AccountRef(value.provider, value.environment, value.account_id)


def _CopyMoney(value: Money) -> Money:
    """Detach exact cash after rejecting forged scalar equality."""

    _CheckMoney(value)

    return Money(value.amount, value.currency)


def _CopySnapshot(value: PortfolioSnapshot) -> PortfolioSnapshot:
    """Detach a complete observation before another caller iterable can run."""

    _CheckSnapshot(value)
    positions = tuple(
        PortfolioPosition(
            _CopyInstrument(position.instrument), position.kind, position.quantity, position.lots,
            position.source_kind, position.source_id,
        )
        for position in value.positions
    )

    return PortfolioSnapshot(_CopyAccount(value.account), value.observed_at, positions)


@dataclass(frozen=True, slots=True)
class BondObligation:
    """One reconciled payment per security, keyed by listing and stable event ID.

    Use distinct IDs for coupon and principal even on a shared payment date.
    Pass a single schedule revision. Preserve unresolved amounts as None with
    explicit currency. A disputed date cannot establish cash or a record date.
    Supply a principal cutoff explicitly when the contract uses the payment date.
    Issuer status is descriptive evidence only, independent of account postings.
    """

    instrument: InstrumentRef
    event_id: str
    payment_date: date
    kind: Literal["coupon", "principal"]
    currency: str
    amount: Money | None
    record_date: date | None = None
    issuer_status: str = "scheduled"
    date_disputed: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        """Validate one dated leg without guessing a coupon or record date."""

        _Label(self.event_id)
        _Label(self.issuer_status)

        _CheckInstrument(self.instrument)

        if (
            type(self.instrument) is not InstrumentRef or type(self.kind) is not str
            or self.kind not in ("coupon", "principal")
        ):
            raise ValueError("expected a bond listing and a coupon or principal event")

        if type(self.payment_date) is not date or (
            self.record_date is not None
            and (type(self.record_date) is not date or self.record_date > self.payment_date)
        ):
            raise ValueError("invalid payment or record date")

        if type(self.date_disputed) is not bool or self.date_disputed and (
            self.amount is not None or self.record_date is not None
        ):
            raise ValueError("disputed dates cannot establish payment terms")

        object.__setattr__(self, "currency", Money(0, self.currency).currency)

        if self.amount is not None:
            _CheckMoney(self.amount)

            if self.amount.currency != self.currency:
                raise ValueError("payment currency differs from the obligation")


@dataclass(frozen=True, slots=True)
class BondCredit:
    """One posted cash amount for the account, already linked to a calendar event.

    The posting ID is stable across replays and unique within this account.
    Several distinct postings can represent partial credits for one event.
    """

    account: AccountRef
    instrument: InstrumentRef
    event_id: str
    posting_id: str
    credited_on: date
    amount: Money

    def __post_init__(self) -> None:
        """Require a dated credit bound to a single provider."""

        _Label(self.event_id)
        _Label(self.posting_id)
        _CheckAccount(self.account)
        _CheckInstrument(self.instrument)
        _CheckMoney(self.amount)

        if (
            type(self.account) is not AccountRef or type(self.instrument) is not InstrumentRef
            or self.instrument.provider != self.account.provider or type(self.credited_on) is not date
        ):
            raise ValueError("invalid credit scope or posting date")


def _CopyObligation(value: BondObligation) -> BondObligation:
    """Detach validated schedule evidence before the input iterable resumes."""

    if type(value) is not BondObligation:
        raise ValueError("obligation belongs to another provider")

    _CheckCurrency(value.currency)
    BondObligation.__post_init__(value)

    return BondObligation(
        _CopyInstrument(value.instrument), value.event_id, value.payment_date, value.kind, value.currency,
        _CopyMoney(value.amount) if value.amount is not None else None, value.record_date, value.issuer_status,
        date_disputed=value.date_disputed,
    )


def _CopyCredit(value: BondCredit) -> BondCredit:
    """Detach a validated posting before replay comparison and aggregation."""

    if type(value) is not BondCredit:
        raise ValueError("credit belongs to another account, provider or environment")

    BondCredit.__post_init__(value)

    return BondCredit(
        _CopyAccount(value.account), _CopyInstrument(value.instrument), value.event_id, value.posting_id,
        value.credited_on, _CopyMoney(value.amount),
    )


def _IdentityOwners(events: dict[_Key, BondObligation]) -> _Owners:
    """Assign every event primary and alias to exactly one normalized primary identity."""

    owners: _Owners = {}

    for event in events.values():
        primary = event.instrument.primary

        for identity in (primary, *event.instrument.aliases):
            if owners.setdefault(identity, primary) != primary:
                raise ValueError("bond calendar identity belongs to different event primaries")

    return owners


def _SelectedOwner(
    instrument: InstrumentRef, owners: _Owners, claims: _Claims, message: str,
) -> NativeIdentifier | None:
    """Record every identity claim and select only one unambiguous canonical owner."""

    key = instrument.primary
    identities = (key, *instrument.aliases)

    for identity in identities:
        claims.setdefault(identity, set()).add(key)

    claimed = tuple(owners[identity] for identity in identities if identity in owners)

    if not claimed:
        return None

    if (
        key not in owners or owners[key] != key or any(owner != key for owner in claimed)
        or any(owner != key for identity in identities for owner in claims[identity])
    ):
        raise ValueError(message)

    for identity in identities:
        if owners.setdefault(identity, key) != key:
            raise ValueError(message)

    return key


def _Units(snapshot: PortfolioSnapshot, owners: _Owners, claims: _Claims) -> _Holdings:
    """Index complete holdings by primary identity. An absent listing has zero units."""

    _CheckSnapshot(snapshot)
    units: _Holdings = {}

    for position in snapshot.positions:
        key = _SelectedOwner(
            position.instrument, owners, claims,
            "bond position identity is not normalized to its event primary",
        )

        if key is None:
            continue

        if key in units or position.kind is not InstrumentKind.BOND or position.quantity < 0:
            raise ValueError("expected one nonnegative bond position per selected listing")

        units[key] = position.quantity

    # Canonicalize only after duplicate checking so two explicit zero rows still conflict.
    return {key: value for key, value in units.items() if value}


def _Records(
    portfolio: PortfolioSnapshot, owners: _Owners, claims: _Claims, current: _Holdings,
    snapshots: Iterable[PortfolioSnapshot],
) -> dict[date, tuple[datetime, _Holdings]]:
    """Accept a single unambiguous record observation per UTC date, including replays."""

    records: dict[date, tuple[datetime, _Holdings]] = {}

    for snapshot in snapshots:
        snapshot = _CopySnapshot(snapshot)

        if (
            snapshot.account != portfolio.account
            or snapshot.observed_at > portfolio.observed_at
        ):
            raise ValueError("record snapshot is outside the account or observation boundary")

        day = snapshot.observed_at.date()
        units = _Units(snapshot, owners, claims)

        if snapshot.observed_at == portfolio.observed_at and units != current:
            raise ValueError("conflicting holdings at the same observation time")

        record = snapshot.observed_at, units

        if records.setdefault(day, record) != record:
            raise ValueError("ambiguous record snapshot for the same date")

    return records


def _Credits(
    portfolio: PortfolioSnapshot, events: dict[_Key, BondObligation], owners: _Owners, claims: _Claims,
    credits: Iterable[BondCredit],
) -> dict[_Key, list[BondCredit]]:
    """Deduplicate by account posting before aggregating, never by amount or ticker."""

    seen: dict[str, BondCredit] = {}
    groups: dict[_Key, list[BondCredit]] = defaultdict(list)

    for credit in credits:
        credit = _CopyCredit(credit)

        if credit.account != portfolio.account:
            raise ValueError("credit belongs to another account, provider or environment")

        key = credit.instrument.primary, credit.event_id
        event = events.get(key)

        if (
            event is None or credit.amount.currency != event.currency
            or credit.credited_on > portfolio.observed_at.date()
            or event.record_date is not None and credit.credited_on < event.record_date
        ):
            raise ValueError("credit does not match an observed event, currency or date")

        if _SelectedOwner(
            credit.instrument, owners, claims,
            "credit identity is not normalized to its event primary",
        ) is None:
            raise ValueError("credit identity is not normalized to its event primary")

        if credit.posting_id in seen:
            if credit != seen[credit.posting_id]:
                raise ValueError("conflicting duplicate posting")

            continue

        seen[credit.posting_id] = credit
        groups[key].append(credit)

    for group in groups.values():
        group.sort(key=lambda item: (item.credited_on, item.posting_id))

    return groups


def QueryBondCalendar(
    portfolio: PortfolioSnapshot,
    obligations: Iterable[BondObligation],
    *,
    record_snapshots: Iterable[PortfolioSnapshot] = (),
    credits: Iterable[BondCredit] = (),
) -> Projection:
    """Return all requested obligations, including those absent from current holdings.

    Supply a complete current portfolio and complete snapshots explicitly captured
    at each applicable record cutoff, using the exact ``datetime.UTC`` timezone,
    one instant per UTC date and one account. Identical event, posting and snapshot
    replays count once. Normalize
    all listings to the same primary namespace and value before calling. Alias or
    ticker matching is never attempted. Negative quantities and conflicting rows
    are unsupported. A missing record snapshot is different from an empty one.

    Amounts are exact major units. Missing evidence leaves the respective row
    and currency total unknown. The credited column sums supplied postings only.
    Invalid or conflicting observations raise TypeError or ValueError. Arithmetic
    beyond ledger precision raises a decimal exception instead of rounding.
    All calculation and rendering inputs are local. No file or broker is accessed.
    """

    portfolio = _CopySnapshot(portfolio)

    if any(isinstance(source, (Mapping, str, bytes)) for source in (obligations, record_snapshots, credits)):
        raise TypeError("expected iterables of normalized observations")

    events: dict[_Key, BondObligation] = {}

    for event in obligations:
        event = _CopyObligation(event)

        if event.instrument.provider != portfolio.account.provider:
            raise ValueError("obligation belongs to another provider")

        key = event.instrument.primary, event.event_id

        if events.setdefault(key, event) != event:
            raise ValueError("conflicting revisions of the same bond event")

    owners = _IdentityOwners(events)
    claims: _Claims = {}
    current = _Units(portfolio, owners, claims)
    records = _Records(portfolio, owners, claims, current, record_snapshots)
    posted = _Credits(portfolio, events, owners, claims, credits)
    exact = Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])
    rows = []
    totals: dict[str, _Amounts] = {}

    for key in sorted(events, key=lambda k: (events[k].payment_date, k[0].namespace, k[0].value, k[1])):
        event = events[key]
        listing, event_id = key
        per_bond = event.amount.amount if event.amount is not None else None
        volume = current.get(listing, Decimal(0))
        record_observed_at = None
        record_volume = None
        record_date = event.record_date

        if event.date_disputed:
            status = "date_disputed"

        elif record_date is None:
            status = "missing_record_date"

        elif record_date > portfolio.observed_at.date():
            status = "future_record_date"

        elif record_date not in records:
            status = "missing_record_snapshot"

        else:
            record_observed_at, holdings = records[record_date]
            record_volume = holdings.get(listing, Decimal(0))
            status = "known" if per_bond is not None else "unknown_amount"

        receipts = posted.get(key, [])
        received = Decimal(0)

        for credit in receipts:
            received = exact.add(received, credit.amount.amount)

        amounts: _Amounts = {
            "Payments": exact.multiply(per_bond, volume) if per_bond is not None else None,
            "gross_entitlement": exact.multiply(per_bond, record_volume)
            if per_bond is not None and record_volume is not None else None,
            "credited": received if receipts else None,
        }
        bucket = totals.setdefault(event.currency, {})

        for column, amount in amounts.items():
            previous = bucket.get(column, Decimal(0))
            bucket[column] = exact.add(previous, amount) if previous is not None and amount is not None else None

        rows.append({
            "instrument_namespace": listing.namespace, "instrument_id": listing.value,
            "event_id": event_id, "kind": event.kind, "issuer_status": event.issuer_status,
            "payment_date": event.payment_date.isoformat(), "date_disputed": event.date_disputed,
            "record_date": record_date.isoformat() if record_date is not None else None,
            "record_observed_at": record_observed_at,
            "currency": event.currency, "amount_per_bond": per_bond,
            "Volume": volume, "record_volume": record_volume, **amounts,
            "rounded": CurrencyRule(event.currency).Results(amounts),
            "entitlement_status": status, "credit_status": "posted" if receipts else "unknown",
            "posting_ids": tuple(credit.posting_id for credit in receipts),
            "credits": tuple({
                "posting_id": credit.posting_id, "credited_on": credit.credited_on.isoformat(),
                "amount": credit.amount.amount,
            } for credit in receipts),
        })

    return Projection("bond_calendar", {
        "provider": portfolio.account.provider, "environment": portfolio.account.environment,
        "observed_at": portfolio.observed_at, "rows": rows, "totals": totals,
        "rounded_totals": {code: CurrencyRule(code).Results(values) for code, values in totals.items()},
    })
