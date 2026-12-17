"""Replay T-Invest protobuf JSON without account access, network or credentials."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Empty
from threading import Barrier

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.streams import (
    CHECK_STREAM,
    SUBSCRIBE,
    Channel,
    Listen,
    StreamClosed,
    Topic,
)
from tksbrokerapi.connectors.tinvest.streams import OpenTInvestStreams

ACCOUNT = AccountRef("t-invest", Environment.SANDBOX, "fixture")
CONFIG = SessionConfig(ACCOUNT, "memory://sandbox")
METHOD = "tinkoff.public.invest.api.contract.v1."
UID_A = NativeIdentifier("instrument_uid", "A")
UID_B = NativeIdentifier("instrument_uid", "B")
BOOK = Topic(ACCOUNT, Channel.ORDER_BOOK, UID_A, depth=10)
CANDLE = Topic(ACCOUNT, Channel.CANDLE, UID_A, interval=timedelta(minutes=5))


class Recording:
    """Deliver one shared market response to all surviving callback registrations."""

    def __init__(self) -> None:
        """Initialize one explicitly scoped transport and record every command."""

        self.Config = CONFIG
        self.Channels = frozenset(Channel)
        self.starts = []
        self.pending = {}
        self.releases = []
        self.closed = 0

    def Start(self, method, request, receive, disconnected):
        """Install one registration, capturing the full submitted message."""

        index = len(self.starts)
        self.starts.append((method, request))
        self.pending[index] = (receive, disconnected)

        def Release(message):
            """Remove the registration and enqueue an unsubscribe only when needed."""

            del self.pending[index]
            self.releases.append((index, message))

        return Release

    def Market(self, message):
        """Broadcast a single frame, allowing a callback to retire itself."""

        for receive, _ in list(self.pending.values()):
            receive(message)

    def Close(self):
        """Check that the adapter released every registration before joining workers."""

        assert not self.pending, "Shutdown attempted to join a running producer"
        self.closed += 1


def _BookResult(uid, depth, status="SUCCESS"):
    """Build one result in the upstream response array."""

    return {
        "instrumentUid": uid, "depth": depth, "orderBookType": "ORDERBOOK_TYPE_ALL",
        "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
        "subscriptionStatus": f"SUBSCRIPTION_STATUS_{status}",
    }


def _Results(*rows):
    """Preserve the order and nesting of a batch acknowledgement."""

    return {"subscribeOrderBookResponse": {"orderBookSubscriptions": list(rows)}}


def test_MixedMarketResponseAndCorrectedRetry() -> None:
    """Reject both waiting readers of B without reconnecting A or cancelling other topics."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        book_b = Topic(ACCOUNT, Channel.ORDER_BOOK, UID_B, depth=50)
        first = session.Invoke(SUBSCRIBE, Listen(BOOK))
        left = session.Invoke(SUBSCRIBE, Listen(book_b))
        right = session.Invoke(SUBSCRIBE, Listen(book_b))
        assert not first.Active and not left.Active and not right.Active, "Pending feed appeared accepted"
        assert len(wire.starts) == 2, "Two views of B issued two upstream registrations"
        assert wire.starts[0] == (
            METHOD + "MarketDataStreamService.MarketDataStream",
            {"subscribeOrderBookRequest": {
                "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
                "instruments": [{"instrumentId": "A", "depth": 10, "orderBookType": "ORDERBOOK_TYPE_ALL"}],
            }},
        ), "Incorrect read-only order book registration"

        wire.Market(_Results(_BookResult("A", 10), _BookResult("B", 50, "DEPTH_IS_INVALID")))

        for listener in (left, right):
            with pytest.raises(StreamClosed, match="SUBSCRIPTION_STATUS_DEPTH_IS_INVALID"):
                listener.Read(0)

        assert first.Active and wire.releases == [(1, None)], "Rejection leaked B or unsubscribed a valid item"
        retry = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, Channel.ORDER_BOOK, UID_B, depth=20)))
        wire.Market(_Results(_BookResult("B", 20)))
        assert retry.Active and len(wire.starts) == 3, "Correcting B restarted a different subscription"
        wire.Market({"orderbook": {
            "instrumentUid": "B", "depth": 20, "orderBookType": "ORDERBOOK_TYPE_ALL",
            "isConsistent": True, "asks": [],
        }})
        assert json.loads(retry.Read(0))["asks"] == [], "Corrected B event was lost"

        with pytest.raises(Empty):
            first.Read(0)

        wire.Market({"orderbook": {
            "instrumentUid": "A", "depth": 10, "orderBookType": "ORDERBOOK_TYPE_ALL",
            "isConsistent": True, "bids": [],
        }})
        assert json.loads(first.Read(0))["bids"] == [], "A stopped on B's rejection"
        first.Close()
        request = wire.releases[-1][1]["subscribeOrderBookRequest"]
        assert request["subscriptionAction"] == "SUBSCRIPTION_ACTION_UNSUBSCRIBE", "Missing market cancellation"
        assert request["instruments"][0]["instrumentId"] == "A", "Wrong instrument detached"

    assert wire.closed == 1 and len(wire.releases) == 3, "Transport teardown was incomplete"


