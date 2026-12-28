"""Versioned field-level provenance for deterministic bond enrichment.

The contract stores observations and resolution decisions separately.  It owns
no transport, parser, pricing policy, recommendation, account data or display
rounding.  Exact values therefore remain suitable for later calculations while
every alternative observation stays available for audit.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
import json
import re
from types import MappingProxyType
from typing import Any, Final, cast

from tksbrokerapi.domain.money import Money, Quotation


BOND_EVIDENCE_SCHEMA_VERSION: Final = 1
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}\Z")


def _Text(value: object, label: str) -> str:
    """Require stable non-blank text without normalizing provider evidence."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} must be present")

    return value


def _Utc(value: object, label: str) -> datetime:
    """Require an aware UTC instant without silently converting an offset."""

    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be an explicit UTC instant")

    return value


class EntityKind(StrEnum):
    """Stable bond entities kept independent of provider listings."""

    INSTRUMENT = "instrument"
    ISSUE = "issue"
    TRANCHE = "tranche"
    ISSUER = "issuer"
    GUARANTOR = "guarantor"
    LISTING = "listing"


class EvidenceKind(StrEnum):
    """Whether a value was read directly or calculated from named inputs."""

    DIRECT = "direct"
    DERIVED = "derived"


class EvidenceState(StrEnum):
    """Availability and applicability of one field observation."""

    OBSERVED = "observed"
    CONDITIONAL = "conditional"
    PENDING = "pending"
    CONTRADICTORY = "contradictory"
    UNSUPPORTED = "unsupported"


class SourceKind(StrEnum):
    """Origin category without implying a trust or precedence ranking."""

    BROKER = "broker"
    EXCHANGE = "exchange"
    OFFICIAL_DISCLOSURE = "official_disclosure"
    GENERATED_CONTROL = "generated_control"


class FieldValueKind(StrEnum):
    """The exact scalar type admitted by one versioned field definition."""

    TEXT = "text"
    BOOLEAN = "boolean"
    INTEGER = "integer"
    DECIMAL = "decimal"
    DATE = "date"
    INSTANT = "instant"
    MONEY = "money"
    QUOTATION = "quotation"


@dataclass(frozen=True, slots=True)
class EntityRef:
    """One stable identity in an explicit namespace."""

    kind: EntityKind
    namespace: str
    value: str

    def __post_init__(self) -> None:
        """Reject unscoped identities before they enter an evidence log."""

        if not isinstance(self.kind, EntityKind):
            raise TypeError("entity kind must be declared")

        _Text(self.namespace, "identity namespace")
        _Text(self.value, "identity value")


@dataclass(frozen=True, slots=True)
class ProviderIdentifier:
    """A provider-scoped identifier that is never a stable security identity."""

    namespace: str
    value: str

    def __post_init__(self) -> None:
        """Require both provider namespace and provider-native value."""

        _Text(self.namespace, "provider identifier namespace")
        _Text(self.value, "provider identifier value")


@dataclass(frozen=True, slots=True)
class ListingRef:
    """A provider listing attached to, but distinct from, a stable instrument."""

    identity: EntityRef
    instrument: EntityRef
    provider: str
    venue: str
    board: str
    provider_uid: ProviderIdentifier | None = None

    def __post_init__(self) -> None:
        """Keep board, venue and provider UID out of the security identity."""

        if self.identity.kind is not EntityKind.LISTING:
            raise ValueError("listing identity must use the listing entity kind")

        if self.instrument.kind is not EntityKind.INSTRUMENT:
            raise ValueError("a listing must reference one stable instrument")

        for value, label in ((self.provider, "provider"), (self.venue, "venue"), (self.board, "board")):
            _Text(value, label)

        if self.provider_uid is not None and not isinstance(self.provider_uid, ProviderIdentifier):
            raise TypeError("provider UID must be a namespaced native identifier")


