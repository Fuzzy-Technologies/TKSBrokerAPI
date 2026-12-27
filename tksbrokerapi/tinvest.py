"""Public T-Invest facade for account discovery, sandbox setup and portfolio reads."""

from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime, timezone
from decimal import Decimal
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Any, Final, Self, cast
from zoneinfo import ZoneInfo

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
    UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE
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
from tksbrokerapi.connectors.tinvest.preview import PreparePreviewRequest
from tksbrokerapi.connectors.tinvest.quotations import EncodeQuotation
from tksbrokerapi.connectors.tinvest.reads import (
    CursorRequest,
    MaxLots,
    MaxLotsRequest,
    OperationHistory,
    OperationsRequest,
    PositionsSnapshot,
    ReadMaxLots,
    ReadOperations,
    ReadOperationsByCursor,
    ReadPositions,
    ReadWithdrawLimits,
    WithdrawalLimits,
)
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
from tksbrokerapi.cost_evidence import (
    PREVIEW_ORDER_COST,
    Evidence,
    OrderPricePreview,
    PreviewRequest,
)
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.portfolio_exit import ExitPlan, PortfolioExits, PreviewIssue
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)

_VERIFY_ACCOUNT: Final = Operation[AccountRef, AccountRef]("verify_account", Capability.ACCOUNTS)
_GET_ACCOUNTS: Final[Operation[None, AccountDirectory]] = Operation("get_accounts", Capability.ACCOUNTS)
_OPEN_ACCOUNT: Final[Operation[str | None, AccountRef]] = Operation("open_sandbox_account", Capability.SANDBOX)
_PAY_IN: Final[Operation[PayInRequest, SandboxPayInReceipt]] = Operation("sandbox_pay_in", Capability.SANDBOX)
_CLOSE_ACCOUNT: Final[Operation[str, None]] = Operation("close_sandbox_account", Capability.SANDBOX)
_READ_POSITIONS: Final[Operation[None, Evidence[PositionsSnapshot]]] = Operation(
    "read_positions", Capability.PORTFOLIO
)
_READ_OPERATIONS: Final[Operation[OperationsRequest, OperationHistory]] = Operation(
    "read_operations", Capability.ORDERS
)
_READ_CURSOR: Final[Operation[CursorRequest, OperationHistory]] = Operation(
    "read_operations_by_cursor", Capability.ORDERS
)
_READ_WITHDRAW: Final[Operation[None, WithdrawalLimits]] = Operation(
    "read_withdraw_limits", Capability.PORTFOLIO
)
_READ_ORDER_PRICE: Final = PREVIEW_ORDER_COST
_READ_MAX_LOTS: Final[Operation[MaxLotsRequest, MaxLots]] = Operation(
    "read_max_lots", Capability.COSTS
)


def _ReadTime(value: object) -> datetime:
    """Detach one aware request timestamp without retaining custom timezone callbacks."""

    if type(value) is not datetime or type(value.tzinfo) not in (timezone, ZoneInfo):
        raise TypeError("T-Invest read time requires an exact immutable timezone")
    return datetime(
        value.year,
        value.month,
        value.day,
        value.hour,
        value.minute,
        value.second,
        value.microsecond,
        tzinfo=value.tzinfo,
        fold=value.fold,
    )


def _ReadQuotation(value: object) -> Quotation:
    """Detach one exact quotation used by a read-only request."""

    if (
        type(value) is not Quotation
        or type(value.value) is not Decimal
        or type(value.unit) is not str
    ):
        raise TypeError("T-Invest read quotation must contain exact scalar values")

    quotation = Quotation(value.value, value.unit)
    EncodeQuotation(quotation)

    return quotation


