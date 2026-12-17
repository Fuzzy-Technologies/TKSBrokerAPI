"""Verify offline comparison semantics with fixed samples and no numerical dependencies."""

import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("compare_analytics.py")
Compare = runpy.run_path(str(SCRIPT))["Compare"]


def Report() -> dict:
    """Provide deterministic samples without starting the opt-in benchmark."""

    return {
        "source_sha256": "original", "runner_sha256": "runner", "fixture_sha256": "bars",
        "python": "3.14.10", "host": "Linux x86_64", "packages": {"numpy": "2.3.5"},
        "jit": True, "numpy_log_target": "AVX2", "thread_settings": {"OPENBLAS_NUM_THREADS": "1"},
        "rows": 120, "repeats": 2,
        "measurements": {
            "LogReturns": {
                "elapsed_ns": [20, 25], "median_ns": 22.5, "peak_bytes": 64,
                "reference": {"value": 0.125}, "sha256": "result",
            },
        },
        "observations": {"constant/hurst": {"calls": {"dfa": 1}}},
    }


def test_CompareTimingAndMemoryIndependently():
    """Allow slower measurements and disclose a behavioral change outside timed calls."""

    candidate = Report()
    candidate["source_sha256"] = "modified"
    candidate["measurements"]["LogReturns"].update(elapsed_ns=[35, 25], median_ns=30, peak_bytes=48)
    candidate["observations"]["constant/hurst"]["calls"]["dfa"] = 0
    result = Compare(Report(), candidate)
    assert "| LogReturns | identical | +7.5 | -16 |" in result, "The delta must subtract the old value from the new one"
    assert "constant/hurst" in result, "Identical values can still come from a different dispatch path"


@pytest.mark.parametrize("field", ["fixture_sha256", "runner_sha256", "numpy_log_target", "thread_settings", "jit"])
def test_RefuseDifferentContext(field):
    """A changed SIMD path or fixture cannot be compared as a pure code change."""

    candidate = Report()
    candidate[field] = "different"

    with pytest.raises(ValueError, match=field):
        Compare(Report(), candidate)


@pytest.mark.parametrize(("field", "value"), [
    pytest.param("reference", {"value": 0.126}, id="reference-only"),
    pytest.param("sha256", "different", id="digest-only"),
])
def test_ChangedValuesHideDeltas(field, value):
    """Suppress both deltas when either the numeric reference or the result digest changes alone."""

    candidate = Report()
    candidate["measurements"]["LogReturns"][field] = value
    assert "| LogReturns | changed | — | — |" in Compare(Report(), candidate), f"Changed {field} must hide both deltas"


@pytest.mark.parametrize("field", ["elapsed_ns", "median_ns", "peak_bytes"])
def test_RejectInvalidSample(field):
    """A truncated report must fail before producing any timing claims."""

    candidate = Report()
    candidate["measurements"]["LogReturns"][field] = [20] if field == "elapsed_ns" else -1

    with pytest.raises(ValueError, match="Invalid"):
        Compare(Report(), candidate)


def test_IncompleteFileExitsWithDiagnostic(tmp_path, monkeypatch, capsys):
    """Report a missing workload without a partial table or traceback."""

    first, second = tmp_path / "before.json", tmp_path / "after.json"
    first.write_text(json.dumps(Report()), encoding="utf-8")
    second.write_text(json.dumps({**Report(), "measurements": {}}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(first), str(second)])

    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    output = capsys.readouterr()
    assert exc.value.code == 2 and "Workload sets" in output.err, "The CLI must identify incompatible reports"
    assert not output.out, "An incomplete result must not produce a comparison table"
