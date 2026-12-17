"""Keep modes explicit and never reuse a token across sessions."""

import sys
from collections.abc import Sequence
from importlib import import_module
from inspect import signature
from typing import Any

_HELP = (
    "Usage: tksbrokerapi shell  (interactive profile picker)\n"
    "       tksbrokerapi shell --demo [--line]\n"
    "       tksbrokerapi shell --live-read-only\n"
    "Choose 1 Demo, 2 Sandbox, 3 Read only or 4 Live. Use mode to change profile.\n"
    "Use token to select a profile and enter a replacement token privately.\n"
    "The direct read-only entry requires TKS_READONLY_TOKEN and TKS_ACCOUNT_ID.\n"
    "Install tksbrokerapi[terminal] for streaming. Press F1 for help."
)


def RunShell(arguments: Sequence[str]) -> int:
    """Never start a trading profile from flags, redirected input or a demo fallback."""

    args = tuple(arguments)
    if args in (("-h",), ("--help",)):
        print(_HELP)
        return 0
    if args not in ((), ("--demo",), ("--demo", "--line"), ("--live-read-only",)):
        print(_HELP, file=sys.stderr)
        return 2
    if not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout)):
        print("The shell needs a TTY on stdin and stdout. Use shell --help for usage.", file=sys.stderr)
        return 2

    try:
        lang = "en"
        replace_token = False
        while True:
            profile = None
            if not args:
                profiles = import_module("tksbrokerapi.terminal_profiles")
                profile = profiles.ChooseProfile(lang, replace_token=replace_token)
                if profile is None:
                    return 0
            demo = args[:1] == ("--demo",) or (profile is not None and profile.mode == "demo")
            if demo:
                run = import_module("tksbrokerapi.terminal_workspace").RunDemo
                options: dict[str, Any] = {"line": True} if "--line" in args else {}
            else:
                run = import_module("tksbrokerapi.terminal_live").RunLive
                options = {"profile": profile, "lang": lang} if profile is not None else {}
            signature(run).bind(**options)
            result = int(run(**options))
            del profile, options
            if result not in (75, 76, 77, 78):
                return result
            lang = "ru" if result in (76, 78) else "en"
            replace_token = result in (77, 78)
            args = ()
    except (ImportError, AttributeError, TypeError, ValueError):
        print("Install a matching TKSBrokerAPI build with the terminal workspace.", file=sys.stderr)
        return 2
    except EOFError:
        return 0
    except KeyboardInterrupt:
        return 130
