"""Verify lossless, provider-scoped projections across all machine-readable profiles."""

import csv
import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from enum import StrEnum
from io import StringIO
from types import MappingProxyType
from xml.etree import ElementTree

import pytest

from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)

PROFILES = ("json", "yaml", "xml", "csv")
ACCOUNT = "9007199254740993"
AMOUNT = "100000000.000000001"
TIMESTAMP = "2026-12-13T21:15:00.123456Z"


class Status(StrEnum):
    """Provide an enum whose stable wire value differs from its member name."""

    CONFIRMED = "booked"


def Data():
    """Model a reusable, immutable query result with fees of different certainty."""

    return MappingProxyType({
        "account_id": ACCOUNT,
        "amount": Decimal(AMOUNT),
        "status": Status.CONFIRMED,
        "as_of": datetime(2026, 12, 14, 0, 15, 0, 123456, tzinfo=timezone(timedelta(hours=3))),
        "fees": (Decimal("0.00"), None),
        "sequence": int(ACCOUNT),
        "label": '=1+2, "text" & <tag>\nnext',
        "rows": (MappingProxyType({"id": "00021", "enabled": True}),),
    })


@pytest.mark.parametrize("profile", PROFILES)
def test_StableRoundTrip(profile):
    """Preserve precision, scale, explicit unknowns and opaque identities."""

    extensions = {"t-invest": {"amount": "local", "nested": {"version": 92}}}
    text = SerializeProjection("portfolio", Data(), extensions=extensions, format=profile)
    decoded = DeserializeProjection(text, format=profile)
    fields = decoded["data"]
    assert decoded["version"] == 1 and decoded["name"] == "portfolio", "Envelope changed"
    assert fields["account_id"] == ACCOUNT and fields["sequence"] == int(ACCOUNT), "Identifier lost digits"
    assert fields["amount"].as_tuple() == Decimal(AMOUNT).as_tuple(), "Financial precision changed"
    assert fields["fees"][0].as_tuple() == Decimal("0.00").as_tuple(), "Zero fee lost its scale"
    assert fields["fees"][1] is None and "tax" not in fields, "Absent, unresolved and zero must remain distinct"
    assert fields["as_of"] == Data()["as_of"] and fields["as_of"].tzinfo is UTC, "Timestamp was not normalized"
    assert fields["status"] == "booked" and fields["label"] == Data()["label"], "Text changed"
    assert fields["rows"] == [{"id": "00021", "enabled": True}], "Nested row changed"
    assert decoded["extensions"] == extensions, "Provider-specific data escaped its namespace"
    assert SerializeProjection("portfolio", fields, extensions=extensions, format=profile) == text, "Unstable wire bytes"


@pytest.mark.parametrize("profile", PROFILES)
def test_IndependentReader(profile):
    """Check each output before the library decoder can mask an encoding error."""

    text = SerializeProjection("portfolio", Data(), format=profile)

    if profile == "csv":
        rows = list(csv.DictReader(StringIO(text)))
        fields = {row["key"]: json.loads(row["json"]) for row in rows if row["section"] == "data"}
        assert rows[0] == {"section": "projection", "key": "version", "json": "1"}, "Missing table version"

    elif profile == "xml":
        root = ElementTree.fromstring(text)
        fields = {row.attrib["key"]: json.loads(row.text) for row in root.findall("data")}
        assert root.attrib == {"name": "portfolio", "version": "1"}, "Missing XML metadata"

    else:
        body = text.splitlines()[1] if profile == "yaml" else text
        fields = json.loads(body)["data"]

    assert fields["account_id"] == ACCOUNT, "The account identifier became a number"
    assert fields["amount"] == {"$decimal": AMOUNT}, "A binary number replaced a decimal string"
    assert fields["fees"] == [{"$decimal": "0.00"}, None], "Unresolved fee became zero"
    assert fields["as_of"] == {"$utc": TIMESTAMP}, "An offset leaked into the UTC wire contract"
    assert fields["sequence"] == {"$integer": ACCOUNT}, "Large integer exceeds JavaScript precision"


@pytest.mark.parametrize("profile", PROFILES)
def test_CanonicalOrderAndContext(profile):
    """Keep output independent of mapping insertion order and ambient Decimal settings."""

    fields = {"z": Decimal("1.23456789012345E-20"), "a": Decimal("-0.000"), "literal": TIMESTAMP}
    expected = SerializeProjection("fees", fields, format=profile)

    with localcontext() as context:
        context.prec = 2
        context.capitals = 0
        actual = SerializeProjection("fees", dict(reversed(fields.items())), format=profile)

    assert expected == actual, "Formatting depends on the active decimal context"
    assert DeserializeProjection(actual, format=profile)["data"]["literal"] == TIMESTAMP, "A string changed type"


@pytest.mark.parametrize("value", [1.01, float("nan"), Decimal("Infinity"), Decimal("NaN"), datetime(2026, 1, 1),
                                   {"$decimal": "1.20"}, {1: "not a field"}, object()])
def test_RejectUnsupportedValues(value):
    """Prevent implicit float conversions, forged tags and ambiguous timestamps."""

    with pytest.raises((TypeError, ValueError)):
        SerializeProjection("portfolio", {"value": value})


