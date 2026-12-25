"""Deterministic disclosure-source policy for bond enrichment.

The registry is packaged with the client and can be replayed without a search
service.  This module performs no HTTP requests.  It routes explicit issuer,
filing, offering and venue metadata to reviewed source policies, then requires
an injected reader or a user-supplied official file.  An ISIN prefix or broker
country flag is deliberately insufficient to select a disclosure regime.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import Final, cast

BOND_SOURCE_REGISTER_VERSION: Final = 1
_REGISTER_RESOURCE = "data/bond-source-register-v1.json"
_KEY = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)+\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_JURISDICTIONS = frozenset({"RU", "US", "EEA", "UK"})


def _Text(value: object, label: str) -> str:
    """Require stable non-blank text without normalizing registry evidence."""

    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(character in value for character in ("\0", "\r", "\n"))
    ):
        raise ValueError(f"{label} must be present")

    return value


def _TupleOfText(value: object, label: str) -> tuple[str, ...]:
    """Require a nonempty immutable sequence after decoding JSON arrays."""

    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a nonempty array")

    result = tuple(_Text(item, label) for item in value)

    if len(set(result)) != len(result):
        raise ValueError(f"{label} values must be unique")

    return result


def _OptionalTupleOfText(value: object, label: str) -> tuple[str, ...]:
    """Decode an optional string set while retaining JSON array semantics."""

    if not isinstance(value, list):
        raise TypeError(f"{label} must be an array")

    result = tuple(_Text(item, label) for item in value)

    if len(set(result)) != len(result):
        raise ValueError(f"{label} values must be unique")

    return result


def _Date(value: object, label: str) -> date:
    """Decode one ISO calendar date without accepting an instant."""

    if not isinstance(value, str):
        raise TypeError(f"{label} must be an ISO date")

    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{label} must be an ISO date") from error


def _UniqueObject(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON object keys before they can overwrite policy."""

    result: dict[str, object] = {}

    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")

        result[key] = value

    return result


class AuthorityClass(StrEnum):
    """Publisher role without treating a vendor as a public authority."""

    OFFICIAL_AUTHORITY = "official_authority"
    ISSUER = "issuer"
    PRIMARY_VENUE = "primary_venue"
    VENDOR = "vendor"


class AccessMode(StrEnum):
    """Reviewed acquisition permission for the current policy edition."""

    AUTOMATED = "automated"
    MANUAL_ONLY = "manual_only"
    RESTRICTED = "restricted"


class OfferingRoute(StrEnum):
    """Whether the supplied metadata describes public or exempt placement."""

    PUBLIC = "public"
    EXEMPT = "exempt"
    UNKNOWN = "unknown"


class RouteOutcome(StrEnum):
    """A routing result that never turns unavailable terms into negative facts."""

    READY = "ready"
    MANUAL_REQUIRED = "manual_required"
    RESTRICTED = "restricted"
    EXEMPT_OFFERING = "exempt_offering"
    MISSING_PUBLIC_FILING = "missing_public_filing"
    UNAVAILABLE_JURISDICTION = "unavailable_jurisdiction"
    POLICY_EXPIRED = "policy_expired"


