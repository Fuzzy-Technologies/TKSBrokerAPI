"""HTTP transport failures and rate-limit metadata shared by broker connectors."""

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum


class TransportErrorKind(StrEnum):
    """Stable failure categories for a JSON-over-HTTP connector."""

    NETWORK = "network"
    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    NOT_FOUND = "not_found"
    RATE_LIMIT = "rate_limit"
    CLIENT = "client_error"
    SERVER = "server_error"
    UNEXPECTED_STATUS = "unexpected_status"
    INVALID_PAYLOAD = "invalid_payload"
    EXCLUDED = "excluded"


@dataclass(frozen=True)
class RateLimitHeaders:
    """Validated quota metadata. Missing or invalid fields are represented by None."""

    remaining: int | None = None
    reset_after: int | None = None  # T-Invest reset delay in seconds.
    retry_after: float | int | None = None  # HTTP Retry-After delay in seconds.
    excessive_delay: bool = False  # A valid decimal delay exceeded the integer parsing budget.


class TransportError(RuntimeError):
    """A failed request with an inspectable category, HTTP status, and rate-limit metadata."""

    # A status can remain available when the HTTP exchange is interrupted.
    _complete_http_denial = False

    def __init__(
        self,
        kind: TransportErrorKind,
        *,
        status_code: int | None = None,
        operation: str | None = None,
        rate_limit: RateLimitHeaders | None = None,
        timed_out: bool = False,
    ) -> None:
        """Create a diagnostic from transport metadata without the raw response or headers."""

        self.kind = kind
        self.status_code = status_code
        self.operation = operation
        self.rate_limit = rate_limit
        self.timed_out = timed_out
        subject = operation or "Request"

        if kind is TransportErrorKind.NETWORK:
            message = f"{subject} did not return a successful response (no HTTP response)"

        elif kind is TransportErrorKind.INVALID_PAYLOAD:
            message = f"{subject} returned an invalid JSON object (HTTP {status_code})"

        elif kind is TransportErrorKind.EXCLUDED:
            message = f"{subject} matched a configured request exclusion"

        else:
            message = f"{subject} failed with HTTP {status_code} ({kind.value})"

        super().__init__(message)


_HTTP_ERROR_KINDS = {
    401: TransportErrorKind.AUTHENTICATION,
    403: TransportErrorKind.AUTHORIZATION,
    404: TransportErrorKind.NOT_FOUND,
    429: TransportErrorKind.RATE_LIMIT,
}
_HTTP_DATE = re.compile(
    r"(?:[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]+, [0-9]{2}-[A-Za-z]{3}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]{3} [A-Za-z]{3} (?: [0-9]|[0-9]{2}) [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})"
)


def _ParseNonnegativeInteger(value: str | None) -> int | None:
    """Parse an ASCII decimal header without accepting signs or unbounded integers."""

    if not isinstance(value, str):
        return None

    value = value.strip()

    if not value.isascii() or not value.isdecimal():
        return None

    digits = value.lstrip("0") or "0"

    # Twenty significant digits already exceed any practical count or wait budget.
    if len(digits) > 20:
        return None

    return int(digits)


def _ParseRetryAfter(value: str | None, now: datetime | None) -> float | int | None:
    """Read the Retry-After delay-seconds or HTTP-date field."""

    seconds = _ParseNonnegativeInteger(value)

    if seconds is not None or not isinstance(value, str):
        return seconds

    value = value.strip()

    # The email date parser accepts trailing text, including comma-joined duplicate values.
    if _HTTP_DATE.fullmatch(value) is None:
        return None

    try:
        target = parsedate_to_datetime(value)

    except (ValueError, OverflowError):
        return None

    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)  # Legacy HTTP asctime dates are in UTC.

    reference = now if now is not None else datetime.now(UTC)

    return max(0.0, (target - reference).total_seconds())


def ParseRateLimitHeaders(headers: Mapping[str, str], *, now: datetime | None = None) -> RateLimitHeaders:
    """Parse optional rate-limit fields. An explicit reference time must be timezone-aware."""

    values = {key.lower(): value for key, value in headers.items() if isinstance(key, str)}
    remaining = _ParseNonnegativeInteger(values.get("x-ratelimit-remaining"))
    retry = values.get("retry-after")
    reset = values.get("x-ratelimit-reset")
    # An unrepresentable delay is distinct from a missing hint. It must not enable an early retry.
    delays = (retry, reset) if remaining == 0 else (retry,)
    excessive_delay = any(
        isinstance(value, str) and value.isascii() and value.strip().isdecimal() and len(value.strip().lstrip("0")) > 20
        for value in delays
    )

    return RateLimitHeaders(
        remaining=remaining,
        reset_after=_ParseNonnegativeInteger(reset),
        retry_after=_ParseRetryAfter(retry, now),
        excessive_delay=excessive_delay,
    )


def ClassifyHTTPError(
    status_code: int,
    *,
    operation: str | None = None,
    rate_limit: RateLimitHeaders | None = None,
) -> TransportError | None:
    """Describe a received HTTP failure or return None for a 2xx status."""

    if 200 <= status_code < 300:
        return None

    kind = _HTTP_ERROR_KINDS.get(status_code)

    if kind is None:
        if 400 <= status_code < 500:
            kind = TransportErrorKind.CLIENT

        elif 500 <= status_code < 600:
            kind = TransportErrorKind.SERVER

        else:
            kind = TransportErrorKind.UNEXPECTED_STATUS

    return TransportError(kind, status_code=status_code, operation=operation, rate_limit=rate_limit)


def _RejectNonJSONNumber(value: str) -> None:
    """Reject the nonfinite number literals allowed by Python's JSON decoder."""

    raise ValueError(f"{value} is not a JSON number")


def _ParseFiniteFloat(value: str) -> float:
    """Reject overflow to infinity even when the input uses a valid JSON exponent."""

    number = float(value)

    if not math.isfinite(number):
        raise ValueError("JSON number exceeds the finite float range")

    return number


def _UniqueFields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Prevent a repeated JSON field from silently replacing a holding or reservation."""

    fields = dict(pairs)

    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")

    return fields


def ParseSuccessPayload(
    raw_body: str | bytes,
    *,
    status_code: int,
    operation: str | None = None,
    rate_limit: RateLimitHeaders | None = None,
) -> dict:
    """Decode a 2xx JSON object. Reject ambiguous fields, empty bodies and other JSON values."""

    error = ClassifyHTTPError(status_code, operation=operation, rate_limit=rate_limit)

    if error is not None:
        raise error

    try:
        payload = json.loads(
            raw_body, object_pairs_hook=_UniqueFields, parse_constant=_RejectNonJSONNumber, parse_float=_ParseFiniteFloat,
        )

    except (TypeError, ValueError, RecursionError):
        payload = None

    if not isinstance(payload, dict):
        raise TransportError(
            TransportErrorKind.INVALID_PAYLOAD,
            status_code=status_code,
            operation=operation,
            rate_limit=rate_limit,
        )

    return payload
