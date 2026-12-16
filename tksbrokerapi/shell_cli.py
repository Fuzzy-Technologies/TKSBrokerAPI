"""Explicit offline shell entry point. Batch invocations never import the workspace."""

import sys
from collections.abc import Sequence
from importlib import import_module
from inspect import signature

_HELP = (
    "Usage: tksbrokerapi shell --demo [--line]\n"
    "Open the read-only offline demo with synthetic data in a full-screen terminal.\n"
    "Use --line for plain text. Both modes require a TTY. Type help or exit."
)


def RunShell(arguments: Sequence[str]) -> int:
    """Run only the offline demo, returning 2 for invalid usage and 130 on interruption."""

    if tuple(arguments) in (("-h",), ("--help",)):
        print(_HELP)
        return 0

    if tuple(arguments) not in (("--demo",), ("--demo", "--line")):
        # Never echo rejected values, which could contain credentials.
        print(_HELP, file=sys.stderr)
        return 2

    if not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout)):
        print("The demo needs a TTY on stdin and stdout. Use shell --help for usage.", file=sys.stderr)
        return 2

    try:
        run = import_module("tksbrokerapi.terminal_workspace").RunDemo
        options = {"line": True} if "--line" in arguments else {}
        signature(run).bind(**options)

    except (ImportError, AttributeError, TypeError, ValueError):
        print("Demo unavailable. Install a matching TKSBrokerAPI build with the terminal workspace.", file=sys.stderr)
        return 2

    try:
        return int(run(**options))

    except EOFError:
        return 0

    except KeyboardInterrupt:
        return 130
