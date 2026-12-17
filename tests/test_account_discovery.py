"""Verify account selection against synthetic directories without broker access."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from itertools import permutations
from unittest.mock import Mock, patch

import pytest
from contracts.access import CheckManualRead, Identity, ManualRun, Result

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    AccountSelectionError,
    DirectoryEntry,
    ResolveAccount,
    SelectionStatus,
)
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    PortfolioSnapshot,
    SessionConfig,
)

_ENV = Environment.SANDBOX
_TIME = datetime(2026, 12, 15, 10, tzinfo=UTC)
_MAIN = DirectoryEntry(AccountRef("memory", _ENV, "00A101"), True, AccountAccess.READ_ONLY, "Private name")
_OTHER = DirectoryEntry(AccountRef("memory", _ENV, "00202"), True, AccountAccess.FULL, _MAIN.name)
_CLOSED = DirectoryEntry(AccountRef("memory", _ENV, "00303"), False, AccountAccess.FULL)
_DENIED = DirectoryEntry(AccountRef("memory", _ENV, "00404"), True, AccountAccess.NONE)
_DIRECTORY = AccountDirectory("memory", _ENV, (_MAIN,), _TIME, True, "private-source")


@pytest.mark.parametrize("access", [AccountAccess.READ_ONLY, AccountAccess.FULL])
def test_OneVisibleAccountBindsWithoutPrompting(access: AccountAccess) -> None:
    """The owner may have additional accounts outside this token's view."""

    visible = replace(_MAIN, access=access)
    directory = replace(_DIRECTORY, entries=(_DENIED, visible, _CLOSED))
    read = Mock(return_value=PortfolioSnapshot(visible.account, _TIME, ()))

    with patch("builtins.input", side_effect=AssertionError("Selection tried to prompt")):
        result = ResolveAccount(directory, provider="memory", environment=_ENV)

    assert result.status is SelectionStatus.SELECTED_AUTOMATIC, "Unavailable entries changed the accessible count"
    assert result.account is visible.account, "Selection changed the native identity"
    assert result.directory is directory, "Selection discarded the token's evidence"
    assert result.directory.entries[1].access is access, "Selection changed effective permissions"
    assert result.notice == "Auto-selected account ***101. Only one open account is accessible with this token.", (
        "Automatic selection must disclose token scope and mask the chosen account"
    )

    with ConnectorSession(SessionConfig(result.account, "memory://test"), (READ_PORTFOLIO.Bind(read),)) as session:
        assert session.Invoke(READ_PORTFOLIO, None).account == visible.account, "Session bound a different account"

    read.assert_called_once_with(None)

    with pytest.raises(FrozenInstanceError):
        visible.access = AccountAccess.FULL

    with pytest.raises(FrozenInstanceError):
        directory.entries = ()

    with pytest.raises(FrozenInstanceError):
        result.account = _OTHER.account


def test_MixedRightsAndMatchingNamesCannotBreakTies() -> None:
    """Changing provider order never selects the account with greater privileges."""

    for entries in permutations((_MAIN, _OTHER, _CLOSED, _DENIED)):
        directory = replace(_DIRECTORY, entries=entries)
        result = ResolveAccount(directory, provider="memory", environment=_ENV)

        assert result.status is SelectionStatus.SELECTION_REQUIRED, "A multi-account token selected an account"
        assert result.account is None and result.directory is directory, "Selection lost its verified choices"
        assert "--accounts" in result.notice and "--account-id" in result.notice, "The notice omitted selection help"

        for chosen in (_MAIN, _OTHER):
            explicit = ResolveAccount(
                directory, provider="memory", environment=_ENV, account_id=chosen.account.account_id,
            )
            assert explicit.status is SelectionStatus.SELECTED_EXPLICIT, "An exact configured ID was rejected"
            assert explicit.account is chosen.account and explicit.directory is directory, "The wrong entry was bound"
            assert not explicit.notice, "An explicit choice produced an automatic selection notice"


@pytest.mark.parametrize("entries", [(), (_CLOSED,), (_DENIED,), (_CLOSED, _DENIED)])
def test_NoAccessibleAccount(entries: tuple[DirectoryEntry, ...]) -> None:
    """A complete empty result differs from a failed discovery."""

    directory = replace(_DIRECTORY, entries=entries)
    result = ResolveAccount(directory, provider="memory", environment=_ENV)

    assert result.status is SelectionStatus.UNAVAILABLE, "An empty verified set was treated as a failed discovery"
    assert result.account is None and result.directory is directory, "The empty selection changed its evidence"


@pytest.mark.parametrize("account_id", [
    "missing", _CLOSED.account.account_id, _DENIED.account.account_id, _MAIN.name, "00a101", " 00A101",
    "", " ", "00A101\n", 101, False, [], Decimal(101),
])
def test_InvalidExplicitAccountNeverFallsBack(account_id: str) -> None:
    """A configured ID must never fall back to another sole accessible account."""

    directory = replace(_DIRECTORY, entries=(_MAIN, _DENIED, _CLOSED))
    result = ResolveAccount(directory, provider="memory", environment=_ENV, account_id=account_id)

    assert result.status is SelectionStatus.UNAVAILABLE and result.account is None, "A different account was selected"
    assert result.directory is directory, "The verified directory should remain available for correction"