@dataclass(frozen=True, slots=True)
class SourcePolicy:
    """One reviewed publication channel and its acquisition restrictions."""

    key: str
    jurisdiction: str
    authority_class: AuthorityClass
    publisher: str
    official_url: str
    document_classes: tuple[str, ...]
    exemption_routes: tuple[str, ...]
    applicable_rule: str
    rule_version: str
    lookup_keys: tuple[str, ...]
    available_history: str
    languages: tuple[str, ...]
    formats: tuple[str, ...]
    revision_workflow: str
    access_mode: AccessMode
    automated_constraints: tuple[str, ...]
    attribution: str
    retention: str
    replay: str
    redistribution: str
    manual_import_allowed: bool
    redistributable_content: bool
    reviewed_on: date
    review_before: date
    owner: str
    fallback_order: int
    example_identifiers: tuple[str, ...]

    def __post_init__(self) -> None:
        """Reject ambiguous, expired-at-publication or unsafe source policy."""

        if not isinstance(self.key, str) or _KEY.fullmatch(self.key) is None:
            raise ValueError("source key must be a stable dotted identifier")

        if self.jurisdiction not in _JURISDICTIONS:
            raise ValueError("source jurisdiction is not supported by this register")

        if not isinstance(self.authority_class, AuthorityClass) or not isinstance(self.access_mode, AccessMode):
            raise TypeError("source authority and access mode must be declared")

        for value, label in (
            (self.publisher, "publisher"),
            (self.applicable_rule, "applicable rule"),
            (self.rule_version, "rule version"),
            (self.available_history, "available history"),
            (self.revision_workflow, "revision workflow"),
            (self.attribution, "attribution"),
            (self.retention, "retention policy"),
            (self.replay, "replay policy"),
            (self.redistribution, "redistribution policy"),
            (self.owner, "policy owner"),
        ):
            _Text(value, label)

        if not self.official_url.startswith("https://"):
            raise ValueError("official source URL must use HTTPS")

        sequences = (
            (self.document_classes, "document classes"),
            (self.lookup_keys, "lookup keys"),
            (self.languages, "languages"),
            (self.formats, "formats"),
            (self.example_identifiers, "example identifiers"),
        )

        for values, label in sequences:
            if not isinstance(values, tuple) or not values:
                raise ValueError(f"{label} must be a nonempty immutable tuple")

            for value in values:
                _Text(value, label)

            if len(set(values)) != len(values):
                raise ValueError(f"{label} must be unique")

        if not isinstance(self.exemption_routes, tuple):
            raise TypeError("exemption routes must be immutable")

        for exemption in self.exemption_routes:
            _Text(exemption, "exemption route")

        if len(set(self.exemption_routes)) != len(self.exemption_routes):
            raise ValueError("exemption routes must be unique")

        if not isinstance(self.automated_constraints, tuple):
            raise TypeError("automated constraints must be immutable")

        for constraint in self.automated_constraints:
            _Text(constraint, "automated constraint")

        if self.access_mode is AccessMode.AUTOMATED and not self.automated_constraints:
            raise ValueError("automated access requires explicit constraints")

        if self.access_mode is not AccessMode.AUTOMATED and self.automated_constraints:
            raise ValueError("non-automated sources cannot carry executable access constraints")

        if not isinstance(self.manual_import_allowed, bool) or not isinstance(self.redistributable_content, bool):
            raise TypeError("manual import and redistribution flags must be explicit")

        if self.redistributable_content and self.access_mode is AccessMode.RESTRICTED:
            raise ValueError("restricted content cannot enter redistributable fixtures")

        if type(self.reviewed_on) is not date or type(self.review_before) is not date:
            raise TypeError("source policy review boundaries must be calendar dates")

        if self.review_before <= self.reviewed_on:
            raise ValueError("source policy review deadline must follow its review date")

        if isinstance(self.fallback_order, bool) or not isinstance(self.fallback_order, int) or self.fallback_order < 1:
            raise ValueError("fallback order must be a positive integer")


@dataclass(frozen=True, slots=True)
class SourceRegister:
    """A versioned immutable source register packaged with the client."""

    schema_version: int
    reviewed_on: date
    owner: str
    sources: tuple[SourcePolicy, ...]

    def __post_init__(self) -> None:
        """Validate version, unique keys and deterministic fallback ordering."""

        if type(self.schema_version) is not int or self.schema_version != BOND_SOURCE_REGISTER_VERSION:
            raise ValueError("unsupported bond source register version")

        if type(self.reviewed_on) is not date:
            raise TypeError("register review must be a calendar date")

        _Text(self.owner, "register owner")

        if not isinstance(self.sources, tuple) or not self.sources or any(
            not isinstance(item, SourcePolicy) for item in self.sources
        ):
            raise TypeError("source register requires immutable typed policies")

        keys = tuple(item.key for item in self.sources)

        if len(set(keys)) != len(keys):
            raise ValueError("source policy keys must be unique")

        orders: set[tuple[str, int]] = set()

        for source in self.sources:
            key = source.jurisdiction, source.fallback_order

            if key in orders:
                raise ValueError("fallback order must be unique within each jurisdiction")

            orders.add(key)

            if source.reviewed_on > self.reviewed_on:
                raise ValueError("source policy review cannot follow the register review")

    def ByKey(self, key: str) -> SourcePolicy:
        """Return one exact source key or fail without fuzzy matching."""

        for source in self.sources:
            if source.key == key:
                return source

        raise KeyError(key)


