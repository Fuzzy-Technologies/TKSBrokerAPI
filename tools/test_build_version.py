"""Check source checkout and source archive version derivation without broker dependencies."""

import io
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path
from types import SimpleNamespace

import CheckPackageDocs as docs
import pytest

REVISION = "a" * 40
DEVELOPMENT_VERSION = "2.0.dev281"
STABLE_VERSION = "2.0.281"


def ArchiveMetadata(version: str, revision: str = REVISION) -> str:
    """Create the package fields that a source archive must preserve verbatim."""

    source = "https://github.com/Fuzzy-Technologies/TKSBrokerAPI"
    card = (Path(__file__).resolve().parents[1] / "PACKAGE_README.md").read_text(encoding="utf-8")
    reference = version if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) else revision

    repository = f"{source}/tree/{revision}" if reference == version else source
    return (
        f"Name: tksbrokerapi\nVersion: {version}\nDescription-Content-Type: text/markdown\n"
        f"Project-URL: Homepage, {source}/blob/{reference}/README.md\n"
        f"Project-URL: Source, {repository}\nProject-URL: Releases, {source}/releases\n\n"
        + card.replace("@DOCUMENTATION_REF@", reference)
    )


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Run the actual packaging hook in a clean source tree with a recording backend."""

    shutil.copyfile(Path(__file__).resolve().parents[1] / "setup.py", tmp_path / "setup.py")
    shutil.copyfile(Path(__file__).resolve().parents[1] / "PACKAGE_README.md", tmp_path / "PACKAGE_README.md")
    (tmp_path / "tksbrokerapi").mkdir()
    (tmp_path / "tksbrokerapi" / "_version.py").write_text('__version__ = "2.0"', encoding="utf-8")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_RUN_NUMBER", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TKS_SOURCE_REVISION", REVISION)
    monkeypatch.chdir(tmp_path)
    recorded = {}
    monkeypatch.setitem(sys.modules, "setuptools", SimpleNamespace(setup=recorded.update))

    def Build():
        """Compare the version supplied to setuptools with the one exposed to the container job."""

        runpy.run_path("setup.py")
        version = recorded["version"]
        assert Path(".version").read_text().strip() == version, "Container and package versions diverged"

        return version

    Build.recorded = recorded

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
    Path("PKG-INFO").write_text(ArchiveMetadata(expected), encoding="utf-8")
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

    Path("PKG-INFO").write_text(ArchiveMetadata(version), encoding="utf-8")

    with pytest.raises(ValueError):
        checkout()


def test_DevelopmentProjectLinks() -> None:
    """Check links in the proposed source tree even in shallow CI checkouts."""

    project = tomllib.loads((docs.ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)
    homepage = f"https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/{REVISION}/README.md"
    assert {"readme", "urls"} <= set(project["dynamic"]), "Static metadata cannot bind the eventual squash commit"
    docs.CheckLinks(
        homepage, card, lambda _, path: (docs.ROOT / path).read_bytes(), version=DEVELOPMENT_VERSION,
    )


@pytest.mark.parametrize(("path", "target"), [
    ("CHANGELOG.md", "docs/compatibility-policy.md"),
    ("docs/ru/CHANGELOG.md", "../compatibility-policy.md"),
])
def test_ReleaseNotesShareTheCompatibilityPolicy(path: str, target: str) -> None:
    """Direct both editions to the same definitions of Compatible, Deprecated and Breaking."""

    notes = docs.ROOT / path
    links, _ = docs.ParseMarkdownNavigation(notes.read_text(encoding="utf-8"))
    assert target in links, f"Missing compatibility policy in {path}"
    assert (notes.parent / target).is_file(), f"Missing policy at {target}"


@pytest.mark.parametrize(("english", "russian"), [
    ("CHANGELOG.md", "docs/ru/CHANGELOG.md"),
    ("docs/guide.md", "docs/ru/guide.md"),
    ("docs/migration.md", "docs/ru/migration.md"),
    ("README.md", "docs/1.x/README_RU.md"),
])
def test_PackageLinksStayWithTheirEdition(english: str, russian: str) -> None:
    """Swapping two active destinations preserves the link set but sends readers to the wrong edition."""

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)
    prefix = f"{docs.BLOB}/{REVISION}/"
    first, second = prefix + english, prefix + russian
    swapped = card.replace(first, "@FIRST@").replace(second, first).replace("@FIRST@", second)
    assert docs.ParseMarkdownNavigation(swapped) == docs.ParseMarkdownNavigation(card), "A target was lost"

    with pytest.raises(ValueError, match="package navigation"):
        docs.CheckLinks(
            prefix + "README.md", swapped, lambda _, path: (docs.ROOT / path).read_bytes(), version=DEVELOPMENT_VERSION,
        )


@pytest.mark.parametrize("guide", ["docs/guide.md", "docs/ru/guide.md"])
@pytest.mark.parametrize("revision", ["develop", "b" * 40])
def test_PackageGuideRequiresTheBuildRevision(guide: str, revision: str) -> None:
    """Reject a guide from a moving branch or another release even if its path matches."""

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)
    redirected = card.replace(f"/{REVISION}/{guide}", f"/{revision}/{guide}")

    with pytest.raises(ValueError, match="package navigation"):
        docs.CheckLinks(
            f"{docs.BLOB}/{REVISION}/README.md", redirected, lambda _, path: (docs.ROOT / path).read_bytes(),
            version=DEVELOPMENT_VERSION,
        )


@pytest.mark.parametrize(("path", "target"), [
    ("CHANGELOG.md", "docs/guide.md"),
    ("docs/ru/CHANGELOG.md", "guide.md"),
    ("docs/guide.md", "../CHANGELOG.md"),
    ("docs/ru/guide.md", "CHANGELOG.md"),
    ("README.md", "docs/guide.md"),
    ("README.md", "docs/ru/guide.md"),
    ("CHANGELOG.md", "docs/ru/CHANGELOG.md"),
    ("docs/ru/CHANGELOG.md", "../../CHANGELOG.md"),
    ("README.md", "CHANGELOG.md"),
    ("README.md", "docs/ru/CHANGELOG.md"),
])
def test_PinnedReleaseNotesRequireDirectNavigation(path: str, target: str) -> None:
    """An existing file at the pinned revision cannot substitute for an active release-note link."""

    def Read(revision: str, name: str) -> bytes:
        """Redirect a single route back to the current document at the package revision."""

        assert revision == REVISION, "The release notes came from a different revision"
        content = (docs.ROOT / name).read_bytes()

        if name == path:
            return content.replace(f"]({target})".encode(), b"](#)")

        return content

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)

    with pytest.raises(ValueError, match=re.escape(f"{path} -> {target}")):
        docs.CheckLinks(f"{docs.BLOB}/{REVISION}/README.md", card, Read, version=DEVELOPMENT_VERSION)


@pytest.mark.parametrize("path", ["docs/migration.md", "docs/ru/migration.md"])
def test_PinnedReleaseNotesRejectRenamedSection(path: str) -> None:
    """The package must follow the release-note fragment at the advertised commit in both languages."""

    def Read(revision: str, name: str) -> bytes:
        """Rename the first migration heading in the supplied revision only."""

        assert revision == REVISION, "The local checkout replaced the installed package revision"
        content = (docs.ROOT / name).read_bytes()

        if name == path:
            return re.sub(rb"^## .+$", b"## Renamed", content, count=1, flags=re.MULTILINE)

        return content

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)

    with pytest.raises(ValueError, match=r"CHANGELOG.md.*migration.md#"):
        docs.CheckLinks(f"{docs.BLOB}/{REVISION}/README.md", card, Read, version=DEVELOPMENT_VERSION)


@pytest.mark.parametrize("path", ["docs/migration.md", "docs/ru/migration.md", "docs/guide.md", "docs/ru/guide.md"])
@pytest.mark.parametrize("damage", ["link", "comment", "other"])
def test_PinnedGuidesShowTheSharedArchitecture(path: str, damage: str) -> None:
    """A plain link, hidden image or alternative graphic cannot stand in for the shared diagram."""

    def Read(revision: str, name: str) -> bytes:
        """Modify one guide only at the advertised commit."""

        assert revision == REVISION, "The guide check read a different revision"
        content = (docs.ROOT / name).read_bytes()

        if name != path:
            return content

        if damage == "other":
            return content.replace(b"TKSBrokerAPI-architecture.svg", b"TKSBrokerAPI-Logo-neon.png")

        if damage == "link":
            return content.replace(b"![", b"[")

        return re.sub(rb"^!\[.+$", rb"<!-- \g<0> -->", content, flags=re.MULTILINE)

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)

    with pytest.raises(ValueError, match=path + r".*architecture.svg"):
        docs.CheckLinks(f"{docs.BLOB}/{REVISION}/README.md", card, Read, version=DEVELOPMENT_VERSION)


@pytest.mark.parametrize("content", [b"", b"<html>Missing graphic</html>", b"<svg>"])
def test_PinnedArchitectureMustBeAnSvg(content: bytes) -> None:
    """A working checkout image cannot hide a broken asset at the package revision."""

    def Read(revision: str, name: str) -> bytes:
        """Substitute invalid bytes for the pinned diagram."""

        assert revision == REVISION, "The image check read a different revision"

        return content if name == "docs/media/TKSBrokerAPI-architecture.svg" else (docs.ROOT / name).read_bytes()

    card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace("@DOCUMENTATION_REF@", REVISION)

    with pytest.raises(ValueError, match=r"architecture.svg"):
        docs.CheckLinks(f"{docs.BLOB}/{REVISION}/README.md", card, Read, version=DEVELOPMENT_VERSION)


@pytest.mark.parametrize("path", ["docs/migration.md", "docs/ru/migration.md"])
@pytest.mark.parametrize("replacement", [
    b"[API](.artifacts/api-reference/tksbrokerapi.html)",
    b"<!-- {link} -->", b"`{link}`", b"\n```markdown\n{link}\n```\n", b"!{link}",
])
def test_PinnedGuideRequiresAnActiveLink(path: str, replacement: bytes) -> None:
    """Reject missing targets, examples, comments and images masquerading as navigation links."""

    homepage = f"https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/{REVISION}/README.md"

    def Read(revision: str, name: str) -> bytes:
        """Serve the old migration link only from the revision advertised by the installed package."""

        assert revision == homepage.split("/")[-2], "The package revision was ignored"
        content = (docs.ROOT / name).read_bytes()

        if name == path:
            return re.sub(
                rb"\[[^\]\n]+\]\((?:\.\./)+tksbrokerapi\)",
                lambda match: replacement.replace(b"{link}", match[0]), content,
            )

        return content

    with pytest.raises(ValueError, match=path + " -> "):
        card = (docs.ROOT / "PACKAGE_README.md").read_text(encoding="utf-8").replace(
            "@DOCUMENTATION_REF@", REVISION,
        )
        docs.CheckLinks(homepage, card, Read, version=DEVELOPMENT_VERSION)


@pytest.mark.parametrize(("branch", "reference"), [("develop", REVISION), ("master", STABLE_VERSION)])
def test_BuildRendersOneDocumentationReference(checkout, monkeypatch, branch, reference):
    """Render the selected source SHA for development and the exact built version for stable."""

    monkeypatch.setenv("GITHUB_REF", f"refs/heads/{branch}")
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "81")
    version = checkout()
    recorded = checkout.recorded
    card = recorded["long_description"]
    urls = recorded["project_urls"]

    assert "@DOCUMENTATION_REF@" not in card, "The distribution retained the documentation placeholder"
    assert card.count(f"/{reference}/") == 9, "Package links diverged"
    assert urls["Homepage"].endswith(f"/{reference}/README.md"), "Homepage and card disagree"
    if branch == "master":
        assert urls["Source"] == f"{docs.SOURCE}/tree/{REVISION}"
        assert REVISION not in card, "The stable package card exposed its internal provenance SHA"

    docs.CheckLinks(
        urls["Homepage"], card, lambda _, path: (docs.ROOT / path).read_bytes(), version=version, source=urls["Source"],
    )


@pytest.mark.parametrize("guide", ["docs/guide.md", "docs/ru/guide.md"])
def test_RejectMissingPackageGuideBeforeBuild(checkout, guide: str) -> None:
    """Fail before packaging when the template loses a pinned guide."""

    template = Path("PACKAGE_README.md")
    lines = template.read_text(encoding="utf-8").splitlines(keepends=True)
    template.write_text("".join(line for line in lines if f"/{guide})" not in line), encoding="utf-8")

    with pytest.raises(ValueError, match="documentation reference placeholders"):
        checkout()


@pytest.mark.parametrize("version", [DEVELOPMENT_VERSION, STABLE_VERSION])
def test_SourceArchivePreservesDocumentationRevision(checkout, monkeypatch, version):
    """A wheel rebuilt without Git must retain the sdist's card and source pin."""

    archive_revision = "b" * 40
    metadata = ArchiveMetadata(version, archive_revision)
    Path("PKG-INFO").write_text(metadata, encoding="utf-8")
    monkeypatch.setenv("TKS_SOURCE_REVISION", "c" * 40)
    checkout()

    assert checkout.recorded["long_description"] == metadata.split("\n\n", 1)[1], "The sdist card changed"
    reference = version if version == STABLE_VERSION else archive_revision
    assert checkout.recorded["project_urls"]["Homepage"].endswith(f"/{reference}/README.md")
    if version == STABLE_VERSION:
        assert checkout.recorded["project_urls"]["Source"].endswith(f"/tree/{archive_revision}")


