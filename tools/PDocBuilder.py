# Author: Timur Gilmullin

"""Build the English and Russian Python API references with `python tools/PDocBuilder.py`."""

import ast
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import ExitStack, chdir
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from shutil import copyfile, copytree
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING or __package__:
    from .CheckPackageDocs import (
        ARCHITECTURE,
        CheckArchitecture,
        ParseMarkdownNavigation,
    )

else:
    from CheckPackageDocs import (
        ARCHITECTURE,
        CheckArchitecture,
        ParseMarkdownNavigation,
    )

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "tksbrokerapi"
DOCS = ROOT / "docs"
OUTPUT = ROOT / ".artifacts" / "api-reference"


def _GenericClasses(scope: ModuleType | type) -> Iterator[type]:
    """Find declared generic classes, including nested classes but excluding imports and aliases."""

    if isinstance(scope, ModuleType):
        module, prefix = scope.__name__, ""

    else:
        module, prefix = scope.__module__, scope.__qualname__ + "."

    for name, owner in vars(scope).items():
        if not isinstance(owner, type) or owner.__module__ != module or owner.__qualname__ != prefix + name:
            continue

        if owner.__type_params__:
            yield owner

        yield from _GenericClasses(owner)


def _BindTypeParameters(stack: ExitStack, *owners: type) -> None:
    """Expose class-scoped type parameters to pdoc's string annotation resolver only while rendering."""

    for owner in owners:
        for parameter in owner.__type_params__:
            name = parameter.__name__

            if name in vars(owner):
                raise ValueError(f"Cannot shadow {owner.__qualname__}.{name} in the API reference")

            setattr(owner, name, parameter)
            stack.callback(delattr, owner, name)


def Main() -> None:
    """Render the checked-out package with the repository's pdoc templates."""

    OUTPUT.parent.mkdir(exist_ok=True)

    with TemporaryDirectory(dir=OUTPUT.parent) as work_dir:
        reference = Path(work_dir) / "docs"
        RenderReference(reference)
        _InstallPreview(reference)


def RenderReference(reference: Path) -> None:
    """Build and validate both API editions and stage the Markdown guides."""

    import pdoc

    sys.path[:0] = [str(ROOT), str(PACKAGE)]
    pdoc.render.configure(
        docformat="restructuredtext",
        footer_text="⚙ Technologies · Knowledge · Science",
        show_source=False,
        template_directory=DOCS / "templates",
    )

    # The 1.x logger opens a file on import. Keep it outside the source tree.
    with TemporaryDirectory(dir=reference.parent) as work_dir, chdir(work_dir), ExitStack() as stack:
        log_dir = Path.cwd()

        try:
            specs = (PACKAGE, r"!tksbrokerapi\._version$")

            # pdoc 16 evaluates annotations from __init__ and forward references in the class dictionary.
            for name in pdoc.extract.walk_specs(specs):
                _BindTypeParameters(stack, *_GenericClasses(pdoc.extract.load_module(name)))

            for language, destination in (("en", reference), ("ru", reference / "ru")):
                pdoc.render.env.globals["reference_language"] = language
                pdoc.pdoc(*specs, output_directory=destination)
                _NormalizePages(destination, language, log_dir)

            _CopyGuides(reference)
            _CheckCoverage(reference)
            _CheckNavigation(reference)
            _CheckLinks(reference)

        finally:
            pdoc.render.env.globals.pop("reference_language", None)

            # Release the open log file before Windows removes the directory.
            logging.shutdown()


