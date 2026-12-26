"""Exercise the API preview checks without a pdoc or broker installation."""

import re
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import unquote, urlsplit

import PDocBuilder as builder
import pytest


def test_ImportBuilderAsModule() -> None:
    """Keep the builder importable through the tools package as well as by script path."""

    from tools import PDocBuilder

    assert PDocBuilder.ROOT == builder.ROOT, "The module import changed the source directory"


def test_FillProtectionGuideInPreview(tmp_path: Path) -> None:
    """Follow the release and migration links to the staged fill policy without a network connection."""

    builder._CopyGuides(tmp_path)
    guide = tmp_path / "docs" / "order-prices.md"
    assert guide.is_file(), "The offline preview omitted the order pricing guide"
    headings: set[str] = set()
    builder.ParseMarkdownNavigation(guide.read_text(encoding="utf-8"), headings=headings)

    for page in (tmp_path / "CHANGELOG.md", tmp_path / "docs" / "migration.md"):
        links, _ = builder.ParseMarkdownNavigation(page.read_text(encoding="utf-8"))
        target = guide.relative_to(page.parent).as_posix()
        anchor = "choose-how-to-handle-missing-fill-details"
        assert f"{target}#{anchor}" in links and anchor in headings, f"Broken fill policy link from {page.name}"


@pytest.mark.parametrize(("topic", "release", "translation"), [
    ("docs/timeframes.md", "CHANGELOG.md", "docs/ru/timeframes.md"),
    ("docs/ru/timeframes.md", "docs/ru/CHANGELOG.md", "docs/timeframes.md"),
])
def test_FirstPassageGuidesInPreview(tmp_path: Path, topic: str, release: str, translation: str) -> None:
    """Follow guide and release links to the staged topic and switch languages."""

    builder._CopyGuides(tmp_path)
    article = tmp_path / topic
    assert article.is_file(), f"The offline preview omitted {topic}"
    text = article.read_text(encoding="utf-8")
    links, _ = builder.ParseMarkdownNavigation(text)
    other = tmp_path / translation
    assert other.is_file(), f"The offline preview omitted {translation}"
    assert other.relative_to(article.parent, walk_up=True).as_posix() in links, f"Missing language switch in {topic}"

    for source in (article.parent / "guide.md", tmp_path / release):
        links, _ = builder.ParseMarkdownNavigation(source.read_text(encoding="utf-8"))
        target = article.relative_to(source.parent, walk_up=True).as_posix()
        assert any(urlsplit(link).path == target for link in links), f"{source.name} does not link to {topic}"


def test_HtmlPreviewRoutes(tmp_path: Path) -> None:
    """Render guide anchors and reject a language switch hidden in an HTML comment."""

    from BuildDocsPreview import EDITIONS, BuildSite, _CheckRoutes

    for language, (_, guide, migration, api, notes, manual) in EDITIONS.items():
        other = "ru" if language == "en" else "en"
        other_guide = Path(EDITIONS[other][1]).with_suffix(".md")
        other_migration = Path(EDITIONS[other][2]).with_suffix(".md")
        other_api = Path(EDITIONS[other][3])
        guide_link = other_guide.relative_to(Path(guide).parent, walk_up=True).as_posix()
        migration_link = other_migration.relative_to(Path(migration).parent, walk_up=True).as_posix()
        original = f'## Example\n\n[Language]({guide_link})\n\n<a href="#Example">Jump</a>\n'
        sources = (
            (guide, original), (migration, f"[Language]({migration_link})\n"),
            (notes, "# Release notes\n"), (manual, "# Archived guide\n"),
        )

        for path, content in sources:
            source = (tmp_path / path).with_suffix(".md")
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(content, encoding="utf-8")

        landing = tmp_path / api
        landing.parent.mkdir(parents=True, exist_ok=True)
        targets = [Path(target).with_suffix(".md") for target in (migration, notes, manual)] + [other_api]
        links = "".join(
            f'<a href="{target.relative_to(Path(api).parent, walk_up=True).as_posix()}">Open</a>' for target in targets
        )
        landing.write_text(f'<html lang="{language}">{links}</html>', encoding="utf-8")

    BuildSite(tmp_path)
    english = (tmp_path / "docs" / "guide.html").read_text(encoding="utf-8")
    assert '<h2 id="example">' in english and '<a href="#example">Jump</a>' in english
    assert '<a href="ru/guide.html">Language</a>' in english
    assert '<a href="ru/guide.html" lang="ru"' in english
    assert '<a href="../guide.html" lang="en"' in (tmp_path / "docs/ru/guide.html").read_text(encoding="utf-8")
    source = (tmp_path / "docs" / "guide.md").read_text(encoding="utf-8")
    assert "[Language](ru/guide.md)" in source and 'href="#Example"' in source

    home = tmp_path / "index.html"
    original = home.read_text(encoding="utf-8")
    switch = '<a href="ru/index.html" lang="ru" hreflang="ru">Русский</a>'
    assert switch in original, "The English home has no Russian language switch"
    home.write_text(original.replace(switch, f"<!-- {switch} -->"), encoding="utf-8")

    with pytest.raises(ValueError, match=r"index.html to ru/index.html"):
        _CheckRoutes(tmp_path)


