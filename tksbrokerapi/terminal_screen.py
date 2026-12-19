"""Full-screen terminal host. Terminal state belongs to this context only."""

import os
import shutil
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from tksbrokerapi.terminal_editor import Editor
from tksbrokerapi.terminal_layout import Layout
from tksbrokerapi.terminal_workspace import Workspace

_KEYS = {
    "\r": "return", "\n": "return", "\x08": "backspace", "\x7f": "backspace", "\t": "complete",
    "\x03": "interrupt", "\x04": "eof", "\x12": "search", "\x1b": "escape",
}
_VT = {
    "[A": "up", "[B": "down", "[C": "right", "[D": "left", "[H": "home", "[F": "end",
    "[1~": "home", "[4~": "end", "[2~": "insert", "[3~": "delete", "OP": "help", "[11~": "help",
    "OQ": "time", "[12~": "time", "OR": "lang", "[13~": "lang",
    "[200~": "paste-start", "[201~": "paste-end",
}
_WINDOWS = {"H": "up", "P": "down", "M": "right", "K": "left", "R": "insert", "S": "delete", "G": "home", "O": "end", ";": "help",
            "<": "time", "=": "lang"}
type ReadKey = Callable[[], str]


@contextmanager
def _Keyboard() -> Iterator[ReadKey | None]:
    """Enable character input and VT output where supported. Restore both on every exit."""

    if sys.platform == "win32":
        import ctypes
        import msvcrt

        kernel = ctypes.windll.kernel32
        source = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
        target = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
        before, after = ctypes.c_ulong(), ctypes.c_ulong()
        if not (kernel.GetConsoleMode(source, ctypes.byref(before)) and
                kernel.GetConsoleMode(target, ctypes.byref(after)) and
                kernel.SetConsoleMode(target, after.value | 5)):
            yield None
            return

        def ReadWindows() -> str:
            """Read a console key with periodic wakeups for native resize events."""

            if not msvcrt.kbhit():
                time.sleep(0.025)
                return ""
            char = msvcrt.getwch()
            if char in ("\x00", "\xe0"):
                return _WINDOWS.get(msvcrt.getwch(), "")
            return "eof" if char == "\x1a" else _KEYS.get(char, char)

        try:
            # Exclude processed, line and echo input so Ctrl+C can restore the screen.
            yield ReadWindows if kernel.SetConsoleMode(source, before.value & ~7) else None
        finally:
            kernel.SetConsoleMode(source, before.value)
            kernel.SetConsoleMode(target, after.value)
    else:
        import codecs
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        original = termios.tcgetattr(fd)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def ReadPosix() -> str:
            """Read one UTF-8 character or bounded VT key. Never treat a partial key as a command."""

            if not select.select([fd], [], [], 0.12)[0]:
                return ""
            raw = os.read(fd, 1)
            if not raw:
                raise EOFError
            char = decoder.decode(raw)
            if char != "\x1b":
                return _KEYS.get(char, char)
            sequence = ""
            while len(sequence) < 16 and select.select([fd], [], [], 0.04)[0]:
                part = os.read(fd, 1)
                if not part:
                    raise EOFError
                sequence += chr(part[0])
                if sequence not in ("[", "O") and "@" <= sequence[-1] <= "~":
                    break
            return _VT.get(sequence, "") if sequence else "escape"

        try:
            tty.setraw(fd, termios.TCSANOW)
            yield ReadPosix
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, original)


def _Paint(old: tuple[str, ...], lines: tuple[str, ...], row: int, column: int) -> None:
    """Write changed rows together, preserving scrollback and keeping one visible caret."""

    output = ["\x1b[?25l"]
    if not old:
        output.append("\x1b[2J")
    for index, line in enumerate(lines):
        if index >= len(old) or old[index] != line:
            output.append(f"\x1b[{index + 1};1H\x1b[2K{line}\x1b[0m")
    output.append(f"\x1b[{row + 1};{column + 1}H\x1b[?25h")
    sys.stdout.write("".join(output))
    sys.stdout.flush()


def RunScreen(workspace: Workspace) -> int | None:
    """Run on a VT-capable TTY. Return None to request the accessible line fallback."""

    if os.environ.get("TERM", "").lower() in ("dumb", "unknown"):
        return None
    if sys.platform != "win32" and not os.environ.get("TERM"):
        return None
    color = "NO_COLOR" not in os.environ
    try:
        "┌─┐│└┘".encode(sys.stdout.encoding or "ascii")
        ascii_only = False
    except UnicodeEncodeError:
        ascii_only = True
    with _Keyboard() as read:
        if read is None:
            return None
        editor = Editor(workspace)
        previous: tuple[str, ...] = ()
        size = os.terminal_size((0, 0))
        changed = True
        pasting = False
        deadline = 0.0
        try:
            sys.stdout.write("\x1b[?1049h\x1b[?2004h")
            while True:
                current = shutil.get_terminal_size()
                if current != size:
                    size, previous, changed = current, (), True
                if changed or (workspace.live and time.monotonic() >= deadline):
                    deadline = time.monotonic() + 0.25
                    lines, row, column = Layout(
                        workspace, *size, editor.text, editor.cursor, color=color, message=editor.message,
                        suggestion=editor.Suggestion(), hints=editor.Hints(*size), ascii_only=ascii_only,
                    )
                    if changed or lines != previous:
                        _Paint(previous, lines, row, column)
                    previous, changed = lines, False
                key = read()
                if not key:
                    continue
                if key == "paste-start":
                    pasting = True
                elif key == "paste-end":
                    pasting = False
                    changed = True
                    editor.message = ("Вставка отключена. Введите команду." if workspace.language == "ru"
                                      else "Paste ignored. Type a command.")
                elif not pasting or key in ("interrupt", "eof"):
                    if key == "right" and not color and editor.Suggestion():
                        continue
                    if not editor.Key(key, *size):
                        return 0
                    changed = True
        except EOFError:
            return 0
        finally:
            sys.stdout.write("\x1b[0m\x1b[?2004l\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
