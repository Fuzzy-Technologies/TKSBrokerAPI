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

## Exchange calendars

Use `ExchangeCalendar(response, venue, zone=...)` from
[the T-Invest mapper](../tksbrokerapi/connectors/tinvest/mapping.py) on a saved
[TradingSchedules response](https://developer.tbank.ru/invest/api/instruments-service-trading-schedules).
It performs no network request. Pass the venue's known `ZoneInfo` to project each
date timestamp onto a calendar date. The default is UTC, as in `Schedule(exchange)`.
Never derive the labeled day from a session opening or the host timezone.
Pass the original aware `starts_at` and `ends_at` when saved evidence must later
be validated against an interval-scoped read. Calendars without both bounds
remain valid local models but cannot satisfy `ReadTradingSchedule(..., calendar=...)`.

For a fresh read, bind `OpenTInvestTradingSchedules(config, transport_factory)`
and pass an explicit `TradingScheduleRequest` to `ReadTradingSchedule(session,
request)`. The request carries one exchange, two timezone-aware instants and the
venue's calendar zone. The adapter normalizes the instants to UTC, sends exactly
one `InstrumentsService/TradingSchedules` call and never tries another exchange
or environment. A successful response without the requested exchange returns
`days is None`. Transport errors, explicit provider errors and incomplete or
malformed responses remain failures rather than unavailable schedules.
The returned calendar retains the same UTC-normalized bounds, so cached
evidence from another interval is rejected before any transport call.

| Observation | Result |
| --- | --- |
| Unavailable response (`None`) or missing venue | `calendar.days is None` |
| Venue returned no dates | `calendar.days == ()` |
| Date absent from the returned calendar | `calendar.On(day) is None` |
| Explicit exchange closure | `calendar.On(day).trading` is false |
| Session or phase missing a boundary | `Contains(instant)` returns `None` for that phase |

[TradingDay](../tksbrokerapi/domain/records.py) retains main hours and
separate [auction, clearing and extended phases](https://developer.tbank.ru/invest/services/instruments/methods).
`Sessions()` reports overlapping observations, including
[dealer windows](https://developer.tbank.ru/invest/intro/useful-info/weekend-trading/)
outside exchange hours. Unknown interval names survive as `EXTENSION` with
their original `source_type`. UTC boundaries include the start and exclude
the end. Reject zone-free or inexact sub-microsecond timestamps.

A calendar can carry a named holiday or a declared shortened session.
T-Invest provides hours without these labels, so both remain unknown.
Never infer order eligibility from a schedule, especially during clearing.
