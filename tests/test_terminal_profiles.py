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


def _Choose(
    *answers: str, env: dict[str, str] | None = None, replace_token: bool = False, lang: str = "en",
) -> profiles.Profile | None:
    """Replace the foreground console and all interactive input for this call."""

    prompts = iter(answers)
    with (
        patch.dict(os.environ, env or {}, clear=True),
        patch.object(profiles, "_Foreground", return_value=True),
        patch.object(profiles, "_PrivateInput", return_value=nullcontext()),
        patch.object(profiles, "_Storage", return_value="windows"),
        patch.object(getpass, "getpass", side_effect=prompts),
        patch.object(profiles, "_Choice", side_effect=prompts),
    ):
        return profiles.ChooseProfile(lang, replace_token=replace_token)


def test_ProfileScope(capsys: pytest.CaptureFixture[str]) -> None:
    """A missing scoped token cannot select a different credential or write to storage."""

    env = {"TKS_READONLY_TOKEN": "fixture-read", "TKS_TRADING_TOKEN": "fixture-live", "TKS_ACCOUNT_ID": "id123"}
    assert _Choose("1") == profiles.Profile("demo")
    assert _Choose("3", "1", env=env) == profiles.Profile("readonly", "fixture-read", "id123")
    assert _Choose("4", "1", env=env) == profiles.Profile("live", "fixture-live", "id123")
    manual = profiles.Profile("readonly", "fixture-manual", "id123", save=True, ask_after_verify=True)
    assert _Choose("3n", "fixture-manual", env=env) == manual
    assert _Choose("3", "2", "fixture-manual", env=env) == manual
    assert _Choose("3", "", env=env) is None
    assert _Choose("4n", "", env=env) is None
    assert _Choose("2", "", env=env) is None
    session = _Choose("2", "fixture-sandbox", env=env)
    assert session == profiles.Profile("sandbox", "fixture-sandbox", save=True, ask_after_verify=True)
    assert _Choose("4", "fixture-live", "id123") == profiles.Profile("live", "fixture-live", "id123", True, True)
    assert _Choose("4", "fixture-live", "") is None
    output = capsys.readouterr().out + repr(session)
    assert "fixture-" not in output and "id123" not in output and "Other applications" not in output
    assert "→ [3]  READ ONLY" in output and "TKS_READONLY_TOKEN [set]" in output
    assert "TKS_SANDBOX_TOKEN [unavailable]" in output and "SAVE" not in output


def test_ReplaceToken(capsys: pytest.CaptureFixture[str]) -> None:
    """Always ask for a new token. SAVE is a separate prompt after verified entry."""

    env = {"TKS_SANDBOX_TOKEN": "fixture-old", "TKS_SANDBOX_ACCOUNT_ID": "id123"}
    assert _Choose("1", "", replace_token=True, env=env) is None
    assert _Choose("2", "", replace_token=True, env=env) is None
    assert _Choose("2", "fixture-pasted\nSAVE", replace_token=True, env=env) is None
    profile = _Choose("2", "fixture-new", replace_token=True, env=env, lang="ru")
    assert profile == profiles.Profile("sandbox", "fixture-new", "id123", True, True, "ru")
    output = capsys.readouterr().out
    assert "DEMO" not in output and "→ [2]  SANDBOX" in output and "SAVE" not in output
    assert "fixture-" not in output and "id123" not in output

    with (
        patch.dict(os.environ, {}, clear=True),
        patch.object(profiles, "_Foreground", return_value=True),
        patch.object(profiles, "_PrivateInput", return_value=nullcontext()),
        patch.object(profiles, "_Storage", return_value="wsl"),
        patch.object(subprocess, "run") as writer,
        patch.object(getpass, "getpass", side_effect=["", "save", "SAVE"]) as prompt,
    ):
        writer.return_value.returncode = 0
        assert profiles.Persist(profile) and profiles.Persist(profile)
        writer.assert_not_called()
        assert profiles.Persist(profile)
        writer.assert_called_once()
        assert "SAVE — записать TKS_SANDBOX_TOKEN" in prompt.call_args.args[0]
        assert json.loads(writer.call_args.kwargs["input"]) == {"name": "TKS_SANDBOX_TOKEN", "value": "fixture-new"}
        output = capsys.readouterr().out
        assert "Другие программы" in output and "fixture-" not in output and "id123" not in output


def test_DiscardPaste() -> None:
    """Discard a SAVE line buffered before a Windows prompt and any leftover lines."""

    queued = list("SAVE\r\n")
    keys = MagicMock()
    keys.kbhit.side_effect = lambda: bool(queued)
    keys.getwch.side_effect = queued.pop
    with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"msvcrt": keys}):
        with profiles._PrivateInput():
            assert not queued
            queued.extend("SAVE\r\n")
        assert not queued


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
        patch.object(profiles, "_Choice", return_value="2n"),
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
