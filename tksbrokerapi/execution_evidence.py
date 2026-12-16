"""Bind normalized fills and dated instrument terms to immutable ledger evidence.

This module is deliberately offline.  A connector supplies already collected
fills, operation/revision identifiers, execution times and historical terms.
The bridge preserves those facts; it neither queries a broker nor substitutes
today's lot size for a missing historical period.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
)
from tksbrokerapi.domain.market import Execution
from tksbrokerapi.domain.money import Money
from tksbrokerapi.ledger import (
    LotPeriod,
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)


def _Identity(value: object, name: str) -> str:
    """Require an exact provider-owned identity without silent normalization."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise UnresolvedHistory(f"missing or padded {name} identity")

    return value


def _UTC(value: datetime) -> datetime:
    """Require an absolute instant and use UTC for deterministic comparisons."""

    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise UnresolvedHistory("evidence timestamps must include an offset")

    return value.astimezone(UTC)


def _InstrumentEvidence(instrument: object, provider: str) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    """Preserve one complete namespaced identity in a deterministic form."""

    if not isinstance(instrument, InstrumentRef) or instrument.provider != provider:
        raise UnresolvedHistory("execution instrument belongs to another provider")

    primary = instrument.primary
    namespace = _Identity(primary.namespace, "instrument namespace")
    value = _Identity(primary.value, "instrument")
    aliases: list[tuple[str, str]] = []
    namespaces = {namespace}

    for alias in instrument.aliases:
        alias_namespace = _Identity(alias.namespace, "instrument alias namespace")
        alias_value = _Identity(alias.value, "instrument alias")

        if alias_namespace in namespaces:
            raise UnresolvedHistory("instrument identifier namespaces must be unique")

        namespaces.add(alias_namespace)
        aliases.append((alias_namespace, alias_value))

    return namespace, f"{namespace}:{value}", tuple(sorted(aliases))


def _HistoricalInstrumentEvidence(
    instrument_id: object,
    namespace: object,
    aliases: object,
) -> tuple[str, str | None, tuple[tuple[str, str], ...]]:
    """Retain full native lot identity while accepting legacy raw terms explicitly."""

    value = _Identity(instrument_id, "lot instrument")

    if namespace is None:
        if aliases != ():
            raise UnresolvedHistory("lot aliases require a primary namespace")

        return value, None, ()

    namespace = _Identity(namespace, "lot instrument namespace")

    if not isinstance(aliases, tuple):
        raise UnresolvedHistory("lot instrument aliases must be immutable")

    normalized: list[tuple[str, str]] = []
    namespaces = {namespace}

    for alias in aliases:
        if not isinstance(alias, tuple) or len(alias) != 2:
            raise UnresolvedHistory("invalid lot instrument alias")

        alias_namespace = _Identity(alias[0], "lot instrument alias namespace")
        alias_value = _Identity(alias[1], "lot instrument alias")

        if alias_namespace in namespaces:
            raise UnresolvedHistory("lot instrument identifier namespaces must be unique")

        namespaces.add(alias_namespace)
        normalized.append((alias_namespace, alias_value))

    return value, namespace, tuple(sorted(normalized))


@dataclass(frozen=True, slots=True)
class ScopedPosting:
    """One posting retained in its provider, account and environment scope."""

    account: AccountRef
    posting: Posting

    def __post_init__(self) -> None:
        """Reject a posting attached to a different native account."""

        if not isinstance(self.account, AccountRef) or not isinstance(self.posting, Posting):
            raise TypeError("scoped evidence requires an account reference and posting")

        if self.posting.account_id != self.account.account_id:
            raise UnresolvedHistory("posting does not belong to its account scope")


