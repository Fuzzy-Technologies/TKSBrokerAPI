"""Interactive profile selection before opening the terminal or contacting any broker.

Persistence is optional, separate from selection and only for a token that the
caller has already verified. Account IDs and session settings stay local.
"""

import getpass
import json
import os
import platform
import subprocess
import sys
import warnings
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

_TOKENS = {"readonly": "TKS_READONLY_TOKEN", "sandbox": "TKS_SANDBOX_TOKEN", "live": "TKS_TRADING_TOKEN"}
_MODES = {"1": "demo", "2": "readonly", "3": "sandbox", "4": "live"}
_POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
_SAVE_USER = (
    "$ErrorActionPreference='Stop';"
    "$entry=[Console]::In.ReadToEnd() | ConvertFrom-Json;"
    "[Environment]::SetEnvironmentVariable($entry.name,$entry.value,'User')"
)


@dataclass(frozen=True, slots=True, repr=False)
class Profile:
    """Hold only the chosen scope. Do not include account details in diagnostics."""

    mode: str
    token: str = field(default="", repr=False)
    account_id: str = field(default="", repr=False)
    save: bool = False


def _Foreground() -> bool:
    """Refuse redirects, detached sessions and POSIX background jobs."""

    for fd, stream in enumerate((sys.stdin, sys.stdout, sys.stderr)):
        if not stream or not stream.isatty() or stream.fileno() != fd or not os.isatty(fd):
            return False
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        # A Windows character device (e.g. NUL) is not necessarily a console.
        return sys.stdin is sys.__stdin__ and all(
            ctypes.windll.kernel32.GetConsoleMode(
                ctypes.c_void_p(msvcrt.get_osfhandle(fd)), ctypes.byref(ctypes.c_ulong()),
            ) for fd in (0, 1, 2)
        )
    return all(os.tcgetpgrp(fd) == os.getpgrp() and os.ttyname(fd) == os.ttyname(0) for fd in (0, 1, 2))


@contextmanager
def _PrivateInput() -> Iterator[None]:
    """Suppress echo between prompts too, and discard unconsumed paste on exit."""

    if sys.platform == "win32":
        import msvcrt

        # getpass uses native non-echoing getwch reads. Drop buffered extra lines.
        try:
            yield
        finally:
            while msvcrt.kbhit():
                msvcrt.getwch()
        return

    import termios

    try:
        original = termios.tcgetattr(0)
        private = original.copy()
        private[3] &= ~(termios.ECHO | termios.ECHONL)
        try:
            termios.tcsetattr(0, termios.TCSAFLUSH, private)
            yield
        finally:
            termios.tcsetattr(0, termios.TCSAFLUSH, original)
    except termios.error:
        raise OSError("Private terminal input unavailable") from None


def _Read(prompt: str) -> str:
    """Never allow getpass to fall back to an echoing stdin reader."""

    if not _Foreground():
        raise EOFError
    # Discard pasted extra lines before the next prompt (including SAVE).
    with warnings.catch_warnings(), _PrivateInput() if sys.platform == "win32" else nullcontext():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt + " ")


def _Storage() -> str:
    """Offer Windows user persistence only on Windows and interoperable WSL."""

    if sys.platform == "win32":
        return "windows"
    if sys.platform == "linux" and "microsoft" in platform.release().lower() and _POWERSHELL.is_file():
        return "wsl"
    return ""


def _Valid(value: str) -> bool:
    """Reject blank, pasted control and non-ASCII input before using credentials."""

    return bool(value) and value.isascii() and value.isprintable() and " " not in value


def _Select(ru: bool) -> Profile | None:
    """Resolve the selected token exclusively within its own environment."""

    print("\nTKSBrokerAPI  |  " + ("Выбор профиля · ввод скрыт" if ru else "Session profile · input hidden"))
    print("  1  DEMO       " + ("Пример без сети" if ru else "Offline sample data"))
    print("  2  READ ONLY  " + ("Реальный счёт, только чтение" if ru else "Live account, read only"))
    print("  3  SANDBOX    " + ("Учебный счёт" if ru else "Practice account"))
    print("  4  LIVE       " + ("Реальные деньги и заявки!" if ru else "Real money and orders!"))
    print("  2n / 3n / 4n  " + ("Ввести другой токен" if ru else "Enter a different token"))
    choice = _Read("Профиль 1–4, Enter для выхода" if ru else "Choose 1–4, Enter to quit")
    manual = choice in ("2n", "3n", "4n")
    if manual:
        choice = choice[0]
    mode = _MODES.get(choice, choice)
    if mode == "demo":
        return Profile(mode)
    if mode not in _TOKENS:
        return None

    token_name = _TOKENS[mode]
    account_name = "TKS_SANDBOX_ACCOUNT_ID" if mode == "sandbox" else "TKS_ACCOUNT_ID"
    print(f"{mode.upper()}  |  {token_name}  |  {account_name}")
    existing = None if manual else os.getenv(token_name)
    token = existing or _Read("Токен" if ru else "Token")
    if not _Valid(token):
        print("Нужен корректный токен." if ru else "A valid token is required.")
        return None
    account = os.getenv(account_name, "")
    if not account and mode != "sandbox":
        account = _Read("Номер счёта" if ru else "Account ID")
    if account == token or ((account or mode != "sandbox") and not _Valid(account)):
        print("Некорректный номер счёта." if ru else "Invalid account ID.")
        return None

    save = False
    if not existing and _Storage():
        print("Другие программы смогут прочитать токен из переменных пользователя Windows."
              if ru else "Other applications can read a token stored in your Windows user environment.")
        save = _Read("SAVE для сохранения токена после проверки, Enter только на сеанс"
                     if ru else "Type SAVE to persist this token after verification, Enter for this session only") == "SAVE"
    if not save:
        print("Только на этот сеанс." if ru else "This session only.")
    return Profile(mode, token, account, save)


def ChooseProfile(lang: str = "en") -> Profile | None:
    """Read a profile on a foreground TTY. Cancellation never chooses another mode."""

    try:
        if not _Foreground():
            return None
        with _PrivateInput():
            return _Select(lang == "ru")
    except (EOFError, KeyboardInterrupt, OSError, ValueError, getpass.GetPassWarning):
        return None


def Persist(profile: Profile) -> bool:
    """Store the explicitly requested token only after the caller has verified the profile."""

    if profile.save is not True or profile.mode not in _TOKENS or not _Valid(profile.token):
        return False
    name = _TOKENS[profile.mode]
    try:
        storage = _Storage()
        if storage == "windows" and sys.platform == "win32":
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, profile.token)
            return True

        if storage == "wsl":
            # Use a fixed program, passing only data through stdin. No profile or shell expansion.
            result = subprocess.run(
                [str(_POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", _SAVE_USER],
                input=json.dumps({"name": name, "value": profile.token}).encode("ascii"),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False,
                env={"WSL_INTEROP": os.getenv("WSL_INTEROP", "")},
            )
            return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return False