@pytest.mark.parametrize("reference", [REVISION, "2.0.280", "master"])
def test_SourceArchiveRejectsWrongStableTag(checkout, reference):
    """A stable sdist cannot redirect its card away from its own release tag."""

    metadata = ArchiveMetadata(STABLE_VERSION).replace(f"/{STABLE_VERSION}/docs/media/", f"/{reference}/docs/media/")
    Path("PKG-INFO").write_text(metadata, encoding="utf-8")

    with pytest.raises(ValueError, match=r"documentation links must use exactly 2\.0\.281"):
        checkout()


@pytest.mark.parametrize("field", ["Homepage", "Source"])
def test_StablePackageCannotSwapSourceAndDocumentation(checkout, field):
    """Keep the tag on the public homepage and the immutable build reference on the source link."""

    metadata = ArchiveMetadata(STABLE_VERSION)
    if field == "Homepage":
        metadata = metadata.replace(f"/blob/{STABLE_VERSION}/README.md", f"/blob/{REVISION}/README.md", 1)
    else:
        metadata = metadata.replace(f"/tree/{REVISION}", f"/tree/{STABLE_VERSION}", 1)
    Path("PKG-INFO").write_text(metadata, encoding="utf-8")

    with pytest.raises(ValueError, match="Package URLs"):
        checkout()


