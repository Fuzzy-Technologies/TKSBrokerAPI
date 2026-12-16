"""Explicit shell entry point. Batch invocations never import the workspace."""

import sys
from collections.abc import Sequence
from importlib import import_module
from inspect import signature

_HELP = (
    "Usage: tksbrokerapi shell --demo [--line]\n"
    "Open the read-only offline demo with synthetic data in a full-screen terminal.\n"
    "Use --line for plain text. Both modes require a TTY. Type help or exit.\n"
    "       tksbrokerapi shell --live-read-only\n"
    "View one live T-Invest account in a VT terminal. Set TKS_READONLY_TOKEN and TKS_ACCOUNT_ID.\n"
    "Install tksbrokerapi[terminal] for streaming. Trading is disabled."
)


def RunShell(arguments: Sequence[str]) -> int:
    """Run only an explicitly selected mode. Never fall back to another account or environment."""

    if tuple(arguments) in (("-h",), ("--help",)):
        print(_HELP)
        return 0

    live = tuple(arguments) == ("--live-read-only",)
    if not live and tuple(arguments) not in (("--demo",), ("--demo", "--line")):
        # Never echo rejected values, which could contain credentials.
        print(_HELP, file=sys.stderr)
        return 2

    if not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout)):
        print("The shell needs a TTY on stdin and stdout. Use shell --help for usage.", file=sys.stderr)
        return 2

    try:
        if live:
            run = import_module("tksbrokerapi.terminal_live").RunLive
        else:
            run = import_module("tksbrokerapi.terminal_workspace").RunDemo
        options = {"line": True} if "--line" in arguments else {}
        signature(run).bind(**options)

    except (ImportError, AttributeError, TypeError, ValueError):
        mode = "Live view" if live else "Demo"
        print(f"{mode} unavailable. Install a matching TKSBrokerAPI build with the terminal workspace.", file=sys.stderr)
        return 2

    try:
        return int(run(**options))

    except EOFError:
        return 0

    except KeyboardInterrupt:
        return 130
