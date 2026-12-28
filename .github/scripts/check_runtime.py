"""Install and test the 2.x distributions on CPython 3.14 and 3.15.

Run ``python -m build --sdist --wheel`` once in a clean checkout. For each
interpreter, run ``python -I .github/scripts/check_runtime.py dist``.
The Linux, Windows and macOS jobs check native dependency wheels and console
entry points. The Linux minimum runtime also checks the container.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import venv
import zipfile
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


def PackageVersion(archive: Path) -> str:
    """Reject missing or ambiguous metadata before an installer can rebuild the source package."""

    if archive.suffix == ".whl":
        with zipfile.ZipFile(archive) as wheel:
            metadata, = [name for name in wheel.namelist() if name.endswith(".dist-info/METADATA")]
            raw = wheel.read(metadata)

    else:
        with tarfile.open(archive, "r:gz") as source:
            metadata, = [name for name in source.getnames() if name.count("/") == 1 and name.endswith("/PKG-INFO")]
            raw = source.extractfile(metadata).read()

    fields = BytesParser().parsebytes(raw, headersonly=True)

    if fields.get_all("Requires-Python") != [">=3.14"] or fields.get("Name", "").lower() != "tksbrokerapi":
        raise ValueError(f"{archive.name} has an unexpected package name or Python requirement")

    version, = fields.get_all("Version", [])

    return version


def StageTests(work: Path) -> None:
    """Copy the offline suite without manual broker scripts or checkout caches."""

    tests = work / "tests"
    scripts = Path(".github/scripts/functional")
    excluded = ["sandbox_*.py", "live_*.py", "test_owner_overview.py", "__pycache__", ".pytest_cache"]

    if sys.platform in {"linux", "win32"}:
        shutil.copytree(ROOT / scripts, work / scripts, ignore=shutil.ignore_patterns("__pycache__"))

    else:
        excluded.append("test_functional_alive_*.py")

    shutil.copytree(
        ROOT / "tests",
        tests,
        # Source quality runs test_owner_overview.py with the live_readonly.py helper it imports.
        ignore=shutil.ignore_patterns(*excluded),
    )

    for guide in ("docs/exit-codes.md", "docs/ru/exit-codes.md"):
        (work / "tests" / guide).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / guide, work / "tests" / guide)

    shutil.copyfile(Path(__file__).with_name("installed_origin.py"), tests / "test_installed_origin.py")


def CheckPackage(archive: Path, work: Path, version: str) -> None:
    """Check cold console startup, the public import and the installed offline test suite."""

    env = work / "env"
    venv.create(env, with_pip=True)
    binaries = env / ("Scripts" if os.name == "nt" else "bin")
    python = binaries / ("python.exe" if os.name == "nt" else "python")
    cli = binaries / ("tksbrokerapi.exe" if os.name == "nt" else "tksbrokerapi")
    dependencies = [archive, "-r", ROOT / "requirements-test.txt"]

    subprocess.run([python, "-I", "-m", "pip", "install", *dependencies], cwd=work, check=True)
    subprocess.run([python, "-I", "-m", "pip", "check"], cwd=work, check=True)

    # The worker bootstrap starts a separate interpreter without the controller's -I flag.
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONSAFEPATH="1")
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)

    startup = work / "startup"
    startup.mkdir()
    blocked = startup / "TKSBrokerAPI.log"

    for read_only in (False, True):
        if read_only:
            # Even privileged runners cannot open this directory as a rotating log file.
            blocked.mkdir()

            if os.name != "nt":
                startup.chmod(0o555)

        try:
            for option, expected in (("--version", f"v{version}\n"), ("--help", "--sandbox")):
                result = subprocess.run(
                    [cli, option], cwd=startup, env=environment, check=True, capture_output=True, encoding="utf-8",
                )

                if result.stderr or expected not in result.stdout:
                    raise RuntimeError(f"{archive.name} {option} failed: {result.stderr or result.stdout}")

                if set(startup.iterdir()) != ({blocked} if read_only else set()):
                    raise RuntimeError(f"{archive.name} {option} wrote files during startup")

        finally:
            if read_only and os.name != "nt":
                startup.chmod(0o700)

    subprocess.run([python, "-I", "-c", "from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer"], cwd=work, check=True)
    def CheckFailure(entry: list[Path | str], status: int, symbol: str) -> None:
        """Reject extra diagnostics, private inputs and accidental successful exits."""

        result = subprocess.run(
            entry, check=False, cwd=work, env=environment, capture_output=True, encoding="utf-8", timeout=60,
        )

        if (
            result.returncode != status or result.stdout or not result.stderr.startswith(f"{status} {symbol} ")
            or len(result.stderr.splitlines()) != 1 or "Traceback" in result.stderr or "private-input" in result.stderr
        ):
            raise RuntimeError(f"The installed command lost the {symbol} exit or stream contract")

    invalid = startup / "bad.json"
    invalid.write_text("{}", encoding="utf-8")

    for entry in ([cli], [python, "-I", "-m", "tksbrokerapi"], [python, "-I", "-m", "tksbrokerapi.TKSBrokerAPI"]):
        CheckFailure([*entry, "overview", invalid], 8, "PLATFORM_INVALID_DATA")

    CheckFailure([python, "-I", "-m", "tksbrokerapi.overview", "missing.json"], 9, "PLATFORM_IO_ERROR")
    CheckFailure([cli, "--invalid-private-input"], 2, "PLATFORM_USAGE")

    # Capture the shell status before any later command can overwrite it.
    environment["PATH"] = str(binaries) + os.pathsep + environment.get("PATH", "")

    if os.name == "nt":
        command = ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                   "tksbrokerapi overview missing.json; $status = $LASTEXITCODE; exit $status"]

    else:
        command = ["bash", "-c", 'status=0; tksbrokerapi overview missing.json || status=$?; exit "$status"']

    CheckFailure(command, 9, "PLATFORM_IO_ERROR")
    print(f"Verified CLI aliases and {command[0]} exit capture for {archive.name}", flush=True)

    StageTests(work)
    subprocess.run(
        [python, "-I", "-X", "utf8", "-m", "pytest", "-q", "--disable-socket", "-n", "auto",
         "-k", "not Performance", "tests"],
        cwd=work, env=environment, check=True,
    )


def Main() -> None:
    """Use one wheel and one source archive from the same package build."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    args = parser.parse_args()
    directory = args.dist.resolve()
    wheels = list(directory.glob("*.whl"))
    archives = list(directory.glob("*.tar.gz"))

    if len(wheels) != 1 or len(archives) != 1:
        raise ValueError(f"Expected one wheel and one source distribution in {directory}")

    wheel, source = wheels[0], archives[0]
    version = PackageVersion(wheel)

    if version != PackageVersion(source):
        raise ValueError("The wheel and source versions differ")

    for archive in (wheel, source):
        print(f"Checking {archive.name} on {sys.version}", flush=True)

        with TemporaryDirectory(prefix="tks-runtime-") as directory_name:
            CheckPackage(archive, Path(directory_name), version)


if __name__ == "__main__":
    Main()