@pytest.mark.parametrize(("channel", "method", "field", "status"), [
    (Channel.PORTFOLIO, "PortfolioStream", "portfolio", "PORTFOLIO_SUBSCRIPTION_STATUS_SUCCESS"),
    (Channel.POSITIONS, "PositionsStream", "position", "POSITIONS_SUBSCRIPTION_STATUS_SUCCESS"),
])
def test_AccountSubscriptionBindsOneAccount(channel, method, field, status) -> None:
    """Accept only updates belonging to the configured account and subscription type."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        listener = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, channel)))
        assert wire.starts == [(METHOD + "OperationsStreamService." + method, {"accounts": ["fixture"]})], (
            "Account stream requested a broader account scope"
        )
        receive, _ = wire.pending[0]
        receive({"subscriptions": {"accounts": [{"accountId": "fixture", "subscriptionStatus": status}]}})
        update = {"accountId": "fixture", "positions": []}
        receive({field: update})
        update["accountId"] = "mutated"
        assert json.loads(listener.Read(0))["accountId"] == "fixture", "Delivery retained a mutable wire reference"
        receive({field: {"accountId": "foreign"}})
        assert listener.Failure == "invalid_stream_response", "A foreign account was not rejected"

    assert wire.releases == [(0, None)], "Account stream teardown sent a market command"


def test_CandleIntervalsAndDisconnect() -> None:
    """Do not mix intervals or recycle a retired callback after disconnect."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        minute = Topic(ACCOUNT, Channel.CANDLE, UID_A, interval=timedelta(minutes=1))
        first = session.Invoke(SUBSCRIBE, Listen(minute))
        other = session.Invoke(SUBSCRIBE, Listen(CANDLE))
        early, late = "SUBSCRIPTION_INTERVAL_ONE_MINUTE", "SUBSCRIPTION_INTERVAL_FIVE_MINUTES"
        wire.Market({"subscribeCandlesResponse": {"candlesSubscriptions": [
            {
                "instrumentUid": "A", "interval": value,
                "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
                "subscriptionStatus": "SUBSCRIPTION_STATUS_SUCCESS",
            }
            for value in (early, late)
        ]}})
        old, lost = wire.pending[0]
        wire.Market({"candle": {"instrumentUid": "A", "interval": late, "volume": "11"}})
        assert json.loads(other.Read(0))["volume"] == "11", "Candle not delivered to its matching interval"

        with pytest.raises(Empty):
            first.Read(0)

        lost()
        assert first.Failure == "disconnected" and other.Active, "A disconnect cancelled unrelated listeners"
        retry = session.Invoke(SUBSCRIBE, Listen(minute))
        old({"candle": {"instrumentUid": "A", "interval": early}})

        with pytest.raises(Empty):
            retry.Read(0)


@pytest.mark.parametrize("topic", [
    Topic(ACCOUNT, Channel.ORDER_BOOK, UID_A, depth=7),
    Topic(ACCOUNT, Channel.CANDLE, UID_A, interval=timedelta(seconds=30)),
    Topic(ACCOUNT, Channel.ORDER_BOOK, NativeIdentifier("symbol", "A"), depth=10),
    Topic(ACCOUNT, Channel.PORTFOLIO),
])
def test_UnsupportedTopicDoesNotStartTransport(topic) -> None:
    """Distinguish local adapter gaps from remote item-level refusals."""

    wire = Recording()
    wire.Channels = frozenset((Channel.ORDER_BOOK, Channel.CANDLE))

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        assert not session.Invoke(CHECK_STREAM, topic), "Advertised an unsupported stream"

        with pytest.raises(UnsupportedOperation):
            session.Invoke(SUBSCRIBE, Listen(topic))

    assert not wire.starts, "An unsupported topic reached the transport"


