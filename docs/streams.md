# Share read-only subscriptions

Use the [connector contract](connector-contract.md) to check one topic locally
and subscribe from an open session. Each listener owns its queue. Matching
account, environment, channel, native ID and depth or interval share one
upstream registration within that session. Two separate sessions never share.

## Read the same update in two views

This offline example uses a symbol without a FIGI. Run it with
`python -m doctest docs/streams.md`.

```pycon
>>> from tksbrokerapi.client import BrokerClient
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment, NativeIdentifier, SessionConfig
>>> from tksbrokerapi.connectors.streams import CHECK_STREAM, SUBSCRIBE, Channel, Listen, OpenStreams, Topic
>>> account = AccountRef("memory", Environment.SANDBOX, "demo")
>>> config = SessionConfig(account, "memory://demo")
>>> topic = Topic(account, Channel.ORDER_BOOK, NativeIdentifier("symbol", "DEMO"), depth=10)
>>> started, stopped = [], []
>>> def Start(feed):
...     """Record a local start and return the matching cancellation."""
...
...     started.append(feed)
...     feed.Accept()
...
...     return lambda: stopped.append(feed)
>>> def Open():
...     """Expose order books in the synthetic session."""
...
...     return OpenStreams(config, supports=lambda key: key.channel is Channel.ORDER_BOOK,
...                        start=Start, close=lambda: None)
>>> with BrokerClient(Open) as client:
...     print(client.Invoke(CHECK_STREAM, topic))
...     left = client.Invoke(SUBSCRIBE, Listen(topic, capacity=2))
...     right = client.Invoke(SUBSCRIBE, Listen(topic))
...     started[0].Publish(b"sample")
...     print(left.Read(0), right.Read(0))
...     left.Close()
...     print(len(started), len(stopped))
True
b'sample' b'sample'
1 0
>>> len(stopped)
1

```

A handle is pending until `Active` is true. Read outside `Invoke` so waiting for
an update leaves the client free for other commands. A timeout in seconds
raises `queue.Empty`. Cancellation, rejection and shutdown wake readers with
`StreamClosed`. Inspect `Failure` for the terminal reason. An overflow discards
the affected reader's backlog and closes that reader. Take a new baseline
before resubscribing. No automatic reconnect or order operation occurs.

## Connect a T-Invest transport

[OpenTInvestStreams](../tksbrokerapi/connectors/tinvest/streams.py) requires a
transport factory bound to the exact session. The factory supplies authentication,
origin validation, gRPC workers and the locally available channels. No gRPC
runtime is bundled. The adapter passes the full protobuf method descriptor
name and lowerCamelCase protobuf JSON. A frame is immutable private evidence
for a decoder. It can contain account data and does not establish a current
balance or trading permission.

- [MarketDataStream](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/marketdata.proto)
  uses an instrument UID with book depth 1, 10, 20, 30, 40 or 50, or a candle
  interval of 1, 5 or 15 minutes, one hour or one day. Deliver a batched reply
  to each affected registration. The adapter checks each result independently.
  A missing or false consistency flag invalidates the affected book.
- [PortfolioStream and PositionsStream](https://github.com/RussianInvestments/investAPI/blob/3eaf23a25f598fe483c913184acdbd9132bc68d2/src/docs/contracts/operations.proto)
  request only the bound account. An explicit scope conflict terminates that feed.
- Enqueue starts and releases without waiting for a worker. A release carrying
  an unsubscribe request removes that market topic. A release without a request
  retires a rejected registration or cancels an account stream. Never forward a
  retired callback to a replacement feed. Cancel idle reads and join workers in
  the transport's `Close` method.
