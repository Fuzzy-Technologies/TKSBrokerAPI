"""Compare two local analytics_baseline.py JSON reports without rerunning benchmarks.

    python -I -B tools/compare_analytics.py old.json new.json

Use the same hardware and runner for both measurements. Deltas are candidate
minus baseline. A negative delta means less time or less traced memory. Output
changes suppress the corresponding deltas. There is no performance threshold.
"""

import argparse
import json
import statistics
from pathlib import Path

MATCH_FIELDS = (
    "runner_sha256", "fixture_sha256", "rows", "repeats", "python", "packages",
    "host", "jit", "numpy_log_target", "thread_settings",
)


def CheckSample(row: dict, repeats: int) -> None:
    """Reject missing samples and inconsistent summaries before reporting any deltas."""

    times = row["elapsed_ns"]

    if not times or len(times) != repeats or any(type(t) is not int or t < 0 for t in times):
        raise ValueError("Invalid timing samples")

    if row["median_ns"] != statistics.median(times) or type(row["peak_bytes"]) is not int or row["peak_bytes"] < 0:
        raise ValueError("Invalid timing or memory summary")


def Compare(before: dict, after: dict) -> str:
    """Render a paired Markdown table for matching inputs and report changed semantic probes."""

    differences = [key for key in MATCH_FIELDS if before[key] != after[key]]

    if differences:
        raise ValueError(f"Incompatible measurements ({', '.join(differences)})")

    old, new = before["measurements"], after["measurements"]

    if not old or old.keys() != new.keys():
        raise ValueError("Workload sets must match")

    lines = [
        "## Analytical comparison",
        "",
        f"Baseline `{before['source_sha256']}` · Candidate `{after['source_sha256']}`",
        "",
        "| Workload | Output | Median delta (ns) | Traced peak delta (B) |",
        "| --- | --- | ---: | ---: |",
    ]

    for name, previous in old.items():
        current = new[name]
        CheckSample(previous, before["repeats"])
        CheckSample(current, after["repeats"])

        if previous["sha256"] != current["sha256"] or previous["reference"] != current["reference"]:
            lines.append(f"| {name} | changed | — | — |")
            continue

        elapsed = current["median_ns"] - previous["median_ns"]
        peak = current["peak_bytes"] - previous["peak_bytes"]
        lines.append(f"| {name} | identical | {elapsed:+} | {peak:+} |")

    probes, candidate = before["observations"], after["observations"]
    changed = [key for key in sorted(probes.keys() | candidate.keys()) if probes.get(key) != candidate.get(key)]
    lines.extend(["", "Changed observations · " + (", ".join(changed) or "none")])

    return "\n".join(lines)


def Main() -> None:
    """Read two complete reports and fail with a concise diagnostic if either cannot be compared."""

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()

    try:
        before = json.loads(args.baseline.read_text(encoding="utf-8"))
        after = json.loads(args.candidate.read_text(encoding="utf-8"))
        print(Compare(before, after))

    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(f"Cannot compare analytical reports. {error}")


if __name__ == "__main__":
    Main()
