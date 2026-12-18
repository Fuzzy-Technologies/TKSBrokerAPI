"""Read a normalized portfolio from an injected T-Invest REST transport.

The transport factory configures and authenticates a connection for the supplied
session configuration. The adapter sends one explicit route for the selected
environment and owns the resulting transport's cleanup.
"""

import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from urllib.parse import unquote, urlsplit

from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.preview import ReadOrderPrice
from tksbrokerapi.cost_evidence import (
    PREVIEW_ORDER_COST,
    OrderPricePreview,
    PreviewRequest,
)
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.connectors.tinvest.reads import _Record

_PROVIDER = "t-invest"
_OFFICIAL_ENDPOINTS = {
    Environment.LIVE: urlsplit(TKS_PRODUCTION_REST_URL),
    Environment.SANDBOX: urlsplit(TKS_SANDBOX_REST_URL),
}
_PORTFOLIO_ROUTES = {
    Environment.LIVE: "OperationsService/GetPortfolio",
    Environment.SANDBOX: "SandboxService/GetSandboxPortfolio",
}
_INSTRUMENT_KINDS = {
    "currency": InstrumentKind.CURRENCY,
    "share": InstrumentKind.SHARE,
    "bond": InstrumentKind.BOND,
    "etf": InstrumentKind.FUND,
    "futures": InstrumentKind.FUTURE,
    "option": InstrumentKind.OPTION,
}
_NANOS_PER_UNIT = 1_000_000_000
_UNITS_TEXT = re.compile(r"-?[0-9]{1,19}")


class TInvestPortfolioTransport(Protocol):
    """A configured transport that propagates failures and returns JSON mappings."""

    def Post(self, url: str, body: Mapping[str, object]) -> Mapping[str, object]:
        """Send a REST POST without changing its account or environment."""

        ...

    def Close(self) -> None:
        """Release the session-owned transport resources."""

        ...


def _DecodeQuantity(payload: object) -> Decimal:
    """Decode a signed REST quotation into exact instrument units or lots."""

    if not isinstance(payload, Mapping):
        raise TypeError("T-Invest quantity must be a quotation object")

    units = payload.get("units")
    nano = payload.get("nano")

    if isinstance(units, str) and _UNITS_TEXT.fullmatch(units):
        units = int(units)

    if type(units) is not int or not -(2 ** 63) <= units < 2 ** 63:
        raise ValueError("T-Invest quantity units must be a signed 64-bit integer")

    if type(nano) is not int or not -_NANOS_PER_UNIT < nano < _NANOS_PER_UNIT or units * nano < 0:
        raise ValueError("T-Invest quantity nano must be signed billionths consistent with units")

    return Decimal(f"{units * _NANOS_PER_UNIT + nano}e-9")


def _CheckPortfolioScope(
    config: SessionConfig, payload: Mapping[str, object], *amount_fields: str, envelope: bool = False,
) -> None:
    """Reject explicit errors and account conflicts in the response and its consumed amounts."""

    account = config.account.account_id

    for item in (payload, *(payload.get(field) for field in amount_fields)):
        if not isinstance(item, Mapping):
            continue

        if "code" in item or "error" in item:
            raise RuntimeError("T-Invest returned a portfolio error")

        if item.get("accountId", account) != account or item.get("brokerAccountId", account) != account:
            raise ValueError("T-Invest portfolio account does not match the session")

        # Preserve portfolio-specific errors above, then enforce shared provider, environment and completeness checks.
        _Record(config, item)

    if envelope and (
        payload.get("hasNext", False) is not False
        or payload.get("nextPageToken", "") != "" or payload.get("nextCursor", "") != ""
    ):
        raise ValueError("T-Invest portfolio is incomplete")


