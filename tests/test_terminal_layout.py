"""Check the same read-only frame with and without SGR decoration."""

import re
from datetime import UTC, datetime
from unittest.mock import Mock

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.terminal_editor import Editor
from tksbrokerapi.terminal_layout import HelpLimit, Layout
from tksbrokerapi.terminal_workspace import DemoWorkspace, Workspace


def test_Layout() -> None:
    """One prompt, visible identity, useful first screen and an unchanged draft on resize."""

    ui = DemoWorkspace()
    for width, height in ((80, 24), (64, 12), (144, 38)):
        plain, row, column = Layout(ui, width, height, "depth", 3, color=False)
        styled, _, _ = Layout(ui, width, height, "depth", 3, color=True)
        assert tuple(re.sub(r"\x1b\[[0-9;]+m", "", line) for line in styled) == plain
        assert len(plain) == height and all(len(line) <= width - 1 for line in plain)
        screen = "\n".join(plain)
        assert screen.count("tks>") == 1 and "Draft >" not in screen and "demo>" not in screen
        assert all(label in screen for label in ("TKSBrokerAPI", "SANDBOX", "***001", "READ ONLY", "AAA", "F1"))
        assert row == height - 1 and plain[row][column] == "t"
    assert "Auto-selected" in ui.TakeNotice()


def test_profile_scope() -> None:
    """Keep the effective mode and grant separate during navigation without repeating discovery."""

    for mode, environment, grant, label in (
        ("readonly", Environment.LIVE, AccountAccess.READ_ONLY, "READ ONLY"),
        ("sandbox", Environment.SANDBOX, AccountAccess.FULL, "VIRTUAL"),
        ("live", Environment.LIVE, AccountAccess.FULL, "REAL ORDERS"),
    ):
        entry = DirectoryEntry(AccountRef("T-Invest", environment, "fictional-321"), True, grant)
        directory = AccountDirectory("T-Invest", environment, (entry,), datetime.now(UTC), True, "fixture")
        source = Mock(spec=["Frame", "Handle", "Commands", "Leave", "Close"])
        source.Frame.return_value = ("current", ("ABC",))
        source.Commands.return_value = ()
        source.Handle.return_value = None
        ui = Workspace()
        ui.BindProfile(directory, source, mode, auto_selected=mode == "sandbox")
        editor = Editor(ui)
        assert ("Auto-selected" if mode == "sandbox" else "Configured") in editor.message
        assert not ui.TakeNotice()
        for key in ("tab", "help", "escape"):
            editor.Key(key, 80, 24)
            assert not editor.message
            for width in (64, 80, 120):
                frame = "\n".join(Layout(ui, width, 24, "", 0, color=False)[0])
                for item in ("T-Invest", environment.name, label, "***321", "Acct 1", "token " + grant.value.replace("_", "-")):
                    assert item in frame
                assert "fictional" not in frame
        ui.Close()


def test_LayoutClipping() -> None:
    """Hide account data below the size threshold and clamp long, wide or unsafe input."""

    ui = DemoWorkspace()
    frame, row, column = Layout(ui, 45, 10, "", 0, color=False)
    assert "disabled" in frame[1] and "AAA" not in "".join(frame)
    assert row < 10 and column < 44
    text = "a" * 100 + "界" * 10
    frame, row, column = Layout(ui, 80, 24, text, len(text), color=False, message="x\x1b[2J\ny")
    assert "\x1b" not in "".join(frame) and "\n" not in "".join(frame)
    assert frame[row].rstrip().endswith("界" * 10) and column < 79
    frame, _, column = Layout(ui, 80, 24, "界а", 1, color=False)
    assert column == frame[-1].index("界") + 2
    assert Layout(ui, 0, 0, "", 0, color=False) == ((), 0, 0)


