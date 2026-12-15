"""Bind T-Invest market and account streams through an injected, scoped transport.

Messages use lowerCamelCase protobuf JSON. Only the adapter constructs subscription
requests and selects response rows. Payload bytes remain private replay evidence.
"""

import json
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from threading import Lock
from typing import Protocol

from tksbrokerapi.connectors.contract import (
    ConnectorSession,
    SessionConfig,
    _OperationBinding,
)
from tksbrokerapi.connectors.streams import Channel, Feed, OpenStreams, Topic

type Message = Mapping[str, object]
type Release = Callable[[Message | None], None]


class TInvestStreamTransport(Protocol):
    """Own the workers and report the channels available on this exact connection."""

    @property
    def Config(self) -> SessionConfig:
        """Expose the credential-free connection scope to the adapter."""

        ...

    @property
    def Channels(self) -> frozenset[Channel]:
        """Return local support for the selected environment without a network call."""

        ...

    def Start(
        self, method: str, request: Message, receive: Callable[[Message], None], disconnected: Callable[[], None],
    ) -> Release:
        """Register by protobuf method descriptor full name and return a nonblocking release.

        On a shared market connection deliver batch acknowledgements to all
        relevant registrations. Scope callbacks to the original registration.
        A release with no request retires just the local registration or
        cancels its server-side account stream. Never retry implicitly.
        """

        ...

    def Close(self) -> None:
        """Cancel idle reads and join all workers, without waiting for another frame."""

        ...


_BOOK_DEPTHS = {1, 10, 20, 30, 40, 50}
_INTERVALS = {
    timedelta(minutes=1): "SUBSCRIPTION_INTERVAL_ONE_MINUTE",
    timedelta(minutes=5): "SUBSCRIPTION_INTERVAL_FIVE_MINUTES",
    timedelta(minutes=15): "SUBSCRIPTION_INTERVAL_FIFTEEN_MINUTES",
    timedelta(hours=1): "SUBSCRIPTION_INTERVAL_ONE_HOUR",
    timedelta(days=1): "SUBSCRIPTION_INTERVAL_ONE_DAY",
}
_METHOD = "tinkoff.public.invest.api.contract.v1."
_MARKET = _METHOD + "MarketDataStreamService.MarketDataStream"
_SUBSCRIBE = "SUBSCRIPTION_ACTION_SUBSCRIBE"
_UNSUBSCRIBE = "SUBSCRIPTION_ACTION_UNSUBSCRIBE"
_REFUSALS = {
    "SUBSCRIPTION_STATUS_INSTRUMENT_NOT_FOUND",
    "SUBSCRIPTION_STATUS_SUBSCRIPTION_ACTION_IS_INVALID",
    "SUBSCRIPTION_STATUS_DEPTH_IS_INVALID",
    "SUBSCRIPTION_STATUS_INTERVAL_IS_INVALID",
    "SUBSCRIPTION_STATUS_LIMIT_IS_EXCEEDED",
    "SUBSCRIPTION_STATUS_INTERNAL_ERROR",
    "SUBSCRIPTION_STATUS_TOO_MANY_REQUESTS",
    "SUBSCRIPTION_STATUS_SUBSCRIPTION_NOT_FOUND",
    "SUBSCRIPTION_STATUS_SOURCE_IS_INVALID",
    "PORTFOLIO_SUBSCRIPTION_STATUS_ACCOUNT_NOT_FOUND",
    "PORTFOLIO_SUBSCRIPTION_STATUS_INTERNAL_ERROR",
    "POSITIONS_SUBSCRIPTION_STATUS_ACCOUNT_NOT_FOUND",
    "POSITIONS_SUBSCRIPTION_STATUS_INTERNAL_ERROR",
}


def _Supports(topic: Topic) -> bool:
    """Offer only selectors for which a response can be bound unambiguously."""

    if topic.instrument is None:
        return topic.channel in (Channel.PORTFOLIO, Channel.POSITIONS)

    if topic.instrument.namespace != "instrument_uid":
        return False

    if topic.channel is Channel.ORDER_BOOK:
        return topic.depth in _BOOK_DEPTHS

    return topic.interval in _INTERVALS


def _Scope(value: object, config: SessionConfig) -> None:
    """Refuse explicit account, provider or environment conflicts, even in nested evidence."""

    if isinstance(value, (list, tuple)):
        for item in value:
            _Scope(item, config)

    elif isinstance(value, Mapping):
        account = config.account

        if (
            value.get("accountId", account.account_id) != account.account_id
            or value.get("brokerAccountId", account.account_id) != account.account_id
            or value.get("provider", account.provider) != account.provider
            or value.get("environment", account.environment) != account.environment
            or "error" in value or "code" in value
        ):
            raise ValueError("unverified stream scope")

        for item in value.values():
            _Scope(item, config)


