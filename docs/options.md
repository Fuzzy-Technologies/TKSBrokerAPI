# Read option terms

The [connector contract](connector-contract.md) distinguishes three questions.
An `InstrumentKind.OPTION` holding identifies the asset class. A session with
`session.Supports(READ_OPTION)` can fetch one contract. Neither establishes
that a particular account can trade it. Check the exact operation even if
`Capability.INSTRUMENTS` is available. An unsupported read raises
`UnsupportedOperation` before dispatch.

## Required terms

Each successful [read](../tksbrokerapi/connectors/options.py) returns one
[OptionTerms](../tksbrokerapi/domain/options.py) in a UTC observation scoped
to the session. These fields are required for contracts supported here.

| Field        | Meaning                                                    |
| ------------ | ---------------------------------------------------------- |
| instrument   | Listing reference with a provider and native identifier    |
| underlying   | Distinct underlying reference from the same provider       |
| side         | Call or put, independent of signed exposure                |
| strike       | Positive cash strike with its own currency, as Money       |
| expires_at   | UTC expiration instant, separate from the last trading day |

Use `IsExpired(at)` with an explicit UTC instant. A contract is expired from
the exact expiration instant. A later expiration alone says nothing about
trading hours, exercise windows or permissions.

## Optional terms

Missing terms stay `None`. Require evidence for each value needed by a
calculation. For example, a known lot size cannot supply a missing multiplier.

| Field               | Meaning                                             |
| ------------------- | --------------------------------------------------- |
| multiplier          | Positive Decimal units of underlying per contract   |
| lot_size            | Positive integer contracts per lot                  |
| exercise_style      | American or European                                |
| settlement          | Physical delivery or cash settlement                |
| payment             | Premium or margin                                   |
| settlement_currency | Reported valuation currency, separate from strike   |

## Run a local read

Run `python -m doctest docs/options.md` from the checkout. This synthetic
provider has no credentials, transport or trading operations.

```pycon
>>> from datetime import UTC, datetime
>>> from tksbrokerapi.connectors.contract import (
...     AccountRef, ConnectorSession, Environment, InstrumentRef, NativeIdentifier, SessionConfig,
... )
>>> from tksbrokerapi.connectors.options import READ_OPTION, ReadOption
>>> from tksbrokerapi.domain.market import Observation
>>> from tksbrokerapi.domain.money import Money
>>> from tksbrokerapi.domain.options import OptionSide, OptionTerms
>>> account = AccountRef("memory", Environment.SANDBOX, "demo")
>>> config = SessionConfig(account, "memory://options")
>>> listing = InstrumentRef("memory", NativeIdentifier("contract", "C17"))
>>> asset = InstrumentRef("memory", NativeIdentifier("security", "S12"))
>>> expiry = datetime(2027, 3, 18, 15, 45, tzinfo=UTC)
>>> terms = OptionTerms(instrument=listing, underlying=asset, side=OptionSide.PUT,
...                     strike=Money("7.50", "EUR"), expires_at=expiry)
>>> saved = Observation(account, "fixture", datetime(2027, 3, 1, tzinfo=UTC), (terms,))
>>> with ConnectorSession(config, (READ_OPTION.Bind(lambda _: saved),)) as session:
...     if session.Supports(READ_OPTION):
...         contract, = ReadOption(session, listing).rows
...         print(contract.side, contract.multiplier, contract.IsExpired(expiry))
put None True

```

## T-Invest mapping

Pass the same injected transport factory as for the portfolio adapter to
[`OpenTInvestOptions(config, transport_factory)`](../tksbrokerapi/connectors/tinvest/options.py).
This session binds only [OptionBy](https://developer.tbank.ru/invest/api/instruments-service-option-by).
Each read uses the listing's `instrument_uid` and verifies the returned `uid`.
The only supported alias is one `position_uid`, verified against `positionUid`.
Other selectors fail locally. The underlying uses `basicAssetPositionUid`
in the position namespace. A ticker or display name cannot substitute for it.

For a T-Invest portfolio holding, preserve the provider's `positionUid` from
`position.source_id` as a position alias. Supply the resulting reference to
`ReadOption` within the same account and environment. If the returned position
identifier differs or is missing, the read fails even for a matching listing UID.

```pycon
>>> from dataclasses import replace
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import InstrumentKind, PortfolioPosition
>>> listing = InstrumentRef("t-invest", NativeIdentifier("instrument_uid", "option-A"))
>>> position = PortfolioPosition(listing, InstrumentKind.OPTION, Decimal(-10), source_id="position-A")
>>> selected = position.instrument
>>> if position.source_id is not None:
...     alias = NativeIdentifier("position_uid", position.source_id)
...     selected = replace(selected, aliases=(*selected.aliases, alias))
>>> selected.primary.value, selected.aliases[0].value
('option-A', 'position-A')

```

The [instrument schema](https://developer.tbank.ru/invest/services/instruments/methods)
supplies `direction`, `strikePrice` and `expirationDate`. Offset timestamps
normalize to UTC. Precision finer than microseconds is rejected.
`basicAssetSize` provides the multiplier and `lot` provides the lot size.
`style`, `settlementType`, `paymentType` and `settlementCurrency` map to
the remaining optional terms. Unspecified optional enums stay unknown.
An unknown enum code, invalid size, contradictory identity, partial response
or explicit provider error fails the read. Trading flags and display fields
stay outside this contract. The adapter exposes no order operations.
