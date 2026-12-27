"""Verify the Pages layout without installing pdoc or contacting a broker."""

import json
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from BuildDocsPreview import EDITIONS, ROOT, BuildSite, _Nav
from CheckPackageDocs import ParseMarkdownNavigation
from PDocBuilder import _CopyGuides

HISTORY = json.loads((ROOT / "tools/fixtures/pages-1.x.json").read_text(encoding="utf-8"))


class _Bookmarks(HTMLParser):
    """Read the actual release of each heading and the destination of each home bookmark."""

    def __init__(self, path: Path) -> None:
        """Parse one staged page independently of the Markdown slug generator."""

        super().__init__()
        self.parent = ""
        self.headings: dict[str, str] = {}
        self.routes: dict[str, str] = {}
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Scope subsections to the preceding release, even when their IDs repeat across editions."""

        attributes = dict(attrs)
        key = attributes.get("id")

        if not key:
            return

        if tag in ("h1", "h2", "h3"):
            self.parent = key

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.headings[key] = self.parent

        if tag == "a" and (href := attributes.get("href")):
            self.routes[key] = unquote(href)


def _Build(site: Path, *, pages: bool) -> None:
    """Supply a minimal bilingual pdoc result and exercise the real site builder."""

    _CopyGuides(site)

    for language, (_, _, _, api, _, _) in EDITIONS.items():
        (site / api).parent.mkdir(parents=True, exist_ok=True)
        (site / api).write_text(f'<html lang="{language}">{_Nav(language, api)}</html>', encoding="utf-8")

    modules = (
        "TKSBrokerAPI", "Templates", "TradeRoutines", "depth", "overview", "timeframes", "connectors/contract",
        "connectors/order_book", "connectors/tinvest/bonds", "connectors/tinvest/order_book",
        "connectors/tinvest/overview", "connectors/tinvest/portfolio", "presentation/renderers", "presentation/serialization",
    )

    for module in modules:
        page = site / f"tksbrokerapi/{module}.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.touch()

    BuildSite(site, pages=pages)


class TestPages(unittest.TestCase):
    """Keep 2.0 homes and existing public 1.x bookmarks usable together."""

    @classmethod
    def setUpClass(cls) -> None:
        """Share a single read-only Pages build across the historical URL checks."""

        cls.site = Path(cls.enterClassContext(TemporaryDirectory()))
        _Build(cls.site, pages=True)

    def test_Preview(self) -> None:
        """Default previews must retain both warnings and omit the deployment marker."""

        with TemporaryDirectory() as work:
            site = Path(work)
            _Build(site, pages=False)
            self.assertIn("Preview documentation", (site / "index.html").read_text(encoding="utf-8"))
            self.assertIn("Предварительная документация", (site / "ru/index.html").read_text(encoding="utf-8"))
            self.assertFalse((site / ".nojekyll").exists())
            self.assertFalse((site / "docs/tksbrokerapi.html").exists())

    def test_Pages(self) -> None:
        """Keep both homes, historical aliases and the 1.x reference separate from the new API."""

        site = self.site
        self.assertEqual((site / ".nojekyll").read_bytes(), b"")
        self.assertNotIn("Preview documentation", (site / "index.html").read_text(encoding="utf-8"))
        self.assertNotIn("Предварительная документация", (site / "ru/index.html").read_text(encoding="utf-8"))
        self.assertEqual(_Bookmarks(site / "README_EN.html").headings, _Bookmarks(site / "docs/1.x/README.html").headings)
        self.assertIn('href="docs/1.x/README_RU.html" lang="ru"', (site / "README_EN.html").read_text(encoding="utf-8"))

        for name in ("docs/index.html", "docs/tksbrokerapi.html", "docs/search.js"):
            self.assertEqual((site / name).read_bytes(), (ROOT / name).read_bytes())

        self.assertNotEqual((site / "tksbrokerapi.html").read_bytes(), (site / "docs/tksbrokerapi.html").read_bytes())

    def test_PublishedBookmarks(self) -> None:
        """Compare pre-rollout bookmarks with their original releases and Russian guide sections."""

        site = self.site
        notes = site / "CHANGELOG_EN.html"

        with self.subTest(page=notes.name):
            self.assertEqual(_Bookmarks(notes).headings, HISTORY["changelog"])
            self.assertIn('href="CHANGELOG.html"', notes.read_text(encoding="utf-8"))
            self.assertIn("tksbrokerapi-20", _Bookmarks(site / "CHANGELOG.html").headings)

        home = site / "index.html"
        self.assertIn('<html lang="en">', home.read_text(encoding="utf-8"))
        self.assertEqual(_Bookmarks(home).routes, {key: f"docs/1.x/README_RU.html#{key}" for key in HISTORY["ru"]})

    def test_PublishedArticles(self) -> None:
        """Render the feature and migration articles along with the guides they reference."""

        articles = (
            "order-book-depth", "portfolio-exits", "trailing", "bond-reports", "ru/bond-reports", "overview",
            "fund-economics", "exit-profit", "renderers", "projection-serialization",
        )

        for article in articles:
            with self.subTest(article=article):
                self.assertTrue(_Bookmarks(self.site / f"docs/{article}.html").headings)

    def test_PublishedDownloads(self) -> None:
        """Require two browsable example directories and seven raw downloads with no local configuration."""

        site = self.site
        examples = site / "docs/examples"

        for name in ("README_EN.md", "CHANGELOG_EN.md"):
            with self.subTest(download=name):
                self.assertIn("# TKSBrokerAPI", (site / name).read_text(encoding="utf-8"))

        for name, script in (("AnomalyVolumesDetector", "TKSAVDetector.py"), ("OrdersGridSetter", "TKSOrdersGridSetter.py")):
            with self.subTest(example=name):
                folder = examples / name
                self.assertEqual({path.name for path in folder.iterdir()}, {"index.html", "README.md", script})
                self.assertTrue(_Bookmarks(folder / "index.html").headings)
                readme = (folder / "README.md").read_text(encoding="utf-8")
                self.assertTrue(readme.startswith("# "))

                self.assertIn(f"cd docs/examples/{name}", readme)
                self.assertNotRegex(readme, r"\bdevelop\b")
                self.assertNotIn("pip install ../../..", readme)
                self.assertEqual(readme.count("--only-binary=tksbrokerapi"), 2)
                self.assertIn("https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases)", readme)

                for template in ("config.yaml", "secrets.example.yaml"):
                    self.assertIn(template, readme)
                    self.assertNotIn(f"](./{template})", readme)

        for name in ("HampelFilteringExample.ipynb", "HampelFilteringExample_EN.ipynb", "TestAnomalyFilter.py"):
            with self.subTest(download=name):
                self.assertEqual((examples / name).read_bytes(), (ROOT / "docs/examples" / name).read_bytes())

    def test_ProjectReadme(self) -> None:
        """Keep both agent prompts and the architecture diagram on the 2.0 landing page."""

        links, images = ParseMarkdownNavigation((ROOT / "README.md").read_text(encoding="utf-8"))
        links = {unquote(url) for url in links}
        self.assertIn("docs/guide.md#ai-agent-quickstart", links)
        self.assertIn("docs/ru/guide.md#быстрый-старт-с-ии-агентом", links)
        self.assertIn("docs/media/TKSBrokerAPI-architecture.svg", {src for _, src in images})
        self.assertEqual({url for url in links if url.startswith("docs/1.x/")},
                         {"docs/1.x/README.md", "docs/1.x/README_RU.md"})

    def test_ReadmeBilingualLinkRows(self) -> None:
        """Keep the four bilingual navigation rows grouped as English | Russian."""

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        rows = [line for line in readme.splitlines() if "](docs/ru/" in line
                or "](docs/1.x/README_RU.md)" in line]
        self.assertEqual(len(rows), 4)

        for row in rows:
            with self.subTest(row=row):
                self.assertEqual(row.count(" | "), 1)
                left, right = row.split(" | ")
                english, _ = ParseMarkdownNavigation(left)
                russian, _ = ParseMarkdownNavigation(right)
                self.assertTrue(english and russian)

                for link in english | russian:
                    localized = link.startswith("docs/ru/") or link == "docs/1.x/README_RU.md"
                    self.assertEqual(localized, link in russian, link)

                self.assertFalse(english & russian)

    def test_ReleasedQuickstarts(self) -> None:
        """Keep the manual installation and the agent's read-only quickstart usable."""

        for source in ("README.md", "docs/guide.md", "docs/ru/guide.md"):
            with self.subTest(source=source):
                text = (ROOT / source).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"[a-f0-9]{40}|2\.0\.dev|TKS_SOURCE_REVISION")
                install = 'python -m pip install --only-binary=tksbrokerapi "tksbrokerapi>=2.0,<2.1"'
                self.assertIn(install, text)

                if source != "README.md":
                    before, fenced = text.split("```text\n", 1)
                    prompt, after = fenced.split("\n```", 1)
                    self.assertIn(install, before + after)
                    self.assertIn("/TKSBrokerAPI/releases", before + after)

                    for required in ("wheel", "PyPI", "venv", "3.14", "3.15", "tksbrokerapi --version"):
                        self.assertIn(required, prompt)

                    self.assertNotRegex(prompt, r"\{V\}|refs/tags|importlib\.metadata|portfolio_exits\.py|\btag\b|тег")
                    self.assertEqual([line for line in prompt.splitlines() if "--sandbox" in line], [
                        "tksbrokerapi --sandbox --accounts",
                        "tksbrokerapi --sandbox --ticker SBER:TQBR --price",
                    ])
                    condition = prompt.split("tksbrokerapi --sandbox", 1)[0].splitlines()[-1].casefold()
                    consent = ("только", "соглас") if "/ru/" in source else ("only", "permission")

                    for required in (*consent, "tks_sandbox_token"):
                        self.assertIn(required, condition)

    def test_PublishedLinks(self) -> None:
        """Check public API URLs skipped by local-only link validation, including deep links."""

        prefix = "https://fuzzy-technologies.com/TKSBrokerAPI/"
        sources = ("README.md", "PACKAGE_README.md", "docs/1.x/README.md", "docs/1.x/README_RU.md")

        site = self.site

        for source in sources:
            links, _ = ParseMarkdownNavigation((ROOT / source).read_text(encoding="utf-8"))
            urls = {link.removeprefix(prefix) for link in links if link.startswith(prefix + "docs/tksbrokerapi/")}
            if source == "README.md":
                self.assertFalse(urls, "Keep direct 1.x API links in the archived guides")
            else:
                self.assertTrue(urls, f"Missing 1.x API link in {source}")

            for url in urls:
                parts = urlsplit(url)
                page = (site / parts.path).read_text(encoding="utf-8")

                if parts.fragment:
                    self.assertIn(f'id="{unquote(parts.fragment)}"', page, f"Broken 1.x bookmark in {source}: {url}")
