"""Build a bilingual documentation preview or stage a static Pages directory without deploying it."""

import argparse
import re
from html import escape, unescape
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from markdown_it import MarkdownIt

if TYPE_CHECKING or __package__:
    from .CheckPackageDocs import _AddHeading
    from .PDocBuilder import ROOT, RenderReference, _CheckLinks, _PageLinks

else:
    from CheckPackageDocs import _AddHeading
    from PDocBuilder import ROOT, RenderReference, _CheckLinks, _PageLinks

EDITIONS = {
    "en": (
        "index.html", "docs/guide.html", "docs/migration.html", "tksbrokerapi.html",
        "CHANGELOG.html", "docs/1.x/README.html",
    ),
    "ru": (
        "ru/index.html", "docs/ru/guide.html", "docs/ru/migration.html", "ru/tksbrokerapi.html",
        "docs/ru/CHANGELOG.html", "docs/1.x/README_RU.html",
    ),
}
LABELS = {
    "en": ("Documentation", "User guide", "Migration to 2.0", "Python API", "Release notes", "1.x guide"),
    "ru": ("Документация", "Руководство", "Переход на 2.0", "Python API", "История изменений", "Руководство 1.x"),
}
OTHER = {"en": "ru", "ru": "en"}
LANGUAGE_NAMES = {"en": "English", "ru": "Русский"}
EXAMPLES = {"AnomalyVolumesDetector": "TKSAVDetector.py", "OrdersGridSetter": "TKSOrdersGridSetter.py"}
EXAMPLE_REVISION = "e0d38574515f29c0ca0619ffa5ce6ffec54c3f1b"


def _Page(title: str, language: str, body: str) -> str:
    """Wrap the rendered content in a readable, self-contained HTML page."""

    return f"""<!doctype html>
<html lang="{language}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · TKSBrokerAPI</title>
<style>
body {{max-width: 60rem; margin: 2rem auto; padding: 0 1rem; font: 1.05rem/1.6 system-ui, sans-serif; color: #172436;}}
a {{color: #2156a9;}}
a.bookmark:not(:target) {{display: none;}}
nav a {{display: inline-block; margin: 0 .85rem .5rem 0;}}
img {{max-width: 100%; height: auto;}}
pre {{overflow: auto; padding: 1rem; background: #edf2f7;}}
table {{display: block; overflow: auto; border-collapse: collapse;}}
:where(th, td) {{padding: .4rem .65rem; border: 1px solid #c9d2dc; text-align: left;}}
</style>
</head>
<body>
<main>
{body}
</main>
</body>
</html>
"""


def _Href(source: str, target: str) -> str:
    """Keep generated links valid under a GitHub Pages project prefix or local directory."""

    return Path(target).relative_to(Path(source).parent, walk_up=True).as_posix()


def _HtmlLink(url: str, *, inside_markdown: bool = False) -> str:
    """Use rendered guide routes and GitHub-style fragments for relative Markdown links."""

    parts = urlsplit(url)
    markdown = not (parts.scheme or parts.netloc or parts.path.startswith("/")) and parts.path.endswith(".md")
    same_page = inside_markdown and not (parts.scheme or parts.netloc or parts.path) and parts.fragment

    if not (markdown or same_page):
        return url

    path = parts.path.removesuffix(".md") + ".html" if markdown else ""
    fragment = quote(unquote(parts.fragment).lower())

    return urlunsplit(("", "", path, parts.query, fragment))


def _RenderGuide(markdown: MarkdownIt, text: str) -> tuple[str, str]:
    """Render Markdown with the same unique heading IDs used by the package validator."""

    env = {}
    blocks = markdown.parse(text, env)
    headings: set[str] = set()
    title = "TKSBrokerAPI"

    for index, block in enumerate(blocks):
        if block.type == "heading_open":
            heading = "".join(
                token.content for token in blocks[index + 1].children or () if token.type in {"text", "code_inline"}
            )

            if not headings:
                title = heading

            block.attrSet("id", _AddHeading(heading, headings))

    html = markdown.renderer.render(blocks, markdown.options, env)

    return title, _RewriteLinks(html, inside_markdown=True)


