"""Verify cross-platform manifest diagnostics without defining a tolerance."""

import json
import math
import sys
from hashlib import sha256

import pytest

from research.bond_risk import compare
from research.bond_risk.compare import Compare


def _Manifest(value: float) -> bytes:
    """Build the retained path from the #393 cross-platform observation."""

    rows = [{"coefficients": [0.0] * 7} for _ in range(6)]
    rows[5]["coefficients"][6] = value

    return json.dumps(rows, sort_keys=True, allow_nan=False).encode()


def test_OneUlpDifferenceIsReportedExactly():
    """Preserve both values and show the observed Windows/Linux binary64 distance."""

    left = -0.26311027654256697
    right = math.nextafter(left, -math.inf)
    report = Compare(_Manifest(left), _Manifest(right))
    difference, = report["numeric_differences"]
    assert difference == {
        "path": "$[5].coefficients[6]",
        "left": left,
        "right": right,
        "left_hex": "-0x1.0d6cc7c3f7a53p-2",
        "right_hex": "-0x1.0d6cc7c3f7a54p-2",
        "ulp_distance": 1,
    }
    assert not report["byte_identical"]


def test_ExactDigestsDoNotNormalizeEquivalentJson():
    """Keep provenance byte-exact while comparing parsed values separately."""

    left, right = b'{"rows":[1,2]}\n', b'{ "rows" : [1, 2] }\r\n'
    report = Compare(left, right)
    assert report == {
        "left_sha256": sha256(left).hexdigest(),
        "right_sha256": sha256(right).hexdigest(),
        "byte_identical": False,
        "numeric_differences": [],
    }


@pytest.mark.parametrize(("left", "right", "error"), [
    (b'{"a":1}', b'{"b":1}', ValueError),
    (b'[1]', b'[1,2]', ValueError),
    (b'{"a":1}', b'{"a":1.0}', TypeError),
    (b'{"a":"x"}', b'{"a":"y"}', ValueError),
])
def test_StructureTypesAndNonnumericValuesMustMatch(left, right, error):
    """Do not turn unrelated artifact drift into a numeric diagnostic."""

    with pytest.raises(error):
        Compare(left, right)


@pytest.mark.parametrize("payload", [b'NaN', b'Infinity', b'-Infinity', b'1e400'])
def test_NonfiniteNumbersAreRejected(payload):
    """Reject values that have no finite binary64 ULP interpretation."""

    with pytest.raises(ValueError, match="finite|constant"):
        Compare(payload, payload)


def test_DuplicateFieldsAreRejected():
    """Prevent a parser from silently selecting one of two claimed values."""

    with pytest.raises(ValueError, match="Duplicate"):
        Compare(b'{"score":1,"score":2}', b'{"score":1,"score":2}')


def test_SignedZeroRetainsItsBinaryRepresentation():
    """Treat adjacent signed zeros as distinct evidence without calling either acceptable."""

    difference, = Compare(b'-0.0', b'0.0')["numeric_differences"]
    assert difference["left_hex"] == "-0x0.0p+0"
    assert difference["right_hex"] == "0x0.0p+0"
    assert difference["ulp_distance"] == 1


@pytest.mark.parametrize(("left", "right"), [
    (1.0, math.nextafter(1.0, math.inf)),
    (-1.0, math.nextafter(-1.0, -math.inf)),
    (sys.float_info.min, math.nextafter(sys.float_info.min, 0.0)),
    (math.ulp(0.0), math.nextafter(math.ulp(0.0), math.inf)),
])
def test_AdjacentBinary64ValuesHaveOneUlpDistance(left, right):
    """Measure adjacent normal and subnormal values without defining acceptance."""

    difference, = Compare(json.dumps(left).encode(), json.dumps(right).encode())["numeric_differences"]
    assert difference["ulp_distance"] == 1


def test_CommandPrintsAJsonDiagnostic(tmp_path, monkeypatch, capsys):
    """Make the comparison reproducible from two retained files."""

    left = tmp_path / "left.json"
    right = tmp_path / "right.json"
    left.write_bytes(_Manifest(0.5))
    right.write_bytes(_Manifest(math.nextafter(0.5, math.inf)))
    monkeypatch.setattr(sys, "argv", ["compare", str(left), str(right)])
    compare.Main()
    report = json.loads(capsys.readouterr().out)
    assert report["numeric_differences"][0]["ulp_distance"] == 1
    assert report["left_sha256"] == sha256(left.read_bytes()).hexdigest()
