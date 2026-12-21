"""Supply the build version to setuptools without importing the client."""

import os
import re
import subprocess
from email.parser import BytesParser
from pathlib import Path

from setuptools import setup

ROOT = Path(__file__).resolve().parent
VERSION_OFFSET = 200
REVISION_VARIABLE = "TKS_SOURCE_REVISION"
DOCUMENTATION_TOKEN = "@DOCUMENTATION_REF@"
REPOSITORY = "Fuzzy-Technologies/TKSBrokerAPI"
SOURCE_URL = f"https://github.com/{REPOSITORY}"
BUILD_CONTROL_FILES = {
    "MANIFEST.in", "PACKAGE_README.md", "pyproject.toml", "setup.cfg", "setup.py",
}


def _DocumentationRef(version: str, revision: str) -> str:
    """Use the numeric release tag for a stable card and the source SHA for a development card."""

    return version if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) else revision


def _ProjectUrls(version: str, revision: str) -> dict[str, str]:
    """Link the stable README to its release tag and keep the exact build source separately."""

    reference = _DocumentationRef(version, revision)
    return {
        "Homepage": f"{SOURCE_URL}/blob/{reference}/README.md",
        "Source": f"{SOURCE_URL}/tree/{revision}" if reference == version else SOURCE_URL,
        "Releases": f"{SOURCE_URL}/releases",
    }


def _ValidateDocumentation(version: str, description: str, urls: dict[str, str]) -> str:
    """Require an exact package source pin and the matching documentation reference."""

    if _DocumentationRef(version, "") == version:
        match = re.fullmatch(re.escape(SOURCE_URL) + r"/tree/([a-f0-9]{40})", urls.get("Source", ""))
    else:
        match = re.fullmatch(re.escape(SOURCE_URL) + r"/blob/([a-f0-9]{40})/README\.md", urls.get("Homepage", ""))

    if not match or urls != _ProjectUrls(version, match.group(1)):
        raise ValueError("Package URLs require one full source commit and the matching documentation reference")

    revision = match.group(1)
    reference = _DocumentationRef(version, revision)
    repository_refs = re.findall(
        r"https://(?:github\.com/Fuzzy-Technologies/TKSBrokerAPI/(?:blob|tree)|"
        r"raw\.githubusercontent\.com/Fuzzy-Technologies/TKSBrokerAPI)/([^/]+)/",
        description,
    )

    if repository_refs != [reference] * 9 or DOCUMENTATION_TOKEN in description:
        raise ValueError(f"Package documentation links must use exactly {reference}")

    return revision


def _CheckoutRevision() -> str | None:
    """Return HEAD only when ROOT itself, rather than a parent directory, is a Git checkout."""

    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=ROOT, capture_output=True, text=True, check=False,
    )

    if top.returncode or Path(top.stdout.strip()).resolve() != ROOT:
        return None

    result = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False,
    )

    if result.returncode or not re.fullmatch(r"[a-f0-9]{40}", result.stdout.strip()):
        raise ValueError("Git returned an invalid source revision")

    return result.stdout.strip()


def _IgnoredPaths() -> list[str]:
    """List ignored files without treating ordinary caches as source changes."""

    result = subprocess.run(
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )

    if result.returncode:
        raise ValueError("Git could not inspect ignored build inputs")

    return [name for name in result.stdout.split("\0") if name]


def _ValidateIgnoredInputs(revision: str, version: str) -> None:
    """Reject ignored source or stale build metadata that can change a distribution."""

    ignored = _IgnoredPaths()
    unsafe = []

    for name in ignored:
        path = Path(name)
        parts = path.parts

        if (
            (parts and parts[0] == "tksbrokerapi" and "__pycache__" not in parts
             and (path.suffix in {".py", ".pyi"} or path.name == "py.typed"))
            or (len(parts) == 3 and parts[:2] == ("docs", "adr") and path.suffix == ".md")
            or (len(parts) == 1 and path.name in BUILD_CONTROL_FILES)
        ):
            unsafe.append(name)
            continue

        if len(parts) >= 3 and parts[0] == "build" and parts[1].startswith("lib"):
            source = ROOT.joinpath(*parts[2:])

            if not source.is_file() or source.read_bytes() != (ROOT / path).read_bytes():
                unsafe.append(name)

    if unsafe:
        examples = ", ".join(unsafe[:3])
        raise ValueError(f"Ignored files can affect package contents or documentation: {examples}")

    egg_info = {Path(name).parts[0] for name in ignored if Path(name).parts[0].endswith(".egg-info")}

    for directory in egg_info:
        metadata = ROOT / directory / "PKG-INFO"
        sources = ROOT / directory / "SOURCES.txt"

        if not metadata.is_file() or not sources.is_file():
            raise ValueError(f"Ignored build metadata is incomplete: {directory}")

        raw = metadata.read_bytes()
        parts = re.split(br"\r?\n\r?\n", raw, maxsplit=1)

        if len(parts) != 2:
            raise ValueError(f"Ignored build metadata is malformed: {directory}")

        fields = BytesParser().parsebytes(parts[0] + b"\n\n", headersonly=True)
        urls = {}

        for value in fields.get_all("Project-URL", []):
            name, separator, url = value.partition(", ")

            if not separator or name in urls:
                raise ValueError(f"Ignored build metadata has ambiguous project URLs: {directory}")

            urls[name] = url

        try:
            description = parts[1].decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"Ignored build metadata is not UTF-8: {directory}") from error

        if (
            fields.get_all("Name") != ["tksbrokerapi"]
            or fields.get_all("Version") != [version]
            or fields.get("Description-Content-Type") != "text/markdown"
            or _ValidateDocumentation(version, description, urls) != revision
        ):
            raise ValueError(f"Ignored build metadata does not match the selected source: {directory}")

        tracked = subprocess.run(
            ["git", "ls-files", "-z", "--", "tksbrokerapi"], cwd=ROOT,
            capture_output=True, text=True, check=False,
        )

        if tracked.returncode:
            raise ValueError("Git could not inspect tracked package sources")

        expected = {name for name in tracked.stdout.split("\0") if name}
        recorded = {line for line in sources.read_text(encoding="utf-8").splitlines() if line}
        package_records = {name for name in recorded if name.startswith("tksbrokerapi/")}

        if not expected <= recorded or not package_records <= expected:
            raise ValueError(f"Ignored source manifest does not match the selected source: {directory}")


