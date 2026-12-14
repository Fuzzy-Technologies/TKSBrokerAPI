"""Verify instrument search semantics and command validation against synthetic catalogues."""

import re
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.mark.parametrize("pattern, expected", [
    ("a.b", {"A.B", "AXB"}),
    (re.escape("a.b"), {"A.B"}),
    ("", {"A.B", "AXB", "OTHER"}),
])
def test_RegularExpressionAndLiteralSearch(pattern: str, expected: set[str]) -> None:
    """Keep case-insensitive regex matching, escaped punctuation and empty queries."""

    instruments = {
        ticker: {"ticker": ticker, "figi": f"FIGI{index}", "name": "Synthetic", "type": "Shares"}
        for index, ticker in enumerate(("A.B", "AXB", "OTHER"))
    }
    listing = Mock(return_value={"Shares": instruments})
    client = SimpleNamespace(iList={}, Listing=listing, searchResultsFile=None)

    result = broker.TinkoffBrokerServer.SearchInstruments(client, pattern, show=False)

    assert set(result["Shares"]) == expected, "Instrument matching changed for a valid pattern"
    listing.assert_called_once_with()


@pytest.mark.parametrize("pattern", ["[fixture-sensitive", b"ABC", None, re.compile("ABC")])
def test_InvalidPatternNeverLoadsTheCatalogue(pattern: Any) -> None:
    """Report a domain error without resolving instruments or exposing the malformed pattern."""

    listing = Mock(return_value={"Shares": {}})
    client = SimpleNamespace(iList={}, Listing=listing, searchResultsFile=None)

    with pytest.raises(ValueError, match="^Invalid instrument search regular expression$") as result:
        broker.TinkoffBrokerServer.SearchInstruments(client, pattern, show=False)

    assert result.type is broker.InvalidSearchPattern, "Malformed regex must have a stable public error type"
    assert result.value.__context__ is None, "The domain error retained the underlying regex exception"
    listing.assert_not_called()


@pytest.mark.parametrize("pattern, expected", [("A.B", "A.B"), (["A.B"], "A.B"), ("", ""), ([""], "")])
def test_KeywordSearchUsesTheEntirePattern(monkeypatch: pytest.MonkeyPatch, pattern: Any, expected: str) -> None:
    """Dispatch the same regex for Python strings and argparse-shaped lists."""

    trader = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=trader))

    assert broker.Main(search=pattern) == 0, "A valid search command should succeed"
    trader.SearchInstruments.assert_called_once_with(pattern=expected, show=True)