@dataclass(frozen=True, slots=True)
class BondIdentities:
    """Immutable issue parties and listings for one stable bond instrument."""

    instrument: EntityRef
    issue: EntityRef
    issuer: EntityRef
    tranche: EntityRef | None = None
    guarantors: tuple[EntityRef, ...] = ()
    listings: tuple[ListingRef, ...] = ()

    def __post_init__(self) -> None:
        """Require the declared entity roles and unique listing identities."""

        expected = (
            (self.instrument, EntityKind.INSTRUMENT, "instrument"),
            (self.issue, EntityKind.ISSUE, "issue"),
            (self.issuer, EntityKind.ISSUER, "issuer"),
        )

        for entity, kind, label in expected:
            if not isinstance(entity, EntityRef) or entity.kind is not kind:
                raise ValueError(f"{label} identity has the wrong entity kind")

        if self.tranche is not None and (
            not isinstance(self.tranche, EntityRef) or self.tranche.kind is not EntityKind.TRANCHE
        ):
            raise ValueError("tranche identity has the wrong entity kind")

        if not isinstance(self.guarantors, tuple) or any(
            not isinstance(item, EntityRef) or item.kind is not EntityKind.GUARANTOR for item in self.guarantors
        ):
            raise TypeError("guarantors must be immutable guarantor identities")

        if not isinstance(self.listings, tuple) or any(
            not isinstance(item, ListingRef) or item.instrument != self.instrument for item in self.listings
        ):
            raise ValueError("every listing must belong to this instrument")

        entities = (self.instrument, self.issue, self.issuer, *self.guarantors)

        if self.tranche is not None:
            entities += (self.tranche,)

        listing_ids = tuple(item.identity for item in self.listings)

        if len(set(entities)) != len(entities) or len(set(listing_ids)) != len(listing_ids):
            raise ValueError("bond identities and listing identities must be unique")

    @property
    def entities(self) -> tuple[EntityRef, ...]:
        """Return every entity that a field observation may address."""

        values = (self.instrument, self.issue, self.issuer, *self.guarantors)

        if self.tranche is not None:
            values += (self.tranche,)

        return values + tuple(item.identity for item in self.listings)


@dataclass(frozen=True, slots=True)
class FieldPath:
    """A stable dotted path in the versioned enrichment schema."""

    value: str

    def __post_init__(self) -> None:
        """Reject ambiguous paths and whitespace normalization."""

        value = _Text(self.value, "field path")

        if any(not part or part != part.strip() for part in value.split(".")):
            raise ValueError("field path segments must be nonempty")


@dataclass(frozen=True, slots=True)
class FieldDefinition:
    """One row of the versioned bond field dictionary."""

    path: FieldPath
    value_kind: FieldValueKind
    unit: str | None
    basis: str
    nullable: bool
    admissible_sources: tuple[SourceKind, ...]
    consumers: tuple[str, ...]

    def __post_init__(self) -> None:
        """Require a complete immutable source and consumer contract."""

        if not isinstance(self.path, FieldPath) or not isinstance(self.value_kind, FieldValueKind):
            raise TypeError("field definition requires a path and exact value kind")

        if self.unit is not None:
            _Text(self.unit, "field unit")

        _Text(self.basis, "field basis")

        if not isinstance(self.nullable, bool):
            raise TypeError("field nullability must be explicit")

        if not isinstance(self.admissible_sources, tuple) or not self.admissible_sources or any(
            not isinstance(item, SourceKind) for item in self.admissible_sources
        ):
            raise TypeError("field definition requires admissible source kinds")

        if len(set(self.admissible_sources)) != len(self.admissible_sources):
            raise ValueError("admissible source kinds must be unique")

        if not isinstance(self.consumers, tuple) or not self.consumers:
            raise TypeError("field definition requires immutable consumers")

        for consumer in self.consumers:
            _Text(consumer, "field consumer")

        if len(set(self.consumers)) != len(self.consumers):
            raise ValueError("field consumers must be unique")


_REFERENCE_SOURCES = (
    SourceKind.BROKER,
    SourceKind.EXCHANGE,
    SourceKind.OFFICIAL_DISCLOSURE,
)
_CALCULATED_SOURCES = (*_REFERENCE_SOURCES, SourceKind.GENERATED_CONTROL)


def _Field(
    path: str,
    value_kind: FieldValueKind,
    unit: str | None,
    basis: str,
    consumers: tuple[str, ...],
    *,
    nullable: bool = True,
    sources: tuple[SourceKind, ...] = _REFERENCE_SOURCES,
) -> FieldDefinition:
    """Build one reviewed field-dictionary row without hidden defaults."""

    return FieldDefinition(FieldPath(path), value_kind, unit, basis, nullable, sources, consumers)


