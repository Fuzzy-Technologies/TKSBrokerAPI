# T-Invest observation mapping

The [mapper](../tksbrokerapi/connectors/tinvest/mapping.py) binds the connector
(#169), money (#179) and market (#253) contracts. The adapter owns the wire
field names. [Terms and status records](../tksbrokerapi/domain/records.py)
retain the source state when a new enum maps to `unknown`. An unknown side
or order status cannot authorize a reservation. The bound session determines
capabilities. No listing can grant additional operations.

Run this example with `python -m doctest docs/tinvest-mapping.md` after assembling
all three dependencies. It reads no credentials and performs no network calls.

```pycon
>>> from datetime import UTC, datetime
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import Environment, SessionConfig
>>> from tksbrokerapi.connectors.tinvest.mapping import BindTInvest
>>> from tksbrokerapi.domain.market import Custody, Listing, MarketReads, Observation
>>> adapter = BindTInvest()
>>> account = adapter.Account({"id": "test", "status": "ACCOUNT_STATUS_OPEN"}, environment=Environment.SANDBOX).account
>>> session = SessionConfig(account, "memory://example")
>>> instruments = adapter.Catalogue([
...     {"ticker": "DEMO", "classCode": "A", "uid": "a", "figi": "x", "lot": 10,
...      "minPriceIncrement": {"units": "0", "nano": 1}},
...     {"ticker": "DEMO", "classCode": "B", "uid": "b", "figi": "y"},
... ], quote_unit="RUB")
>>> terms = instruments.Resolve(ticker="DEMO", class_code="A")
>>> terms.tick.value
Decimal('1E-9')
>>> position = adapter.Position(session, {"figi": "x", "instrumentType": "share",
...     "quantity": {"units": "50", "nano": 0}}, catalogue=instruments)
>>> order = adapter.Order({"instrumentUid": "a", "orderId": "o",
...     "direction": "ORDER_DIRECTION_SELL", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"})
>>> def Observe(source, row):
...     """Represent one read from a known coherent test revision."""
...
...     return Observation(account, source, datetime(2026, 1, 1, tzinfo=UTC), (row,), revision="fixture")
>>> snapshot = MarketReads(
...     Observe("portfolio", position),
...     Observe("custody", Custody(terms.instrument, Decimal(50), Decimal(20))),
...     Observe("orders", adapter.OpenOrder(order, reserved_units=Decimal(20))),
...     Observe("listings", Listing(terms.instrument, "example", None, None)),
... ).Enrich()
>>> snapshot.holdings[0].listing.instrument.primary.value
'a'
>>> snapshot.holdings[0].unreserved_units == Decimal(30)
True
>>> trade = {"tradeId": "fill", "quantity": "10"}
>>> payment = {"units": "780", "nano": 1, "currency": "rub"}
>>> fill = adapter.Execution(order, trade, payments={("o", "fill"): payment})
>>> fill.quantity, fill.consideration.amount, fill.consideration.currency
(Decimal('-10'), Decimal('780.000000001'), 'RUB')

```

Supply one catalogue per quotation convention. Use `percent` for a percentage
quote and a currency code for a monetary tick. Specify actual booked cash for
each (order, trade) pair within the account. [OrderTrade](https://developer.tbank.ru/invest/services/orders/methods)
quantities are units. Never multiply past fills by a current lot size or assign
the entire order payment to a single fill. [Schedules](https://developer.tbank.ru/invest/api/instruments-service-trading-schedules)
expose the main session in UTC. Missing hours remain unavailable.
