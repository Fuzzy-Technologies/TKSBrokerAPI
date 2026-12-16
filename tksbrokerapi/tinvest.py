"""Public T-Invest facade over the session-owned portfolio connector."""

from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import Decimal
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Any, Self, cast

from requests import Response

from tksbrokerapi._certificates import WriteBankTrustBundle
from tksbrokerapi.account_discovery import (
    AccountSelection,
    AccountSelectionError,
    ResolveAccount,
)
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.configuration import _ConfiguredAccountId, _TInvestToken
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    ConnectorSession,
    Environment,
    Operation,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE, DecodeAccounts
from tksbrokerapi.connectors.tinvest.order_controls import (
    CANCEL_BATCH,
    POST_ASYNC,
    READ_STATE,
    AsyncRequest,
    BatchRequest,
    OrderResult,
    OrderState,
    StateRequest,
    _RunOrder,
)
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)


def _DecodePortfolio(response: Response) -> Mapping[str, object]:
    """Decode the original response bytes and expose only safe failure metadata."""

    url = response.url or ""
    operation = "get_accounts" if url.endswith(ACCOUNTS_ROUTE) else READ_PORTFOLIO.name

    if url.endswith(("OrderAsync", "Orders", "OrderState")):
        operation = url.rsplit("/", 1)[-1]

    if 200 <= response.status_code < 300 and (response.status_code != 200 or "Content-Range" in response.headers):
        raise TransportError(TransportErrorKind.INVALID_PAYLOAD, status_code=response.status_code, operation=operation)

    return ParseSuccessPayload(
        response.content,
        status_code=response.status_code,
        operation=operation,
        rate_limit=ParseRateLimitHeaders(response.headers),
    )


class _PortfolioTransport(HTTPTransport):
    """Own the verified HTTP session and the lifetime of its CA bundle."""

    def __init__(self, endpoint: str, headers: Mapping[str, str]) -> None:
        """Use one origin and bearer for discovery and all reads in this context."""

        with ExitStack() as resources:
            directory = resources.enter_context(TemporaryDirectory(prefix="tksbrokerapi-ca-"))
            bundle = WriteBankTrustBundle(directory)
            super().__init__(endpoint, decode=_DecodePortfolio, headers=headers, ca_bundle=bundle)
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


class _PortfolioAccess:
    """Own discovery until an account-bound session takes over the same transport.

    BrokerClient serializes the first lookup, subsequent reads and teardown.
    A failed selection is final for this context, even if the caller retries.
    """

    def __init__(self, environment: Environment, account_id: str | None, token: _TInvestToken, *, explicit: bool = False) -> None:
        """Fix the environment before any account or credential is inspected."""

        self._environment = environment
        self._endpoint = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL
        self._account_id = account_id
        self._explicit = explicit
        self._attempted: set[str] = set()
        self._token: _TInvestToken | None = token
        self._headers: dict[str, str] = {}
        self._transport: _PortfolioTransport | None = None
        self._session: ConnectorSession | None = None
        self.selection: AccountSelection | None = None

    def Prepare(self) -> Self:
        """Validate the selected credential locally without opening files or HTTP."""

        if self._token is None:
            raise RuntimeError("The T-Invest credential was already consumed")

        try:
            self._headers = self._token()

        finally:
            self._token = None

        return self

    def _Discover(self, transport: _PortfolioTransport) -> AccountSelection:
        """Read the current token directory. Never infer uniqueness from an error."""

        try:
            response = transport.Post(
                f"{self._endpoint}/tinkoff.public.invest.api.contract.v1.{ACCOUNTS_ROUTE}",
                {"status": "ACCOUNT_STATUS_ALL"},
            )
            directory = DecodeAccounts(response, environment=self._environment, observed_at=datetime.now(UTC))

        except (TransportError, ValueError):
            directory = None

        return ResolveAccount(
            directory, provider="t-invest", environment=self._environment, account_id=self._account_id,
        )

    def Invoke(self, operation: Operation[Any, Any], request: object) -> object:
        """Keep discovery, one order action and its readback inside the same client lock."""

        if operation is CANCEL_BATCH or operation is POST_ASYNC or operation is READ_STATE:
            if not self._explicit or type(request) is not dict:
                raise ValueError("Provide an explicit accountId for order operations")

            if self.selection is not None and self.selection.account is None:
                raise AccountSelectionError(self.selection)

            if self._transport is None:
                self._transport = _PortfolioTransport(self._endpoint, self._headers)

            verified = self._Discover(self._transport)

            if self.selection is not None and self.selection.account != verified.account:
                raise AccountSelectionError(verified)

            return _RunOrder(
                verified, self._environment, self._transport.Post, operation, request, self._attempted,
            )

        if operation is not READ_PORTFOLIO or request is not None:
            raise ValueError("Expected a portfolio read")

        if self._transport is None:
            self._transport = _PortfolioTransport(self._endpoint, self._headers)

        if self.selection is None:
            self.selection = self._Discover(self._transport)

        if self.selection.account is None:
            raise AccountSelectionError(self.selection)

        if self._session is None:
            config = SessionConfig(self.selection.account, self._endpoint)
            transport = self._transport
            self._session = OpenTInvestPortfolio(config, lambda _: transport)

        return self._session.Invoke(operation, request)

    def Close(self) -> None:
        """Release either the bound session or the still-unbound discovery transport."""

        self._headers.clear()
        session, self._session = self._session, None
        transport, self._transport = self._transport, None

        if session is not None:
            session.Close()

        elif transport is not None:
            transport.Close()


