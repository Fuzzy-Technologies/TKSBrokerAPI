"""Run the same scoped quality checks in an isolated Linux environment and on pull requests."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tksbrokerapi import TKSEnums

    method_limits: dict[str, int] = TKSEnums.TKS_METHOD_LIMITS
    production_url: str = TKSEnums.TKS_PRODUCTION_REST_URL
    sandbox_url: str = TKSEnums.TKS_SANDBOX_REST_URL

ROOT = Path(__file__).resolve().parents[2]
QUALITY = ROOT / ".github/quality"
CORE = "tksbrokerapi/TKSBrokerAPI.py"
MIN_BRANCH_PERCENT = {
    "_OptionalQuotation": 100,
    "TinkoffBrokerServer._OrderAccepted": 100,
    "TinkoffBrokerServer.SendAPIRequest": 75,
    "TinkoffBrokerServer.Trade": 70,
    "TinkoffBrokerServer.Order": 65,
    "TinkoffBrokerServer.CloseTrades": 75,
}


def Runtime() -> str:
    """Choose one representative interpreter per product series for the Linux quality job."""

    source = (ROOT / "tksbrokerapi/_version.py").read_text(encoding="utf-8").strip()
    match = re.fullmatch(r"""__version__\s*=\s*(["'])([0-9]+\.[0-9]+)\1""", source)
    versions = {"1.6": "3.13", "2.0": "3.14"}

    if not match or match[2] not in versions:
        raise SystemExit("Select and pin the quality runtime for this package series")

    return versions[match[2]]


def Prepare(pins: Path) -> None:
    """Require the complete pinned runtime closure before installing analysis tools."""

    if sys.prefix == sys.base_prefix:
        raise SystemExit("Use a fresh virtual environment for the quality checks")

    resolved = subprocess.run(
        ["uv", "pip", "compile", "--python", sys.executable, "--no-header", "--no-annotate",
         "-c", pins, "requirements.txt"],
        cwd=ROOT, check=True, text=True, stdout=subprocess.PIPE,
    )

    if resolved.stdout.splitlines() != pins.read_text(encoding="utf-8").splitlines():
        raise SystemExit(f"Runtime dependencies changed. Regenerate and review {pins.name}")

    subprocess.run(
        ["uv", "pip", "install", "--python", sys.executable, "-r", pins, "-r", QUALITY / "tools.txt"],
        cwd=ROOT, check=True,
    )
    subprocess.run(["uv", "pip", "check", "--python", sys.executable], cwd=ROOT, check=True)


def CheckBranches(report: Path) -> None:
    """Keep each critical function above its own measured baseline floor."""

    functions = json.loads(report.read_text(encoding="utf-8"))["files"][CORE]["functions"]
    failures = []

    for name, minimum in MIN_BRANCH_PERCENT.items():
        if name not in functions:
            failures.append(f"{name} is missing from branch coverage")
            continue

        summary = functions[name]["summary"]
        covered, total = summary["covered_branches"], summary["num_branches"]
        result = f"{name} covers {covered}/{total} branches (minimum {minimum}%)"
        print(result)

        if not total or 100 * covered < minimum * total:
            failures.append(f"{result}, missing {functions[name]['missing_branches']}")

    if failures:
        raise SystemExit("\n".join(failures))


def Check() -> None:
    """Lint the Python tree, type-check the contract boundaries and measure offline tests."""

    python = [sys.executable, "-m"]
    subprocess.run(
        [*python, "ruff", "check", "--isolated", "--no-cache", "--select",
         "E101,E401,E711,E712,E713,E714,E72,E74,E9,F52,F63,F7,F82,PLE,W191,W292",
         "tksbrokerapi", "tests", ".github/scripts", "setup.py"],
        cwd=ROOT, check=True,
    )

    with TemporaryDirectory(prefix="tks-quality-") as directory:
        work = Path(directory)
        subprocess.run(
            [*python, "mypy", "--strict", "--cache-dir", work / "types",
             "tksbrokerapi/TKSEnums.py", ".github/scripts/sandbox_alive.py", ".github/scripts/quality.py"],
            cwd=ROOT, check=True,
        )

        for folder in ("tksbrokerapi", "tests"):
            shutil.copytree(ROOT / folder, work / folder, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))

        shutil.copytree(ROOT / "docs" / "adr", work / "tests" / "_adr")

        for guide in ("docs/exit-codes.md", "docs/ru/exit-codes.md"):
            (work / "tests" / guide).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / guide, work / "tests" / guide)

        # Combine coverage from every worker before applying the existing branch floors.
        (work / ".coveragerc").write_text(f"[run]\ninclude = {CORE}\n", encoding="utf-8")
        subprocess.run(
            [*python, "pytest", "-q", "--disable-socket", "-n", "auto", "--cov", "--cov-branch",
             "--cov-report=json:coverage.json", "-k", "not Performance", "tests"],
            cwd=work, check=True,
        )
        CheckBranches(work / "coverage.json")


def Main() -> None:
    """Separate the offline gate from installation and the current advisory lookup."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("runtime", "prepare", "check", "audit"))
    action = parser.parse_args().action
    runtime = Runtime()
    pins = QUALITY / f"linux-{runtime}.txt"

    if action == "runtime":
        print(runtime)

    elif f"{sys.version_info.major}.{sys.version_info.minor}" != runtime:
        raise SystemExit(f"The quality environment needs CPython {runtime}")

    elif action == "prepare":
        Prepare(pins)

    elif action == "check":
        Check()

    else:
        subprocess.run(
            [sys.executable, "-I", "-m", "pip_audit", "--strict", "--disable-pip", "--no-deps", "-r", pins],
            cwd=ROOT, check=True,
        )


if __name__ == "__main__":
    Main()