def _CopyGuides(reference: Path) -> None:
    """Include the guides and their local assets without copying tracked 1.x API pages or example credentials."""

    files = (
        "README.md", "CHANGELOG.md", "docs/ru/CHANGELOG.md", "docs/guide.md", "docs/ru/guide.md",
        "docs/1.x/README.md", "docs/1.x/README_RU.md",
        "docs/compatibility-policy.md", "docs/order-prices.md", "docs/examples/scenario1.py", "docs/examples/scenario1a.py",
        "docs/examples/portfolio_exits.py", "tests/test_connector_contract.py",
        "docs/examples/bond_report.py", "docs/schemas/projection-v1.json", "requirements.txt", "tests/test_order_book.py",
    )

    for name in files:
        target = reference / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / name, target)

    copytree(DOCS / "media", reference / "docs" / "media")

    _CopyDesign(reference / "docs")

    articles = (
        "timeframes.md", "ru/timeframes.md",
        "order-book-depth.md", "portfolio-exits.md", "trailing.md", "bond-reports.md", "ru/bond-reports.md",
        "overview.md", "fund-economics.md", "exit-profit.md", "renderers.md", "projection-serialization.md",
    )

    for name in articles:
        _CopyApiGuide(DOCS / name, reference / "docs")

    for language in ("", "ru"):
        guide = DOCS / language / "migration.md"
        text = guide.read_text(encoding="utf-8")
        page = Path(language) / "tksbrokerapi.html"
        source_link = PACKAGE.relative_to(guide.parent, walk_up=True).as_posix()
        local_page = (OUTPUT / page).relative_to(ROOT).as_posix()
        target = reference / "docs" / language / "migration.md"
        preview_link = (reference / page).relative_to(target.parent, walk_up=True).as_posix()

        links, _ = ParseMarkdownNavigation(text)

        if source_link not in links or f"`{local_page}`" not in text:
            raise ValueError(f"Missing API reference in {guide}")

        target.write_text(text.replace(f"]({source_link})", f"]({preview_link})"), encoding="utf-8")

    _CopyTopics(reference / "docs")


def _CopyTopics(destination: Path) -> None:
    """Stage both editions of each linked 2.0 guide and check the language switch."""

    guides = (Path(), Path("ru"))
    navigation = [
        ParseMarkdownNavigation((destination / folder / "migration.md").read_text(encoding="utf-8"))[0]
        for folder in guides
    ]

    for name in ("exit-codes.md", "sandbox-lifecycle.md"):
        sources = [DOCS / folder / name for folder in guides]
        linked = [any(urlsplit(link).path == name for link in links) for links in navigation]

        if not any(linked) and not any(source.exists() for source in sources):
            continue

        if not all(linked) or not all(source.is_file() for source in sources):
            raise ValueError(f"Both migration guides must link to their edition of {name}")

        for source, other in ((sources[0], sources[1]), (sources[1], sources[0])):
            switch = other.relative_to(source.parent, walk_up=True).as_posix()
            links, _ = ParseMarkdownNavigation(source.read_text(encoding="utf-8"))

            if switch not in links:
                raise ValueError(f"Missing language switch in {source.relative_to(DOCS)}")

            copyfile(source, destination / source.relative_to(DOCS))


def _CopyDesign(destination: Path) -> None:
    """Keep the design and its decisions connected to the generated module pages."""

    guides = [DOCS / name for name in ("architecture.md", "client-lifecycle.md", "connector-contract.md")]
    guides.extend(sorted((DOCS / "adr").glob("*.md")))

    for guide in guides:
        _CopyApiGuide(guide, destination)


def _CopyApiGuide(guide: Path, destination: Path) -> None:
    """Point Python package links to their generated reference pages."""

    text = guide.read_text(encoding="utf-8")
    target = destination / guide.relative_to(DOCS)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = re.sub(r"(\]\((?:\.\./)+tksbrokerapi/(?:\w+/)*\w+)\.py\)", r"\1.html)", text)
    target.write_text(text, encoding="utf-8")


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


def _Symbols(node: ast.AST, prefix: str = "", *, nested: bool = False) -> Iterator[tuple[str, bool, str]]:
    """Yield qualified names, local scope and source documentation without rebuilding signatures."""

    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + child.name
            yield name, nested, ast.get_docstring(child) or ""
            yield from _Symbols(child, name + ".", nested=nested or not isinstance(child, ast.ClassDef))

        else:
            yield from _Symbols(child, prefix, nested=nested)


