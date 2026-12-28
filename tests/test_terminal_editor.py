"""Exercise the demo's editor without a real TTY or provider."""

import pytest

from tksbrokerapi.terminal_editor import Editor
from tksbrokerapi.terminal_workspace import DemoWorkspace


def test_EditAndRecall() -> None:
    """Complete a draft, navigate without losing it and recall only accepted commands."""

    editor = Editor(DemoWorkspace())
    for key in ("d", "e", "complete", "left", "backspace", "t", "end"):
        assert editor.Key(key, 80, 24)
    assert editor.text == "depth"
    for key in ("return", "x", "return", "up"):
        assert editor.Key(key, 80, 24)
    assert editor.text == "depth" and editor.workspace.view == "depth"
    for key in ("escape", "d", "e"):
        editor.Key(key, 80, 24)
    assert editor.Suggestion() == "pth"
    editor.Key("right", 80, 24)
    assert editor.text == "depth"
    for key in ("escape", "a", "search", "d", "escape"):
        editor.Key(key, 80, 24)
    assert editor.text == "a"
    for key in ("search", "p", "return"):
        editor.Key(key, 80, 24)
    assert editor.text == "depth"
    editor.workspace.Close()
    assert editor.Key("up", 80, 24)
    assert not editor.text


def test_PaletteAndExit() -> None:
    """A palette choice edits the draft. Only a separate Enter dispatches the read."""

    editor = Editor(DemoWorkspace())
    for key in (":", "return", "down", "return"):
        editor.Key(key, 80, 24)
    assert editor.workspace.view == "palette" and editor.text == "depth"
    editor.Key("return", 80, 24)
    assert editor.workspace.view == "depth"
    editor.Key("help", 80, 24)
    assert editor.workspace.view == "help"
    editor.Key("escape", 80, 24)
    assert editor.workspace.view == "depth"
    with pytest.raises(KeyboardInterrupt):
        editor.Key("interrupt", 80, 24)
    assert not editor.Key("eof", 80, 24)


def test_local_completion() -> None:
    """A second Tab lists all matches. Copying a choice must never execute it."""

    workspace = DemoWorkspace()
    editor = Editor(workspace)
    for key in ("t", "complete", "complete"):
        editor.Key(key, 80, 24)
    assert any("time" in row for row in editor.Hints(80, 24))
    editor.Key("down", 80, 24)
    assert editor.Key("return", 80, 24)
    assert editor.text == "time" and workspace.view == "overview"
    workspace.Close()