@pytest.mark.parametrize(
    ("page", "switch", "titles"),
    [
        ("guide.md", "ru/guide.md", [
            "Getting started", "First sandbox session", "CLI reference", "Instruments and quotes",
            "Portfolio and exports", "Account reports", "Trading", "History and bonds", "Python walkthroughs",
        ]),
        ("ru/guide.md", "../guide.md", [
            "Начало работы", "Первая сессия в песочнице", "Справка по CLI", "Инструменты и котировки",
            "Портфель и экспорт", "Отчёты по счёту", "Торговля", "История и облигации", "Практические примеры на Python",
        ]),
    ],
)
def test_UserGuideTopics(page: str, switch: str, titles: list[str]) -> None:
    """Keep the nine approved headings linked from the guide and legacy inventory."""

    text = (builder.DOCS / page).read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings == titles, f"The approved guide topics changed in {page}"
    links, _ = builder.ParseMarkdownNavigation(text)
    contents = {unquote(url.fragment) for link in links if not (url := urlsplit(link)).path and url.fragment}
    expected = {title.lower().replace(" ", "-") for title in titles}
    assert contents == expected, f"The table of contents does not link all topics in {page}"
    assert switch in links, f"Missing language switch in {page}"
    inventory, _ = builder.ParseMarkdownNavigation((builder.DOCS / "compatibility-policy.md").read_text(encoding="utf-8"))
    mapped = {unquote(url.fragment) for link in inventory if (url := urlsplit(link)).path == page}
    assert mapped == expected, f"The guide inventory does not link all topics in {page}"


def test_LegacyGuideTopics() -> None:
    """Keep every 1.x heading in the review inventory reached from both migration guides."""

    policy = (builder.DOCS / "compatibility-policy.md").read_text(encoding="utf-8")
    _, heading, review = policy.partition("\n## Legacy guide inventory\n")
    assert heading, "The legacy guide review inventory is missing"
    inventory, _ = builder.ParseMarkdownNavigation(review.partition("\n## ")[0])
    outlines = []

    for folder, name, policy_link in (
        ("", "README.md", "compatibility-policy.md#legacy-guide-inventory"),
        ("ru", "README_RU.md", "../compatibility-policy.md#legacy-guide-inventory"),
    ):
        migration, _ = builder.ParseMarkdownNavigation(
            (builder.DOCS / folder / "migration.md").read_text(encoding="utf-8"),
        )
        assert policy_link in migration, f"The migration guide for {name} has no link to the legacy inventory"

        text = (builder.DOCS / "1.x" / name).read_text(encoding="utf-8")
        # Example reports have their own Markdown headings inside code blocks.
        prose = re.sub(r"^```.*?^```[^\n]*", "", text, flags=re.MULTILINE | re.DOTALL)
        headings = re.findall(r"^(#{2,}) (.+)$", prose, flags=re.MULTILINE)
        contents = re.findall(r"\[([^\]]+)\]\(#([^)]+)\)", prose.partition("\n## ")[0])
        titles = [title for _, title in headings]
        assert len(headings) == 38 and len(contents) == 30, f"The legacy guide outline changed in {name}"

        anchors: set[str] = set()
        document_title = re.search(r"^# .+$", prose, flags=re.MULTILINE)
        assert document_title, f"The legacy guide title is missing in {name}"
        title_anchors: set[str] = set()
        builder.ParseMarkdownNavigation(text, headings=anchors)
        builder.ParseMarkdownNavigation(document_title.group(), headings=title_anchors)
        mapped = {
            unquote(url.fragment) for link in inventory
            if (url := urlsplit(link)).path == f"1.x/{name}" and not url.scheme and not url.netloc
        }
        expected = anchors - title_anchors
        assert mapped == expected, f"Review links for {name} missing {expected - mapped}, extra {mapped - expected}"

        for label, fragment in contents:
            assert titles.count(label) == 1, f"Missing or ambiguous topic in {name}: {label}"
            assert fragment.casefold() == label.casefold().replace(" ", "-"), f"Stale link in {name}: {fragment}"

        outlines.append(([level for level, _ in headings], [titles.index(label) for label, _ in contents]))

    assert outlines[0] == outlines[1], "English and Russian guide topics no longer correspond"


