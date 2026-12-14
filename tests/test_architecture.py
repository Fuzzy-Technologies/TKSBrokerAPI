"""Verify the import direction of the provider-neutral core in the actual package under test."""

import ast
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

import tksbrokerapi

CORE = (
    "client", "configuration", "connectors.contract", "buying_power", "execution", "ledger", "projections",
)
INFRASTRUCTURE = ("socket", "http.client", "urllib.request", "xmlrpc.client", "logging.config", "logging.handlers")


def _ForbiddenImports(module: str, source: str) -> list[str]:
    """Resolve static imports, including aliases and deferred imports inside methods."""

    package = module.rpartition(".")[0]
    allowed = ["tksbrokerapi.domain"]

    if not module.startswith("tksbrokerapi.domain."):
        # Every permitted local dependency is itself checked, including the package initializers.
        allowed.extend(f"tksbrokerapi.{name}" for name in CORE)

    violations = []

    for statement in ast.parse(source, filename=module).body:
        dependencies = allowed.copy()

        if module == "tksbrokerapi.overview" and isinstance(statement, ast.FunctionDef):
            if statement.name in ("ReadOverview", "_RunCommand"):
                dependencies.append("tksbrokerapi.presentation.serialization")

            if statement.name == "_RunCommand":
                dependencies.append("tksbrokerapi.presentation.renderers")

        for node in ast.walk(statement):
            if isinstance(node, ast.Import):
                names = [entry.name for entry in node.names]

            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                names = [f"{base}.{entry.name}" for entry in node.names]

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
    ("projections", "if TYPE_CHECKING:\n    import pricegenerator", "pricegenerator"),
    ("overview", 'def QueryOverview():\n    """Read."""\n\n    from .presentation.renderers import Renderers',
     "tksbrokerapi.presentation.renderers.Renderers"),
])
def test_RejectCoupling(module: str, source: str, dependency: str) -> None:
    """Detect leaked adapters at the original call site without importing the synthetic dependency."""

    errors = _ForbiddenImports(f"tksbrokerapi.{module}", source)
    assert len(errors) == 1 and errors[0].endswith(f" imports {dependency}"), f"Missed dependency: {source}"
