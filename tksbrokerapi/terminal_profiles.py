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
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

_TOKENS = {"readonly": "TKS_READONLY_TOKEN", "sandbox": "TKS_SANDBOX_TOKEN", "live": "TKS_TRADING_TOKEN"}
_MODES = {"1": "demo", "2": "sandbox", "3": "readonly", "4": "live"}
_LABELS = {"demo": "DEMO", "readonly": "READ ONLY", "sandbox": "SANDBOX", "live": "LIVE"}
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
    ask_after_verify: bool = False
    lang: str = "en"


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

        # Also discard lines queued during a slow verification before the SAVE prompt.
        while msvcrt.kbhit():
            msvcrt.getwch()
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
    with warnings.catch_warnings(), _PrivateInput():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt + " ")


def _Choice(prompt: str, options: tuple[str, ...]) -> str:
    """Echo only allowed menu prefixes. Never echo arbitrary pasted text or use terminal history."""

    if not _Foreground():
        raise EOFError
    with _PrivateInput():
        if sys.platform == "win32":
            import msvcrt
        else:
            import tty

            tty.setcbreak(0)
        print(prompt, end=" ", flush=True)
        value = ""
        invalid = False
        while True:
            if sys.platform == "win32":
                key = msvcrt.getwch()
                if key in ("\x00", "\xe0"):
                    msvcrt.getwch()
                    continue
            else:
                key = os.read(0, 1).decode("latin1")
            if key in ("", "\x03", "\x04", "\x1b", "\x1a"):
                print()
                raise EOFError
            if key in ("\r", "\n"):
                print()
                return value if not invalid and (not value or value in options) else "?"
            if key in ("\b", "\x7f"):
                if invalid:
                    invalid = False
                elif value:
                    value = value[:-1]
                    print("\b \b", end="", flush=True)
                continue
            if invalid:
                continue
            candidate = value + key.lower()
            if any(option.startswith(candidate) for option in options):
                value = candidate
                print(value[-1], end="", flush=True)
            else:
                invalid = True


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


def _Availability(name: str, ru: bool) -> str:
    """Report only the name and availability of one known environment setting."""

    present = _Valid(os.getenv(name, ""))
    state = ("задана" if ru else "set") if present else ("недоступна" if ru else "unavailable")
    return f"{name} [{state}]"


