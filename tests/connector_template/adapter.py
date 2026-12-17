"""Map a synthetic provider's ledger to connector contract v1 using only public interfaces."""

import re
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)

PROVIDER = "sample-ledger"
_ENDPOINT = "fixture://sample-ledger/sandbox"
_KINDS = {"equity": InstrumentKind.SHARE, "pool": InstrumentKind.FUND}
_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}Z")


class Transport(Protocol):
    """Keep the provider's wire protocol and connection lifetime outside the core."""

    def Read(self, account_id: str) -> object:
        """Return one decoded ledger document for the bound endpoint or raise."""

        ...

    def Close(self) -> None:
        """Release resources allocated by the transport factory."""

        ...


def _Text(value: object) -> str:
    """Reject missing or ambiguous native identifiers without revealing the payload."""

    if type(value) is not str or not value or value != value.strip() or not value.isprintable():
        raise ValueError("invalid ledger identifier")

    return value


def _Quantity(value: object) -> Decimal:
    """The sample provider transmits signed, exact base-ten strings."""

    if type(value) is not str or not _DECIMAL.fullmatch(value):
        raise ValueError("invalid ledger quantity")

    return Decimal(value)


def _ObservedAt(value: object) -> datetime:
    """Require the canonical UTC format and keep parser details out of the error chain."""

    if type(value) is str and _UTC.fullmatch(value):
        try:
            return datetime.fromisoformat(value)

        except ValueError:
            pass

    raise ValueError("invalid ledger UTC timestamp")


def _Account(account: object) -> AccountRef:
    """Own one exact provider, environment and account scope."""

    if type(account) is not AccountRef:
        raise ValueError("invalid ledger account scope")

    exact = account

    if type(exact.provider) is not str or type(exact.account_id) is not str:
        raise ValueError("invalid ledger account scope")

    if type(exact.environment) is not Environment:
        raise ValueError("invalid ledger account environment")

    return AccountRef(exact.provider, exact.environment, exact.account_id)


def _Config(config: object) -> SessionConfig:
    """Reconstruct one exact session without retaining caller-owned shells."""

    if type(config) is not SessionConfig:
        raise ValueError("unsupported ledger configuration")

    exact = config

    if type(exact.endpoint) is not str:
        raise ValueError("unsupported ledger configuration")

    return SessionConfig(_Account(exact.account), exact.endpoint)


def _Position(row: object) -> PortfolioPosition:
    """Keep native asset codes, unknown classes and unreported lots distinct."""

    if type(row) is not dict or row.keys() - {"code", "category", "units", "lots"}:
        raise ValueError("unexpected ledger row")

    native = NativeIdentifier("asset_code", _Text(row.get("code")))
    category = _Text(row.get("category"))
    units = _Quantity(row.get("units"))
    lots = _Quantity(row["lots"]) if "lots" in row else None

    if lots is not None and units.compare(Decimal(0)) != lots.compare(Decimal(0)):
        raise ValueError("units and lots must have the same direction")

    return PortfolioPosition(
        InstrumentRef(PROVIDER, native),
        _KINDS.get(category, InstrumentKind.UNKNOWN),
        units,
        lots=lots,
        source_kind=category,
    )


def _Snapshot(config: SessionConfig, payload: object) -> PortfolioSnapshot:
    """Accept only a complete, scoped snapshot with one row per native code."""

    account = _Account(config.account)

    if (
        type(payload) is not dict
        or payload.keys() != {"provider", "environment", "ledger", "complete", "as_of", "holdings"}
        or payload["complete"] is not True
        or type(payload["holdings"]) is not list
    ):
        raise ValueError("incomplete or unexpected ledger response")

    document = dict(payload)
    holdings = tuple(dict(row) if type(row) is dict else row for row in document["holdings"])
    provider = _Text(document["provider"])
    environment = _Text(document["environment"])
    ledger = _Text(document["ledger"])

    if (provider, environment, ledger) != (
        account.provider, account.environment.value, account.account_id,
    ):
        raise ValueError("ledger scope differs from the session")

    observed = _ObservedAt(document["as_of"])
    positions = tuple(_Position(row) for row in holdings)

    if len({position.instrument.primary for position in positions}) != len(positions):
        raise ValueError("duplicate ledger asset code")

    return PortfolioSnapshot(account, observed, positions)


def OpenPortfolio(config: SessionConfig, factory: Callable[[SessionConfig], Transport]) -> ConnectorSession:
    """Bind the sandbox reader. Validate scope before opening a transport."""

    scope = _Config(config)

    if (
        scope.account.provider != PROVIDER or scope.account.environment is not Environment.SANDBOX
        or scope.endpoint != _ENDPOINT or scope.account.account_id != scope.account.account_id.strip()
        or not scope.account.account_id.isprintable()
    ):
        raise ValueError("unsupported ledger configuration")

    transport = factory(_Config(scope))

    def ReadPortfolio(request: None) -> PortfolioSnapshot:
        """Read only the account captured at connection time."""

        if request is not None:
            raise TypeError("the portfolio request must be None")

        return _Snapshot(scope, transport.Read(scope.account.account_id))

    return ConnectorSession(_Config(scope), (READ_PORTFOLIO.Bind(ReadPortfolio),), close=transport.Close)
