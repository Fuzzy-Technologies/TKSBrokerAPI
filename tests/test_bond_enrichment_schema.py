"""Verify the versioned, provider-neutral bond evidence contract offline."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext

import pytest

from tksbrokerapi.domain.bond_evidence import (
    BOND_EVIDENCE_SCHEMA_VERSION,
    BOND_FIELD_DEFINITIONS,
    BOND_FIELD_DICTIONARY,
    BondIdentities,
    DeserializeBondEvidence,
    EffectiveRange,
    EntityKind,
    EntityRef,
    EvidenceKind,
    EvidenceLog,
    EvidenceState,
    FieldObservation,
    FieldPath,
    FormulaRef,
    ListingRef,
    ProviderIdentifier,
    ResolutionDecision,
    ResolveEvidence,
    ResolvedProjection,
    SerializeBondEvidence,
    SourceKind,
    SourceReference,
)
from tksbrokerapi.domain.money import Money, Quotation


_KNOWN = datetime(2026, 12, 17, 9, 52, 19, tzinfo=UTC)
_RETRIEVED = datetime(2026, 12, 17, 10, tzinfo=UTC)
_HASH = "sha256:" + "a" * 64


def _Entity(kind: EntityKind, value: str, namespace: str = "test") -> EntityRef:
    """Create one explicit stable identity for a synthetic issue."""

    return EntityRef(kind, namespace, value)


def _Identities(*, issuer: str = "positive-public", isin: str = "RU000A10AHJ4") -> BondIdentities:
    """Keep the similarly named Positive 001P-02 issuers structurally distinct."""

    instrument = _Entity(EntityKind.INSTRUMENT, isin, "isin")

    return BondIdentities(
        instrument=instrument,
        issue=_Entity(EntityKind.ISSUE, f"issue:{isin}"),
        issuer=_Entity(EntityKind.ISSUER, issuer, "lei-or-register"),
        tranche=_Entity(EntityKind.TRANCHE, f"tranche:{isin}"),
        guarantors=(_Entity(EntityKind.GUARANTOR, f"guarantor:{isin}"),),
        listings=(
            ListingRef(
                _Entity(EntityKind.LISTING, f"moex:tqcb:{isin}"), instrument,
                "t-invest", "MOEX", "TQCB", ProviderIdentifier("instrument_uid", f"uid-{isin}-A"),
            ),
            ListingRef(
                _Entity(EntityKind.LISTING, f"moex:tqod:{isin}"), instrument,
                "t-invest", "MOEX", "TQOD", ProviderIdentifier("instrument_uid", f"uid-{isin}-B"),
            ),
        ),
    )


def _Source(source_id: str = "broker-catalogue", *, kind: SourceKind = SourceKind.BROKER) -> SourceReference:
    """Create reproducible metadata without reading a provider."""

    return SourceReference(
        source_id=source_id,
        kind=kind,
        provider="t-invest" if kind is SourceKind.BROKER else None,
        method="InstrumentsService/BondBy" if kind is SourceKind.BROKER else None,
        official_url="https://example.test/disclosure" if kind is not SourceKind.BROKER else None,
        publication_at=date(2026, 12, 16),
        first_known_at=_KNOWN,
        retrieved_at=_RETRIEVED,
        content_hash=_HASH,
        locator="instrument.nominal",
        adapter_version="tinvest-bonds/1",
        parser_version="fixture/1",
    )


def _Observation(
    identifier: str,
    field: str,
    value: object = Money("1000.000000001", "RUB"),
    *,
    entity: EntityRef | None = None,
    kind: EvidenceKind = EvidenceKind.DIRECT,
    state: EvidenceState = EvidenceState.OBSERVED,
    source: SourceReference | None = None,
    reason: str | None = None,
    condition: str | None = None,
    formula: FormulaRef | None = None,
    unit: str | None = "RUB/bond",
) -> FieldObservation:
    """Create one exact observation, including explicit non-value states."""

    return FieldObservation(
        observation_id=identifier,
        entity=entity or _Identities().instrument,
        field=FieldPath(field),
        kind=kind,
        state=state,
        source=source or _Source(identifier),
        revision="r1",
        value=value,  # type: ignore[arg-type]
        absence_reason=reason,
        original_unit=unit,
        normalized_unit=unit,
        observed_for=date(2026, 12, 17),
        effective=EffectiveRange(date(2026, 12, 17), date(2026, 12, 18)),
        condition=condition,
        formula=formula,
    )


def test_StableSecurityAndDuplicateListingsRemainSeparate() -> None:
    """Attach two venue boards without turning either provider UID into the bond identity."""

    identities = _Identities()
    first, second = identities.listings

    assert first.instrument == second.instrument == identities.instrument
    assert first.identity != second.identity and first.board != second.board
    assert first.provider_uid != second.provider_uid
    assert identities.instrument == EntityRef(EntityKind.INSTRUMENT, "isin", "RU000A10AHJ4")
    assert all(item.kind is EntityKind.LISTING for item in (first.identity, second.identity))


def test_FieldDictionaryInventoriesEveryParentCoverageArea() -> None:
    """Publish immutable unit, basis, nullability, sources and consumers for every matrix row."""

    required = {
        "identity.instrument_name",
        "market.lot_size",
        "terms.initial_nominal",
        "terms.outstanding_principal",
        "valuation.clean_price",
        "valuation.cash_per_bond",
        "valuation.dirty_value",
        "valuation.accrued_interest",
        "valuation.lot_total",
        "valuation.reporting_currency",
        "coupon.schedule_date",
        "coupon.amount",
        "coupon.benchmark",
        "coupon.rounding_rule",
        "principal.amortization_amount",
        "rights.investor_put",
        "rights.covenants",
        "risk.broker_level",
        "issue.rating",
        "issue.rating_scale",
        "issuer.rating",
        "issuer.rating_scale",
        "issuer.reporting_period",
    }
    paths = {item.path.value for item in BOND_FIELD_DICTIONARY}

    assert required <= paths
    assert len(paths) == len(BOND_FIELD_DICTIONARY) == len(BOND_FIELD_DEFINITIONS)
    assert all(item.basis and item.admissible_sources and item.consumers for item in BOND_FIELD_DICTIONARY)


def test_SimilarlyNamedPositiveIssuesDoNotShareIssuerOrInstrument() -> None:
    """Bind PAO and AO 001P-02 by stable identifiers rather than the series name."""

    public = _Identities(issuer="positive-public", isin="RU000A10AHJ4")
    joint = _Identities(issuer="positive-joint-stock", isin="RU000A105JG1")

    assert public.issuer != joint.issuer
    assert public.instrument != joint.instrument
    assert set(public.entities).isdisjoint(joint.entities)


def test_DuplicateVenueListingsKeepIndependentPricesAndDates() -> None:
    """Never collapse board-specific observations merely because the instrument is shared."""

    identities = _Identities()
    tqcb, tqod = identities.listings
    primary = _Observation(
        "tqcb-close", "valuation.clean_price", Quotation("99.125", "points"),
        entity=tqcb.identity, unit="points",
    )
    secondary = replace(
        primary,
        observation_id="tqod-close",
        entity=tqod.identity,
        value=Quotation("99.500", "points"),
        observed_for=date(2026, 12, 16),
        source=_Source("tqod-close", kind=SourceKind.EXCHANGE),
    )
    projection = ResolveEvidence(EvidenceLog(identities, (secondary, primary)))

    assert len(projection.fields) == 2
    assert {item.entity for item in projection.fields} == {tqcb.identity, tqod.identity}
    assert {item.value for item in projection.fields} == {
        Quotation("99.125", "points"), Quotation("99.500", "points"),
    }
    assert primary.observed_for != secondary.observed_for


def test_NominalsAndRiskSubjectsRemainSeparate() -> None:
    """Keep principal, issue rating, issuer rating, scale and broker category as distinct facts."""

    identities = _Identities()
    observations = (
        _Observation("initial", "terms.initial_nominal", Money(1000, "RUB")),
        _Observation("remaining", "terms.outstanding_principal", Money(700, "RUB")),
        _Observation("issue-rating", "issue.rating", "AA", entity=identities.issue, unit=None),
        _Observation("issue-scale", "issue.rating_scale", "ruAAA-to-ruD", entity=identities.issue, unit=None),
        _Observation("issuer-rating", "issuer.rating", "AA-", entity=identities.issuer, unit=None),
        _Observation("issuer-scale", "issuer.rating_scale", "national-RU", entity=identities.issuer, unit=None),
        _Observation("broker-risk", "risk.broker_level", "low", unit=None),
    )
    restored = DeserializeBondEvidence(SerializeBondEvidence(EvidenceLog(identities, observations)))

    assert isinstance(restored, EvidenceLog)
    assert [item.field.value for item in restored.observations] == [item.field.value for item in observations]
    assert restored.observations[0].value == Money(1000, "RUB")
    assert restored.observations[1].value == Money(700, "RUB")
    assert restored.observations[2].entity == identities.issue
    assert restored.observations[4].entity == identities.issuer


def test_AllEvidenceStatesRoundTripWithoutLosingPrecision() -> None:
    """Round-trip direct, derived, conditional, pending, contradictory and unsupported facts."""

    identities = _Identities()
    direct = _Observation("nominal", "terms.nominal", Money("1000.000000001", "RUB"), unit="RUB/bond")
    derived = _Observation(
        "lot-total", "valuation.lot_total", Money("10000.000000010", "RUB"),
        kind=EvidenceKind.DERIVED,
        formula=FormulaRef("nominal-times-lot", "1", ("nominal",)),
        unit="RUB/lot",
    )
    conditional = _Observation(
        "tax-free", "terms.tax_free", False,
        state=EvidenceState.CONDITIONAL, condition="resident individual under current law", unit=None,
    )
    pending = _Observation(
        "rating-pending", "issuer.rating", None,
        state=EvidenceState.PENDING, reason="agency publication is pending", unit=None,
    )
    contradictory = _Observation(
        "rating-conflict", "issuer.rating", None,
        state=EvidenceState.CONTRADICTORY, reason="two current official revisions disagree", unit=None,
    )
    unsupported = _Observation(
        "guarantee", "guarantor.coverage", None,
        state=EvidenceState.UNSUPPORTED, reason="source does not expose the clause", unit=None,
    )
    log = EvidenceLog(identities, (direct, derived, conditional, pending, contradictory, unsupported))

    payload = SerializeBondEvidence(log)
    restored = DeserializeBondEvidence(payload)

    assert restored == log
    assert SerializeBondEvidence(restored) == payload
    assert isinstance(restored, EvidenceLog) and restored.schema_version == BOND_EVIDENCE_SCHEMA_VERSION
    assert restored.Select(identities.instrument, FieldPath("terms.nominal")) == (direct,)


def test_ResolutionPreservesAgreeingAndConflictingAlternatives() -> None:
    """Select exact agreement, withhold a conflict and retain all source IDs."""

    identities = _Identities()
    direct = _Observation("nominal-broker", "terms.nominal", Money("1000.000000001", "RUB"))
    agreeing = replace(
        direct,
        observation_id="nominal-exchange",
        source=_Source("nominal-exchange", kind=SourceKind.EXCHANGE),
    )
    clean_a = _Observation("clean-a", "valuation.clean_price", Quotation("99.125", "percent"), unit="percent")
    clean_b = replace(
        clean_a,
        observation_id="clean-b",
        value=Quotation("99.126", "percent"),
        source=_Source("clean-b", kind=SourceKind.EXCHANGE),
    )
    log = EvidenceLog(identities, (direct, agreeing, clean_a, clean_b))
    projection = ResolveEvidence(log)
    nominal, price = projection.fields

    assert nominal.selected_id == "nominal-broker"
    assert nominal.alternatives == ("nominal-broker", "nominal-exchange")
    assert nominal.reason == "independent observations agree exactly"
    assert nominal.value == Money("1000.000000001", "RUB")
    assert price.state is EvidenceState.CONTRADICTORY
    assert price.selected_id is price.value is None
    assert price.alternatives == ("clean-a", "clean-b")

    selected = ResolveEvidence(log, (
        ResolutionDecision(identities.instrument, FieldPath("valuation.clean_price"), "clean-b", "later venue close"),
    ))
    chosen = selected.fields[1]
    assert chosen.selected_id == "clean-b" and chosen.value == Quotation("99.126", "percent")
    assert chosen.reason == "later venue close"
    assert DeserializeBondEvidence(SerializeBondEvidence(selected)) == selected


def test_MonetaryAndPriceFieldsStayExactAndIndependent() -> None:
    """Never combine clean points, cash, accrued interest, lot totals or principal."""

    identities = _Identities()
    observations = (
        _Observation("clean", "valuation.clean_price", Quotation("99.123456789", "percent"), unit="percent"),
        _Observation("cash", "valuation.cash_per_bond", Money("991.234567890", "RUB")),
        _Observation("dirty", "valuation.dirty_value", Money("1005.534567890", "RUB")),
        _Observation("aci", "valuation.accrued_interest", Money("14.300000000", "RUB")),
        _Observation("lot", "valuation.lot_total", Money("10055.345678900", "RUB"), unit="RUB/lot"),
        _Observation("reporting", "valuation.reporting_currency", "RUB", unit=None),
        _Observation("principal", "terms.outstanding_principal", Money("700.000000001", "RUB")),
    )

    with localcontext(prec=3):
        restored = DeserializeBondEvidence(SerializeBondEvidence(EvidenceLog(identities, observations)))

    assert isinstance(restored, EvidenceLog)
    assert tuple(item.value for item in restored.observations) == tuple(item.value for item in observations)
    assert restored.observations[0].value == Quotation("99.123456789", "percent")
    assert restored.observations[1].value == Money("991.234567890", "RUB")
    assert restored.observations[-1].value == Money("700.000000001", "RUB")


@pytest.mark.parametrize(("state", "value", "reason"), [
    (EvidenceState.OBSERVED, None, "missing"),
    (EvidenceState.PENDING, Decimal(0), None),
    (EvidenceState.UNSUPPORTED, False, None),
])
def test_AbsenceNeverMasqueradesAsZeroOrFalse(state, value, reason) -> None:
    """Require an explicit value xor an explicit absence reason."""

    with pytest.raises(ValueError):
        _Observation("invalid", "terms.test", value, state=state, reason=reason, unit=None)


def test_DerivedInputsAndEntityScopeFailClosed() -> None:
    """Reject missing formula inputs and evidence for another bond."""

    identities = _Identities()
    derived = _Observation(
        "derived", "valuation.dirty_value", Money(1000, "RUB"),
        kind=EvidenceKind.DERIVED, formula=FormulaRef("sum", "1", ("missing",)),
    )

    with pytest.raises(ValueError, match="formula inputs"):
        EvidenceLog(identities, (derived,))

    foreign = replace(_Observation("foreign", "terms.nominal"), entity=_Identities(isin="RU000A105JG1").instrument)

    with pytest.raises(ValueError, match="outside this bond"):
        EvidenceLog(identities, (foreign,))


def test_DerivedDependencyCyclesAndUnknownFieldsFailClosed() -> None:
    """Keep formulas replayable and schema evolution explicit."""

    identities = _Identities()
    first = _Observation(
        "first", "valuation.dirty_value", Money(1000, "RUB"),
        kind=EvidenceKind.DERIVED, formula=FormulaRef("cycle", "1", ("second",)),
    )
    second = _Observation(
        "second", "valuation.lot_total", Money(1000, "RUB"),
        kind=EvidenceKind.DERIVED, formula=FormulaRef("cycle", "1", ("first",)), unit="RUB/lot",
    )

    with pytest.raises(ValueError, match="cycles"):
        EvidenceLog(identities, (first, second))

    unknown = _Observation("future", "future.unversioned", Money(1000, "RUB"))

    with pytest.raises(ValueError, match="not declared"):
        EvidenceLog(identities, (unknown,))


def test_ResolutionIsInvariantToObservationOrder() -> None:
    """Resolve the same canonical field and source IDs when acquisition order changes."""

    identities = _Identities()
    broker = _Observation("nominal-broker", "terms.nominal", Money(1000, "RUB"))
    exchange = replace(
        broker,
        observation_id="nominal-exchange",
        source=_Source("nominal-exchange", kind=SourceKind.EXCHANGE),
    )

    forward = ResolveEvidence(EvidenceLog(identities, (broker, exchange)))
    reverse = ResolveEvidence(EvidenceLog(identities, (exchange, broker)))

    assert forward == reverse
    assert SerializeBondEvidence(forward) == SerializeBondEvidence(reverse)


def test_SourceAndSchemaTamperingFailClosed() -> None:
    """Reject unverifiable metadata, unknown object types and unversioned fields."""

    with pytest.raises(ValueError, match="sha256"):
        replace(_Source(), content_hash="not-a-digest")

    with pytest.raises(ValueError, match="provider method"):
        replace(_Source(), provider=None)

    log = EvidenceLog(_Identities(), (_Observation("nominal", "terms.nominal"),))
    raw = json.loads(SerializeBondEvidence(log))
    raw["futureField"] = True

    with pytest.raises(ValueError, match="fields"):
        DeserializeBondEvidence(json.dumps(raw))

    with pytest.raises(ValueError, match="unknown schema object"):
        DeserializeBondEvidence('{"@type":"Arbitrary","value":1}')


def test_ResolvedProjectionDoesNotPermitValueWithoutSelection() -> None:
    """Revalidate serialized projections instead of trusting their output fields."""

    log = EvidenceLog(_Identities(), (
        _Observation("a", "valuation.clean_price", Quotation(99, "percent"), unit="percent"),
        _Observation("b", "valuation.clean_price", Quotation(100, "percent"), unit="percent"),
    ))
    projection = ResolveEvidence(log)
    assert isinstance(projection, ResolvedProjection)
    raw = json.loads(SerializeBondEvidence(projection))
    field = raw["fields"]["@tuple"][0]
    field["value"] = {"@type": "Decimal", "value": "99"}

    with pytest.raises(ValueError, match="unselected"):
        DeserializeBondEvidence(json.dumps(raw))