def _Nav(language: str, page: str) -> str:
    """Link the locale's home, guides, API and changelog by relative URL."""

    items = [
        f'<a href="{_Href(page, target)}">{label}</a>'
        for target, label in zip(EDITIONS[language], LABELS[language], strict=True) if target != page
    ]
    other = OTHER[language]
    equivalent = {"README_EN.html": "docs/1.x/README.html", "CHANGELOG_EN.html": "CHANGELOG.html"}.get(page, page)
    position = EDITIONS[language].index(equivalent) if equivalent in EDITIONS[language] else 0
    switch = _Href(page, EDITIONS[other][position])
    items.append(f'<a href="{switch}" lang="{other}" hreflang="{other}">{LANGUAGE_NAMES[other]}</a>')

    return f'<nav>{" ".join(items)}</nav>'


def _RewriteLinks(html: str, *, inside_markdown: bool = False) -> str:
    """Rewrite guide links in generated and inline HTML without changing source documents."""

    def Replace(match: re.Match[str]) -> str:
        """Preserve the original markup if its destination needs no translation."""

        url = unescape(match[3])
        target = _HtmlLink(url, inside_markdown=inside_markdown)

        if target == url:
            return match[0]

        return f'{match[1]}{match[2]}{escape(target, quote=True)}{match[2]}'

    return re.sub(r"""(<a\b[^>]*?\shref=)(["'])(.*?)\2""", Replace, html)


def _CheckRoutes(site: Path) -> None:
    """Require real hyperlinks between each home, migration guide and API landing page."""

    for language, (home, guide, migration, api, notes, legacy) in EDITIONS.items():
        other_home, other_guide, other_migration, other_api, _, _ = EDITIONS[OTHER[language]]
        routes = {
            home: (guide, migration, api, notes, legacy, other_home),
            guide: (home, migration, api, notes, legacy, other_guide),
            migration: (guide, api, notes, other_migration),
            api: (migration, notes, legacy, other_api),
        }

        for source, targets in routes.items():
            parsed = _PageLinks(Path(source))
            rendered = (site / source).read_text(encoding="utf-8")
            parsed.feed(rendered)
            parsed.close()

            if f'<html lang="{language}">' not in rendered:
                raise ValueError(f"Expected a {language} page at {source}")

            for target in targets:
                if _Href(source, target) not in parsed.hyperlinks or not (site / target).is_file():
                    raise ValueError(f"Missing preview link from {source} to {target}")


def _StagePages(site: Path) -> None:
    """Keep the original 1.x pdoc URLs and search index under the project prefix."""

    # Frozen pdoc pages reuse heading IDs such as "parameters". Copy them byte for
    # byte after strict validation of the generated 2.x pages.
    modules = ("TKSBrokerAPI", "TKSEnums", "Templates", "TradeRoutines", "UniLogger", "__main__")
    files = ("index.html", "search.js", "tksbrokerapi.html", *(f"tksbrokerapi/{name}.html" for name in modules))

    for name in files:
        target = site / "docs" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / "docs" / name, target)

    (site / ".nojekyll").touch()


def _StageSources(site: Path) -> None:
    """Restore public downloads before rendering so both raw and HTML links are validated."""

    # Keep the 1.x heading order frozen. Inserting 2.0 changes the release of #digest and its siblings.
    copyfile(ROOT / "docs/1.x/CHANGELOG.md", site / "CHANGELOG_EN.md")
    manual = (site / "docs/1.x/README.md").read_text(encoding="utf-8")
    prefixes = {"../../": "", "../": "docs/", "README_RU.md": "docs/1.x/README_RU.md"}
    manual = re.sub(
        r'(\]\(|(?:href|src)=")(\.\./\.\./|\.\./|README_RU\.md)',
        lambda match: match[1] + prefixes[match[2]], manual,
    )
    (site / "README_EN.md").write_text(manual, encoding="utf-8")

    examples = Path("docs/examples")
    (site / examples).mkdir(parents=True, exist_ok=True)

    for name in ("HampelFilteringExample.ipynb", "HampelFilteringExample_EN.ipynb", "TestAnomalyFilter.py"):
        copyfile(ROOT / examples / name, site / examples / name)

    for folder, script in EXAMPLES.items():
        target = site / examples / folder
        target.mkdir(parents=True, exist_ok=True)
        source = ROOT / examples / folder
        copyfile(source / script, target / script)
        readme = (source / "README.md").read_text(encoding="utf-8")
        repository = f"https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/{EXAMPLE_REVISION}/docs/examples/{folder}"

        # Link to tracked templates. Never publish configuration from a working directory.
        for name in ("config.yaml", "secrets.example.yaml"):
            readme = readme.replace(f"](./{name})", f"]({repository}/{name})")

        (target / "README.md").write_text(readme, encoding="utf-8")


