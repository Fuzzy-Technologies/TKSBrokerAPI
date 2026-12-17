"""Verify reusable portfolio scorecards with a third synthetic adapter."""

import json
from typing import Any

import pytest

from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    Operation,
    SessionConfig,
)

from .scorecard import ROWS, Claim, Gap, PortfolioScorecard


def _Session(*operations: Operation[Any, Any]) -> ConnectorSession:
    """Fail if a local capability report dispatches anything."""

    account = AccountRef("demo", Environment.LIVE, "excluded-account")
    config = SessionConfig(account, "memory://excluded-endpoint")

    def Unexpected(request: object) -> Any:
        """Protect the offline qualification boundary."""

        pytest.fail("The scorecard invoked an adapter operation")

    return ConnectorSession(config, (key.Bind(Unexpected) for key in operations))


def _Claims(**overrides: Claim) -> dict[str, Claim]:
    """Describe the deliberately limited demo connector."""

    return {name: overrides.get(name, Gap.UNSUPPORTED) for name in ROWS}


def test_OptionalDeclarations() -> None:
    """Publish stable, sanitized rows from a connector with extra operations."""

    schedule = Operation[None, None]("session_dates", Capability.INSTRUMENTS)
    extension = Operation[None, None]("demo.last_auction", Capability.MARKET_DATA)
    claims = _Claims(
        portfolio=READ_PORTFOLIO, accounts=LIST_ACCOUNTS, instruments=schedule, schedules=schedule,
        market_data=extension, extensions=extension, streaming=Gap.NOT_IMPLEMENTED,
    )

    with _Session(schedule, extension, LIST_ACCOUNTS, READ_PORTFOLIO) as session:
        card = PortfolioScorecard(session, claims)

    assert card == PortfolioScorecard(session, dict(reversed(claims.items()))), "Closing changed local discovery"
    assert card["missing_required"] == [], "Optional gaps should not prevent a portfolio read"
    assert card["states"] == {
        "instruments": "supported", "schedules": "supported", "market_data": "supported",
        "extensions": "supported", "accounts": "supported", "portfolio": "supported",
        "costs": "unsupported", "orders": "unsupported", "execution": "unsupported", "sandbox": "unsupported",
        "streaming": "not_implemented",
    }, "Supported, unfinished and deliberately absent operations must remain distinct"
    assert "excluded-" not in json.dumps(card), "The scorecard exposed account or connection details"


def test_IncompleteProfile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disclose required gaps and reject incomplete or incompatible declarations."""

    with _Session() as session:
        card = PortfolioScorecard(session, _Claims(portfolio=Gap.NOT_IMPLEMENTED))
        assert card["missing_required"] == ["portfolio"], "An absent reader cannot qualify for portfolio-v1"

        with pytest.raises(ValueError, match="every scorecard row"):
            PortfolioScorecard(session, {})

        with pytest.raises(ValueError, match="Live sessions"):
            PortfolioScorecard(session, _Claims(sandbox=Gap.NOT_IMPLEMENTED))

        monkeypatch.setattr(session, "contract_version", 2)

        with pytest.raises(ValueError, match="contract version"):
            PortfolioScorecard(session, _Claims())


def test_ExactOperationIdentity() -> None:
    """A same-name binding or an advertised group cannot substitute for the published key."""

    imitation = Operation[None, None](READ_PORTFOLIO.name, Capability.PORTFOLIO)

    with _Session(imitation) as session:
        with pytest.raises(ValueError, match="shared operation discovery"):
            PortfolioScorecard(session, _Claims(portfolio=READ_PORTFOLIO))

        with pytest.raises(ValueError, match="shared operation key"):
            PortfolioScorecard(session, _Claims(portfolio=imitation))


def test_MisleadingClaims() -> None:
    """Reject declarations that contradict a session or overstate the evidence."""

    reader = _Claims(portfolio=READ_PORTFOLIO)
    key = Operation[None, None]("quotes", Capability.MARKET_DATA)

    with _Session(READ_PORTFOLIO, key) as session, pytest.raises(ValueError, match="advertised but"):
        PortfolioScorecard(session, reader)

    with _Session(READ_PORTFOLIO) as session:
        with pytest.raises(ValueError, match="bound operation"):
            PortfolioScorecard(session, {**reader, "market_data": key})

        with pytest.raises(ValueError, match="operation group"):
            PortfolioScorecard(session, {**reader, "orders": READ_PORTFOLIO})

        with pytest.raises(ValueError, match="calendar"):
            PortfolioScorecard(session, {**reader, "schedules": READ_PORTFOLIO})

        with pytest.raises(ValueError, match="extension"):
            PortfolioScorecard(session, {**reader, "extensions": READ_PORTFOLIO})
