"""Experimental, read-only terminal adapters for #323. All data is synthetic."""

import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import cast

from tksbrokerapi.domain.money import Money
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Deal, DealKind, Projection, QueryDeals

DELAY = 0.25
POLL = 0.02
_CLEAR = "\033[2J\033[H"
DEALS = QueryDeals((
    Deal("purchase", DealKind.BUY, Money(-100, "RUB"), posted=True),
    Deal("charge", DealKind.BROKER_FEE, Money(-1, "RUB"), posted=True),
))
_QUOTES = (
    Projection("depth", {"bid": 99, "ask": 101}),
    Projection("depth", {"bid": 100, "ask": 101}),
)


class Session:
    """One selected instrument, one bounded draft and at most one scheduled update."""

    def __init__(self) -> None:
        """Start on the recorded portfolio without querying a broker."""

        self.view = "p"
        self.revision = 0
        self.status = "ready"
        self.stale = False
        self.draft = ""
        self.deadline: float | None = None

    def Key(self, key: str, now: float) -> None:
        """Apply one exact local binding at a monotonic timestamp in seconds."""

        self.Tick(now)

        if key in ("p", "d", "o", "h", "e"):
            self.view = key
            self.status = "ready"

        elif key == "x":
            self.draft = (self.draft + key)[:8]

        elif key == "r":
            if self.deadline is None:
                self.deadline = now + DELAY
                self.stale = True

            self.status = "waiting"

        elif key == "c":
            self.status = "idle" if self.deadline is None else "cancelled"
            self.deadline = None

        else:
            self.status = "blocked: read only" if key == "b" else "unknown key"

    def Tick(self, now: float) -> bool:
        """Publish the next recorded quote once, unless cancellation won the race."""

        if self.deadline is None or now < self.deadline:
            return False

        self.deadline = None
        self.revision += 1
        self.stale = False
        self.status = "updated"

        return True

    def Paint(self, columns: int, rows: int) -> str:
        """Render the same monochrome keyboard view for every adapter."""

        quote = _QUOTES[self.revision % len(_QUOTES)].data
        summary = cast(Mapping[str, Mapping[str, object]], DEALS.data["summary"])
        details = {
            "p": "portfolio AAA quantity 2",
            "d": f"depth AAA bid {quote['bid']} ask {quote['ask']}",
            "o": "open orders AAA none",
            "h": f"deals RUB buy {summary['buyTotal']['rub']} fee {summary['brokerCom']['rub']}",
        }

        if self.view == "e":
            import hashlib

            export = SerializeProjection(DEALS.name, DEALS.data)
            body = hashlib.sha256(export.encode()).hexdigest()

        else:
            body = details[self.view]

        freshness = "STALE" if self.stale else "FRESH"

        return "\n".join((
            "Demo | SANDBOX | account A | READ ONLY | AAA",
            f"{columns}x{rows} rev {self.revision} {freshness}",
            body,
            self.status,
            "p portfolio d depth o orders h deals e export hash",
            "x draft r refresh c cancel b blocked q quit",
            f"key> {self.draft}",
        ))


def Repl(session: Session) -> None:
    """Offer a line-at-a-time fallback. Apply due events only on submitted input."""

    while True:
        try:
            line = input(session.Paint(80, 24))

        except EOFError:
            return

        if line == "q":
            return

        session.Key(line, time.monotonic())


def _Poll(session: Session, read: Callable[[], str], clear: str) -> None:
    """Refresh the PTY on a keyboard, timer or window-size change."""

    previous = None

    while True:
        size = os.get_terminal_size()
        painted = session.Paint(*size)

        if previous != painted:
            print(clear + painted, end="", flush=True)
            previous = painted

        key = read()

        if key == "q":
            return

        now = time.monotonic()
        if key:
            session.Key(key, now)

        else:
            session.Tick(now)


def _Plain(session: Session) -> None:
    """POSIX standard-library reference with unconditional terminal restoration."""

    import select
    import termios
    import tty

    def Read() -> str:
        """Poll one ASCII command without line buffering."""

        if not select.select([sys.stdin], [], [], POLL)[0]:
            return ""

        return os.read(sys.stdin.fileno(), 1).decode("ascii", "replace") or "q"

    previous = tty.setcbreak(sys.stdin.fileno())

    try:
        _Poll(session, Read, _CLEAR)

    finally:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, previous)
        print()


