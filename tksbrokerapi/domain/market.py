"""Enrich normalized connector observations without losing holdings or provenance."""

from collections import Counter, defaultdict
from collections.abc import Hashable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import (
    Context,
    Decimal,
    DecimalException,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import StrEnum
from typing import Final, Protocol

MARKET_MODEL_VERSION: Final = 1


class Scope(Protocol):
    """The provider portion of an immutable account or instrument reference."""

    @property
    def provider(self) -> str:
        """Return the originating connector's provider identifier."""

        ...


class Account(Scope, Protocol):
    """The account and environment bound to one provider session."""

    @property
    def account_id(self) -> str:
        """Return the native account ID."""

        ...

    @property
    def environment(self) -> str:
        """Return the selected live or sandbox environment."""

        ...


class Instrument(Scope, Protocol):
    """An instrument with a stable primary identifier independent of aliases."""

    @property
    def primary(self) -> Hashable:
        """Return the namespaced ID chosen by the adapter."""

        ...


class Holding(Protocol):
    """The subset of a normalized portfolio row required for enrichment."""

    @property
    def instrument(self) -> Instrument:
        """Identify the instrument even if its catalogue entry is missing."""

        ...

    @property
    def quantity(self) -> Decimal:
        """Return signed instrument units, separate from lot counts."""

        ...


@dataclass(frozen=True, slots=True)
class Observation[Row]:
    """One complete normalized read in an account scope with its own provenance."""

    account: Account
    source: str
    observed_at: datetime
    rows: tuple[Row, ...]
    revision: str | None = None
    extensions: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        """Require immutable rows and a UTC observation time independently of revision."""

        scope = self.account.provider, self.account.environment, self.account.account_id

        if not all(isinstance(value, str) and value.strip() for value in scope):
            raise ValueError("provider, environment and account ID must be present")

        if not self.source.strip() or self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("an observation requires a source and UTC time")

        if self.revision is not None and (not isinstance(self.revision, str) or not self.revision.strip()):
            raise ValueError("a supplied revision must identify a coherent account state")

        if not isinstance(self.extensions, tuple) or not all(
            isinstance(item, tuple) and len(item) == 2 and all(isinstance(part, str) for part in item)
            for item in self.extensions
        ):
            raise TypeError("provider extensions must be immutable text pairs")

        if not isinstance(self.rows, tuple):
            raise TypeError("observation rows must be an immutable tuple")


@dataclass(frozen=True, slots=True)
class Listing[Price]:
    """Optional venue and market data with a unit-bearing mark and trading session."""

    instrument: Instrument
    venue: str
    session: str | None
    mark: Price | None


@dataclass(frozen=True, slots=True)
class Custody:
    """A normalized total and its reserved portion, both in instrument units."""

    instrument: Instrument
    quantity: Decimal
    reserved: Decimal | None


@dataclass(frozen=True, slots=True)
class OpenOrder:
    """An active order and its confirmed reservation of this holding in units."""

    instrument: Instrument
    order_id: str
    reserved: Decimal | None


@dataclass(frozen=True, slots=True)
class Execution[Cash]:
    """One normalized fill with signed units and currency-bearing cash consideration."""

    instrument: Instrument
    order_id: str
    execution_id: str
    quantity: Decimal
    consideration: Cash


class Conflict(StrEnum):
    """Reasons a read cannot establish unreserved inventory."""

    UNAVAILABLE = "missing_observation"
    UNVERIFIED = "unverified_revision"
    MIXED = "different_revisions"
    HOLDINGS = "inconsistent_holdings"
    RESERVATIONS = "inconsistent_reservations"


@dataclass(frozen=True, slots=True)
class EnrichedHolding[Position: Holding, Price]:
    """Preserve the complete original row and represent unavailable values explicitly."""

    position: Position
    listing: Listing[Price] | None
    unreserved_units: Decimal | None


type _Key = tuple[str, Hashable]


def _KeyOf(instrument: Instrument) -> _Key:
    """Join by provider and canonical ID, independent of symbol or extra aliases."""

    return instrument.provider, instrument.primary


def _ValidUnits(value: Decimal | None) -> bool:
    """Accept an exact nonnegative balance, including a confirmed zero."""

    return isinstance(value, Decimal) and value.is_finite() and value >= 0


@dataclass(frozen=True, slots=True)
class MarketReads[Position: Holding, Price, Cash]:
    """Normalized source observations for a single account and connector session."""

    portfolio: Observation[Position]
    custody: Observation[Custody] | None
    orders: Observation[OpenOrder] | None
    listings: Observation[Listing[Price]] | None = None
    executions: Observation[Execution[Cash]] | None = None
    capabilities: tuple[str, ...] = ()

    def _CheckScope(self) -> None:
        """Reject foreign accounts and instruments before attaching any metadata."""

        account = self.portfolio.account

        for read in (self.portfolio, self.custody, self.orders, self.listings, self.executions):
            if read is None:
                continue

            if (
                read.account.provider != account.provider
                or read.account.account_id != account.account_id
                or read.account.environment != account.environment
                or any(row.instrument.provider != account.provider for row in read.rows)
            ):
                raise ValueError("market observations cross account or provider boundaries")

    def _Reconcile(self) -> tuple[Conflict | None, dict[_Key, Decimal]]:
        """Require one logical state and agreement between independent balance reads."""

        if self.custody is None or self.orders is None:
            return Conflict.UNAVAILABLE, {}

        revisions = {self.portfolio.revision, self.custody.revision, self.orders.revision}

        if None in revisions:
            return Conflict.UNVERIFIED, {}

        if len(revisions) != 1:
            return Conflict.MIXED, {}

        balances = {_KeyOf(row.instrument): row for row in self.custody.rows}
        identities = Counter(_KeyOf(row.instrument) for row in self.portfolio.rows)

        if (
            len(balances) != len(self.custody.rows)
            or identities.keys() != balances.keys()
            or any(count != 1 for count in identities.values())
        ):
            return Conflict.HOLDINGS, {}

        # Fail closed on inexact arithmetic even under a low-precision caller context.
        context = Context(prec=64, traps=[Inexact, InvalidOperation, Overflow])
        reservations: defaultdict[_Key, Decimal] = defaultdict(Decimal)
        order_ids: set[str] = set()
        available: dict[_Key, Decimal] = {}

        try:
            for order in self.orders.rows:
                key = _KeyOf(order.instrument)

                if key not in balances or not order.order_id.strip() or order.order_id in order_ids:
                    return Conflict.RESERVATIONS, {}

                if order.reserved is None or not _ValidUnits(order.reserved):
                    return Conflict.RESERVATIONS, {}

                order_ids.add(order.order_id)
                reservations[key] = context.add(reservations[key], order.reserved)

            for position in self.portfolio.rows:
                key = _KeyOf(position.instrument)
                balance = balances[key]

                if (
                    not _ValidUnits(position.quantity)
                    or not _ValidUnits(balance.quantity)
                    or balance.quantity != position.quantity
                ):
                    return Conflict.HOLDINGS, {}

                reserved = balance.reserved

                if (
                    reserved is None
                    or not _ValidUnits(reserved)
                    or reserved > balance.quantity
                    or reserved != reservations[key]
                ):
                    return Conflict.RESERVATIONS, {}

                # Custody and order reads are evidence for the same inventory.
                available[key] = context.subtract(balance.quantity, reserved)

        except DecimalException:
            return Conflict.RESERVATIONS, {}

        return None, available

    def Enrich(self) -> "MarketSnapshot[Position, Price, Cash]":
        """Attach unambiguous listings and reconcile units without changing source rows."""

        self._CheckScope()
        conflict, available = self._Reconcile()
        metadata: dict[_Key, Listing[Price] | None] = {}

        if self.listings is not None:
            for listing in self.listings.rows:
                key = _KeyOf(listing.instrument)
                metadata[key] = None if key in metadata else listing

        holdings = []

        for position in self.portfolio.rows:
            key = _KeyOf(position.instrument)
            holdings.append(EnrichedHolding(position, metadata.get(key), available.get(key)))

        return MarketSnapshot(self, tuple(holdings), conflict)


@dataclass(frozen=True, slots=True)
class MarketSnapshot[Position: Holding, Price, Cash]:
    """An enriched view and the original evidence for each derived value."""

    reads: MarketReads[Position, Price, Cash]
    holdings: tuple[EnrichedHolding[Position, Price], ...]
    conflict: Conflict | None
