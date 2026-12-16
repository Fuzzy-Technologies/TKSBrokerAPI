"""Public T-Invest facade for account discovery, sandbox setup and portfolio reads."""

from collections.abc import Mapping
from contextlib import ExitStack
from decimal import Decimal
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Final, Self, cast

from requests import Response

from tksbrokerapi._certificates import WriteBankTrustBundle
from tksbrokerapi.account_discovery import (
    AccountDirectory,
    AccountSelection,
    AccountSelectionError,
    ResolveAccount,
    SelectionStatus,
)
from tksbrokerapi.client import BrokerClient
from tksbrokerapi.configuration import _ConfiguredAccountId, _TInvestToken
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    Operation,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.connectors.tinvest.sandbox_accounts import (
    OPEN_ACCOUNT_ROUTE,
    OpenAccount,
    ReadDirectory,
)
from tksbrokerapi.connectors.tinvest.sandbox_close import (
    CLOSE_ACCOUNT_ROUTE,
    CloseAccount,
)
from tksbrokerapi.connectors.tinvest.sandbox_pay_in import (
    PAY_IN_ROUTE,
    POSITIONS_ROUTE,
    PayIn,
    PayInRequest,
    SandboxPayInReceipt,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)

_GET_ACCOUNTS: Final[Operation[None, AccountDirectory]] = Operation("get_accounts", Capability.ACCOUNTS)
_OPEN_ACCOUNT: Final[Operation[str | None, AccountRef]] = Operation("open_sandbox_account", Capability.SANDBOX)
_PAY_IN: Final[Operation[PayInRequest, SandboxPayInReceipt]] = Operation("sandbox_pay_in", Capability.SANDBOX)
_CLOSE_ACCOUNT: Final[Operation[str, None]] = Operation("close_sandbox_account", Capability.SANDBOX)


def _DecodePortfolio(response: Response) -> Mapping[str, object]:
    """Decode the original response bytes and expose only safe failure metadata."""

    url = response.url or ""

    if url.endswith(ACCOUNTS_ROUTE):
        operation = _GET_ACCOUNTS.name

    elif url.endswith(OPEN_ACCOUNT_ROUTE):
        operation = _OPEN_ACCOUNT.name

    elif url.endswith(PAY_IN_ROUTE):
        operation = _PAY_IN.name

    elif url.endswith(POSITIONS_ROUTE):
        operation = "get_sandbox_positions"

    elif url.endswith(CLOSE_ACCOUNT_ROUTE):
        operation = _CLOSE_ACCOUNT.name

    else:
        operation = READ_PORTFOLIO.name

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
    """Share the context transport across directory operations and the bound portfolio.

    BrokerClient serializes directory operations, portfolio reads and teardown.
    A failed selection is final for this context, even if the caller retries.
    """

    def __init__(self, environment: Environment, account_id: str | None, token: _TInvestToken) -> None:
        """Fix the environment before any account or credential is inspected."""

        self._environment = environment
        self._endpoint = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL
        self._account_id = account_id
        self._token: _TInvestToken | None = token
        self._headers: dict[str, str] = {}
        self._transport: _PortfolioTransport | None = None
        self._session: ConnectorSession | None = None
        self.selection: AccountSelection | None = None
        # Negative evidence only. A later directory can omit an ID we already know.
        self._seen_ids: set[str] = set()
        self._close_attempts: set[str] = set()
        self._retirement_failed = False

    def Prepare(self) -> Self:
        """Validate the selected credential locally without opening files or HTTP."""

        if self._token is None:
            raise RuntimeError("The T-Invest credential was already consumed")

        try:
            self._headers = self._token()

        finally:
            self._token = None

        return self

    def _Transport(self) -> _PortfolioTransport:
        """Create the scoped transport on first use, after local validation."""

        if self._transport is None:
            self._transport = _PortfolioTransport(self._endpoint, self._headers)

        return self._transport

    def _Discover(self, transport: _PortfolioTransport) -> AccountSelection:
        """Select a portfolio account only from a fresh, verified directory."""

        try:
            directory = ReadDirectory(transport, self._environment, seen_ids=self._seen_ids)

        except RuntimeError:
            directory = None

        selection = ResolveAccount(
            directory, provider="t-invest", environment=self._environment, account_id=self._account_id,
        )

        if selection.account is not None and selection.account.account_id in self._close_attempts:
            return AccountSelection(SelectionStatus.UNAVAILABLE)

        return selection

    def _RetireSelection(self) -> None:
        """Invalidate a possibly closed binding without auto-selecting another account."""

        if self.selection is None or self.selection.account is None:
            return

        if self.selection.account.account_id not in self._close_attempts:
            return

        self.selection = AccountSelection(SelectionStatus.UNAVAILABLE)
        session, self._session = self._session, None

        if session is not None:
            # The bound session owns this transport. A later list gets a fresh one.
            self._transport = None

            try:
                session.Close()

            except Exception:  # noqa: BLE001 - Report local cleanup at exit without obscuring the broker outcome.
                self._retirement_failed = True

    def Invoke(
        self,
        operation: (
            Operation[None, PortfolioSnapshot] | Operation[None, AccountDirectory]
            | Operation[str | None, AccountRef] | Operation[str, None] | Operation[PayInRequest, SandboxPayInReceipt]
        ),
        request: str | PayInRequest | None,
    ) -> PortfolioSnapshot | AccountDirectory | AccountRef | SandboxPayInReceipt | None:
        """Serialize account management and reads without switching portfolio bindings."""

        if operation is _GET_ACCOUNTS and request is None:
            try:
                transport = self._Transport()

            except Exception:  # noqa: BLE001 - Do not forward private transport setup details.
                transport = None

            if transport is None:
                raise RuntimeError("Unable to prepare the T-Invest account directory request")

            return ReadDirectory(transport, self._environment, seen_ids=self._seen_ids)

        if operation is _PAY_IN and isinstance(request, PayInRequest):
            if type(request.account_id) is str and request.account_id in self._close_attempts:
                raise RuntimeError("A close was submitted for this account. Use GetAccounts() to reconcile its status.")

            return PayIn(self._Transport, self._environment, request, seen_ids=self._seen_ids)

        if operation is _OPEN_ACCOUNT and not isinstance(request, PayInRequest):
            return OpenAccount(self._Transport, self._environment, request, seen_ids=self._seen_ids)

        if operation is _CLOSE_ACCOUNT:
            if type(request) is not str:
                raise TypeError("Closing a sandbox account requires an explicit string ID")

            try:
                CloseAccount(
                    self._Transport, self._environment, request,
                    seen_ids=self._seen_ids, attempted_ids=self._close_attempts,
                )

            finally:
                self._RetireSelection()

            return None

        if operation is not READ_PORTFOLIO or request is not None:
            raise ValueError("Unsupported T-Invest operation or request")

        if self.selection is None:
            self.selection = self._Discover(self._Transport())

        if self.selection.account is None:
            raise AccountSelectionError(self.selection)

        if self._session is None:
            config = SessionConfig(self.selection.account, self._endpoint)
            self._session = OpenTInvestPortfolio(config, lambda _: self._Transport())

        return self._session.Invoke(operation, request)

    def Close(self) -> None:
        """Release either the bound session or the still-unbound discovery transport."""

        self._headers.clear()
        self._seen_ids.clear()
        self._close_attempts.clear()
        session, self._session = self._session, None
        transport, self._transport = self._transport, None

        if session is not None:
            session.Close()

        elif transport is not None:
            transport.Close()

        if self._retirement_failed:
            raise RuntimeError("Unable to release the retired T-Invest session")