@dataclass(frozen=True, slots=True, kw_only=True)
class DisclosureContext:
    """Explicit routing evidence; convenience country guesses are non-authoritative."""

    issuer_jurisdiction: str | None = None
    filing_jurisdiction: str | None = None
    offering_jurisdiction: str | None = None
    venue_jurisdictions: tuple[str, ...] = ()
    offering_route: OfferingRoute = OfferingRoute.UNKNOWN
    exemption: str | None = None
    admission_route: str | None = None
    public_filing_available: bool | None = None
    official_file_supplied: bool = False
    isin: str | None = None
    broker_country_flag: str | None = None

    def __post_init__(self) -> None:
        """Validate metadata while refusing to derive a regime from convenience fields."""

        for value, label in (
            (self.issuer_jurisdiction, "issuer jurisdiction"),
            (self.filing_jurisdiction, "filing jurisdiction"),
            (self.offering_jurisdiction, "offering jurisdiction"),
            (self.exemption, "offering exemption"),
            (self.admission_route, "admission route"),
            (self.isin, "ISIN"),
            (self.broker_country_flag, "broker country flag"),
        ):
            if value is not None:
                _Text(value, label)

        if not isinstance(self.venue_jurisdictions, tuple):
            raise TypeError("venue jurisdictions must be immutable")

        for jurisdiction in self.venue_jurisdictions:
            _Text(jurisdiction, "venue jurisdiction")

        if len(set(self.venue_jurisdictions)) != len(self.venue_jurisdictions):
            raise ValueError("venue jurisdictions must be unique")

        if not isinstance(self.offering_route, OfferingRoute):
            raise TypeError("offering route must be declared")

        if self.offering_route is OfferingRoute.EXEMPT and self.exemption is None:
            raise ValueError("an exempt offering requires its named exemption")

        if self.offering_route is not OfferingRoute.EXEMPT and self.exemption is not None:
            raise ValueError("only an exempt offering can carry an exemption")

        if self.public_filing_available is not None and not isinstance(self.public_filing_available, bool):
            raise TypeError("public filing availability must be explicit")

        if not isinstance(self.official_file_supplied, bool):
            raise TypeError("official file flag must be explicit")


@dataclass(frozen=True, slots=True)
class RouteResult:
    """Selected policies plus an explicit incomplete or restricted outcome."""

    outcome: RouteOutcome
    jurisdictions: tuple[str, ...]
    sources: tuple[SourcePolicy, ...]
    offering_route: OfferingRoute
    exemption: str | None
    admission_route: str | None
    reason: str

    def __post_init__(self) -> None:
        """Keep every routing result typed, immutable and explained."""

        if not isinstance(self.outcome, RouteOutcome):
            raise TypeError("route outcome must be declared")

        if not isinstance(self.offering_route, OfferingRoute):
            raise TypeError("route offering type must be declared")

        if not isinstance(self.jurisdictions, tuple) or not isinstance(self.sources, tuple):
            raise TypeError("route results must be immutable")

        if any(not isinstance(item, str) or item not in _JURISDICTIONS for item in self.jurisdictions):
            raise ValueError("route jurisdictions must be supported explicit codes")

        if any(not isinstance(item, SourcePolicy) for item in self.sources):
            raise TypeError("route sources must contain source policies")

        if self.exemption is not None:
            _Text(self.exemption, "route exemption")

        if self.admission_route is not None:
            _Text(self.admission_route, "route admission")

        _Text(self.reason, "route reason")


