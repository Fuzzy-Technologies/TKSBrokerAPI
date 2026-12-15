"""Compare TradeRoutines from trusted source trees without broker access.

Use the dependencies of the selected checkout. Run this same script with
each Python interpreter. CHECKOUT contains the tksbrokerapi directory.

    python -I -B tools/analytics_baseline.py --source CHECKOUT
    python -I -B tools/analytics_baseline.py --source CHECKOUT --json > old.json
    python -I -B tools/analytics_baseline.py --source CHANGED --json > new.json
    python -I -B tools/compare_analytics.py old.json new.json

The fixture has 120 five-minute UTC bars, a repeated price pattern, a trend
and one outlier. Measure log returns, Hampel filtering (window 5), Bollinger
bands (length 5), PSAR and three chaos estimators directly and via dispatch.
All other parameters use the target's defaults.

Each workload has one untimed warm-up, seven timed calls by default and a
separate tracemalloc peak in bytes. Native allocations can escape tracing.
Keep JIT, thread counts and hardware fixed. Even on the same host, NumPy's
CPU dispatch for log can change the final bit of a return. Preserve the
exact hashes and record the selected target. Compare fixture_sha256 and each
measurement's sha256 before comparing median_ns and peak_bytes. The hashes
include every output value, label and dtype. Review observations separately
for model calls on 24 constants, index handling, offsets ±5 and PSAR prefix
changes. These are observations of existing behavior. No timing gates apply.
"""

import argparse
import hashlib
import importlib
import json
import os
import platform
import statistics
import sys
import time
import tracemalloc
import warnings
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from importlib.metadata import version
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import numba
import numpy as np
import pandas as pd

ROWS = 120
MODELS = {"hurst": "FastHurst", "dfa": "FastDfa", "sampen": "FastSampEn"}


def LoadRoutines(source: Path) -> tuple[ModuleType, str]:
    """Load the selected tree and reject accidental imports from site-packages."""

    expected = (source / "tksbrokerapi/TradeRoutines.py").resolve(strict=True)
    sys.path.insert(0, str(source.resolve()))
    routines = importlib.import_module("tksbrokerapi.TradeRoutines")

    if not routines.__file__ or Path(routines.__file__).resolve() != expected:
        raise RuntimeError("The imported TradeRoutines module differs from the requested source")

    return routines, hashlib.sha256(expected.read_bytes()).hexdigest()


