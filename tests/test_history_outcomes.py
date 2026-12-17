"""Exercise scheduled history outcomes through the real command logger and worker pool."""

import sys
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

import pandas as pd
import pytest

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import UniLogger


class _Client:
    """Write synthetic files and model errors without any transport."""

    failures: set[str] = set()
    _order_submission_failed = False
    token = "synthetic"
    ticker: str
    historyFile: str

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Accept both initial command and per-instrument options."""

        self.rateLimiter = Mock()

    def History(self, **kwargs: object) -> pd.DataFrame | None:
        """A valid empty response must leave a prior CSV untouched."""

        if self.ticker in self.failures:
            raise RuntimeError("PRIVATE_SENTINEL\nforged success")

        if self.ticker == "EMPTY":
            return pd.DataFrame()

        if self.ticker != "STALE":
            Path(self.historyFile).write_text("12:00,123\n", encoding="utf-8")

        return None


def _Run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tickers: list[str], wait: Mock,
) -> tuple[str, str]:
    """Capture a tagged CLI command and stop only when the scheduled delay begins."""

    console = StringIO()
    path = tmp_path / "run.log"
    monkeypatch.setattr(broker, "TinkoffBrokerServer", _Client)
    monkeypatch.setattr(broker.pycron, "is_now", lambda schedule: True)
    monkeypatch.setattr(broker, "sleep", wait)
    monkeypatch.setattr(UniLogger.streamHandler, "stream", console)
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "--sandbox", "--token", _Client.token, "--history-auto-updater", *tickers, "--output", str(tmp_path),
        "--log-file", str(path), "--verbosity", "10", "--more", "--wait-after-iteration", "7", "--tag", "BATCH",
    ])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "Manual interruption must retain normal shutdown semantics"

    return console.getvalue(), path.read_text(encoding="utf-8")


@pytest.mark.parametrize("failures", [set(), {"BBB"}, {"AAA", "BBB"}])
def test_CommandLogsRealOutcomes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failures: set[str],
) -> None:
    """Both sinks receive one safe outcome per symbol and one accurate summary."""

    monkeypatch.setattr(_Client, "failures", failures)
    wait = Mock(side_effect=KeyboardInterrupt)
    logs = _Run(monkeypatch, tmp_path, ["AAA", "BBB"], wait)
    wait.assert_called_once_with(7)
    assert len(list(tmp_path.glob("*.csv"))) == 2 - len(failures), "The successful peer lost its CSV"

    for log in logs:
        assert "PRIVATE_SENTINEL" not in log and "forged success" not in log, "Raw worker exception escaped"
        assert "Traceback" not in log and "finished success" not in log, "Misleading command diagnostic"

        for ticker in ("AAA", "BBB"):
            lines = [line for line in log.splitlines() if f"[{ticker}]" in line]
            assert len(lines) == 1 and "BATCH" in lines[0], "Outcome missing, duplicated or routed outside the command"
            assert ("ERROR" in lines[0]) == (ticker in failures), "Wrong instrument marked as failed"

        summaries = [line for line in log.splitlines() if "History update iteration [1]" in line]
        assert len(summaries) == 1, "Missing or duplicate iteration summary"
        summary = summaries[0]
        assert f"updated={2 - len(failures)}, empty=0, failed={len(failures)}, total=2" in summary, "Wrong totals"
        assert ("completed" in summary) == (not failures), "A failed batch was marked successful"
        assert ("INFO", "WARNING", "ERROR")[len(failures)] in summary, "Wrong iteration severity"


def test_EmptyAndStaleResults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An old file alone proves neither a successful update nor a fresh observation."""

    for ticker in ("STALE", "EMPTY"):
        (tmp_path / f"{ticker}_hour.csv").write_bytes(b"old")

    logs = _Run(monkeypatch, tmp_path, ["STALE", "EMPTY"], Mock(side_effect=KeyboardInterrupt))

    for log in logs:
        assert "updated=0, empty=1, failed=1, total=2" in log, "Existing CSV mistaken for an update"
        assert "completed" not in log, "An unchanged CSV got a green summary"

    assert all(p.read_bytes() == b"old" for p in tmp_path.glob("*.csv")), "Prior data was erased"


def test_RecoveryAfterFailure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A failed cycle must not terminate the schedule or taint the next totals."""

    monkeypatch.setattr(_Client, "failures", {"AAA"})

    def Resume(delay: int) -> None:
        """Restore the simulated provider between two iterations."""

        if _Client.failures:
            _Client.failures.clear()

            return

        raise KeyboardInterrupt

    wait = Mock(side_effect=Resume)
    logs = _Run(monkeypatch, tmp_path, ["AAA"], wait)
    assert wait.call_count == 2, "The scheduler stopped on an individual failure"

    for log in logs:
        assert "iteration [1] failed" in log and "iteration [2] completed" in log, "Recovery not reported"
        assert "updated=1, empty=0, failed=0, total=1" in log, "Failure count survived the first cycle"


def test_ConcurrentSchedulerLogs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Force two active commands to finish their worker calls together without mixing log files."""

    barrier = Barrier(2)

    class Client(_Client):
        """One ticker succeeds while a second command raises a private error."""

        def History(self, **kwargs: object) -> pd.DataFrame:
            """Rendezvous inside the worker pool before writing a single observation."""

            barrier.wait(timeout=10)

            if self.ticker == "BBB":
                raise OSError("PRIVATE_SENTINEL")

            Path(self.historyFile).write_bytes(b"12:00,123\\n")

            return pd.DataFrame({"close": [123]})

    def Run(ticker: str) -> str:
        """Run one Python command with a separate log and a normal manual stop."""

        path = tmp_path / f"{ticker}.log"
        result = broker.Main(history_auto_updater=ticker, output=tmp_path, log_file=path, tag=f"job-{ticker}", token=Client.token)
        assert result == 0, "Manual stop lost its status"

        return path.read_text(encoding="utf-8")

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Client)
    monkeypatch.setattr(broker.pycron, "is_now", lambda schedule: True)
    monkeypatch.setattr(broker, "sleep", Mock(side_effect=KeyboardInterrupt))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(Run, ("AAA", "BBB"))

    assert "job-AAA History for [AAA]" in first and "BBB" not in first, "Foreign outcome in successful log"
    assert "job-BBB Error in history updater thread for [BBB]" in second and "AAA" not in second, "Foreign tag"
    assert "updated=1" in first and "failed=1" in second, "Concurrent iteration counts crossed"
    assert "PRIVATE_SENTINEL" not in first + second, "Exception reached a concurrent log"


def test_UnsafeTickerAndEmptyCycle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An empty response or a line break in a label must not create a success record."""

    logs = _Run(monkeypatch, tmp_path, ["EMPTY"], Mock(side_effect=KeyboardInterrupt))

    for log in logs:
        assert "iteration [1] empty" in log and "completed" not in log, "Empty cycle claimed a CSV"

    label = "BAD\\nPRIVATE_SENTINEL"
    monkeypatch.setattr(_Client, "failures", {label})
    logs = _Run(monkeypatch, tmp_path, [label], Mock(side_effect=KeyboardInterrupt))

    for log in logs:
        assert "PRIVATE_SENTINEL" not in log and "[item 1]" in log, "Untrusted ticker split a log record"
