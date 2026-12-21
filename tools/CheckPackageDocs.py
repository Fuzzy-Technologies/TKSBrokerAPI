"""Check an installed 2.0 package's documentation against its pinned Git revision offline."""

import os
import posixpath
import re
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
from email.message import Message
from email.parser import BytesParser
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "Fuzzy-Technologies/TKSBrokerAPI"
SOURCE = f"https://github.com/{REPOSITORY}"
BLOB = f"{SOURCE}/blob"
RAW = f"https://raw.githubusercontent.com/{REPOSITORY}"
LOGO = "docs/media/TKSBrokerAPI-Logo-neon.png"
ARCHITECTURE = "docs/media/TKSBrokerAPI-architecture.svg"


def ReadPinned(revision: str, path: str) -> bytes:
    """Read a tracked file without checking out the revision or fetching missing objects."""

    result = subprocess.run(
        ["git", "cat-file", "blob", f"{revision}^{{commit}}:{path}"], cwd=ROOT, capture_output=True,
        check=False, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )

    if result.returncode:
        raise ValueError(f"Missing local Git object {revision}:{path}")

    return result.stdout


def _AddHeading(title: str, headings: set[str]) -> str:
    """Keep the guides' GitHub-style punctuation, spacing and repeated-heading conventions."""

    stem = "".join(
        char for char in title.lower() if char in " -_" or category(char)[0] in "LMN"
    ).replace(" ", "-")
    anchor = stem
    suffix = 0

    while anchor in headings:
        suffix += 1
        anchor = f"{stem}-{suffix}"

    headings.add(anchor)

    return anchor


def ParseMarkdownNavigation(
    text: str, *, headings: set[str] | None = None, link_lists: list[set[str]] | None = None,
) -> tuple[set[str], set[tuple[str, str]]]:
    """Collect active links and images, optionally indexing headings and top-level navigation lists."""

    from markdown_it import MarkdownIt

    links = set()
    images = set()
    current_list: set[str] | None = None

    blocks = MarkdownIt().parse(text)

    for index, block in enumerate(blocks):
        if link_lists is not None and block.level == 0:
            if block.type in {"bullet_list_open", "ordered_list_open"}:
                current_list = set()
                link_lists.append(current_list)

            else:
                current_list = None

        if headings is not None and index and blocks[index - 1].type == "heading_open":
            title = "".join(token.content for token in block.children or () if token.type in {"text", "code_inline"})
            _AddHeading(title, headings)

        for token in block.children or ():
            if token.type == "link_open":
                destination = str(token.attrGet("href"))
                links.add(destination)

                if current_list is not None:
                    current_list.add(destination)

            elif token.type == "image":
                images.add((token.content, str(token.attrGet("src"))))

    return links, images


def CheckArchitecture(content: bytes) -> None:
    """Require the shared diagram to be a well-formed SVG document in the selected source."""

    try:
        root = ElementTree.fromstring(content)

    except (ElementTree.ParseError, LookupError, ValueError) as error:
        raise ValueError(f"Invalid SVG document at {ARCHITECTURE}") from error

    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError(f"Expected an SVG document at {ARCHITECTURE}")


