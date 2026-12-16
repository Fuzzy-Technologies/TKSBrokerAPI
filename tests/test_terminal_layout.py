"""Check the same read-only frame with and without SGR decoration."""

import re

from tksbrokerapi.terminal_layout import Layout
from tksbrokerapi.terminal_workspace import DemoWorkspace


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