def _ReadRequest(operation: Operation[Any, Any], request: object) -> object:
    """Revalidate and detach a read request before transport creation or discovery."""

    if operation in {_READ_POSITIONS, _READ_WITHDRAW}:
        if request is not None:
            raise TypeError("Invalid T-Invest read request")
        return None

    if operation is _READ_OPERATIONS:
        if type(request) is not OperationsRequest:
            raise TypeError("Invalid T-Invest read request")
        if type(request.state) is not str or (
            request.instrument_id is not None
            and type(request.instrument_id) is not str
        ):
            raise TypeError("Invalid T-Invest read request")
        return OperationsRequest(
            _ReadTime(request.from_time),
            _ReadTime(request.to_time),
            state=request.state,
            instrument_id=request.instrument_id,
        )

    if operation is _READ_CURSOR:
        if (
            type(request) is not CursorRequest
            or type(request.interval) is not OperationsRequest
            or type(request.limit) is not int
            or type(request.max_pages) is not int
        ):
            raise TypeError("Invalid T-Invest read request")
        interval = cast(
            OperationsRequest, _ReadRequest(_READ_OPERATIONS, request.interval)
        )
        return CursorRequest(interval, limit=request.limit, max_pages=request.max_pages)

    if operation is _READ_MAX_LOTS:
        if type(request) is not MaxLotsRequest or type(request.instrument_id) is not str:
            raise TypeError("Invalid T-Invest read request")
        price = None if request.price is None else _ReadQuotation(request.price)
        return MaxLotsRequest(request.instrument_id, price)

    raise TypeError("Invalid T-Invest read request")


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

    elif url.endswith(("GetOrderPrice", "GetSandboxOrderPrice")):
        operation = PREVIEW_ORDER_COST.name

    elif url.endswith(CLOSE_ACCOUNT_ROUTE):
        operation = _CLOSE_ACCOUNT.name

    elif url.endswith(("OrderAsync", "Orders", "OrderState")):
        operation = url.rsplit("/", 1)[-1]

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

    def _Bound(self) -> tuple[SessionConfig, _PortfolioTransport]:
        """Select one account and return its immutable scope and shared transport."""

        if self.selection is None:
            self.selection = self._Discover(self._Transport())

        if self.selection.account is None:
            raise AccountSelectionError(self.selection)

        return SessionConfig(self.selection.account, self._endpoint), self._Transport()

    def Invoke(self, operation: Operation[Any, Any], request: object) -> object:
        """Serialize account management, orders and reads without switching portfolio bindings."""

        if operation is CANCEL_BATCH or operation is POST_ASYNC or operation is READ_STATE:
            if not self._explicit or type(request) is not dict:
                raise ValueError("Provide an explicit accountId for order operations")

            if self.selection is not None and self.selection.account is None:
                raise AccountSelectionError(self.selection)

            if self._account_id in self._close_attempts:
                raise AccountSelectionError(AccountSelection(SelectionStatus.UNAVAILABLE))

            transport = self._Transport()
            verified = self._Discover(transport)

            if self.selection is None:
                self.selection = verified

            elif self.selection.account != verified.account:
                raise AccountSelectionError(verified)

            return _RunOrder(
                verified, self._environment, transport.Post, operation, request, self._attempted,
            )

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

        if operation is _OPEN_ACCOUNT and (request is None or isinstance(request, str)):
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

        if operation in {
            _READ_POSITIONS,
            _READ_OPERATIONS,
            _READ_CURSOR,
            _READ_WITHDRAW,
            _READ_MAX_LOTS,
        }:
            prepared = _ReadRequest(operation, request)
            config, transport = self._Bound()
            if operation is _READ_POSITIONS:
                return ReadPositions(config, transport.Post)
            if operation is _READ_OPERATIONS:
                return ReadOperations(
                    config, cast(OperationsRequest, prepared), transport.Post
                )
            if operation is _READ_CURSOR:
                return ReadOperationsByCursor(
                    config, cast(CursorRequest, prepared), transport.Post
                )
            if operation is _READ_WITHDRAW:
                return ReadWithdrawLimits(config, transport.Post)
            if operation is _READ_MAX_LOTS:
                return ReadMaxLots(
                    config, cast(MaxLotsRequest, prepared), transport.Post
                )

            raise AssertionError("Validated T-Invest read request was not dispatched")

        if operation is _VERIFY_ACCOUNT:
            if type(request) is not AccountRef or not self.Accepts(request):
                raise ValueError("session scope does not match the exit plan")

            config, _ = self._Bound()

            if request != config.account:
                raise ValueError("selected account does not match the exit plan")

            return config.account

        if operation is _READ_ORDER_PRICE:
            if type(request) is not PreviewRequest:
                raise TypeError("Invalid T-Invest read request")

            request = PreparePreviewRequest(request)

        elif operation is not READ_PORTFOLIO or request is not None:
            raise ValueError("Unsupported T-Invest operation or request")

        config, transport = self._Bound()

        if self._session is None:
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
        self._seen_ids.clear()
        self._close_attempts.clear()
        self._attempted.clear()
        session, self._session = self._session, None
        transport, self._transport = self._transport, None

        if session is not None:
            session.Close()

        elif transport is not None:
            transport.Close()

        if self._retirement_failed:
            raise RuntimeError("Unable to release the retired T-Invest session")


