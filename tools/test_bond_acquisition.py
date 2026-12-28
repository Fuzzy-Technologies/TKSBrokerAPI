"""Offline controls for attributed disclosure link-and-hash manifests (#389)."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest

from research.bond_risk.acquisition import (
    REDISTRIBUTION,
    BuildManifest,
    DisclosureCapture,
    ManifestDigest,
    VisibleAt,
)

MSK = timezone(timedelta(hours=3))


def Capture(
    *, source_url: str, event_id: str, message_code: str, reporting_entity: str,
    event_date: date, published_at: datetime, acquired_at: datetime, body: bytes, label: str,
) -> DisclosureCapture:
    """Apply the shared sanitized pilot scope without an untyped keyword mapping."""

    return DisclosureCapture(
        source_url=source_url,
        event_id=event_id,
        message_code=message_code,
        reporting_entity=reporting_entity,
        economic_issuer="synthetic-family-001",
        issuer_identifiers=(("inn", "0000000000"), ("issuer_code", "synthetic-issuer")),
        isin="RU000A0JX8E6",
        issue_registration_number="4B02-07-16005-R",
        obligation_id=f"synthetic-obligation:{event_id}",
        event_date=event_date,
        published_at=published_at,
        published_timezone="Europe/Moscow",
        first_available_at=published_at.astimezone(UTC),
        first_availability_proof="Synthetic fixture declares publication and availability together.",
        availability_gap=None,
        acquired_at=acquired_at,
        http_status=200,
        content_type="text/html; charset=utf-8",
        body=body,
        parser_version="pilot-parser-v1",
        label=label,
        source_terms_url="https://disclosures.example.test/terms",
        access_note="Synthetic bytes exercise metadata only; the source body remains outside Git.",
        redistribution=REDISTRIBUTION,
    )


def Captures() -> tuple[DisclosureCapture, DisclosureCapture]:
    """Create sanitized metadata and synthetic response bytes for the documented pilot clocks."""

    technical = Capture(
        source_url="https://disclosures.example.test/event?EventId=technical-pilot",
        event_id="technical-pilot",
        message_code="3247682",
        reporting_entity="synthetic-reporting-issuer",
        event_date=date(2022, 1, 20),
        published_at=datetime(2022, 1, 20, 17, 59, tzinfo=MSK),
        acquired_at=datetime(2026, 12, 15, 15, tzinfo=UTC),
        body=b"<synthetic-disclosure state='technical-default'>",
        label="technical_default",
    )
    default = Capture(
        source_url="https://disclosures.example.test/event?EventId=default-pilot",
        event_id="default-pilot",
        message_code="3252249",
        reporting_entity="synthetic-reporting-parent",
        event_date=date(2022, 2, 3),
        published_at=datetime(2022, 2, 4, 8, 0, tzinfo=MSK),
        acquired_at=datetime(2026, 12, 15, 15, 1, tzinfo=UTC),
        body=b"<synthetic-disclosure state='default'>",
        label="default",
    )

    return technical, default


def test_DeterministicLinkHashManifest() -> None:
    """Keep exact hashes and factual extraction metadata stable across acquisition order."""

    captures = Captures()
    first = BuildManifest(captures)
    second = BuildManifest(tuple(reversed(captures)))

    assert first == second
    assert ManifestDigest(captures) == ManifestDigest(tuple(reversed(captures)))

    document = json.loads(first)
    assert document["schema"] == "bond-disclosure-acquisition-v2"
    assert [row["message_code"] for row in document["records"]] == ["3247682", "3252249"]
    assert document["records"][1]["event_date"] == "2022-02-03"
    assert document["records"][1]["published_at"] == "2022-02-04T08:00:00+03:00"
    assert document["records"][1]["first_available_at"] == "2022-02-04T05:00:00Z"
    assert document["records"][1]["availability_gap"] is None
    assert document["records"][1]["obligation_id"] == "synthetic-obligation:default-pilot"
    assert all(row["redistribution"] == "link-hash-only" for row in document["records"])
    assert all(capture.body not in first for capture in captures), "source bytes entered the manifest"


def test_PublicationClockControlsVisibility() -> None:
    """Require both publication and proven availability at the historical cutoff."""

    captures = Captures()

    def labels(observed_at: datetime) -> tuple[str, ...]:
        return tuple(capture.label for capture in VisibleAt(captures, observed_at))

    assert labels(datetime(2022, 1, 19, 20, 59, 59, tzinfo=UTC)) == ()
    assert labels(datetime(2022, 1, 20, 14, 58, 59, tzinfo=UTC)) == ()
    assert labels(datetime(2022, 1, 20, 14, 59, tzinfo=UTC)) == ("technical_default",)
    assert labels(datetime(2022, 2, 3, 21, 0, tzinfo=UTC)) == ("technical_default",)
    assert labels(datetime(2022, 2, 4, 5, 0, tzinfo=UTC)) == ("technical_default", "default")


@pytest.mark.parametrize("label", ("technical_default", "default", "fulfilled"))
def test_RejectFutureEconomicEvent(label: str) -> None:
    """A factual disclosure cannot attest to an outcome on a later Moscow calendar day."""

    original = Captures()[0]

    with pytest.raises(ValueError, match="event_date"):
        replace(
            original, event_date=original.published_at.date() + timedelta(days=1), label=label,
            payment_category="coupon" if label == "fulfilled" else None,
            completion_percent=100 if label == "fulfilled" else None,
        )


def test_MoscowEventDayAndUtcAvailabilityRemainDistinct() -> None:
    """A local midnight disclosure still needs evidence of availability at the exact cutoff."""

    midnight = datetime(2022, 1, 20, tzinfo=MSK)
    available = midnight.astimezone(UTC) + timedelta(microseconds=1)
    row = replace(Captures()[0], published_at=midnight, first_available_at=available)
    assert row.event_date > available.date(), "The fixture must cross the UTC calendar boundary"
    assert VisibleAt((row,), midnight) == (), "Publication alone bypassed the availability delay"
    assert VisibleAt((row,), available) == (row,), "A Moscow event was delayed until UTC midnight"


def test_ClocksRejectCallerCallbacksWithoutInvocation() -> None:
    """Do not let evidence or cutoff timezone callbacks change after validation."""

    class MovingZone(tzinfo):
        def __init__(self) -> None:
            self.calls = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            self.calls += 1
            return timedelta(hours=3 if self.calls <= 8 else -12)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    original = Captures()[0]

    for field, value in (
        ("published_at", datetime(2022, 1, 20, 17, 59)),
        ("acquired_at", datetime(2026, 12, 15, 15)),
        ("first_available_at", datetime(2022, 1, 20, 14, 59)),
    ):
        zone = MovingZone()

        with pytest.raises(ValueError, match="built-in timezone"):
            replace(original, **{field: value.replace(tzinfo=zone)})

        assert zone.calls == 0, f"The rejected {field} invoked caller-controlled timezone code"

    zone = MovingZone()

    with pytest.raises(ValueError, match="built-in timezone"):
        VisibleAt((original,), datetime(2022, 1, 20, 14, 59, tzinfo=zone))

    assert zone.calls == 0, "The rejected visibility cutoff invoked caller-controlled timezone code"


def test_BuiltInClocksAreDetachedBeforeManifestReuse() -> None:
    """Canonicalize accepted fixed offsets once so repeated manifests remain byte-identical."""

    original = Captures()[0]
    fixed_utc = timezone(timedelta(0), "fixed-zero")
    row = replace(
        original,
        published_at=original.published_at.astimezone(MSK),
        acquired_at=original.acquired_at.astimezone(fixed_utc),
        first_available_at=original.first_available_at.astimezone(fixed_utc),
    )

    assert row.published_at.tzinfo is not MSK and str(row.published_at.tzinfo) == "Europe/Moscow"
    assert row.acquired_at.tzinfo is UTC
    assert row.first_available_at is not None and row.first_available_at.tzinfo is UTC
    assert BuildManifest((row,)) == BuildManifest((row,))
    assert ManifestDigest((row,)) == ManifestDigest((row,))


def test_FirstAvailabilityPreventsArchiveBackfill() -> None:
    """Exclude a late archive capture unless evidence proves it was available at the cutoff."""

    technical = replace(
        Captures()[0],
        first_available_at=datetime(2022, 1, 21, 12, tzinfo=UTC),
        first_availability_proof="Synthetic archive index timestamp.",
    )
    unknown = replace(
        technical,
        first_available_at=None,
        first_availability_proof=None,
        availability_gap="No historical availability evidence for this synthetic capture.",
    )

    before = datetime(2022, 1, 21, 11, 59, 59, tzinfo=UTC)
    at_first_availability = datetime(2022, 1, 21, 12, tzinfo=UTC)

    assert VisibleAt((technical,), before) == ()
    assert VisibleAt((technical,), at_first_availability) == (technical,)
    assert VisibleAt((unknown,), datetime(2026, 12, 15, 15, tzinfo=UTC)) == ()


def test_RejectAmbiguousAvailabilityEvidence() -> None:
    """Fail closed when historical availability has neither one proof nor one explicit gap."""

    technical = Captures()[0]

    with pytest.raises(ValueError, match="availability_gap"):
        replace(technical, first_available_at=None, first_availability_proof=None, availability_gap=None)

    with pytest.raises(ValueError, match="requires a first_available_at"):
        replace(technical, first_available_at=None, availability_gap="Unknown")

    with pytest.raises(ValueError, match="between publication and acquisition"):
        replace(technical, first_available_at=datetime(2022, 1, 20, 14, 58, tzinfo=UTC))

    with pytest.raises(ValueError, match="availability_gap belongs only"):
        replace(technical, availability_gap="Conflicting gap")


InvalidChange = Callable[[DisclosureCapture], DisclosureCapture]
INVALID_CHANGES: tuple[tuple[InvalidChange, str], ...] = (
    (lambda row: replace(row, source_url="https://disclosures.example.test/event?EventId=other"), "EventId"),
    (lambda row: replace(row, message_code="03247682"), "message_code"),
    (lambda row: replace(row, published_timezone="UTC"), "Europe/Moscow"),
    (lambda row: replace(row, published_at=datetime(2022, 1, 20, 17, 59, tzinfo=UTC)), "Moscow"),
    (lambda row: replace(row, acquired_at=datetime(2022, 1, 20, 14, 58, tzinfo=UTC)), "not precede"),
    (lambda row: replace(row, http_status=True), "successful"),
    (lambda row: replace(row, content_type="application/json"), "HTML"),
    (lambda row: replace(row, label="no_message_found"), "supported"),
    (lambda row: replace(row, label="fulfilled"), "payment_category"),
    (lambda row: replace(row, label="fulfilled", payment_category="coupon", completion_percent=99), "100 percent"),
    (lambda row: replace(row, payment_category="coupon", completion_percent=100), "only to fulfilled"),
    (lambda row: replace(row, redistribution="raw-body"), "links and hashes"),
    (lambda row: replace(
        row, issuer_identifiers=(("inn", "0000000000"), ("inn", "1111111111")),
    ), "unique"),
)


@pytest.mark.parametrize(("change", "message"), INVALID_CHANGES)
def test_RejectAmbiguousCapture(change: InvalidChange, message: str) -> None:
    """Fail before emitting a manifest when identity, clocks, response or rights are ambiguous."""

    with pytest.raises(ValueError, match=message):
        change(Captures()[0])


def test_RejectDuplicateAndRawResponseEvidence() -> None:
    """Catch copied error pages and keep externally retained bytes required for every record."""

    technical, default = Captures()

    with pytest.raises(ValueError, match="body_sha256"):
        BuildManifest((technical, replace(default, body=technical.body)))

    with pytest.raises(ValueError, match="response bytes"):
        replace(technical, body=b"")


def test_CorrectionRequiresDistinctPublicLink() -> None:
    """Represent a correction as a new record linked to, never overwriting, its predecessor."""

    technical = Captures()[0]
    correction = replace(
        technical,
        source_url="https://disclosures.example.test/event?EventId=technical-correction",
        event_id="technical-correction",
        message_code="3247683",
        published_at=datetime(2022, 1, 20, 18, 30, tzinfo=MSK),
        first_available_at=datetime(2022, 1, 20, 15, 30, tzinfo=UTC),
        first_availability_proof="Synthetic correction publication index timestamp.",
        body=b"<synthetic-correction>",
        supersedes_url=technical.source_url,
    )
    manifest = json.loads(BuildManifest((technical, correction)))

    assert manifest["records"][1]["supersedes_url"] == technical.source_url

    with pytest.raises(ValueError, match="itself"):
        replace(technical, supersedes_url=technical.source_url)

    with pytest.raises(ValueError, match="included predecessor"):
        BuildManifest((correction,))

    with pytest.raises(ValueError, match="economic obligation scope"):
        BuildManifest((technical, replace(correction, economic_issuer="another-family")))

    with pytest.raises(ValueError, match="economic obligation scope"):
        BuildManifest((technical, replace(correction, obligation_id="another-obligation")))

    with pytest.raises(ValueError, match="published after"):
        BuildManifest((technical, replace(
            correction, published_at=datetime(2022, 1, 20, 17, 0, tzinfo=MSK),
        )))

    competing = replace(
        correction,
        source_url="https://disclosures.example.test/event?EventId=another-correction",
        event_id="another-correction",
        message_code="3247684",
        published_at=datetime(2022, 1, 20, 19, 0, tzinfo=MSK),
        first_available_at=datetime(2022, 1, 20, 16, 0, tzinfo=UTC),
        body=b"<another-synthetic-correction>",
    )

    with pytest.raises(ValueError, match="multiple corrections"):
        BuildManifest((technical, correction, competing))


def test_FulfilledControlRequiresAffirmativeCompletion() -> None:
    """Represent a non-event control with its issuer-filed payment fact, never with absence."""

    technical = Captures()[0]
    fulfilled = replace(
        technical,
        source_url="https://disclosures.example.test/event?EventId=fulfilled-control",
        event_id="fulfilled-control",
        message_code="3351136",
        body=b"<synthetic-fulfilled-obligation>",
        label="fulfilled",
        payment_category="coupon",
        completion_percent=100,
    )
    record = json.loads(BuildManifest((fulfilled,)))["records"][0]

    assert (record["label"], record["payment_category"], record["completion_percent"]) == (
        "fulfilled", "coupon", 100,
    )