_IDENTITY_FIELDS = (
    ("identity.instrument_name", FieldValueKind.TEXT, None),
    ("identity.isin", FieldValueKind.TEXT, None),
    ("identity.provider_id", FieldValueKind.TEXT, None),
    ("identity.registration_number", FieldValueKind.TEXT, None),
    ("identity.series", FieldValueKind.TEXT, None),
    ("identity.tranche", FieldValueKind.TEXT, None),
    ("identity.legal_borrower", FieldValueKind.TEXT, None),
    ("identity.issuer", FieldValueKind.TEXT, None),
    ("identity.guarantor", FieldValueKind.TEXT, None),
    ("market.venue", FieldValueKind.TEXT, None),
    ("market.trading_status", FieldValueKind.TEXT, None),
    ("market.currency", FieldValueKind.TEXT, None),
    ("market.lot_size", FieldValueKind.INTEGER, "bond/lot"),
    ("terms.denomination", FieldValueKind.MONEY, "currency/bond"),
)
_PRICING_FIELDS = (
    ("terms.initial_nominal", FieldValueKind.MONEY, "currency/bond"),
    ("terms.nominal", FieldValueKind.MONEY, "currency/bond"),
    ("terms.outstanding_principal", FieldValueKind.MONEY, "currency/bond"),
    ("valuation.clean_price", FieldValueKind.QUOTATION, "points"),
    ("valuation.cash_per_bond", FieldValueKind.MONEY, "currency/bond"),
    ("valuation.executable_quote", FieldValueKind.QUOTATION, "points"),
    ("valuation.quote_side", FieldValueKind.TEXT, None),
    ("valuation.quote_size", FieldValueKind.INTEGER, "bond"),
    ("valuation.quote_basis", FieldValueKind.TEXT, None),
    ("valuation.quote_time", FieldValueKind.INSTANT, "UTC"),
    ("valuation.dirty_value", FieldValueKind.MONEY, "currency/bond"),
    ("valuation.accrued_interest", FieldValueKind.MONEY, "currency/bond"),
    ("valuation.accrued_interest_basis", FieldValueKind.TEXT, None),
    ("valuation.lot_total", FieldValueKind.MONEY, "currency/lot"),
    ("valuation.reporting_currency", FieldValueKind.TEXT, None),
    ("settlement.date", FieldValueKind.DATE, "calendar-date"),
    ("terms.contractual_maturity", FieldValueKind.DATE, "calendar-date"),
    ("payment.scheduled_date", FieldValueKind.DATE, "calendar-date"),
)
_COUPON_FIELDS = (
    ("coupon.schedule_date", FieldValueKind.DATE, "calendar-date"),
    ("coupon.amount", FieldValueKind.MONEY, "currency/bond"),
    ("coupon.kind", FieldValueKind.TEXT, None),
    ("coupon.frequency", FieldValueKind.INTEGER, "payments/year"),
    ("coupon.benchmark", FieldValueKind.TEXT, None),
    ("coupon.spread_bps", FieldValueKind.DECIMAL, "basis-point"),
    ("coupon.reset_formula", FieldValueKind.TEXT, None),
    ("coupon.daily_formula", FieldValueKind.TEXT, None),
    ("coupon.observation_lag", FieldValueKind.INTEGER, "calendar-day"),
    ("coupon.calendar", FieldValueKind.TEXT, None),
    ("coupon.fallback", FieldValueKind.TEXT, None),
    ("coupon.day_count", FieldValueKind.TEXT, None),
    ("coupon.rounding_rule", FieldValueKind.TEXT, None),
    ("coupon.record_date", FieldValueKind.DATE, "calendar-date"),
    ("coupon.holiday_transfer", FieldValueKind.TEXT, None),
    ("coupon.actual_payment_date", FieldValueKind.DATE, "calendar-date"),
    ("coupon.actual_performance", FieldValueKind.TEXT, None),
)
_RIGHTS_FIELDS = (
    ("principal.amortization_date", FieldValueKind.DATE, "calendar-date"),
    ("principal.amortization_amount", FieldValueKind.MONEY, "currency/bond"),
    ("rights.security", FieldValueKind.TEXT, None),
    ("rights.collateral", FieldValueKind.TEXT, None),
    ("rights.seniority", FieldValueKind.TEXT, None),
    ("rights.guarantee", FieldValueKind.TEXT, None),
    ("guarantor.coverage", FieldValueKind.TEXT, None),
    ("rights.issuer_call", FieldValueKind.TEXT, None),
    ("rights.investor_put", FieldValueKind.TEXT, None),
    ("rights.repurchase_condition", FieldValueKind.TEXT, None),
    ("rights.notice_period", FieldValueKind.INTEGER, "calendar-day"),
    ("rights.window_start", FieldValueKind.DATE, "calendar-date"),
    ("rights.window_end", FieldValueKind.DATE, "calendar-date"),
    ("rights.exercise_price", FieldValueKind.MONEY, "currency/bond"),
    ("rights.holder_rights", FieldValueKind.TEXT, None),
    ("rights.covenants", FieldValueKind.TEXT, None),
    ("rights.remedies", FieldValueKind.TEXT, None),
)
_RISK_FIELDS = (
    ("risk.broker_level", FieldValueKind.TEXT, None),
    ("issue.rating", FieldValueKind.TEXT, None),
    ("issue.rating_agency", FieldValueKind.TEXT, None),
    ("issue.rating_scale", FieldValueKind.TEXT, None),
    ("issue.rating_date", FieldValueKind.DATE, "calendar-date"),
    ("issue.rating_outlook", FieldValueKind.TEXT, None),
    ("issuer.rating", FieldValueKind.TEXT, None),
    ("issuer.rating_agency", FieldValueKind.TEXT, None),
    ("issuer.rating_scale", FieldValueKind.TEXT, None),
    ("issuer.rating_date", FieldValueKind.DATE, "calendar-date"),
    ("issuer.rating_outlook", FieldValueKind.TEXT, None),
    ("issuer.financial_risk", FieldValueKind.TEXT, None),
    ("issuer.debt_structure", FieldValueKind.TEXT, None),
    ("issuer.reporting_period", FieldValueKind.TEXT, None),
    ("terms.tax_free", FieldValueKind.BOOLEAN, None),
)