def test_InvalidKeywordSearchRetainsLegacyStatus(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Return a command failure to Python callers without opening the catalogue."""

    constructor = Mock(side_effect=AssertionError("Invalid search unexpectedly initialized the broker"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    pattern = "[fixture-sensitive"

    assert broker.Main(search=pattern) == 255, "An invalid keyword search lost its legacy status"
    constructor.assert_not_called()
    assert "Invalid instrument search regular expression" in caplog.text, "No actionable search diagnostic was emitted"
    assert pattern not in caplog.text, "The diagnostic exposed the original malformed pattern"


@pytest.mark.parametrize("flag", ["--search", "-s"])
@pytest.mark.parametrize("entry_point", [broker.ParseArgs, broker.Main], ids=["parser", "cli"])
def test_InvalidCLISearchIsAUsageError(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flag: str, entry_point: Any,
) -> None:
    """Reject malformed regex on stderr before the CLI starts a command."""

    constructor = Mock(side_effect=AssertionError("Invalid search unexpectedly initialized the broker"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    pattern = "[fixture-sensitive"
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", flag, pattern])

    with pytest.raises(SystemExit) as result:
        entry_point()

    diagnostic = capsys.readouterr().err
    assert result.value.code == 2, "Malformed regex is a CLI usage error"
    constructor.assert_not_called()
    assert "Invalid instrument search regular expression" in diagnostic, "No actionable search diagnostic was emitted"
    assert pattern not in diagnostic, "The diagnostic exposed the original malformed pattern"


@pytest.mark.parametrize("flag", ["--search", "-s"])
@pytest.mark.parametrize("pattern", ["A.B", r"A\.B", ""])
def test_ValidCLISearchPreservesThePattern(monkeypatch: pytest.MonkeyPatch, flag: str, pattern: str) -> None:
    """Keep empty, escaped and ordinary expressions intact through either flag."""

    trader = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=trader))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", flag, pattern])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "A supported search pattern failed"
    trader.SearchInstruments.assert_called_once_with(pattern=pattern, show=True)


@pytest.mark.parametrize("cli", [False, True], ids=["keyword", "cli"])
@pytest.mark.parametrize(("text", "expected"), [
    ("a.b", {"A.B"}), ("[", {"LEFT["}), ("", {"A.B", "AXB", "LEFT["}),
])
def test_LiteralSearchUsesTheSameCatalogue(
    monkeypatch: pytest.MonkeyPatch, cli: bool, text: str, expected: set[str],
) -> None:
    """Use a literal query through the same case-insensitive search and preserve empty queries."""

    search_instruments = broker.TinkoffBrokerServer.SearchInstruments
    instruments = {
        ticker: {"ticker": ticker, "figi": f"FIGI{index}", "name": "Synthetic", "type": "Shares"}
        for index, ticker in enumerate(("A.B", "AXB", "LEFT["))
    }
    listing = Mock(return_value={"Shares": instruments})
    trader = Mock(iList={}, Listing=listing, searchResultsFile=None)
    matched: set[str] = set()

    def Search(*, pattern: str, show: bool) -> None:
        """Exercise the library matcher over the synthetic catalogue without writing a report."""

        matched.update(search_instruments(trader, pattern, show=False)["Shares"])

    trader.SearchInstruments.side_effect = Search
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=trader))

    if cli:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--search-literal", text])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        status = result.value.code

    else:
        status = broker.Main(search_literal=text)

    assert status == 0, "A supported literal query failed"
    assert matched == expected, "Literal punctuation changed the catalogue match"
    trader.SearchInstruments.assert_called_once_with(pattern=re.escape(text), show=True)
    listing.assert_called_once_with()


@pytest.mark.parametrize("args", [
    ["--search", "", "--search-literal", "."],
    ["--search-literal", "", "-s", "."],
])
def test_CLIRejectsConflictingSearchInputs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str],
) -> None:
    """Require one search mode even when one query is empty."""

    constructor = Mock(side_effect=AssertionError("Conflicting search inputs initialized the broker"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 2, "Conflicting modes must produce a usage error"
    assert "Choose either --search or --search-literal" in capsys.readouterr().err
    constructor.assert_not_called()


def test_KeywordSearchRejectsConflictingInputs(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Preserve the Python failure status for conflicting search inputs."""

    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert broker.Main(search="A.B", search_literal="") == 255, "Python accepted mutually exclusive options"
    assert "Choose either --search or --search-literal" in caplog.text
    constructor.assert_not_called()


@pytest.mark.parametrize("options", [{"search_literal": 3}, {"search": [None]}])
def test_KeywordSearchRequiresTextBeforeInitializingClient(monkeypatch: pytest.MonkeyPatch, options: dict[str, Any]) -> None:
    """Keep unsupported keyword query types out of the catalogue path."""

    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert broker.Main(**options) == 255, "A non-text search input was accepted"
    constructor.assert_not_called()


@pytest.mark.parametrize("args", [
    ["--help", "-s", "["], ["-s", "[", "--help"], ["-s", "[", "--search-literal", "[", "--help"],
])
def test_HelpTakesPrecedenceOverSearchValidation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str],
) -> None:
    """Show help for both orders of the arguments without opening a client."""

    constructor = Mock(side_effect=AssertionError("Help unexpectedly initialized the broker"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    displayed = capsys.readouterr()
    assert result.value.code == 0 and not displayed.err, "Search validation suppressed help"
    assert "--search" in displayed.out and "-s" in displayed.out, "Help lost a search entry point"
    assert "--search-literal" in displayed.out, "Help does not show the literal search option"
    constructor.assert_not_called()


@pytest.mark.parametrize("cli", [False, True], ids=["keyword", "cli"])
def test_SearchValidationPreservesCommandPrecedence(monkeypatch: pytest.MonkeyPatch, cli: bool) -> None:
    """An ignored search argument cannot fail a higher-priority list command."""

    trader = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=trader))

    if cli:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "-l", "--search", "["])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        status = result.value.code

    else:
        status = broker.Main(list=True, search="[")

    assert status == 0, "Search preflight broke the list command"
    trader.ShowInstrumentsInfo.assert_called_once_with(show=True)
    trader.SearchInstruments.assert_not_called()
