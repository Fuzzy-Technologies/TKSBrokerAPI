"""Supply the build version to setuptools without importing the client."""

import os
import re
from email.parser import BytesParser
from pathlib import Path

from setuptools import setup

ROOT = Path(__file__).resolve().parent
VERSION_OFFSET = 200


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
# The container validation job reads the same version as the distribution metadata.
(ROOT / ".version").write_text(f"{version}\n", encoding="ascii")
setup(version=version)
