"""Check updater command validation without opening a broker connection or waiting for the clock."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.mark.parametrize(("argv", "hint"), [
    (["-hu"], "at least one ticker"),
    (["-hu", "--history-auto-updater", "DEMO"], "Repeated option"),
    (["-hu", "DEMO", "--crontab", "bad", "--crontab", "* * * * *"], "Repeated option"),
    (["-hu", "DEMO", "-wn", "-1", "--wait-next", "0"], "Repeated option"),
    (["-hu", "DEMO", "--interval", "invalid"], "Invalid updater history"),
    (["-hu", "DEMO", "-ds", "nonsense"], "Invalid updater history"),
    (["-hu", "DEMO", "-ds", "2025-02-29"], "Invalid updater history"),
    (["-hu", "DEMO", "--csv-sep", "||"], "Invalid --csv-sep"),
    (["-hu", "DEMO", "--csv-sep", ""], "Invalid --csv-sep"),
    (["--history-auto-updater", "DEMO", "  "], "at least one ticker"),
    (["-hu", "DEMO", "--crontab", "private-input"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0 9 * * * *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0 9 * * invalid"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0,60 9 * * *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0 8-20/0 * * *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0 * * */0 *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "0 24 * * *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "* * 0 * *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--crontab", "* * * 13 *"], "Invalid --crontab"),
    (["-hu", "DEMO", "--wait-next", "-1"], "--wait-next"),
    (["-hu", "DEMO", "-wa", "-1"], "--wait-after-iteration"),
    (["-hu", "DEMO", "-wn", "private-input"], "--wait-next"),
    (["-hu", "DEMO", "--wait-after-iteration", "private-input"], "--wait-after-iteration"),
])
def test_InvalidUpdaterStopsBeforeSetup(monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path, argv, hint: str) -> None:
    """Issue a single usage diagnostic without a session, scheduler, logfile or output directory."""

    constructor, updater = Mock(), Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker, "HistoryAutoUpdater", updater)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *argv, "--log-file", str(tmp_path / "run.log")])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 2, "Invalid updater command must fail as a usage error"
    output = capsys.readouterr()
    assert not output.out and output.err.count(hint) == 1, "Expected a single actionable diagnostic on stderr"
    assert "private-input" not in output.err and "Traceback" not in output.err, "The parser disclosed raw input"
    assert not list(tmp_path.iterdir()), "Invalid input initialized a logfile"
    constructor.assert_not_called()
    updater.assert_not_called()


@pytest.mark.parametrize("options", [
    {"history_auto_updater": []},
    {"history_auto_updater": "DEMO", "crontab": "private-input"},
    {"history_auto_updater": "DEMO", "crontab": ["private-input"]},
    {"history_auto_updater": "DEMO", "date_start": ["private-input"]},
    {"history_auto_updater": "DEMO", "interval": ["private-input"]},
    {"history_auto_updater": "DEMO", "wait_after_iteration": "private-input"},
    {"history_auto_updater": "DEMO", "wait_next": float("nan")},
    {"history_auto_updater": "DEMO", "csv_sep": ["private-input"]},
    {"history_auto_updater": {"private-input": 1}},
    {"history_auto_updater": ["DEMO"], "wait_next": -1},
])
def test_InvalidUpdaterKeywordCommandReturnsFailure(monkeypatch: pytest.MonkeyPatch, options, caplog) -> None:
    """Reject invalid keyword requests without terminating the host."""

    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker, "HistoryAutoUpdater", Mock())
    assert broker.Main(**options) == 255, "The keyword command reported a failed updater as successful"
    assert "private-input" not in caplog.text and "Traceback" not in caplog.text, "The log disclosed raw input"
    constructor.assert_not_called()


@pytest.mark.parametrize("schedule", ["*/2 10-18,19-23 * * 0-6", "0,30 8-18/2 1-28 */2 mon-fri", "* * * * *"])
def test_ValidUpdaterCanBeInterrupted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, schedule: str) -> None:
    """Preserve supported expressions and the updater's normal interruption path."""

    clock = Mock(return_value=False)
    wait = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=Mock(token="synthetic")))
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    monkeypatch.setattr(broker, "sleep", wait)
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "-hu", "DEMO", "OTHER", "--crontab", schedule, "-wn", "0", "--output", str(tmp_path),
    ])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "A user interruption of the updater changed its normal shutdown status"
    clock.assert_called_once_with(schedule)
    wait.assert_called_once_with(0)


def test_UpdaterKeywordDefaultsReachTheScheduler(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Preserve the updater defaults for omitted keyword options."""

    clock = Mock(return_value=False)
    wait = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=Mock(token="synthetic")))
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    monkeypatch.setattr(broker, "sleep", wait)
    assert broker.Main(history_auto_updater="DEMO", output=tmp_path) == 0, "A default updater failed"
    clock.assert_called_once_with("*/5 10-23 * * 1-5")
    wait.assert_called_once_with(1)


@pytest.mark.parametrize("options", [
    {"tickersList": []},
    {"tickersList": ["DEMO", " "]},
    {"tickersList": ["DEMO"], "crontabExpr": "private-input"},
    {"tickersList": ["DEMO"], "dateStart": "2025-02-29"},
    {"tickersList": ["DEMO"], "interval": "invalid"},
    {"tickersList": ["DEMO"], "csvSep": "||"},
    {"tickersList": ["DEMO"], "waitAfterIteration": -1},
    {"tickersList": ["DEMO"], "waitNext": float("nan")},
])
def test_InvalidDirectUpdaterStopsBeforeClient(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: dict,
) -> None:
    """Apply the same preflight to the documented direct Python entry point."""

    constructor, clock, wait = Mock(), Mock(), Mock()
    output = tmp_path / "history"
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    monkeypatch.setattr(broker, "sleep", wait)

    with pytest.raises(ValueError):
        broker.HistoryAutoUpdater(outputDir=output, **options)

    constructor.assert_not_called()
    clock.assert_not_called()
    wait.assert_not_called()
    assert not output.exists(), "Invalid direct input created the output directory"


def test_ValidDirectUpdaterCanBeInterrupted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the public Python updater callable with validated non-default options."""

    constructor = Mock()
    clock = Mock(return_value=False)
    wait = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    monkeypatch.setattr(broker, "sleep", wait)
    broker.HistoryAutoUpdater(
        tickersList=["DEMO", "OTHER"],
        token="synthetic",
        dateStart="2024-02-29",
        outputDir=tmp_path / "history",
        crontabExpr="0,30 8-18/2 1-28 */2 mon-fri",
        waitAfterIteration=0,
        waitNext=0,
        interval="5min",
        csvSep=";",
    )

    constructor.assert_not_called()
    clock.assert_called_once_with("0,30 8-18/2 1-28 */2 mon-fri")
    wait.assert_called_once_with(0)


def test_UpdaterOutputFailureCannotSucceed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog) -> None:
    """A regular file cannot act as the output directory, even on a valid schedule."""

    path = tmp_path / "private-path"
    path.touch()
    clock = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=Mock(token="synthetic")))
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "-hu", "DEMO", "--output", str(path)])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 255, "A directory setup failure returned success"
    assert "private-path" not in caplog.text, "Setup logged the raw filesystem error"
    clock.assert_not_called()