def _RussianBookmarks(site: Path) -> str:
    """Forward only known Russian root fragments, with a visible fallback link without JavaScript."""

    manual = EDITIONS["ru"][-1]
    page = _PageLinks(Path(manual))
    page.feed((site / manual).read_text(encoding="utf-8"))
    page.close()
    links = [
        f'<a class="bookmark" id="{escape(key)}" href="{manual}#{quote(key)}" lang="ru">Руководство 1.x</a>'
        for key in sorted(page.anchors)
    ]

    return "\n".join(links) + """
<script>
function openBookmark() {
    const link = document.querySelector("a.bookmark:target");
    if (link) location.replace(link.href);
}
window.addEventListener("load", openBookmark);
window.addEventListener("hashchange", openBookmark);
</script>"""


def BuildSite(site: Path, *, pages: bool = False) -> None:
    """Compose and validate HTML guides alongside the unchanged pdoc URLs."""

    for page in site.rglob("*.html"):
        text = page.read_text(encoding="utf-8")
        linked = _RewriteLinks(text)

        if linked != text:
            page.write_text(linked, encoding="utf-8")

    if pages:
        _StageSources(site)

    markdown = MarkdownIt("commonmark", {"html": True}).enable("table")

    for source in sorted(site.rglob("*.md")):
        page = source.relative_to(site).with_suffix(".html").as_posix()

        if pages and source.parent.name in EXAMPLES and source.name == "README.md":
            page = source.with_name("index.html").relative_to(site).as_posix()

        language = "ru" if page.startswith("docs/ru/") or page == "docs/1.x/README_RU.html" else "en"
        title, body = _RenderGuide(markdown, source.read_text(encoding="utf-8"))

        if pages and page == "CHANGELOG_EN.html":
            body = '<p><strong>1.x archive · <a href="CHANGELOG.html">Current release notes</a></strong></p>' + body

        (site / page).write_text(_Page(title, language, _Nav(language, page) + body), encoding="utf-8")

    for language, (home, *_) in EDITIONS.items():
        title = LABELS[language][0]
        if pages:
            intro = "Торговая платформа для Python и командной строки." if language == "ru" else (
                "Trading platform for Python and the command line."
            )

        else:
            intro = (
                "Предварительная документация торговой платформы."
                if language == "ru" else "Preview documentation for the trading platform."
            )

        body = f'<h1>TKSBrokerAPI 2.0</h1><p>{intro}</p>{_Nav(language, home)}'

        if pages and language == "en":
            body += _RussianBookmarks(site)

        (site / home).write_text(_Page(title, language, body), encoding="utf-8")

    _CheckLinks(site)
    _CheckRoutes(site)

    if pages:
        _StagePages(site)


def Main() -> None:
    """Create a fresh preview only after the staged site passes link validation."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory outside the checkout")
    parser.add_argument("--pages", action="store_true", help="Stage static Pages files and 1.x URLs without publishing")
    args = parser.parse_args()
    output = args.output.absolute()

    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(ROOT):
        parser.error("The output must be a new directory outside the checkout")

    with TemporaryDirectory(dir=output.parent) as work_dir:
        site = Path(work_dir) / "site"
        RenderReference(site)
        BuildSite(site, pages=args.pages)
        site.rename(output)

    kind = "Pages directory" if args.pages else "documentation preview"
    print(f"EN and RU {kind} verified at {output}")


if __name__ == "__main__":
    Main()