def PostingFromExecution(
    account: AccountRef,
    fill: Execution[Money],
    *,
    operation_id: str,
    occurred_at: datetime,
    instrument_kind: InstrumentKind,
    accrued_interest: Money | None = None,
    accrued_in_payment: bool | None = None,
) -> ScopedPosting:
    """Convert one normalized fill without changing units, cash or native IDs.

    ``operation_id`` identifies the observation/revision and remains distinct
    from the native order and trade identities carried by ``fill``.  Bond
    callers must explicitly supply accrued interest, including a confirmed
    zero, and state whether the booked payment already includes it.
    """

    if not isinstance(account, AccountRef) or not isinstance(fill, Execution):
        raise TypeError("fill evidence requires an account reference and execution")

    provider = _Identity(account.provider, "provider")
    account_id = _Identity(account.account_id, "account")
    order_id = _Identity(fill.order_id, "order")
    execution_id = _Identity(fill.execution_id, "execution")
    source_id = _Identity(operation_id, "operation")

    if not isinstance(account.environment, Environment):
        raise TypeError("account environment must be an Environment")

    instrument_namespace, instrument_id, instrument_aliases = _InstrumentEvidence(fill.instrument, provider)

    if not isinstance(fill.consideration, Money):
        raise TypeError("execution consideration must be Money")

    if not isinstance(instrument_kind, InstrumentKind):
        raise TypeError("instrument kind must be an InstrumentKind")

    quantity = fill.quantity

    if (
        not isinstance(quantity, Decimal)
        or not quantity.is_finite()
        or quantity.is_zero()
        or quantity != quantity.to_integral_value()
    ):
        raise ValueError("execution quantity must be a nonzero integral number of units")

    kind = PostingKind.BUY if quantity > 0 else PostingKind.SELL
    payment = fill.consideration.amount

    if (kind is PostingKind.BUY and payment >= 0) or (kind is PostingKind.SELL and payment <= 0):
        raise ValueError("execution cash must have the opposite sign to instrument units")

    if instrument_kind is InstrumentKind.BOND:
        if not isinstance(accrued_interest, Money) or type(accrued_in_payment) is not bool:
            raise UnresolvedHistory("bond evidence requires explicit accrued interest treatment")

        if accrued_interest.currency != fill.consideration.currency or accrued_interest.amount < 0:
            raise ValueError("bond accrued interest must be nonnegative and use the payment currency")

        accrued = accrued_interest.amount

    else:
        if accrued_interest is not None or accrued_in_payment is not None:
            raise ValueError("accrued interest is only applicable to bonds")

        accrued = Decimal(0)

    posting = Posting(
        account_id=account_id,
        order_key=order_id,
        event_key=execution_id,
        operation_id=source_id,
        instrument_id=instrument_id,
        occurred_at=_UTC(occurred_at),
        kind=kind,
        currency=fill.consideration.currency,
        payment=payment,
        units=int(quantity.copy_abs()),
        accrued_interest=accrued,
        accrued_in_payment=accrued_in_payment,
        instrument_namespace=instrument_namespace,
        instrument_aliases=instrument_aliases,
    )

    # Apply the ledger's complete sign and component invariants before exposing
    # an individual posting.  Batch identity conflicts are checked below.
    ReconcileLedger(account_id, (posting,))
    return ScopedPosting(account, posting)


def PostingsForAccount(account: AccountRef, evidence: Iterable[ScopedPosting]) -> tuple[Posting, ...]:
    """Unwrap one exact scope and reject reused or contradictory fill identities."""

    if not isinstance(account, AccountRef):
        raise TypeError("posting evidence requires an account reference")

    if not isinstance(evidence, Iterable) or isinstance(evidence, (Mapping, str, bytes, bytearray, memoryview)):
        raise UnresolvedHistory("expected a stream of scoped posting evidence")

    expected = (
        _Identity(account.provider, "provider"),
        account.environment,
        _Identity(account.account_id, "account"),
    )
    postings: list[Posting] = []
    instruments: dict[str, tuple[str | None, str, tuple[tuple[str, str], ...]]] = {}
    sources: dict[str, tuple[str, PostingKind]] = {}

    for row in evidence:
        if not isinstance(row, ScopedPosting):
            raise UnresolvedHistory("expected scoped posting evidence")

        actual = row.account.provider, row.account.environment, row.account.account_id

        if actual != expected:
            raise UnresolvedHistory("posting evidence crosses provider, environment or account scope")

        posting = row.posting
        if posting.kind is not PostingKind.FEE:
            instrument = posting.instrument_namespace, posting.instrument_id, posting.instrument_aliases

            if instruments.setdefault(posting.order_key, instrument) != instrument:
                raise UnresolvedHistory("the same order refers to distinct native instrument identities")

        source_scope = posting.order_key, posting.kind

        if sources.setdefault(posting.operation_id, source_scope) != source_scope:
            raise UnresolvedHistory("operation identity crosses native order or side scope")

        postings.append(posting)

    result = tuple(postings)
    ReconcileLedger(account.account_id, result)
    return result