def CheckLinks(
    homepage: str, card: str, read: Callable[[str, str], bytes], *, version: str, source: str = SOURCE,
) -> str:
    """Check release links against the exact source used to build the package."""

    build = re.fullmatch(r"[0-9]+\.[0-9]+\.(dev)?[0-9]+", version)

    if not build:
        raise ValueError("Expected a numeric release or development package version")

    if build[1]:
        pin = re.fullmatch(re.escape(BLOB) + r"/([a-f0-9]{40})/README\.md", homepage)
        if not pin or source != SOURCE:
            raise ValueError("The development homepage must pin the English README to a full commit SHA")
    else:
        pin = re.fullmatch(re.escape(SOURCE) + r"/tree/([a-f0-9]{40})", source)
        if not pin or homepage != f"{BLOB}/{version}/README.md":
            raise ValueError("The stable homepage must use the release tag and Source must pin the build commit")

    revision = pin[1]
    reference = revision if build[1] else version
    raw = f"{RAW}/{reference}/{LOGO}"

    navigation: list[set[str]] = []
    card_links, images = ParseMarkdownNavigation(card, link_lists=navigation)

    if ("TKSBrokerAPI Logo", raw) not in images or not read(revision, LOGO).startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError(f"Missing package PNG logo at {reference}")

    CheckArchitecture(read(revision, ARCHITECTURE))

    # A global set of destinations cannot detect a swap between the two editions.
    prefix = f"{BLOB}/{reference}/"
    editions = [
        {"README.md", "docs/guide.md", "docs/migration.md", "CHANGELOG.md"},
        {"docs/1.x/README_RU.md", "docs/ru/guide.md", "docs/ru/migration.md", "docs/ru/CHANGELOG.md"},
    ]
    routes = set.union(*editions)
    groups = [
        {url.removeprefix(prefix) for url in group if url.startswith(prefix)} & routes for group in navigation
    ]

    if [group for group in groups if group] != editions:
        actual = [sorted(group) for group in groups if group]
        raise ValueError(f"Expected English then Russian package navigation at {reference}, got {actual}")

    card_urls = card_links | {src for _, src in images}
    repository_urls = {url for url in card_urls if url.startswith((f"{BLOB}/", f"{SOURCE}/tree/", f"{RAW}/"))}

    if repository_urls != {prefix + target for target in routes} | {raw}:
        raise ValueError(f"Package documentation links must use exactly {reference}")

    links = {
        "README.md": (
            "docs/guide.md", "docs/ru/guide.md",
            "docs/1.x/README.md", "docs/migration.md", "docs/ru/migration.md", "CHANGELOG.md", "docs/ru/CHANGELOG.md",
        ),
        "docs/1.x/README.md": ("README_RU.md", "../migration.md", "../../CHANGELOG.md"),
        "docs/1.x/README_RU.md": ("README.md", "../ru/migration.md", "../ru/CHANGELOG.md"),
        "docs/guide.md": ("ru/guide.md", "migration.md", "../CHANGELOG.md"),
        "docs/ru/guide.md": ("../guide.md", "migration.md", "CHANGELOG.md"),
        "docs/migration.md": ("guide.md", "ru/migration.md", "../CHANGELOG.md", "../tksbrokerapi"),
        "docs/ru/migration.md": ("guide.md", "../migration.md", "CHANGELOG.md", "../../tksbrokerapi"),
        "CHANGELOG.md": ("docs/guide.md", "docs/migration.md", "docs/ru/CHANGELOG.md"),
        "docs/ru/CHANGELOG.md": ("guide.md", "migration.md", "../../CHANGELOG.md"),
    }
    missing: list[str] = []
    headings: dict[str, set[str]] = {}
    documents = {}

    for path, targets in links.items():
        headings[path] = set()
        document, images = ParseMarkdownNavigation(read(revision, path).decode("utf-8"), headings=headings[path])
        documents[path] = document
        missing.extend(f"{path} -> {target}" for target in targets if target not in document)

        if path in ("docs/guide.md", "docs/ru/guide.md", "docs/migration.md", "docs/ru/migration.md"):
            diagram = posixpath.relpath(ARCHITECTURE, posixpath.dirname(path))

            if diagram not in {src for _, src in images}:
                missing.append(f"{path} -> {diagram}")

    # Resolve links only within the guide set read from the advertised revision.
    for path, document in documents.items():
        for url in sorted(document):
            parts = urlsplit(url)

            if parts.scheme or parts.netloc or not parts.fragment:
                continue

            relative = unquote(parts.path)
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), relative)) if relative else path

            if target in headings and unquote(parts.fragment).lower() not in headings[target]:
                missing.append(f"{path} -> {url}")

    # The guides link to the package directory. Its marker is intentionally empty.
    read(revision, "tksbrokerapi/__init__.py")

    if missing:
        raise ValueError(f"Missing documentation links at {revision}: " + ", ".join(missing))

    return revision