@pytest.mark.parametrize("frame", [
    _Results(_BookResult("A", 10), _BookResult("A", 10, "DEPTH_IS_INVALID")),
    _Results(),
    {"subscribeOrderBookResponse": {}},
    {"subscribeOrderBookResponse": {"orderBookSubscriptions": [None]}},
    {"orderbook": {
        "instrumentUid": "A", "depth": 10, "orderBookType": "ORDERBOOK_TYPE_ALL",
        "isConsistent": True, "asks": [{"accountId": "foreign"}],
    }},
    {"orderbook": {"instrumentUid": "A", "depth": 10}, "error": "private"},
    {"error": "private"},
])
def test_MalformedAcknowledgementsAndConflicts(frame) -> None:
    """Handle contradictory provider evidence without emitting it to callers."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        wire.Market(frame)
        assert handle.Failure == "invalid_stream_response", "Untrusted frame passed validation"


def test_RejectTransportScopeBeforeSending() -> None:
    """Do not reuse a transport bound to another account, environment or endpoint."""

    wire = Recording()
    wire.Config = SessionConfig(ACCOUNT, "memory://other")

    with pytest.raises(ValueError, match="does not match"):
        OpenTInvestStreams(CONFIG, lambda _: wire)

    assert not wire.starts and wire.closed == 1, "Scope validation leaked the transport or sent a message"


@pytest.mark.parametrize("channel", [Channel.PORTFOLIO, Channel.POSITIONS])
def test_AccountSubscriptionRequiresMatchingStatus(channel) -> None:
    """Keep unknown server details out of failures and never infer cross-channel success."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        for status in ("SUBSCRIPTION_STATUS_SUCCESS", "private-provider-detail", None):
            handle = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, channel)))
            wire.Market({"subscriptions": {"accounts": [{"accountId": "fixture", "subscriptionStatus": status}]}})

            with pytest.raises(StreamClosed, match="invalid_stream_response"):
                handle.Read(0)

        code = f"{channel.name}_SUBSCRIPTION_STATUS_ACCOUNT_NOT_FOUND"
        handle = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, channel)))
        wire.Market({"subscriptions": {"accounts": [{"accountId": "fixture", "subscriptionStatus": code}]}})
        assert handle.Failure == code, "Lost the documented rejection reason"


def test_IgnoreHeartbeatAndUnsubscribeAcknowledgement() -> None:
    """A ping or delayed cancellation result cannot prove subscription success."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        wire.Market({"ping": {"time": "2026-01-01T00:00:00Z"}})
        wire.Market(_Results({**_BookResult("A", 10), "subscriptionAction": "SUBSCRIPTION_ACTION_UNSUBSCRIBE"}))
        assert not handle.Active and handle.Failure is None, "A foreign reply altered the pending state"
        wire.Market(_Results(_BookResult("A", 10)))
        wire.Market({"orderbook": {"instrumentUid": "A", "depth": 10, "orderBookType": "ORDERBOOK_TYPE_DEALER"}})

        with pytest.raises(Empty):
            handle.Read(0)

        assert handle.Active, "A foreign book type displaced a valid subscription"


def test_SubscribeAcknowledgementRequiresExplicitAction() -> None:
    """Do not infer a subscription action from an omitted protobuf enum."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        row = _BookResult("A", 10)
        del row["subscriptionAction"]
        wire.Market(_Results(row))
        assert not handle.Active and handle.Failure is None, "Missing action activated the listener"
        wire.Market(_Results(_BookResult("A", 10)))
        assert handle.Active, "A corrected explicit acknowledgement was not accepted"


def test_OrderBookAcknowledgementRequiresExplicitType() -> None:
    """Do not infer the requested book type from an omitted selector."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        row = _BookResult("A", 10)
        del row["orderBookType"]
        wire.Market(_Results(row))
        assert not handle.Active and handle.Failure is None, "Missing book type activated the listener"
        wire.Market(_Results(_BookResult("A", 10)))
        assert handle.Active, "A corrected exact book selector was not accepted"


def test_RefusalAfterAcceptancePreservesUnsubscribe() -> None:
    """Retain remote cleanup when contradictory evidence follows success."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        wire.Market(_Results(_BookResult("A", 10)))
        assert handle.Active, "Initial success was not accepted"
        wire.Market(_Results(_BookResult("A", 10, "DEPTH_IS_INVALID")))
        assert handle.Failure == "SUBSCRIPTION_STATUS_DEPTH_IS_INVALID"
        request = wire.releases[0][1]["subscribeOrderBookRequest"]
        assert request["subscriptionAction"] == "SUBSCRIPTION_ACTION_UNSUBSCRIBE"