BOND_FIELD_DICTIONARY: Final = tuple(
    _Field(path, kind, unit, "as published for the addressed entity", ("enrichment", "report", "export"))
    for path, kind, unit in _IDENTITY_FIELDS
) + tuple(
    _Field(path, kind, unit, "at the observation cutoff", ("pricing", "reconciliation", "report", "export"),
           sources=_CALCULATED_SOURCES)
    for path, kind, unit in _PRICING_FIELDS
) + tuple(
    _Field(path, kind, unit, "for the addressed coupon period", ("cash_flow", "entitlement", "report", "export"),
           sources=_CALCULATED_SOURCES)
    for path, kind, unit in _COUPON_FIELDS
) + tuple(
    _Field(path, kind, unit, "under the effective contractual terms", ("entitlement", "report", "export"))
    for path, kind, unit in _RIGHTS_FIELDS
) + tuple(
    _Field(path, kind, unit, "for the stated subject, scale and reporting period", ("risk", "report", "export"))
    for path, kind, unit in _RISK_FIELDS
)

if len({item.path for item in BOND_FIELD_DICTIONARY}) != len(BOND_FIELD_DICTIONARY):
    raise RuntimeError("bond field dictionary contains duplicate paths")

BOND_FIELD_DEFINITIONS: Final[Mapping[FieldPath, FieldDefinition]] = MappingProxyType({
    item.path: item for item in BOND_FIELD_DICTIONARY
})


type TemporalValue = date | datetime


@dataclass(frozen=True, slots=True)
class EffectiveRange:
    """An inclusive range whose date precision is preserved exactly."""

    start: TemporalValue
    end: TemporalValue | None = None

    def __post_init__(self) -> None:
        """Require one temporal precision and an ordered range."""

        start_is_instant = isinstance(self.start, datetime)

        if start_is_instant:
            _Utc(self.start, "effective range start")

        elif isinstance(self.start, date):
            pass

        else:
            raise TypeError("effective range start must be a date or UTC instant")

        if self.end is None:
            return

        if start_is_instant != isinstance(self.end, datetime):
            raise TypeError("effective range endpoints must use the same precision")

        if isinstance(self.end, datetime):
            _Utc(self.end, "effective range end")

        if self.end < self.start:
            raise ValueError("effective range cannot end before it starts")


@dataclass(frozen=True, slots=True)
class SourceReference:
    """Reproducible source metadata for one captured field observation."""

    source_id: str
    kind: SourceKind
    first_known_at: datetime
    retrieved_at: datetime
    content_hash: str
    locator: str
    adapter_version: str
    provider: str | None = None
    method: str | None = None
    official_url: str | None = None
    publication_at: TemporalValue | None = None
    parser_version: str | None = None

    def __post_init__(self) -> None:
        """Validate replay metadata without deciding which source is preferred."""

        _Text(self.source_id, "source ID")

        if not isinstance(self.kind, SourceKind):
            raise TypeError("source kind must be declared")

        first = _Utc(self.first_known_at, "first-known time")
        retrieved = _Utc(self.retrieved_at, "retrieval time")

        if retrieved < first:
            raise ValueError("retrieval cannot precede first-known time")

        if not isinstance(self.content_hash, str) or _SHA256.fullmatch(self.content_hash) is None:
            raise ValueError("content hash must be a lowercase sha256 digest")

        _Text(self.locator, "source locator")
        _Text(self.adapter_version, "adapter version")

        for value, label in (
            (self.provider, "provider"),
            (self.method, "provider method"),
            (self.official_url, "official URL"),
            (self.parser_version, "parser version"),
        ):
            if value is not None:
                _Text(value, label)

        if self.method is not None and self.provider is None:
            raise ValueError("a provider method requires its provider")

        if self.method is None and self.official_url is None and self.kind is not SourceKind.GENERATED_CONTROL:
            raise ValueError("a source requires a provider method or official URL")

        if isinstance(self.publication_at, datetime):
            published = _Utc(self.publication_at, "publication time")

            if published > first:
                raise ValueError("publication cannot follow first-known time")

        elif isinstance(self.publication_at, date):
            if self.publication_at > first.date():
                raise ValueError("publication date cannot follow first-known date")

        elif self.publication_at is not None:
            raise TypeError("publication must be a date or UTC instant")


