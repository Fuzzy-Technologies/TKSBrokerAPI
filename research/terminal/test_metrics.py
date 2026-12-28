"""Offline checks for #339 raw samples, resource traces and opt-in ceilings."""

import json
from hashlib import sha256
from pathlib import Path
from typing import cast

import pytest

from research.terminal.metrics import Analyze, Main


def _Samples() -> dict[str, list[int]]:
    """Match the four raw series in the bench339 component run."""

    return {
        "cold_process_and_import": list(range(30, 0, -1)),
        "prefix": list(range(1, 1001)),
        "inline": [0] * 1000,
        "typo": [10] * 1001,
    }


def _Trace() -> list[dict[str, object]]:
    """Model shared reads, two redraws, reconnection, a context switch and exit."""

    actions = ("start", "sample", "redraw", "resize", "disconnect", "reconnect", "switch", "exit")
    reads = (0, 1, 1, 1, 1, 2, 2, 2)

    return [
        {
            "action": action,
            "elapsed_ns": index * 1000,
            "cpu_ns": index * 100,
            "rss_bytes": 1000 + 10 * index,
            "queue": int(action == "sample"),
            "handles": 4,
            "subscriptions": int(action not in ("start", "disconnect", "exit")),
            "workers": int(action not in ("start", "exit")),
            "reads": {"quotes": reads[index], "positions": int(index >= 6)},
        }
        for index, action in enumerate(actions)
    ]


def _Observed(samples: object) -> dict[str, object]:
    """Get timing statistics from a single report."""

    return cast(dict[str, object], Analyze(samples)["observed"])


def test_LocalComponents() -> None:
    """Preserve distinct populations and avoid rounding the median via float."""

    samples = _Samples()
    samples["typo"] = list(range(1001, 0, -1))
    stats = _Observed(samples)
    assert stats["cold_process_and_import_median_ns"] == "15.5", "Even sample median lost half a nanosecond"
    assert stats["cold_process_and_import_p95_ns"] == 29, "Thirty runs require rank 29"
    assert stats["typo_p95_ns"] == 951, "Nearest-rank p95 must round up"
    assert stats["typo_median_ns"] == "501", "Odd-sized median shifted"
    assert stats["inline_p95_ns"] == 0, "A measured zero was discarded"
    assert stats["prefix_count"] == 1000 and stats["prefix_max_ns"] == 1000, "Sample population changed"
    assert "first_prompt_p95_ns" not in stats, "Import and exit timing cannot proxy the visible prompt"
    assert samples["typo"][0] == 1001, "Analysis reordered the input file"
    assert Analyze(samples)["limits"] is None, "A timing gate was silently enabled"


def test_ColdHelpOutlier() -> None:
    """Keep #338's first launch independent of new processes and usable frames."""

    first = 226_238_000_000
    stats = _Observed({"first_help": [first], "cold_help": [1000] * 30, "first_frame": [300] * 30})
    assert stats["first_help_max_ns"] == first, "A slow first invocation was lost"
    assert stats["cold_help_max_ns"] == 1000, "Repeated measurements absorbed a first-run outlier"
    assert stats["first_frame_max_ns"] == 300, "Frame and process times were conflated"


def test_ExplicitBudgets() -> None:
    """Detect latency and resource regressions independently at inclusive limits."""

    samples, trace = _Samples(), _Trace()
    limits = {"typo_p95_ns": 10, "peak_subscriptions": 1, "max_reads_per_topic": 2, "total_reads": 3}
    report = Analyze(samples, trace=trace, limits=limits)
    assert report["violations"] == [], "An observation equal to the ceiling must pass"
    stats = cast(dict[str, int], report["observed"])
    assert stats["peak_rss_bytes"] == 1070 and stats["rss_change_bytes"] == 70, "RSS bytes misclassified"
    assert stats["cpu_ns"] == 700 and stats["elapsed_ns"] == 7000, "CPU time replaced session duration"

    for index in range(1, len(trace) - 1):
        trace[index]["subscriptions"] = index

    samples["typo"][-51:] = [11] * 51
    trace[2]["reads"] = {"quotes": 2, "positions": 0}
    trace[3]["reads"] = trace[4]["reads"] = trace[2]["reads"]
    report = Analyze(samples, trace=trace, limits=limits)
    assert report["violations"] == ["peak_subscriptions", "read_during_redraw", "typo_p95_ns"], (
        "Later cleanup or unchanged aggregate reads masked an injected regression"
    )