def _Select(ru: bool, replace_token: bool = False) -> Profile | None:
    """Show only recognized choices, never arbitrary input pasted into a menu."""

    if replace_token:
        title = "Замена токена · выберите контур" if ru else "Replace token · select a profile"
    else:
        title = "Выбор профиля" if ru else "Select a profile"
    print(f"\nTKSBrokerAPI  │  {title}\n")
    descriptions = {
        "demo": "Без сети, ключ не нужен" if ru else "Offline · no token",
        "readonly": "Реальный счёт, только чтение" if ru else "Real account, read only",
        "sandbox": "Учебный счёт" if ru else "Practice account",
        "live": "Реальные деньги и заявки!" if ru else "Real money and orders!",
    }
    width = os.get_terminal_size(1).columns if os.isatty(1) else 80
    hints = {name: _Availability(variable, ru) for name, variable in _TOKENS.items()}
    description_width = max(map(len, descriptions.values()))
    inline = 19 + description_width + 2 + max(map(len, hints.values())) < width
    for number, name in _MODES.items():
        if name == "demo" and replace_token:
            continue
        prefix = f"  [{number}]  {_LABELS[name]:<10}  "
        hint = hints.get(name, "")
        if inline or not hint:
            print(f"{prefix}{descriptions[name]:<{description_width}}  {hint}".rstrip())
        else:
            print(prefix + descriptions[name])
            print(" " * len(prefix) + hint)
    print()
    if replace_token:
        print("Потребуется новый токен, даже если переменная уже задана." if ru else
              "A new token is required even if a variable is set.")
    else:
        print("2n / 3n / 4n — сразу ввести новый токен." if ru else "2n / 3n / 4n — enter a new token directly.")
    print("Введите номер и нажмите Enter. Пустая строка — выход." if ru else
          "Type a number and press Enter. Leave blank to exit.")
    options = tuple(key for key in _MODES if key != "1" or not replace_token)
    options += ("2n", "3n", "4n", *(_MODES[key] for key in options))
    while True:
        choice = _Choice("Номер >" if ru else "Number >", options)
        if not choice:
            return None
        shortcut = choice in ("2n", "3n", "4n")
        mode = _MODES.get(choice[0] if shortcut else choice, choice)
        if mode in _LABELS and not (replace_token and mode == "demo"):
            break
        print("Нет такого профиля." if ru else "Invalid profile.")
    number = next(key for key, name in _MODES.items() if name == mode)
    print(f"  → [{number}]  {_LABELS[mode]}")
    if mode == "demo":
        return Profile(mode)

    token_name = _TOKENS[mode]
    account_name = "TKS_SANDBOX_ACCOUNT_ID" if mode == "sandbox" else "TKS_ACCOUNT_ID"
    print(f"  {_Availability(account_name, ru)}")
    existing = os.getenv(token_name, "")
    manual = replace_token or shortcut or not _Valid(existing)
    if not manual:
        print(f"  [1]  {token_name}")
        print("  [2]  Ввести другой токен" if ru else "  [2]  Enter a different token")
        source = _Choice("Источник ключа 1/2 >" if ru else "Token source 1/2 >", ("1", "2"))
        while source and source not in ("1", "2"):
            source = _Choice("Введите 1 или 2 >" if ru else "Enter 1 or 2 >", ("1", "2"))
        if not source:
            return None
        manual = source == "2"
        print("  → [2]" if manual else f"  → [1]  {token_name}")

    prompt = "Новый токен, ввод скрыт" if ru else "New token, hidden input"
    token = _Read(f"{prompt} · {token_name} >") if manual else existing
    if not _Valid(token):
        print("Нужен корректный токен." if ru else "A valid token is required.")
        return None
    account = os.getenv(account_name, "")
    if not account and mode != "sandbox":
        account = _Read("Номер счёта, ввод скрыт >" if ru else "Account ID, hidden input >")
    if account == token or ((account or mode != "sandbox") and not _Valid(account)):
        print("Некорректный номер счёта." if ru else "Invalid account ID.")
        return None

    if manual and _Storage():
        print("После проверки можно будет сохранить токен." if ru else
              "You can choose to save the new token after verification.")
        return Profile(mode, token, account, save=True, ask_after_verify=True, lang="ru" if ru else "en")
    if manual:
        print("Только на этот сеанс." if ru else "This session only.")
    return Profile(mode, token, account)


def ChooseProfile(lang: str = "en", *, replace_token: bool = False) -> Profile | None:
    """Read a profile on a foreground TTY. Cancellation never chooses another mode."""

    try:
        if not _Foreground():
            return None
        with _PrivateInput():
            return _Select(lang == "ru", replace_token)
    except (EOFError, KeyboardInterrupt, OSError, ValueError, getpass.GetPassWarning):
        return None


def _ConfirmSave(profile: Profile) -> bool:
    """Require a fresh, explicit answer after successful account verification."""

    ru = profile.lang == "ru"
    if not _Foreground():
        return False
    with _PrivateInput():
        print(("Доступ подтверждён" if ru else "Access verified") + f"  │  {_LABELS[profile.mode]}")
        print("Другие программы смогут прочитать токен из переменных пользователя Windows."
              if ru else "Other applications can read a token stored in your Windows user environment.")
        name = _TOKENS[profile.mode]
        prompt = (f"SAVE — записать {name}, Enter — только этот сеанс >" if ru else
                  f"SAVE to store {name}, Enter for this session only >")
        return _Read(prompt) == "SAVE"


def Persist(profile: Profile) -> bool:
    """Handle a verified profile. An interactive decline succeeds without storage.

    The caller invokes this hook only after verifying the requested account.
    Return False if a requested save failed or the supplied profile is ineligible.
    """

    if profile.save is not True or profile.mode not in _TOKENS or not _Valid(profile.token):
        return False
    if profile.ask_after_verify:
        try:
            if not _ConfirmSave(profile):
                print("Только на этот сеанс." if profile.lang == "ru" else "This session only.")
                return True
        except (EOFError, KeyboardInterrupt, OSError, ValueError, getpass.GetPassWarning):
            return True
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