class TInvest:
    """Manage sandbox accounts and read the holdings of one verified account in either mode.

    Use as a context manager. Select the sandbox with ``sandbox=True`` or the
    official live endpoint with ``sandbox=False``. Construction and context
    entry do no I/O. Only the first portfolio read attempts to bind an account.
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

        if accountId is None and environ is not None:
            accountId = _ConfiguredAccountId(environ)

        if accountId is not None and (
            type(accountId) is not str or not accountId or accountId != accountId.strip() or not accountId.isprintable()
        ):
            raise ValueError("T-Invest account ID must be non-empty and unpadded")

        self._access = _PortfolioAccess(environment, accountId, _TInvestToken(sandbox, token, environ))
        self._client = BrokerClient(self._access.Prepare)

    @property
    def Selection(self) -> AccountSelection | None:
        """Return the portfolio selection or None before a portfolio read, without I/O."""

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

    def GetAccounts(self) -> AccountDirectory:
        """Read a fresh token-visible directory without changing the portfolio selection.

        An empty entries tuple means that the provider returned no accounts.
        An unavailable or inconsistent directory raises RuntimeError.
        """

        return cast(AccountDirectory, self._client.Invoke(_GET_ACCOUNTS, None))

    def OpenSandboxAccount(self, name: str | None = None) -> AccountRef:
        """Open one sandbox account and verify its new ID and access in a fresh directory.

        Live mode and invalid names raise ValueError before I/O. A RuntimeError
        reporting an unresolved outcome requires reconciliation via GetAccounts.
        Never retry blindly. Exiting the client leaves the account open.
        A previous portfolio selection, including a failed one, remains fixed.
        Use a new context with the returned account ID to select this account.
        """

        return cast(AccountRef, self._client.Invoke(_OPEN_ACCOUNT, name))

    def SandboxPayIn(
        self, *, accountId: str, amount: Decimal, currency: str = "RUB",
    ) -> SandboxPayInReceipt:
        """Deposit exact virtual RUB into one explicitly identified sandbox account.

        Each call requests a separate deposit of up to 30 million RUB, with
        at most nine fractional digits. The selected portfolio is unchanged.
        The receipt carries the broker's balance. Its delta_matches flag is
        False on a discrepancy and None if the observations are incomplete.
        An unresolved RuntimeError requires read-only reconciliation before
        any further deposit. This method never retries a payment.
        """

        request = PayInRequest(account_id=accountId, amount=amount, currency=currency)

        return cast(SandboxPayInReceipt, self._client.Invoke(_PAY_IN, request))

    def CloseSandboxAccount(self, *, accountId: str) -> None:
        """Close only the specified sandbox account and verify it in a fresh directory.

        Return None on confirmation. Live mode or invalid input fails before
        I/O. An unresolved RuntimeError requires read-only reconciliation with
        GetAccounts(). Never repeat a close blindly. Closing the selected
        account retires its binding. Use a new context to select another one.
        Exiting a context alone never closes a broker account.
        """

        self._client.Invoke(_CLOSE_ACCOUNT, accountId)

    def ReadPortfolio(self) -> PortfolioSnapshot:
        """Read holdings for the bound account inside the open context.

        The snapshot exposes signed instrument units and optional lots. A
        selection failure raises AccountSelectionError before reading holdings.
        Portfolio transport and validation failures propagate independently.
        """

        return cast(PortfolioSnapshot, self._client.Invoke(READ_PORTFOLIO, None))
