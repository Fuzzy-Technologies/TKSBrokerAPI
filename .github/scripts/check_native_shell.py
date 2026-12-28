"""Replay the installed demo from a clean working directory. Manual use only.

Run python .github/scripts/check_native_shell.py VENV WHEEL for each installation.
Windows requires pywinpty in the runner's environment only. No UI dependency is
required in the candidate. A missing backend exits 77 (unverified).
"""

import argparse
import hashlib
import json
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory

_PRIVATE = "synthetic-only-native-demo"
_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07)")


@dataclass
class _Terminal:
    """Keep terminal transport separate from the shared keyboard replay."""

    read: Callable[[], str]
    write: Callable[[str], object]
    resize: Callable[[int, int], object]
    status: Callable[[], int]


@contextmanager
def _Open(cli: Path, folder: Path, env: dict[str, str], screen: bool) -> Iterator[_Terminal]:
    """Start an 80 by 24 terminal with the real executable and a sanitized environment."""

    command = [str(cli), "shell", "--demo"]
    if not screen:
        command.append("--line")
    if os.name == "nt":
        backend = import_module("winpty.enums").Backend.ConPTY
        process = import_module("winpty").PtyProcess
        child = process.spawn(command, cwd=str(folder), env=env, dimensions=(24, 80), backend=backend)
        try:
            yield _Terminal(lambda: child.read(4096), child.write, child.setwinsize, child.wait)
        finally:
            child.close(force=True)
        return

    import pty
    import termios

    pid, master = pty.fork()
    if pid == 0:
        os.chdir(folder)
        termios.tcsetwinsize(0, (24, 80))
        os.execve(cli, command, env)

    def Read() -> str:
        """Decode partial UTF-8 reads without failing on a split character."""

        return os.read(master, 4096).decode("utf-8", errors="replace")

    try:
        yield _Terminal(
            Read, lambda text: os.write(master, text.encode()),
            lambda rows, cols: termios.tcsetwinsize(master, (rows, cols)),
            lambda: os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]),
        )
    finally:
        os.close(master)
        try:
            if not os.waitpid(pid, os.WNOHANG)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        except ChildProcessError:
            pass


def _Replay(terminal: _Terminal, action: str, panels: bool, screen: bool) -> None:
    """Check frames without saving a transcript or exposing terminal input in errors."""

    chunks: Queue[str | None] = Queue()

    def Pump() -> None:
        """Read blocking ConPTY and POSIX streams outside the deadline loop."""

        try:
            while part := terminal.read():
                chunks.put(part)
        except (EOFError, OSError):
            pass
        finally:
            chunks.put(None)

    def Expect(*markers: str) -> None:
        """Require one bounded response ending in a prompt, or EOF for the last action."""

        frame = ""
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                part = chunks.get(timeout=max(0.1, deadline - time.monotonic()))
            except Empty:
                break
            if part is None:
                if not markers:
                    return
                break
            frame += part
            if len(frame) > 131072 or _PRIVATE in frame or "Traceback (" in frame:
                raise RuntimeError("Unexpected terminal output")
            text = _CONTROL.sub("", frame)
            if screen and ("Draft >" in text or "demo>" in text):
                raise RuntimeError("Second command prompt")
            if markers and (screen or "demo>" in text) and all(key in text for key in markers):
                return
        raise RuntimeError(f"Missing terminal response for {markers}")

    threading.Thread(target=Pump, daemon=True).start()
    if screen:
        Expect("TKSBrokerAPI", "SANDBOX", "READ ONLY", "AAA", "tks>")
    else:
        Expect("DEMO", "SANDBOX", "READ ONLY", "AAA", "200 RUB")
    if screen and action == "exit":
        if os.name != "nt":
            terminal.write("\x1b[200~exit\r\x1b[201~")
            Expect("Paste ignored")
        terminal.write("time\r")
        Expect("F2 UTC")
        terminal.write("lang\r")
        Expect("F3 RU")
        terminal.write("lang\r")
        Expect("F3 EN")
        terminal.write("de\t")
        Expect("depth")
        terminal.write("\r")
        Expect("Order book")
        terminal.write("\x12")
        Expect("Find [")
        terminal.write("\r")
        Expect("depth")
        terminal.write("\x1b")
        Expect("Tab Next view")
        terminal.write("hel")
        Expect("hel")
        terminal.resize(36, 120)
        terminal.write("p\r")
        Expect("Commands")
        if panels:
            for key, check in (
                ("chart", "SMA2"), ("home", "warm-up"), ("monitor", "Bid 99"),
                ("pause", "PAUSED"), ("resume", "Monitoring"), ("refresh", "Bid 100"),
                ("refresh", "STALE"), ("refresh", "Bid 102"), ("reports", "allocation"),
                ("show calendar", "BBB"), ("show operations", "fee"), ("show positions", "reserved"),
            ):
                terminal.write(key + "\r")
                Expect(check)
        terminal.write("token\r")
        Expect("Number >")
        terminal.write("3")
        Expect("3")
        terminal.write("\x7f" if os.name != "nt" else "\b")
        terminal.write("2")
        Expect("2")
        terminal.write("\r")
        Expect("TKS_SANDBOX_TOKEN >")
        # Empty input cancels without contacting any provider.
        terminal.write("\r")
    elif action == "exit":
        terminal.write("help\r")
        Expect("Commands", "overview")
        terminal.write("tab\r")
        Expect("Focus view")
        terminal.resize(36, 120)
        terminal.write("history\r")
        Expect("History", "BUY")
        terminal.write("тест\r")
        Expect("Unavailable command")
        terminal.write("overview\r")
        Expect("Portfolio", "200 RUB")
        if panels:
            for key, check in (
                ("chart", "SMA2"), ("home", "2026-01-12"), ("i", "AAA"),
                ("monitor", "Bid 99"), ("pause", "PAUSED"), ("refresh", "PAUSED"), ("resume", "Bid 100"),
                ("refresh", "STALE"), ("refresh", "Bid 102"), ("reports", "orders"),
                ("show calendar", "BBB"), ("show operations", "fee"), ("show positions", "reserved"),
                ("overview", "200 RUB"),
            ):
                terminal.write(key + "\r")
                Expect(check)
        terminal.write("exit\r")
    elif action == "interrupt":
        terminal.write("\x03")
    else:
        terminal.write("\x1a\r" if os.name == "nt" else "\x04")
    Expect()
    if terminal.status() != (130 if action == "interrupt" else 0):
        raise RuntimeError(f"Unexpected {action} status")


