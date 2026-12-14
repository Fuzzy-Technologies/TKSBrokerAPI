"""Check source checkout and source archive version derivation without broker dependencies."""

import re
import runpy
import shutil
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Run the actual packaging hook in a clean source tree with a recording backend."""

    shutil.copyfile(Path(__file__).resolve().parents[1] / "setup.py", tmp_path / "setup.py")
    (tmp_path / "tksbrokerapi").mkdir()
    (tmp_path / "tksbrokerapi" / "_version.py").write_text('__version__ = "2.0"', encoding="utf-8")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_RUN_NUMBER", raising=False)
    monkeypatch.chdir(tmp_path)
    recorded = {}
    monkeypatch.setitem(sys.modules, "setuptools", SimpleNamespace(setup=recorded.update))

    def Build():
        """Compare the version supplied to setuptools with the one exposed to the container job."""

        runpy.run_path("setup.py")
        version = recorded["version"]
        assert Path(".version").read_text().strip() == version, "Container and package versions diverged"

        return version

    return Build


@pytest.mark.parametrize(("ref", "expected"), [
    ("refs/heads/develop", "2.0.dev281"),
    ("refs/pull/42/merge", "2.0.dev281"),
    ("refs/heads/fix/release-notes", "2.0.dev281"),
    ("refs/heads/master", "2.0.281"),
    ("refs/heads/release-2.0", "2.0.281"),
])
def test_SourceArchivePreservesBuildNumber(checkout, monkeypatch, ref, expected):
    """Rebuilding an sdist must preserve its release identity across CI environments."""

    assert checkout() == "2.0.dev0", "A clean local checkout must produce a development build"
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "81")
    assert checkout() == expected, "The CI version suffix or offset changed"
    Path("PKG-INFO").write_text(f"Name: tksbrokerapi\nVersion: {expected}\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "100")
    assert checkout() == expected, "A later job changed the version in the source archive"
    monkeypatch.delenv("GITHUB_REF")
    monkeypatch.delenv("GITHUB_RUN_NUMBER")
    assert checkout() == expected, "The installed source archive reverted to a local version"


def test_RejectExecutableVersionSource(checkout):
    """An extra statement must fail before it can have any side effects."""

    source = Path("tksbrokerapi/_version.py")
    source.write_text('__version__ = "2.0"\nopen("marker", "w").close()', encoding="utf-8")

    with pytest.raises(ValueError, match="major.minor"):
        checkout()

    assert not Path("marker").exists(), "The version reader executed arbitrary source code"


@pytest.mark.parametrize("version", ["1.6.281", "2.0.invalid", "2.0.281\nVersion: 2.0.282"])
def test_RejectInconsistentArchiveVersions(checkout, version):
    """Detect an accidental mixture of two releases or ambiguous archive metadata."""

    Path("PKG-INFO").write_text(f"Name: tksbrokerapi\nVersion: {version}\n", encoding="utf-8")

    with pytest.raises(ValueError):
        checkout()


def test_DevelopmentProjectLinks():
    """Keep the PyPI links on one immutable revision of both 2.0 guides."""

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    card = project["readme"]["text"]
    revision = project["urls"]["Homepage"].split("/")[-2]
    assert re.fullmatch(r"[a-f0-9]{40}", revision), "PyPI must not follow a moving documentation branch"
    base = f"https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/{revision}"
    assert project["urls"]["Homepage"] == f"{base}/README.md", "The project overview must open in English"

    for path in (
        "README.md", "docs/1.x/README_RU.md", "docs/migration.md", "docs/ru/migration.md",
        "CHANGELOG.md", "docs/ru/CHANGELOG.md",
    ):
        assert f"]({base}/{path})" in card, f"Missing development link to {path}"
        assert (root / path).is_file(), f"The linked document {path} is missing"

    logo = "docs/media/TKSBrokerAPI-Logo-neon.png"
    raw = f"https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/{revision}"
    assert f"![TKSBrokerAPI Logo]({raw}/{logo})" in card, "The PyPI card must embed the raw logo"
    assert (root / logo).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "The PyPI logo must be a PNG"
