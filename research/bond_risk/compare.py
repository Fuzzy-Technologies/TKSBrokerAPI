"""Compare two #393 manifests without normalizing their numeric evidence."""

import json
import math
import struct
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from typing import TypedDict, cast


class NumericDifference(TypedDict):
    """One exact binary64 difference at the same manifest path."""

    path: str
    left: float
    right: float
    left_hex: str
    right_hex: str
    ulp_distance: int


class Comparison(TypedDict):
    """Diagnostic provenance and numeric differences, never an acceptance result."""

    left_sha256: str
    right_sha256: str
    byte_identical: bool
    numeric_differences: list[NumericDifference]


def _Pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate fields before one value can silently replace another."""

    result: dict[str, object] = {}

    for key, value in items:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key}")

        result[key] = value

    return result


def _Float(value: str) -> float:
    """Decode only finite binary64 values."""

    result = float(value)

    if not math.isfinite(result):
        raise ValueError("Manifest numbers must be finite binary64 values")

    return result


def _Constant(value: str) -> object:
    """Reject non-standard JSON constants such as NaN and Infinity."""

    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _Load(payload: bytes) -> object:
    """Parse one UTF-8 manifest without accepting ambiguous numeric input."""

    try:
        text = payload.decode("utf-8")

    except UnicodeDecodeError as error:
        raise ValueError("Manifest must be UTF-8 JSON") from error

    try:
        return json.loads(text, object_pairs_hook=_Pairs, parse_float=_Float, parse_constant=_Constant)

    except json.JSONDecodeError as error:
        raise ValueError("Manifest must be valid JSON") from error


def _Path(parent: str, key: str | int) -> str:
    """Render deterministic paths matching the retained issue evidence."""

    if isinstance(key, int):
        return f"{parent}[{key}]"

    if key.isidentifier():
        return f"{parent}.{key}"

    return f"{parent}[{json.dumps(key, ensure_ascii=False)}]"


def _OrderedBits(value: float) -> int:
    """Map binary64 bits to monotonic integers, retaining signed zero."""

    bits = int.from_bytes(struct.pack(">d", value), byteorder="big")

    return (~bits & ((1 << 64) - 1)) if bits >> 63 else bits | (1 << 63)


def _Difference(path: str, left: float, right: float) -> NumericDifference:
    """Describe a numeric difference without converting it into a tolerance."""

    return {
        "path": path,
        "left": left,
        "right": right,
        "left_hex": left.hex(),
        "right_hex": right.hex(),
        "ulp_distance": abs(_OrderedBits(left) - _OrderedBits(right)),
    }


def _Compare(left: object, right: object, path: str, differences: list[NumericDifference]) -> None:
    """Require equal structure and nonnumeric values, recording only float differences."""

    if type(left) is not type(right):
        raise TypeError(f"Manifest types differ at {path}")

    if isinstance(left, dict):
        left_mapping = cast(dict[str, object], left)
        right_mapping = cast(dict[str, object], right)

        if left_mapping.keys() != right_mapping.keys():
            raise ValueError(f"Manifest fields differ at {path}")

        for key in left_mapping:
            _Compare(left_mapping[key], right_mapping[key], _Path(path, key), differences)

        return

    if isinstance(left, list):
        left_items = cast(list[object], left)
        right_items = cast(list[object], right)

        if len(left_items) != len(right_items):
            raise ValueError(f"Manifest lengths differ at {path}")

        for index, (left_item, right_item) in enumerate(zip(left_items, right_items, strict=True)):
            _Compare(left_item, right_item, _Path(path, index), differences)

        return

    if isinstance(left, float):
        right_float = cast(float, right)

        if struct.pack(">d", left) != struct.pack(">d", right_float):
            differences.append(_Difference(path, left, right_float))

        return

    if left != right:
        raise ValueError(f"Manifest values differ at {path}")


def Compare(left: bytes, right: bytes) -> Comparison:
    """Compare exact artifacts and parsed values without declaring acceptance."""

    differences: list[NumericDifference] = []
    _Compare(_Load(left), _Load(right), "$", differences)

    return {
        "left_sha256": sha256(left).hexdigest(),
        "right_sha256": sha256(right).hexdigest(),
        "byte_identical": left == right,
        "numeric_differences": differences,
    }


def Main() -> None:
    """Print an exact diagnostic report for two retained manifest files."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path, help="First retained manifest JSON file")
    parser.add_argument("right", type=Path, help="Second retained manifest JSON file")
    args = parser.parse_args()
    report = Compare(args.left.read_bytes(), args.right.read_bytes())
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    Main()
