"""Verify deterministic bond disclosure routing without sockets or search."""

import json
from dataclasses import replace
from datetime import date
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

import pytest

from tksbrokerapi.bond_sources import (
    AccessMode,
    DisclosureContext,
    ImportOfficialBondDocument,
    LoadBondSourceRegister,
    OfferingRoute,
    ReadAutomatedSource,
    RenderBondSourceMatrix,
    RouteBondDisclosures,
    RouteOutcome,
    SourceRegister,
    SourceRegisterAsJSON,
)

_CUTOFF = date(2026, 12, 19)


def test_PackagedRegisterRoundTripsAndInventoriesRequiredMetadata() -> None:
    """Keep the machine-readable register complete and independent of search."""

    register = LoadBondSourceRegister()
    restored = LoadBondSourceRegister(SourceRegisterAsJSON(register))

    assert restored == register
    assert len(register.sources) == 11
    assert {source.jurisdiction for source in register.sources} == {"RU", "US", "EEA", "UK"}
    assert {source.authority_class.value for source in register.sources} == {
        "official_authority", "issuer", "primary_venue", "vendor",
    }
    assert all(
        source.document_classes
        and source.applicable_rule
        and source.rule_version
        and source.lookup_keys
        and source.available_history
        and source.languages
        and source.formats
        and source.revision_workflow
        and source.attribution
        and source.retention
        and source.replay
        and source.redistribution
        and source.owner
        and source.example_identifiers
        for source in register.sources
    )


def test_PublishedJSONSchemaMatchesTheVersionedDocumentShape() -> None:
    """Keep the published machine schema aligned with the strict loader."""

    schema_text = files("tksbrokerapi").joinpath("data/bond-source-register-v1.schema.json").read_text(
        encoding="utf-8",
    )
    schema = json.loads(schema_text)
    register = json.loads(SourceRegisterAsJSON(LoadBondSourceRegister()))
    source_required = set(schema["$defs"]["source"]["required"])

    assert schema["properties"]["schema_version"]["const"] == register["schema_version"] == 1
    assert set(schema["required"]) == set(register)
    assert all(set(source) == source_required for source in register["sources"])

    published = Path("docs/schemas/bond-source-register-v1.json")

    if published.exists():
        assert published.read_text(encoding="utf-8") == schema_text


def test_EnglishMatrixIsGeneratedFromThePackagedRegister() -> None:
    """Prevent the readable matrix from drifting away from machine policy."""

    expected = RenderBondSourceMatrix(LoadBondSourceRegister())
    published = Path("docs/bond-source-register.md")

    assert "us.sec.edgar-public-filings" in expected
    assert "uk.fca.national-storage-mechanism" in expected

    if not published.exists():
        return

    document = published.read_text(encoding="utf-8")
    marker = "<!-- BEGIN GENERATED SOURCE MATRIX -->\n"
    start = document.index(marker)
    end = document.index("<!-- END GENERATED SOURCE MATRIX -->\n")
    actual = document[start + len(marker):end]

    assert actual == expected


def test_RussianIssueRoutesByExplicitOfferingAndVenueMetadata() -> None:
    """Route a Russian issue without interpreting its RU ISIN prefix."""

    result = RouteBondDisclosures(
        LoadBondSourceRegister(),
        DisclosureContext(
            issuer_jurisdiction="RU",
            filing_jurisdiction="RU",
            offering_jurisdiction="RU",
            venue_jurisdictions=("RU",),
            offering_route=OfferingRoute.PUBLIC,
            admission_route="Russian exchange-traded issue",
            public_filing_available=True,
            isin="RU000A10AHJ4",
        ),
        as_of=_CUTOFF,
    )

    assert result.outcome is RouteOutcome.MANUAL_REQUIRED
    assert result.jurisdictions == ("RU",)
    assert tuple(source.fallback_order for source in result.sources) == (1, 2, 3, 4, 5)
    assert result.sources[0].key == "ru.cbr.securities-register"
    assert result.sources[-1].access_mode is AccessMode.RESTRICTED
    assert result.admission_route == "Russian exchange-traded issue"