@pytest.fixture
def pinned_documents(monkeypatch):
    """Provide documentation only at the SHA advertised by the source metadata."""

    def Read(revision: str, name: str) -> bytes:
        assert revision == REVISION, "The verifier read the display tag instead of the package source"
        return (docs.ROOT / name).read_bytes()

    monkeypatch.setattr(docs, "ReadPinned", Read)


@pytest.mark.parametrize("damaged", [None, "wheel", "sdist"])
def test_ArchivesVerifyStableTagAndSource(tmp_path, damaged):
    """Check the public tag in both archive formats and read its targets from the pinned source."""

    name = f"tksbrokerapi-{STABLE_VERSION}"
    wheel = tmp_path / f"{name}-py3-none-any.whl"
    sdist = tmp_path / f"{name}.tar.gz"
    metadata = ArchiveMetadata(STABLE_VERSION).encode()
    wrong_tag = metadata.replace(f"/{STABLE_VERSION}/docs/guide.md".encode(), b"/2.0.280/docs/guide.md")

    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{name}.dist-info/METADATA", wrong_tag if damaged == "wheel" else metadata)

    with tarfile.open(sdist, "w:gz") as archive:
        content = wrong_tag if damaged == "sdist" else metadata
        member = tarfile.TarInfo(f"{name}/PKG-INFO")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))

    if damaged:
        with pytest.raises(ValueError, match=r"package navigation at 2\.0\.281"):
            docs.CheckArchives([wheel, sdist], REVISION)
    else:
        assert docs.CheckArchives([wheel, sdist], REVISION) == (STABLE_VERSION, REVISION)