def test_ClassScopedAnnotations() -> None:
    """Keep distinct PEP 695 parameters local and remove temporary names even after a failed build."""

    class First[Row]:
        """One source of a forward reference."""

    class Second[Row]:
        """An independent source using the same parameter name."""

    with pytest.raises(ValueError, match="Cannot shadow"), ExitStack() as stack:
        builder._BindTypeParameters(stack, First, Second)
        assert First.Row is First.__type_params__[0], "pdoc cannot resolve the first class's type parameter"
        assert Second.Row is Second.__type_params__[0], "The second class received a foreign parameter"
        builder._BindTypeParameters(stack, First)

    assert not hasattr(First, "Row") and not hasattr(Second, "Row"), "Temporary type names survived rendering"


class _Source:
    """An inherited name must survive temporary bindings."""

    Value = object()


class _Group:
    """A documented namespace with a nested generic."""

    class History[Value, Delta](_Source):
        """A newly documented generic with an instance-only annotation."""

        def __init__(self) -> None:
            """Store both class-local parameters in a private attribute."""

            self._pending: tuple[Value, Delta] | None = None

    Alias = History


def test_DiscoverPrivateInitializerAnnotations() -> None:
    """Expose the declaring class's parameters even for fields found only in __init__."""

    with ExitStack() as stack:
        builder._BindTypeParameters(stack, *builder._GenericClasses(sys.modules[__name__]))
        names = vars(_Group.History)
        assert (names["Value"], names["Delta"]) == _Group.History.__type_params__, "Missing initializer type names"

    assert _Group.History.Value is _Source.Value and not hasattr(_Group.History, "Delta"), "Stale type parameters"


def test_NestedModuleLinks(tmp_path: Path) -> None:
    """Follow relative pages and decoded fragments from either edition, ignoring external links and comments."""

    nested = tmp_path / "ru" / "domain"
    nested.mkdir(parents=True)
    (tmp_path / "market.html").write_text('<section id="Market.Read"></section>', encoding="utf-8")
    (nested / "data.html").write_text(
        '<a href="../../market.html?lang=en#Market%2ERead">Read</a>'
        '<a href="https://example.invalid/data">External</a><!-- <img src="stale.svg"> -->',
        encoding="utf-8",
    )
    (nested / "guide.md").write_text(
        "[Read][market]\n\n[market]: ../../market.html#Market.Read\n\n"
        "<!-- [Comment](missing.md) -->\n\n"
        "`[Inline example](missing.md)`\n\n"
        "```markdown\n[Fenced example](missing.md)\n```\n",
        encoding="utf-8",
    )
    builder._CheckLinks(tmp_path)


def test_MarkdownSectionLinks(tmp_path: Path) -> None:
    """Resolve visible heading text, repeated titles and encoded links from either HTML or Markdown."""

    guide = tmp_path / "guide.md"
    guide.write_text(
        "## **After** · Read a `2.0` snapshot\n\n"
        "Replay\n------\n\n## Replay\n\n## Replay-1\n\n"
        "[Local](#Replay-1) [Collision](#replay-1-1) [Back](#after--read-a-20-snapshot)\n"
        "[External](https://example.org/guide.md#not-local)\n",
        encoding="utf-8",
    )
    (tmp_path / "index.html").write_text(
        '<a href="guide.md?mode=all#replay%2D1">Read</a>', encoding="utf-8",
    )
    builder._CheckLinks(tmp_path)


@pytest.mark.parametrize("source", ["index.html", "notes.md", "guide.md"])
def test_ObsoleteSectionInExistingGuide(tmp_path: Path, source: str) -> None:
    """A heading inside a comment or fenced report cannot satisfy a real navigation link."""

    guide = tmp_path / "guide.md"
    guide.write_text("## Read\n\n<!--\n## Removed\n-->\n\n```text\n## Removed\n```\n\n", encoding="utf-8")
    target = "#removed" if source == "guide.md" else "guide.md#removed"
    link = f'<a href="{target}">Read</a>' if source == "index.html" else f"[Read]({target})"

    with (tmp_path / source).open("a", encoding="utf-8") as stream:
        stream.write(link)

    with pytest.raises(ValueError, match=rf"{source}.*#removed"):
        builder._CheckLinks(tmp_path)


