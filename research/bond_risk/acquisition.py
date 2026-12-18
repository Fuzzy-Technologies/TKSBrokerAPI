"""Build attributed link-and-hash disclosure manifests without retaining source bodies."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

SCHEMA = "bond-disclosure-acquisition-v2"
MOSCOW = ZoneInfo("Europe/Moscow")
LABELS = {"technical_default", "default", "fulfilled"}
IDENTIFIERS = {"inn", "ogrn", "issuer_code"}
REDISTRIBUTION = "link-hash-only"


def _Text(value: object, field: str) -> str:
    """Require canonical nonempty text without silently trimming evidence."""

    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{field} must be canonical nonempty text")

    return value


def _URL(value: object, field: str) -> str:
    """Accept one public HTTPS URL with no credentials or client-side fragment."""

    value = _Text(value, field)
    parsed = urlsplit(value)

    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError(f"{field} must be a public HTTPS URL without credentials or a fragment")

    return value


def _Instant(value: object, field: str) -> datetime:
    """Detach one built-in timezone instant at exact microsecond precision."""

    if type(value) is not datetime or type(value.tzinfo) not in (timezone, ZoneInfo):
        raise ValueError(f"{field} requires an exact datetime with a built-in timezone")

    instant = value.astimezone(UTC)
    canonical = datetime.fromisoformat(instant.isoformat()).replace(fold=0)

    if instant != canonical:
        raise ValueError(f"{field} must be exact at microsecond precision")

    return instant


@dataclass(frozen=True, slots=True, kw_only=True)
class DisclosureCapture:
    """One factual outcome dated by the Moscow calendar of its publication source."""

    source_url: str
    event_id: str
    message_code: str
    reporting_entity: str
    economic_issuer: str
    issuer_identifiers: tuple[tuple[str, str], ...]
    isin: str
    issue_registration_number: str
    obligation_id: str
    event_date: date
    published_at: datetime
    published_timezone: str
    first_available_at: datetime | None
    first_availability_proof: str | None
    availability_gap: str | None
    acquired_at: datetime
    http_status: int
    content_type: str
    body: bytes
    parser_version: str
    label: str
    source_terms_url: str
    access_note: str
    redistribution: str = REDISTRIBUTION
    supersedes_url: str | None = None
    payment_category: str | None = None
    completion_percent: int | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous identity, clocks, transport evidence and redistribution terms."""

        source_url = _URL(self.source_url, "source_url")
        event_id = _Text(self.event_id, "event_id")
        query = [value for key, value in parse_qsl(urlsplit(source_url).query, keep_blank_values=True) if key == "EventId"]

        if query != [event_id]:
            raise ValueError("source_url must contain exactly the declared EventId")

        if type(self.message_code) is not str or not re.fullmatch(r"[1-9][0-9]*", self.message_code):
            raise ValueError("message_code must be a canonical positive integer string")

        for field, value in (
            ("reporting_entity", self.reporting_entity),
            ("economic_issuer", self.economic_issuer),
            ("issue_registration_number", self.issue_registration_number),
            ("obligation_id", self.obligation_id),
            ("parser_version", self.parser_version),
            ("access_note", self.access_note),
        ):
            _Text(value, field)

        if type(self.issuer_identifiers) is not tuple or not self.issuer_identifiers:
            raise ValueError("issuer_identifiers must be a nonempty immutable tuple")

        identifiers: dict[str, str] = {}

        for item in self.issuer_identifiers:
            if type(item) is not tuple or len(item) != 2:
                raise ValueError("issuer_identifiers must contain exact key/value pairs")

            key, value = item

            if key not in IDENTIFIERS or key in identifiers:
                raise ValueError("issuer identifier names must be supported and unique")

            identifiers[key] = _Text(value, f"issuer_identifiers.{key}")

        if type(self.isin) is not str or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", self.isin):
            raise ValueError("isin must be one canonical twelve-character identifier")

        if type(self.event_date) is not date or type(self.event_date) is datetime:
            raise ValueError("event_date must be an exact calendar date")

        published = _Instant(self.published_at, "published_at")
        acquired = _Instant(self.acquired_at, "acquired_at")
        published_moscow = published.astimezone(MOSCOW)

        if self.published_timezone != "Europe/Moscow":
            raise ValueError("published_timezone must explicitly identify Europe/Moscow")

        if self.published_at.utcoffset() != timedelta(hours=3) or published_moscow.replace(
            tzinfo=None,
        ) != self.published_at.replace(tzinfo=None):
            raise ValueError("published_at must preserve the Moscow publication clock")

        if self.event_date > published_moscow.date():
            raise ValueError("event_date cannot follow the Moscow publication day of a factual outcome")

        if self.acquired_at.utcoffset() != timedelta() or acquired < published:
            raise ValueError("acquired_at must be UTC and not precede publication")

        available: datetime | None = None

        if self.first_available_at is None:
            if self.first_availability_proof is not None:
                raise ValueError("first_availability_proof requires a first_available_at instant")

            _Text(self.availability_gap, "availability_gap")
        else:
            available = _Instant(self.first_available_at, "first_available_at")

            if self.first_available_at.utcoffset() != timedelta():
                raise ValueError("first_available_at must be UTC")

            if available < published or available > acquired:
                raise ValueError("first_available_at must be between publication and acquisition")

            _Text(self.first_availability_proof, "first_availability_proof")

            if self.availability_gap is not None:
                raise ValueError("availability_gap belongs only to unproven historical availability")

        if type(self.http_status) is not int or self.http_status != 200:
            raise ValueError("only a successful exact disclosure response can enter the manifest")

        if type(self.content_type) is not str or self.content_type.split(";", 1)[0].strip().lower() != "text/html":
            raise ValueError("content_type must identify an HTML disclosure response")

        if type(self.body) is not bytes or not self.body:
            raise ValueError("body must contain the exact externally retained response bytes")

        if self.label not in LABELS:
            raise ValueError("label is not a supported factual disclosure outcome")

        if self.label == "fulfilled":
            if self.payment_category is None:
                raise ValueError("fulfilled evidence requires a payment_category")

            _Text(self.payment_category, "payment_category")

            if type(self.completion_percent) is not int or self.completion_percent != 100:
                raise ValueError("fulfilled evidence requires an explicit 100 percent completion")

        elif self.payment_category is not None or self.completion_percent is not None:
            raise ValueError("payment completion fields belong only to fulfilled evidence")

        _URL(self.source_terms_url, "source_terms_url")

        if self.redistribution != REDISTRIBUTION:
            raise ValueError("the research manifest permits links and hashes only")

        if self.supersedes_url is not None:
            supersedes = _URL(self.supersedes_url, "supersedes_url")

            if supersedes == source_url:
                raise ValueError("a disclosure cannot supersede itself")

        object.__setattr__(self, "published_at", published_moscow)
        object.__setattr__(self, "acquired_at", acquired)

        if available is not None:
            object.__setattr__(self, "first_available_at", available)