@pytest.mark.parametrize("reference", [STABLE_VERSION, REVISION, "2.0.280", "master"])
def test_InstalledDocumentationVerifiesStableLogoTag(monkeypatch, pinned_documents, capsys, reference):
    """Installed metadata must use the exact numeric release tag for its logo."""

    metadata = ArchiveMetadata(STABLE_VERSION).replace(f"/{STABLE_VERSION}/docs/media/", f"/{reference}/docs/media/")
    package = Parser().parsestr(metadata)
    package["Description"] = package.get_payload()
    monkeypatch.setattr(docs, "metadata", lambda _: package)

    if reference == STABLE_VERSION:
        docs.Main()
        assert capsys.readouterr().out == f"Verified package {STABLE_VERSION} documentation at {REVISION}\n"
    else:
        with pytest.raises(SystemExit, match=r"PNG logo at 2\.0\.281"):
            docs.Main()


@pytest.mark.parametrize("revision", ["", "abc", "A" * 40, "g" * 40, "a" * 41])
def test_RejectInvalidSourceRevision(checkout, monkeypatch, revision):
    """Do not build mutable or abbreviated documentation links."""

    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)

    with pytest.raises(ValueError, match="full lowercase Git SHA"):
        checkout()


def test_CIBuildRequiresExplicitSourceRevision(checkout, monkeypatch):
    """CI cannot silently infer provenance when its selected checkout is part of the release gate."""

    monkeypatch.delenv("TKS_SOURCE_REVISION")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    with pytest.raises(ValueError, match="CI builds must set"):
        checkout()


