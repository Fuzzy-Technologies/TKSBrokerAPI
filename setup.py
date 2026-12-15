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
REVISION_TOKEN = "@SOURCE_REVISION@"
REPOSITORY = "Fuzzy-Technologies/TKSBrokerAPI"
SOURCE_URL = f"https://github.com/{REPOSITORY}"


def _ProjectUrls(revision: str) -> dict[str, str]:
    """Bind package navigation to the exact commit used for the distribution."""

    return {
        "Homepage": f"{SOURCE_URL}/blob/{revision}/README.md",
        "Source": SOURCE_URL,
        "Releases": f"{SOURCE_URL}/releases",
    }


def _ValidateDocumentation(description: str, urls: dict[str, str]) -> str:
    """Require one full immutable revision across every repository-owned package link."""

    homepage = urls.get("Homepage", "")
    match = re.fullmatch(re.escape(SOURCE_URL) + r"/blob/([a-f0-9]{40})/README\.md", homepage)

    if not match or urls != _ProjectUrls(match.group(1)):
        raise ValueError("Package URLs require one full documentation commit and the canonical repository links")

    revision = match.group(1)
    repository_links = re.findall(
        r"https://(?:github\.com/Fuzzy-Technologies/TKSBrokerAPI/blob|"
        r"raw\.githubusercontent\.com/Fuzzy-Technologies/TKSBrokerAPI)/([^/]+)/",
        description,
    )

    if not repository_links or set(repository_links) != {revision} or REVISION_TOKEN in description:
        raise ValueError("Package documentation links must use exactly the selected full commit")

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


def _GitRevision() -> str:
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

    return revision


def BuildDocumentation() -> tuple[str, dict[str, str]]:
    """Render metadata once, or preserve the exact revision recorded in a source archive."""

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

        _ValidateDocumentation(description, urls)

        return description, urls

    revision = _GitRevision()
    template = (ROOT / "PACKAGE_README.md").read_text(encoding="utf-8")

    if template.count(REVISION_TOKEN) != 7:
        raise ValueError("Package card must contain the expected immutable revision placeholders")

    description = template.replace(REVISION_TOKEN, revision)
    urls = _ProjectUrls(revision)
    _ValidateDocumentation(description, urls)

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
description, project_urls = BuildDocumentation()
# The container validation job reads the same version as the distribution metadata.
(ROOT / ".version").write_text(f"{version}\n", encoding="ascii")
setup(
    version=version,
    long_description=description,
    long_description_content_type="text/markdown",
    project_urls=project_urls,
)