@dataclass(frozen=True, slots=True)
class ImportedOfficialDocument:
    """Receipt for a local official file; content remains outside the package."""

    source_key: str
    filename: str
    content_hash: str
    size_bytes: int

    def __post_init__(self) -> None:
        """Validate a portable metadata-only import receipt."""

        _Text(self.source_key, "source key")
        _Text(self.filename, "filename")

        if _SHA256.fullmatch(self.content_hash) is None:
            raise ValueError("document receipt requires a lowercase SHA-256")

        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int) or self.size_bytes < 1:
            raise ValueError("official document must contain bytes")


def _SourceFromObject(value: object) -> SourcePolicy:
    """Decode one exact source-policy object and reject future silent fields."""

    if not isinstance(value, dict):
        raise TypeError("source policy must be an object")

    required = {
        "key", "jurisdiction", "authority_class", "publisher", "official_url", "document_classes",
        "exemption_routes",
        "applicable_rule", "rule_version", "lookup_keys", "available_history", "languages", "formats",
        "revision_workflow", "access_mode", "automated_constraints", "attribution", "retention", "replay",
        "redistribution", "manual_import_allowed", "redistributable_content", "reviewed_on", "review_before",
        "owner", "fallback_order", "example_identifiers",
    }

    if set(value) != required:
        raise ValueError("source policy fields do not match schema version 1")

    return SourcePolicy(
        key=_Text(value["key"], "source key"),
        jurisdiction=_Text(value["jurisdiction"], "jurisdiction"),
        authority_class=AuthorityClass(value["authority_class"]),
        publisher=_Text(value["publisher"], "publisher"),
        official_url=_Text(value["official_url"], "official URL"),
        document_classes=_TupleOfText(value["document_classes"], "document class"),
        exemption_routes=_OptionalTupleOfText(value["exemption_routes"], "exemption route"),
        applicable_rule=_Text(value["applicable_rule"], "applicable rule"),
        rule_version=_Text(value["rule_version"], "rule version"),
        lookup_keys=_TupleOfText(value["lookup_keys"], "lookup key"),
        available_history=_Text(value["available_history"], "available history"),
        languages=_TupleOfText(value["languages"], "language"),
        formats=_TupleOfText(value["formats"], "format"),
        revision_workflow=_Text(value["revision_workflow"], "revision workflow"),
        access_mode=AccessMode(value["access_mode"]),
        automated_constraints=_OptionalTupleOfText(value["automated_constraints"], "automated constraint"),
        attribution=_Text(value["attribution"], "attribution"),
        retention=_Text(value["retention"], "retention policy"),
        replay=_Text(value["replay"], "replay policy"),
        redistribution=_Text(value["redistribution"], "redistribution policy"),
        manual_import_allowed=cast(bool, value["manual_import_allowed"]),
        redistributable_content=cast(bool, value["redistributable_content"]),
        reviewed_on=_Date(value["reviewed_on"], "reviewed date"),
        review_before=_Date(value["review_before"], "review deadline"),
        owner=_Text(value["owner"], "policy owner"),
        fallback_order=cast(int, value["fallback_order"]),
        example_identifiers=_TupleOfText(value["example_identifiers"], "example identifier"),
    )


def LoadBondSourceRegister(payload: str | None = None) -> SourceRegister:
    """Load and validate the packaged register or explicit UTF-8 JSON text."""

    if payload is None:
        payload = files("tksbrokerapi").joinpath(_REGISTER_RESOURCE).read_text(encoding="utf-8")

    if not isinstance(payload, str):
        raise TypeError("bond source register payload must be text")

    try:
        raw = json.loads(payload, object_pairs_hook=_UniqueObject)
    except json.JSONDecodeError as error:
        raise ValueError("bond source register is not valid JSON") from error

    if not isinstance(raw, dict) or set(raw) != {"schema_version", "reviewed_on", "owner", "sources"}:
        raise ValueError("register fields do not match schema version 1")

    if not isinstance(raw["sources"], list):
        raise TypeError("register sources must be an array")

    return SourceRegister(
        schema_version=cast(int, raw["schema_version"]),
        reviewed_on=_Date(raw["reviewed_on"], "register review date"),
        owner=_Text(raw["owner"], "register owner"),
        sources=tuple(_SourceFromObject(item) for item in raw["sources"]),
    )


