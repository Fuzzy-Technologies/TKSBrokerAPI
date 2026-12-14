"""Select and bound automatic retries for broker REST requests."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from requests import exceptions

from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

MAX_READ_RETRIES = 10
MAX_RETRY_DELAY = 60
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

# Unary REST reads also use POST. Both the service and method must identify a known read.
READ_METHODS = {
    "InstrumentsService": ("Bonds", "Currencies", "Etfs", "Futures", "GetBondCoupons", "GetInstrumentBy", "Shares"),
    "MarketDataService": ("GetCandles", "GetClosePrices", "GetLastPrices", "GetOrderBook", "GetTradingStatus"),
    "OperationsService": ("GetOperations", "GetPortfolio", "GetPositions", "GetWithdrawLimits"),
    "OrdersService": ("GetOrders", "GetOrderState"),
    "SandboxService": (
        "GetSandboxAccounts", "GetSandboxMaxLots", "GetSandboxOperations", "GetSandboxOperationsByCursor",
        "GetSandboxOrderPrice", "GetSandboxOrderState", "GetSandboxOrders", "GetSandboxPortfolio", "GetSandboxPositions",
        "GetSandboxStopOrders", "GetSandboxWithdrawLimits",
    ),
    "StopOrdersService": ("GetStopOrders",),
    "UsersService": ("GetAccounts", "GetInfo", "GetMarginAttributes", "GetUserTariff"),
}
READ_URLS = frozenset(
    f"{base_url}/tinkoff.public.invest.api.contract.v1.{service}/{method}"
    for base_url in (TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL)
    for service, methods in READ_METHODS.items()
    for method in methods
)


def IsRetryableTransportError(error: Exception) -> bool:
    """Recognize interrupted exchanges while treating TLS and proxy failures as terminal."""

    if isinstance(error, exceptions.RequestException) and error.response is not None:
        # A received error response may carry a non-retryable status or a delay.
        return False

    return isinstance(error, (exceptions.Timeout, exceptions.ConnectionError, exceptions.ChunkedEncodingError)) and not isinstance(
        error, (exceptions.SSLError, exceptions.ProxyError)
    )


def ParseServerDelay(value: object, *, allow_date: bool = False) -> float | None:
    """Parse an HTTP delay in whole seconds or optionally as an HTTP date."""

    if not isinstance(value, str):
        return None

    value = value.strip()

    if value.isascii() and value.isdecimal():
        return float(value)

    if not allow_date:
        return None

    try:
        deadline = parsedate_to_datetime(value)

        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)

        return max(0.0, (deadline - datetime.now(UTC)).total_seconds())

    except (TypeError, ValueError, OverflowError):
        return None


class RetryPolicy:
    """Apply a per-request retry budget to known read-only RPCs."""

    def __init__(self, url: str, retries: int, pause: float) -> None:
        """Select the attempt budget from the destination and current client settings."""

        self.retries = max(0, min(retries, MAX_READ_RETRIES)) if url.partition("?")[0] in READ_URLS else 0
        self.pause = max(0, min(pause, MAX_RETRY_DELAY))

    def Delay(self, attempt: int, can_retry: bool, server_delay: float = 0) -> float | None:
        """Return the delay after this attempt, or None when the exchange is terminal."""

        if not can_retry or attempt > self.retries or server_delay > MAX_RETRY_DELAY:
            return None

        backoff = min(self.pause * 2 ** (attempt - 1), MAX_RETRY_DELAY)

        return max(backoff, server_delay)