@dataclass(frozen=True, slots=True)
class FormulaRef:
    """A versioned calculation and the exact observation IDs it consumed."""

    name: str
    version: str
    inputs: tuple[str, ...]

    def __post_init__(self) -> None:
        """Require reproducible, unique input references."""

        _Text(self.name, "formula name")
        _Text(self.version, "formula version")

        if not isinstance(self.inputs, tuple) or not self.inputs or any(
            not isinstance(item, str) or not item or item != item.strip() for item in self.inputs
        ):
            raise ValueError("derived evidence requires immutable input IDs")

        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("formula inputs must be unique")


type EvidenceValue = str | bool | int | Decimal | date | datetime | Money | Quotation


def _Value(value: object) -> None:
    """Validate supported immutable values while retaining exact numeric types."""

    if type(value) in (str, bool, int, Decimal, date, datetime):
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError("evidence Decimal must be finite")

        if isinstance(value, datetime):
            _Utc(value, "evidence value")

        return

    if not isinstance(value, (Money, Quotation)):
        raise TypeError("unsupported bond evidence value type")


def _ValueMatches(value: object, kind: FieldValueKind) -> bool:
    """Match exact scalar types without accepting bool as an integer."""

    expected: Mapping[FieldValueKind, type[object]] = {
        FieldValueKind.TEXT: str,
        FieldValueKind.BOOLEAN: bool,
        FieldValueKind.INTEGER: int,
        FieldValueKind.DECIMAL: Decimal,
        FieldValueKind.DATE: date,
        FieldValueKind.INSTANT: datetime,
        FieldValueKind.MONEY: Money,
        FieldValueKind.QUOTATION: Quotation,
    }

    return type(value) is expected[kind]


@dataclass(frozen=True, slots=True)
class FieldObservation:
    """One direct or derived value, absence, conflict or conditional fact."""

    observation_id: str
    entity: EntityRef
    field: FieldPath
    kind: EvidenceKind
    state: EvidenceState
    source: SourceReference
    revision: str
    value: EvidenceValue | None = None
    absence_reason: str | None = None
    original_unit: str | None = None
    normalized_unit: str | None = None
    observed_for: TemporalValue | None = None
    effective: EffectiveRange | None = None
    condition: str | None = None
    formula: FormulaRef | None = None

    def __post_init__(self) -> None:
        """Keep zero/false distinct from absent and derived values reproducible."""

        _Text(self.observation_id, "observation ID")
        _Text(self.revision, "observation revision")

        if not isinstance(self.entity, EntityRef) or not isinstance(self.field, FieldPath):
            raise TypeError("observation requires an entity and field path")

        if not isinstance(self.kind, EvidenceKind) or not isinstance(self.state, EvidenceState):
            raise TypeError("observation kind and state must be declared")

        if not isinstance(self.source, SourceReference):
            raise TypeError("observation requires a source reference")

        has_value = self.value is not None

        if has_value:
            _Value(self.value)

        if self.state in (EvidenceState.OBSERVED, EvidenceState.CONDITIONAL) and not has_value:
            raise ValueError("observed or conditional evidence requires an explicit value")

        if self.state in (EvidenceState.PENDING, EvidenceState.CONTRADICTORY, EvidenceState.UNSUPPORTED) and has_value:
            raise ValueError("non-value evidence cannot expose a value")

        if has_value == (self.absence_reason is not None):
            raise ValueError("supply either a value or one absence reason")

        if self.absence_reason is not None:
            _Text(self.absence_reason, "absence reason")

        for unit, label in ((self.original_unit, "original unit"), (self.normalized_unit, "normalized unit")):
            if unit is not None:
                _Text(unit, label)

        if self.observed_for is not None:
            if isinstance(self.observed_for, datetime):
                _Utc(self.observed_for, "observation date")
            elif not isinstance(self.observed_for, date):
                raise TypeError("observation date must preserve date or UTC precision")

        if self.effective is not None and not isinstance(self.effective, EffectiveRange):
            raise TypeError("effective period must be an EffectiveRange")

        if self.state is EvidenceState.CONDITIONAL:
            _Text(self.condition, "applicability condition")
        elif self.condition is not None:
            raise ValueError("only conditional evidence carries an applicability condition")

        if self.kind is EvidenceKind.DERIVED:
            if not isinstance(self.formula, FormulaRef):
                raise ValueError("derived evidence requires a versioned formula")
        elif self.formula is not None:
            raise ValueError("direct evidence cannot carry a formula")


