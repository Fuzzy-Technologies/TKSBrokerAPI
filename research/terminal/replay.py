"""Linux PTY observer for the isolated #323 candidates. Requires pyte in this process only."""

import argparse
import json
import math
import os
import pty
import select
import signal
import subprocess
import termios
import time
from collections.abc import Sequence
from contextlib import ExitStack
from importlib.metadata import distributions
from pathlib import Path
from statistics import median

import pyte

_ENGINES = ("plain", "keys", "prompt", "textual")
_PORTFOLIO = "portfolio AAA quantity 2"
_DEPTH = "depth AAA bid 99 ask 101"
_EXPORT = "23797a45d72d2a94f568d514871b5b578223c1da434a2a92415d0809cc391129"
_ENV = {"TERM": "xterm-256color", "LANG": "C.UTF-8", "NO_COLOR": "1", "PROMPT_TOOLKIT_NO_CPR": "1"}


def _Wait(master: int, stream: pyte.ByteStream, screen: pyte.Screen, expected: list[str]) -> float:
    """Stop only once the decoded screen contains the whole expected frame."""

    deadline = time.monotonic() + 5

    while (remaining := deadline - time.monotonic()) > 0 and select.select([master], [], [], remaining)[0]:
        chunk = os.read(master, 16384)

        if not chunk:
            break

        stream.feed(chunk)

        if [line.rstrip() for line in screen.display[:7]] == expected:
            return time.perf_counter()

    raise RuntimeError(f"expected {expected!r}, observed {screen.display!r}")


def Replay(python: Path, engine: str) -> tuple[float, list[float], int, float]:
    """Run one fresh process. Return prompt, paints and cancellation in ms and peak RSS in KiB."""

    with ExitStack() as stack:
        master, slave = pty.openpty()
        stack.callback(os.close, master)
        stack.callback(os.close, slave)
        termios.tcsetwinsize(slave, (24, 80))
        original = termios.tcgetattr(slave)
        screen = pyte.Screen(80, 24)
        stream = pyte.ByteStream(screen)
        command = [str(python), "-IB", str(Path(__file__).with_name("prototype.py")), engine]
        start = time.perf_counter()
        child = stack.enter_context(subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave, env=_ENV))
        stack.callback(child.kill)
        draft = ""

        def Observe(body: str, state: str = "ready", mark: str = "0 FRESH") -> float:
            """Compare against literal, independent expectations including context and draft."""

            return _Wait(master, stream, screen, [
                "Demo | SANDBOX | account A | READ ONLY | AAA",
                f"{screen.columns}x{screen.lines} rev {mark}",
                body,
                state,
                "p portfolio d depth o orders h deals e export hash",
                "x draft r refresh c cancel b blocked q quit",
                ("key> " + draft).rstrip(),
            ])

        def Send(key: str, body: str, state: str = "ready", mark: str = "0 FRESH") -> float:
            """Time a key write through the final required screen change."""

            before = time.perf_counter()
            os.write(master, key.encode("ascii"))

            return (Observe(body, state, mark) - before) * 1000

        cold = (Observe(_PORTFOLIO) - start) * 1000
        paints = []

        for _ in range(5):
            for key, body in (("d", _DEPTH), ("o", "open orders AAA none"), ("h", "deals RUB buy -100 fee -1"),
                              ("e", _EXPORT), ("p", _PORTFOLIO)):
                paints.append(Send(key, body))

        draft = "x"
        Send("x", _PORTFOLIO)
        Send("d", _DEPTH)

        for rows, columns in ((32, 120), (24, 80)):
            screen.resize(rows, columns)
            termios.tcsetwinsize(slave, (rows, columns))
            child.send_signal(signal.SIGWINCH)
            Observe(_DEPTH)

        Send("r", _DEPTH, "waiting", "0 STALE")
        cancellation = Send("c", _DEPTH, "cancelled", "0 STALE")
        time.sleep(0.35)
        Send("b", _DEPTH, "blocked: read only", "0 STALE")
        Send("r", _DEPTH, "waiting", "0 STALE")
        Observe("depth AAA bid 100 ask 101", "updated", "1 FRESH")
        status = Path(f"/proc/{child.pid}/status").read_text()
        peak = int(next(line for line in status.splitlines() if line.startswith("VmHWM:")).split()[1])
        os.write(master, b"q")

        if child.wait(timeout=5) or termios.tcgetattr(slave) != original:
            raise RuntimeError("unclean process exit or terminal modes changed")

        return cold, paints, peak, cancellation


def _Percentile(samples: Sequence[float], fraction: float) -> float:
    """Use nearest rank for the observed tail without interpolation."""

    return sorted(samples)[math.ceil(len(samples) * fraction) - 1]


def _Inventory(root: Path) -> tuple[dict[str, str], int]:
    """Measure installed RECORD entries, excluding the common wheel and bytecode."""

    site, = root.glob("lib/python*/site-packages")
    versions = {}
    size = 0

    for package in distributions(path=[str(site)]):
        if package.name != "tksbrokerapi":
            versions[package.name] = package.version

            if not package.files:
                raise ValueError(f"missing install manifest for {package.name}")

            size += sum(len(item.read_binary()) for item in package.files if item.suffix != ".pyc")

    return versions, size


def Main() -> None:
    """Rotate engines between rounds and emit a sanitized per-engine summary."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--rounds", default=5, type=int)
    args = parser.parse_args()

    if args.rounds < 1:
        parser.error("rounds must be positive")

    runs: dict[str, list[tuple[float, list[float], int, float]]] = {name: [] for name in _ENGINES}

    for index in range(args.rounds):
        start = index % len(_ENGINES)

        for name in _ENGINES[start:] + _ENGINES[:start]:
            print(f"round {index + 1} {name}", flush=True)
            runs[name].append(Replay(args.root / name / "bin/python", name))

    for name, results in runs.items():
        cold, groups, peaks, cancels = zip(*results, strict=True)
        paints = [item for group in groups for item in group]
        versions, size = _Inventory(args.root / name)
        print(json.dumps({
            "engine": name, "versions": versions, "bytes": size, "prompt_ms": median(cold), "paint_n": len(paints),
            "paint_p50_ms": median(paints), "paint_p95_ms": _Percentile(paints, 0.95),
            "peak_kib": max(peaks), "cancel_ms": median(cancels), "cold_samples_ms": cold,
        }))


if __name__ == "__main__":
    Main()