def _WriteInternals(reference: Path, entries: dict[str, tuple[str, str]]) -> None:
    """Expose source documentation separately from supported API signatures."""

    for language, directory, alternate in (("en", reference, "ru/"), ("ru", reference / "ru", "../")):
        russian = language == "ru"
        title = "Внутренние функции и классы" if russian else "Implementation details"
        warning = "Эти определения могут меняться без предупреждения." if russian else "These definitions may change without notice."
        labels = {"private": "Внутренние определения", "dunder": "Специальные методы", "nested": "Вложенные определения"}
        switch = "English" if russian else "Русский"
        lines = [
            f'<!doctype html><html lang="{language}"><meta charset="utf-8"><title>{title}</title>',
            ('<style>body{max-width:65rem;margin:auto;padding:2rem;font:1rem/1.5 system-ui;overflow-wrap:anywhere}'
            'p{white-space:pre-wrap}article:target{outline:2px solid currentColor}</style>'),
            f'<nav><a href="tksbrokerapi.html">Python API</a> · <a href="{alternate}internals.html">{switch}</a></nav>',
            f"<h1>{title}</h1><p>{warning}</p>",
        ]

        for group, label in labels.items():
            lines.append(f"<h2>{label if russian else group.title()}</h2>")

            for symbol, (category, documentation) in sorted(entries.items()):
                if category == group:
                    anchor = escape(symbol.replace("#", ":"))
                    lines.append(
                        f'<article id="{anchor}"><h3><a href="#{anchor}">{escape(symbol)}</a></h3>'
                        f'<p>{escape(documentation)}</p></article>'
                    )

        lines.append("</html>")
        page = directory / "internals.html"
        page.write_text("\n".join(lines), encoding="utf-8")
        parsed = _PageLinks(Path("internals.html"))
        parsed.feed(page.read_text(encoding="utf-8"))
        parsed.close()

        if parsed.anchors != {name.replace("#", ":") for name in entries}:
            raise ValueError(f"Incomplete internal reference in {language}")


def _CheckCoverage(reference: Path) -> None:
    """Require public definitions in both editions and measure omitted implementation details."""

    groups: dict[str, set[str]] = {key: set() for key in ("public", "private", "dunder", "nested")}
    covered = set()
    undocumented = []
    internals = {}

    for source in sorted(PACKAGE.rglob("*.py")):
        path = source.relative_to(ROOT)
        module = path.parent if source.name == "__init__.py" else path.with_suffix("")
        pages = [base / module.with_suffix(".html") for base in (reference, reference / "ru")]
        anchors = set.intersection(*(
            set(re.findall(r'<(?:section|div) id="([^"]+)"', page.read_text(encoding="utf-8")))
            if page.is_file() else set() for page in pages
        ))

        for name, nested, documented in _Symbols(ast.parse(source.read_bytes(), filename=str(path))):
            symbol = f"{path.as_posix()}#{name}"
            *parents, leaf = name.split(".")

            if nested:
                group = "nested"

            elif any(part.startswith("_") for part in (*module.parts, *parents)):
                group = "private"

            elif leaf.startswith("_") and leaf != "__init__":
                group = "dunder" if leaf.startswith("__") and leaf.endswith("__") else "private"

            else:
                group = "public"

            groups[group].add(symbol)  # Property accessors share one HTML anchor.

            if group != "public":
                internals.setdefault(symbol, (group, documented))

            if name in anchors:
                covered.add(symbol)

            if not documented:
                undocumented.append(symbol)

    summary = ", ".join(f"{key} {len(names & covered)}/{len(names)}" for key, names in groups.items())
    sys.stdout.write(f"Public reference anchors in both languages: {summary}. Missing source docstrings: {len(undocumented)}.\n")

    if undocumented:
        raise ValueError("Missing source docstrings: " + ", ".join(undocumented))

    if missing := groups["public"] - covered:
        raise ValueError("Missing public API anchors in English or Russian: " + ", ".join(sorted(missing)))

    _WriteInternals(reference, internals)
    sys.stdout.write(f"Separate internal reference in both languages: {len(internals)}/{len(internals)}.\n")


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

    graphic = reference / ARCHITECTURE

    for directory in (reference, russian):
        page_path = directory / "tksbrokerapi.html"
        landing = page_path.read_text(encoding="utf-8")
        navigation = _PageLinks(page_path.relative_to(reference))
        navigation.feed(landing)
        navigation.close()
        docs = reference / "docs"
        guide = docs / directory.relative_to(reference) / "migration.md"
        guide_text = guide.read_text(encoding="utf-8")
        guide_links, guide_images = ParseMarkdownNavigation(guide_text)
        notes = (docs / "ru" if directory == russian else reference) / "CHANGELOG.md"
        manual = docs / "1.x" / ("README_RU.md" if directory == russian else "README.md")
        decisions = docs / "adr" / "README.md"
        api = (directory / "tksbrokerapi.html").relative_to(guide.parent, walk_up=True).as_posix()

        if api not in guide_links:
            raise ValueError(f"Missing API reference in {guide}")

        for target in (notes, graphic, guide, manual):
            link = target.relative_to(directory, walk_up=True).as_posix()

            if not target.is_file() or link not in navigation.hyperlinks:
                raise ValueError(f"Missing {link} in the API reference for {guide}")

        if graphic.relative_to(directory, walk_up=True).as_posix() not in navigation.images:
            raise ValueError(f"Missing {graphic.name} image in {navigation.path}")

        engineering = landing.partition('<section class="engineering-reference">')[2].partition("</section>")[0]
        decision_link = decisions.relative_to(directory, walk_up=True).as_posix()

        if not decisions.is_file() or f'href="{decision_link}" hreflang="en"' not in engineering:
            raise ValueError(f"Missing English architecture decision records in the engineering section for {guide}")

        for target, targets in ((notes, guide_links), (graphic, {src for _, src in guide_images})):
            if target.relative_to(guide.parent, walk_up=True).as_posix() not in targets:
                raise ValueError(f"Missing {target.name} in {guide}")

    CheckArchitecture(graphic.read_bytes())