def _GitRevision(version: str) -> str:
    """Resolve and verify the source commit without accepting a moving branch or a dirty tree."""

    supplied = os.getenv(REVISION_VARIABLE)

    if supplied is not None and not re.fullmatch(r"[a-f0-9]{40}", supplied):
        raise ValueError(f"{REVISION_VARIABLE} must be a full lowercase Git SHA")

    current = _CheckoutRevision()

    if supplied is not None and current is not None and supplied != current:
        raise ValueError(f"{REVISION_VARIABLE} does not match the checked-out commit")

    if supplied is None and os.getenv("GITHUB_ACTIONS") == "true":
        raise ValueError(f"CI builds must set {REVISION_VARIABLE} from the verified checkout")

    revision = supplied or current

    if revision is None:
        raise ValueError(f"A Git checkout or explicit {REVISION_VARIABLE} is required")

    if current is not None:
        status = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

        if status.returncode or status.stdout:
            raise ValueError("Source changes must be committed before building package metadata")

        _ValidateIgnoredInputs(revision, version)

    return revision


def BuildDocumentation(version: str) -> tuple[str, dict[str, str]]:
    """Render metadata once, or preserve the documentation and source pin in an archive."""

    metadata = ROOT / "PKG-INFO"

    if metadata.exists():
        if _CheckoutRevision() is not None:
            raise ValueError("Root PKG-INFO is accepted only from a source archive without its own Git checkout")

        raw = metadata.read_bytes()
        parts = re.split(br"\r?\n\r?\n", raw, maxsplit=1)

        if len(parts) != 2:
            raise ValueError("Source archive has no package description")

        fields = BytesParser().parsebytes(parts[0] + b"\n\n", headersonly=True)
        urls = {}

        for value in fields.get_all("Project-URL", []):
            name, separator, url = value.partition(", ")

            if not separator or name in urls:
                raise ValueError("Source archive has ambiguous project URLs")

            urls[name] = url

        try:
            description = parts[1].decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("Source archive package description is not UTF-8") from error

        if fields.get("Description-Content-Type") != "text/markdown":
            raise ValueError("Source archive must preserve the Markdown package description")

        _ValidateDocumentation(version, description, urls)

        return description, urls

    revision = _GitRevision(version)
    template = (ROOT / "PACKAGE_README.md").read_text(encoding="utf-8")

    # One logo and four links per language. CheckPackageDocs verifies each destination.
    if template.count(DOCUMENTATION_TOKEN) != 9:
        raise ValueError("Package card must contain the expected documentation reference placeholders")

    description = template.replace(DOCUMENTATION_TOKEN, _DocumentationRef(version, revision))
    urls = _ProjectUrls(version, revision)
    _ValidateDocumentation(version, description, urls)

    return description, urls


def BuildVersion() -> str:
    """Keep the original CI build number when installing a source distribution."""

    source = (ROOT / "tksbrokerapi" / "_version.py").read_text(encoding="utf-8").strip()
    match = re.fullmatch(r"""__version__\s*=\s*(["'])([0-9]+\.[0-9]+)\1""", source)

    if not match:
        raise ValueError("Expected a single __version__ assignment with a quoted major.minor value")

    series = match.group(2)
    metadata = ROOT / "PKG-INFO"

    if metadata.exists():
        fields = BytesParser().parsebytes(metadata.read_bytes(), headersonly=True)
        version, = fields.get_all("Version", [])

        if fields.get_all("Name") != ["tksbrokerapi"] or not re.fullmatch(rf"{re.escape(series)}\.(dev)?[0-9]+", version):
            raise ValueError("Source archive metadata does not match the package and version series")

        return version

    run = os.getenv("GITHUB_RUN_NUMBER")
    ref = os.getenv("GITHUB_REF")

    if run is None and ref is None:
        return f"{series}.dev0"

    if not ref or not run or not re.fullmatch(r"[1-9][0-9]*", run):
        raise ValueError("CI builds require a Git reference and a positive GitHub run number")

    stable = ref == "refs/heads/master" or ref.startswith("refs/heads/release-")

    return f"{series}.{'' if stable else 'dev'}{int(run) + VERSION_OFFSET}"


version = BuildVersion()
description, project_urls = BuildDocumentation(version)
# The container validation job reads the same version as the distribution metadata.
(ROOT / ".version").write_text(f"{version}\n", encoding="ascii")
setup(
    version=version,
    long_description=description,
    long_description_content_type="text/markdown",
    project_urls=project_urls,
)
