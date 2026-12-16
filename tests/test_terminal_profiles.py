"""Exercise profile selection with synthetic inputs and no OS credential writes."""

import getpass
import json
import os
import subprocess
import sys
import warnings
from contextlib import nullcontext
from unittest.mock import MagicMock, patch

import pytest

from tksbrokerapi import terminal_profiles as profiles


def _Choose(*answers: str, env: dict[str, str] | None = None) -> profiles.Profile | None:
    """Replace the foreground console and all interactive input for this call."""

    with (
        patch.dict(os.environ, env or {}, clear=True),
        patch.object(profiles, "_Foreground", return_value=True),
        patch.object(profiles, "_PrivateInput", return_value=nullcontext()),
        patch.object(profiles, "_Storage", return_value="windows"),
        patch.object(getpass, "getpass", side_effect=answers),
    ):
        return profiles.ChooseProfile()


def test_ProfileScope(capsys: pytest.CaptureFixture[str]) -> None:
    """A missing scoped token cannot select a different credential or write to storage."""

    env = {"TKS_READONLY_TOKEN": "fixture-read", "TKS_TRADING_TOKEN": "fixture-live", "TKS_ACCOUNT_ID": "id123"}
    assert _Choose("1") == profiles.Profile("demo")
    assert _Choose("2", env=env) == profiles.Profile("readonly", "fixture-read", "id123")
    assert _Choose("4", env=env) == profiles.Profile("live", "fixture-live", "id123")
    assert _Choose("2n", "fixture-manual", "", env=env) == profiles.Profile("readonly", "fixture-manual", "id123")
    assert _Choose("4n", "", env=env) is None
    assert _Choose("3", "", env=env) is None
    session = _Choose("3", "fixture-sandbox", "", env=env)
    assert session == profiles.Profile("sandbox", "fixture-sandbox")
    assert _Choose("4", "fixture-live", "id123", "SAVE") == profiles.Profile("live", "fixture-live", "id123", True)
    assert _Choose("2", "fixture-read", "id123", "save") == profiles.Profile("readonly", "fixture-read", "id123")
    assert _Choose("4", "fixture-live", "") is None
    output = capsys.readouterr().out + repr(session)
    assert "fixture-" not in output and "id123" not in output and "Other applications" in output


def test_NoFallback() -> None:
    """Stop before a redirected or echoing reader could consume input."""

    def UnsafeReader(_prompt: str) -> str:
        """Simulate getpass warning the user before a plaintext fallback."""

        warnings.warn("No private input", getpass.GetPassWarning, stacklevel=2)
        raise AssertionError("Reader continued after the warning")

    with patch.object(profiles, "_Foreground", return_value=False), patch.object(getpass, "getpass") as read:
        assert profiles.ChooseProfile() is None
        read.assert_not_called()
    with (
        patch.object(profiles, "_Foreground", return_value=True),
        patch.object(profiles, "_PrivateInput", return_value=nullcontext()),
        patch.object(getpass, "getpass", UnsafeReader),
    ):
        assert profiles.ChooseProfile("ru") is None


def test_ProfilePersistence() -> None:
    """Exercise storage opt-in and transport boundaries using two in-memory doubles."""

    session = profiles.Profile("sandbox", "demo$input", "id123", True)
    with patch.object(profiles, "_Storage", return_value="wsl"), patch.object(subprocess, "run") as run:
        assert not profiles.Persist(profiles.Profile("live", "example", "id123"))
        assert not profiles.Persist(profiles.Profile("demo", "example", "", True))
        run.assert_not_called()
        run.return_value.returncode = 0
        assert profiles.Persist(session)
        assert session.token not in repr(run.call_args.args)
        assert session.token not in repr(run.call_args.kwargs["env"])
        assert json.loads(run.call_args.kwargs["input"]) == {"name": "TKS_SANDBOX_TOKEN", "value": session.token}
        run.side_effect = OSError
        assert not profiles.Persist(session)
    registry = MagicMock()
    with (
        patch.object(profiles, "_Storage", return_value="windows"),
        patch.object(sys, "platform", "win32"),
        patch.dict(sys.modules, {"winreg": registry}),
    ):
        assert profiles.Persist(session)
        registry.SetValueEx.assert_called_once_with(
            registry.OpenKey.return_value.__enter__.return_value, "TKS_SANDBOX_TOKEN", 0, registry.REG_SZ, session.token,
        )