def _ArchiveMetadata(path: Path) -> tuple[Message, str]:
    """Read the single core-metadata record from a wheel or source archive."""

    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]

            if len(names) != 1:
                raise ValueError(f"Expected one METADATA record in {path.name}")

            content = archive.read(names[0])

    elif path.name.endswith(".tar.gz"):
        with tarfile.open(path, "r:gz") as archive:
            members = [member for member in archive.getmembers() if member.name.count("/") == 1
                       and member.name.endswith("/PKG-INFO") and member.isfile()]

            if len(members) != 1:
                raise ValueError(f"Expected one root PKG-INFO record in {path.name}")

            stream = archive.extractfile(members[0])

            if stream is None:
                raise ValueError(f"Cannot read PKG-INFO from {path.name}")

            content = stream.read()

    else:
        raise ValueError(f"Unsupported distribution archive: {path.name}")

    parts = re.split(br"\r?\n\r?\n", content, maxsplit=1)

    if len(parts) != 2:
        raise ValueError(f"Package metadata has no description in {path.name}")

    try:
        description = parts[1].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"Package description is not UTF-8 in {path.name}") from error

    return BytesParser().parsebytes(parts[0] + b"\n\n", headersonly=True), description


def CheckArchives(paths: list[Path], expected_revision: str) -> tuple[str, str]:
    """Require wheel and sdist metadata to identify the selected source commit identically."""

    if not re.fullmatch(r"[a-f0-9]{40}", expected_revision) or len(paths) != 2:
        raise ValueError("Expected one full source revision and exactly two distribution archives")

    records = []

    for path in paths:
        fields, description = _ArchiveMetadata(path)
        urls = fields.get_all("Project-URL", [])
        homepage, = [value.removeprefix("Homepage, ") for value in urls if value.startswith("Homepage, ")]
        versions = fields.get_all("Version", ())

        if (
            fields.get("Name", "").casefold() != "tksbrokerapi" or len(versions) != 1
            or fields.get("Description-Content-Type") != "text/markdown"
        ):
            raise ValueError(f"Incomplete package metadata in {path.name}")

        version, = versions
        source, = [url.removeprefix("Source, ") for url in urls if url.startswith("Source, ")]
        revision = CheckLinks(
            homepage, description,
            lambda selected, name: (ROOT / name).read_bytes() if selected == expected_revision else b"",
            version=version, source=source,
        )

        if revision != expected_revision:
            raise ValueError(f"{path.name} does not identify the selected source revision")

        records.append((version, description, tuple(urls)))

    if records[0] != records[1]:
        raise ValueError("Wheel and source archive documentation metadata differ")

    return records[0][0], expected_revision


def Main() -> None:
    """Use installed distribution metadata without importing the client or contacting the broker."""

    try:
        package = metadata("tksbrokerapi")
        urls = package.get_all("Project-URL", ())
        homepage, = [url.removeprefix("Homepage, ") for url in urls if url.startswith("Homepage, ")]
        version, = package.get_all("Version", ())
        source, = [url.removeprefix("Source, ") for url in urls if url.startswith("Source, ")]
        revision = CheckLinks(homepage, package["Description"], ReadPinned, version=version, source=source)

    except (PackageNotFoundError, ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from None

    except ModuleNotFoundError:
        raise SystemExit("Install markdown-it-py from requirements-tools.txt before checking package links.") from None

    print(f"Verified package {version} documentation at {revision}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if len(sys.argv) != 5 or sys.argv[1] != "--archives":
            raise SystemExit("Usage: CheckPackageDocs.py --archives REVISION WHEEL SDIST")

        try:
            version, revision = CheckArchives([Path(name) for name in sys.argv[3:]], sys.argv[2])
        except (ValueError, KeyError, OSError) as error:
            raise SystemExit(str(error)) from None

        print(f"Verified both {version} distributions at documentation revision {revision}")

    else:
        Main()
