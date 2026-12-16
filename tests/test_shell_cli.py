"""Exercise the installed command boundary with a synthetic workspace and no broker."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tksbrokerapi.TKSBrokerAPI import Main


def test_ShellEntry(monkeypatch, capsys):
    """Keep help and invalid invocations independent of the workspace and redact unknown options."""

    run = Mock(return_value=0)
    monkeypatch.setitem(sys.modules, "tksbrokerapi.terminal_workspace", SimpleNamespace(RunDemo=run))

    for args, code in [
        (["--help"], 0),  # Redirected help is always available.
        ([], 2),  # No implicit mode.
        (["--demo"], 2),  # Captured stdin/stdout are not a TTY.
        (["--demo", "--token", "private-value"], 2),  # No broker arguments.
    ]:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "shell", *args])

        with pytest.raises(SystemExit) as result:
            Main()

        output = capsys.readouterr()
        assert result.value.code == code
        assert "private-value" not in output.out + output.err

        if code == 0:
            assert "shell --demo" in output.out
        else:
            assert output.err and not output.out

    run.assert_not_called()


def test_ShellTerminal(monkeypatch, capsys):
    """Require a compatible workspace and dispatch one explicit demo on a simulated TTY."""

    from tksbrokerapi.shell_cli import RunShell

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    for module in (None, SimpleNamespace(), SimpleNamespace(RunDemo=lambda arg: 0)):
        # Absent package, missing entry point and wrong signature all fail before dispatch.
        monkeypatch.setitem(sys.modules, "tksbrokerapi.terminal_workspace", module)
        assert RunShell(["--demo"]) == 2
        assert "Install a matching" in capsys.readouterr().err

    run = Mock(side_effect=[0, KeyboardInterrupt, EOFError])
    monkeypatch.setitem(sys.modules, "tksbrokerapi.terminal_workspace", SimpleNamespace(RunDemo=run))
    assert RunShell(["--demo"]) == 0
    assert RunShell(["--demo"]) == 130
    assert RunShell(["--demo"]) == 0
    assert run.call_count == 3

    run.side_effect = None
    run.return_value = 0
    assert RunShell(["--demo", "--line"]) == 0
    run.assert_called_with(line=True)
    assert RunShell(["--line"]) == 2