@dataclass(frozen=True, slots=True)
class EvidenceLog:
    """All alternatives for one bond, before interpretation or source selection."""

    identities: BondIdentities
    observations: tuple[FieldObservation, ...]
    schema_version: int = BOND_EVIDENCE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        """Validate identities, uniqueness and derived input references."""

        if self.schema_version != BOND_EVIDENCE_SCHEMA_VERSION:
            raise ValueError("unsupported bond evidence schema version")

        if not isinstance(self.identities, BondIdentities) or not isinstance(self.observations, tuple):
            raise TypeError("evidence log requires immutable identities and observations")

        if any(not isinstance(item, FieldObservation) for item in self.observations):
            raise TypeError("evidence log contains an invalid observation")

        identifiers = tuple(item.observation_id for item in self.observations)

        if len(set(identifiers)) != len(identifiers):
            raise ValueError("observation IDs must be unique")

        entities = set(self.identities.entities)

        if any(item.entity not in entities for item in self.observations):
            raise ValueError("observation addresses an entity outside this bond")

        for item in self.observations:
            definition = BOND_FIELD_DEFINITIONS.get(item.field)

            if definition is None:
                raise ValueError(f"field is not declared in schema version {self.schema_version}: {item.field.value}")

            if item.source.kind not in definition.admissible_sources:
                raise ValueError("observation source is not admissible for its field")

            if item.value is not None and not _ValueMatches(item.value, definition.value_kind):
                raise TypeError("observation value does not match its field definition")

            if item.value is None and not definition.nullable:
                raise ValueError("required field cannot carry an absent observation")

        available = set(identifiers)
        dependencies: dict[str, tuple[str, ...]] = {}

        for item in self.observations:
            if item.formula is not None and (
                item.observation_id in item.formula.inputs or not set(item.formula.inputs).issubset(available)
            ):
                raise ValueError("formula inputs must reference other observations in this log")

            dependencies[item.observation_id] = item.formula.inputs if item.formula is not None else ()

        visiting: set[str] = set()
        visited: set[str] = set()

        def Visit(identifier: str) -> None:
            """Reject cycles while allowing forward references in the immutable log."""

            if identifier in visiting:
                raise ValueError("derived evidence cannot contain dependency cycles")

            if identifier in visited:
                return

            visiting.add(identifier)

            for dependency in dependencies[identifier]:
                Visit(dependency)

            visiting.remove(identifier)
            visited.add(identifier)

        for identifier in identifiers:
            Visit(identifier)

    def Select(self, entity: EntityRef, field: FieldPath) -> tuple[FieldObservation, ...]:
        """Return every alternative in source order without collapsing agreement."""

        return tuple(item for item in self.observations if item.entity == entity and item.field == field)


@dataclass(frozen=True, slots=True)
class ResolutionDecision:
    """An explicit field selection made outside the evidence contract."""

    entity: EntityRef
    field: FieldPath
    selected_id: str
    reason: str

    def __post_init__(self) -> None:
        """Require an auditable reason for an explicit source choice."""

        if not isinstance(self.entity, EntityRef) or not isinstance(self.field, FieldPath):
            raise TypeError("resolution decision requires an entity and field")

        _Text(self.selected_id, "selected observation ID")
        _Text(self.reason, "resolution reason")


