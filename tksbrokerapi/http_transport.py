"""One synchronous HTTPS session per connector, with an injected response decoder.

The connector factory binds the endpoint, request headers and trust settings.
The decoder receives every complete HTTP response, including failures. The
transport classifies interrupted exchanges without exposing partial bodies.
Retry decisions belong to the caller.
"""

import json
import math
import re
from collections.abc import Callable, Mapping
from threading import Lock
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

import requests

from tksbrokerapi.transport_errors import (
    ClassifyHTTPError,
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    TransportError,
    TransportErrorKind,
)

_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
_MANAGED_HEADERS = {"host", "content-type", "content-length", "transfer-encoding", "proxy-authorization"}


def _ValidateURL(url: str) -> None:
    """Accept unambiguous HTTPS broker paths before attaching credentials."""

    if not isinstance(url, str) or not url.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError("Invalid broker URL")

    if "\\" in url or "#" in url:
        raise ValueError("Invalid broker URL")

    parts = urlsplit(url)

    if (
        parts.scheme != "https" or not parts.hostname or parts.username is not None
        or "%" in parts.netloc or parts.netloc.endswith(":") or parts.port == 0
    ):
        raise ValueError("An HTTPS endpoint without embedded credentials is required")

    if parts.path and any(
        segment in (".", "..") or not _PATH_SEGMENT.fullmatch(segment)
        for segment in parts.path.removeprefix("/").split("/")
    ):
        raise ValueError("A canonical broker path is required")


def _JSONValue(value: object) -> object:
    """Convert mappings recursively without allowing JSON to coerce non-string keys."""

    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings")

        return {key: _JSONValue(item) for key, item in value.items()}

    if isinstance(value, list):
        return [_JSONValue(item) for item in value]

    if value is None or isinstance(value, (str, bool, int, float)):
        return value

    raise TypeError("Request values must already use JSON wire types")


class _CompleteRedirect(requests.RequestException):
    """Return a complete redirect before Requests prepares Response.next despite allow_redirects=False."""


def _StopRedirect(received: requests.Response, **_options: object) -> None:
    """Leave Location untouched for the decoder without interpreting it as another request."""

    if received.is_redirect:
        raise _CompleteRedirect(response=received)


def _CaptureLegacyResponse(received: requests.Response, **_options: object) -> None:
    """Keep the original response available to the legacy retry policy even on a broken body."""

    try:
        _ = received.content
        _StopRedirect(received)

    except requests.RequestException as error:
        # A failed body read normally leaves RequestException.response empty.
        error.response = received
        received.close()

        raise


def _CompleteClientDenial(response: requests.Response) -> bool:
    """Require a complete 4xx refusal with no contradictory response fields."""

    status = response.status_code

    if (
        type(status) is not int or not 400 <= status < 500 or status in (408, 499)
        or "Content-Range" in response.headers
    ):
        return False

    try:
        body = response.content

        if not body:
            return True

        payload = ParseSuccessPayload(body, status_code=200)

    except (requests.RequestException, TransportError):
        return False

    return (
        payload.keys() <= {"code", "message", "description"}
        and type(payload.get("code", 0)) in (int, str)
        and all(isinstance(payload.get(field, ""), str) for field in ("message", "description"))
    )