class _PageLinks(HTMLParser):
    """Collect actual HTML targets and links, excluding script text and commented markup."""

    def __init__(self, path: Path) -> None:
        """Track the navigation of one generated module."""

        super().__init__()
        self.path = path
        self.anchors: set[str] = set()
        self.links: set[str] = set()
        self.hyperlinks: set[str] = set()
        self.images: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Include image and stylesheet paths as well as documentation links."""

        for name, value in attrs:
            if name == "id" and value:
                if value in self.anchors:
                    raise ValueError(f"Duplicate HTML anchor in {self.path}: {value}")

                self.anchors.add(value)

            elif name in ("src", "href") and value:
                self.links.add(value)

                if tag == "a" and name == "href":
                    self.hyperlinks.add(value)

                elif tag == "img" and name == "src":
                    self.images.add(value)


def _CheckLinks(reference: Path) -> None:
    """Check local files, HTML anchors and Markdown sections linked by both editions."""

    anchors = {}
    links = {}

    for path in reference.rglob("*.html"):
        page = _PageLinks(path.relative_to(reference))
        page.feed(path.read_text(encoding="utf-8"))
        page.close()
        anchors[path] = page.anchors
        links[path] = page.links

    for path in reference.rglob("*.md"):
        anchors[path] = set()
        guide_links, guide_images = ParseMarkdownNavigation(path.read_text(encoding="utf-8"), headings=anchors[path])
        links[path] = guide_links | {src for _, src in guide_images}

    for path, urls in sorted(links.items()):
        for url in sorted(urls):
            parts = urlsplit(url)

            if parts.scheme or parts.netloc:
                continue

            target = (path.parent / unquote(parts.path)).resolve() if parts.path else path
            fragment = unquote(parts.fragment)

            if not target.is_relative_to(reference) or not target.exists():
                raise ValueError(f"Missing local target in {path.relative_to(reference)}: {url}")

            if target.suffix == ".html" and fragment and fragment not in anchors.get(target, set()):
                raise ValueError(f"Unknown API anchor in {path.relative_to(reference)}: {url}")

            if target.suffix == ".md" and fragment and fragment.lower() not in anchors.get(target, set()):
                raise ValueError(f"Unknown Markdown section in {path.relative_to(reference)}: {url}")


if __name__ == "__main__":
    Main()
