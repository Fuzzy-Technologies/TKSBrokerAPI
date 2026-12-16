"""Offline acceptance of keyboard navigation and selection retirement."""

from datetime import UTC, datetime

import pytest

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.terminal_workspace import DemoWorkspace


def test_WorkspaceNavigation() -> None:
    """Resize and return from help without rebinding the account or clearing a draft."""

    ui = DemoWorkspace()
    assert "Auto-selected" in ui.TakeNotice()
    for key in ("4", "1", "2", "3", "?", "back", "tab"):
        assert ui.Handle(key, 80, 24)
    assert (ui.view, ui.focus) == ("orders", "view")
    ui.draft = "depth АВС"
    ui.Status(ui.ticket, connected=True, streaming=True, age_seconds=3)
    for width in (80, 140, 80):
        frame = ui.Render(width, 24)
        assert "READ ONLY" in frame[0] and "token full" in frame[0] and "***001" in frame[0]
        assert "Streaming" in frame[1] and "LIVE" not in frame[1] and "АВС" in frame[-1]
    assert not ui.TakeNotice()
    ui.Handle("1", 25, 5)
    assert ui.view == "orders" and "Disabled" in ui.Render(25, 5)[0]
    for key in (":", "down", "enter"):
        ui.Handle(key, 80, 24)
    assert ui.draft == "depth" and ui.focus == "command"


def test_SwitchRetiresPendingRows() -> None:
    """Ignore closed rows, reject stale writes and clear the old context even on failure."""

    ui = DemoWorkspace()
    previous = ui.ticket
    directory = AccountDirectory("P", Environment.LIVE, tuple(
        DirectoryEntry(AccountRef("P", Environment.LIVE, value), index > 0, AccountAccess.READ_ONLY, "Private")
        for index, value in enumerate(("closed", "first101", "second202"))
    ), datetime.now(UTC), True, "fixture")
    ui.Select(directory, row=2)
    assert "Operator" in ui.TakeNotice()
    assert not ui.Publish(previous, "overview", ("late",))
    frame = "\n".join(ui.Render(80, 24))
    assert "LIVE" in frame and "***202" in frame and "Unavailable" in frame
    assert all(text not in frame for text in ("AAA", "Private", "second202", "late"))
    with pytest.raises(ValueError):
        ui.Select(directory, row=True)
    assert "Disabled" in ui.Render(80, 24)[0]
    assert not ui.Handle("exit", 80, 24)
