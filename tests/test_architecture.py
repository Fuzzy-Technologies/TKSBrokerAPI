"""Verify the import direction of the provider-neutral core in the actual package under test."""

import ast
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

import tksbrokerapi

CORE = (
    "client", "configuration", "connectors.contract", "account_discovery", "buying_power", "execution", "ledger", "projections",
)
INFRASTRUCTURE = (
    "socket", "socketserver", "ssl", "ftplib", "smtplib", "imaplib", "poplib",
    "http.client", "http.server", "urllib.request", "xmlrpc.client", "xmlrpc.server",
    "asyncio.*", "asyncio.streams", "asyncio.open_connection", "asyncio.open_unix_connection",
    "asyncio.start_server", "asyncio.start_unix_server",
    "logging.*", "logging.basicConfig", "logging.config", "logging.handlers",
    "logging.FileHandler", "logging.StreamHandler",
)


def _ModuleAliases(tree: ast.Module) -> dict[str, set[str]]:
    """Keep every module bound to a local name, including aliases reused in separate functions."""

    families = {path.partition(".")[0] for path in INFRASTRUCTURE if "." in path}
    aliases: dict[str, set[str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for entry in node.names:
                # Without an alias, importing a submodule binds its top-level package.
                bound = entry.name if entry.asname else entry.name.partition(".")[0]

                if bound in families:
                    aliases.setdefault(entry.asname or bound, set()).add(bound)

    return aliases


def _ForbiddenImports(module: str, source: str) -> list[str]:
    """Resolve static imports, including aliases and deferred imports inside methods."""

    package = module.rpartition(".")[0]
    allowed = ["tksbrokerapi.domain"]

    if not module.startswith("tksbrokerapi.domain."):
        # Every permitted local dependency is itself checked, including the package initializers.
        allowed.extend(f"tksbrokerapi.{name}" for name in CORE)

    tree = ast.parse(source, filename=module)
    aliases = _ModuleAliases(tree)
    violations = []

    for statement in tree.body:
        dependencies = allowed.copy()

        if module == "tksbrokerapi.overview" and isinstance(statement, ast.FunctionDef):
            if statement.name in ("ReadOverview", "_RunCommand"):
                dependencies.append("tksbrokerapi.presentation.serialization")

            if statement.name == "_RunCommand":
                dependencies.extend(("tksbrokerapi.presentation.renderers", "tksbrokerapi._cli_status"))

        for node in ast.walk(statement):
            if isinstance(node, ast.Import):
                names = [entry.name for entry in node.names]

            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                names = [f"{base}.{entry.name}" for entry in node.names]

            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                names = [f"{name}.{node.attr}" for name in sorted(aliases[node.value.id])]

            else:
                continue

            for name in names:
                if name.partition(".")[0] in sys.stdlib_module_names:
                    if not any(name == path or name.startswith(path + ".") for path in INFRASTRUCTURE):
                        continue

                elif any(name == path or name.startswith(path + ".") for path in dependencies):
                    continue

                violations.append(f"{module}:{node.lineno} imports {name}")

    return violations


def test_CoreDependencyDirection() -> None:
    """Keep the core independent of concrete brokers, transports, logging setup and rendering."""

    root = Path(tksbrokerapi.__file__).resolve().parent
    assert (root / "domain" / "__init__.py").is_file(), "The installed distribution lost its domain package"
    modules = (*CORE, "overview", "__init__", "connectors.__init__")
    sources = [root / (name.replace(".", "/") + ".py") for name in modules]
    sources.extend(sorted((root / "domain").rglob("*.py")))
    violations = []

    for source in sources:
        module = ".".join(source.relative_to(root.parent).with_suffix("").parts)
        violations.extend(_ForbiddenImports(module, source.read_text(encoding="utf-8")))

    assert not violations, "Move dependencies to a connector or application entry point:\n" + "\n".join(violations)


@pytest.mark.parametrize(("module", "source", "dependency"), [
    ("connectors.contract", "from . import tinvest as adapter", "tksbrokerapi.connectors.tinvest"),
    ("domain.money", "from .. import UniLogger", "tksbrokerapi.UniLogger"),
    ("domain.market", "from ..projections import View", "tksbrokerapi.projections.View"),
    ("ledger", "from .helpers import Load", "tksbrokerapi.helpers.Load"),
    ("execution", "import math, requests as transport", "requests"),
    ("client", "from urllib import request", "urllib.request"),
    ("configuration", "from logging.config import dictConfig", "logging.config.dictConfig"),
    ("domain.money", "from logging import basicConfig as setup", "logging.basicConfig"),
    ("domain.money", "import logging as log\nlog.basicConfig()", "logging.basicConfig"),
    ("client", (
        'def Setup():\n    """Configure."""\n\n    import logging as lib\n    lib.basicConfig()\n\n\n'
        'def Lock():\n    """Synchronize."""\n\n    import asyncio as lib\n    return lib.Lock()'
    ), "logging.basicConfig"),
    ("client", "from asyncio import open_connection as dial", "asyncio.open_connection"),
    ("client", "import asyncio as loop\nconnect = loop.open_connection", "asyncio.open_connection"),
    ("ledger", "import asyncio.locks\nconnect = asyncio.open_connection", "asyncio.open_connection"),
    ("client", "import asyncio.events\nserve = asyncio.start_server", "asyncio.start_server"),
    ("execution", "from smtplib import SMTP", "smtplib.SMTP"),
    ("ledger", "import ftplib as remote", "ftplib"),
    ("domain.market", "from socketserver import TCPServer", "socketserver.TCPServer"),
    ("configuration", "from http import server as endpoint", "http.server"),
    ("client", "from asyncio.streams import start_server", "asyncio.streams.start_server"),
    ("client", "from asyncio import *", "asyncio.*"),
    ("projections", "if TYPE_CHECKING:\n    import pricegenerator", "pricegenerator"),
    ("overview", 'def QueryOverview():\n    """Read."""\n\n    from .presentation.renderers import Renderers',
     "tksbrokerapi.presentation.renderers.Renderers"),
])
def test_RejectCoupling(module: str, source: str, dependency: str) -> None:
    """Detect leaked adapters at the original call site without importing the synthetic dependency."""

    errors = _ForbiddenImports(f"tksbrokerapi.{module}", source)
    assert len(errors) == 1 and errors[0].endswith(f" imports {dependency}"), f"Missed dependency: {source}"


def test_AllowNeutralHelpers() -> None:
    """Leave standard data types, synchronization and URL parsing available to the core."""

    source = (
        "import logging as log, asyncio as tasks\n"
        "import asyncio.locks as sync\n"
        "from urllib.parse import urlsplit\n"
        "from http import HTTPStatus\n"
        "from .domain.money import Money as Amount\n"
        "lock, event, logger_type = tasks.Lock(), sync.Event(), log.Logger"
    )
    assert not _ForbiddenImports("tksbrokerapi.client", source), "A neutral import was treated as infrastructure"