def test_ConcurrentCloseAndAcceptedRefusalReleaseOnce() -> None:
    """Preserve one unsubscribe when local closes race a later refusal."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handles = [session.Invoke(SUBSCRIBE, Listen(BOOK)) for _ in range(12)]
        receive, _ = wire.pending[0]
        wire.Market(_Results(_BookResult("A", 10)))
        barrier = Barrier(len(handles) + 1)

        def Close(handle) -> None:
            """Detach one view at the same boundary as the contradictory reply."""

            barrier.wait()
            handle.Close()

        def Refuse() -> None:
            """Deliver a refusal after the registration was already accepted."""

            barrier.wait()
            receive(_Results(_BookResult("A", 10, "DEPTH_IS_INVALID")))

        with ThreadPoolExecutor(max_workers=len(handles) + 1) as pool:
            pending = [pool.submit(Close, handle) for handle in handles]
            pending.append(pool.submit(Refuse))

            for future in pending:
                future.result(2)

        assert len(wire.releases) == 1, "Concurrent terminal paths duplicated the release"
        request = wire.releases[0][1]["subscribeOrderBookRequest"]
        assert request["subscriptionAction"] == "SUBSCRIPTION_ACTION_UNSUBSCRIBE"
        assert all(not handle.Active for handle in handles), "A listener survived the terminal race"


def test_InvalidBindingAndTransportProfile() -> None:
    """Validate the provider first and close an unusable transport exactly once."""

    wire = Recording()

    def Unexpected(_):
        """Detect provider fallback before transport construction."""

        pytest.fail("A foreign provider reached the streaming transport")

    foreign = SessionConfig(AccountRef("other", Environment.SANDBOX, "fixture"), CONFIG.endpoint)

    with pytest.raises(ValueError, match="T-Invest"):
        OpenTInvestStreams(foreign, Unexpected)

    wire.Channels = frozenset()

    with pytest.raises(ValueError, match="capabilities"):
        OpenTInvestStreams(CONFIG, lambda _: wire)

    assert wire.closed == 1, "Unsupported session leaked an opened transport"


def test_RequireCancellationOnEveryTransportRegistration() -> None:
    """Never advertise a successful subscription without a way to stop it."""

    wire = Recording()
    wire.Start = lambda *_: None

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session, pytest.raises(TypeError, match="release function"):
        session.Invoke(SUBSCRIBE, Listen(BOOK))

    assert wire.closed == 1, "The invalid transport survived session shutdown"


@pytest.mark.parametrize("channel", [Channel.PORTFOLIO, Channel.POSITIONS])
def test_RejectUnexpectedSecondAccount(channel) -> None:
    """A single-account opening cannot receive a mixed account acknowledgement."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, channel)))
        wire.Market({"subscriptions": {"accounts": [
            {"accountId": name, "subscriptionStatus": f"{channel.name}_SUBSCRIPTION_STATUS_SUCCESS"}
            for name in ("fixture", "foreign")
        ]}})
        assert handle.Failure == "invalid_stream_response", "Mixed accounts activated a single-account subscription"


@pytest.mark.parametrize("extra", [{}, {"isConsistent": False}, {"isConsistent": 1}])
def test_IncompleteBookInvalidatesOnlyItsRegistration(extra) -> None:
    """Proto3 can omit a false consistency bit. Require explicit evidence on the selected book."""

    wire = Recording()

    with OpenTInvestStreams(CONFIG, lambda _: wire) as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        deeper = session.Invoke(SUBSCRIBE, Listen(Topic(ACCOUNT, Channel.ORDER_BOOK, UID_A, depth=20)))
        wire.Market(_Results(_BookResult("A", 10), _BookResult("A", 20)))
        wire.Market({"orderbook": {
            "instrumentUid": "A", "depth": 10, "orderBookType": "ORDERBOOK_TYPE_ALL", **extra,
        }})
        assert deeper.Active and handle.Failure == "invalid_stream_response", "Incomplete book crossed scopes"
