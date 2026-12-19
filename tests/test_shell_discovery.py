"""Offline shell completion and history against an in-memory registry snapshot."""

from dataclasses import dataclass
from decimal import Decimal

import pytest

from tksbrokerapi.shell_discovery import Discovery, Listing, Suggestion
from tksbrokerapi.shell_history import Draft, SessionHistory


@dataclass(frozen=True)
class Parameter:
    """Describe one positional argument for a local query."""

    name: str
    help: str


@dataclass(frozen=True)
class Command:
    """Match the registry's read-only description surface without handlers."""

    name: str
    aliases: tuple[str, ...] = ()
    parameters: tuple[Parameter, ...] = ()
    capability: str = "quotes"
    access: str = "read"
    help: str = "Local help"


TICKER = Parameter("ticker", "Choose a listed symbol.")
COMMANDS = (
    Command("info", ("-i",), (TICKER,)),
    Command("depth", parameters=(TICKER,)),
    Command("deals", ("--deals", "-d"), (Parameter("days", "Lookback in days."),)),
    Command("overview", ("-o",)),
    Command("accounts", capability="private"),
    Command("buy", access="trade"),
    Command("select", parameters=(Parameter("account", "Account ID"),)),
)
LISTINGS = (
    Listing("first", "MAIN", "GAZP"),
    Listing("first", "ALT", "GAZP"),
    Listing("first", "MAIN", "TMON@"),
    Listing("other", "MAIN", "GAZPROM"),
)


def _Local(board: str | None = "MAIN") -> Discovery:
    """Fix the provider, leaving board selection to the test."""

    return Discovery(COMMANDS, ("quotes",), LISTINGS, provider="first", board=board)


def test_Complete() -> None:
    """Rank canonical names and local symbols. Never silently pick a duplicate."""

    discovery = _Local()
    assert discovery.Complete("de")[0].label == "deals"
    assert discovery.Complete("ovreview")[0].replacement == "overview"
    assert discovery.Complete("-o")[0].replacement == "-o"
    assert discovery.Complete("info 'gaz")[0].replacement == "info 'GAZP'"
    assert discovery.Complete('  -i "gApZ"')[0].replacement == '  -i "GAZP"'
    assert discovery.Complete("depth tm")[0].replacement == "depth TMON@"
    assert _Local(None).Complete("depth gaz") == (
        Suggestion("GAZP", "ALT", None), Suggestion("GAZP", "MAIN", None),
    )
    assert _Local("ALT").Complete("depth gaz")[0].detail == "ALT"
    assert not _Local("ALT").Complete("info tm")


def test_Help() -> None:
    """Keep ordered parameters descriptive and do not synthesize flags."""

    discovery = _Local()
    assert discovery.Help("-d") == "Local help"
    assert discovery.Help("--deals ") == "days — Lookback in days."
    assert discovery.Complete("deals da") == (Suggestion("days", "Lookback in days.", None),)
    assert discovery.Help("ovreview") is None
    assert discovery.Help("accounts") is None
    for line in ("--deal", "buy", "accounts", "depth GAZP extra", "deals 2\n", "a" * 1025):
        assert not discovery.Complete(line)


def test_RejectCollisions() -> None:
    """An ambiguous alias must not shadow a command."""

    with pytest.raises(ValueError, match="ambiguous"):
        Discovery((*COMMANDS, Command("extra", ("-i",))), ("quotes",), (), provider="first")


def test_HistoryPolicy() -> None:
    """Reject controls, unavailable reads, trades, free text and sensitive inputs."""

    discovery = _Local()
    history = SessionHistory(discovery)
    for line in (
        "", " ", "overview\ninfo GAZP", "overview\r", "overview\x03", "overview --token sentinel",
        "select 1234567890", "info sentinel", "info 'GAZP", "buy", "buy GAZP 3",
        "accounts", "deals 0", "deals 3651", "deals 99.0", "deals 0001", "unregistered",
    ):
        history.Remember(line)
    assert history.Search(Draft("", 0)).Find("") is None
    assert _Local(None).Recallable("info GAZP") is None
    assert discovery.Recallable("deals 3650") == "deals 3650"
    assert discovery.Recallable('-i "GAZP"') == "info GAZP"


def test_ReverseSearch() -> None:
    """Verify repeated Ctrl+R, draft restoration and explicit acceptance."""

    history = SessionHistory(_Local(), limit=2)
    for line in ("overview", "-i GAZP", "depth GAZP", "depth GAZP"):
        history.Remember(line)
    draft = Draft("info SB", 5)
    search = history.Search(draft)
    assert search.Find("gazp") == "depth GAZP"
    assert search.Older() == "info GAZP"
    assert search.Accept() == Draft("info GAZP", 9)
    assert search.Find("overview") is None
    assert search.Accept() == draft
    assert search.Find("GA") == "depth GAZP"
    assert search.Cancel() == draft
    assert "sentinel" not in repr(Draft("sentinel", 8))


def test_InlinePreview() -> None:
    """Accept only a visible suffix at end of line and keep Tab independent."""

    history = SessionHistory(_Local())
    history.Remember("-d 30")
    draft = Draft("deals ", 6)
    assert history.Preview(draft, color=True) == "\033[90m30\033[39m"
    assert history.Right(draft, color=True) == Draft("deals 30", 8)
    assert history.Right(draft, color=False) == draft
    assert history.Preview(Draft("deals 4", 7), color=True) == ""
    assert history.Preview(Draft("deals ", 3), color=True) == ""
    assert history.Right(Draft("deals ", 3), color=True) == Draft("deals ", 4)
    disabled = SessionHistory(_Local(), limit=0)
    disabled.Remember("deals 30")
    assert disabled.Preview(draft, color=True) == ""
    with pytest.raises(ValueError):
        SessionHistory(_Local(), limit=-1)


def test_DraftContract() -> None:
    """Keep cursor state exact while accepting Unicode and empty boundaries."""

    assert Draft("", 0) == Draft("", 0)
    assert Draft("A界́", 0).cursor == 0
    assert Draft("A界́", 3).cursor == 3

    class Text(str):
        """A forged text subtype must not cross the editor boundary."""

    class Cursor(int):
        """A forged integer subtype must not cross the editor boundary."""

    for text in (b"abc", Text("abc")):
        with pytest.raises(TypeError, match="draft requires text"):
            Draft(text, 0)  # type: ignore[arg-type]
    for cursor in (True, 1.0, Decimal("1"), "1", Cursor(1)):
        with pytest.raises(TypeError, match="integer cursor"):
            Draft("abc", cursor)  # type: ignore[arg-type]
    for cursor in (-1, 4):
        with pytest.raises(ValueError, match="cursor outside draft"):
            Draft("abc", cursor)
