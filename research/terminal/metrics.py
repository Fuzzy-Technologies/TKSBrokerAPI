"""Summarize offline terminal samples and evaluate only caller-supplied budgets."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

_COMPONENTS = {"cold_process_and_import", "prefix", "inline", "typo"}
_STARTS = {"cold_process_and_import", "cold_help", "first_prompt", "first_frame"}
_INTERACTIONS = {"prefix", "inline", "typo", "key_to_paint", "cancellation", "quote_age", "resubscription"}
_GAUGES = {"subscriptions", "workers", "queue", "handles", "rss_bytes"}
_COUNTERS = {"elapsed_ns", "cpu_ns"}
_ACTIONS = {"start", "sample", "redraw", "resize", "switch", "disconnect", "reconnect", "exit"}


def _Object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys before a later value can hide a counter or a limit."""

    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate key in measurement or budget")

    return dict(pairs)


def _Count(value: object) -> int:
    """Require nonnegative integer observations, including a measured zero."""

    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative integer")

    return value


def _Timings(samples: object) -> dict[str, int | str]:
    """Return exact median strings, nearest-rank p95 and maxima in nanoseconds."""

    if type(samples) is not dict or not samples or samples.keys() - (_STARTS | _INTERACTIONS | {"first_help"}):
        raise ValueError("Unknown or missing timing series")

    if _COMPONENTS.intersection(samples) and not _COMPONENTS.issubset(samples):
        raise ValueError("Incomplete bench339 component measurements")

    stats: dict[str, int | str] = {}

    for name, series in samples.items():
        minimum = 1 if name == "first_help" else 30 if name in _STARTS else 1000

        if type(series) is not list or len(series) < minimum or (name == "first_help" and len(series) != 1):
            raise ValueError(f"Incorrect sample count for {name}")

        ordered = sorted(_Count(item) for item in series)
        size = len(ordered)
        middle = ordered[(size - 1) // 2] + ordered[size // 2]
        stats[f"{name}_count"] = size
        stats[f"{name}_median_ns"] = str(middle // 2) + (".5" if middle % 2 else "")
        stats[f"{name}_p95_ns"] = ordered[(95 * size - 1) // 100]
        stats[f"{name}_max_ns"] = ordered[-1]

    return stats


def _Resources(trace: object, violations: set[str]) -> dict[str, int]:
    """Inspect ordered post-action samples from a single synthetic session."""

    if type(trace) is not list or len(trace) < 2:
        raise ValueError("Trace requires start and exit observations")

    counts = dict.fromkeys(_COUNTERS, 0)
    peaks = dict.fromkeys(_GAUGES, 0)
    reads: dict[str, int] = {}

    for index, row in enumerate(trace):
        if type(row) is not dict or row.keys() != _COUNTERS | _GAUGES | {"action", "reads"}:
            raise ValueError("Unexpected resource sample fields")

        action = row["action"]

        if (type(action) is not str or action not in _ACTIONS
                or (action == "start") != (index == 0) or (action == "exit") != (index == len(trace) - 1)):
            raise ValueError("Invalid trace action sequence")

        for key in counts:
            value = _Count(row[key])

            if value < counts[key] or (index == 0 and value):
                raise ValueError("Elapsed and CPU time must be cumulative from zero")

            counts[key] = value

        for key in peaks:
            peaks[key] = max(peaks[key], _Count(row[key]))

        current = row["reads"]

        if type(current) is not dict or not reads.keys() <= current.keys():
            raise ValueError("Missing cumulative topic reads")

        for topic, amount in current.items():
            if type(topic) is not str or not topic or _Count(amount) < reads.get(topic, 0):
                raise ValueError("Invalid cumulative topic reads")

            if amount > reads.get(topic, 0) and action in {"redraw", "resize"}:
                violations.add("read_during_redraw")

        if action == "start" and any(current.values()):
            raise ValueError("Read counters must begin at zero")

        if action == "exit":
            for key in ("subscriptions", "workers", "queue"):
                if row[key]:
                    violations.add(f"remaining_{key}")

        reads = current

    if not counts["elapsed_ns"]:
        raise ValueError("Session duration is missing")

    return {
        **counts,
        **{f"peak_{key}": value for key, value in peaks.items()},
        "total_reads": sum(reads.values()),
        "max_reads_per_topic": max(reads.values(), default=0),
        "rss_change_bytes": trace[-1]["rss_bytes"] - trace[0]["rss_bytes"],
    }


def Analyze(samples: object, *, trace: object = None, limits: object = None) -> dict[str, object]:
    """Check one host and workload, refusing unknown or unmeasured budget keys."""

    stats = _Timings(samples)
    violations: set[str] = set()

    if trace is not None:
        stats.update(_Resources(trace, violations))

    if limits is not None:
        if type(limits) is not dict or not limits:
            raise ValueError("An explicit budget must contain limits")

        for key, limit in limits.items():
            actual = stats.get(key)

            if type(actual) is not int or key.endswith("_count"):
                raise ValueError("Unknown or unmeasured budget metric")

            if actual > _Count(limit):
                violations.add(key)

    return {"observed": stats, "limits": limits, "violations": sorted(violations)}


def Main(argv: list[str] | None = None) -> int:
    """Write JSON to stdout and return 0 for a report, 1 for violations, 2 for invalid evidence."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path, help="One bench339 JSON file in nanoseconds")
    parser.add_argument("--trace", type=Path, help="Optional ordered resource observations")
    parser.add_argument("--limits", type=Path, help="Optional inclusive integer ceilings")
    args = parser.parse_args(argv)
    sources: dict[str, str] = {}

    def Read(path: Path | None, label: str) -> object:
        """Hash the same bytes from which observations were decoded."""

        if path is None:
            return None

        raw = path.read_bytes()
        sources[label] = sha256(raw).hexdigest()
        data = json.loads(raw, object_pairs_hook=_Object)

        if data is None:
            raise ValueError("Null input document")

        return data

    try:
        report = Analyze(
            Read(args.samples, "samples"), trace=Read(args.trace, "trace"), limits=Read(args.limits, "limits"),
        )
        print(json.dumps({**report, "sha256": sources}, sort_keys=True))

    except (OSError, ValueError, RecursionError):
        print("Invalid terminal evidence or budget. Check paths, units, counts and trace order.", file=sys.stderr)

        return 2

    return int(bool(report["violations"]))


if __name__ == "__main__":
    sys.exit(Main())
