"""Public T-Invest facade over the session-owned portfolio connector."""

from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime, timezone
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Self, cast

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
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    Operation,
    PortfolioSnapshot,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE, DecodeAccounts
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.connectors.tinvest.preview import PreparePreviewRequest
from tksbrokerapi.cost_evidence import (
    PREVIEW_ORDER_COST,
    OrderPricePreview,
    PreviewRequest,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.portfolio_exit import ExitPlan, PortfolioExits, PreviewIssue
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)

_VERIFY_ACCOUNT = Operation[AccountRef, AccountRef]("verify_account", Capability.ACCOUNTS)


def _DecodePortfolio(response: Response) -> Mapping[str, object]:
    """Decode the original response bytes and expose only safe failure metadata."""

    url = response.url or ""
    is_preview = url.endswith(("GetOrderPrice", "GetSandboxOrderPrice"))
    operation = (
        "get_accounts"
        if url.endswith(ACCOUNTS_ROUTE)
        else PREVIEW_ORDER_COST.name
        if is_preview
        else READ_PORTFOLIO.name
    )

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
        """Read the whole token directory once. Never infer uniqueness from an error."""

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

    def Invoke[Request, Result](self, operation: Operation[Request, Result], request: Request) -> Result:
        """Verify explicit and inferred accounts before the first supported request."""

        if operation is READ_PORTFOLIO:
            if request is not None:
                raise ValueError("Expected an empty portfolio request")

        elif operation is PREVIEW_ORDER_COST:
            if type(request) is not PreviewRequest:
                raise TypeError("Expected an order preview request")

        elif operation is _VERIFY_ACCOUNT:
            if type(request) is not AccountRef:
                raise TypeError("Expected an account reference")

        else:
            raise ValueError("Expected account verification, a portfolio read or order preview")

        if self._transport is None:
            self._transport = _PortfolioTransport(self._endpoint, self._headers)

        if self.selection is None:
            self.selection = self._Discover(self._transport)

        if self.selection.account is None:
            raise AccountSelectionError(self.selection)

        if operation is _VERIFY_ACCOUNT:
            if request != self.selection.account:
                raise ValueError("selected account does not match the exit plan")

            return cast("Result", self.selection.account)

        if self._session is None:
            config = SessionConfig(self.selection.account, self._endpoint)
            transport = self._transport
            self._session = OpenTInvestPortfolio(config, lambda _: transport, enable_preview=True)

        return self._session.Invoke(operation, request)

    def Accepts(self, account: AccountRef) -> bool:
        """Reject a foreign provider, environment or explicit account without I/O."""

        if type(account) is not AccountRef:
            return False

        try:
            AccountRef.__post_init__(account)

        except (TypeError, ValueError):
            return False

        return (
            type(account.provider) is str
            and account.provider == "t-invest"
            and type(account.environment) is Environment
            and account.environment is self._environment
            and type(account.account_id) is str
            and (self._account_id is None or account.account_id == self._account_id)
        )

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
    """Read normalized holdings from one verified T-Invest account.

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

    def PreviewOrderCost(self, request: PreviewRequest) -> OrderPricePreview:
        """Read a provisional limit-order cost for either side. Never place an order."""

        request = PreparePreviewRequest(request)
        value = self._client.Invoke(PREVIEW_ORDER_COST, request)

        if type(value) is not OrderPricePreview:
            raise TypeError("connector did not return an order preview")

        OrderPricePreview.__post_init__(value)

        if type(value.scope.observed_at) is not datetime or type(value.scope.observed_at.tzinfo) is not timezone:
            raise ValueError("preview requires a fixed UTC observation time")

        selection = self._access.selection

        if selection is None or selection.account is None:
            raise ValueError("preview requires a selected account")

        if value.scope.account != selection.account or value.request != request:
            raise ValueError("connector returned a foreign preview")

        return value

    def EstimateExits(self, plan: ExitPlan, *, preview_fees: bool = False) -> PortfolioExits:
        """Read one portfolio for explicit exit scenarios inside the open context.

        Reject a foreign scope before dispatch. Reuse the returned snapshot
        with plan.Estimate(snapshot) for further offline calculations.
        Opt in to one limit preview per eligible missing fee. A preview
        applies only to its original price and quantity on the UTC valuation
        date. Future dates require explicit fee assumptions. It does not imply
        free lots, settlement or buying power. Use the retained result to
        project again without I/O.
        """

        if type(plan) is not ExitPlan:
            raise ValueError("session scope does not match the exit plan")

        ExitPlan._CheckRetained(plan)

        if not self._access.Accepts(plan.account):
            raise ValueError("session scope does not match the exit plan")

        if type(preview_fees) is not bool:
            raise TypeError("preview_fees must be a boolean")

        selection = self._access.selection

        if selection is None:
            self._client.Invoke(_VERIFY_ACCOUNT, plan.account)

        elif selection.account != plan.account:
            raise ValueError("selected account does not match the exit plan")

        snapshot = self.ReadPortfolio()

        if plan.account != snapshot.account:
            raise ValueError("selected account does not match the exit plan")

        exits = plan.Estimate(snapshot)

        if not preview_fees:
            return exits

        rows = []

        for row in exits.rows:
            request = row.MissingFeeRequest()

            if request is None or row.result is None:
                rows.append(row)
                continue

            outcome: OrderPricePreview | PreviewIssue

            if row.selection.instrument.namespace not in ("instrument_uid", "figi"):
                outcome = PreviewIssue.UNSUPPORTED

            elif (
                row.result.sale.at < exits.snapshot.observed_at
                or row.result.sale.at.date() != exits.snapshot.observed_at.date()
            ):
                outcome = PreviewIssue.STALE

            else:
                try:
                    outcome = self.PreviewOrderCost(request)

                except UnsupportedOperation:
                    outcome = PreviewIssue.UNSUPPORTED

                except RuntimeError:
                    outcome = PreviewIssue.UNAVAILABLE

                except (TypeError, ValueError, ArithmeticError):
                    outcome = PreviewIssue.INVALID

            rows.append(row.WithPreview(exits.snapshot, outcome))

        return PortfolioExits(exits.snapshot, tuple(rows))