def Candles() -> pd.DataFrame:
    """Build 120 UTC bars with exact binary prices, trend breaks and one outlier."""

    ticks = np.arange(ROWS)
    close = 100.0 + ((ticks * 7) % 31 - 15) / 16 + (ticks // 24) / 8
    close[60] += 8
    index = pd.date_range("2026-01-05 09:00", periods=ROWS, freq="5min", tz="UTC", name="bar")

    return pd.DataFrame({"high": close + 0.5, "low": close - 0.5, "close": close}, index=index)


def Fingerprint(values: object) -> str:
    """Hash the complete JSON value sequence, independent of timing and memory."""

    encoded = json.dumps(values, allow_nan=False, sort_keys=True, separators=(",", ":"))

    return hashlib.sha256(encoded.encode()).hexdigest()


def Reference(result: object) -> dict:
    """Retain exact scalar results or labelled rows with explicit missing cells."""

    if isinstance(result, (pd.Series, pd.DataFrame)):
        frame = result.to_frame() if isinstance(result, pd.Series) else result

        return {
            "index": type(frame.index).__name__,
            "name": frame.index.name,
            "labels": [str(label) for label in frame.index],
            "columns": [str(label) for label in frame.columns],
            "dtypes": [str(dtype) for dtype in frame.dtypes],
            "rows": frame.astype(object).where(frame.notna(), None).values.tolist(),
        }

    if isinstance(result, (int, float, np.floating)):
        return {"value": float(result)}

    raise TypeError("Expected an analytical scalar, Series or DataFrame")


def Measure(call: Callable[[], object], repeats: int) -> dict:
    """Separate one warm-up, repeated wall-clock samples and one traced invocation."""

    reference = Reference(call())
    elapsed_ns = []

    for _ in range(repeats):
        start = time.perf_counter_ns()
        result = call()
        elapsed_ns.append(time.perf_counter_ns() - start)
        del result

    tracemalloc.start()

    try:
        result = call()
        peak_bytes = tracemalloc.get_traced_memory()[1]

    finally:
        tracemalloc.stop()

    if Reference(result) != reference:
        raise RuntimeError("Repeated calls on identical inputs produced different outputs")

    return {
        "elapsed_ns": elapsed_ns,
        "median_ns": statistics.median(elapsed_ns),
        "peak_bytes": peak_bytes,
        "sha256": Fingerprint(reference),
        "reference": reference,
    }


def Dispatch(routines: ModuleType, model: str) -> dict:
    """Observe model calls and warnings separately from all timed operations."""

    constant = np.ones(24)

    with ExitStack() as stack, warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        spies = {
            key: stack.enter_context(patch.object(routines, name, wraps=getattr(routines, name)))
            for key, name in MODELS.items()
        }
        value = routines.ChaosMeasure(constant, model=model)

    return {
        "value": str(float(value)),
        "calls": {key: spy.call_count for key, spy in spies.items()},
        "warnings": [str(item.message) for item in captured],
    }


def Indicators(indicator: Callable, *series: pd.Series) -> dict:
    """Compare labels and numeric values, then isolate both exposed shift boundaries."""

    base = indicator(*series)
    arrays = indicator(*(item.to_numpy() for item in series))
    labels = pd.Index(np.arange(len(base)) * 3 + 7, name="source_id")
    labelled = indicator(*(item.set_axis(labels) for item in series))
    changes = {
        "source_index": base.index.identical(series[0].index),
        "nonconsecutive_index": labelled.index.identical(labels),
        "array_index": type(arrays.index).__name__,
        "same_values": np.array_equal(base.to_numpy(), arrays.to_numpy(), equal_nan=True),
    }

    for offset in (-5, 5):
        shifted = indicator(*series, offset=offset)
        edge = shifted.iloc[:offset] if offset > 0 else shifted.iloc[offset:]
        changes[f"offset {offset:+d}"] = {
            "source_index": shifted.index.identical(series[0].index),
            "matches_shift": np.array_equal(shifted.to_numpy(), base.shift(offset).to_numpy(), equal_nan=True),
            "nonmissing_edge_cells": int(edge.notna().sum().sum()),
        }

    return changes


def TailProbe(routines: ModuleType, falling: bool) -> dict:
    """Change only the last low, or its mirrored high, and capture the unchanged input prefix."""

    high = np.array([11., 12., 13., 14.])
    low = np.array([9., 10., 11., 10.])

    if falling:
        high, low = 20 - low, 20 - high

    column = "short" if falling else "long"
    first = routines.FastPSAR(high, low)
    short = routines.FastPSAR(high[:2], low[:2])

    if falling:
        high[-1] = 15.

    else:
        low[-1] = 5.

    second = routines.FastPSAR(high, low)

    return {
        "prefix_equal": first.iloc[:3].equals(second.iloc[:3]),
        "bar_1": [float(first[column].iloc[1]), float(second[column].iloc[1])],
        "two_bars": Reference(short)["rows"],
    }


def NumpyLogTarget() -> str:
    """Report the actual float64 log kernel where NumPy exposes its SIMD selection."""

    inspect = getattr(getattr(np.lib, "introspect", None), "opt_func_info", None)

    if inspect is None:
        return "unreported"

    functions = inspect(func_name="^log$", signature="float64")

    return functions.get("log", {}).get("dd", {}).get("current", "unreported")


def Run(source: Path, repeats: int) -> dict:
    """Record the runtime, data, timings, complete outputs and independent semantic probes."""

    routines, digest = LoadRoutines(source)
    bars = Candles()
    prices = bars["close"].to_numpy()
    jobs: dict[str, Callable[[], object]] = {
        "LogReturns": partial(routines.LogReturns, bars["close"]),
        "HampelFilter": partial(routines.HampelFilter, bars["close"], window=5),
        "FastBBands": partial(routines.FastBBands, bars["close"], length=5),
        "FastPSAR": partial(routines.FastPSAR, bars["high"], bars["low"]),
    }

    for model, function in MODELS.items():
        jobs[function] = partial(getattr(routines, function), prices)
        jobs[f"ChaosMeasure/{model}"] = partial(routines.ChaosMeasure, prices, model=model)

    return {
        "source_sha256": digest,
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "fixture_sha256": Fingerprint(bars.values.tolist()),
        "python": platform.python_version(),
        "host": f"{platform.system()} {platform.machine()}",
        "jit": not bool(vars(numba.config)["DISABLE_JIT"]),
        "numpy_log_target": NumpyLogTarget(),
        "thread_settings": {
            key: os.environ.get(key)
            for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMBA_NUM_THREADS")
        },
        "packages": {key: version(key) for key in ("numpy", "pandas", "numba", "llvmlite", "scipy", "fuzzyroutines")},
        "rows": ROWS,
        "repeats": repeats,
        "measurements": {key: Measure(call, repeats) for key, call in jobs.items()},
        "observations": {
            "FastBBands": Indicators(routines.FastBBands, bars["close"]),
            "FastPSAR": Indicators(routines.FastPSAR, bars["high"], bars["low"]),
            "PSAR long": TailProbe(routines, False),
            "PSAR short": TailProbe(routines, True),
            **{f"constant/{name}": Dispatch(routines, name) for name in (*MODELS, "unknown")},
        },
    }


def PrintMarkdown(report: dict) -> None:
    """Print a concise issue-ready table without writing artifacts to the target tree."""

    print("## Analytical baseline\n")

    for key, value in report.items():
        if key not in ("measurements", "observations"):
            print(f"- {key} `{value}`")

    print("\n| Workload | Median µs | Min–max µs | Traced peak B | Value or SHA-256 prefix |")
    print("| --- | ---: | ---: | ---: | --- |")

    for key, row in report["measurements"].items():
        times = row["elapsed_ns"]
        limits = f"{min(times) / 1000:.2f}–{max(times) / 1000:.2f}"
        value = row["reference"].get("value", row["sha256"][:16])
        print(f"| {key} | {row['median_ns'] / 1000:.2f} | {limits} | {row['peak_bytes']} | {value} |")

    print("\n### Observations\n")

    for name, result in report["observations"].items():
        print(f"- {name} `{json.dumps(result, allow_nan=False)}`")


def Main() -> None:
    """Run the opt-in benchmark and emit Markdown or a complete JSON reference."""

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1], help="Target source tree")
    parser.add_argument("--repeats", type=int, default=7, help="Timed calls per workload")
    parser.add_argument("--json", action="store_true", help="Include each sample, value and index label")
    args = parser.parse_args()

    if args.repeats < 1 or tracemalloc.is_tracing():
        parser.error("Use positive repeats and disable external tracemalloc instrumentation")

    report = Run(args.source, args.repeats)

    if args.json:
        print(json.dumps(report, allow_nan=False, indent=2))

    else:
        PrintMarkdown(report)


if __name__ == "__main__":
    Main()