def test_OfflineDesignLinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Include the decision index, facade ADR and referenced guides with nested API links."""

    docs = tmp_path / "source"
    (docs / "adr").mkdir(parents=True)
    (docs / "architecture.md").write_text("[Facade](adr/0008-broker-facade.md)", encoding="utf-8")
    (docs / "adr" / "README.md").write_text("[Facade](0008-broker-facade.md)", encoding="utf-8")
    (docs / "adr" / "0008-broker-facade.md").write_text(
        "[Client lifecycle](../client-lifecycle.md) · [Operation](../connector-contract.md)", encoding="utf-8",
    )
    (docs / "client-lifecycle.md").write_text("# Owning a connector session", encoding="utf-8")
    (docs / "connector-contract.md").write_text(
        "[Adapter](../tksbrokerapi/connectors/tinvest/portfolio.py)", encoding="utf-8",
    )
    monkeypatch.setattr(builder, "DOCS", docs)
    preview = tmp_path / "preview"
    adapter = preview / "tksbrokerapi" / "connectors" / "tinvest" / "portfolio.html"
    adapter.parent.mkdir(parents=True)
    adapter.touch()

    builder._CopyDesign(preview / "docs")

    assert (preview / "docs" / "adr" / "README.md").is_file(), "The offline preview lost its decision index"
    builder._CheckLinks(preview)


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("hidden", ["image", "link"])
def test_LandingRequiresTheVisibleGuideDiagram(tmp_path: Path, language: str, hidden: str) -> None:
    """The diagram and its hyperlink must both be active in each generated edition."""

    root = tmp_path / "docs"
    graphic = root / "media" / "TKSBrokerAPI-architecture.svg"
    graphic.parent.mkdir(parents=True)
    shutil.copyfile(builder.DOCS / "media" / graphic.name, graphic)
    decisions = root / "adr" / "README.md"
    decisions.parent.mkdir()
    decisions.touch()
    (root / "1.x").mkdir()

    for locale, base in (("en", tmp_path), ("ru", tmp_path / "ru")):
        base.mkdir(exist_ok=True)
        guide = root / base.relative_to(tmp_path) / "migration.md"
        guide.parent.mkdir(exist_ok=True)
        notes = (guide.parent if locale == "ru" else tmp_path) / "CHANGELOG.md"
        manual = root / "1.x" / ("README_RU.md" if locale == "ru" else "README.md")
        notes.touch()
        manual.touch()
        page = base / "tksbrokerapi.html"
        guide.write_text(
            f"[API]({page.relative_to(guide.parent, walk_up=True).as_posix()}) "
            f"[Notes]({notes.relative_to(guide.parent, walk_up=True).as_posix()}) "
            f"![Architecture]({graphic.relative_to(guide.parent, walk_up=True).as_posix()})", encoding="utf-8",
        )
        other, prefix = ("ru", "ru") if locale == "en" else ("en", "..")
        links = "".join(
            f'<a href="{target.relative_to(base, walk_up=True).as_posix()}">Open</a>'
            for target in (notes, guide, manual)
        )
        diagram = graphic.relative_to(base, walk_up=True).as_posix()
        image = f'<img src="{diagram}">'
        link = f'<a href="{diagram}">Diagram</a>'

        if locale == language:
            if hidden == "image":
                image = f"<!-- {image} -->"

            else:
                link = f"<!-- {link} -->"

        page.write_text(
            f'<a href="{prefix}/tksbrokerapi.html" lang="{other}">Switch</a>{links}{link}{image}'
            f'<section class="engineering-reference">'
            f'<a href="{decisions.relative_to(base, walk_up=True).as_posix()}" hreflang="en">ADR</a></section>',
            encoding="utf-8",
        )

    with pytest.raises(ValueError, match=r"architecture.svg"):
        builder._CheckNavigation(tmp_path)


def test_LanguageSwitchFollowsTheSelectedMember() -> None:
    """Run the actual template script against browser URL semantics and simulated navigation events."""

    node = shutil.which("node")

    if node is None:
        pytest.skip("The language switch script requires Node.js")

    template = (builder.DOCS / "templates/module.html.jinja2").read_text(encoding="utf-8")
    script = template.partition('<script id="language-anchor">')[2].partition("</script>")[0]
    setup = """
const assert = require("node:assert/strict");
const link = new URL("file:///preview/ru/domain/market.html");
const events = {};
const listen = (event, handler) => events[event] = handler;
const document = {currentScript: {previousElementSibling: link}, addEventListener: listen};
const window = {location: new URL("file:///preview/domain/market.html#Market.Read"), addEventListener: listen};
"""
    checks = """