@dataclass(frozen=True, slots=True)
class HistoricalLotTerm:
    """One sourced lot size effective over a half-open interval."""

    provider: str
    environment: Environment
    instrument_id: str
    start: datetime
    end: datetime
    lot_size: int
    source_id: str
    instrument_namespace: str | None = None
    instrument_aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class LotHistory:
    """Effective ledger periods plus every retained source observation."""

    provider: str
    environment: Environment
    sources: tuple[HistoricalLotTerm, ...]
    periods: tuple[LotPeriod, ...]


def BuildLotHistory(
    provider: str,
    environment: Environment,
    evidence: Iterable[HistoricalLotTerm],
) -> LotHistory:
    """Build non-overlapping historical lot periods without filling gaps.

    Exact duplicate terms from independent sources collapse to one effective
    period while retaining both source rows.  Any partial overlap is
    ambiguous, even when both observations happen to carry the same lot size.
    """

    provider = _Identity(provider, "provider")

    if not isinstance(environment, Environment):
        raise TypeError("lot history environment must be an Environment")

    if not isinstance(evidence, Iterable) or isinstance(evidence, (Mapping, str, bytes, bytearray, memoryview)):
        raise UnresolvedHistory("expected a stream of historical lot evidence")

    sources: list[HistoricalLotTerm] = []

    for row in evidence:
        if not isinstance(row, HistoricalLotTerm):
            raise UnresolvedHistory("expected historical lot evidence")

        if row.provider != provider or row.environment is not environment:
            raise UnresolvedHistory("historical lot evidence crosses provider or environment scope")

        instrument_id, instrument_namespace, instrument_aliases = _HistoricalInstrumentEvidence(
            row.instrument_id,
            row.instrument_namespace,
            row.instrument_aliases,
        )
        _Identity(row.source_id, "lot source")
        start, end = _UTC(row.start), _UTC(row.end)

        if type(row.lot_size) is not int or row.lot_size <= 0 or start >= end:
            raise ValueError("a historical lot term needs positive size and increasing boundaries")

        sources.append(
            HistoricalLotTerm(
                provider,
                environment,
                instrument_id,
                start,
                end,
                row.lot_size,
                row.source_id,
                instrument_namespace,
                instrument_aliases,
            ),
        )

    sources.sort(
        key=lambda row: (
            row.instrument_namespace or "",
            row.instrument_id,
            row.instrument_aliases,
            row.start,
            row.end,
            row.lot_size,
            row.source_id,
        ),
    )
    unique: dict[
        tuple[str, str | None, tuple[tuple[str, str], ...], datetime, datetime, int],
        LotPeriod,
    ] = {}

    for row in sources:
        canonical_id = (
            row.instrument_id
            if row.instrument_namespace is None
            else f"{row.instrument_namespace}:{row.instrument_id}"
        )
        key = (
            canonical_id,
            row.instrument_namespace,
            row.instrument_aliases,
            row.start,
            row.end,
            row.lot_size,
        )
        unique.setdefault(
            key,
            LotPeriod(
                canonical_id,
                row.start,
                row.end,
                row.lot_size,
                row.instrument_namespace,
                row.instrument_aliases,
            ),
        )

    periods = tuple(
        sorted(
            unique.values(),
            key=lambda row: (
                row.instrument_namespace or "",
                row.instrument_id,
                row.instrument_aliases,
                row.start,
                row.end,
                row.lot_size,
            ),
        ),
    )

    identities: dict[tuple[str, str | None], list[LotPeriod]] = {}

    for period in periods:
        identities.setdefault((period.instrument_id, period.instrument_namespace), []).append(period)

    for identity_periods in identities.values():
        ordered = sorted(identity_periods, key=lambda row: (row.start, row.end, row.instrument_aliases))

        for previous, current in pairwise(ordered):
            if current.start < previous.end:
                raise UnresolvedHistory("overlapping historical lot terms")

    return LotHistory(provider, environment, tuple(sources), periods)
