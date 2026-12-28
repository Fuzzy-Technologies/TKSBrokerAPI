"""Run the installed distribution in private and publish only its validated checklist."""

import json
import os
import re
import sys
import sysconfig
from contextlib import chdir, redirect_stderr, redirect_stdout
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

# Isolated mode hides both the working directory and the script's siblings.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from functional.issues import Sync
from functional.reporting import Render, Report, Reproduce


def Installed(root: Path, source: str) -> str:
    """Bind the selected wheel to pip's receipt and actual site-packages files."""

    package = distribution("tksbrokerapi")
    version = package.version
    install = json.loads((root / "install.json").read_text(encoding="utf-8"))["install"]
    item, = [i for i in install if i["metadata"]["name"].lower() == "tksbrokerapi"]
    download = item["download_info"]

    if sys.prefix == sys.base_prefix or version != item["metadata"]["version"] or not item["requested"]:
        raise RuntimeError("Unexpected installation")

    if source == "stable":
        location = urlsplit(download["url"])

        if (location.scheme != "https" or location.netloc != "files.pythonhosted.org"
                or not location.path.endswith(".whl") or not re.fullmatch(r"\d+\.\d+\.\d+", version)
                or item.get("is_yanked") or not re.fullmatch("[0-9a-f]{64}", download["archive_info"]["hashes"]["sha256"])):
            raise RuntimeError("Expected a stable public wheel")

    elif source == "develop":
        candidate = Path(os.environ["GITHUB_WORKSPACE"], "candidate").resolve(strict=True)

        if (download["url"] != candidate.as_uri() or download["dir_info"].get("editable")
                or not re.fullmatch(r"\d+\.\d+\.dev\d+", version)):
            raise RuntimeError("Expected a non-editable develop installation")

    else:
        raise ValueError("Invalid source")

    import tksbrokerapi
    from tksbrokerapi import TKSBrokerAPI

    for module, name in ((tksbrokerapi, "__init__.py"), (TKSBrokerAPI, "TKSBrokerAPI.py")):
        relative = "tksbrokerapi/" + name
        expected = (Path(sysconfig.get_path("purelib")) / relative).resolve(strict=True)

        if (Path(module.__file__).resolve(strict=True) != expected
                or package.locate_file(relative).resolve(strict=True) != expected):
            raise RuntimeError("Imported package does not match installation")

    return version


def Run(root: Path, mode: str) -> None:
    """Keep the CLI's logs, response files, caches and configuration in a private directory."""

    Reproduce(mode)
    os.umask(0o077)

    with (
        TemporaryDirectory(dir=root) as work, chdir(work), open(os.devnull, "w") as private,
        redirect_stdout(private), redirect_stderr(private),
    ):
        version = Installed(root, mode)

        if os.environ.get("FUNCTIONAL_RUN") != "sandbox" or not os.environ.get("TKS_SANDBOX_TOKEN"):
            raise RuntimeError("Explicit sandbox execution is required")

        report = Report(("ci.coverage",), version, mode)
        commands = []

        try:
            from functional import guard, scenarios

            report = Report(("ci.coverage", *scenarios.Planned()), version, mode)
            commands = list(scenarios.Coverage())
            report.Run("ci.coverage", scenarios.CheckCoverage)

            with guard.Sandbox(report) as scope:
                scenarios.Exercise(scope, report)

        except BaseException as error:  # noqa: BLE001 - never emit private client exceptions.
            if not any(row["status"] == "FAIL" and not row["reason"].startswith("placement-")
                       for row in report.rows.values()):
                report.Interrupted(error)

        data = report.Finish()

        if commands:
            data["commands"] = commands

        Render(data)
        (root / "functional.json").write_text(json.dumps(data), encoding="utf-8")


def Publish(root: Path, mode: str) -> int:
    """Surface setup failures even if the Python environment could not be installed."""

    result = root / "functional.json"

    if result.is_file() and os.environ.get("CHECK_OUTCOME") == "success":
        data = json.loads(result.read_text(encoding="utf-8"))

        if data["mode"] != mode:
            raise ValueError("Unexpected source")

    else:
        data = {"version": "unknown", "mode": mode, "elapsed": 0, "rows": [
            {"key": "ci.setup", "status": "FAIL", "reason": "setup", "elapsed": 0},
        ]}

    markdown, html = Render(data)
    (root / "sandbox.html").write_text(html, encoding="utf-8")
    Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(markdown, encoding="utf-8")
    Sync(data)

    return int(any(row["status"] == "FAIL" for row in data["rows"]))


def Main() -> int:
    """Do not give the package the issue token or expose a sandbox token to reporting."""

    platform = {"linux": "Linux", "win32": "Windows"}.get(sys.platform)

    if not platform or os.environ.get("RUNNER_OS", platform) != platform:
        return 2

    mode = os.environ["SOURCE"]
    root = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)

    if sys.argv[1:] == ["run"] and "GH_TOKEN" not in os.environ:
        Run(root, mode)

        return 0

    if sys.argv[1:] == ["publish"] and "TKS_SANDBOX_TOKEN" not in os.environ:
        return Publish(root, mode)

    return 2


if __name__ == "__main__":
    raise SystemExit(Main())