def test_RejectRevisionThatDiffersFromCheckout(checkout, monkeypatch):
    """An explicit revision cannot describe another commit when a Git checkout is available."""

    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(["git", "add", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"], check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    monkeypatch.setenv("TKS_SOURCE_REVISION", REVISION)

    with pytest.raises(ValueError, match="does not match"):
        checkout()


def test_RejectTrackedChangesAfterRevisionSelection(checkout, monkeypatch):
    """Do not advertise committed guides while packaging different tracked contents."""

    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(["git", "add", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"], check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    Path("PACKAGE_README.md").write_text("changed", encoding="utf-8")

    with pytest.raises(ValueError, match="must be committed"):
        checkout()


def test_RejectUntrackedSourceAfterRevisionSelection(checkout, monkeypatch):
    """An untracked package module cannot enter a wheel under a clean commit identity."""

    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(["git", "add", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"], check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    Path("tksbrokerapi/untracked.py").write_text("VALUE = 1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must be committed"):
        checkout()


@pytest.mark.parametrize(("path", "content"), [
    ("tksbrokerapi/ignored.py", "VALUE = 1\n"),
    ("docs/adr/ignored.md", "# Unreviewed decision\n"),
    ("setup.cfg", "[metadata]\nname = other\n"),
    ("build/lib/tksbrokerapi/stale.py", "VALUE = 1\n"),
])
def test_RejectIgnoredBuildInput(checkout, monkeypatch, path, content):
    """Ignored source and stale build output cannot hide behind a clean checkout SHA."""

    Path(".gitignore").write_text(f"/{path}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(
        ["git", "add", ".gitignore", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"],
        check=True,
    )
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True,
    ).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    candidate = Path(path)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="Ignored files can affect"):
        checkout()


def test_RejectStaleIgnoredPackageMetadata(checkout, monkeypatch):
    """Cached egg-info cannot describe another version or documentation revision."""

    Path(".gitignore").write_text("/*.egg-info/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(
        ["git", "add", ".gitignore", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"],
        check=True,
    )
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True,
    ).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    metadata = Path("tksbrokerapi.egg-info")
    metadata.mkdir()
    (metadata / "PKG-INFO").write_text(ArchiveMetadata("2.0.dev1", "b" * 40), encoding="utf-8")
    (metadata / "SOURCES.txt").write_text("tksbrokerapi/_version.py\n", encoding="utf-8")

    with pytest.raises(ValueError, match="does not match the selected source"):
        checkout()


def test_AllowCurrentBuildOutputsAndToolCaches(checkout, monkeypatch):
    """Matching build output and unrelated ignored caches do not make a checkout unusable."""

    Path(".gitignore").write_text("/build/\n/dist/\n/.version\n/.pytest_cache/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(
        ["git", "add", ".gitignore", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"],
        check=True,
    )
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True,
    ).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    copied = Path("build/lib/tksbrokerapi/_version.py")
    copied.parent.mkdir(parents=True)
    shutil.copyfile("tksbrokerapi/_version.py", copied)
    Path("dist").mkdir()
    Path("dist/candidate.whl").write_bytes(b"not an input")
    Path(".pytest_cache").mkdir()
    Path(".pytest_cache/nodeids").write_text("[]", encoding="utf-8")

    assert checkout() == "2.0.dev0"


def test_RejectSourceArchiveMetadataInsideCheckout(checkout, monkeypatch):
    """An untracked root PKG-INFO cannot bypass checkout identity and dirty-tree checks."""

    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "Documentation Test"], check=True)
    subprocess.run(["git", "config", "user.email", "docs@example.invalid"], check=True)
    subprocess.run(["git", "add", "setup.py", "PACKAGE_README.md", "tksbrokerapi/_version.py"], check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True).stdout.strip()
    monkeypatch.setenv("TKS_SOURCE_REVISION", revision)
    Path("PKG-INFO").write_text(ArchiveMetadata("2.0.dev281", "b" * 40), encoding="utf-8")

    with pytest.raises(ValueError, match="only from a source archive"):
        checkout()


@pytest.mark.parametrize("damage", ["moving", "mixed", "duplicate"])
def test_RejectAmbiguousArchiveDocumentation(checkout, damage):
    """An sdist cannot replace or mix the immutable metadata selected by its source build."""

    metadata = ArchiveMetadata("2.0.dev281")

    if damage == "moving":
        metadata = metadata.replace(f"blob/{REVISION}", "blob/develop", 1)
    elif damage == "mixed":
        metadata = metadata.replace(REVISION, "b" * 40, 1)
    else:
        metadata = metadata.replace(
            "Project-URL: Homepage, ", "Project-URL: Homepage, https://example.invalid\nProject-URL: Homepage, ",
        )

    Path("PKG-INFO").write_text(metadata, encoding="utf-8")

    with pytest.raises(ValueError, match="[Pp]ackage URLs|project URLs|documentation links"):
        checkout()