def _Record(capture: DisclosureCapture) -> dict[str, object]:
    """Serialize factual metadata and a body digest, never the restricted source bytes."""

    DisclosureCapture.__post_init__(capture)
    published = capture.published_at.astimezone(MOSCOW)
    acquired = capture.acquired_at.astimezone(UTC)
    available = (
        capture.first_available_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if capture.first_available_at is not None else None
    )

    return {
        "access_note": capture.access_note,
        "acquired_at": acquired.isoformat().replace("+00:00", "Z"),
        "body_sha256": hashlib.sha256(capture.body).hexdigest(),
        "content_type": capture.content_type,
        "economic_issuer": capture.economic_issuer,
        "event_date": capture.event_date.isoformat(),
        "event_id": capture.event_id,
        "first_available_at": available,
        "first_availability_proof": capture.first_availability_proof,
        "availability_gap": capture.availability_gap,
        "http_status": capture.http_status,
        "isin": capture.isin,
        "issue_registration_number": capture.issue_registration_number,
        "issuer_identifiers": dict(sorted(capture.issuer_identifiers)),
        "label": capture.label,
        "message_code": capture.message_code,
        "obligation_id": capture.obligation_id,
        "parser_version": capture.parser_version,
        "payment_category": capture.payment_category,
        "completion_percent": capture.completion_percent,
        "published_at": published.isoformat(),
        "published_timezone": capture.published_timezone,
        "redistribution": capture.redistribution,
        "reporting_entity": capture.reporting_entity,
        "source_terms_url": capture.source_terms_url,
        "source_url": capture.source_url,
        "supersedes_url": capture.supersedes_url,
    }


def BuildManifest(captures: tuple[DisclosureCapture, ...]) -> bytes:
    """Return canonical UTF-8 metadata for independently stored disclosure responses."""

    if type(captures) is not tuple or not captures:
        raise ValueError("captures must be a nonempty immutable tuple")

    records = [_Record(capture) for capture in captures]

    for field in ("event_id", "message_code", "source_url", "body_sha256"):
        values = [record[field] for record in records]

        if len(set(values)) != len(values):
            raise ValueError(f"duplicate disclosure {field}")

    by_url = {capture.source_url: capture for capture in captures}
    corrected: set[str] = set()

    for capture in captures:
        if capture.supersedes_url is None:
            continue

        predecessor = by_url.get(capture.supersedes_url)

        if predecessor is None:
            raise ValueError("a correction requires exactly one included predecessor")

        if capture.supersedes_url in corrected:
            raise ValueError("multiple corrections claim the same predecessor")

        corrected.add(capture.supersedes_url)

        same_obligation = (
            capture.economic_issuer == predecessor.economic_issuer
            and capture.isin == predecessor.isin
            and capture.issue_registration_number == predecessor.issue_registration_number
            and capture.obligation_id == predecessor.obligation_id
            and dict(capture.issuer_identifiers) == dict(predecessor.issuer_identifiers)
        )

        if not same_obligation:
            raise ValueError("a correction and predecessor require one economic obligation scope")

        if capture.published_at.astimezone(UTC) <= predecessor.published_at.astimezone(UTC):
            raise ValueError("a correction must be published after its predecessor")

    records.sort(key=lambda item: (str(item["published_at"]), str(item["event_id"])))
    document = {"records": records, "schema": SCHEMA}

    return (json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def ManifestDigest(captures: tuple[DisclosureCapture, ...]) -> str:
    """Identify the canonical manifest independently of acquisition order."""

    return hashlib.sha256(BuildManifest(captures)).hexdigest()


def VisibleAt(captures: tuple[DisclosureCapture, ...], observed_at: datetime) -> tuple[DisclosureCapture, ...]:
    """Expose records only after publication and proven first availability."""

    cutoff = _Instant(observed_at, "observed_at")
    BuildManifest(captures)

    return tuple(
        capture for capture in sorted(captures, key=lambda item: (item.published_at, item.event_id))
        if capture.published_at.astimezone(UTC) <= cutoff
        and capture.first_available_at is not None
        and capture.first_available_at.astimezone(UTC) <= cutoff
    )
