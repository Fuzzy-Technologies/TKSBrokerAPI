"""Check an installed 2.0 package's documentation against its pinned Git revision offline."""

import os
import re
import subprocess
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "Fuzzy-Technologies/TKSBrokerAPI"
BLOB = f"https://github.com/{REPOSITORY}/blob"
LOGO = "docs/media/TKSBrokerAPI-Logo-neon.png"


def ReadPinned(revision: str, path: str) -> bytes:
    """Read a tracked file without checking out the revision or fetching missing objects."""

    result = subprocess.run(
        ["git", "cat-file", "blob", f"{revision}^{{commit}}:{path}"], cwd=ROOT, capture_output=True,
        check=False, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )

    if result.returncode:
        raise ValueError(f"Missing local Git object {revision}:{path}")

    return result.stdout


def ParseMarkdownNavigation(text: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Collect Markdown links and images separately, ignoring examples and HTML comments."""

    from markdown_it import MarkdownIt

    links = set()
    images = set()

    for block in MarkdownIt().parse(text):
        for token in block.children or ():
            if token.type == "link_open":
                links.add(str(token.attrGet("href")))

            elif token.type == "image":
                images.add((token.content, str(token.attrGet("src"))))

    return links, images


def CheckLinks(homepage: str, card: str, read: Callable[[str, str], bytes]) -> str:
    """Follow both editions from the package description to their local guides, API and release notes."""

    pin = re.fullmatch(re.escape(BLOB) + r"/([a-f0-9]{40})/README\.md", homepage)

    if not pin:
        raise ValueError("The package homepage must pin the English README to a full commit SHA")

    revision = pin[1]
    raw = f"https://raw.githubusercontent.com/{REPOSITORY}/{revision}/{LOGO}"

    hyperlinks, images = ParseMarkdownNavigation(card)

    if ("TKSBrokerAPI Logo", raw) not in images or not read(revision, LOGO).startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError(f"Missing pinned PNG logo at {revision}")

    links = {
        "README.md": ("docs/1.x/README.md", "docs/migration.md", "docs/ru/migration.md"),
        "docs/1.x/README.md": ("README_RU.md", "../migration.md", "../../CHANGELOG.md"),
        "docs/1.x/README_RU.md": ("README.md", "../ru/migration.md", "../ru/CHANGELOG.md"),
        "docs/migration.md": ("ru/migration.md", "../CHANGELOG.md", "../tksbrokerapi"),
        "docs/ru/migration.md": ("../migration.md", "CHANGELOG.md", "../../tksbrokerapi"),
        "CHANGELOG.md": ("docs/migration.md",),
        "docs/ru/CHANGELOG.md": ("migration.md",),
    }
    missing = []

    for path, targets in links.items():
        # The English 1.x guide is reached from the package's English README.
        if path != "docs/1.x/README.md" and f"{BLOB}/{revision}/{path}" not in hyperlinks:
            missing.append(f"package -> {path}")

        document, _ = ParseMarkdownNavigation(read(revision, path).decode("utf-8"))
        missing.extend(f"{path} -> {target}" for target in targets if target not in document)

    # The guides link to the package directory. Its marker is intentionally empty.
    read(revision, "tksbrokerapi/__init__.py")

    if missing:
        raise ValueError(f"Missing documentation links at {revision}: " + ", ".join(missing))

    return revision


def Main() -> None:
    """Use installed distribution metadata without importing the client or contacting the broker."""

    try:
        package = metadata("tksbrokerapi")
        urls = package.get_all("Project-URL", ())
        homepage, = [url.removeprefix("Homepage, ") for url in urls if url.startswith("Homepage, ")]
        revision = CheckLinks(homepage, package["Description"], ReadPinned)

    except (PackageNotFoundError, ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from None

    except ModuleNotFoundError:
        raise SystemExit("Install markdown-it-py from requirements-tools.txt before checking package links.") from None

    print(f"Verified package {package['Version']} documentation at {revision}")


if __name__ == "__main__":
    Main()
