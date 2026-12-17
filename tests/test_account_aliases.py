"""Exercise local account selection with cross-provider and cross-environment collisions."""

import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from itertools import permutations
from unittest.mock import Mock

import pytest
from contracts.access import CheckManualRead, Identity, ManualRun, Result

from tksbrokerapi.account_aliases import AccountAlias, AccountAliases
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    PortfolioSnapshot,
    SessionConfig,
)

_LIVE = AccountRef("t-invest", Environment.LIVE, "001")
_SANDBOX = replace(_LIVE, environment=Environment.SANDBOX)
_OTHER = replace(_LIVE, provider="memory")
_RESERVE = replace(_LIVE, account_id="002")
_ALLOWED = frozenset({_LIVE, _SANDBOX, _OTHER, _RESERVE})
_MAIN = AccountAlias("Main", _LIVE)
_ROWS = (_MAIN, AccountAlias("Main", _SANDBOX), AccountAlias("Main", _OTHER), AccountAlias("Reserve", _RESERVE))
_DIRECTORY = AccountAliases(_ROWS)


@pytest.mark.parametrize("row", _ROWS)
def test_ExactScopeSelectsNativeAccount(row: AccountAlias) -> None:
    """Only the fully scoped native identity may reach a connector call."""

    account = _DIRECTORY.Resolve(
        row.name, provider=row.account.provider, environment=row.account.environment, allowed_accounts=_ALLOWED,
    )
    expected = PortfolioSnapshot(row.account, datetime(2026, 12, 15, tzinfo=UTC), ())
    read = Mock(return_value=expected)

    config = SessionConfig(account, "memory://test")

    with BrokerClient(lambda: ConnectorSession(config, (READ_PORTFOLIO.Bind(read),))) as client:
        assert client.Invoke(READ_PORTFOLIO, None) == expected, "The session received a different account"

    read.assert_called_once_with(None)
    assert account == row.account and account is not row.account, "The resolver retained a caller-owned identity shell"

    with pytest.raises(FrozenInstanceError):
        account.account_id = row.name


@pytest.mark.parametrize(("changes", "failure"), [
    ({"name": "main"}, LookupError),
    ({"name": _LIVE.account_id}, LookupError),
    ({"name": "unknown"}, LookupError),
    ({"name": " Main "}, ValueError),
    ({"provider": None}, ValueError),
    ({"provider": "missing"}, LookupError),
    ({"environment": None}, TypeError),
    ({"environment": "live"}, TypeError),
    ({"provider": "memory", "environment": Environment.SANDBOX}, LookupError),
    ({"allowed_accounts": frozenset()}, PermissionError),
    ({"allowed_accounts": frozenset({_SANDBOX})}, PermissionError),
    ({"allowed_accounts": frozenset({_OTHER})}, PermissionError),
    ({"allowed_accounts": frozenset({_RESERVE})}, PermissionError),
    ({"allowed_accounts": frozenset({_LIVE.account_id, _LIVE})}, TypeError),
    ({"allowed_accounts": {_LIVE}}, TypeError),
])
def test_InvalidSelectionStopsBeforeBinding(changes: dict, failure: type[Exception]) -> None:
    """Never bind a client on an incomplete scope, unknown name or stale grant."""

    factory = Mock()
    request = {"name": "Main", "provider": "t-invest", "environment": Environment.LIVE, "allowed_accounts": _ALLOWED}

    with pytest.raises(failure):
        factory(_DIRECTORY.Resolve(**{**request, **changes}))

    factory.assert_not_called()


def test_ResolvedNameDoesNotAuthorizeManualRead() -> None:
    """The stricter owner policy must still compare the selected ID with its independent grant."""

    selected = _DIRECTORY.Resolve("Main", provider="t-invest", environment=Environment.LIVE, allowed_accounts=_ALLOWED)
    run = ManualRun(
        "workflow_dispatch", "refs/heads/develop", "a" * 40, "a" * 40, True,
        "live-read-only", "environment", "read-only",
    )
    approved = Identity("t-invest", "live", _RESERVE.account_id)
    probe = Mock(spec_set=["identity", "revision", "GetAccounts", "GetPortfolio"])
    probe.identity = Identity(selected.provider, selected.environment.value, selected.account_id)
    probe.revision = 1

    assert CheckManualRead(run, approved, probe) is Result.SCOPE, "Alias resolution bypassed the owner grant"
    assert probe.method_calls == [], "A mismatched grant reached account discovery or a portfolio read"


def test_DirectoryOwnsAndRevalidatesFrozenIdentityShells() -> None:
    """Caller mutation cannot rewrite a stored binding or a later resolution."""

    account = AccountRef("t-invest", Environment.LIVE, "001")
    row = AccountAlias("Main", account)
    aliases = AccountAliases((row,))
    allowed = frozenset({AccountRef("t-invest", Environment.LIVE, "001")})

    object.__setattr__(account, "provider", "other")
    object.__setattr__(row, "name", "Changed")

    selected = aliases.Resolve(
        "Main", provider="t-invest", environment=Environment.LIVE, allowed_accounts=allowed,
    )
    assert selected == AccountRef("t-invest", Environment.LIVE, "001")
    assert selected is not aliases.bindings[0].account

    object.__setattr__(selected, "account_id", "mutated")
    assert aliases.Resolve(
        "Main", provider="t-invest", environment=Environment.LIVE, allowed_accounts=allowed,
    ).account_id == "001"