assert.equal(link.href, "file:///preview/ru/domain/market.html#Market.Read");
window.location.hash = "#Market.Enrich";
events.hashchange();
assert.equal(link.hash, "#Market.Enrich");
window.location.hash = "";
events.input();
assert.equal(link.href, "file:///preview/ru/domain/market.html");
"""
    subprocess.run([node, "-e", setup + script + checks], check=True, timeout=10)


@pytest.mark.parametrize(("file", "content", "problem"), [
    ("market.html", '<a href="#Missing">Read</a>', "Unknown API anchor"),
    ("market.html", '<img src="missing.svg">', "Missing local target"),
    ("market.html", '<h6 id="returns">A</h6><h6 id="returns">B</h6>', "Duplicate HTML anchor"),
    ("market.html", '<a href="../%2E%2E/secret.txt">Outside</a>', "Missing local target"),
    ("architecture.md", "[Design](adr/missing.md)", "Missing local target"),
    ("migration.md", "[API](market.html#OldName)", "Unknown API anchor"),
    ("migration.md", "[API][ref]\n\n[ref]: market.html#OldName", "Unknown API anchor"),
])
def test_BrokenPreviewLinks(tmp_path: Path, file: str, content: str, problem: str) -> None:
    """A missing file or stale HTML fragment must prevent replacement of the good preview."""

    (tmp_path / "secret.txt").touch()
    directory = tmp_path / "preview" / "ru"
    directory.mkdir(parents=True)
    (directory / "market.html").touch()
    (directory / file).write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=problem):
        builder._CheckLinks(directory.parent)


def test_MissingPrivateDocstring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An omitted helper still requires a source docstring even without a public anchor."""

    package = tmp_path / "example"
    package.mkdir()
    (package / "data.py").write_text("def _Read():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "PACKAGE", package)

    with pytest.raises(ValueError, match="Missing source docstrings: .*#_Read"):
        builder._CheckCoverage(tmp_path)


@pytest.mark.parametrize("name", ["exit-codes.md", "sandbox-lifecycle.md"])
def test_PairedGuidePreview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Follow both language switches in the staged preview and detect missing source pages."""

    docs = tmp_path / "source"
    destination = tmp_path / "preview"
    monkeypatch.setattr(builder, "DOCS", docs)

    for folder, switch in (("", f"ru/{name}"), ("ru", f"../{name}")):
        (docs / folder).mkdir(parents=True, exist_ok=True)
        (destination / folder).mkdir(parents=True, exist_ok=True)
        (docs / folder / name).write_text(f"[Language]({switch})", encoding="utf-8")
        (destination / folder / "migration.md").write_text(f"[Topic]({name})", encoding="utf-8")

    builder._CopyTopics(destination)
    builder._CheckLinks(destination)

    for folder in ("", "ru"):
        assert (destination / folder / name).read_bytes() == (docs / folder / name).read_bytes()

    page = docs / "ru" / name
    page.write_text(f"```text\n[Example](../{name})\n```\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Missing language switch"):
        builder._CopyTopics(destination)

    page.unlink()

    with pytest.raises(ValueError, match="Both migration guides"):
        builder._CopyTopics(destination)


def test_UnpairedMigrationLinkFails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an English-only navigation change even if both source pages exist."""

    monkeypatch.setattr(builder, "DOCS", tmp_path)
    (tmp_path / "ru").mkdir()

    for folder in ("", "ru"):
        (tmp_path / folder / "exit-codes.md").touch()

    (tmp_path / "migration.md").write_text("[Codes](exit-codes.md)", encoding="utf-8")
    (tmp_path / "ru" / "migration.md").write_text("# Migration", encoding="utf-8")

    with pytest.raises(ValueError, match="Both migration guides"):
        builder._CopyTopics(tmp_path)


def test_InternalIndex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check both helper editions, nested scopes and escaped source prose."""

    package = tmp_path / "example"
    package.mkdir()
    (tmp_path / "ru").mkdir()
    (package / "data.py").write_text(
        'def _Read():\n    """Read <input>."""\n    def Parse():\n        """Parse."""\n'
        'def __getattr__(name):\n    """Resolve."""\n', encoding="utf-8",
    )
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    monkeypatch.setattr(builder, "PACKAGE", package)
    builder._CheckCoverage(tmp_path)

    for directory in (tmp_path, tmp_path / "ru"):
        page = (directory / "internals.html").read_text(encoding="utf-8")
        assert "Read &lt;input&gt;." in page

        for name in ("_Read", "_Read.Parse", "__getattr__"):
            assert f'id="example/data.py:{name}"' in page
