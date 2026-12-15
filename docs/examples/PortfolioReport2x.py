"""Build one provider-neutral 2.x portfolio report without trading or hidden I/O.

Run this file directly for an offline synthetic example. Applications replace
``OpenExampleSession`` with their own explicit connector factory.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

from tksbrokerapi.client import BrokerClient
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
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection, QueryRows, View

type SessionFactory = Callable[[], ConnectorSession]


def _Identity(identifier: NativeIdentifier) -> str:
    """Keep the provider namespace attached to every native value."""

    return f"{identifier.namespace}:{identifier.value}"


def _CanonicalRequest(value: object) -> tuple[str, str | None]:
    """Return a safe display value and a canonical namespaced identifier."""

    if type(value) is not str:
        return f"<{type(value).__name__}>", None

    namespace, separator, identifier = value.partition(":")

    if (
        separator != ":" or not namespace or not identifier
        or value != value.strip() or namespace != namespace.strip()
        or identifier != identifier.strip()
    ):
        return value, None

    return value, value


def QuerySelectedPortfolio(
    snapshot: PortfolioSnapshot,
    requested: tuple[object, ...],
) -> Projection:
    """Project every requested identity and retain invalid, missing or ambiguous rows.

    Selection uses exact ``namespace:value`` strings. One bad item never hides
    an unrelated holding, but an invalid or ambiguous item never falls back to
    a ticker, FIGI or another provider identifier.
    """

    if not isinstance(snapshot, PortfolioSnapshot):
        raise TypeError("expected one normalized portfolio snapshot")

    if type(requested) is not tuple:
        raise TypeError("requested instrument identities must be an immutable tuple")

    index: dict[str, list[PortfolioPosition]] = {}

    for position in snapshot.positions:
        keys = {_Identity(position.instrument.primary), *(_Identity(alias) for alias in position.instrument.aliases)}

        for identity in keys:
            index.setdefault(identity, []).append(position)

    rows: list[dict[str, object]] = []

    for value in requested:
        display, requested_key = _CanonicalRequest(value)
        matches = () if requested_key is None else tuple(index.get(requested_key, ()))

        if requested_key is None:
            row: dict[str, object] = {
                "requested": display, "status": "invalid", "reason": "use namespace:value",
            }

        elif not matches:
            row = {"requested": display, "status": "unavailable", "reason": "not observed"}

        elif len(matches) != 1:
            row = {"requested": display, "status": "ambiguous", "reason": "identity matches several positions"}

        else:
            position = matches[0]
            row = {
                "requested": display,
                "status": "observed",
                "reason": None,
                "primary": _Identity(position.instrument.primary),
                "kind": position.kind,
                "units": position.quantity,
                "lots": position.lots,
            }

        rows.append(row)

    return QueryRows(
        View.PORTFOLIO,
        rows,
        lambda row: row,
        context={
            "provider": snapshot.account.provider,
            "environment": snapshot.account.environment,
            "account": snapshot.account.account_id,
            "observed_at": snapshot.observed_at,
        },
    )


def ReadPortfolioReport(factory: SessionFactory, requested: tuple[object, ...]) -> Projection:
    """Acquire one scoped snapshot, close its session and return an immutable view."""

    with BrokerClient(factory) as client:
        snapshot = client.Invoke(READ_PORTFOLIO, None)

    return QuerySelectedPortfolio(snapshot, requested)


def RenderPortfolio(factory: SessionFactory, requested: tuple[object, ...], *, format: str = "console") -> str | bytes:
    """Render the same closed-session projection through a canonical adapter."""

    return cast(str | bytes, Renderers(SerializeProjection).Render(ReadPortfolioReport(factory, requested), format))


def OpenExampleSession() -> ConnectorSession:
    """Return a bounded in-memory connector for the executable documentation."""

    account = AccountRef("memory", Environment.SANDBOX, "example-account")
    instrument = InstrumentRef(
        "memory",
        NativeIdentifier("instrument_uid", "share-A"),
        (NativeIdentifier("ticker", "DEMO"),),
    )
    snapshot = PortfolioSnapshot(
        account,
        datetime(2026, 12, 15, 18, tzinfo=UTC),
        (PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal("12.5"), Decimal("1.25")),),
    )
    config = SessionConfig(account, "memory://portfolio")

    return ConnectorSession(config, (READ_PORTFOLIO.Bind(lambda _: snapshot),))


def Main() -> None:
    """Show an observed row and an ordinary unavailable item without network access."""

    output = RenderPortfolio(OpenExampleSession, ("ticker:DEMO", "ticker:MISSING"))
    assert isinstance(output, str)
    print(output, end="")


if __name__ == "__main__":
    Main()
