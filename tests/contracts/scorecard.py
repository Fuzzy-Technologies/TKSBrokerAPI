"""Publish deterministic, credential-free capability evidence for the offline portfolio workflow."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    Capability,
    ConnectorSession,
    Environment,
    Operation,
)


class Gap(StrEnum):
    """Distinguish a deliberate exclusion from missing adapter work."""

    UNSUPPORTED = "unsupported"
    NOT_IMPLEMENTED = "not_implemented"


ROWS = (*(group.value for group in Capability), "schedules", "extensions")
SHARED_KEYS: dict[str, Operation[Any, Any]] = {"portfolio": READ_PORTFOLIO, "accounts": LIST_ACCOUNTS}
type Claim = Operation[Any, Any] | Gap


def PortfolioScorecard(session: ConnectorSession, claims: Mapping[str, Claim]) -> dict[str, object]:
    """Check declared operations against local discovery, without dispatch or credentials.

    This profile requires READ_PORTFOLIO. Optional groups report one exact witness
    operation each. Behavioural tests must pass separately for the reported keys.
    """

    if session.contract_version != 1:
        raise ValueError("Unsupported connector contract version")

    if set(claims) != set(ROWS):
        raise ValueError("Declare every scorecard row exactly once and omit unknown rows")

    account = session.Config.account
    groups = set(session.Capabilities())
    states = {}
    operations = {}

    for name in ROWS:
        claim = claims[name]
        expected = SHARED_KEYS.get(name)

        if expected is not None and session.Supports(expected) != (claim is expected):
            raise ValueError(f"{name} disagrees with shared operation discovery")

        if name == "sandbox" and account.environment is Environment.LIVE and claim is not Gap.UNSUPPORTED:
            raise ValueError("Live sessions must exclude sandbox management")

        if isinstance(claim, Gap):
            if name in groups:
                raise ValueError(f"{name} is advertised but declared unavailable")

            states[name] = claim.value
            continue

        if not isinstance(claim, Operation) or not session.Supports(claim):
            raise ValueError(f"{name} needs a bound operation or explicit gap")

        if expected is not None and claim is not expected:
            raise ValueError(f"{name} requires the shared operation key")

        if claim.capability not in groups or (name in Capability and claim.capability.value != name):
            raise ValueError(f"{name} does not match the advertised operation group")

        if name == "schedules" and claim.capability not in {Capability.INSTRUMENTS, Capability.MARKET_DATA}:
            raise ValueError("Schedules require a calendar operation in instruments or market data")

        if name == "extensions" and claim in SHARED_KEYS.values():
            raise ValueError("A shared operation cannot serve as a provider extension")

        states[name] = "supported"
        operations[name] = claim.name

    return {
        "profile": "portfolio-v1",
        "evidence": "offline_fixture",
        "contract_version": session.contract_version,
        "provider": account.provider,
        "environment": account.environment.value,
        "required": ["portfolio"],
        "missing_required": [] if claims["portfolio"] is READ_PORTFOLIO else ["portfolio"],
        "states": states,
        "operations": operations,
    }