def test_HelpAndBook() -> None:
    """Keep branding legible and never use fresh quote colors for a stale snapshot."""

    ui = DemoWorkspace()
    ui.Handle("help", 80, 24)
    help_text = "\n".join(Layout(ui, 80, 24, "", 0, color=False)[0])
    assert "The Trade Automation Platform" in help_text
    assert "Technologies · Knowledge · Science" in help_text
    assert "depth" in help_text
    ui.Handle("depth", 80, 24)
    ui.Publish(ui.ticket, "depth", ("Ask 102", "Bid 101"))
    book = "\n".join(Layout(ui, 80, 24, "", 0, color=True)[0])
    assert "┌─" in book and "┘" in book and "38;5;84;" in book and "38;5;147;" in book
    ui.Publish(ui.ticket, "depth", ("STALE", "Ask 102", "Bid 101"))
    stale = "\n".join(Layout(ui, 80, 24, "", 0, color=True)[0])
    assert "STALE" in stale and "Bid 101" in stale and "38;5;84;" not in stale
    fallback = "\n".join(Layout(ui, 80, 24, "", 0, color=False, ascii_only=True)[0])
    assert fallback.isascii() and "+-" in fallback


def test_LiveHelp() -> None:
    """Keep the selected view and scope visible, even with ten tabs and Russian text."""

    ui = Mock(spec=Workspace, live=True, view="trade", selected=0, language="ru", local_time=False)
    ui.Panels.return_value = ("monitor", "allocation", "account", "search", "calendar", "trade")
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", ())
    screen = "\n".join(Layout(ui, 64, 12, "", 0, color=False)[0])
    assert all(word in screen for word in ("LIVE", "READ ONLY", "***123", "[0 Торговля]", "F2 UTC", "F3 RU"))
    ui.Frame.assert_called_once()
    ui.view = "help"
    ui.selected = HelpLimit(ui, 64, 12)
    page = "\n".join(Layout(ui, 64, 12, "", 0, color=False)[0])
    assert "exit" in page and "Выйти" in page
    for language in ("ru", "en"):
        ui.language = language
        screen = "\n".join(Layout(ui, 260, 55, "", 0, color=False)[0])
        assert all(word in screen for word in ("group", "sort pnl", "figi", "find TEXT", "fav TICKER",
                                               "unfav TICKER", "allocation", "trade", "mode", "time", "lang"))


def test_QuoteColors() -> None:
    """Style only explicit signs and include book amounts in the contrast check."""

    ui = Mock(spec=Workspace, live=True, view="depth", selected=0, language="ru")
    ui.Panels.return_value = ()
    rows = ("│ Прод 100 │ 2  200 ██ │", "│ Пок 99 │ 1  99  █ │", "│ AAA +3.15% -3.2 2026-01-02 │")
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", rows)
    lines = Layout(ui, 80, 24, "", 0, color=True)[0]
    assert "48;5;147m200 " in lines[5] and "48;5;84m99 " in lines[6]
    assert "38;5;84;" in lines[7] and "38;5;203;" in lines[7] and "2026-01-02" in lines[7]
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "Пауза", rows)
    paused = "\n".join(Layout(ui, 80, 24, "", 0, color=True)[0])
    assert "38;5;84;" not in paused and "48;5;147m" not in paused


def test_FirstUse() -> None:
    """Offer shortcuts only when available and keep notices ahead of contextual tips."""

    demo = "\n".join(Layout(DemoWorkspace(), 80, 24, "", 0, color=False)[0])
    assert "Tab Next view" in demo and "find TMON@" not in demo
    ui = Mock(spec=Workspace, live=True, selected=0, language="en", local_time=True)
    ui.Panels.return_value = ("monitor", "allocation", "account", "search", "calendar", "trade")
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", ())
    for language in ("en", "ru"):
        ui.language = language
        for view, expected in (
            ("overview", ("find TMON@", "Enter")),
            ("monitor", ("Ins/+", "Del/-", "*")),
            ("search", ("find TMON@", "Enter")),
            ("allocation", ("←→", "allocation sector")),
            ("account", ("←→", "↑↓", "ID", "15", "mode", "token")),
        ):
            ui.view = view
            plain = Layout(ui, 80, 24, "", 0, color=False)[0]
            styled = Layout(ui, 80, 24, "", 0, color=True)[0]
            assert tuple(re.sub(r"\x1b\[[0-9;]+m", "", line) for line in styled) == plain
            assert all(label in "\n".join(plain) for label in expected)
            if view == "overview":
                examples = [row for row in styled if "find TMON@" in row]
                assert examples and "48;5;51m" not in examples[0]
                assert any(row.strip().startswith("0 ") for row in plain)
            assert len(plain) == 24 and all(len(line) == 79 for line in plain)
        ui.view = "search"
        pending = Layout(ui, 80, 24, "find ", 5, color=False)[0]
        assert ("Тикер" if language == "ru" else "Ticker") in pending[3]
        assert pending[-1].strip() == "tks> find"
        notice = Layout(ui, 80, 24, "find ", 5, color=False, message="Fixture notice")[0]
        assert notice[-3].strip() == "Fixture notice"


