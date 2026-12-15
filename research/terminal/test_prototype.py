"""Portable controls for the #323 replay, independent of PTYs and toolkit installations."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from research.terminal import prototype
from tksbrokerapi.presentation.serialization import SerializeProjection


def test_RecordedFinancialOracle() -> None:
    """Check posted cash and fee independently of the visible table and digest."""

    source = prototype.DEALS
    exported = json.loads(SerializeProjection(source.name, source.data))
    summary = exported["data"]["summary"]
    assert summary["buyTotal"] == {"rub": {"$decimal": "-100"}}, "purchase sign or currency changed"
    assert summary["brokerCom"] == {"rub": {"$decimal": "-1"}}, "fee missing or double counted"
    assert summary["opsCount"] == 1, "fee counted as another trade"
    session = prototype.Session()
    session.Key("h", 0)
    assert session.Paint(80, 24).splitlines()[2] == "deals RUB buy -100 fee -1", "history changed posted totals"


@pytest.mark.parametrize("view", ["p", "d", "o", "h", "e"])
def test_RepaintAndResize(view: str) -> None:
    """Retain the selected view and bounded draft across monochrome repaints."""

    session = prototype.Session()
    session.Key(view, 0)

    for _ in range(20):
        session.Key("x", 0)

    compact = session.Paint(80, 24)
    assert compact == session.Paint(80, 24), "redraw changed the recorded data"
    assert compact == session.Paint(120, 32).replace("120x32", "80x24"), "resize lost context or input"
    assert compact.endswith("key> xxxxxxxx"), "draft was cleared or grew without bound"
    assert len(compact.splitlines()) <= 24 and max(map(len, compact.splitlines())) < 80, "compact screen wrapped"
    assert compact.isascii() and "\033" not in compact, "required information depends on styling"


def test_OnePendingUpdateAndCancellation() -> None:
    """A burst cannot queue work behind a cancellation or extend the first deadline."""

    session = prototype.Session()
    session.Key("d", 0)
    session.Key("r", 0)

    for _ in range(1000):
        session.Key("r", 0.1)

    assert session.deadline == 0.25 and "STALE" in session.Paint(80, 24), "duplicate work or misleading freshness"
    session.Key("c", 0.249)
    assert not session.Tick(10) and session.revision == 0, "cancelled data arrived later"
    assert "STALE" in session.Paint(80, 24), "cancellation cannot make a quote current"
    session.Key("r", 11)
    assert not session.Tick(11.249), "an update arrived before its timestamp"
    assert session.Tick(11.25) and not session.Tick(12), "a due update was lost or replayed"
    assert "depth AAA bid 100 ask 101" in session.Paint(80, 24), "wrong instrument after refresh"
    assert "FRESH" in session.Paint(80, 24), "completed update stayed stale"


def test_DeadlineWinsTieWithCancellation() -> None:
    """An update committed at the deadline cannot later be reported as cancelled."""

    session = prototype.Session()
    session.Key("r", 1)
    session.Key("c", 1.25)
    assert session.status == "idle" and session.revision == 1, "cancellation rewrote a completed update"


def test_LineFallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback works without imports from any candidate or terminal control codes."""

    commands = iter(("d", "b", "", "q"))
    screens: list[str] = []

    def Read(frame: str) -> str:
        """Record exactly what a line-oriented terminal receives."""

        screens.append(frame)

        return next(commands)

    monkeypatch.setattr("builtins.input", Read)
    prototype.Repl(prototype.Session())
    assert all("\033" not in screen for screen in screens), "line fallback emitted escape codes"
    assert "depth AAA" in screens[1] and "blocked" in screens[2], "blocked command lost its context"
    assert "unknown key" in screens[3], "blank input repeated a previous command"


@pytest.mark.parametrize("key", ["b", "buy", "B", "b ", "", "\n", "dr", "\033[A"])
def test_BlockWritesAndAmbiguousKeys(key: str) -> None:
    """Never infer an operation or repeat the previous command from unrecognized input."""

    session = prototype.Session()
    session.Key("o", 0)
    session.Key(key, 0)
    expected = "blocked: read only" if key == "b" else "unknown key"
    assert session.status == expected and session.deadline is None, "unsafe command escaped the local key map"
    assert "open orders AAA none" in session.Paint(80, 24), "a rejected key changed the selected view"


def test_RefusePipedCommands() -> None:
    """Reject non-interactive input before importing an optional adapter."""

    result = subprocess.run(
        [sys.executable, "-B", "-m", "research.terminal.prototype", "textual"], cwd=Path(__file__).parents[2],
        input="bq", capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode != 0 and result.stdout == "", "a pipe started a terminal session"
    assert "Use a terminal" in result.stderr, "failed after optional toolkit initialization"
