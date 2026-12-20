"""Verify the Pages layout without installing pdoc or contacting a broker."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from BuildDocsPreview import EDITIONS, ROOT, BuildSite, _Nav
from CheckPackageDocs import ParseMarkdownNavigation


def _Build(site: Path, *, pages: bool) -> None:
    """Supply a minimal bilingual pdoc result and exercise the real site builder."""

    for language, (_, guide, migration, api, notes, manual) in EDITIONS.items():
        for name in (guide, migration, notes, manual):
            source = (site / name).with_suffix(".md")
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("# Example\n", encoding="utf-8")

        (site / api).parent.mkdir(parents=True, exist_ok=True)
        (site / api).write_text(f'<html lang="{language}">{_Nav(language, api)}</html>', encoding="utf-8")

    BuildSite(site, pages=pages)


class TestPages(unittest.TestCase):
    """Keep 2.0 homes and existing public 1.x bookmarks usable together."""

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

        with TemporaryDirectory() as work:
            site = Path(work)
            _Build(site, pages=True)
            self.assertEqual((site / ".nojekyll").read_bytes(), b"")
            self.assertNotIn("Preview documentation", (site / "index.html").read_text(encoding="utf-8"))
            self.assertNotIn("Предварительная документация", (site / "ru/index.html").read_text(encoding="utf-8"))
            self.assertIn('<base href="docs/1.x/README.html">', (site / "README_EN.html").read_text(encoding="utf-8"))
            self.assertEqual((site / "CHANGELOG_EN.html").read_bytes(), (site / "CHANGELOG.html").read_bytes())

            for name in ("docs/index.html", "docs/tksbrokerapi.html", "docs/search.js"):
                self.assertEqual((site / name).read_bytes(), (ROOT / name).read_bytes())

            self.assertNotEqual((site / "tksbrokerapi.html").read_bytes(), (site / "docs/tksbrokerapi.html").read_bytes())

    def test_PublishedLinks(self) -> None:
        """Check public API URLs skipped by local-only link validation, including deep links."""

        prefix = "https://fuzzy-technologies.com/TKSBrokerAPI/"
        sources = ("README.md", "PACKAGE_README.md", "docs/1.x/README.md", "docs/1.x/README_RU.md")

        with TemporaryDirectory() as work:
            site = Path(work)
            _Build(site, pages=True)

            for source in sources:
                links, _ = ParseMarkdownNavigation((ROOT / source).read_text(encoding="utf-8"))
                urls = {link.removeprefix(prefix) for link in links if link.startswith(prefix + "docs/tksbrokerapi/")}
                self.assertTrue(urls, f"Missing 1.x API link in {source}")

                for url in urls:
                    parts = urlsplit(url)
                    page = (site / parts.path).read_text(encoding="utf-8")

                    if parts.fragment:
                        self.assertIn(f'id="{unquote(parts.fragment)}"', page, f"Broken 1.x bookmark in {source}: {url}")