def Check(venv: Path, wheel: Path, folder: Path, *, panels: bool = False) -> None:
    """Verify installed package bytes, redirected behavior and native keyboard input."""

    windows = os.name == "nt"
    binaries = venv / ("Scripts" if windows else "bin")
    python = binaries / ("python.exe" if windows else "python")
    cli = binaries / ("tksbrokerapi.exe" if windows else "tksbrokerapi")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "LANG"}}
    env.update(HOME=str(folder), USERPROFILE=str(folder), NO_COLOR="1", PYTHONUTF8="1", TKS_API_TOKEN=_PRIVATE)
    metadata = subprocess.check_output([
        python, "-IB", "-X", "utf8", "-c",
        (
            "import json, sys, sysconfig\n"
            "from tksbrokerapi.terminal_workspace import DemoWorkspace\n"
            "print(json.dumps([sys.version, sys.stdout.encoding, sysconfig.get_path('purelib'), DemoWorkspace().Render(80, 24)]))"
        ),
    ], cwd=folder, env=env, timeout=30)
    version, encoding, site, frame = json.loads(metadata)
    if not any("AAA  2 units  200 RUB" in line for line in frame):
        raise RuntimeError("The installed Python demo differs from the synthetic reference")
    with zipfile.ZipFile(wheel) as package:
        files = {path for path in package.namelist() if path.startswith("tksbrokerapi/") and not path.endswith("/")}
        if not {"tksbrokerapi/terminal_workspace.py", "tksbrokerapi/shell_cli.py"} <= files:
            raise RuntimeError("Incomplete demo archive")
        for path in files:
            if package.read(path) != (Path(site) / path).read_bytes():
                raise RuntimeError("Candidate and installed demo differ")
    print(platform.platform(), "ConPTY" if windows else "PTY", version, encoding, hashlib.sha256(wheel.read_bytes()).hexdigest())
    print("NO_COLOR, 80x24 help tab, 120x36 history Unicode overview exit, interrupt, EOF")
    redirected = subprocess.run(
        [cli, "shell", "--demo"], cwd=folder, input=b"", env=env, capture_output=True, timeout=45, check=False,
    )
    if redirected.returncode != 2 or redirected.stdout or b"TTY" not in redirected.stderr or _PRIVATE.encode() in redirected.stderr:
        raise RuntimeError("Redirected startup failed")
    redirected = subprocess.run(
        [cli, "shell"], cwd=folder, input=b"4\n", env=env, capture_output=True, timeout=45, check=False,
    )
    if redirected.returncode != 2 or redirected.stdout or _PRIVATE.encode() in redirected.stderr:
        raise RuntimeError("The interactive picker accepted a redirected session")
    print("PASS redirected demo and profile picker")
    env["TERM"] = "xterm-256color"
    for screen in (False, True):
        for action in ("exit", "interrupt", "eof"):
            with _Open(cli, folder, env, screen) as terminal:
                _Replay(terminal, action, panels, screen)
            if screen and action == "exit":
                print("PASS language, clock, private input cancellation" + (", bracketed paste" if not windows else ""))
            print(f"PASS {'screen' if screen else 'line'} {action}", flush=True)
    if any(folder.iterdir()):
        raise RuntimeError("Unexpected files left in disposable working directory")


def Main() -> None:
    """Report only the current native backend, with no inferred cross-platform passes."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("venv", type=Path)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--panels", action="store_true", help="Require charts, monitoring and report navigation.")
    args = parser.parse_args()
    try:
        with TemporaryDirectory() as work:
            Check(args.venv.resolve(), args.wheel.resolve(), Path(work), panels=args.panels)
    except ImportError:
        print("UNVERIFIED: native terminal backend missing", file=sys.stderr)
        raise SystemExit(77) from None


if __name__ == "__main__":
    Main()