@pytest.mark.parametrize("extensions", [{"": {}}, {"Invalid provider": {}}, {"provider": "text"},
                                        {"provider": {"$utc": TIMESTAMP}}, []])
def test_RejectBrokenNamespaces(extensions):
    """Reject provider extensions without their own validated mapping."""

    with pytest.raises(ValueError):
        SerializeProjection("portfolio", {}, extensions=extensions)


@pytest.mark.parametrize("field", [
    '{"$unknown":"1"}', '{"$utc":"2026-01-01"}', '{"$decimal":"NaN"}', '{"$decimal":"1.0","extra":0}',
    '{"$decimal":1}', '{"$integer":"12"}', '{"$integer":"0009007199254740993"}', '{"nested":1,"nested":2}',
    '100000000.000000001', '9007199254740993', 'NaN',
])
def test_RejectInvalidWireFields(field):
    """Fail closed on duplicate fields, noncanonical tags and imprecise unquoted numbers."""

    wire = '{"version":1,"name":"fees","extensions":{},"data":{"fee":' + field + '}}'

    with pytest.raises(ValueError):
        DeserializeProjection(wire)


@pytest.mark.parametrize(("profile", "text"), [
    ("json", '{"version":true,"name":"fees","data":{},"extensions":{}}'),
    ("json", '{"version":1,"name":"fees","data":{},"extensions":{},"sidecar":{}}'),
    ("json", '{"version":1,"name":"fees","data":{},"extensions":{"broker":{"$decimal":"1"}}}'),
    ("yaml", "---\n!!python/object:example {}\n...\n"),
    ("yaml", "---\n{data: &anchor [*anchor]}\n...\n"),
    ("xml", '<!DOCTYPE x [<!ENTITY nested "text">]><projection name="fees" version="1"/>'),
    ("xml", '<projection name="fees" version="1"><data key="a"><field/></data></projection>'),
    ("xml", '<projection name="fees" version="1"><data key="a">0</data><data key="a">1</data></projection>'),
    ("csv", 'section,key,json\nprojection,version,1\nprojection,name,"""fees"""\ndata,a,0\ndata,a,1\n'),
    ("csv", 'section,key,json\nprojection,version,1\n'),
])
def test_RejectUnexpectedStructures(profile, text):
    """Avoid arbitrary object construction, unknown envelopes and duplicate rows."""

    with pytest.raises(ValueError):
        DeserializeProjection(text, format=profile)


@pytest.mark.parametrize("profile", PROFILES)
def test_RejectUnknownVersions(profile):
    """Require a reader that understands the envelope before consuming any data."""

    text = SerializeProjection("portfolio", {}, format=profile)
    future = text.replace("1", "2")

    with pytest.raises(ValueError):
        DeserializeProjection(future, format=profile)


@pytest.mark.parametrize("profile", PROFILES)
def test_UnicodeInterchange(profile):
    """Keep non-BMP characters intact and escape line separators for YAML and XML readers."""

    label = "price \U0001f680\u0085\u2028\u2029\ufffe"
    text = SerializeProjection("instruments", {"label": label}, format=profile)
    assert "\U0001f680" in text and "\u0085" not in text, "A second reader could split the symbol or line"
    assert DeserializeProjection(text, format=profile)["data"]["label"] == label, "Unicode label changed"


def test_LimitDepth():
    """Reject recursive input before producing partial output."""

    fields = {}
    fields["self"] = fields

    with pytest.raises(ValueError, match="nesting"):
        SerializeProjection("fees", fields)


def test_InvalidTableField():
    """Do not allow a user-controlled column name to become a spreadsheet formula."""

    with pytest.raises(ValueError, match="data"):
        SerializeProjection("fees", {"=bad": 1}, format="csv")


def test_TableFieldSize():
    """Avoid producing a table that the standard reader cannot consume."""

    with pytest.raises(ValueError, match="CSV field size"):
        SerializeProjection("fees", {"field": "x" * csv.field_size_limit()}, format="csv")


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("fields", [{"label": "marker"}, {"nested": {"marker": 1}}])
def test_RejectLoneSurrogates(profile, fields):
    """Reject escaped invalid Unicode in scalar values and nested keys before re-export."""

    text = SerializeProjection("instruments", fields, format=profile)

    for fragment in (r"\ud800", r"\udfff"):
        with pytest.raises(ValueError):
            DeserializeProjection(text.replace("marker", fragment), format=profile)

    paired = DeserializeProjection(text.replace("marker", r"\ud83d\ude80"), format=profile)
    assert "🚀" in SerializeProjection("instruments", paired["data"], format=profile), "A valid surrogate pair changed"


def test_RejectTimestampOutsideUtcRange():
    """Report out-of-range UTC conversions through the codec validation contract."""

    stamp = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1)))

    with pytest.raises(ValueError, match="UTC range"):
        SerializeProjection("fees", {"time": stamp})

    text = SerializeProjection("fees", {"time": datetime(1, 1, 1, tzinfo=UTC)})

    with pytest.raises(ValueError, match="UTC range"):
        DeserializeProjection(text.replace("Z", "+01:00"))