def test_WideHelp() -> None:
    """Fit the navigation guide on one wide page without losing commands after resizing."""

    ui = Mock(spec=Workspace, live=True, view="help", selected=0, language="ru", local_time=True)
    ui.Panels.return_value = ("monitor", "allocation", "account", "search", "calendar", "trade")
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", ())
    ui.selected = HelpLimit(ui, 80, 24)
    assert ui.selected > 0 and HelpLimit(ui, 144, 38) == 0
    for language in ("en", "ru"):
        ui.language = language
        frame = Layout(ui, 144, 38, "", 0, color=False)[0]
        screen = "\n".join(frame)
        values = next(i for i, line in enumerate(frame) if "Science" in line)
        assert len(frame[values].rstrip()) == len(frame[1].rstrip())
        assert not frame[4].strip() and not frame[values - 1].strip()
        assert "─" not in frame[values] and frame[values + 1].strip().startswith("──")
        assert all(label in screen for label in ("overview", "Insert / +", "Delete / -", "account id",
                                                "mode", "token", "exit"))
        for group in ("type", "currency", "positions", "company", "sector", "country"):
            assert f"allocation {group}" in screen


def test_gear_and_allocation_spacing() -> None:
    """Keep instructions reachable when the help banner changes size."""

    ui = Mock(spec=Workspace, live=True, view="help", selected=0, language="en", local_time=True)
    ui.Panels.return_value = ("monitor", "allocation", "account", "search", "calendar", "trade")
    ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", ())
    for language in ("en", "ru"):
        ui.language = language
        ui.view = "help"
        for width, height, gear in (
            (64, 18, False), (80, 24, False), (80, 48, False), (144, 38, False), (97, 40, True), (144, 52, True),
        ):
            ui.selected = HelpLimit(ui, width, height)
            plain = Layout(ui, width, height, "", 0, color=False)[0]
            styled = Layout(ui, width, height, "", 0, color=True)[0]
            assert tuple(re.sub(r"\x1b\[[0-9;]+m", "", line) for line in styled) == plain
            assert len(plain) == height and all(len(line) == width - 1 for line in plain)
            assert "exit" in "".join(plain)
            assert "●   ●" in "".join(plain)
            if width == 80:
                assert "╭─────╮" in "".join(plain) and "╰─┤ □ ≡≡≡ ├─╯" in "".join(plain)
                assert all(ink in "".join(styled) for ink in ("38;5;84;", "38;5;147;", "38;5;207;"))
            assert ("38;2;" in "".join(styled)) == gear
            if gear:
                assert sum("█" in row for row in plain) == 16
                assert "The Trade Automation Platform" in "".join(plain)
                assert "".join(Layout(ui, width, height, "", 0, color=False, ascii_only=True)[0]).isascii()
        ui.view = "allocation"
        ui.Frame.return_value = ("T-Invest | LIVE | READ ONLY | ***123", "UTC", ("[Type]",))
        lines = Layout(ui, 144, 38, "", 0, color=False)[0]
        assert not lines[4].strip() and "[Type]" in lines[5]