def RouteBondDisclosures(
    register: SourceRegister,
    context: DisclosureContext,
    *,
    as_of: date,
) -> RouteResult:
    """Route explicit metadata without ISIN-prefix or broker-country inference."""

    if not isinstance(register, SourceRegister) or not isinstance(context, DisclosureContext):
        raise TypeError("routing requires a source register and disclosure context")

    if type(as_of) is not date:
        raise TypeError("routing cutoff must be a calendar date")

    explicit = (
        context.filing_jurisdiction,
        context.offering_jurisdiction,
        *context.venue_jurisdictions,
    )
    jurisdictions = tuple(dict.fromkeys(item for item in explicit if item in _JURISDICTIONS))

    if not jurisdictions:
        return RouteResult(
            RouteOutcome.UNAVAILABLE_JURISDICTION,
            (),
            (),
            context.offering_route,
            context.exemption,
            context.admission_route,
            "filing, offering or venue metadata does not establish a supported disclosure regime",
        )

    selected = tuple(sorted(
        (source for source in register.sources if source.jurisdiction in jurisdictions),
        key=lambda source: (jurisdictions.index(source.jurisdiction), source.fallback_order, source.key),
    ))

    if any(source.review_before < as_of for source in selected):
        return RouteResult(
            RouteOutcome.POLICY_EXPIRED,
            jurisdictions,
            (),
            context.offering_route,
            context.exemption,
            context.admission_route,
            "at least one applicable source policy requires review before routing",
        )

    if context.offering_route is OfferingRoute.EXEMPT:
        notices = tuple(source for source in selected if context.exemption in source.exemption_routes)
        return RouteResult(
            RouteOutcome.EXEMPT_OFFERING,
            jurisdictions,
            notices,
            context.offering_route,
            context.exemption,
            context.admission_route,
            "an exempt route may expose a notice but does not establish public final terms",
        )

    if context.public_filing_available is False and not context.official_file_supplied:
        return RouteResult(
            RouteOutcome.MISSING_PUBLIC_FILING,
            jurisdictions,
            (),
            context.offering_route,
            context.exemption,
            context.admission_route,
            "no public filing or user-supplied official document is available",
        )

    if not selected:
        return RouteResult(
            RouteOutcome.UNAVAILABLE_JURISDICTION,
            jurisdictions,
            (),
            context.offering_route,
            context.exemption,
            context.admission_route,
            "the register has no source policy for the supplied jurisdictions",
        )

    if all(source.access_mode is AccessMode.RESTRICTED for source in selected):
        outcome = RouteOutcome.RESTRICTED
        reason = "all applicable channels restrict automated acquisition"
    elif any(source.access_mode is AccessMode.MANUAL_ONLY for source in selected):
        outcome = RouteOutcome.MANUAL_REQUIRED
        reason = "at least one applicable source requires documented manual import"
    else:
        outcome = RouteOutcome.READY
        reason = "applicable source policies permit deterministic automated acquisition"

    return RouteResult(
        outcome,
        jurisdictions,
        selected,
        context.offering_route,
        context.exemption,
        context.admission_route,
        reason,
    )


def ReadAutomatedSource(
    source: SourcePolicy,
    reader: Callable[[SourcePolicy], bytes],
    *,
    as_of: date,
) -> bytes:
    """Invoke an injected reader only for a current explicitly automated policy."""

    if not isinstance(source, SourcePolicy) or not callable(reader):
        raise TypeError("automated reading requires a source policy and reader")

    if type(as_of) is not date:
        raise TypeError("automated read cutoff must be a calendar date")

    if source.review_before < as_of:
        raise PermissionError("source policy review has expired")

    if source.access_mode is not AccessMode.AUTOMATED:
        raise PermissionError("source policy does not permit automated reading")

    content = reader(source)

    if not isinstance(content, bytes) or not content:
        raise ValueError("source reader must return nonempty bytes")

    return content