@pytest.mark.parametrize("key", ["subscriptions", "workers", "queue"])
def test_Shutdown(key: str) -> None:
    """Detect resources left after exit without requiring timing thresholds."""

    trace = _Trace()
    trace[-1][key] = 1
    assert Analyze(_Samples(), trace=trace)["violations"] == [f"remaining_{key}"], "Orphaned resource missed"


@pytest.mark.parametrize("value", [True, 1.0, -1, "1", None, float("nan")])
def test_InvalidNumbers(value: object) -> None:
    """Reject malformed timings, counts and ceilings before comparing them."""

    with pytest.raises(ValueError):
        Analyze({"cold_help": [value] * 30})

    with pytest.raises(ValueError):
        Analyze(_Samples(), limits={"prefix_p95_ns": value})

    trace = _Trace()
    trace[4]["workers"] = value

    with pytest.raises(ValueError):
        Analyze(_Samples(), trace=trace)


@pytest.mark.parametrize("samples", [
    {}, [], {"first_help": [1, 2]}, {"prefix": [1] * 1000}, {"first_prompt": [1] * 29},
    {"key_to_paint": [9] * 999}, {"inline_ms": [0] * 1000},
])
def test_MissingSamples(samples: object) -> None:
    """Decline undersampled populations, incomplete components and mislabeled units."""

    with pytest.raises(ValueError):
        Analyze(samples)


@pytest.mark.parametrize("limits", [{}, {"peak_queue": 0}, {"typo_count": 1}, {"typo_p95_ms": 10}])
def test_UnmeasuredLimits(limits: object) -> None:
    """A missing series cannot satisfy a declared budget."""

    with pytest.raises(ValueError):
        Analyze(_Samples(), limits=limits)


@pytest.mark.parametrize(("index", "key", "value"), [
    (0, "reads", {"quotes": 1}), (2, "elapsed_ns", 1), (3, "cpu_ns", 0), (3, "action", "exit"),
    (3, "reads", {"quotes": 0, "positions": 1}), (3, "reads", {"positions": 0}), (7, "action", "sample"),
])
def test_InvalidTrace(index: int, key: str, value: object) -> None:
    """Reject missing topics, counter resets and incomplete session boundaries."""

    trace = _Trace()
    trace[index][key] = value

    with pytest.raises(ValueError):
        Analyze(_Samples(), trace=trace)


def test_Command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Check machine-readable output, status codes, duplicate keys and input hashes."""

    raw, trace, limits = (tmp_path / name for name in ("samples.json", "trace.json", "limits.json"))
    raw.write_text(json.dumps(_Samples()), encoding="utf-8")
    trace.write_text(json.dumps(_Trace()), encoding="utf-8")
    args = [str(raw), "--trace", str(trace)]
    assert Main(args) == 0, "A valid observation failed"
    report = json.loads(capsys.readouterr().out)
    assert report["sha256"]["samples"] == sha256(raw.read_bytes()).hexdigest(), "Mismatched raw evidence"

    args += ["--limits", str(limits)]
    limits.write_text('{"total_reads": 2}', encoding="utf-8")
    assert Main(args) == 1, "An extra provider read escaped the budget"
    assert json.loads(capsys.readouterr().out)["violations"] == ["total_reads"], "Wrong ceiling reported"

    for document in ('{"total_reads": 2, "total_reads": 3}', "null", "[]", "{"):
        limits.write_text(document, encoding="utf-8")
        assert Main(args) == 2, "Ambiguous or invalid input received a verdict"
        assert not capsys.readouterr().out, "A malformed input produced a report"


def test_TraceCompleteness() -> None:
    """A missing field or zero duration makes the session unsuitable for comparison."""

    with pytest.raises(ValueError):
        Analyze(_Samples(), trace=[])

    trace = _Trace()
    del trace[1]["rss_bytes"]

    with pytest.raises(ValueError):
        Analyze(_Samples(), trace=trace)

    trace = _Trace()

    for item in trace:
        item["elapsed_ns"] = 0

    with pytest.raises(ValueError):
        Analyze(_Samples(), trace=trace)