def test_ForeignListingAndCrossListedNoteKeepEveryApplicableRegime() -> None:
    """Use offering and venue evidence instead of issuer domicile alone."""

    register = LoadBondSourceRegister()
    foreign = RouteBondDisclosures(
        register,
        DisclosureContext(
            issuer_jurisdiction="US",
            offering_jurisdiction="EEA",
            venue_jurisdictions=("EEA",),
            offering_route=OfferingRoute.PUBLIC,
            admission_route="EEA regulated-market admission",
            public_filing_available=True,
        ),
        as_of=_CUTOFF,
    )
    cross_listed = RouteBondDisclosures(
        register,
        DisclosureContext(
            issuer_jurisdiction="KY",
            filing_jurisdiction="US",
            offering_jurisdiction="EEA",
            venue_jurisdictions=("UK", "EEA"),
            offering_route=OfferingRoute.PUBLIC,
            admission_route="US filing with EEA and UK regulated-market listings",
            public_filing_available=True,
            isin="XS0000000000",
        ),
        as_of=_CUTOFF,
    )

    assert foreign.jurisdictions == ("EEA",)
    assert foreign.outcome is RouteOutcome.MANUAL_REQUIRED
    assert {source.jurisdiction for source in foreign.sources} == {"EEA"}
    assert cross_listed.jurisdictions == ("US", "EEA", "UK")
    assert cross_listed.outcome is RouteOutcome.MANUAL_REQUIRED
    assert {source.jurisdiction for source in cross_listed.sources} == {"US", "EEA", "UK"}


@pytest.mark.parametrize(("context", "expected"), [
    (
        DisclosureContext(
            offering_jurisdiction="US",
            offering_route=OfferingRoute.PUBLIC,
            admission_route="US registered offering",
            public_filing_available=False,
        ),
        RouteOutcome.MISSING_PUBLIC_FILING,
    ),
    (
        DisclosureContext(
            offering_jurisdiction="US",
            offering_route=OfferingRoute.EXEMPT,
            exemption="Regulation D Rule 506(b)",
            admission_route="private placement",
            public_filing_available=True,
        ),
        RouteOutcome.EXEMPT_OFFERING,
    ),
    (
        DisclosureContext(isin="RU000A10AHJ4", broker_country_flag="RU"),
        RouteOutcome.UNAVAILABLE_JURISDICTION,
    ),
])
def test_IncompleteAndExemptRoutesRemainExplicit(context, expected) -> None:
    """Never turn a missing, exempt or unrouteable filing into asserted terms."""

    result = RouteBondDisclosures(LoadBondSourceRegister(), context, as_of=_CUTOFF)

    assert result.outcome is expected

    if expected is RouteOutcome.EXEMPT_OFFERING:
        assert tuple(source.key for source in result.sources) == ("us.sec.edgar-exempt-notices",)
        assert "does not establish public final terms" in result.reason
        assert result.exemption == "Regulation D Rule 506(b)"
        assert result.admission_route == "private placement"
    else:
        assert result.sources == ()


def test_ExemptNoticeIsSelectedOnlyForItsRegisteredExemptionRoute() -> None:
    """Do not misrepresent a Rule 144A resale as a Regulation D Form D route."""

    result = RouteBondDisclosures(
        LoadBondSourceRegister(),
        DisclosureContext(
            offering_jurisdiction="US",
            offering_route=OfferingRoute.EXEMPT,
            exemption="Securities Act Rule 144A",
            admission_route="qualified institutional buyer resale",
        ),
        as_of=_CUTOFF,
    )

    assert result.outcome is RouteOutcome.EXEMPT_OFFERING
    assert result.sources == ()
    assert result.exemption == "Securities Act Rule 144A"


def test_OfficialLocalFileUnblocksManualEvidenceWithoutRedistribution(tmp_path) -> None:
    """Import a user-supplied official document by hash without copying content."""

    source = LoadBondSourceRegister().ByKey("eea.esma.prospectus-register")
    document = tmp_path / "final-terms.pdf"
    content = b"synthetic official-file control"
    document.write_bytes(content)
    digest = sha256(content).hexdigest()
    receipt = ImportOfficialBondDocument(source, document, expected_sha256=digest)

    assert receipt.source_key == source.key
    assert receipt.filename == "final-terms.pdf"
    assert receipt.content_hash == digest
    assert receipt.size_bytes == len(content)
    assert source.redistributable_content is False

    with pytest.raises(ValueError, match="digest"):
        ImportOfficialBondDocument(source, document, expected_sha256="0" * 64)

    routed = RouteBondDisclosures(
        LoadBondSourceRegister(),
        DisclosureContext(
            offering_jurisdiction="EEA",
            offering_route=OfferingRoute.PUBLIC,
            admission_route="EEA regulated-market admission",
            public_filing_available=False,
            official_file_supplied=True,
        ),
        as_of=_CUTOFF,
    )
    assert routed.outcome is RouteOutcome.MANUAL_REQUIRED