def test_RejectMutatedStoredOrAllowedAccountShells() -> None:
    """Post-construction mutation is revalidated at every public operation."""

    account = AccountRef("t-invest", Environment.LIVE, "001")
    aliases = AccountAliases((AccountAlias("Main", account),))
    stored = aliases.bindings[0].account

    object.__setattr__(stored, "environment", "live")

    with pytest.raises(TypeError):
        aliases.Resolve(
            "Main",
            provider="t-invest",
            environment=Environment.LIVE,
            allowed_accounts=frozenset({AccountRef("t-invest", Environment.LIVE, "001")}),
        )

    with pytest.raises(TypeError):
        aliases.ToJSON()

    allowed = AccountRef("t-invest", Environment.LIVE, "001")
    allowed_accounts = frozenset({allowed})
    object.__setattr__(allowed, "provider", " other ")

    with pytest.raises(ValueError):
        _DIRECTORY.Resolve(
            "Main", provider="t-invest", environment=Environment.LIVE, allowed_accounts=allowed_accounts,
        )


@pytest.mark.parametrize("account", [_LIVE, _RESERVE])
def test_DuplicateNameWithinScope(account: AccountRef) -> None:
    """Reject repeated keys even when they point to the same account."""

    with pytest.raises(ValueError, match="Duplicate alias"):
        AccountAliases((_MAIN, AccountAlias("Main", account)))


@pytest.mark.parametrize("name", ["", " ", " padded", "trailing ", "hidden\x00", "e\u0301", None, 1])
def test_InvalidAlias(name: str) -> None:
    """Reject malformed display names without silently changing them."""

    with pytest.raises(ValueError):
        AccountAlias(name, _LIVE)


def test_RejectMutableOrUnscopedBindings() -> None:
    """Preserve immutable references and never convert raw strings to account identities."""

    with pytest.raises(TypeError):
        AccountAliases([_MAIN])

    with pytest.raises(TypeError):
        AccountAliases((_LIVE,))

    with pytest.raises(TypeError):
        AccountAlias("Main", _LIVE.account_id)

    with pytest.raises(ValueError):
        AccountAlias("Main", replace(_LIVE, account_id=" 001"))


def test_DirectorySerializationIsDeterministic() -> None:
    """A fixed document survives all registration orders and carries no authorization."""

    encoded = _DIRECTORY.ToJSON()

    for rows in permutations(_ROWS):
        assert AccountAliases(rows).ToJSON() == encoded, "Input order changed the serialized directory"

    decoded = AccountAliases.FromJSON(encoded)
    assert decoded == _DIRECTORY, "Reload changed a scoped identity"
    assert _LIVE.account_id not in repr(decoded) + repr(_MAIN), "The directory repr exposed account data"
    assert "Main" not in repr(decoded) + repr(_MAIN), "The directory repr exposed a display name"

    with pytest.raises(PermissionError):
        decoded.Resolve("Main", provider="t-invest", environment=Environment.LIVE, allowed_accounts=frozenset())


def test_VersionOnePreservesNamesAndOpaqueIds() -> None:
    """Native IDs stay exact, including leading zeroes, punctuation and case."""

    account = AccountRef("memory", Environment.SANDBOX, "00A:1")
    aliases = AccountAliases((AccountAlias("Caf\u00e9", account),))
    expected = {"version": 1, "aliases": [
        {"name": "Caf\u00e9", "provider": "memory", "environment": "sandbox", "account_id": "00A:1"},
    ]}
    assert json.loads(aliases.ToJSON()) == expected, "The versioned schema changed"
    assert AccountAliases.FromJSON(json.dumps(expected)) == aliases, "Unicode selection did not round-trip"


@pytest.mark.parametrize("document", [
    "invalid-private",
    "null",
    '{"version": 1, "aliases": [], "token": "private"}',
    '{"version": 1, "version": 1, "aliases": []}',
    '{"version": true, "aliases": []}',
    '{"version": 1.0, "aliases": []}',
    '{"version": 2, "aliases": []}',
    '{"version": 1, "aliases": {}}',
    '{"version": 1, "aliases": [null]}',
    '{"version": 1, "aliases": [{}]}',
    _DIRECTORY.ToJSON().replace('"001"', "1"),
    _DIRECTORY.ToJSON().replace('"001"', '"private","account_id":"001"'),
    _DIRECTORY.ToJSON().replace('"001"', '"001","token":"private"'),
    _DIRECTORY.ToJSON().replace('"live"', '"private"'),
    _DIRECTORY.ToJSON().replace('"Reserve"', '"Main"'),
])
def test_RejectEntireInvalidDocument(document: str) -> None:
    """Reject partial, ambiguous and credential-bearing JSON with fixed diagnostics."""

    with pytest.raises(ValueError, match="^Invalid account alias document$") as failure:
        AccountAliases.FromJSON(document)

    assert failure.value.__context__ is None, "A parsing error retained private account data"


def test_RequireTextDocument() -> None:
    """Keep implicit byte decoding out of the directory contract."""

    with pytest.raises(TypeError):
        AccountAliases.FromJSON(b"{}")