class TInvest:
    """Read holdings and control regular orders on one verified T-Invest account.

    Use as a context manager. Select the sandbox with ``sandbox=True`` or the
    official live endpoint with ``sandbox=False``. Construction and context
    entry do no I/O. The first read checks token access before binding.
    Inspect Selection for the chosen account or a safe automatic notice.
    """

    __slots__ = ("_access", "_client")

    def __init__(
        self, *, token: str | None = None, sandbox: bool, accountId: str | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        """Prefer accountId, then TKS_ACCOUNT_ID in an explicitly supplied mapping.

        Omit both to select the only accessible open account. Without an explicit
        token, read TKS_SANDBOX_TOKEN for sandbox or TKS_API_TOKEN for live from
        the supplied mapping. Only a missing mapping enables process token lookup.
        An ambient process account ID never affects this facade.
        """

        if type(sandbox) is not bool:
            raise TypeError("sandbox must be a boolean")

        environment = Environment.SANDBOX if sandbox else Environment.LIVE

        explicit = accountId is not None

        if accountId is None and environ is not None:
            accountId = _ConfiguredAccountId(environ)

        if accountId is not None and (
            type(accountId) is not str or not accountId or accountId != accountId.strip() or not accountId.isprintable()
        ):
            raise ValueError("T-Invest account ID must be non-empty and unpadded")

        self._access = _PortfolioAccess(environment, accountId, _TInvestToken(sandbox, token, environ), explicit=explicit)
        self._client = BrokerClient(self._access.Prepare)

    @property
    def Selection(self) -> AccountSelection | None:
        """Return the last typed selection or None before discovery, without I/O."""

        return self._access.selection

    def __enter__(self) -> Self:
        """Validate the selected credential and defer discovery to the first read."""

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
        selection failure raises AccountSelectionError before reading holdings.
        Portfolio transport and validation failures propagate independently.
        """

        return cast(PortfolioSnapshot, self._client.Invoke(READ_PORTFOLIO, None))

    def PostOrderAsync(
        self, *, request_id: str, instrument_id: str, direction: str, lots: int, limit_price: Decimal | None = None,
    ) -> OrderResult:
        """Submit once by FIGI or UID with an explicit accountId and a fresh UUID.

        Specify Buy or Sell, positive lots and optionally a settlement-currency
        price per instrument. Omit the price for a market order. Only the
        subsequent state can establish execution. On uncertainty, read again
        with ReconcileOrder and the original request key. Never resubmit.
        """

        request = AsyncRequest(request_id, instrument_id, direction, lots, limit_price)

        return cast(OrderResult, self._client.Invoke(POST_ASYNC, request))

    def CancelOrders(
        self, *, idempotency_key: str, order_ids: tuple[str, ...], id_type: str, direction: str,
        instrument_ids: tuple[str, ...] = (),
    ) -> OrderResult:
        """Cancel one to ten active regular orders in a single native call.

        Specify an explicit accountId at construction, a fresh cancellation
        UUID, exchange or request IDs, Buy or Sell and optionally a guard set
        of up to ten FIGIs or UIDs. Any scope mismatch aborts the whole batch.
        Check each state for late fills and missing evidence before acting.
        """

        request = BatchRequest(idempotency_key, order_ids, id_type, direction, instrument_ids)

        return cast(OrderResult, self._client.Invoke(CANCEL_BATCH, request))

    def ReconcileOrder(self, order_id: str, *, id_type: str = "request") -> OrderState:
        """Read one regular order by request UUID or exchange ID. A mismatch raises ValueError."""

        return cast(OrderState, self._client.Invoke(READ_STATE, StateRequest(order_id, id_type)))