def _Keys(session: Session) -> None:
    """Use Blessed for terminal capabilities, key decoding and mode restoration."""

    from blessed import Terminal

    term = Terminal()

    with term.cbreak(), term.fullscreen():
        # Blessed also suppresses cursor capabilities when NO_COLOR is set.
        _Poll(session, lambda: str(term.inkey(timeout=POLL)), term.home + term.clear or _CLEAR)


async def _Prompt(session: Session) -> None:
    """Use prompt_toolkit for input and invalidation, Rich for plain text layout."""

    from io import StringIO

    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from rich.console import Console
    from rich.text import Text

    bindings = KeyBindings()
    console = Console(file=StringIO(), force_terminal=False)

    @bindings.add("<any>")
    def Press(event: KeyPressEvent) -> None:
        """Leave the application or pass the exact key through."""

        if event.data == "q":
            event.app.exit()

        else:
            session.Key(event.data, time.monotonic())

    def Render() -> str:
        """Feed the text layout to the full-screen control."""

        size = os.get_terminal_size()

        with console.capture() as capture:
            console.print(Text(session.Paint(*size)), width=size.columns, end="")

        return capture.get()

    def Refresh(_app: Application[None]) -> None:
        """Publish a due update before measuring and painting the text."""

        session.Tick(time.monotonic())

    app: Application[None] = Application(
        layout=Layout(Window(FormattedTextControl(Render))), key_bindings=bindings,
        full_screen=True, refresh_interval=POLL, before_render=Refresh,
    )

    await app.run_async()


async def _Textual(session: Session) -> None:
    """Delegate key events, resizing, timers and repaint to Textual."""

    from textual.app import App, ComposeResult
    from textual.events import Key, Resize
    from textual.widgets import Static

    class Demo(App[None]):
        """Wrap the recorded view in one full-screen widget."""

        def compose(self) -> ComposeResult:
            """Build one non-markup surface."""

            yield Static(markup=False)

        def on_mount(self) -> None:
            """Wake the delayed update on the same cadence as the other adapters."""

            self.set_interval(POLL, self._Refresh)
            self._Draw()

        def _Draw(self) -> None:
            """Display the current frame at the actual terminal size."""

            self.query_one(Static).update(session.Paint(*self.size))

        def _Refresh(self) -> None:
            """Avoid repainting idle frames."""

            if session.Tick(time.monotonic()):
                self._Draw()

        def on_resize(self, event: Resize) -> None:
            """Keep selection and draft across geometry changes."""

            self.query_one(Static).update(session.Paint(*event.size))

        def on_key(self, event: Key) -> None:
            """Dispatch one recorded key without a command interpreter."""

            if event.character == "q":
                self.exit()

            else:
                session.Key(event.character or "", time.monotonic())
                self._Draw()

    await Demo().run_async()


def _Offline(event: str, _args: tuple[object, ...]) -> None:
    """Reject network access in the experiment while permitting local event-loop pipes."""

    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError("offline prototype")


def Main() -> None:
    """Start one terminal experiment in its own process with networking disabled."""

    sync = {"plain": _Plain, "keys": _Keys, "repl": Repl}
    asynchronous = {"prompt": _Prompt, "textual": _Textual}

    if len(sys.argv) != 2 or sys.argv[1] not in sync.keys() | asynchronous.keys() or not (
        sys.stdin.isatty() and sys.stdout.isatty()
    ):
        sys.exit("Use a terminal and select plain, keys, prompt, textual or repl")

    engine = sys.argv[1]

    if engine in asynchronous:
        import asyncio

        # On Windows the stdlib wakeup pair needs a local bind during loop creation.
        # Enter the runner first, then guard even the optional toolkit imports.
        with asyncio.Runner() as runner:
            sys.addaudithook(_Offline)
            runner.run(asynchronous[engine](Session()))

    else:
        sys.addaudithook(_Offline)
        sync[engine](Session())


if __name__ == "__main__":
    Main()