class HTTPTransport:
    """Bind one endpoint and one owned session to a provider's JSON response handler."""

    def __init__(
        self,
        endpoint: str,
        *,
        decode: Callable[[requests.Response], Mapping[str, object]],
        headers: Mapping[str, str] | None = None,
        session_factory: Callable[[], requests.Session] = requests.Session,
        timeout: float = 15,
        ca_bundle: str | None = None,
        proxies: Mapping[str, str] | None = None,
    ) -> None:
        """Open a session without performing I/O or consulting ambient proxy or netrc settings."""

        if not callable(decode):
            raise TypeError("A response decoder is required")

        endpoint = endpoint.removesuffix("/")
        _ValidateURL(endpoint)

        if "?" in endpoint:
            raise ValueError("The broker endpoint cannot include a query")

        if type(timeout) not in (int, float) or timeout <= 0 or not math.isfinite(timeout):
            raise ValueError("The request timeout must be a finite positive number")

        if ca_bundle is not None and (not isinstance(ca_bundle, str) or not ca_bundle.strip()):
            raise ValueError("An explicit CA bundle must be a non-empty path")

        self._headers = {"Accept": "application/json", **(headers or {})}

        for name, value in self._headers.items():
            if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name) or not isinstance(value, str):
                raise ValueError("Invalid HTTP header")

            if name.lower() in _MANAGED_HEADERS:
                raise ValueError("The transport owns routing and body headers")

            try:
                requests.utils.check_header_validity((name, value))

            except requests.exceptions.InvalidHeader:
                raise ValueError("Invalid HTTP header") from None

        self._endpoint = endpoint
        self._timeout = timeout
        self._verify = ca_bundle if ca_bundle is not None else True
        self._proxies = dict(proxies or {})
        self._decode = decode
        self._lock = Lock()
        self._closed = False
        self._session = session_factory()
        self._session.trust_env = False

    def Request(
        self, method: str, url: str, body: Mapping[str, object] | None = None, *, timeout: float | None = None,
    ) -> Mapping[str, object]:
        """Perform one request, optionally shortening the configured socket timeout."""

        method = method.strip().upper() if isinstance(method, str) else ""

        if method not in ("GET", "POST"):
            raise ValueError("Only GET and POST are supported")

        if timeout is not None and (type(timeout) not in (int, float) or timeout <= 0 or not math.isfinite(timeout)):
            raise ValueError("The request timeout must be a finite positive number")

        _ValidateURL(url)
        target = url.partition("?")[0]

        if target != self._endpoint and not target.startswith(self._endpoint + "/"):
            raise ValueError("Request target is outside the configured broker endpoint")

        headers = self._headers.copy()
        data = None

        if method == "POST":
            if not isinstance(body, Mapping):
                raise TypeError("POST requires a JSON object")

            data = json.dumps(
                _JSONValue(body), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"

        elif body is not None:
            raise ValueError("GET requests cannot carry a body")

        response = None
        interrupted = False
        timed_out = False

        def BufferResponse(received: requests.Response, **_options: object) -> None:
            """Keep headers before Requests reads a body or prepares an unfollowed redirect."""

            nonlocal response
            response = received
            _ = received.content

        try:
            with self._lock:
                if self._closed:
                    raise RuntimeError("The broker transport is closed")

                adapter = self._session.get_adapter(url)

                if isinstance(adapter, requests.adapters.HTTPAdapter) and adapter.max_retries.total != 0:
                    raise ValueError("The HTTP adapter must not perform automatic retries")

                try:
                    # Request hooks replace session hooks. Retain the caller's handlers exactly once.
                    hooks = [BufferResponse, *self._session.hooks.get("response", ()), _StopRedirect]
                    response = self._session.request(
                        method, url, headers=headers, data=data,
                        timeout=self._timeout if timeout is None else min(self._timeout, timeout), verify=self._verify,
                        proxies=self._proxies.copy(), allow_redirects=False, hooks={"response": hooks},
                    )

                except _CompleteRedirect as redirect:
                    response = redirect.response

                except requests.RequestException as error:
                    if response is None:
                        response = error.response

                    interrupted = True
                    timed_out = isinstance(error, requests.Timeout)

            # Raise outside the handler so neither request details nor partial JSON are chained.
            if response is None:
                raise TransportError(TransportErrorKind.NETWORK, timed_out=timed_out)

            if not interrupted:
                try:
                    result = self._decode(response)

                except (requests.JSONDecodeError, json.JSONDecodeError):
                    result = None

                if 200 <= response.status_code < 300 and isinstance(result, Mapping):
                    return result

            hints = ParseRateLimitHeaders(response.headers)
            failure = ClassifyHTTPError(response.status_code, rate_limit=hints)

            if failure is not None:
                raise failure

            raise TransportError(TransportErrorKind.INVALID_PAYLOAD, status_code=response.status_code, rate_limit=hints)

        except TransportError as error:
            if (
                method == "POST" and response is not None and not interrupted
                and error.status_code == response.status_code and _CompleteClientDenial(response)
            ):
                error._complete_http_denial = True

            raise

        finally:
            if response is not None:
                response.close()

    def Post(self, url: str, body: Mapping[str, object], *, timeout: float | None = None) -> Mapping[str, object]:
        """Implement the connector's portfolio transport interface."""

        if timeout is None:
            return self.Request("POST", url, body)

        return self.Request("POST", url, body, timeout=timeout)

    def Close(self) -> None:
        """Release the session exactly once, after any in-flight send completes."""

        with self._lock:
            if not self._closed:
                self._closed = True
                self._session.close()

    def __enter__(self) -> Self:
        """Return the owned transport while it is open."""

        if self._closed:
            raise RuntimeError("The broker transport is closed")

        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        """Close the transport on both successful and exceptional exits."""

        self.Close()