@pytest.mark.parametrize("bad", [
    _MAIN, replace(_MAIN, is_open=False), replace(_MAIN, access=AccountAccess.NONE),
    replace(_MAIN, name="different"), replace(_OTHER, access="full"), replace(_OTHER, access=None),
    replace(_OTHER, is_open=1), replace(_OTHER, is_open=None), replace(_OTHER, name=123),
    replace(_OTHER, name="hidden\x00value"), replace(_OTHER, account="unscoped"),
    replace(_OTHER, account=replace(_OTHER.account, provider="foreign")),
    replace(_OTHER, account=replace(_OTHER.account, environment=Environment.LIVE)),
    replace(_OTHER, account=replace(_OTHER.account, account_id=" padded")),
    replace(_OTHER, account=replace(_OTHER.account, account_id="invalid\ntext")), None,
])
@pytest.mark.parametrize("account_id", [None, _MAIN.account.account_id])
def test_ValidateEveryRowBeforeSelection(bad: DirectoryEntry, account_id: str | None) -> None:
    """An early match cannot hide duplicate, contradictory, foreign or unknown rows."""

    for entries in ((_MAIN, bad), (bad, _MAIN)):
        directory = replace(_DIRECTORY, entries=entries)
        result = ResolveAccount(directory, provider="memory", environment=_ENV, account_id=account_id)

        assert result.status is SelectionStatus.UNVERIFIED, "Untrusted evidence influenced account selection"
        assert result.account is None and result.directory is None, "An invalid directory escaped as verified evidence"


@pytest.mark.parametrize("directory", [
    None, object(), replace(_DIRECTORY, entries=[_MAIN]), replace(_DIRECTORY, complete=False),
    replace(_DIRECTORY, complete=1), replace(_DIRECTORY, observed_at=None),
    replace(_DIRECTORY, observed_at=_TIME.replace(tzinfo=None)),
    replace(_DIRECTORY, observed_at=_TIME.astimezone(timezone(timedelta(hours=3)))),
    replace(_DIRECTORY, source=""), replace(_DIRECTORY, source=" padded"), replace(_DIRECTORY, source=None),
    replace(_DIRECTORY, provider="foreign"), replace(_DIRECTORY, environment=Environment.LIVE),
    replace(_DIRECTORY, environment="sandbox"),
])
def test_IncompleteOrForeignEvidence(directory: AccountDirectory | None) -> None:
    """A failed request, partial page or unknown origin cannot prove uniqueness."""

    result = ResolveAccount(directory, provider="memory", environment=_ENV, account_id=_MAIN.account.account_id)

    assert result.status is SelectionStatus.UNVERIFIED, "Unverified evidence selected an explicit account"
    assert result.account is None and result.directory is None, "A partial result remained available to consumers"


@pytest.mark.parametrize(("provider", "environment"), [
    ("foreign", _ENV), ("", _ENV), (None, _ENV), ("memory", "sandbox"), ("memory", Environment.LIVE),
])
def test_RequireExplicitScope(provider: str, environment: Environment) -> None:
    """A provider and typed environment are mandatory even with one visible ID."""

    result = ResolveAccount(_DIRECTORY, provider=provider, environment=environment)

    assert result.status is SelectionStatus.UNVERIFIED, "Invalid request scope reused an existing directory"


@pytest.mark.parametrize("identifier", ["123", "0012345", "00A-203", "***101", "broker-\u00e9xy"])
def test_PrivateDiagnostics(identifier: str) -> None:
    """Private identifiers, metadata and source labels stay out of public diagnostics."""

    row = replace(_MAIN, account=replace(_MAIN.account, account_id=identifier))
    directory = replace(_DIRECTORY, entries=(row,))
    automatic = ResolveAccount(directory, provider="memory", environment=_ENV)
    unavailable = ResolveAccount(directory, provider="memory", environment=_ENV, account_id="unavailable")
    choices = ResolveAccount(replace(directory, entries=(row, _OTHER)), provider="memory", environment=_ENV)
    unknown = ResolveAccount(None, provider="memory", environment=_ENV)

    assert "***" in automatic.notice, "The automatic notice did not mask the selected ID"

    for result in (unavailable, choices, unknown):
        error = AccountSelectionError(result)

        assert str(error) == result.notice and error.selection is result and result.notice, "Failure lost its outcome"
        diagnostics = repr((row, directory, automatic, result, error)) + str(error) + automatic.notice

        for private in (identifier, "Private name", "private-source"):
            assert private not in diagnostics, "Diagnostics exposed private account metadata"


def test_SelectionCannotAuthorizeAnOwnerRead() -> None:
    """Full access cannot satisfy the separate manual read-only policy."""

    account = AccountRef("t-invest", Environment.LIVE, "fixture-101")
    visible = DirectoryEntry(account, True, AccountAccess.FULL)
    directory = AccountDirectory("t-invest", Environment.LIVE, (visible,), _TIME, True, "fixture")
    selected = ResolveAccount(directory, provider="t-invest", environment=Environment.LIVE)

    assert selected.account is account, "A full-access entry was excluded from discovery"
    approved = Identity("t-invest", "live", selected.account.account_id)
    run = ManualRun(
        "workflow_dispatch", "refs/heads/develop", "a" * 40, "a" * 40, True,
        "live-read-only", "environment", "read-only",
    )
    probe = Mock(spec_set=["identity", "revision", "GetAccounts", "GetPortfolio"])
    probe.identity = approved
    probe.revision = 1
    probe.GetAccounts.return_value = {"accounts": [
        {"id": account.account_id, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"},
    ]}

    assert CheckManualRead(run, approved, probe) is Result.ACCESS, "Selection granted an owner read"
    probe.GetPortfolio.assert_not_called()
