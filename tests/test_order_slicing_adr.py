"""Verify the proposed order-slicing decision and its executable examples."""

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ADR_ROOT = ROOT / "docs" / "adr"

if not ADR_ROOT.is_dir():
    ADR_ROOT = Path(__file__).with_name("_adr")

ADR = ADR_ROOT / "0012-order-slicing-policy.md"
FIXTURE = Path(__file__).with_name("fixtures") / "order_slicing_policy.json"


def _Children(case: dict[str, Any]) -> list[int]:
    """Apply only the three approved sizing examples, without modeling execution."""

    target = case["target_lots"]
    capacity = case["capacity_lots"]
    mode = case.get("mode")

    if not case["split"]:
        return [target]

    if mode == "MAX":
        return [capacity] * (target // capacity) + ([target % capacity] if target % capacity else [])

    if mode == "FIXED":
        fixed = case["lots_per_order"]
        return [fixed] * (target // fixed) + ([target % fixed] if target % fixed else [])

    count = (target + capacity - 1) // capacity
    smallest, extra = divmod(target, count)

    return [smallest + 1] * extra + [smallest] * (count - extra)


def test_ProposedDecisionIsIndexed() -> None:
    """Keep the new proposal discoverable without marking it accepted."""

    text = ADR.read_text(encoding="utf-8")
    index = (ADR_ROOT / "README.md").read_text(encoding="utf-8")

    assert text.startswith("# ADR 0012") and "**Proposed**" in text
    assert (
        "| [0012](0012-order-slicing-policy.md) | Plan sequential order slices under one execution policy | Proposed |"
        in index
    )
    assert "exact `FIXED` sizing" in text and "`max_order_amount`" in text


def test_SizingExamplesUseWholeTargetExactlyOnce() -> None:
    """Recalculate BALANCED, MAX and FIXED fixture children in whole lots."""

    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert document["schema"] == "order-slicing-policy-fixture/v1"

    for case in document["cases"]:
        children = case.get("expected_children")

        if children is None:
            continue

        assert children == _Children(case), case["name"]
        assert all(type(child) is int and child > 0 for child in children), case["name"]
        assert sum(children) == case["target_lots"], case["name"]


def test_ZeroWriteControlsAreExplicit() -> None:
    """Require every invalid or unprovable policy fixture to stop before dispatch."""

    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    stopped = [case for case in cases if "expected_stop" in case]
    zero_write = [case for case in stopped if case["expected_writes"] == 0]

    assert {case["name"] for case in zero_write} == {
        "fixed-capacity-does-not-shrink",
        "split-disabled-rejects-mode",
        "market-rejects-time-in-force",
        "whole-series-atomicity-rejected",
        "weekend-fok-rejected",
        "derivative-fok-rejected",
        "strict-amount-needs-provider-proof",
        "replacement-missing-time-in-force-evidence",
        "protection-failure-freezes-series",
    }
    assert {case["side"] for case in zero_write} == {"buy", "sell"}
    ambiguous, = [case for case in stopped if case["name"] == "ambiguous-write-freezes-series"]
    assert ambiguous["expected_writes"] == 1
    assert ambiguous["expected_reserved_lots"] == ambiguous["capacity_lots"]


def test_TimeInForceExamplesSeparateOmissionFromRestrictions() -> None:
    """Keep default DAY, valid child FAK/FOK and invalid combinations distinct."""

    cases = {case["name"]: case for case in json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]}

    assert cases["omitted-options-unsplit-day"]["time_in_force"] is None
    assert cases["omitted-options-unsplit-day"]["expected_time_in_force"] == "DAY"
    assert cases["limit-fak-child"]["expected_time_in_force"] == "FAK"
    assert cases["limit-fok-regular-share-child"]["expected_time_in_force"] == "FOK"
    assert cases["weekend-fok-rejected"]["expected_writes"] == 0
    assert cases["derivative-fok-rejected"]["expected_writes"] == 0
    assert cases["replacement-missing-time-in-force-evidence"]["expected_writes"] == 0


def test_MarketAndTerminalProgressExamplesAreExplicit() -> None:
    """Record valid market opt-in and terminal partial-fill progress without inference."""

    cases = {case["name"]: case for case in json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]}
    market = cases["voluntary-market-balanced"]
    terminal = cases["terminal-partial-fill-and-cancel"]

    assert market["order_kind"] == "market" and market["time_in_force"] is None
    assert market["expected_children"] == _Children(market)
    assert terminal["expected_confirmed_lots"] + terminal["expected_remaining_lots"] == terminal["target_lots"]
    assert terminal["expected_confirmed_lots"] + terminal["expected_cancelled_lots"] == terminal["capacity_lots"]
    assert terminal["expected_writes"] == 1


def test_CapabilityAndStateBoundariesAreRecorded() -> None:
    """Prevent a later edit from dropping fail-closed provider and process limits."""

    text = ADR.read_text(encoding="utf-8")

    for required in (
        "## Capability matrix",
        "Missing, stale, contradictory or schema-only evidence is `UNKNOWN`",
        "Derivative / either side",
        "Weekend trading",
        "## Series transitions",
        "maximum additional lots still fillable",
        "## State lifetime",
        "A fresh process starts idle",
        "no persistence adapter",
        "request and response fixtures separately",
        "3eaf23a25f598fe483c913184acdbd9132bc68d2",
    ):
        assert required in text