def test_RestrictedAndManualReadsMakeZeroRequests() -> None:
    """Fail before invoking a reader for every non-automated source policy."""

    register = LoadBondSourceRegister()
    calls = []

    def Reader(source):
        """Record calls that policy checks must prevent."""

        calls.append(source.key)
        return b"unexpected"

    for key in ("ru.rating-agency.release", "uk.fca.national-storage-mechanism"):
        source = register.ByKey(key)

        with pytest.raises(PermissionError, match="does not permit"):
            ReadAutomatedSource(source, Reader, as_of=_CUTOFF)

        assert source.redistributable_content is False

    assert calls == []


def test_ReviewedAutomatedSourceUsesTheInjectedReaderOnce() -> None:
    """Keep transport outside routing while honoring an explicit SEC policy."""

    source = LoadBondSourceRegister().ByKey("us.sec.edgar-public-filings")
    calls = []

    def Reader(policy):
        """Return a synthetic response for the exact routed policy."""

        calls.append(policy.key)
        return b"{}"

    assert ReadAutomatedSource(source, Reader, as_of=_CUTOFF) == b"{}"
    assert calls == [source.key]
    assert "10 per second" in " ".join(source.automated_constraints)


def test_DuplicateJSONKeysAndSourceKeysFailClosed() -> None:
    """Reject overwritten policy fields and duplicate stable source IDs."""

    with pytest.raises(ValueError, match="duplicate JSON key"):
        LoadBondSourceRegister('{"schema_version":1,"schema_version":1}')

    raw = json.loads(SourceRegisterAsJSON(LoadBondSourceRegister()))
    raw["sources"].append(raw["sources"][0].copy())

    with pytest.raises(ValueError, match="source policy keys"):
        LoadBondSourceRegister(json.dumps(raw))


def test_DuplicateFallbackOrderAndFutureSchemaFieldsFailClosed() -> None:
    """Keep source precedence deterministic and schema evolution versioned."""

    register = LoadBondSourceRegister()
    duplicate_order = replace(register.sources[1], fallback_order=register.sources[0].fallback_order)

    with pytest.raises(ValueError, match="fallback order"):
        SourceRegister(register.schema_version, register.reviewed_on, register.owner, (
            register.sources[0], duplicate_order, *register.sources[2:],
        ))

    raw = json.loads(SourceRegisterAsJSON(register))
    raw["sources"][0]["future_field"] = True

    with pytest.raises(ValueError, match="fields"):
        LoadBondSourceRegister(json.dumps(raw))


def test_ExpiredPolicyStopsRoutingAndReading() -> None:
    """Require policy review instead of silently falling through to stale rules."""

    register = LoadBondSourceRegister()
    expired = date(2028, 1, 1)
    result = RouteBondDisclosures(
        register,
        DisclosureContext(
            filing_jurisdiction="US",
            offering_route=OfferingRoute.PUBLIC,
            admission_route="US registered offering",
            public_filing_available=True,
        ),
        as_of=expired,
    )
    calls = []

    with pytest.raises(PermissionError, match="expired"):
        ReadAutomatedSource(
            register.ByKey("us.sec.edgar-public-filings"),
            lambda source: calls.append(source.key) or b"{}",
            as_of=expired,
        )

    assert result.outcome is RouteOutcome.POLICY_EXPIRED
    assert result.sources == ()
    assert calls == []


def test_ExemptionMetadataMustBeExplicitAndScoped() -> None:
    """Reject unnamed exemptions and exemptions attached to public routes."""

    with pytest.raises(ValueError, match="named exemption"):
        DisclosureContext(offering_jurisdiction="US", offering_route=OfferingRoute.EXEMPT)

    with pytest.raises(ValueError, match="only an exempt"):
        DisclosureContext(
            offering_jurisdiction="US",
            offering_route=OfferingRoute.PUBLIC,
            exemption="Regulation D",
        )