def _NormalizePosition(config: SessionConfig, payload: object) -> PortfolioPosition:
    """Retain native IDs and unknown classes while normalizing the holding."""

    if not isinstance(payload, Mapping):
        raise TypeError("T-Invest position must be an object")

    _CheckPortfolioScope(config, payload, "quantity", "quantityLots")

    identifiers = tuple(
        NativeIdentifier(namespace, value)
        for field, namespace in (("instrumentUid", "instrument_uid"), ("figi", "figi"))
        if isinstance(value := payload.get(field), str) and value
    )

    if not identifiers:
        raise ValueError("T-Invest position requires an instrument UID or FIGI")

    source_kind = payload.get("instrumentType")
    kind = InstrumentKind.UNKNOWN

    if isinstance(source_kind, str):
        kind = _INSTRUMENT_KINDS.get(source_kind, kind)

    lots = payload.get("quantityLots")
    source_id = payload.get("positionUid")

    return PortfolioPosition(
        instrument=InstrumentRef(config.account.provider, identifiers[0], identifiers[1:]),
        kind=kind,
        quantity=_DecodeQuantity(payload.get("quantity")),
        lots=_DecodeQuantity(lots) if lots is not None else None,
        source_kind=source_kind if isinstance(source_kind, str) else None,
        source_id=source_id if isinstance(source_id, str) and source_id else None,
    )


def _ValidateEndpoint(config: SessionConfig) -> None:
    """Check official T-Invest origins before the transport factory can resolve credentials."""

    endpoint = urlsplit(config.endpoint)

    if not endpoint.hostname or endpoint.username is not None or "\\" in config.endpoint:
        raise ValueError("Invalid T-Invest endpoint")

    # Classify DNS aliases before comparing the original authority with its canonical spelling.
    host = unquote(endpoint.hostname).encode("idna").decode("ascii").lower().rstrip(".")

    if host not in {base.hostname for base in _OFFICIAL_ENDPOINTS.values()}:
        # The caller owns the trust policy for custom proxies and in-memory test doubles.
        return

    expected = _OFFICIAL_ENDPOINTS[config.account.environment]

    if (
        endpoint.scheme != "https"
        or endpoint.netloc.lower() not in {expected.netloc, f"{expected.netloc}:443"}
        or endpoint.path.removesuffix("/") != expected.path
        or "?" in config.endpoint or "#" in config.endpoint
        or any(character.isspace() for character in config.endpoint)
    ):
        raise ValueError("T-Invest endpoint must match the selected environment and official HTTPS REST origin")


def OpenTInvestPortfolio(
    config: SessionConfig,
    transport_factory: Callable[[SessionConfig], TInvestPortfolioTransport],
    *,
    enable_preview: bool = False,
) -> ConnectorSession:
    """Open a T-Invest portfolio session using caller-configured authentication."""

    if config.account.provider != _PROVIDER:
        raise ValueError(f"T-Invest portfolio requires provider ID {_PROVIDER}")

    if type(enable_preview) is not bool:
        raise TypeError("enable_preview must be a boolean")

    _ValidateEndpoint(config)
    route = _PORTFOLIO_ROUTES[config.account.environment]
    url = f"{config.endpoint.rstrip('/')}/tinkoff.public.invest.api.contract.v1.{route}"
    transport = transport_factory(config)

    def ReadPortfolio(request: None) -> PortfolioSnapshot:
        """Send a portfolio request for the bound account and normalize holdings."""

        payload = transport.Post(url, {"accountId": config.account.account_id})
        observed_at = datetime.now(UTC)

        if not isinstance(payload, Mapping):
            raise TypeError("T-Invest portfolio must be an object")

        _CheckPortfolioScope(config, payload, "totalAmountPortfolio", envelope=True)

        positions = payload.get("positions")

        if not isinstance(positions, list):
            raise TypeError("T-Invest portfolio must include a positions list")

        return PortfolioSnapshot(
            config.account,
            observed_at,
            tuple(_NormalizePosition(config, row) for row in positions),
        )

    def Preview(request: PreviewRequest) -> OrderPricePreview:
        """Share authentication and cleanup with the read-only portfolio operation."""

        return ReadOrderPrice(config, request, transport.Post)

    operations = [READ_PORTFOLIO.Bind(ReadPortfolio)]

    if enable_preview:
        operations.append(PREVIEW_ORDER_COST.Bind(Preview))

    return ConnectorSession(config, operations, close=transport.Close)