@dataclass(frozen=True, slots=True)
class ResolvedField:
    """One selected value plus every alternative observation ID."""

    entity: EntityRef
    field: FieldPath
    state: EvidenceState
    alternatives: tuple[str, ...]
    selected_id: str | None = None
    value: EvidenceValue | None = None
    normalized_unit: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        """Keep unresolved/conflicting fields from looking numeric."""

        if not isinstance(self.entity, EntityRef) or not isinstance(self.field, FieldPath):
            raise TypeError("resolved field requires an entity and field path")

        if not isinstance(self.state, EvidenceState):
            raise TypeError("resolved field state must be declared")

        if not isinstance(self.alternatives, tuple) or any(
            not isinstance(item, str) or not item or item != item.strip() for item in self.alternatives
        ):
            raise TypeError("resolved field alternatives must be immutable observation IDs")

        if not self.alternatives or len(set(self.alternatives)) != len(self.alternatives):
            raise ValueError("resolved field requires unique alternative IDs")

        if self.normalized_unit is not None:
            _Text(self.normalized_unit, "resolved field unit")

        if self.reason is not None:
            _Text(self.reason, "resolution reason")

        if self.selected_id is None:
            if self.value is not None or self.state in (EvidenceState.OBSERVED, EvidenceState.CONDITIONAL):
                raise ValueError("unselected field cannot expose an observed value")
        else:
            _Text(self.selected_id, "selected observation ID")

            if self.selected_id not in self.alternatives or self.value is None:
                raise ValueError("selected field must expose one listed observation value")

            if self.state not in (EvidenceState.OBSERVED, EvidenceState.CONDITIONAL):
                raise ValueError("selected field must use a value-bearing state")

            _Value(self.value)


@dataclass(frozen=True, slots=True)
class ResolvedProjection:
    """A replayable field projection that still points to all alternatives."""

    identities: BondIdentities
    fields: tuple[ResolvedField, ...]
    schema_version: int = BOND_EVIDENCE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        """Reject duplicate resolved fields or a mismatched schema."""

        if self.schema_version != BOND_EVIDENCE_SCHEMA_VERSION:
            raise ValueError("unsupported bond evidence schema version")

        if not isinstance(self.identities, BondIdentities) or not isinstance(self.fields, tuple):
            raise TypeError("resolved projection must be immutable")

        if any(not isinstance(item, ResolvedField) for item in self.fields):
            raise TypeError("resolved projection contains an invalid field")

        keys = tuple((item.entity, item.field) for item in self.fields)

        if len(set(keys)) != len(keys):
            raise ValueError("resolved fields must be unique")

        entities = set(self.identities.entities)

        if any(item.entity not in entities for item in self.fields):
            raise ValueError("resolved field addresses an entity outside this bond")


def ResolveEvidence(log: EvidenceLog, decisions: tuple[ResolutionDecision, ...] = ()) -> ResolvedProjection:
    """Resolve unambiguous fields and apply only explicit multi-source choices."""

    if not isinstance(log, EvidenceLog) or not isinstance(decisions, tuple):
        raise TypeError("expected an evidence log and immutable decisions")

    decision_map: dict[tuple[EntityRef, FieldPath], ResolutionDecision] = {}

    for decision in decisions:
        if not isinstance(decision, ResolutionDecision):
            raise TypeError("invalid resolution decision")

        key = decision.entity, decision.field

        if key in decision_map:
            raise ValueError("duplicate resolution decision")

        decision_map[key] = decision

    grouped: defaultdict[tuple[EntityRef, FieldPath], list[FieldObservation]] = defaultdict(list)

    for item in log.observations:
        grouped[item.entity, item.field].append(item)

    unknown = set(decision_map).difference(grouped)

    if unknown:
        raise ValueError("resolution decision does not match an observed field")

    result: list[ResolvedField] = []

    ordered_groups = sorted(grouped.items(), key=lambda item: (
        item[0][0].kind.value,
        item[0][0].namespace,
        item[0][0].value,
        item[0][1].value,
    ))

    for key, grouped_alternatives in ordered_groups:
        entity, field = key
        alternatives = sorted(grouped_alternatives, key=lambda item: item.observation_id)
        ids = tuple(item.observation_id for item in alternatives)
        valued = tuple(item for item in alternatives if item.value is not None)
        explicit_decision = decision_map.get(key)
        selected: FieldObservation | None = None
        reason: str | None = None

        if explicit_decision is not None:
            selected = next((
                item for item in valued if item.observation_id == explicit_decision.selected_id
            ), None)

            if selected is None:
                raise ValueError("resolution selected an unavailable or foreign observation")

            reason = explicit_decision.reason

        elif len(valued) == 1:
            selected = valued[0]

        elif len(valued) > 1:
            signatures = {
                (item.value, item.normalized_unit, item.observed_for, item.effective, item.condition)
                for item in valued
            }

            if len(signatures) == 1:
                selected = valued[0]
                reason = "independent observations agree exactly"

        if selected is not None:
            result.append(ResolvedField(
                entity, field, selected.state, ids, selected.observation_id,
                selected.value, selected.normalized_unit, reason,
            ))
            continue

        states = {item.state for item in alternatives}
        state = (
            EvidenceState.CONTRADICTORY if len(valued) > 1 or EvidenceState.CONTRADICTORY in states
            else EvidenceState.PENDING if EvidenceState.PENDING in states
            else EvidenceState.UNSUPPORTED
        )
        reasons = tuple(item.absence_reason for item in alternatives if item.absence_reason)
        result.append(ResolvedField(
            entity, field, state, ids, reason="; ".join(dict.fromkeys(reasons)) or "explicit resolution required",
        ))

    return ResolvedProjection(log.identities, tuple(result))