class TInvest:
    """Manage sandbox accounts, read holdings and control regular orders in either mode.

    Use as a context manager. Select the sandbox with ``sandbox=True`` or the
    official live endpoint with ``sandbox=False``. Construction and context
    entry do no I/O. The first account-scoped read or order action binds the selected account.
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
        """Return the selection or None before an account-scoped read, without I/O."""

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

        Confirmation uses the broker's account state and opening timestamp.
        A complete, unchanged directory missing the receipt ID may be refreshed.
        Live mode and invalid names raise ValueError before I/O. Reconcile an
        unresolved RuntimeError with GetAccounts.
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
        Explicitly empty, idle positions require independent zero RUB portfolio
        evidence before dispatch. A verified receipt can trigger bounded
        read-only confirmation when positions are temporarily unavailable.
        Reconcile an unverified balance change with account reads before paying again.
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

    def ReadPositions(self) -> Evidence[PositionsSnapshot]:
        """Read exact cash and instrument balances without changing the account."""

        return cast(
            Evidence[PositionsSnapshot], self._client.Invoke(_READ_POSITIONS, None)
        )

    def ReadOperations(self, request: OperationsRequest) -> OperationHistory:
        """Read the deprecated range contract. Use ReadOperationsByCursor at the 1000-row ceiling."""

        return cast(OperationHistory, self._client.Invoke(_READ_OPERATIONS, request))

    def ReadOperationsByCursor(self, request: CursorRequest) -> OperationHistory:
        """Read a bounded complete cursor window, deduplicating identical overlaps."""

        return cast(OperationHistory, self._client.Invoke(_READ_CURSOR, request))

    def ReadWithdrawLimits(self) -> WithdrawalLimits:
        """Read exact available, blocked and guarantee-blocked currency values."""

        return cast(WithdrawalLimits, self._client.Invoke(_READ_WITHDRAW, None))

    def ReadOrderPrice(self, request: PreviewRequest) -> OrderPricePreview:
        """Estimate one explicit limit order without submitting it."""

        return self.PreviewOrderCost(request)

    def ReadMaxLots(self, request: MaxLotsRequest) -> MaxLots:
        """Read provider buy and sell lot ceilings independently of order preview."""

        return cast(MaxLots, self._client.Invoke(_READ_MAX_LOTS, request))

    def PreviewOrderCost(self, request: PreviewRequest) -> OrderPricePreview:
        """Read a provisional limit-order cost for either side.

        For a bond percentage, verify current terms before sending the cash
        price per bond. The result retains the original percentage.
        """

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
        Opt in to one limit preview per eligible missing fee. Bond previews
        first verify current nominal, currency and lot size. A preview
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
            sale_at = row.result.sale.at.astimezone(UTC)

            if row.selection.instrument.namespace not in ("instrument_uid", "figi"):
                outcome = PreviewIssue.UNSUPPORTED

            elif (
                sale_at < exits.snapshot.observed_at or sale_at.date() != exits.snapshot.observed_at.date()
            ):
                outcome = PreviewIssue.STALE

            else:
                try:
                    if request.limit_price.unit == "percent":
                        object.__setattr__(request, "_bond_selection", (
                            row.selection.instrument.namespace, row.selection.lot_size, row.result.sale.nominal,
                        ))
                    outcome = self.PreviewOrderCost(request)

                except UnsupportedOperation:
                    outcome = PreviewIssue.UNSUPPORTED

                except TransportError as error:
                    outcome = (
                        PreviewIssue.INVALID if error.kind is TransportErrorKind.INVALID_PAYLOAD
                        else PreviewIssue.UNAVAILABLE
                    )

                except RuntimeError:
                    outcome = PreviewIssue.UNAVAILABLE

                except (TypeError, ValueError, ArithmeticError):
                    outcome = PreviewIssue.INVALID

            rows.append(row.WithPreview(exits.snapshot, outcome))

        return PortfolioExits(exits.snapshot, tuple(rows))

    def PostOrderAsync(
        self, *, request_id: str, instrument_id: str, direction: str, lots: int, limit_price: Decimal | None = None,
    ) -> OrderResult:
        """Submit one verified share order by FIGI or UID with an explicit accountId and fresh UUID.

        A FIGI must identify one listing with a UID in the current catalogue.
        Submission and its trading checks use that listing's UID. Specify Buy
        or Sell, positive lots and optionally a settlement-currency price per
        instrument. Require a verified exact tick, non-margin capacity and
        current trading permission. Omit the price for a market order. Only
        the subsequent state can establish execution. On uncertainty, read
        again with ReconcileOrder and the original request key. Never resubmit.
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
        of up to ten UIDs or unambiguous FIGIs. Each FIGI must resolve to the
        order's UID in the current catalogue. Any scope mismatch aborts the whole batch.
        Check each state for late fills and missing evidence before acting.
        """

        request = BatchRequest(idempotency_key, order_ids, id_type, direction, instrument_ids)

        return cast(OrderResult, self._client.Invoke(CANCEL_BATCH, request))

    def ReconcileOrder(self, order_id: str, *, id_type: str = "request") -> OrderState:
        """Read one regular order by request UUID or exchange ID. A mismatch raises ValueError."""

        return cast(OrderState, self._client.Invoke(READ_STATE, StateRequest(order_id, id_type)))
