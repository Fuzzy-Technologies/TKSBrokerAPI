# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""Build the English and Russian Python API references with `python tools/PDocBuilder.py`."""

import logging
import re
import sys
from contextlib import chdir
from pathlib import Path
from shutil import copyfile, copytree
from tempfile import TemporaryDirectory

import pdoc


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "tksbrokerapi"
DOCS = ROOT / "docs"
OUTPUT = ROOT / ".artifacts" / "api-reference"


def Main() -> None:
    """Render the checked-out package with the repository's pdoc templates."""

    sys.path[:0] = [str(ROOT), str(PACKAGE)]
    pdoc.render.configure(
        docformat="restructuredtext",
        footer_text="⚙ Technologies · Knowledge · Science",
        show_source=False,
        template_directory=DOCS / "templates",
    )

    # The 1.x logger opens a file on import. Keep it outside the source tree.
    OUTPUT.parent.mkdir(exist_ok=True)

    with TemporaryDirectory(dir=OUTPUT.parent) as work_dir, chdir(work_dir):
        log_dir = Path.cwd()
        reference = log_dir / "docs"

        try:
            for language, destination in (("en", reference), ("ru", reference / "ru")):
                pdoc.render.env.globals["reference_language"] = language
                pdoc.pdoc(PACKAGE, r"!tksbrokerapi\._version$", output_directory=destination)
                _NormalizePages(destination, language, log_dir)

            _CopyGuides(reference)
            _CheckNavigation(reference)
            _InstallPreview(reference)

        finally:
            pdoc.render.env.globals.pop("reference_language", None)

            # Release the open log file before Windows removes the directory.
            logging.shutdown()


def _CopyGuides(reference: Path) -> None:
    """Include the guides and their local assets without copying tracked 1.x API pages or example credentials."""

    files = (
        "README.md", "CHANGELOG.md", "docs/ru/CHANGELOG.md", "docs/1.x/README.md", "docs/1.x/README_RU.md",
        "docs/architecture.md", "docs/compatibility-policy.md", "docs/examples/scenario1.py", "docs/examples/scenario1a.py",
    )

    for name in files:
        target = reference / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / name, target)

    copytree(DOCS / "media", reference / "docs" / "media")

    for language in ("", "ru"):
        guide = DOCS / language / "migration.md"
        text = guide.read_text(encoding="utf-8")
        page = Path(language) / "tksbrokerapi.html"
        source_link = (OUTPUT / page).relative_to(guide.parent, walk_up=True).as_posix()
        target = reference / "docs" / language / "migration.md"
        preview_link = (reference / page).relative_to(target.parent, walk_up=True).as_posix()

        if f"({source_link})" not in text:
            raise ValueError(f"Missing API reference in {guide}")

        target.write_text(text.replace(f"({source_link})", f"({preview_link})"), encoding="utf-8")


def _InstallPreview(reference: Path) -> None:
    """Replace only the generated preview, dropping removed modules and preserving the last good build on failure."""

    marker = ".pdoc-preview"
    (reference / marker).touch()
    previous = reference.parent / "previous"

    if OUTPUT.exists():
        if OUTPUT.is_symlink() or not (OUTPUT / marker).is_file():
            raise FileExistsError(f"Refusing to overwrite an unrelated directory at {OUTPUT}")

        OUTPUT.rename(previous)

    try:
        reference.rename(OUTPUT)

    except OSError:
        if previous.exists():
            previous.rename(OUTPUT)

        raise


def _NormalizePages(destination: Path, language: str, log_dir: Path) -> None:
    """Set the page language and scrub host-specific paths from nested modules and search results."""

    pages = (destination / "tksbrokerapi").rglob("*.html")

    for path in [destination / "search.js", destination / "tksbrokerapi.html", *pages]:
        content = path.read_text(encoding="utf-8")

        if path.suffix == ".html":
            content = content.replace('<html lang="en">', f'<html lang="{language}">', 1)

            if language == "ru":
                content = content.replace('<div class="docstring">', '<div class="docstring" lang="en">')

        for directory in (ROOT, log_dir):
            local_path = str(directory)

            if path.suffix == ".js":
                local_path = local_path.replace("\\", "\\\\")

            content = content.replace(local_path, ".")

        path.write_text(content, encoding="utf-8")


def _CheckNavigation(reference: Path) -> None:
    """Reject missing translations, broken cross-language links and inconsistent API anchors before copying output."""

    russian = reference / "ru"
    modules = {path.relative_to(reference) for path in (reference / "tksbrokerapi").rglob("*.html")}

    if modules != {path.relative_to(russian) for path in (russian / "tksbrokerapi").rglob("*.html")}:
        raise ValueError("The English and Russian API module lists differ")

    for page in [Path("tksbrokerapi.html"), *sorted(modules)]:
        english = (reference / page).read_text(encoding="utf-8")
        translation = (russian / page).read_text(encoding="utf-8")
        prefix = "../" * len(page.parent.parts)

        to_russian = f'<a href="{prefix}ru/{page.as_posix()}" lang="ru"'
        to_english = f'<a href="{prefix}../{page.as_posix()}" lang="en"'

        if to_russian not in english or to_english not in translation:
            raise ValueError(f"Missing language switch for {page}")

        if re.findall(r' id="([^"]+)"', english) != re.findall(r' id="([^"]+)"', translation):
            raise ValueError(f"Different API anchors for {page}")

    for directory in (reference, russian):
        landing = (directory / "tksbrokerapi.html").read_text(encoding="utf-8")
        docs = reference / "docs"
        guide = docs / directory.relative_to(reference) / "migration.md"
        guide_text = guide.read_text(encoding="utf-8")
        notes = (docs / "ru" if directory == russian else reference) / "CHANGELOG.md"
        graphic = docs / "media" / "TKSBrokerAPI-architecture.svg"
        manual = docs / "1.x" / ("README_RU.md" if directory == russian else "README.md")
        api = (directory / "tksbrokerapi.html").relative_to(guide.parent, walk_up=True).as_posix()

        if f"({api})" not in guide_text:
            raise ValueError(f"Missing API reference in {guide}")

        for target in (notes, graphic, guide, manual):
            link = target.relative_to(directory, walk_up=True).as_posix()

            if not target.is_file() or f'href="{link}"' not in landing:
                raise ValueError(f"Missing {link} in the API reference for {guide}")

            if target in (notes, graphic) and f"({target.relative_to(guide.parent, walk_up=True).as_posix()})" not in guide_text:
                raise ValueError(f"Missing {target.name} in {guide}")

        for target, anchor in re.findall(r'href="(tksbrokerapi/[^"]+\.html)#([^"]+)"', landing):
            if f'id="{anchor}"' not in (directory / target).read_text(encoding="utf-8"):
                raise ValueError(f"Unknown API reference {target}#{anchor}")


if __name__ == "__main__":
    Main()