type SchemaDocument = EvidenceLog | ResolvedProjection


def _Encode(value: object) -> object:
    """Encode approved immutable schema values with explicit type tags."""

    if isinstance(value, StrEnum):
        return {"@enum": type(value).__name__, "value": value.value}

    if isinstance(value, Decimal):
        return {"@type": "Decimal", "value": str(value)}

    if isinstance(value, datetime):
        _Utc(value, "serialized datetime")
        return {"@type": "datetime", "value": value.isoformat()}

    if isinstance(value, date):
        return {"@type": "date", "value": value.isoformat()}

    if isinstance(value, tuple):
        return {"@tuple": [_Encode(item) for item in value]}

    if is_dataclass(value) and type(value).__name__ in _TYPES:
        return {
            "@type": type(value).__name__,
            **{item.name: _Encode(getattr(value, item.name)) for item in fields(value)},
        }

    if value is None or type(value) in (str, bool, int):
        return value

    raise TypeError(f"unsupported schema serialization type: {type(value).__name__}")


def _Decode(value: object) -> object:
    """Decode only registered schema types; reject unversioned arbitrary objects."""

    if isinstance(value, list):
        raise ValueError("schema arrays require an immutable tuple tag")

    if not isinstance(value, dict):
        return value

    if "@tuple" in value:
        if set(value) != {"@tuple"} or not isinstance(value["@tuple"], list):
            raise ValueError("invalid tuple encoding")

        return tuple(_Decode(item) for item in value["@tuple"])

    if "@enum" in value:
        name, raw = value.get("@enum"), value.get("value")

        if (
            set(value) != {"@enum", "value"}
            or not isinstance(name, str)
            or name not in _ENUMS
            or not isinstance(raw, str)
        ):
            raise ValueError("unknown schema enum")

        return _ENUMS[name](raw)

    name = value.get("@type")

    if name == "Decimal":
        if set(value) != {"@type", "value"} or not isinstance(value.get("value"), str):
            raise ValueError("invalid Decimal encoding")

        return Decimal(cast(str, value["value"]))

    if name in ("date", "datetime"):
        if set(value) != {"@type", "value"} or not isinstance(value.get("value"), str):
            raise ValueError("invalid temporal encoding")

        return date.fromisoformat(cast(str, value["value"])) if name == "date" else datetime.fromisoformat(
            cast(str, value["value"])
        )

    if not isinstance(name, str) or name not in _TYPES:
        raise ValueError("unknown schema object type")

    constructor = _TYPES[name]
    allowed = {item.name for item in fields(constructor)}
    supplied = set(value).difference({"@type"})

    if supplied != allowed:
        raise ValueError("schema object fields do not match its version")

    return constructor(**{key: _Decode(item) for key, item in value.items() if key != "@type"})


def SerializeBondEvidence(document: SchemaDocument) -> str:
    """Serialize an evidence log or projection to canonical versioned JSON."""

    if not isinstance(document, (EvidenceLog, ResolvedProjection)):
        raise TypeError("expected bond evidence or a resolved projection")

    return json.dumps(_Encode(document), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def DeserializeBondEvidence(payload: str) -> SchemaDocument:
    """Reconstruct and revalidate one canonical evidence document."""

    if not isinstance(payload, str):
        raise TypeError("serialized bond evidence must be text")

    document = _Decode(cast(object, json.loads(payload)))

    if not isinstance(document, (EvidenceLog, ResolvedProjection)):
        raise ValueError("payload is not a bond evidence document")

    return document


_ENUMS: Mapping[str, type[StrEnum]] = {
    item.__name__: item for item in (EntityKind, EvidenceKind, EvidenceState, SourceKind, FieldValueKind)
}
_TYPES: Mapping[str, type[Any]] = {
    item.__name__: item for item in (
        ProviderIdentifier, Money, Quotation, EntityRef, ListingRef, BondIdentities, FieldPath,
        FieldDefinition, EffectiveRange, SourceReference, FormulaRef, FieldObservation, EvidenceLog,
        ResolutionDecision, ResolvedField, ResolvedProjection,
    )
}