def _Start(config: SessionConfig, transport: TInvestStreamTransport, feed: Feed) -> Callable[[], None]:
    """Route one registration, including the per-item result of a batched market response."""

    topic = feed.topic
    account_id = config.account.account_id
    accepted = False
    receive_lock = Lock()
    release_request: Message | None = None
    request: Message

    if topic.instrument is not None:
        method = _MARKET
        success = "SUBSCRIPTION_STATUS_SUCCESS"
        instrument = {"instrumentId": topic.instrument.value}

        if topic.channel is Channel.ORDER_BOOK:
            name, data_key, items_key = "OrderBook", "orderbook", "orderBookSubscriptions"
            selectors: dict[str, object] = {"depth": topic.depth, "orderBookType": "ORDERBOOK_TYPE_ALL"}

        else:
            name, data_key, items_key = "Candles", "candle", "candlesSubscriptions"
            assert topic.interval is not None
            selectors = {"interval": _INTERVALS[topic.interval]}

        key, status_key = f"subscribe{name}Request", f"subscribe{name}Response"
        request = {key: {"subscriptionAction": _SUBSCRIBE, "instruments": [{**instrument, **selectors}]}}
        release_request = {key: {"subscriptionAction": _UNSUBSCRIBE, "instruments": [{**instrument, **selectors}]}}

    else:
        status_key, items_key = "subscriptions", "accounts"
        request = {"accounts": [account_id]}

        if topic.channel is Channel.PORTFOLIO:
            method = _METHOD + "OperationsStreamService.PortfolioStream"
            data_key, success = "portfolio", "PORTFOLIO_SUBSCRIPTION_STATUS_SUCCESS"

        else:
            method = _METHOD + "OperationsStreamService.PositionsStream"
            data_key, success = "position", "POSITIONS_SUBSCRIPTION_STATUS_SUCCESS"

    def Matches(row: object) -> bool:
        """Match both the source ID and the selected depth or interval."""

        if not isinstance(row, Mapping):
            raise TypeError("expected a stream item")

        if topic.instrument is None:
            return row.get("accountId") == account_id

        if row.get("instrumentUid") != topic.instrument.value:
            return False

        if topic.channel is Channel.CANDLE:
            return row.get("interval") == selectors["interval"] and row.get("waitingClose", False) is False

        return (
            type(row.get("depth")) is int and row["depth"] == topic.depth
            and row.get("orderBookType") == "ORDERBOOK_TYPE_ALL"
        )

    def Process(message: Message) -> None:
        """Handle a single protobuf oneof. Never propagate an untrusted provider error."""

        nonlocal accepted, release_request

        try:
            if len(message) != 1 or "error" in message or "code" in message:
                raise ValueError("ambiguous response")

            if status_key in message:
                result = message[status_key]

                if not isinstance(result, Mapping) or not isinstance(items := result.get(items_key), list):
                    raise ValueError("missing subscription results")

                if not items or (topic.instrument is None and len(items) != 1):
                    raise ValueError("unexpected subscription result count")

                _Scope({key: value for key, value in result.items() if key != items_key}, config)
                matching = [
                    row for row in items
                    if Matches(row) and (topic.instrument is None or row.get("subscriptionAction") == _SUBSCRIBE)
                ]

                if not matching and topic.instrument is not None:
                    return

                row, = matching
                _Scope(row, config)
                status = row.get("subscriptionStatus")

                if status == success:
                    accepted = True
                    feed.Accept()

                elif isinstance(status, str) and status in _REFUSALS and status.startswith(success.removesuffix("SUCCESS")):
                    # A first refusal has no remote subscription. Contradictory
                    # evidence after acceptance still requires an unsubscribe.
                    if not accepted:
                        release_request = None

                    feed.Fail(status)

                else:
                    raise ValueError("unverified subscription result")

            elif data_key in message:
                data = message[data_key]

                if Matches(data):
                    _Scope(data, config)

                    if topic.channel is Channel.ORDER_BOOK and (
                        not isinstance(data, Mapping) or data.get("isConsistent") is not True
                    ):
                        raise ValueError("incomplete order book")

                    feed.Publish(json.dumps(data, separators=(",", ":"), allow_nan=False).encode())

                elif topic.instrument is None:
                    raise ValueError("foreign account event")

        except (TypeError, ValueError, RecursionError):
            feed.Fail("invalid_stream_response")

    def Receive(message: Message) -> None:
        """Serialize stateful callbacks for this exact registration."""

        with receive_lock:
            Process(message)

    release = transport.Start(method, request, Receive, lambda: feed.Fail("disconnected"))

    if not callable(release):
        raise TypeError("stream transport must return a release function")

    return lambda: release(release_request)


def OpenTInvestStreams(
    config: SessionConfig, transport_factory: Callable[[SessionConfig], TInvestStreamTransport],
    *, operations: Iterable[_OperationBinding] = (),
) -> ConnectorSession:
    """Bind explicitly supported streams and optional synchronous reads for one session.

    The factory validates its streaming origin and credentials for the selected
    environment. It must not infer the origin from a REST URL or fall back to live.
    """

    if config.account.provider != "t-invest":
        raise ValueError("expected a T-Invest session")

    transport = transport_factory(config)

    try:
        if transport.Config != config:
            raise ValueError("stream transport does not match the session")

        channels = frozenset(transport.Channels)

        if not channels or not all(isinstance(item, Channel) for item in channels):
            raise ValueError("expected explicit T-Invest streaming capabilities")

    except BaseException:
        transport.Close()
        raise

    return OpenStreams(
        config, supports=lambda topic: topic.channel in channels and _Supports(topic),
        start=lambda feed: _Start(config, transport, feed), close=transport.Close, operations=operations,
    )
