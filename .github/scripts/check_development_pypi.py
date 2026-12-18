"""Check a development or stable release on public PyPI without registry writes."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
import venv
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen


def ReadRelease(version: str) -> dict[str, Any] | None:
    """Only an explicit 404 at the requested PyPI endpoint establishes absence."""

    url = f"https://pypi.org/pypi/tksbrokerapi/{version}/json"

    try:
        with urlopen(url, timeout=10) as response:
            if response.status != 200 or response.url != url:
                raise ValueError("Unexpected PyPI response")

            data: dict[str, Any] = json.load(response)

    except HTTPError as error:
        if error.code == 404 and error.url == url:
            error.close()

            return None

        raise

    if data["info"]["name"].lower() != "tksbrokerapi" or data["info"]["version"] != version:
        raise ValueError("PyPI returned a different project or version")

    return data


def WaitForFiles(version: str, expected: dict[str, str]) -> None:
    """Allow delayed visibility of files, stopping immediately on divergent content."""

    for attempt in range(12):
        if attempt:
            time.sleep(5)

        release = ReadRelease(version)

        if release is None:
            continue

        pending = expected.copy()

        for item in release["urls"]:
            name = item["filename"]

            if name not in pending or item["yanked"] or item["digests"]["sha256"] != pending.pop(name):
                raise ValueError("Unexpected, duplicate, yanked or mismatched distribution on PyPI")

        if not pending:
            print(f"Verified PyPI {version} SHA-256 values {expected}")

            return

    raise TimeoutError("The complete release did not appear on PyPI")


def CheckInstallation(version: str, wheel: str, digest: str) -> None:
    """Install from the public index outside the checkout and verify pip's selected wheel."""

    with TemporaryDirectory(prefix="tks-pypi-") as directory:
        work = Path(directory)
        venv.create(work / "env", with_pip=True)
        binaries = work / "env" / ("Scripts" if os.name == "nt" else "bin")
        python = binaries / ("python.exe" if os.name == "nt" else "python")
        cli = binaries / ("tksbrokerapi.exe" if os.name == "nt" else "tksbrokerapi")
        report = work / "install.json"
        environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
        environment.update(PIP_CONFIG_FILE=os.devnull, PYTHONUTF8="1", HOME=directory)
        pip = [str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check"]
        subprocess.run(
            [*pip, "install", "--no-cache-dir", "--index-url", "https://pypi.org/simple", "--report", report,
             "--only-binary=tksbrokerapi", f"tksbrokerapi=={version}"],
            check=True, cwd=work, env=environment,
        )
        entries = json.loads(report.read_text(encoding="utf-8"))["install"]
        package, = [item for item in entries if item["metadata"]["name"].lower() == "tksbrokerapi"]
        download = package["download_info"]
        url = urlsplit(download["url"])

        if (package["metadata"]["version"] != version or url.scheme != "https" or url.netloc != "files.pythonhosted.org"
                or Path(url.path).name != wheel or download["archive_info"]["hashes"]["sha256"] != digest):
            raise ValueError("pip did not install the verified public wheel")

        subprocess.run([*pip, "check"], check=True, cwd=work, env=environment)

        for option, expected in (("--version", f"v{version}\n"), ("--help", "--sandbox")):
            result = subprocess.run(
                [cli, option], check=True, capture_output=True, encoding="utf-8", cwd=work, env=environment,
            )

            if result.stderr or expected not in result.stdout:
                raise RuntimeError(f"Installed CLI failed {option}")

        print(f"Verified installed wheel {wheel}, dependencies, --version and --help")


def Main() -> None:
    """Reject occupied versions before publication or verify the exact uploaded pair."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "verify", "stable-preflight", "stable-verify"))
    args = parser.parse_args()
    version = os.environ["RELEASE_VERSION"]
    stable = args.action.startswith("stable-")
    channel = "stable" if stable else "development"

    if stable:
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError("Expected a stable, numeric release version")

    elif not re.fullmatch(r"2\.0\.dev[1-9][0-9]*", version):
        raise ValueError("Expected a 2.0 development version")

    dist = Path("dist")
    wheel = f"tksbrokerapi-{version}-py3-none-any.whl"
    files = {dist / wheel, dist / f"tksbrokerapi-{version}.tar.gz"}

    if (dist.is_symlink() or set(dist.iterdir()) != files
            or any(path.is_symlink() or not path.is_file() or not path.stat().st_size for path in files)):
        raise ValueError(f"Expected exactly the checked {channel} wheel and sdist")

    if args.action in ("preflight", "stable-preflight"):
        if ReadRelease(version) is not None:
            raise ValueError(f"The {channel} version already exists on PyPI")

        print(f"Confirmed PyPI has no release for {version}")

        return

    expected = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    WaitForFiles(version, expected)

    if not stable:
        CheckInstallation(version, wheel, expected[wheel])


if __name__ == "__main__":
    Main()