def ImportOfficialBondDocument(
    source: SourcePolicy,
    path: str | Path,
    *,
    expected_sha256: str,
) -> ImportedOfficialDocument:
    """Validate a user-supplied official file and retain only its local receipt."""

    if not isinstance(source, SourcePolicy):
        raise TypeError("manual import requires a source policy")

    if not source.manual_import_allowed:
        raise PermissionError("source policy does not permit manual import")

    if not isinstance(expected_sha256, str) or _SHA256.fullmatch(expected_sha256) is None:
        raise ValueError("expected digest must be a lowercase SHA-256")

    document = Path(path)

    if document.is_symlink() or not document.is_file():
        raise ValueError("official document must be a regular local file")

    digest_builder = sha256()
    size = 0

    with document.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest_builder.update(chunk)
            size += len(chunk)

    digest = digest_builder.hexdigest()

    if digest != expected_sha256:
        raise ValueError("official document digest does not match")

    return ImportedOfficialDocument(source.key, document.name, digest, size)


def RenderBondSourceMatrix(register: SourceRegister) -> str:
    """Render the reviewed English matrix directly from the packaged register."""

    if not isinstance(register, SourceRegister):
        raise TypeError("source matrix requires a validated register")

    rows = [
        "| Key | Jurisdiction | Role | Documents | Access | Rule / edition | Review before | Owner |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for source in register.sources:
        documents = ", ".join(source.document_classes)
        label = source.applicable_rule.replace("|", "\\|")
        edition = source.rule_version.replace("|", "\\|")
        rule = f"[{label}]({source.official_url}) · {edition}"
        rows.append(
            f"| `{source.key}` | {source.jurisdiction} | {source.authority_class.value} | "
            f"{documents} | {source.access_mode.value} | {rule} | {source.review_before.isoformat()} | "
            f"{source.owner} |"
        )

    return "\n".join(rows) + "\n"


def SourceRegisterAsJSON(register: SourceRegister) -> str:
    """Return canonical metadata for audit tools without source acquisition."""

    if not isinstance(register, SourceRegister):
        raise TypeError("expected a validated source register")

    def SourceObject(source: SourcePolicy) -> Mapping[str, object]:
        """Convert one immutable policy to its versioned JSON representation."""

        return {
            "key": source.key,
            "jurisdiction": source.jurisdiction,
            "authority_class": source.authority_class.value,
            "publisher": source.publisher,
            "official_url": source.official_url,
            "document_classes": list(source.document_classes),
            "exemption_routes": list(source.exemption_routes),
            "applicable_rule": source.applicable_rule,
            "rule_version": source.rule_version,
            "lookup_keys": list(source.lookup_keys),
            "available_history": source.available_history,
            "languages": list(source.languages),
            "formats": list(source.formats),
            "revision_workflow": source.revision_workflow,
            "access_mode": source.access_mode.value,
            "automated_constraints": list(source.automated_constraints),
            "attribution": source.attribution,
            "retention": source.retention,
            "replay": source.replay,
            "redistribution": source.redistribution,
            "manual_import_allowed": source.manual_import_allowed,
            "redistributable_content": source.redistributable_content,
            "reviewed_on": source.reviewed_on.isoformat(),
            "review_before": source.review_before.isoformat(),
            "owner": source.owner,
            "fallback_order": source.fallback_order,
            "example_identifiers": list(source.example_identifiers),
        }

    document: Mapping[str, object] = {
        "schema_version": register.schema_version,
        "reviewed_on": register.reviewed_on.isoformat(),
        "owner": register.owner,
        "sources": [SourceObject(source) for source in register.sources],
    }

    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
