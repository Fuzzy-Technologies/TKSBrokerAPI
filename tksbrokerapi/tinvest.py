"""Public T-Invest facade over the session-owned portfolio connector."""

from collections.abc import Mapping
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Self, cast

from requests import Response

from tksbrokerapi._certificates import WriteBankTrustBundle
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.configuration import Authentication
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import ParseRateLimitHeaders, ParseSuccessPayload


def _DecodePortfolio(response: Response) -> Mapping[str, object]:
    """Decode the original response bytes and expose only safe failure metadata."""

    return ParseSuccessPayload(
        response.content,
        status_code=response.status_code,
        operation=READ_PORTFOLIO.name,
        rate_limit=ParseRateLimitHeaders(response.headers),
    )


class _PortfolioTransport(HTTPTransport):
    """Own the verified HTTP session and the lifetime of its CA bundle."""

    def __init__(self, config: SessionConfig, auth: Authentication) -> None:
        """Resolve bound credentials before acquiring any transport resources."""

        headers = auth.Headers(config)

        with ExitStack() as resources:
            directory = resources.enter_context(TemporaryDirectory(prefix="tksbrokerapi-ca-"))
            bundle = WriteBankTrustBundle(directory)
            super().__init__(config.endpoint, decode=_DecodePortfolio, headers=headers, ca_bundle=bundle)
            self._resources = resources.pop_all()

    def Close(self) -> None:
        """Remove the private CA bundle even if closing the HTTP session fails."""

        failed = False

        try:
            with self._resources:
                super().Close()

        except Exception:  # noqa: BLE001 - Adapter cleanup errors can contain private details.
            failed = True

        if failed:
            raise RuntimeError("Unable to release T-Invest transport resources")


class TInvest:
    """Read normalized holdings from one explicitly selected T-Invest account.

    Use as a context manager. Select the sandbox with ``sandbox=True`` or the
    official live endpoint with ``sandbox=False``. Construction does no I/O.
    The context owns the HTTPS session and its certificate bundle.
    """

    __slots__ = ("_client",)

    def __init__(self, *, token: str, accountId: str, sandbox: bool) -> None:
        """Record explicit session configuration and defer opening the transport."""

        if type(sandbox) is not bool:
            raise TypeError("sandbox must be a boolean")

        environment = Environment.SANDBOX if sandbox else Environment.LIVE
        endpoint = TKS_SANDBOX_REST_URL if sandbox else TKS_PRODUCTION_REST_URL
        config = SessionConfig(AccountRef("t-invest", environment, accountId), endpoint)
        auth = Authentication.TInvest(config, token=token)

        def OpenTransport(selected: SessionConfig) -> _PortfolioTransport:
            """Open transport only when the connector requests it for the bound configuration."""

            return _PortfolioTransport(selected, auth)

        def OpenSession() -> ConnectorSession:
            """Bind the portfolio operation to this account and transport factory."""

            return OpenTInvestPortfolio(config, OpenTransport)

        self._client = BrokerClient(OpenSession)

    def __enter__(self) -> Self:
        """Open the account-bound session and validate the explicit credential."""

        self._client.__enter__()

        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        """Release the owned session after normal or exceptional use."""

        self._client.__exit__(exc_type, exc, traceback)

    def ReadPortfolio(self) -> PortfolioSnapshot:
        """Read holdings for the bound account inside the open context.

        The snapshot exposes signed instrument units and optional lots. A
        transport failure or an invalid provider response raises an exception.
        """

        return cast(PortfolioSnapshot, self._client.Invoke(READ_PORTFOLIO, None))
