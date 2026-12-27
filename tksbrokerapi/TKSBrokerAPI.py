# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""
<a href="https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md" target="_blank"><img src="https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/master/docs/media/TKSBrokerAPI-Logo-neon.png" alt="TKSBrokerAPI-Logo" width="780" /></a>

**T**echnologies · **K**nowledge · **S**cience

[![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)

For portfolio reads in 2.x, import `TInvest` from this module. See `tksbrokerapi.tinvest.TInvest` for the session lifecycle and `ReadPortfolio()`.

**TKSBrokerAPI** is the trading platform for automation and simplifying the implementation of trading scenarios,
as well as working with Tinkoff Invest API server via the REST protocol. The TKSBrokerAPI Platform may be used in two ways:
from the console, it has a rich keys and commands, or you can use it as Python module with `python import`.

TKSBrokerAPI allows you to automate routine trading operations and implement your trading scenarios, or just receive
the necessary information from the broker. It is easy enough to integrate into various CI/CD automation systems.

See also:
- [Open a brokerage account](https://www.tbank.ru/invest/account/)
- **TKSBrokerAPI Platform documentation:** https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html
- **CLI examples:** https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#usage-examples
- **Used constants are in the TKSEnums module:** https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSEnums.html
- [T-Invest API](https://developer.tbank.ru/invest/intro/intro/)
- [T-Invest REST API documentation](https://developer.tbank.ru/invest/intro/developer/protocols/restapi)
- **How to implement trading scenario in Python:** https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#module-import

[Using the TKSBrokerAPI Platform](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#module-import),
you can implement any trading scenario in Python. Many system used for making trading decisions about buying or selling
(technical analysis, neural networks, parsing reports or tracking other traders’ transactions), but you still need
to perform trading operations: place orders, open and close transactions. The `TKSBrokerAPI` module will act as an
intermediary between the code with the trading logic and services infrastructure of the Tinkoff Investments broker,
as well as handle routine tasks in your brokerage account.

<a href="https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md" target="_blank"><img src="https://github.com/Tim55667757/TKSBrokerAPI/blob/master/docs/media/TKSBrokerAPI-flow.png?raw=true" alt="TKSBrokerAPI-flow" width="780" /></a>

The scheme of trade scenario automation with TKSBrokerAPI is very simple:
1. You come up with a brilliant trading algorithm.
2. Write it down step by step in the form of some kind of plan or trading scenario.
3. Automate scenario as a Python script using TKSBrokerAPI.
4. TKSBrokerAPI takes care of all the work with the Tinkoff Investments broker infrastructure.
5. Profit!

But where to get this "brilliant trading algorithm"? The TKSBrokerAPI Platform will also help you solve the problem
of obtaining primary, "raw" data on trading instruments (shares, bonds, funds, futures and currencies) from the broker
server, for their future analysis in any analytical tool convenient for you. To do this, the methods of the TKSBrokerAPI
module provide the ability to extend and save data in classic formats: XLSX and CSV (for analysis in spreadsheet editors),
Markdown (for readability), and Pandas DataFrame (for data scientists and stock analysts).

The "raw" data can be anything that [can be obtained](https://developer.tbank.ru/invest/intro/developer/protocols/restapi) from the broker's
server. After extends, this data can be used to build, for example, a [consolidated payment calendar](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#build-a-bond-payment-calendar)
for bonds and calculate their [coupon and current yields](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#get-extended-bonds-data),
or you can generate analytics about the status of the user's portfolio and the [distribution of assets](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#get-the-current-portfolio-and-asset-allocation-statistics)
by types, companies, industries, currencies, and countries. In addition, you can download [historical data](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md#download-historical-data-in-ohlcv-candles-format)
on the prices of any instrument as OHLCV-candlesticks.

<a href="https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md" target="_blank"><img src="https://github.com/Tim55667757/TKSBrokerAPI/blob/master/docs/media/TKSBrokerAPI-extend-data-flow.png?raw=true" alt="TKSBrokerAPI-extend-data-flow" width="780" /></a>

How data is extended and used in TKSBrokerAPI Platform:
1. You request the data you need from the Tinkoff Investments broker server:
   - in this module, almost all methods return "raw" data from the server in the form of a Python dictionary.
2. Then they are processed and extended:
   - with various statistics, parameters and some analytical reports.
3. After that, the data is stored in a form suitable for further analysis:
   - most of the methods return extended data in the form of a Python dictionary or Pandas DataFrame;
   - if you launched the TKSBrokerAPI platform in the console, then the data will be saved in XLSX, CSV or Markdown formats.
4. Next, you can load the data into analytical system and use various data analysis methods to find and highlight
   dependencies, correlations, make predictions and suggest hypothesis.
5. Further, based on data analysis, you come up with the same "brilliant trading algorithm".
6. Automate the trading scenario (according to the previous scheme).
7. Profit!
"""

# Copyright (c) 2025 Gilmillin Timur Mansurovich
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


# Standard library imports:
import sys
import os
import re
import json
import traceback as tb
import threading
import unicodedata
from contextvars import ContextVar as _ContextVar
from copy import copy as _copy, deepcopy as _deepcopy
from datetime import UTC, datetime as _datetime
from typing import TextIO as _TextIO, cast
from time import sleep, monotonic
from uuid import UUID, uuid4
from argparse import Action, ArgumentError, ArgumentTypeError, Namespace
from argparse import HelpFormatter as _ArgparseHelpFormatter
from datetime import date as CalendarDate
from warnings import warn
from collections.abc import Mapping, Sequence
from functools import partial, wraps
from pathlib import Path
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from math import ulp
from importlib.metadata import version
from multiprocessing import cpu_count

# Third-party library imports:
import numpy as np
import requests
from dateutil.parser import isoparse
from dateutil.tz import datetime_ambiguous, datetime_exists, tzlocal
from mako.template import Template  # Mako Templates for Python (https://www.makotemplates.org/). Mako is a template library provides simple syntax and maximum performance.
from concurrent.futures import ThreadPoolExecutor
import pycron

# Add the current dir for the local run:
packageDir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if packageDir not in sys.path:
    sys.path.insert(0, packageDir)

# Local application imports:
from tksbrokerapi.connectors.tinvest.bond_enrichment import (
    BondTradingFlags, CheckBondSource, DecodeBondMaturity, DecodeBondMoney, EnrichBond,
)
from tksbrokerapi import _cli_status, _sandbox_cli
from tksbrokerapi._cli_status import ExitCode as _ExitCode
from tksbrokerapi.instrument_cache import InstrumentCache
from tksbrokerapi.instrument_identity import (
    BuildCatalogue as _BuildCatalogue, InstrumentSelectionError, ResolveInstrument as _ResolveInstrument,
    SharedFIGI as _SharedFIGI, TradingClass as _TradingClass,
)
from tksbrokerapi.history_chart import HistoryChart
from tksbrokerapi.account_discovery import AccountSelectionError, ResolveAccount
from tksbrokerapi.buying_power import _ClassifyExecutions, _FillBreakdown
from tksbrokerapi.configuration import _ConfiguredAccountId, _TInvestToken, _TInvestTokenError
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.accounts import DecodeAccounts
from tksbrokerapi.connectors.tinvest.reads import _SignedCount
from tksbrokerapi.connectors.tinvest.quotations import (
    DecodeMoney, DecodeMoneyRows, DecodeQuotation, EncodeOrderPrice, EncodeQuotation,
)
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.domain.money import CleanBondValue, Quotation, TickRounding, _CurrencyCode as _OrderCurrencyCode
from tksbrokerapi.execution import FillProtectionPolicy, _FillProtectionPolicy, _FillProtectionPolicyType
from tksbrokerapi.Templates import *  # Some html-templates used by reporting methods in TKSBrokerAPI Platform
from tksbrokerapi.TKSEnums import *  # A lot of constants from enums sections: https://tinkoff.github.io/investAPI/swagger-ui/
from tksbrokerapi.TradeRoutines import *  # This library contains some methods used by trade scenarios implemented with TKSBrokerAPI Platform
import tksbrokerapi.UniLogger as uLog  # Logger for TKSBrokerAPI Platform

from tksbrokerapi._version import __version__
from tksbrokerapi.domain.money import _OffTickGrid
from tksbrokerapi.projections import Projection as _Projection
from tksbrokerapi._bank_trust import BankTrustDirectory as _BankTrustDirectory
from tksbrokerapi.http_transport import _CaptureLegacyResponse, _CompleteClientDenial
from tksbrokerapi.retry import IsRetryableTransportError, MAX_RETRY_DELAY, READ_URLS, RETRYABLE_STATUSES, RetryPolicy
from tksbrokerapi.tinvest import TInvest as TInvest


from tksbrokerapi.transport_errors import ClassifyHTTPError
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    ParseSuccessPayload,
    RateLimitHeaders,
    TransportError,
    TransportErrorKind,
    _UniqueFields,
)
from tksbrokerapi._portfolio import (
    NANOS_PER_UNIT, RUBLE_FIGI, RUBLE_NAME, UNKNOWN_CURRENCY,
    _CashAmounts, _CashInstrument, _CashLotLimit, _CashNanos, _CurrencyCode, _PortfolioAllocations, _PortfolioCountry,
    _PositionLotLimit,
)


# --- Common technical parameters:

uLogger = uLog.UniLogger
uLogger.level = 10  # debug level by default for TKSBrokerAPI Platform
uLogger.handlers[0].level = 20  # info level by default for STDOUT of TKSBrokerAPI Platform

CPU_COUNT = cpu_count()  # host's real CPU count
CPU_USAGES = CPU_COUNT - 1 if CPU_COUNT > 1 else 1  # how many CPUs will be used for parallel calculations


def _PreserveSelection(method):
    """Keep temporary lookups local to a report or portfolio operation, including on failure."""

    @wraps(method)
    def Wrapped(self, *args, **kwargs):
        """Restore the selected listing and the caller's pending request."""

        missing = object()
        original = {key: vars(self).get(key, missing) for key in ("_figi", "_ticker", "_uid", "_class_code", "_selection_used", "body")}
        try:
            return method(self, *args, **kwargs)
        finally:
            for key, value in original.items():
                if value is missing:
                    vars(self).pop(key, None)
                else:
                    vars(self)[key] = value

    return Wrapped


def _BondExcelValue(column: str, value: object) -> object:
    """Give pandas explicit cell types without changing the exact SDK data."""

    if isinstance(value, Decimal):
        if not value.is_finite():
            return None

        # Preserve out-of-range observations as text instead of silently emitting infinity or zero.
        if value and not Decimal("2.2250738585072e-308") <= value.copy_abs() <= Decimal("9.99999999999999e307"):
            return str(value)

        with localcontext(rounding=ROUND_HALF_EVEN):
            return float(format(value, ".15g"))

    if column in ("issueSize", "issueSizePlan") and type(value) is int and value >= 10**15:
        return str(value)

    return value


def _BondQuoteLabel(points, nominal, *, describe: bool = False) -> str:
    """Format one percentage and its matching clean cash amount per bond."""

    try:
        quote = Quotation(str(points), "percent")

    except ValueError:
        return "N/A"

    if quote.value <= 0:
        return "N/A"

    text = format(quote.value, "f")

    if "." in text:
        text = text.rstrip("0").rstrip(".")

    label = f"{text}% of nominal price" if describe else f"{text}%"

    if nominal is not None and nominal.amount > 0:
        cash = CleanBondValue(quote, nominal)
        label += f" ({cash.amount:.2f} {cash.currency.lower()})"

    return label


def _FlagLabel(value: object) -> str:
    """Keep unknown instrument flags distinct from explicit permissions or restrictions."""

    if type(value) is not bool:
        return "N/A"

    return "Yes" if value else "No"


def _NativePrice(value: float | Decimal | int | str) -> Quotation:
    """Preserve decimal text and use the shortest round-trip text for legacy floats."""

    return Quotation(str(value) if isinstance(value, float) else value, "native")


def _IsBond(instrument: dict) -> bool:
    """Recognize the catalog section and the REST instrument type."""

    return instrument.get("type") == "Bonds" or instrument.get("instrumentType") == "bond"


_ORDER_KINDS = {
    "type": {"Bonds": "bond", "Futures": "future", "Shares": "share", "Etfs": "etf", "Currencies": "currency"},
    "instrumentType": {
        "bond": "bond", "future": "future", "futures": "future", "share": "share", "etf": "etf", "currency": "currency",
    },
    "instrumentKind": {
        "INSTRUMENT_TYPE_BOND": "bond", "INSTRUMENT_TYPE_FUTURES": "future", "INSTRUMENT_TYPE_SHARE": "share",
        "INSTRUMENT_TYPE_ETF": "etf", "INSTRUMENT_TYPE_CURRENCY": "currency",
    },
}


def _OrderKinds(instrument: dict) -> set[str | None]:
    """Normalize each supplied instrument discriminator and keep unknown values explicit."""

    kinds = set()

    for field, aliases in _ORDER_KINDS.items():
        if field in instrument:
            value = instrument[field]
            kinds.add(aliases.get(value) if type(value) is str else None)

    return kinds


def _OrderPriceClass(instrument: dict) -> str:
    """Reject disputed price units while retaining old catalogues with no discriminators."""

    kinds = _OrderKinds(instrument)
    kind = next(iter(kinds), "other")

    if kind is None or len(kinds) > 1:
        raise ValueError("Unknown or conflicting instrument metadata for order price units")

    return kind


def _StopType(value: object) -> str:
    """Keep the CLI expiry placeholder but never substitute another order for an unknown stop."""

    if value is None or (type(value) is str and value == ""):
        return "Limit"

    if type(value) is not str or value not in ("Limit", "SL", "TP"):
        raise ValueError("Invalid stop type. Specify Limit, SL or TP.")

    return value


def _OrderPrice(
    value: float | Decimal | int | str, instrument: dict, *, limit_order: bool = False,
) -> dict[str, str | int]:
    """Validate a caller-supplied price in the units of the destination RPC.

    A bond limit uses clean cash per bond. Its raw tick is in percentage
    points. Bond stops and both priced futures operations use points.
    """

    price = _NativePrice(value)
    price_class = _OrderPriceClass(instrument)

    if price.value <= 0:
        raise ValueError("order price must be positive")

    if instrument.get("minPriceIncrement") is not None:
        tick = DecodeQuotation(instrument["minPriceIncrement"], unit=price.unit)

    elif "step" in instrument:
        tick = _NativePrice(instrument["step"])

    elif price_class in ("bond", "future"):
        raise ValueError(f"{price_class} price validation requires a point tick")

    else:
        # Legacy catalogs without tick metadata can only enforce wire precision.
        tick = _NativePrice("1e-9")

    if limit_order and price_class == "bond":
        if instrument.get("nominal") is None:
            raise ValueError("bond limit price validation requires the current nominal")

        nominal = DecodeMoney(instrument["nominal"])
        currency = instrument.get("currency")

        if not isinstance(currency, str) or nominal.currency != currency.upper():
            raise ValueError("bond nominal and settlement currencies must match")

        cash_tick = CleanBondValue(Quotation(tick.value, "percent"), nominal)
        price = Quotation(price.value, cash_tick.currency)
        tick = Quotation(cash_tick.amount, cash_tick.currency)

    return EncodeOrderPrice(price, tick=tick, rounding=TickRounding.EXACT)


def _BondStopMark(instrument: dict, order: dict) -> tuple[float | str, float | None]:
    """Compare the executable book side and a reported stop in clean cash per bond.

    The legacy book labels asks as buy and bids as sell. GetStopOrders
    returns cash, while book quotes are percentages of current nominal.
    Withhold the comparison if it would require an FX rate or a missing quote.
    """

    side = {"STOP_ORDER_DIRECTION_BUY": "buy", "STOP_ORDER_DIRECTION_SELL": "sell"}.get(order["direction"])
    levels = instrument["currentPrice"].get(side) if side else None

    if not levels:
        return "N/A", None

    try:
        nominal = DecodeMoney(instrument.get("nominal"))
        target = DecodeMoney(order["stopPrice"])
        point = Quotation(str(levels[0]["price"]), "percent")
        mark = CleanBondValue(point, nominal)

    except (KeyError, TypeError, ValueError):
        return "N/A", None

    if (
        target.amount <= 0 or nominal.currency != target.currency
        or any(str(value).upper() != target.currency for value in (instrument.get("currency"), order.get("currency")))
    ):
        return "N/A", None

    # Form the ratio exactly before reducing the legacy output fields to floats.
    change = 100 * (Fraction(mark.amount) / Fraction(target.amount) - 1)

    return float(mark.amount), float(change)


def _PaymentNanos(payment: dict) -> int:
    """Reject malformed wire payments before aggregating booked cash."""

    nanos = _CashNanos(payment)

    if nanos is None:
        raise IncompleteQuery("The broker returned an invalid payment")

    return nanos


def _PostingText(nanos: int, code: str) -> str:
    """Retain all posted digits and pad only to the currency's known display scale."""

    unit = CurrencyRule(code).MinorUnit
    digits = -int(unit.as_tuple().exponent) if unit is not None else 0
    whole, fraction = format(Decimal(f"{nanos}e-9"), "+f").split(".")
    fraction = fraction.rstrip("0").ljust(digits, "0")

    return f"{whole}.{fraction}" if fraction else whole


def _OptionalQuotation(record: dict, field: str) -> Optional[float]:
    """Read an optional REST quotation, preserving the difference between missing and zero."""

    value = record.get(field)

    if value is None:
        return None

    return NanoToFloat(value.get("units", 0), value.get("nano", 0))


def _OrderTypeLabel(value: object) -> str:
    """Keep unfamiliar enum names visible without inserting arbitrary wire text into reports."""

    if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", value):
        return TKS_ORDER_TYPES.get(value, value)

    return "Unknown"


def _InitialOrderPrice(order: dict) -> tuple[float | None, str | None]:
    """Project a complete MoneyValue for display, distinguishing explicit zero from unavailable data."""

    price = order.get("initialSecurityPrice")

    try:
        money = DecodeMoney(price)

    except (TypeError, ValueError):
        return None, None

    return float(money.amount), price["currency"]


def _ActiveOrderUnits(instrument: dict, initial_currency: str | None) -> tuple[str | None, str | None]:
    """Keep MarketData and OrderState units separate, even when both carry the same currency.

    See https://developer.tbank.ru/invest/intro/developer/table_order_currency
    """

    kinds = _OrderKinds(instrument)

    if len(kinds) != 1:
        return None, None

    kind = kinds.pop()

    if kind in ("bond", "future"):
        # The provider's unit table covers GetOrderState, but omits GetOrders.
        return "points", None

    if kind == "currency":
        # A currency pair can be quoted per multiple of the base unit.
        return None, initial_currency

    if kind in ("share", "etf"):
        return _CurrencyCode(instrument.get("currency")) or None, initial_currency

    return None, None


class _ExactFIGI(str):
    """Preserve the namespace of an already selected target through legacy list APIs."""


class _ExactUID(str):
    """Keep trading UIDs distinct from FIGIs with identical text."""


def _ListingKey(row: dict) -> str:
    """Preserve the namespace when projecting a catalogue into a list of targets."""

    uid = row.get("uid") or row.get("instrumentUid")

    return _ExactUID(uid) if uid else _ExactFIGI(row["figi"])


def _PortfolioIdentity(instrument: dict) -> dict:
    """Preserve native IDs in the classic holding and active order projections."""

    return {key: instrument[field] for key, field in (("instrumentUid", "uid"), ("classCode", "classCode"))
            if instrument.get(field)}


def _InstrumentNotice(
    target: str, error: InstrumentSelectionError, *, sandbox: bool = False, catalogue: dict | None = None,
    aliases: dict[str, str] | None = None,
) -> str:
    """Display bounded public metadata and suggest only read-only quote commands."""

    def Label(value: str) -> str:
        """Allow only individual, non-option arguments in copyable commands."""

        return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@+-]{0,63}", value) else "?"

    def Name(value: str) -> str:
        """Keep provider names on one line without terminal control characters."""

        if not isinstance(value, str) or not value.isprintable():
            return "?"

        return value[:96].replace("‑", "-").replace("‐", "-")

    key = target if re.fullmatch(r"[\w.@+:-]{1,129}", target) else "?"
    if error.reason != "Ambiguous" or not error.candidates:
        return f"{error.reason} [{key}]."

    header = ("Ticker", "Class", "Currency", "FIGI", "Name")
    rows = [
        (Label(row["ticker"]), Label(row.get("classCode")), Label(row.get("currency")).upper(),
         Label(row.get("figi")), Name(row.get("name")))
        for row in error.candidates
    ]
    if catalogue and any(_SharedFIGI(catalogue, row.get("figi", "")) for row in error.candidates):
        header += ("UID",)
        rows = [(*fields, Label(row.get("uid"))) for fields, row in zip(rows, error.candidates)]

    widths = [max(map(len, column)) for column in zip(header, *rows)]
    kind = "FIGI" if all(row.get("figi") == key for row in error.candidates) else "ticker"
    lines = [f"Ambiguous {kind} [{key}]. Found {len(rows)} matching instruments.", ""]
    for fields in (header, tuple("-" * width for width in widths), *rows):
        lines.append("  " + "  ".join(value.ljust(width) for value, width in zip(fields, widths)).rstrip())

    prefix = "tksbrokerapi --sandbox" if sandbox else "tksbrokerapi"

    def UniquePair(ticker: str, board: str, row: dict) -> bool:
        """A literal ticker and its alias can still collide on a single board."""

        if not catalogue or "?" in (ticker, board):
            return False

        try:
            resolved = _ResolveInstrument(catalogue, ticker=f"{ticker}:{board}", aliases=aliases)

        except InstrumentSelectionError:
            return False

        return all(resolved.get(field) == row.get(field) for field in ("figi", "uid", "ticker", "classCode"))

    examples = []
    for (ticker, board, _, figi, *_), row in zip(rows, error.candidates):
        if UniquePair(ticker, board, row):
            if not examples:
                examples.append(f"--ticker {ticker} --class-code {board}")
            examples.append(f"-t {ticker}:{board}")

        if figi != "?" and catalogue and not _SharedFIGI(catalogue, figi):
            examples.append(f"--figi {figi}")

        elif (uid := Label(row.get("uid"))) != "?":
            examples.append(f"--uid {uid}")

    lines.extend(("", "Use --uid or narrow the selection with --class-code. Use --figi only if unique."))
    if examples:
        lines.append("Quote examples:")
        lines.extend(f"  {prefix} {selector} --price" for selector in examples)

    return "\n".join(lines)


class InvalidSearchPattern(ValueError):
    """An instrument search pattern could not be compiled as a regular expression."""


class _InvalidSearchOptions(ValueError):
    """A search command supplied incompatible or unsupported query arguments."""


def _CompileInstrumentSearch(pattern: str) -> re.Pattern[str]:
    """Preserve regex matching without exposing the source pattern in a compiler error."""

    compiled: re.Pattern[str] | None = None

    if isinstance(pattern, str):
        try:
            compiled = re.compile(pattern, re.IGNORECASE)

        except (re.PatternError, OverflowError, RecursionError):
            compiled = None

    if compiled is None:
        raise InvalidSearchPattern("Invalid instrument search regular expression")

    return compiled


class UnresolvedOrder(RuntimeError):
    """The broker has not confirmed the outcome of an earlier order request."""


def _OrderUnconfirmed(receipt: dict, id_field: str) -> bool:
    """Identify missing or negative acknowledgements independently of earlier CLI failures."""

    return (
        not isinstance(receipt, dict) or "code" in receipt or "error" in receipt or id_field not in receipt
        or receipt.get("executionReportStatus") in (
            "EXECUTION_REPORT_STATUS_REJECTED", "EXECUTION_REPORT_STATUS_CANCELLED",
        )
    )


def _StopDeclined(receipt: dict) -> bool:
    """Recognize only an unambiguous INVALID_ARGUMENT refusal without any order evidence."""

    return (
        isinstance(receipt, dict) and receipt.keys() == {"code", "message"}
        and type(receipt["code"]) is int and receipt["code"] == 3
        and isinstance(receipt["message"], str) and bool(receipt["message"].strip())
    )


def _OrderLotsMatch(receipt: dict, quantity: str | None = None, *, stop: bool = False) -> bool:
    """Check execution evidence against the submitted quantity or a read-only order state."""

    status = receipt.get("executionReportStatus", "EXECUTION_REPORT_STATUS_NEW" if stop else None)
    requested = receipt.get("lotsRequested", quantity)
    executed = receipt.get("lotsExecuted", 0)
    counts = (executed, requested) if quantity is not None or "lotsRequested" in receipt else (executed,)

    for count in counts:
        if isinstance(count, str) and re.fullmatch(r"[0-9]{1,19}", count):
            count = int(count)

        if type(count) is not int or not 0 <= count < 2**63:
            return False

    if quantity is not None and str(requested) != quantity:
        return False

    total = int(requested) if requested is not None else None
    filled = int(executed)

    if total == 0 or (stop and status != "EXECUTION_REPORT_STATUS_NEW"):
        return False

    # Preserve the acknowledgement separately from the evidence needed to size a stop.
    if quantity is not None and "lotsExecuted" not in receipt and status in (
        "EXECUTION_REPORT_STATUS_FILL", "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
    ):
        return True

    return (
        (status in ("EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_REJECTED") and filled == 0)
        or (status == "EXECUTION_REPORT_STATUS_FILL" and filled > 0 and total in (None, filled))
        or (status == "EXECUTION_REPORT_STATUS_PARTIALLYFILL" and total is not None and 0 < filled < total)
        or (status == "EXECUTION_REPORT_STATUS_CANCELLED" and (total is None or filled < total))
    )


def _OrderStateStagesMatch(row: dict, *, request_id: str = "") -> bool:
    """Compare optional OrderState stages to lotsExecuted in lots, independent of the instrument lot size."""

    stages = row.get("stages", [])
    request_id = row.get("orderRequestId", request_id)

    if type(request_id) is not str or request_id.strip() != request_id:
        return False

    if not isinstance(stages, list) or any(field in row for field in ("executions", "orderTrades", "trades")):
        return False

    if not stages:
        return True

    if not all(isinstance(stage, dict) for stage in stages):
        return False

    try:
        executions = tuple((stage.get("tradeId"), _SignedCount(stage, "quantity")) for stage in stages)

    except ValueError:
        return False

    status, _ = _ClassifyExecutions(
        executions, int(row.get("lotsExecuted", 0)), order_id=row["orderId"], request_ids={request_id},
    )

    return status is _FillBreakdown.COMPLETE


def _PendingReservation(order: dict) -> tuple[dict, int | None]:
    """Keep the original order intact and expose remaining lots only for consistent active evidence."""

    figi = order.get("figi")

    if type(figi) is not str or not figi or figi.strip() != figi:
        raise UnresolvedOrder("Missing or invalid active order FIGI. Refresh reservations before closing.")

    row = order.copy()
    direction = row.get("direction")
    status = row.get("executionReportStatus")

    if direction not in ("ORDER_DIRECTION_BUY", "ORDER_DIRECTION_SELL"):
        row["direction"] = "ORDER_DIRECTION_UNSPECIFIED"

    if type(status) is not str or status not in TKS_ORDER_STATES:
        row["executionReportStatus"] = "EXECUTION_REPORT_STATUS_UNSPECIFIED"

    if (
        status not in ("EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_PARTIALLYFILL")
        or "lotsRequested" not in row or not _OrderLotsMatch(row) or not _OrderStateStagesMatch(row)
    ):
        row["lotsRequested"] = row["lotsExecuted"] = "N/A"

        return row, None

    # A NEW protobuf row can omit its zero fill. A partial fill requires a positive count.
    row.setdefault("lotsExecuted", "0")

    if row["direction"] == "ORDER_DIRECTION_UNSPECIFIED":
        return row, None

    return row, int(row["lotsRequested"]) - int(row["lotsExecuted"])


def _OrderRecordMatches(receipt: object, account_id: str) -> bool:
    """Reject errors, partial evidence and conflicting accounts, including individual rows."""

    return (
        isinstance(receipt, dict) and "code" not in receipt and "error" not in receipt
        and not _PartialReport(receipt)
        and receipt.get("accountId", account_id) == account_id and receipt.get("brokerAccountId", account_id) == account_id
    )


def _ValidFillBoard(row: dict) -> bool:
    """Distinguish an omitted trading board from an explicit malformed one."""

    board = row.get("classCode")
    return "classCode" not in row or (
        type(board) is str and bool(board) and board.isprintable() and board.strip() == board
    )


_FUTURES_POINT_RECEIPT_FIELDS = ("initialOrderPrice", "initialSecurityPrice", "totalOrderAmount")
_ORDER_RECEIPT_MONEY_FIELDS = ("executedOrderPrice", "initialCommission", "executedCommission", "aciValue")
_BOND_STATE_POINT_FIELDS = ("initialSecurityPrice", "averagePositionPrice")


def _SandboxFuturesPointReceiptMatches(receipt: dict, request: dict, filled: int, instrument: dict) -> bool:
    """Validate the sandbox's point-price exception without creating a pseudo-currency.

    T-Invest sandbox PostOrder can label three one-contract futures price fields with the
    literal ``pt.``. They remain quotations in points; executed money and every other
    MoneyValue stay on the strict currency path.
    """

    if (
        filled != 1
        or request.get("quantity") != "1"
        or request.get("orderType") != "ORDER_TYPE_LIMIT"
        or request.get("priceType") != "PRICE_TYPE_POINT"
        or receipt.get("priceType", request["priceType"]) != request["priceType"]
        or _OrderKinds(instrument) != {"future"}
        or request.get("direction") not in ("ORDER_DIRECTION_BUY", "ORDER_DIRECTION_SELL")
        or "initialOrderPricePt" not in receipt
        or not _OrderRecordMatches(receipt["initialOrderPricePt"], request["accountId"])
        or "currency" in receipt["initialOrderPricePt"]
        or "executedOrderPrice" not in receipt
        or "stages" in receipt
    ):
        return False

    try:
        submitted = DecodeQuotation(request["price"], unit="points")
        echoed = DecodeQuotation(receipt["initialOrderPricePt"], unit="points")
        executed = DecodeMoney(receipt["executedOrderPrice"])
        point_prices = tuple(
            DecodeQuotation(receipt[field], unit="points")
            for field in _FUTURES_POINT_RECEIPT_FIELDS
            if (
                field in receipt
                and _OrderRecordMatches(receipt[field], request["accountId"])
                and receipt[field].get("currency") == "pt."
            )
        )

        _OrderPrice(submitted.value, instrument, limit_order=True)
        for price in point_prices:
            _OrderPrice(price.value, instrument, limit_order=True)

    except (KeyError, TypeError, ValueError):
        return False

    if (
        len(point_prices) != len(_FUTURES_POINT_RECEIPT_FIELDS)
        or echoed.value != submitted.value
        or len({price.value for price in point_prices}) != 1
        or executed.currency != _OrderCurrencyCode(instrument.get("currency"))
        or executed.amount <= 0
    ):
        return False

    fill = point_prices[0].value
    direction = request["direction"]

    return (
        direction == "ORDER_DIRECTION_BUY" and fill <= submitted.value
        or direction == "ORDER_DIRECTION_SELL" and fill >= submitted.value
    )


def _OrderFillBreakdown(
    receipt: dict, request: dict, filled: int, instrument: dict, *,
    allow_sandbox_futures_points: bool = False, order_state: bool = False,
) -> _FillBreakdown:
    """Validate supplied amounts and stages independently of the acknowledged lot count."""

    if not _ValidFillBoard(receipt) or any(field in receipt for field in ("executions", "trades", "orderTrades")):
        return _FillBreakdown.INVALID

    currency = instrument.get("currency")

    try:
        if "currency" in receipt and _OrderCurrencyCode(receipt["currency"]) != _OrderCurrencyCode(currency):
            return _FillBreakdown.INVALID

        has_point_marker = any(
            isinstance(receipt.get(field), dict) and receipt[field].get("currency") == "pt."
            for field in _FUTURES_POINT_RECEIPT_FIELDS
        )

        if any(
            isinstance(value, dict) and value.get("currency") == "pt."
            for field, value in receipt.items()
            if field not in _FUTURES_POINT_RECEIPT_FIELDS
        ):
            return _FillBreakdown.INVALID

        if has_point_marker and not (
            allow_sandbox_futures_points
            and _SandboxFuturesPointReceiptMatches(receipt, request, filled, instrument)
        ):
            return _FillBreakdown.INVALID

        money_fields = _ORDER_RECEIPT_MONEY_FIELDS

        if not has_point_marker:
            money_fields += _FUTURES_POINT_RECEIPT_FIELDS

        if order_state:
            money_fields += ("averagePositionPrice", "serviceCommission")

        point_fields = _BOND_STATE_POINT_FIELDS if order_state and _IsBond(instrument) else ()

        for field in money_fields:
            if field not in receipt:
                continue

            price = receipt[field]

            if not _OrderRecordMatches(price, request["accountId"]):
                return _FillBreakdown.INVALID

            money = DecodeMoney(price)

            if (
                (not has_point_marker or field == "executedOrderPrice")
                and field not in point_fields and money.currency != _OrderCurrencyCode(currency)
            ):
                return _FillBreakdown.INVALID

        if "initialOrderPricePt" in receipt:
            price = receipt["initialOrderPricePt"]

            if not _OrderRecordMatches(price, request["accountId"]) or "currency" in price:
                return _FillBreakdown.INVALID

            DecodeQuotation(price, unit="points")

    except (TypeError, ValueError):
        return _FillBreakdown.INVALID

    if "stages" not in receipt or (order_state and receipt["stages"] == []):
        return _FillBreakdown.MISSING

    stages = receipt["stages"]

    if not isinstance(stages, list) or not stages:
        return _FillBreakdown.INVALID

    executions = []
    board = receipt.get("classCode", instrument.get("classCode") or None)

    for stage in stages:
        if (
            not _OrderRecordMatches(stage, request["accountId"])
            or stage.get("orderId", receipt["orderId"]) != receipt["orderId"]
            or stage.get("orderRequestId", request["orderId"]) != request["orderId"]
            or stage.get("direction", request["direction"]) != request["direction"]
            or not _OrderInstrumentMatches(stage, instrument)
        ):
            return _FillBreakdown.INVALID

        # Legacy catalogues may omit the board. The receipt and all stages must still agree.
        if "classCode" in stage:
            if not _ValidFillBoard(stage) or (board is not None and stage["classCode"] != board):
                return _FillBreakdown.INVALID

            board = stage["classCode"]

        quantity = stage.get("quantity")

        if isinstance(quantity, str) and re.fullmatch(r"[0-9]{1,19}", quantity):
            quantity = int(quantity)

        if "lots" in stage and (type(stage["lots"]) not in (int, str) or str(stage["lots"]) != str(quantity)):
            return _FillBreakdown.INVALID

        if "price" in stage:
            try:
                if not _OrderRecordMatches(stage["price"], request["accountId"]):
                    return _FillBreakdown.INVALID

                price_value = DecodeMoney(stage["price"])

                # Only a bond stage uses points rather than the settlement currency.
                if not _IsBond(instrument) and price_value.currency != _OrderCurrencyCode(currency):
                    return _FillBreakdown.INVALID

            except (TypeError, ValueError):
                return _FillBreakdown.INVALID

        executions.append((stage.get("tradeId"), quantity))

    breakdown, _ = _ClassifyExecutions(
        tuple(executions), filled, order_id=receipt["orderId"], request_ids={request["orderId"]},
    )

    return breakdown


def _OrderInstrumentMatches(receipt: dict, instrument: dict) -> bool:
    """Match every instrument identity supplied by the provider against the pinned catalogue row."""

    figi, uid = instrument.get("figi", ""), instrument.get("uid")
    currency = instrument.get("currency")
    # Execution amounts are checked separately after preserving an acknowledged fill.
    if (currency and receipt.get("priceCurrency") and instrument.get("type") in ("Shares", "Etfs", "Currencies")
            and str(receipt["priceCurrency"]).lower() != currency.lower()):
        return False

    return (
        receipt.get("figi", figi) == figi
        and all(
            receipt[field] == instrument[field]
            for field in ("ticker", "classCode") if field in receipt and instrument.get(field)
        )
        and all(bool(uid) and receipt[key] == uid for key in ("instrumentUid", "uid") if key in receipt)
        and ("instrumentId" not in receipt or receipt["instrumentId"] == figi
             or bool(uid) and receipt["instrumentId"] == uid)
    )


class _OrderUnavailable(ValueError):
    """Identify a catalogue refusal without exposing instrument or account data."""

    def __init__(self, operation: str, order_type: str, flag: str) -> None:
        """Keep the original Python diagnostic and a safe direction for the CLI."""

        super().__init__(f"{operation} {order_type} order unavailable because {flag} is false.")
        self.side = "BUY" if operation == "Buy" else "SELL"


class _UnavailableLot(ValueError):
    """The selected listing has no verified lot size for placing an order."""


class _OrderScopeChanged(ValueError):
    """The command's active account or endpoint changed before a remaining order action."""


def _CancellationConfirmed(receipt: dict) -> bool:
    """Check the timestamp after the caller has validated the account scope."""

    if not isinstance(receipt, dict) or "code" in receipt or "error" in receipt:
        return False

    timestamp = receipt.get("time")

    if not isinstance(timestamp, str):
        return False

    try:
        return datetime.fromisoformat(timestamp).utcoffset() is not None

    except ValueError:
        return False


def _CancellationMatches(receipt: dict, account_id: str, field: str, order_id: str) -> bool:
    """Require a timestamp and reject any conflicting account, order or stop identifier."""

    other = "stopOrderId" if field == "orderId" else "orderId"

    return (
        _OrderRecordMatches(receipt, account_id) and _CancellationConfirmed(receipt)
        and other not in receipt and receipt.get(field, order_id) == order_id
    )


_PIN_ORDER_BOOK = _ContextVar("pin_order_book", default=False)
_CLOSE_BATCH_FILL: _ContextVar[tuple["TinkoffBrokerServer", bool] | None] = _ContextVar("close_batch_fill", default=None)


def _CustodyCounts(row: dict, account_id: str) -> tuple[str, int | None, int]:
    """Accept only exact signed balances and nonnegative reservations from this account."""

    if not _OrderRecordMatches(row, account_id):
        raise UnresolvedOrder("Invalid custody record. Refresh reservations before closing.")

    figi = row.get("figi")
    uid = row.get("instrumentUid", figi)

    if (
        any(type(key) is not str or not key or key.strip() != key for key in (figi, uid))
        or type(row.get("exchangeBlocked", False)) is not bool
    ):
        raise UnresolvedOrder("Invalid custody identity or exchange block.")

    try:
        balance = _SignedCount(row, "balance")
        blocked = _SignedCount(row, "blocked") if "blocked" in row else 0

    except ValueError:
        raise UnresolvedOrder("Invalid custody quantity.") from None

    if blocked is None or blocked < 0 or ("balance" in row and balance is None):
        raise UnresolvedOrder("Invalid custody quantity.")

    return figi, balance, blocked


def _ActiveOrders(receipt: dict, field: str, identifier: str, account_id: str) -> list:
    """Validate all rows before a close. An empty protobuf object can omit the repeated field."""

    if (
        not _OrderRecordMatches(receipt, account_id)
        or any(receipt.get(key, "") != "" for key in ("nextPageToken", "nextCursor"))
        or (receipt and field not in receipt) or not isinstance(receipt.get(field, []), list)
    ):
        raise UnresolvedOrder("Incomplete active order list. Refresh reservations before closing.")

    orders = receipt.get(field, [])
    seen = set()

    for order in orders:
        key = order.get(identifier) if isinstance(order, dict) else None

        if (
            not isinstance(key, str) or not key or key.strip() != key
            or key in seen or not _OrderRecordMatches(order, account_id)
        ):
            raise UnresolvedOrder("Invalid or repeated active order identity. Refresh reservations before closing.")

        seen.add(key)

    return orders


def _StopExpiry(value: str | None) -> str:
    """Require one unambiguous future local instant or a good-till-cancel instruction."""

    if value is None or value in ("", "Undefined"):
        return ""

    if not isinstance(value, str):
        raise ValueError("invalid stop expiration")

    try:
        local = datetime.strptime(value, TKS_PRINT_DATE_TIME_FORMAT).replace(tzinfo=tzlocal())

        if not datetime_exists(local) or datetime_ambiguous(local):
            raise ValueError("ambiguous or missing local time")

        instant = local.astimezone(tzutc())

    except (ValueError, OverflowError, OSError):
        raise ValueError("invalid stop expiration") from None

    if instant <= datetime.now(tzutc()):
        raise ValueError("stop expiration must be in the future")

    return instant.strftime(TKS_DATE_TIME_FORMAT_EXT)


def _RequireLots(lots: object, *, warn: bool = True) -> int:
    """Reject invalid broker int64 sizes without rounding, coercion or a fallback order."""

    if type(lots) is not int or not 1 <= lots <= 2**63 - 1:
        message = "Invalid lots. Supply a positive integer within the signed 64-bit range."

        if warn:
            uLogger.warning(message)

        raise ValueError(message)

    return lots


_LOT_SIZE_NOTICE = "The selected instrument has no verified positive lot size. Check its current trading terms."
_API_TRADE_FLAG = "apiTradeAvailableFlag"
_ORDER_SIDE_AVAILABILITY = {"Buy": "buyAvailableFlag", "Sell": "sellAvailableFlag"}
_ORDER_TYPE_AVAILABILITY = {"Market": "marketOrderAvailableFlag", "Limit": "limitOrderAvailableFlag"}
_ORDER_AVAILABILITY_FLAGS = (_API_TRADE_FLAG, *_ORDER_SIDE_AVAILABILITY.values(), *_ORDER_TYPE_AVAILABILITY.values())


def _RequireOrderFIGI(figi: object) -> None:
    """Reject visibly malformed identifiers while preserving their wire case and length."""

    if not isinstance(figi, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", figi):
        raise ValueError("Invalid FIGI for order submission.")


def _RequireOrderLot(instrument: dict) -> None:
    """Require a positive lot size even when trading flags allow the order."""

    lot = instrument.get("lot")
    if type(lot) is not int or lot <= 0:
        raise _UnavailableLot(_LOT_SIZE_NOTICE)


def _RequireOrderAvailability(instrument: dict, operation: str, order_type: str) -> None:
    """Apply explicit catalogue restrictions for the actual order side and type."""

    flags = (_API_TRADE_FLAG, _ORDER_SIDE_AVAILABILITY[operation], _ORDER_TYPE_AVAILABILITY.get(order_type))

    for flag in _ORDER_AVAILABILITY_FLAGS:
        if flag in instrument:
            allowed = instrument[flag]

            if type(allowed) is not bool:
                raise ValueError(f"Invalid order availability in {flag}. Expected a Boolean.")

            if flag in flags and not allowed:
                raise _OrderUnavailable(operation, order_type, flag)


def _ValidateRequestId(request_id: str) -> None:
    """Accept only a canonical UUID so the persisted key and wire value always match."""

    if not isinstance(request_id, str) or str(UUID(request_id)) != request_id:
        raise ValueError("A canonical order request UUID is required")


def _PriceText(value, minimum: int = 2) -> str:
    """Format prices without grouping or exponents, retaining exact wire and decimal values.

    Report prices show at least two decimal places. Candle prices keep at least
    one place for existing CSV readers. Remove binary noise only within one
    floating-point step of a broker quotation in billionths.
    """

    if value is None:
        return "N/A"

    if isinstance(value, dict):
        nanounits = int(value["units"]) * 1_000_000_000 + int(value["nano"])
        number = Decimal(f"{nanounits}e-9")

    elif isinstance(value, (float, np.floating)):
        price = float(value)
        nearest_quote = round(price, 9)
        number = Decimal(str(nearest_quote if abs(price - nearest_quote) <= ulp(price) else value))

    else:
        number = Decimal(str(value))

    if not number.is_finite():
        return "N/A"

    whole, _, fraction = format(number if number else Decimal(0), "f").partition(".")
    fraction = fraction.rstrip("0").ljust(minimum, "0")

    return f"{whole}.{fraction}" if fraction else whole


def _DiagnosticMethod(method: str) -> str:
    """Log known RPC names only. Custom endpoint paths may contain credentials."""

    return method if type(method) is str and (method in TKS_METHOD_LIMITS or method in TKS_INSTRUMENTS) else "custom endpoint"


class RateLimiter:
    """Coordinate fixed per-method request windows across callers of one client."""

    def __init__(self, methodLimits: dict[str, int]):
        """
        Initialize RateLimiter with given method limits (requests per minute).

        :param methodLimits: dict[str, int] with per-method RPM limits.
        """
        self.methodLimits = methodLimits
        """Per-method RPM limits."""

        self.counters: defaultdict[str, int] = defaultdict(int)
        """Number of requests sent per method in the current window."""

        self.timestamps: defaultdict[str, float] = defaultdict(float)
        """Timestamp (monotonic) of the start of current window per method."""

        self.events: defaultdict[str, threading.Event] = defaultdict(threading.Event)
        """Retained for clients inspecting the legacy limiter state."""

        self._window_lock = threading.Lock()
        self._blocked_until: dict[str, float] = {}

        self.moreDebug = False
        """Enables more debug information in this class. `False` by default."""

    def _ServerDelay(self, method_name: str, now: float) -> float:
        """Consume a completed cooldown exactly once while holding the window lock."""

        deadline = self._blocked_until.get(method_name)

        if deadline is None:
            return 0.0

        if deadline > now:
            return deadline - now

        del self._blocked_until[method_name]
        self.timestamps[method_name] = now
        self.counters[method_name] = 0

        return 0.0

    def CheckRateLimit(self, methodName: str) -> None:
        """Reserve one slot atomically, rechecking after any local or server wait."""

        limit = self.methodLimits.get(methodName, self.methodLimits["default"])

        if type(limit) is not int or limit <= 0:
            raise ValueError("Requests per minute must be a positive integer")

        while True:
            with self._window_lock:
                now = monotonic()
                delay = self._ServerDelay(methodName, now)

                if not delay:
                    start = self.timestamps.get(methodName)

                    # Looking up a public defaultdict entry before first use inserts zero.
                    if not self.counters.get(methodName) or start is None or now >= start + 60:
                        self.timestamps[methodName] = now
                        self.counters[methodName] = 0

                    if self.counters[methodName] < limit:
                        self.counters[methodName] += 1

                        return

                    delay = self.timestamps[methodName] + 60 - now

            if self.moreDebug:
                uLogger.debug(f"[RateLimiter] Waiting {delay:.2f}s for method='{_DiagnosticMethod(methodName)}'.")

            sleep(delay)

    def HandleServerRateLimit(self, methodName: str, waitTime: int) -> None:
        """Share the longest server cooldown without holding a lock across sleep."""

        if type(waitTime) is not int or not 0 <= waitTime <= threading.TIMEOUT_MAX:
            raise ValueError("Server delay must be a nonnegative integer within the supported timeout")

        with self._window_lock:
            deadline = monotonic() + waitTime
            self._blocked_until[methodName] = max(deadline, self._blocked_until.get(methodName, deadline))

        while True:
            with self._window_lock:
                delay = self._ServerDelay(methodName, monotonic())

            if not delay:
                return

            sleep(delay)


def _ReportError(method: str, payload: dict) -> RuntimeError:
    """Describe a failed report without copying untrusted broker fields into an exception."""

    if payload.get("code") == 16:
        reason = "Authentication token is missing or invalid" if method == "GetAccounts" else "invalid token"

    else:
        reason = "broker request failed or returned incomplete data"

    return RuntimeError(f"{method}: {reason}")


class TinkoffBrokerServer:
    """
    This class implements methods to work with Tinkoff broker server.

    Examples to work with API: https://tinkoff.github.io/investAPI/swagger-ui/

    About `token`: https://developer.tbank.ru/invest/intro/intro/token
    """

    _cli_writes: _cli_status.WriteEvidence | None = None
    _cli_explicit_close = False
    _strict_order_receipts = False
    _instrument_cache = None
    _selection_used = False
    _uid = ""
    _class_code = ""
    _incomplete_schedules: tuple[str, ...] = ()
    _invalid_books: tuple[str, ...] = ()
    instrumentIssues: tuple[str, ...] = ()
    """Diagnostics for targets omitted from the latest multi-instrument lookup."""
    _order_submission_failed = False
    _fill_protection_policy = FillProtectionPolicy.PROTECT_THEN_PAUSE
    _trade_paused = False

    def __init__(self, token: str | None = None, accountId: str = None, useCache: bool = True, defaultCache: Optional[str] = None,
                 moreDebug: bool = False, *, sandbox: bool = False, environ: Mapping[str, str] | None = None,
                 fill_protection_policy: _FillProtectionPolicyType | str = FillProtectionPolicy.PROTECT_THEN_PAUSE) -> None:
        """
        Main class init.

        :param token: Explicit bearer token. Omit it or use `None` to read only `TKS_SANDBOX_TOKEN` in the
                      sandbox or `TKS_API_TOKEN` in live mode.
        :param environ: Optional replacement for the process environment when resolving the token and account ID.
        :param accountId: string with numeric user account ID in Tinkoff Broker. It can be found in broker's reports.
                          Also, this variable can be set from environment variable `TKS_ACCOUNT_ID`.
        :param useCache: reuse today's instrument catalogue by default. Set `False` to request a refresh at startup.
        :param defaultCache: instrument cache path. Defaults to `dump.json` in production and `dump.sandbox.json` in the sandbox.
                             Use a dedicated cache path per environment.
        :param sandbox: use the T-Invest sandbox for every request, including initial instrument downloads.
        :param fill_protection_policy: allow one validated stop on an aggregate-only market fill, or use strict_halt.
        :param moreDebug: if `True`, enables detailed debug-level logging for API requests, data processing,
                          history segmentation, and other internal stages. Useful for development and diagnostics.
                          `False` by default.
        """

        self._fill_protection_policy = _FillProtectionPolicy(fill_protection_policy)
        self._acknowledged_order_ids: set[str] = set()
        self._cli_writes = _cli_status.STARTING_CLIENT.get()
        self.token = _TInvestToken(sandbox, token, environ).Value()
        self.moreDebug = moreDebug
        """Enables more debug information in this class, such as net request and response headers in all methods. `False` by default."""

        self.rateLimiter = RateLimiter(methodLimits=TKS_METHOD_LIMITS)  # init RateLimiter object to work with `TKS_METHOD_LIMITS`
        """RateLimiter object to work with given method limits (requests per minute) from `TKS_METHOD_LIMITS`."""

        self._cooldown_lock = threading.Lock()
        self._cooldowns: dict[str, tuple[float, RateLimitHeaders]] = {}

        if accountId is None or not accountId:
            self.accountId = _ConfiguredAccountId(os.environ if environ is None else environ)

            if self.accountId is None:
                uLogger.debug("⚠️ `--account-id` key or environment variable `TKS_ACCOUNT_ID` is not defined. Some operations may be unavailable (overview, trading, etc).")

            elif self.moreDebug:
                uLogger.debug("Account configured from environment variable `TKS_ACCOUNT_ID`")

        else:
            self.accountId = accountId  # highly priority than environment variable 'TKS_ACCOUNT_ID'
            if self.moreDebug:
                uLogger.debug("Account configured from class variable `accountId`")

        self.version = __version__
        """Current TKSBrokerAPI Platform version: major.minor, but the build number define at the build-server only.

        Latest version: https://pypi.org/project/tksbrokerapi/
        """

        self._tag = ""
        """Identification TKSBrokerAPI tag in log messages to simplify debugging when platform instances runs in parallel mode. Default: `""` (empty string)."""

        self._precision = 4  # precision, signs after comma, e.g. 2 for instruments like PLZL, 4 for instruments like USDRUB, if -1 then auto detect it when load data-file

        self.aliases = TKS_TICKER_ALIASES
        """Some aliases instead official tickers.

        See also: `TKSEnums.TKS_TICKER_ALIASES`
        """

        self.aliasesKeys = self.aliases.keys()  # re-calc only first time at class init

        self.exclude = TKS_TICKERS_OR_FIGI_EXCLUDED  # some tickers or FIGIs raised exception earlier when it sends to server, that is why we exclude there

        self._ticker = ""
        """String with ticker, e.g. `GOOGL`. Tickers may be upper case only.

        Use alias for `USD000UTSTOM` simple as `USD`, `EUR_RUB__TOM` as `EUR` etc.
        More tickers aliases here: `TKSEnums.TKS_TICKER_ALIASES`.

        See also: `SearchByTicker()`, `SearchInstruments()`.
        """

        self._figi = ""
        """String with FIGI, e.g. ticker `GOOGL` has FIGI `BBG009S39JX6`. FIGIs may be upper case only.

        See also: `SearchByFIGI()`, `SearchInstruments()`.
        """

        self.depth = 1
        """Depth of Market (DOM) can be >= 1. Default: 1. It used with `--price` key to showing DOM with current prices for givens ticker or FIGI.

        See also: `GetCurrentPrices()`.
        """

        self.server = TKS_SANDBOX_REST_URL if sandbox else TKS_PRODUCTION_REST_URL
        """T-Invest REST base URL selected before the first request. Production is the default.

        See also: API method https://tinkoff.github.io/investAPI/#tinkoff-invest-api_1 and `SendAPIRequest()`.
        """

        if self.moreDebug:
            uLogger.debug("Broker API server: {}".format(self.server))

        self.timeout = 15
        """Server operations timeout in seconds. Default: `15`.

        See also: `SendAPIRequest()`.
        """

        self.retry = 3
        """Maximum retries after the first attempt for allowlisted reads. Default: `3`, maximum: `10`.

        Set to `0` for a single attempt. Trading and unknown operations always use one attempt.

        See also: `SendAPIRequest()`.
        """

        self.pause = 3
        """Initial read retry delay in seconds. Default: `3`. The delay doubles up to `60` seconds.

        See also: `SendAPIRequest()`.
        """

        self.headers = {
            "Content-Type": "application/json",
            "accept": "application/json",
            "Authorization": "Bearer {}".format(self.token),
            "x-app-name": "Tim55667757.TKSBrokerAPI",
        }
        """
        Headers which send in every request to broker server. Please, do not change it!
        Default: `{"Content-Type": "application/json", "accept": "application/json", "Authorization": "Bearer {your_token}", "x-app-name": "Tim55667757.TKSBrokerAPI"}`.

        See also: `SendAPIRequest()`.
        """

        self.body = None
        """Request body which send to broker server. Default: `None`.

        See also: `SendAPIRequest()`.
        """

        self.useHTMLReports = False
        """
        If `True` then TKSBrokerAPI generate also HTML reports from Markdown. `False` by default.
        
        See also: Mako Templates for Python (https://www.makotemplates.org/). Mako is a template library provides simple syntax and maximum performance.
        """

        self.historyFile = None
        """Full path to the output file where history candles will be saved or updated. Default: `None`, it mean that returns only Pandas DataFrame.

        See also: `History()`.
        """

        self.htmlHistoryFile = "index.html"
        """Full path to the html file where rendered candles chart stored. Default: `index.html`.

        See also: `ShowHistoryChart()`.
        """

        self.instrumentsFile = "instruments.md"
        """Filename where full available to user instruments list will be saved. Default: `instruments.md`.

        See also: `ShowInstrumentsInfo()`.
        """

        self.searchResultsFile = "search-results.md"
        """Filename with all found instruments searched by part of its ticker, FIGI or name. Default: `search-results.md`.

        See also: `SearchInstruments()`.
        """

        self.pricesFile = "prices.md"
        """Filename where prices of selected instruments will be saved. Default: `prices.md`.

        See also: `GetListOfPrices()`.
        """

        self.infoFile = "info.md"
        """Filename where prices of selected instruments will be saved. Default: `prices.md`.

        See also: `ShowInstrumentsInfo()`, `RequestBondCoupons()` and `RequestTradingStatus()`.
        """

        self.bondsXLSXFile = "ext-bonds.xlsx"
        """Filename where wider Pandas DataFrame with more information about bonds: main info, current prices, 
        bonds payment calendar, some statistics will be stored. Default: `ext-bonds.xlsx`.

        See also: `ExtendBondsData()`.
        """

        self.calendarFile = "calendar.md"
        """Filename where bonds payment calendar will be saved. Default: `calendar.md`.
        
        Pass `xlsx=True` to `CreateBondsCalendar()` to export a nonempty calendar to Excel (`calendar.xlsx` by default).

        See also: `CreateBondsCalendar()`, `ShowBondsCalendar()`, `ShowInstrumentInfo()`, `RequestBondCoupons()` and `ExtendBondsData()`.
        """

        self.overviewFile = "overview.md"
        """Filename where current portfolio, open trades and orders will be saved. Default: `overview.md`.

        See also: `Overview()`, `RequestPortfolio()`, `RequestPositions()`, `RequestPendingOrders()` and `RequestStopOrders()`.
        """

        self.overviewDigestFile = "overview-digest.md"
        """Filename where short digest of the portfolio status will be saved. Default: `overview-digest.md`.

        See also: `Overview()` with parameter `details="digest"`.
        """

        self.overviewPositionsFile = "overview-positions.md"
        """Filename where only open positions, without everything else will be saved. Default: `overview-positions.md`.

        See also: `Overview()` with parameter `details="positions"`.
        """

        self.overviewOrdersFile = "overview-orders.md"
        """Filename where open limits and stop orders will be saved. Default: `overview-orders.md`.

        See also: `Overview()` with parameter `details="orders"`.
        """

        self.overviewAnalyticsFile = "overview-analytics.md"
        """Filename where only the analytics section and the distribution of the portfolio by various categories will be saved. Default: `overview-analytics.md`.

        See also: `Overview()` with parameter `details="analytics"`.
        """

        self.overviewBondsCalendarFile = "overview-calendar.md"
        """Filename where only the bonds calendar section will be saved. Default: `overview-calendar.md`.

        See also: `Overview()` with parameter `details="calendar"`.
        """

        self.reportFile = "deals.md"
        """Filename where history of deals and trade statistics will be saved. Default: `deals.md`.

        See also: `Deals()`.
        """

        self.withdrawalLimitsFile = "limits.md"
        """Filename where table of funds available for withdrawal will be saved. Default: `limits.md`.

        See also: `OverviewLimits()` and `RequestLimits()`.
        """

        self.userInfoFile = "user-info.md"
        """Filename where all available user's data (`accountId`s, common user information, margin status and tariff connections limit) will be saved. Default: `user-info.md`.

        See also: `OverviewUserInfo()`, `RequestAccounts()`, `RequestUserInfo()`, `RequestMarginStatus()` and `RequestTariffLimits()`.
        """

        self.userAccountsFile = "accounts.md"
        """Filename where simple table with all available user accounts (`accountId`s) will be saved. Default: `accounts.md`.

        See also: `OverviewAccounts()`, `RequestAccounts()`.
        """

        default_cache_name = "dump.sandbox.json" if sandbox else "dump.json"
        self.iListDumpFile = defaultCache if isinstance(defaultCache, str) and defaultCache else default_cache_name
        """Filename where raw data about shares, currencies, bonds, etfs and futures will be stored. Default: `dump.json`.

        Pandas dataframe with raw instruments data also will be stored to default file `dump.xlsx`.

        See also: `DumpInstruments()` and `DumpInstrumentsAsXLSX()`.
        """

        self.iList = None  # init iList for raw instruments data
        """Dictionary with raw data about shares, currencies, bonds, etfs and futures from broker server. Auto-updating and saving dump to the `iListDumpFile`.
        
        See also: `Listing()`, `DumpInstruments()`.
        """

        self._instrument_cache = InstrumentCache(self.iListDumpFile, scope=self.server)
        self.iList = self._instrument_cache.Load(self.Listing, force=not useCache)

        self.priceModel = HistoryChart()
        """Candle history and chart adapter backed by PriceGenerator.

        See also: `LoadHistory()`, `ShowHistoryChart()` and the PriceGenerator project: https://github.com/Tim55667757/PriceGenerator
        """

    @property
    def tag(self) -> str:
        """Identification TKSBrokerAPI tag in log messages to simplify debugging when platform instances runs in parallel mode. Default: `""` (empty string)."""
        return self._tag

    @tag.setter
    def tag(self, value):
        """Setter for Identification TKSBrokerAPI tag in log messages to simplify debugging when platform instances runs in parallel mode. Default: `""` (empty string)."""
        self._tag = str(value)

        if uLog._COMMAND_LOG.get() is not None:
            return

        if self._tag:
            for handler in uLogger.handlers:
                handler.setFormatter(uLog.logging.Formatter(uLog.formatStringWithTag.format(tag=self._tag)))

            if self.moreDebug:
                uLogger.debug(f"Custom TKSBrokerAPI tag was set: {self._tag}")

        else:
            for handler in uLogger.handlers:
                handler.setFormatter(uLog.logging.Formatter(uLog.formatString))

            if self.moreDebug:
                uLogger.debug("Default logger format is used")

    @property
    def ticker(self) -> str:
        """String with ticker, e.g. `GOOGL`. Tickers may be upper case only.

        Use alias for `USD000UTSTOM` simple as `USD`, `EUR_RUB__TOM` as `EUR` etc.
        More tickers aliases here: `TKSEnums.TKS_TICKER_ALIASES`.

        See also: `SearchByTicker()`, `SearchInstruments()`.
        """
        return self._ticker

    @ticker.setter
    def ticker(self, value):
        """Select a ticker or a qualified listing such as `T:TQBR`. Case is normalized.

        Use alias for `USD000UTSTOM` simple as `USD`, `EUR_RUB__TOM` as `EUR` etc.
        More tickers aliases here: `TKSEnums.TKS_TICKER_ALIASES`.

        See also: `SearchByTicker()`, `SearchInstruments()`.
        """
        self._BeginSelection()
        self._ticker = str(value).upper()

    @property
    def figi(self) -> str:
        """
        String with FIGI identifier. FIGIs are case-sensitive and must be used as provided.

        Example: ticker `GOOGL` has FIGI `BBG009S39JX6`.

        See also: `SearchByFIGI()`, `SearchInstruments()`.
        """
        return self._figi

    @figi.setter
    def figi(self, value):
        """
        Setter for FIGI. FIGIs are case-sensitive and must be stored exactly as provided.

        Do not apply case conversion to avoid breaking identification in the Tinkoff Invest API.

        See also: `SearchByFIGI()`, `SearchInstruments()`.
        """
        self._BeginSelection()
        self._figi = str(value)  # Preserve FIGI case as-is.

    @property
    def uid(self) -> str:
        """Broker instrument UID, distinct from the position UID."""

        return self._uid

    @uid.setter
    def uid(self, value: str) -> None:
        """Require this exact instrument UID in the next selection."""

        self._BeginSelection()
        self._uid = str(value)

    @property
    def classCode(self) -> str:
        """Trading class used to narrow a ticker, FIGI or UID."""

        return self._class_code

    @classCode.setter
    def classCode(self, value: str) -> None:
        """Select a trading class without choosing a default venue."""

        self._BeginSelection()
        self._class_code = str(value).upper()

    def _BeginSelection(self) -> None:
        """Combine consecutive setters, discarding keys derived by a previous lookup."""

        if self._selection_used:
            self._ticker = self._figi = self._uid = self._class_code = ""
            self._selection_used = False

    def _UseFIGI(self, figi: str) -> None:
        """Start a temporary lookup by an exact identifier from a portfolio or batch."""

        self._ticker = self._class_code = ""
        self._uid = str(figi) if isinstance(figi, _ExactUID) else ""
        self._figi = "" if isinstance(figi, _ExactUID) else figi
        self._selection_used = True

    def _ParseJSON(self, rawData="{}") -> dict:
        """
        Parse JSON from the response string.

        :param rawData: this is a string with JSON-formatted text.
        :return: JSON (dictionary), parsed from server response string. If an error occurred, then returns empty dict `{}`.
        """

        try:
            return json.loads(rawData)

        except (ValueError, TypeError, RecursionError):
            uLogger.debug("Invalid JSON in a legacy response. Returning an empty object.")

            return {}

    def _ObserveServerDelay(self, method: str, response: requests.Response) -> float:
        """Publish 429 deadlines before deciding whether this request may retry."""

        hints = ParseRateLimitHeaders(response.headers)
        reset = hints.reset_after if hints.remaining == 0 else None
        delay = float("inf") if hints.excessive_delay else max(hints.retry_after or 0, reset or 0)

        if response.status_code == 429 and delay:
            # Unrepresentable hints block only this method for the lifetime of this client.
            deadline = monotonic() + delay

            with self._cooldown_lock:
                previous = self._cooldowns.get(method)

                if previous is None or deadline > previous[0]:
                    self._cooldowns[method] = deadline, hints

        return delay

    def _WaitForCooldown(self, method: str, operation: Optional[str], budget: float, waited_until: float) -> None:
        """Respect concurrent extensions within the current attempt's absolute wait budget."""

        while True:
            with self._cooldown_lock:
                current = self._cooldowns.get(method)

                if current is None:
                    return

                deadline, hints = current
                now = monotonic()

                if deadline <= now:
                    del self._cooldowns[method]

                    return

            if deadline > budget or deadline <= waited_until:
                raise TransportError(TransportErrorKind.RATE_LIMIT, status_code=429, operation=operation, rate_limit=hints)

            sleep(deadline - now)
            waited_until = deadline

    def _SendWithRetry(self, url, send, body, request_options, throttle_method, operation=None) -> requests.Response:
        """Retry transient read failures and preserve the final HTTP response or exception."""

        policy = RetryPolicy(url, self.retry, self.pause)
        attempt = 0
        # Known sandbox RPCs can share the local default quota without sharing a 429.
        # Normalize the cooldown key only. RetryPolicy still evaluates the original URL.
        route = url.partition("?")[0].partition("#")[0].rstrip("/")
        method = route.rsplit("/", 1)[-1] if route in READ_URLS else operation or throttle_method
        budget = monotonic() + MAX_RETRY_DELAY
        waited_until = float("-inf")

        while True:
            attempt += 1
            self._WaitForCooldown(method, operation, budget, waited_until)
            self.rateLimiter.CheckRateLimit(throttle_method)
            # Local quota admission can sleep while a peer receives another 429.
            self._WaitForCooldown(method, operation, budget, waited_until)

            try:
                response = send(url, headers=self.headers, data=body, timeout=self.timeout, **request_options)

            except requests.RequestException as error:
                if error.response is not None and error.response.status_code == 429:
                    self._ObserveServerDelay(method, error.response)

                reason = type(error).__name__
                delay = policy.Delay(attempt, IsRetryableTransportError(error))

                if delay is None:
                    uLogger.debug("Broker request stopped after %d attempt(s), last failure: %s", attempt, reason)

                    raise

            else:
                status = response.status_code

                if status not in RETRYABLE_STATUSES:
                    return response

                reason = f"HTTP {status}"
                delay = policy.Delay(attempt, True, self._ObserveServerDelay(method, response))

                if delay is None:
                    uLogger.debug("Broker request stopped after %d attempt(s), last failure: %s", attempt, reason)

                    return response

            uLogger.debug("Retrying %s after %s (%d/%d) in %g s", _DiagnosticMethod(throttle_method), reason, attempt, policy.retries, delay)
            start = monotonic()
            budget = start + MAX_RETRY_DELAY
            waited_until = start + delay

            if delay > 0:
                sleep(delay)

    def SendAPIRequest(
        self, url: str, reqType: str = "GET", methodName: Optional[str] = None,
        _internalBody: Optional[Union[dict, str]] = None, *, strict: bool = False,
    ) -> dict:
        """
        Send GET or POST request to broker server and receive JSON object.

        self.header: must be defining with dictionary of headers.
        self.body: if define then used as request body. None by default.
        self.timeout: global request timeout, 15 seconds by default.

        :param url: url with REST request.
        :param reqType: send "GET" or "POST" request. "GET" by default.
        :param methodName: optional manual override for REST method name (used for throttling).
        :param _internalBody: DO NOT use this variable in your scripts! This is debug variable for internal used only.
        :param strict: require a 2xx JSON object and raise TransportError on failure. Reservation and order
                       state reads always apply this contract. Other legacy calls preserve their original
                       failure payloads unless strict is set. Strict account, order and bond market RPCs
                       and successful submissions require a complete HTTP 200 reply. Legacy incomplete
                       books and trading statuses supply no data. Legacy coupon rows from an incomplete
                       HTTP reply carry a partial marker.
                       Redirects always raise TransportError.
        :return: response JSON (dictionary) from broker.
        """

        send = {"GET": requests.get, "POST": requests.post}.get(reqType.upper())

        if send is None:
            raise ValueError("Invalid request type. Allowed HTTP methods are GET and POST.")

        # Only known RPCs belong in diagnostics. A custom URL may contain credentials even in its path.
        rpc_method = url.partition("?")[0].partition("#")[0].rstrip("/").rsplit("/", 1)[-1]
        mandatory = ("GetPortfolio", "GetPositions", "GetOrders", "GetStopOrders", "GetOrderState")
        strict_transport = strict or rpc_method in mandatory or self._cli_writes is not None
        operation = rpc_method if rpc_method in TKS_METHOD_LIMITS or rpc_method in TKS_INSTRUMENTS or rpc_method in mandatory else None
        throttle_method = methodName or operation or "default"

        if any(item in url for item in self.exclude):
            if strict_transport:
                raise TransportError(TransportErrorKind.EXCLUDED, operation=operation)

            return {}

        body = self.body if _internalBody is None else _internalBody

        if isinstance(body, dict):
            body = json.dumps(body)

        request_options = {"allow_redirects": False, "hooks": {"response": _CaptureLegacyResponse}}
        order_write = None

        if url.startswith((TKS_PRODUCTION_REST_URL + "/", TKS_SANDBOX_REST_URL + "/")):
            request_options["auth"] = _KeepAccountBearer

            if reqType.upper() == "POST" and rpc_method == "PostOrder":
                order_write = self._cli_writes

            if not (os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")):
                trust_directory = _BankTrustDirectory()
                request_options["verify"] = str(Path(trust_directory.name, "ca.pem"))

        if self.moreDebug:
            uLogger.debug("Broker request: %s %s", reqType.upper(), operation or "custom endpoint")

        interrupted = False

        try:
            response = self._SendWithRetry(url, send, body, request_options, throttle_method, operation)

        except requests.RequestException as error:
            if self._cli_writes is not None and isinstance(error, requests.Timeout):
                timeout = TimeoutError("Provider request timed out")

                if order_write is not None and isinstance(error, requests.ConnectTimeout) and error.response is None:
                    # This first connection failed before a request could be sent.
                    order_write.DefiniteFailure(timeout)

                raise timeout from None

            response = error.response
            interrupted = True

        except Exception:
            if strict_transport:
                raise

            uLogger.debug("Legacy broker request failed before a response was available.")

            return {}

        # Do not chain an exception containing request details to the public diagnostic.
        if response is None:
            if strict_transport:
                raise TransportError(TransportErrorKind.NETWORK, operation=operation)

            return {}

        status = response.status_code
        rate_limit = ParseRateLimitHeaders(response.headers)

        if self.moreDebug:
            uLogger.debug("Broker response: HTTP %s", status)

        order_reply = rpc_method in ("PostOrder", "PostStopOrder") and 200 <= status < 300
        incomplete = status != 200 or "Content-Range" in response.headers
        partial_coupons = rpc_method == "GetBondCoupons" and 200 <= status < 300 and incomplete

        if 200 <= status < 300:
            # Partial JSON can resemble a complete observation or a confirmed write.
            strict_complete_reply = strict_transport and rpc_method in (
                *mandatory, *TKS_INSTRUMENTS, "GetAccounts", "GetOperations", "GetWithdrawLimits",
                "OpenSandboxAccount", "SandboxPayIn", "CloseSandboxAccount", "CancelOrder", "CancelStopOrder",
                "GetOrderBook", "GetTradingStatus", "GetBondCoupons", "GetCandles",
            )

            if (order_reply or strict_complete_reply) and incomplete:
                raise TransportError(
                    TransportErrorKind.INVALID_PAYLOAD, status_code=status, operation=operation, rate_limit=rate_limit,
                )

            if interrupted:
                if strict_transport:
                    raise TransportError(
                        TransportErrorKind.INVALID_PAYLOAD, status_code=status, operation=operation, rate_limit=rate_limit,
                    )

                return {}

            if rate_limit.remaining == 0 and rate_limit.reset_after is not None and rate_limit.reset_after <= MAX_RETRY_DELAY:
                self.rateLimiter.HandleServerRateLimit(throttle_method, rate_limit.reset_after)

            if incomplete and rpc_method in ("GetOrderBook", "GetTradingStatus"):
                return {}

        # A disabled margin account is a documented empty answer for --user-info.
        if self._cli_writes is not None and rpc_method == "GetMarginAttributes" and status == 400 and not interrupted:
            margin = self._ParseJSON(response.text)

            if isinstance(margin, dict) and margin.get("code") == 3 and str(margin.get("description")) == "30051":
                return margin

        if strict_transport or order_reply or partial_coupons or 300 <= status < 400:
            # Parse the original bytes. Requests' text property silently replaces invalid UTF-8.
            payload = response.content if 200 <= status < 300 else b""

            try:
                data = ParseSuccessPayload(payload, status_code=status, operation=operation, rate_limit=rate_limit)
                # Validated rows from a partial response are calendar observations only.
                return data | {"partial": True} if partial_coupons else data

            except TransportError as error:
                if partial_coupons:
                    return {}

                if order_write is not None and not interrupted and error.kind in (
                    TransportErrorKind.AUTHENTICATION, TransportErrorKind.AUTHORIZATION, TransportErrorKind.RATE_LIMIT,
                ):
                    if _CompleteClientDenial(response):
                        order_write.DefiniteFailure(error)

                raise

        if interrupted:
            # Never ask Requests to read the remainder of a failed legacy error envelope.
            return {}

        if status == 401:
            uLogger.warning("Authentication token is missing or invalid.")

        elif status == 403:
            uLogger.warning("Insufficient privileges to perform this operation.")

        elif 500 <= status < 600:
            uLogger.error("Broker returned HTTP %s.", status)

        if rpc_method == "PostStopOrder" and status == 400:
            # A malformed response cannot establish a definitive stop refusal.
            try:
                decoded = json.loads(response.content.decode("utf-8"), object_pairs_hook=_UniqueFields)

            except (TypeError, ValueError, RecursionError):
                decoded = None

            if not isinstance(decoded, dict):
                raise ClassifyHTTPError(status, operation=operation, rate_limit=rate_limit)

        else:
            decoded = self._ParseJSON(rawData=response.text)

        # An interrupted or conflicting HTTP response leaves the stop outcome uncertain.
        if rpc_method == "PostStopOrder" and _StopDeclined(decoded) and (interrupted or status != 400):
            raise ClassifyHTTPError(status, operation=operation, rate_limit=rate_limit)

        if (not 200 <= status < 300 and rpc_method in ("PostOrder", "PostStopOrder")
                and isinstance(decoded, dict) and ("orderId" in decoded or "stopOrderId" in decoded)):
            raise ClassifyHTTPError(status, operation=operation, rate_limit=rate_limit)

        return decoded

    def _IUpdater(self, iType: str) -> tuple:
        """
        Request instrument by type from server. See available API methods for instruments:
        Currencies: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_Currencies
        Shares: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_Shares
        Bonds: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_Bonds
        Etfs: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_Etfs
        Futures: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_Futures

        :param iType: type of the instrument, it must be one of supported types in TKS_INSTRUMENTS list.
        :return: tuple with iType name and list of available instruments of current type for defined user token.
        """
        result = []

        if iType in TKS_INSTRUMENTS:
            if self.moreDebug:
                uLogger.debug("Requesting [{}] list. Please wait...".format(iType))

            # all instruments have the same body in API v2 requests:
            self.body = json.dumps({"instrumentStatus": "INSTRUMENT_STATUS_ALL"})
            instrumentURL = self.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/{}".format(iType)
            response = self.SendAPIRequest(instrumentURL, reqType="POST", strict=True)
            result = response.get("instruments") if isinstance(response, dict) else None

            if (not isinstance(result, list) or "code" in response or "error" in response
                    or _PartialReport(response)):
                if self._cli_writes is not None:
                    raise IncompleteQuery("Incomplete instrument catalogue")

                raise RuntimeError(f"Could not retrieve the {iType} instrument catalogue")

        return iType, result

    def _IWrapper(self, kwargs):
        """
        Wrapper runs instrument's update method `_IUpdater()`.
        It's a workaround for using multiprocessing with kwargs. See: https://stackoverflow.com/a/36799206
        """
        return self._IUpdater(**kwargs)

    def Listing(self) -> dict:
        """
        Gets JSON with raw data about shares, currencies, bonds, ETFs, and futures from broker server.

        :return: Dictionary with all available broker instruments: currencies, shares, bonds, ETFs, and futures.
        """
        if self.moreDebug:
            uLogger.debug("Requesting available instruments for the current account. Please wait...")
            uLogger.debug("CPU usages for parallel requests: [{}]".format(CPU_USAGES))

        # These parameters are inserted into the requests: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService
        # iType is the instrument type, it must be one of the supported types listed in TKS_INSTRUMENTS.
        endpoint = self.server
        iParams = [{"iType": iType} for iType in TKS_INSTRUMENTS]

        # Create a thread pool and run updates in parallel mode
        with ThreadPoolExecutor(max_workers=CPU_USAGES) as executor:
            listing = list(executor.map(self._IWrapper, iParams))

        if self.server != endpoint:
            raise _OrderScopeChanged("Broker endpoint changed during catalogue retrieval.")

        # Index every trading record before projecting a unique ticker view.
        iList = _BuildCatalogue(listing)

        # Calculate the minimum price increment (step) for all instruments and set the instrument's type
        for iType in iList.keys():
            for ticker in iList[iType]:
                iList[iType][ticker]["type"] = iType

                if iList[iType][ticker].get("minPriceIncrement"):
                    iList[iType][ticker]["step"] = NanoToFloat(
                        iList[iType][ticker]["minPriceIncrement"]["units"],
                        iList[iType][ticker]["minPriceIncrement"]["nano"],
                    )

                else:
                    iList[iType][ticker]["step"] = 0  # Hack to avoid missing value for some instruments, e.g., futures

        return iList

    def DumpInstrumentsAsXLSX(self, forceUpdate: bool = False) -> None:
        """
        Creates XLSX-formatted dump file with raw data of instruments to further used by data scientists or stock analytics.

        See also: `DumpInstruments()`, `Listing()`.

        :param forceUpdate: if `True` then at first updates data with `Listing()` method,
                            otherwise just saves exist `iList` as XLSX-file (default: `dump.xlsx`) .
        """
        if self.iListDumpFile is None or not self.iListDumpFile:
            uLogger.error("❌ Output dump filename must be defined!")
            raise Exception("Filename required")

        if not self.iList or forceUpdate:
            self.DumpInstruments(forceUpdate=True)

        xlsxDumpFile = self.iListDumpFile.replace(".json", ".xlsx") if self.iListDumpFile.endswith(".json") else self.iListDumpFile + ".xlsx"

        # Save as XLSX with separated sheets for every type of instruments:
        with pd.ExcelWriter(
                path=xlsxDumpFile,
                date_format=TKS_DATE_FORMAT,
                datetime_format=TKS_DATE_TIME_FORMAT,
                mode="w",
        ) as writer:
            for iType in TKS_INSTRUMENTS:
                df = pd.DataFrame.from_dict(data=self.iList[iType], orient="index")  # generate pandas object from self.iList dictionary
                df = df[sorted(df)]  # sorted by column names
                df = df.map(
                    lambda item: NanoToFloat(item["units"], item["nano"]) if isinstance(item, dict) and "units" in item.keys() and "nano" in item.keys() else item,
                    na_action="ignore",
                )  # converting numbers from nano-type to float in every cell
                df.to_excel(
                    writer,
                    sheet_name=iType,
                    freeze_panes=(1, 1),
                )  # saving as XLSX-file with freeze first row and column as headers

        uLogger.info(f"📊 XLSX file with instruments dump saved for further use by data scientists or stock analysts: [{os.path.abspath(xlsxDumpFile)}]")

    def DumpInstruments(self, forceUpdate: bool = True) -> str:
        """
        Receives and returns actual raw data about shares, currencies, bonds, etfs and futures from broker server
        using `Listing()` method. If `iListDumpFile` string is not empty then also save information to this file.

        See also: `DumpInstrumentsAsXLSX()`, `Listing()`.

        :param forceUpdate: if `True` then refresh the shared catalogue with `Listing()`.
                            Otherwise, save `iList` without changing the catalogue's retrieval timestamp.
        :return: serialized JSON formatted `str` with full data of instruments, also saved to the `--output` JSON-file.
        """
        if self.iListDumpFile is None or not self.iListDumpFile:
            uLogger.error("❌ Output dump filename must be defined!")
            raise Exception("Filename required")

        target_cache = self._instrument_cache

        if target_cache is not None and target_cache.scope != self.server:
            raise _OrderScopeChanged("Instrument cache belongs to another endpoint.")

        if target_cache is None or target_cache.path != Path(self.iListDumpFile).resolve():
            target_cache = InstrumentCache(self.iListDumpFile, scope=self.server)

        if forceUpdate or not self.iList:
            self._instrument_cache = target_cache
            self.iList = target_cache.Load(self.Listing, force=True)

            return target_cache.Serialize(self.iList)

        # A one-off export must not disconnect the client from its shared catalogue.
        return target_cache.Save(self.iList, self._instrument_cache or target_cache)

    def _PortfolioListing(self, row: dict) -> dict:
        """Recover an omitted FIGI only from the same verified UID, leaving broker data untouched."""

        if not isinstance(row, dict) or "figi" in row or not getattr(self, "iList", None):
            return row

        uid = row.get("instrumentUid") or row.get("uid")
        if not uid:
            return row

        try:
            listing = _ResolveInstrument(self.iList, uid=uid)

        except ValueError as error:
            raise UnresolvedOrder("Unverified portfolio instrument UID.") from error

        if not _OrderInstrumentMatches(row, listing):
            raise UnresolvedOrder("Conflicting portfolio instrument identifiers.")

        return dict(row, figi=listing["figi"]) if listing.get("figi") else row

    def _ExposureKey(self, row: dict) -> str:
        """Keep legacy FIGI keys for unique listings. Separate shared FIGIs by verified UID."""

        figi = row.get("figi", "")
        catalogue = getattr(self, "iList", None)
        if not figi or not catalogue or not _SharedFIGI(catalogue, figi):
            return figi

        uid = row.get("instrumentUid") or row.get("uid")
        if not uid:
            raise UnresolvedOrder("A shared portfolio FIGI requires an instrument UID.")

        try:
            listing = _ResolveInstrument(catalogue, uid=uid, figi=figi)

        except InstrumentSelectionError as error:
            raise UnresolvedOrder("The portfolio UID and FIGI do not identify one listing.") from error

        if not _OrderInstrumentMatches(row, listing):
            raise UnresolvedOrder("Conflicting portfolio instrument identifiers.")

        return "uid:" + uid

    def _PortfolioOrderQuote(self, item: dict, quotes: dict) -> tuple[str, dict]:
        """Bind active orders to their own listing before reusing a quote."""

        try:
            key = self._ExposureKey(item)
            self._UseFIGI(item["figi"])
            self._uid = item.get("instrumentUid") or ""

            if key not in quotes:
                quotes[key] = self._OrderQuote()

        except InstrumentSelectionError as error:
            raise UnresolvedOrder("Conflicting active order instrument identifiers.") from error

        return key, quotes[key]

    def _RefreshInstrumentCatalogue(self) -> None:
        """Synchronize live sizing data with the shared cache before using it."""

        if self._instrument_cache is not None:
            if self._instrument_cache.scope != self.server:
                raise _OrderScopeChanged("Instrument catalogue belongs to a different broker endpoint.")

            self.iList = self._instrument_cache.Load(self.Listing)

    def _CatalogueTerms(
        self, catalogue: dict, ticker: str = "", figi: str = "", *, uid: str = "", class_code: str = "",
        include_availability: bool = False,
    ) -> dict:
        """Read the exact identity and sizing terms without mutating the client."""

        if not catalogue:
            return {}

        row = _ResolveInstrument(
            catalogue, ticker=ticker, figi=figi, uid=uid, class_code=class_code, aliases=getattr(self, "aliases", {}),
        )
        fields = ("figi", "ticker", "uid", "isin", "step", "lot", "minPriceIncrement", "currency")
        terms = {field: row.get(field) for field in fields}
        terms.update({field: row[field] for field in (*_ORDER_KINDS, "classCode") if field in row})
        terms["section"] = row.get("type")

        if terms["section"] == "Bonds":
            terms["nominal"] = row.get("nominal")

        if include_availability:
            terms.update({
                field: row[field] if type(row[field]) is bool else None
                for field in _ORDER_AVAILABILITY_FLAGS if field in row
            })

        return terms

    def _OrderQuote(self, *, by_ticker: bool = False) -> dict:
        """Require independently verifiable order book identities when an order may depend on the quote."""

        token = _PIN_ORDER_BOOK.set(True)

        try:
            return self.SearchByTicker(requestPrice=True) if by_ticker else self.SearchByFIGI(requestPrice=True)

        finally:
            _PIN_ORDER_BOOK.reset(token)

    def _TradeInstrument(self) -> dict:
        """Reject a change of identity or sizing terms before or during a quote request."""

        ticker, figi = self._ticker, self._figi
        uid, board = self._uid, self._class_code

        if figi != "":
            _RequireOrderFIGI(figi)

        def ReadTerms() -> dict:
            """Keep the original lookup keys while the quote resolves both identifiers."""

            return self._CatalogueTerms(
                self.iList or {}, ticker, figi, uid=uid, class_code=board, include_availability=True,
            )

        def CheckIdentity(instrument: dict) -> None:
            """Bind the resolved identity to the caller's original selection."""

            _RequireOrderFIGI(instrument.get("figi") or instrument.get("uid"))

            symbol, separator, qualifier = ticker.partition(":")
            selected_class = _TradingClass(board, qualifier if separator else None)
            if ((symbol and symbol != instrument.get("ticker") and self.aliases.get(symbol) != instrument.get("ticker"))
                    or (figi and figi != instrument["figi"]) or (uid and uid != instrument.get("uid"))
                    or (selected_class and selected_class != instrument.get("classCode", "").upper())):
                raise RuntimeError("Ticker and FIGI do not identify the same instrument")

        initial_terms = _deepcopy(ReadTerms())
        self._RefreshInstrumentCatalogue()
        terms = _deepcopy(ReadTerms())

        if (self._ticker, self._figi, self._uid, self._class_code) != (ticker, figi, uid, board):
            raise RuntimeError("Instrument selection changed while preparing the order.")

        if initial_terms and initial_terms != terms:
            raise RuntimeError("Instrument terms changed. Check the current lot size and price terms before submitting an order")

        if terms:
            CheckIdentity(terms)
            _RequireOrderLot(terms)

        instrument = self._OrderQuote(by_ticker=bool(ticker))

        if not instrument:
            raise ValueError("Selected order instrument was not found.")

        CheckIdentity(instrument)
        resolved = (instrument["ticker"], instrument["figi"])
        self._RefreshInstrumentCatalogue()

        if ((self._ticker, self._figi) not in ((ticker, figi), resolved)
                or (self._uid and self._uid != instrument.get("uid"))
                or (self._class_code and self._class_code != instrument.get("classCode"))):
            raise RuntimeError("Instrument selection changed while preparing the order.")

        try:
            changed = terms and terms != ReadTerms()

        except InstrumentSelectionError:
            changed = True

        if changed:
            raise RuntimeError("Instrument terms changed. Check the current lot size and price terms before submitting an order")

        return instrument

    def _PrepareOrderInstrument(self, operation: str, order_type: str, *, protection_side: str = "") -> dict:
        """Check known restrictions before reading a quote and pin the resolved instrument."""

        def CheckAvailability(instrument: dict) -> None:
            """Check permission for the order itself and any requested protection."""

            _RequireOrderAvailability(instrument, operation, order_type)

            if protection_side:
                _RequireOrderAvailability(instrument, protection_side, "Stop")

        selected = (self._ticker, self._figi)
        self._selection_used = True
        if self._figi:
            _RequireOrderFIGI(self._figi)

        terms = self._CatalogueTerms(
            self.iList or {}, *selected, uid=self._uid, class_code=self._class_code, include_availability=True,
        )
        CheckAvailability(terms)

        # A later quote can mutate the catalogue row while the parent order is in flight.
        instrument = _deepcopy(self._TradeInstrument())
        CheckAvailability(instrument)
        _RequireOrderLot(instrument)
        resolved = (instrument["ticker"], instrument["figi"])

        if (self._ticker, self._figi) not in (selected, resolved):
            raise RuntimeError("Instrument selection changed while preparing the order.")

        self._ticker, self._figi = resolved
        self._uid, self._class_code = instrument.get("uid", ""), instrument.get("classCode", "")
        self._selection_used = True

        return instrument

    @_PreserveSelection
    def ShowInstrumentInfo(self, iJSON: dict | _Projection, show: bool = True, onlyFiles=False) -> str:
        """
        Show information about one instrument defined by json data and prints it in Markdown format.

        See also: `SearchByTicker()`, `SearchByFIGI()`, `RequestBondCoupons()`, `ExtendBondsData()`, `ShowBondsCalendar()` and `RequestTradingStatus()`.

        :param iJSON: json data of instrument, example: `iJSON = self.ResolveInstrument(ticker="SBER:TQBR")`
        :param show: if `True` then also printing information about instrument and its current price.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: multilines text in Markdown format with information about one instrument.
        """
        splitLine = "|                                                             |                                                        |\n"
        infoText = ""
        self._incomplete_schedules = ()

        if isinstance(iJSON, _Projection):
            from tksbrokerapi.bond_reports import RenderBondReport

            if len(iJSON.data.get("rows", ())) != 1:
                raise ValueError("expected one recorded bond")
            infoText = RenderBondReport(iJSON)
            if show and not onlyFiles:
                uLogger.info(infoText)
            if (show or onlyFiles) and self.infoFile is not None:
                path = Path(self.infoFile)
                path.write_text(infoText, encoding="utf-8")
                if self.useHTMLReports:
                    path.with_suffix(".html").write_text(RenderBondReport(iJSON, "html"), encoding="utf-8")
            return infoText

        if iJSON is not None and iJSON and isinstance(iJSON, dict):
            if iJSON.get("type") == "Bonds":
                CheckBondSource(iJSON)

            trading_status = iJSON.get("tradingStatus")
            exchange = iJSON.get("realExchange")
            exchange_label = TKS_REAL_EXCHANGES.get(exchange, exchange if exchange is not None else "N/A")
            info = [
                "# Main information\n\n",
                "* **Actual on date:** [{} UTC]\n\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
                "| Parameters                                                  | Values                                                 |\n",
                "|-------------------------------------------------------------|--------------------------------------------------------|\n",
                "| Ticker:                                                     | {:<54} |\n".format(iJSON["ticker"]),
                "| Full name:                                                  | {:<54} |\n".format(iJSON["name"]),
            ]

            if "sector" in iJSON.keys() and iJSON["sector"]:
                info.append("| Sector:                                                     | {:<54} |\n".format(iJSON["sector"]))

            if "countryOfRisk" in iJSON.keys() and iJSON["countryOfRisk"] and "countryOfRiskName" in iJSON.keys() and iJSON["countryOfRiskName"]:
                info.append("| Country of instrument:                                      | {:<54} |\n".format("({}) {}".format(iJSON["countryOfRisk"], iJSON["countryOfRiskName"])))

            info.extend([
                splitLine,
                "| FIGI (Financial Instrument Global Identifier):              | {:<54} |\n".format(iJSON["figi"]),
                "| Real exchange [Exchange section]:                           | {:<54} |\n".format(
                    "{} [{}]".format(exchange_label, iJSON.get("exchange", "N/A"))
                ),
            ])

            if iJSON.get("uid"):
                info.append("| Instrument UID:                                            | {:<54} |\n".format(iJSON["uid"]))

            if "isin" in iJSON.keys() and iJSON["isin"]:
                info.append("| ISIN (International Securities Identification Number):      | {:<54} |\n".format(iJSON["isin"]))

            if "classCode" in iJSON.keys():
                info.append("| Class Code (exchange section where instrument is traded):   | {:<54} |\n".format(iJSON["classCode"]))

            info.extend([
                splitLine,
                "| Current broker security trading status:                     | {:<54} |\n".format(
                    TKS_TRADING_STATUSES.get(trading_status, str(trading_status) if trading_status is not None else "N/A")
                ),
                splitLine,
                "| Buy operations allowed:                                     | {:<54} |\n".format(_FlagLabel(iJSON.get("buyAvailableFlag"))),
                "| Sale operations allowed:                                    | {:<54} |\n".format(_FlagLabel(iJSON.get("sellAvailableFlag"))),
                "| Short positions allowed:                                    | {:<54} |\n".format(_FlagLabel(iJSON.get("shortEnabledFlag"))),
            ])

            if iJSON["figi"] or iJSON.get("uid"):
                self._UseFIGI(iJSON["figi"])
                self._uid = iJSON.get("uid", "")
                status = self.RequestTradingStatus()

                if iJSON.get("type") == "Bonds":
                    status = BondTradingFlags(iJSON, status)

                iJSON = iJSON | status

                info.extend([
                    splitLine,
                    "| Limit orders allowed:                                       | {:<54} |\n".format(_FlagLabel(iJSON.get("limitOrderAvailableFlag"))),
                    "| Market orders allowed:                                      | {:<54} |\n".format(_FlagLabel(iJSON.get("marketOrderAvailableFlag"))),
                    "| API trade allowed:                                          | {:<54} |\n".format(_FlagLabel(iJSON.get("apiTradeAvailableFlag"))),
                ])

            info.append(splitLine)

            if "type" in iJSON.keys() and iJSON["type"]:
                info.append("| Type of the instrument:                                     | {:<54} |\n".format(iJSON["type"]))

                if "shareType" in iJSON.keys() and iJSON["shareType"]:
                    info.append("| Share type:                                                 | {:<54} |\n".format(TKS_SHARE_TYPES[iJSON["shareType"]]))

            if "futuresType" in iJSON.keys() and iJSON["futuresType"]:
                info.append("| Futures type:                                               | {:<54} |\n".format(iJSON["futuresType"]))

            if "ipoDate" in iJSON.keys() and iJSON["ipoDate"]:
                info.append("| IPO date:                                                   | {:<54} |\n".format(iJSON["ipoDate"].replace("T", " ").replace("Z", "")))

            if "releasedDate" in iJSON.keys() and iJSON["releasedDate"]:
                info.append("| Released date:                                              | {:<54} |\n".format(iJSON["releasedDate"].replace("T", " ").replace("Z", "")))

            if "rebalancingFreq" in iJSON.keys() and iJSON["rebalancingFreq"]:
                info.append("| Rebalancing frequency:                                      | {:<54} |\n".format(iJSON["rebalancingFreq"]))

            if "focusType" in iJSON.keys() and iJSON["focusType"]:
                info.append("| Focusing type:                                              | {:<54} |\n".format(iJSON["focusType"]))

            if "assetType" in iJSON.keys() and iJSON["assetType"]:
                info.append("| Asset type:                                                 | {:<54} |\n".format(iJSON["assetType"]))

            if "basicAsset" in iJSON.keys() and iJSON["basicAsset"]:
                info.append("| Basic asset:                                                | {:<54} |\n".format(iJSON["basicAsset"]))

            if "basicAssetSize" in iJSON.keys() and iJSON["basicAssetSize"]:
                info.append("| Basic asset size:                                           | {:<54} |\n".format("{:.2f}".format(NanoToFloat(str(iJSON["basicAssetSize"]["units"]), iJSON["basicAssetSize"]["nano"]))))

            if "isoCurrencyName" in iJSON.keys() and iJSON["isoCurrencyName"]:
                info.append("| ISO currency name:                                          | {:<54} |\n".format(iJSON["isoCurrencyName"]))

            if "currency" in iJSON.keys():
                info.append("| Payment currency:                                           | {:<54} |\n".format(iJSON["currency"]))

            if iJSON["type"] == "Bonds":
                nominal = DecodeBondMoney(iJSON, "nominal")

                if nominal is not None:
                    info.append("| Nominal currency:                                           | {:<54} |\n".format(nominal.currency.lower()))

            if "firstTradeDate" in iJSON.keys() and iJSON["firstTradeDate"]:
                info.append("| First trade date:                                           | {:<54} |\n".format(iJSON["firstTradeDate"].replace("T", " ").replace("Z", "")))

            if "lastTradeDate" in iJSON.keys() and iJSON["lastTradeDate"]:
                info.append("| Last trade date:                                            | {:<54} |\n".format(iJSON["lastTradeDate"].replace("T", " ").replace("Z", "")))

            if "expirationDate" in iJSON.keys() and iJSON["expirationDate"]:
                info.append("| Date of expiration:                                         | {:<54} |\n".format(iJSON["expirationDate"].replace("T", " ").replace("Z", "")))

            if "stateRegDate" in iJSON.keys() and iJSON["stateRegDate"]:
                info.append("| State registration date:                                    | {:<54} |\n".format(iJSON["stateRegDate"].replace("T", " ").replace("Z", "")))

            if "placementDate" in iJSON.keys() and iJSON["placementDate"]:
                info.append("| Placement date:                                             | {:<54} |\n".format(iJSON["placementDate"].replace("T", " ").replace("Z", "")))

            if iJSON.get("maturityDate"):
                if iJSON["type"] == "Bonds":
                    stamp = DecodeBondMaturity(iJSON)
                    maturity_label = stamp.strftime(TKS_PRINT_DATE_TIME_FORMAT) if stamp is not None else "N/A"

                else:
                    maturity_label = iJSON["maturityDate"].replace("T", " ").replace("Z", "")

                info.append(f"| Maturity date:                                              | {maturity_label:<54} |\n")

            if "perpetualFlag" in iJSON:
                info.append(f"| Perpetual bond:                                             | {_FlagLabel(iJSON['perpetualFlag']):<54} |\n")

            if "otcFlag" in iJSON and (iJSON["type"] == "Bonds" or iJSON["otcFlag"] is True):
                info.append(f"| Over-the-counter (OTC) securities:                          | {_FlagLabel(iJSON['otcFlag']):<54} |\n")

            iExt = None
            if iJSON["type"] == "Bonds":
                size = f"{iJSON.get('issueSize', 'N/A')} / {iJSON.get('issueSizePlan', 'N/A')}"
                par = f"{nominal.amount:.2f} {nominal.currency.lower()}" if nominal else "N/A"
                info.extend([
                    splitLine,
                    f"| Bond issue (size / plan):                                   | {size:<54} |\n",
                    f"| Nominal price (100%):                                       | {par:<54} |\n",
                ])

                if "floatingCouponFlag" in iJSON.keys():
                    info.append("| Floating coupon:                                            | {:<54} |\n".format(_FlagLabel(iJSON["floatingCouponFlag"])))

                if "amortizationFlag" in iJSON.keys():
                    info.append("| Amortization:                                               | {:<54} |\n".format(_FlagLabel(iJSON["amortizationFlag"])))

                info.append(splitLine)

                if "couponQuantityPerYear" in iJSON.keys() and iJSON["couponQuantityPerYear"]:
                    info.append("| Number of coupon payments per year:                         | {:<54} |\n".format(iJSON["couponQuantityPerYear"]))

                if iJSON["figi"]:
                    pricing = self._CollectBond(iJSON)
                    iExt = pd.DataFrame([pricing], dtype=object, index=[iJSON["ticker"]])
                    iExt.attrs["incomplete_schedules"] = self._incomplete_schedules

                    for key, label in (
                        ("days_to_maturity", "Calendar days to maturity"),
                        ("coupon_rate_pct", "Contractual coupon rate"),
                        ("current_coupon_yield_pct", "Next coupon / clean price"),
                        ("yield_to_maturity_pct", "Effective annual yield to maturity"),
                    ):
                        value = pricing[key]

                        if pricing[key + "_status"] != "available":
                            display = f"Unavailable ({pricing[key + '_reason']})"

                        else:
                            display = f"{value:.4f}%" if key.endswith("_pct") else str(value)

                        info.append(f"| {label:<58} | {display:<54} |\n")

                if "aciValue" in iJSON:
                    accrued = DecodeBondMoney(iJSON, "aciValue")
                    display = f"{accrued.amount:.2f} {accrued.currency.lower()}" if accrued else "N/A"
                    info.append(f"| Current accumulated coupon income (ACI):                    | {display:<54} |\n")

            if iJSON.get("currentPrice") and iJSON["type"] == "Bonds":
                # Keep the mark and YTM on the same book. The two sides come from the supplied depth.
                info.append(splitLine)
                mark = iExt.iloc[0] if iExt is not None and not iExt.empty else {}
                book = iJSON["currentPrice"]
                sell = book["sell"][0]["price"] if book.get("sell") else None
                buy = book["buy"][0]["price"] if book.get("buy") else None
                change = mark.get("changes")
                close = mark.get("closePricePercent")
                last = mark.get("lastPricePercent")

                if mark.get("clean_price_reason") == "currency_mismatch":
                    nominal = None

                # A supplied display quote can fill an absent mark. It never feeds the YTM calculation.
                if close is None:
                    close = book.get("closePrice")

                if last is None:
                    last = book.get("lastPrice")

                for label, display in (
                    ("Previous close price of the instrument", _BondQuoteLabel(close, nominal, describe=True)),
                    ("Last deal price of the instrument", _BondQuoteLabel(last, nominal, describe=True)),
                    ("Changes between last deal price and last close", "N/A" if change is None else f"{change:.2f}%"),
                    ("Current limit price, min / max", " / ".join(
                        _BondQuoteLabel(mark.get(side), nominal) for side in ("limitDownPercent", "limitUpPercent")
                    )),
                    ("Actual price, sell / buy", " / ".join(_BondQuoteLabel(side, nominal) for side in (sell, buy))),
                ):
                    info.append(f"| {label + ':':<58} | {display:<54} |\n")

            elif iJSON.get("currentPrice"):
                info.append(splitLine)

                currency = iJSON["currency"] if "currency" in iJSON.keys() else ""  # nominal currency for bonds, otherwise currency of instrument
                curPriceSell = iJSON["currentPrice"]["sell"][0]["price"] if iJSON["currentPrice"]["sell"] else 0
                curPriceBuy = iJSON["currentPrice"]["buy"][0]["price"] if iJSON["currentPrice"]["buy"] else 0

                info.extend([
                    "| Previous close price of the instrument:                     | {:<54} |\n".format("{}{}".format(
                        "{}".format(iJSON["currentPrice"]["closePrice"]).rstrip("0").rstrip(".") if iJSON["currentPrice"]["closePrice"] is not None else "N/A",
                        " {}".format(currency),
                    )),
                    "| Last deal price of the instrument:                          | {:<54} |\n".format("{}{}".format(
                        "{}".format(iJSON["currentPrice"]["lastPrice"]).rstrip("0").rstrip(".") if iJSON["currentPrice"]["lastPrice"] is not None else "N/A",
                        " {}".format(currency),
                    )),
                    "| Changes between last deal price and last close              | {:<54} |\n".format(
                        "{:.2f}%{}".format(
                            iJSON["currentPrice"]["changes"],
                            " ({}{:.2f} {})".format(
                                "+" if iJSON["currentPrice"]["lastPrice"] > iJSON["currentPrice"]["closePrice"] else "",
                                iJSON["currentPrice"]["lastPrice"] - iJSON["currentPrice"]["closePrice"],
                                currency
                            ),
                        ) if iJSON["currentPrice"].get("changes") is not None else "N/A"
                    ),
                    "| Current limit price, min / max:                             | {:<54} |\n".format("{}{} / {}{}".format(
                        "{}".format(iJSON["currentPrice"]["limitDown"]).rstrip("0").rstrip(".") if iJSON["currentPrice"]["limitDown"] is not None else "N/A",
                        " {}".format(currency),
                        "{}".format(iJSON["currentPrice"]["limitUp"]).rstrip("0").rstrip(".") if iJSON["currentPrice"]["limitUp"] is not None else "N/A",
                        " {}".format(currency),
                    )),
                    "| Actual price, sell / buy:                                   | {:<54} |\n".format("{}{} / {}{}".format(
                        "{}".format(curPriceSell).rstrip("0").rstrip(".") if curPriceSell != 0 else "N/A",
                        " {}".format(currency),
                        "{}".format(curPriceBuy).rstrip("0").rstrip(".") if curPriceBuy != 0 else "N/A",
                        " {}".format(currency),
                    )),
                ])

            if "lot" in iJSON.keys():
                info.append("| Minimum lot to buy:                                         | {:<54} |\n".format(iJSON["lot"] or "N/A"))

            if iJSON.get("step"):
                step = (
                    _BondQuoteLabel(iJSON["step"], None, describe=True) if iJSON["type"] == "Bonds"
                    else "{} {}".format(iJSON["step"], iJSON.get("currency", ""))
                )
                info.append(f"| Minimum price increment (step):                             | {step:<54} |\n")

            # Add bond payment calendar:
            if iExt is not None:
                strCalendar = self.ShowBondsCalendar(extBonds=iExt, show=False)   # bond payment calendar
                info.extend(["\n#", strCalendar])

            infoText += "".join(info)

            if show and not onlyFiles:
                uLogger.info("{}".format(infoText))

            if self.infoFile is not None and (show or onlyFiles):
                with open(self.infoFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(
                    f"📄 Info about instrument with ticker [{iJSON['ticker']}] and FIGI [{iJSON['figi']}] saved to file: [{os.path.abspath(self.infoFile)}]"
                )

                if self.useHTMLReports:
                    htmlFilePath = self.infoFile.replace(".md", ".html") if self.infoFile.endswith(".md") else self.infoFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Main information", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 Report also converted to HTML file: [{os.path.abspath(htmlFilePath)}]")

        return infoText

    def ResolveInstrument(
        self, *, ticker: str = "", figi: str = "", uid: str = "", class_code: str = "", classCode: str | None = None,
    ) -> dict:
        """Select one listing by all supplied keys or raise InstrumentSelectionError.

        Use a broker UID or FIGI for automation. A qualified ticker such as
        T:TQBR is equivalent to ticker="T", classCode="TQBR". The class_code
        spelling is also accepted. All explicit classes must agree.
        No previous selection contributes to this request.
        """

        self._ticker = self._figi = self._uid = self._class_code = ""
        self._selection_used = True
        board = _TradingClass(class_code, classCode)
        self._ticker, self._figi = ticker.upper(), figi
        self._uid, self._class_code = uid, board
        self._selection_used = False

        return self._SelectedInstrument()

    def _SelectedInstrument(self) -> dict:
        """Pin the unique row. The next explicit setter starts a fresh request."""

        if not self._selection_used:
            self._RefreshInstrumentCatalogue()

        self._selection_used = True
        if self._instrument_cache is not None and self._instrument_cache.scope != self.server:
            raise _OrderScopeChanged("Instrument catalogue belongs to a different broker endpoint.")

        if not self.iList:
            self.iList = self.Listing()

        row = _ResolveInstrument(
            self.iList, ticker=self._ticker, figi=self._figi, uid=self._uid, class_code=self._class_code,
            aliases=getattr(self, "aliases", {}),
        )

        if row.get("ticker") in TKS_TICKERS_OR_FIGI_EXCLUDED or row.get("figi") in TKS_TICKERS_OR_FIGI_EXCLUDED:
            raise InstrumentSelectionError("NotFound")

        self._ticker, self._figi = row["ticker"], row.get("figi", "")
        self._uid, self._class_code = row.get("uid", ""), row.get("classCode", "")

        return _deepcopy(dict(row, figi=self._figi))

    def _SearchSelected(self, request_price: bool, show: bool) -> dict:
        """Enrich a copy without persisting transient prices in the catalogue."""

        try:
            instrument = self._SelectedInstrument()

        except InstrumentSelectionError as error:
            if error.reason == "NotFound" and not show and (not request_price or _PIN_ORDER_BOOK.get()):
                return {}

            raise

        if request_price:
            quote = self.GetCurrentPrices(show=False)
            close, last = quote.get("closePrice"), quote.get("lastPrice")
            quote["changes"] = 100 * (last - close) / close if close and last is not None else None
            instrument["currentPrice"] = quote

        if show:
            self.ShowInstrumentInfo(iJSON=instrument, show=True)

        return instrument

    def SearchByTicker(self, requestPrice: bool = False, show: bool = False) -> dict:
        """Find the selected ticker with all explicit constraints. Never pick a venue implicitly."""

        return self._SearchSelected(requestPrice, show) if self._ticker else {}

    def SearchByFIGI(self, requestPrice: bool = False, show: bool = False) -> dict:
        """Find the exact FIGI or UID and enforce any accompanying ticker or trading class."""

        return self._SearchSelected(requestPrice, show) if self._figi or self._uid else {}

    def _MatchesListing(self, evidence: dict, selected: dict, *, allow_omission: bool = False) -> bool:
        """Validate all echoed fields. A shared FIGI alone cannot confirm a listing."""

        if not _OrderInstrumentMatches(evidence, selected):
            return False

        uid = selected.get("uid")
        if allow_omission and not any(
            name in evidence for name in ("instrumentUid", "uid", "instrumentId", "figi", "ticker", "classCode")
        ):
            return True

        if uid and _SharedFIGI(getattr(self, "iList", None) or {}, selected.get("figi", "")):
            return uid in (evidence.get("instrumentUid"), evidence.get("uid"), evidence.get("instrumentId"))

        return True

    def _ReadOrderBook(self, instrument_id: str) -> dict:
        """Read the selected book without rounding prices for human display."""

        self.body = json.dumps({"instrumentId": instrument_id, "depth": self.depth})
        url = self.server + "/tinkoff.public.invest.api.contract.v1.MarketDataService/GetOrderBook"

        return self.SendAPIRequest(url, reqType="POST")

    def GetCurrentPrices(self, show: bool = True) -> dict:
        """
        Get and show Depth of Market with current prices of the instrument as dictionary. Result example with `depth` 5:
        `{"buy": [{"price": 1243.8, "quantity": 193},
                  {"price": 1244.0, "quantity": 168},
                  {"price": 1244.8, "quantity": 5},
                  {"price": 1245.0, "quantity": 61},
                  {"price": 1245.4, "quantity": 60}],
          "sell": [{"price": 1243.6, "quantity": 8},
                   {"price": 1242.6, "quantity": 10},
                   {"price": 1242.4, "quantity": 18},
                   {"price": 1242.2, "quantity": 50},
                   {"price": 1242.0, "quantity": 113}],
          "limitUp": 1619.0, "limitDown": 903.4, "lastPrice": 1243.8, "closePrice": 1263.0}`, where parameters mean:
        - buy: list of dicts with Sellers prices, see also: https://tinkoff.github.io/investAPI/marketdata/#order
        - sell: list of dicts with Buyers prices,
            - price: price of 1 instrument (to get the cost of the lot, you need to multiply it by the lot of size of the instrument),
            - quantity: volume value by current price in lots,
        - limitUp: current trade session limit price, maximum,
        - limitDown: current trade session limit price, minimum,
        - lastPrice: last deal price of the instrument,
        - closePrice: previous trade session close price of the instrument.

        See also: `SearchByTicker()` and `SearchByFIGI()`.
        REST API: https://developer.tbank.ru/invest/api/market-data-service-get-order-book
        Bid and ask levels decode both quotation components before conversion to
        the legacy float. Large prices may still exceed floating-point precision.
        Missing or malformed quotation components raise TypeError or ValueError.

        :param show: if `True` then print DOM to log and console.
        :return: orders book dict with lists of current buy and sell prices: `{"buy": [{"price": x1, "quantity": y1, ...}], "sell": [....]}`.
                 Conflicting or incomplete responses raise an error. A valid empty book is represented by:
                 `{"buy": [], "sell": [], "limitUp": None, "limitDown": None, "lastPrice": None, "closePrice": None}`.
        """
        prices = {"buy": [], "sell": [], "limitUp": None, "limitDown": None, "lastPrice": None, "closePrice": None}

        if self.depth < 1:
            uLogger.error("❌ Depth of Market (DOM) value must be ≥ 1!")
            raise Exception("Incorrect value")

        if not (self._ticker or self._figi or self._uid):
            uLogger.error("❌ Either `ticker` or `figi` must be defined!")
            raise Exception("Ticker or FIGI required")

        catalogue = self.iList or {}
        if catalogue or not self._figi:
            expected = self._SelectedInstrument()

        else:
            expected = {"figi": self._figi}

        if expected:
            pricesResponse = self._ReadOrderBook(_ListingKey(expected))
            if (not isinstance(pricesResponse, dict) or _PartialReport(pricesResponse)
                    or "error" in pricesResponse or not (pricesResponse.get("figi") or pricesResponse.get("instrumentUid"))):
                raise IncompleteQuery("Incomplete or unidentified order book")

            if pricesResponse and not ("code" in pricesResponse.keys() or "message" in pricesResponse.keys() or "description" in pricesResponse.keys()):
                # A standalone FIGI lookup may predate UID support in the local catalogue.
                uid = pricesResponse.get("instrumentUid")

                if (
                    not _PIN_ORDER_BOOK.get() and not expected.get("uid")
                    and pricesResponse.get("figi") == expected["figi"]
                    and isinstance(uid, str) and uid and uid.strip() == uid
                    and not any(
                        entry.get("uid") == uid and entry.get("figi") != expected["figi"]
                        for section in TKS_INSTRUMENTS for entry in catalogue.get(section, {}).values()
                    )
                ):
                    expected["uid"] = uid

                if not self._MatchesListing(pricesResponse, expected):
                    raise ValueError("The order book FIGI or UID or price currency does not match the requested instrument")

                # Preserve native ticks until the final conversion to the classic float fields.
                for side, field in (("buy", "asks"), ("sell", "bids")):
                    if not isinstance(pricesResponse.get(field), list):
                        raise IncompleteQuery("Invalid order book side. Expected a list of price levels.")

                    prices[side] = [
                        {
                            "price": float(DecodeQuotation(item["price"], unit="native").value),
                            "quantity": _RequireLots(_SignedCount(item, "quantity"), warn=False),
                        }
                        for item in pricesResponse[field]
                    ]

                for field in ("limitUp", "limitDown", "lastPrice", "closePrice"):
                    if field in pricesResponse:
                        prices[field] = float(DecodeQuotation(pricesResponse[field], unit="native").value)
                    elif field in ("limitUp", "limitDown"):
                        prices[field] = None

            else:
                raise IncompleteQuery("The broker did not return an order book")

            if show:
                if prices["buy"] or prices["sell"]:
                    info = [
                        "Orders book actual at [{}] (UTC)\nTicker: [{}], FIGI: [{}], Depth of Market: [{}]\n".format(
                            datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT),
                            self._ticker,
                            self._figi,
                            self.depth,
                        ),
                        "-" * 60, "\n",
                        "             Orders of Buyers | Orders of Sellers\n",
                        "-" * 60, "\n",
                        "        Sell prices (volumes) | Buy prices (volumes)\n",
                        "-" * 60, "\n",
                    ]

                    if not prices["buy"]:
                        info.append("                              | No orders!\n")
                        sumBuy = 0

                    else:
                        sumBuy = sum([x["quantity"] for x in prices["buy"]])
                        maxMinSorted = sorted(prices["buy"], key=lambda k: k["price"], reverse=True)
                        for item in maxMinSorted:
                            info.append("                              | {} ({})\n".format(item["price"], item["quantity"]))

                    if not prices["sell"]:
                        info.append("No orders!                    |\n")
                        sumSell = 0

                    else:
                        sumSell = sum([x["quantity"] for x in prices["sell"]])
                        for item in prices["sell"]:
                            info.append("{:>29} |\n".format("{} ({})".format(item["price"], item["quantity"])))

                    info.extend([
                        "-" * 60, "\n",
                        "{:>29} | {}\n".format("Total sell: {}".format(sumSell), "Total buy: {}".format(sumBuy)),
                        "-" * 60, "\n",
                    ])

                    infoText = "".join(info)

                    uLogger.info(f"📈 Current prices in order book:\n\n{infoText}")

                else:
                    uLogger.info(f"ℹ️ Instrument: ticker [{self._ticker}], FIGI [{self._figi}]. Order book is currently empty.")

        return prices

    def ShowInstrumentsInfo(self, show: bool = True, onlyFiles=False) -> str:
        """
        This method get and show information about all available broker instruments for current user account.
        If `instrumentsFile` string is not empty then also save information to this file.

        :param show: if `True` then print results to console, if `False` — print only to file.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: multi-lines string with all available broker instruments.
        """
        if not self.iList:
            self.iList = self.Listing()

        info = [
            "# All available instruments from Tinkoff Broker server for current user token\n\n",
            "* **Actual on date:** [{} UTC]\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
        ]

        # add instruments count by type:
        for iType in self.iList.keys():
            info.append("* **{}:** [{}]\n".format(iType, len(self.iList[iType])))

        # Keep the original table when a FIGI already identifies every row.
        figis = Counter(row.get("figi") for section in self.iList.values() for row in section.values())
        show_keys = any(not figi or count > 1 for figi, count in figis.items())
        headerLine = "| Ticker       | Full name                                                 | FIGI         | Cur | Lot     | Step       |"
        splitLine = "|--------------|-----------------------------------------------------------|--------------|-----|---------|------------|"
        if show_keys:
            headerLine += " Class | UID |"
            splitLine += "-------|-----|"

        for iType, section in self.iList.items():
            info.extend([f"\n\n## {iType} available. Total: [{len(section)}]\n\n", headerLine, "\n", splitLine, "\n"])

            for row in section.values():
                name = row["name"]
                if len(name) > 57:
                    name = name[:54] + "..."

                step = _PriceText(row["step"], minimum=0) if row["step"] > 0 else 0
                line = "| {:<12} | {:<57} | {:<12} | {:<3} | {:<7} | {:<10} |".format(
                    row["ticker"], name, row.get("figi") or "", row["currency"], row["lot"] or "N/A", step,
                )
                if show_keys:
                    line += " {} | {} |".format(row.get("classCode", ""), row.get("uid", ""))

                info.append(line + "\n")

        infoText = "".join(info)

        if show and not onlyFiles:
            uLogger.info(infoText)

        if self.instrumentsFile and (show or onlyFiles):
            with open(self.instrumentsFile, "w", encoding="UTF-8") as fH:
                fH.write(infoText)

            uLogger.info(f"📄 List of all available instruments saved to file: [{os.path.abspath(self.instrumentsFile)}]")

            if self.useHTMLReports:
                htmlFilePath = self.instrumentsFile.replace(".md", ".html") if self.instrumentsFile.endswith(".md") else self.instrumentsFile + ".html"
                with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                    fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="List of instruments", commonCSS=COMMON_CSS, markdown=infoText))

                uLogger.info(f"🌐 Report also converted to HTML file: [{os.path.abspath(htmlFilePath)}]")

        return infoText

    def SearchInstruments(self, pattern: str, show: bool = True, onlyFiles=False) -> dict:
        """
        Search tickers, FIGIs and instrument names with a case-insensitive regular expression.
        If `searchResultsFile` string is not empty then also save information to this file.

        :param pattern: Python regular expression. Use `re.escape(text)` for a literal substring search.
                        An empty expression matches all instruments.
        :param show: if `True` then print results to console, if `False` — return list of result only.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: dictionaries grouped by instrument type and ticker.
        :raises InvalidSearchPattern: if the expression is invalid, before loading the catalogue.
        """

        compiled_pattern = _CompileInstrumentSearch(pattern)

        if not self.iList:
            self.iList = self.Listing()

        searchResults = {iType: {} for iType in self.iList}  # same as iList but will contain only filtered instruments

        for iType in self.iList:
            for storage_key, instrument in self.iList[iType].items():
                fields = [instrument.get(key, "") for key in ("ticker", "figi", "name", "uid", "classCode")]
                if compiled_pattern.search(" ".join(fields[:3])) or any(compiled_pattern.search(value) for value in fields if value):
                    searchResults[iType][storage_key] = instrument

        resultsLen = sum([len(searchResults[iType]) for iType in searchResults])
        info = [
            "# Search results\n\n",
            "* **Actual on date:** [{} UTC]\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
            "* **Search pattern:** [{}]\n".format(pattern),
            "* **Found instruments:** [{}]\n\n".format(resultsLen),
            '**Note:** you can view info about found instruments with key "--info", e.g.: "tksbrokerapi -t TICKER --info" or "tksbrokerapi -f FIGI --info".\n'
        ]
        infoShort = info[:]

        headerLine = "| Type | Ticker | Full name | FIGI | Class | Currency | UID |\n"
        splitLine = "|---|---|---|---|---|---|---|\n"
        skippedLine = "| ... | ... | ... | ... | ... | ... | ... |\n"

        if resultsLen == 0:
            info.append("\nNo results\n")
            infoShort.append("\nNo results\n")

            uLogger.info("ℹ️ No results found. Try adjusting your search pattern.")

        else:
            for iType in searchResults:
                iTypeValuesCount = len(searchResults[iType].values())
                if iTypeValuesCount > 0:
                    info.extend(["\n## {}: [{}]\n\n".format(iType, iTypeValuesCount), headerLine, splitLine])
                    infoShort.extend(["\n### {}: [{}]\n\n".format(iType, iTypeValuesCount), headerLine, splitLine])

                    for instrument in searchResults[iType].values():
                        info.append("| {:<10} | {:<12} | {:<63}| {:<13}| {} | {} | {} |\n".format(
                            instrument["type"],
                            instrument["ticker"],
                            "{}...".format(instrument["name"][:60]) if len(instrument["name"]) > 63 else instrument["name"],  # right trim for a long string
                            instrument.get("figi") or "N/A", instrument.get("classCode", "N/A"),
                            instrument.get("currency", "N/A"), instrument.get("uid", "N/A"),
                        ))

                    if iTypeValuesCount <= 5:
                        infoShort.extend(info[-iTypeValuesCount:])

                    else:
                        infoShort.extend(info[-5:])
                        infoShort.append(skippedLine)

        infoText = "".join(info)
        infoTextShort = "".join(infoShort)

        if show and not onlyFiles:
            uLogger.info(infoTextShort)
            uLogger.info("ℹ️ You can view details about found instruments using the `--info` key, e.g.: `tksbrokerapi -t IBM --info` or `tksbrokerapi -f BBG000BLNNH6 --info`")

        if self.searchResultsFile and (show or onlyFiles):
            with open(self.searchResultsFile, "w", encoding="UTF-8") as fH:
                fH.write(infoText)

            uLogger.info(f"📄 Full search results saved to file: [{os.path.abspath(self.searchResultsFile)}]")

            if self.useHTMLReports:
                htmlFilePath = self.searchResultsFile.replace(".md", ".html") if self.searchResultsFile.endswith(".md") else self.searchResultsFile + ".html"
                with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                    fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Search results", commonCSS=COMMON_CSS, markdown=infoText))

                uLogger.info(f"🌐 Report also converted to HTML file: [{os.path.abspath(htmlFilePath)}]")

        return searchResults

    def GetUniqueFIGIs(self, instruments: list[str]) -> list:
        """Return only FIGIs that uniquely identify a listing in the loaded catalogue.

        A shared FIGI cannot preserve a selected trading UID. Such omissions are
        reported in instrumentIssues. Pass UIDs directly to price and bond reports.
        """

        figis, _ = self._ResolveTargets(instruments)

        return figis

    def _ResolveTargets(
        self, instruments: list[str], *, allow_uid: bool = False, closing: bool = False,
    ) -> tuple[list[str], int]:
        """Keep every unresolved target visible without borrowing a previous selection."""

        figis = {}
        issues = []
        self.instrumentIssues = ()

        self._RefreshInstrumentCatalogue()
        for number, target in enumerate(instruments, start=1):
            try:
                if isinstance(target, _ExactFIGI):
                    row = _ResolveInstrument(self.iList, figi=target)

                elif isinstance(target, _ExactUID):
                    row = _ResolveInstrument(self.iList, uid=target)

                else:
                    row = _ResolveInstrument(self.iList, symbol=target, aliases=getattr(self, "aliases", {}))

                if (row.get("figi") in TKS_TICKERS_OR_FIGI_EXCLUDED or row["ticker"] in TKS_TICKERS_OR_FIGI_EXCLUDED):
                    raise InstrumentSelectionError("NotFound")

                if not allow_uid and row.get("figi") and _SharedFIGI(self.iList, row["figi"]):
                    issues.append(f"Shared FIGI [{row['figi']}]. Use the listing UID [{row.get('uid', '')}].")
                    continue

                if not row.get("figi") and (not allow_uid or closing):
                    if closing:
                        issues.append(f"No verified FIGI for --close-trades item {number}.")

                    else:
                        issues.append(f"No FIGI for UID [{row.get('uid', '')}].")
                    continue

            except InstrumentSelectionError as error:
                if closing and error.reason != "Ambiguous":
                    # Never echo an unverified identifier in a close command.
                    issues.append(f"{error.reason} for --close-trades item {number}. Check the ticker, class or exact ID.")
                    continue

                issues.append(_InstrumentNotice(
                    target, error, sandbox=self.server == TKS_SANDBOX_REST_URL,
                    catalogue=self.iList, aliases=getattr(self, "aliases", {}),
                ))
                continue

            key = _ListingKey(row) if allow_uid else row["figi"]
            figis[type(key), key] = key

        self.instrumentIssues = tuple(issues)

        if issues and self._cli_writes is None:
            uLogger.warning("Unresolved instruments: %s", "\n".join(issues))

        return list(figis.values()), len(issues)

    @_PreserveSelection
    def GetListOfPrices(self, instruments: list[str], show: bool = False, onlyFiles=False) -> list[dict]:
        """
        This method get, maybe show and return prices of list of instruments. WARNING! This is potential long operation!

        See limits: https://tinkoff.github.io/investAPI/limits/

        If `pricesFile` string is not empty then also save information to this file.

        :param instruments: Tickers, qualified tickers such as `T:TQBR`, FIGIs or UIDs.
        :param show: if `True` then prints prices to console, if `False` — prints only to file `pricesFile`.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: list of instruments looks like `[{some ticker info, "currentPrice": {current prices}}, {...}, ...]`.
                 One item is dict returned by `SearchByTicker()` or `SearchByFIGI()` methods.
        """
        if instruments is None or not instruments:
            uLogger.error("❌ You must define at least one ticker or FIGI to request actual prices!")
            raise Exception("Ticker or FIGI required")

        self._invalid_books = ()
        targets, _ = self._ResolveTargets(instruments, allow_uid=True)

        if self.moreDebug:
            uLogger.debug("Requesting prices list from broker server...")

        iList = []  # trying to get info and current prices about all unique instruments:
        for target in targets:
            self._UseFIGI(target)

            try:
                iData = self.SearchByFIGI(requestPrice=True, show=False)

            except TransportError as error:
                if error.kind != TransportErrorKind.INVALID_PAYLOAD:
                    raise

                self._invalid_books += (f"{target} / {self._figi}" if self._figi and self._figi != target else target,)
                continue

            except (IncompleteQuery, ValueError, KeyError, TypeError, ArithmeticError):
                self._invalid_books += (f"{target} / {self._figi}" if self._figi and self._figi != target else target,)
                continue

            if not iData:
                self.instrumentIssues += (f"Instrument unavailable [{target}].",)
                continue

            iList.append(iData)

        if self._invalid_books:
            self.instrumentIssues += tuple(f"Invalid order book [{target}]." for target in self._invalid_books)
            if self._cli_writes is None:
                uLogger.warning("Invalid order books: %s", ", ".join(self._invalid_books))

        if iList:
            self.ShowListOfPrices(iList, show, onlyFiles)

        return iList

    def ShowListOfPrices(self, iList: list, show: bool = True, onlyFiles=False) -> str:
        """
        Show current prices with at least two decimal places in both Markdown and HTML.
        Keep the available quote precision. Percentage changes use two decimal places.

        :param iList: list of instruments looks like `[{some ticker info, "currentPrice": {current prices}}, {...}, ...]`.
                      One item is dict returned by `SearchByTicker(requestPrice=True)` or by `SearchByFIGI(requestPrice=True)` methods.
        :param show: if `True` then prints prices to console, if `False` — prints only to file `pricesFile`.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: multilines text in Markdown format as a table contains current prices.
        """
        infoText = ""

        if show or self.pricesFile or onlyFiles:
            info = [
                "# Current prices\n\n* **Actual on date:** [{} UTC]\n\n".format(datetime.now(tzutc()).strftime("%Y-%m-%d %H:%M")),
                "| Ticker       | FIGI         | Type       | Prev. close | Last price  | Chg. %   | Day limits min/max  | Actual sell / buy   | Curr. | Class | UID |\n",
                "|--------------|--------------|------------|-------------|-------------|----------|---------------------|---------------------|-------|-------|-----|\n",
            ]

            for item in iList:
                info.append("| {:<12} | {:<12} | {:<10} | {:>11} | {:>11} | {:>8} | {:>19} | {:>19} | {:<5} | {} | {} |\n".format(
                    item["ticker"],
                    item["figi"] or "UID " + item["uid"],
                    item["type"],
                    _PriceText(item["currentPrice"]["closePrice"]),
                    _PriceText(item["currentPrice"]["lastPrice"]),
                    ("{}{:.2f}%".format("+" if item["currentPrice"]["changes"] > 0 else "", float(item["currentPrice"]["changes"]))
                     if item["currentPrice"]["changes"] is not None else "N/A"),
                    "{} / {}".format(
                        _PriceText(item["currentPrice"]["limitDown"]),
                        _PriceText(item["currentPrice"]["limitUp"]),
                    ),
                    "{} / {}".format(
                        _PriceText(item["currentPrice"]["sell"][0]["price"]) if item["currentPrice"]["sell"] else "N/A",
                        _PriceText(item["currentPrice"]["buy"][0]["price"]) if item["currentPrice"]["buy"] else "N/A",
                    ),
                    item["currency"], item.get("classCode", ""), item.get("uid", ""),
                ))

            infoText = "".join(info)

            if show and not onlyFiles:
                uLogger.info(f"ℹ️ Prices by trading instrument:\n{infoText}")

            if self.pricesFile and (show or onlyFiles):
                with open(self.pricesFile, "w", encoding="UTF-8", newline="\n") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 Price list saved to file: [{os.path.abspath(self.pricesFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.pricesFile.replace(".md", ".html") if self.pricesFile.endswith(".md") else self.pricesFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8", newline="\n") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Current prices", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 Report also converted to HTML file: [{os.path.abspath(htmlFilePath)}]")

        return infoText

    def RequestTradingStatus(self) -> dict:
        """
        Requesting trading status for the instrument defined by `figi` variable.

        REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/MarketDataService/MarketDataService_GetTradingStatus

        Documentation: https://tinkoff.github.io/investAPI/marketdata/#gettradingstatusrequest

        :return: dictionary with trading status attributes. Response example:
                 `{"figi": "TCS00A103X66", "tradingStatus": "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING",
                  "limitOrderAvailableFlag": false, "marketOrderAvailableFlag": false, "apiTradeAvailableFlag": true}`
        """
        if not (self._figi or self._uid or self._ticker):
            raise InstrumentSelectionError("NotFound")

        if self.moreDebug:
            uLogger.debug("Requesting trading status, FIGI: [{}]. Please wait...".format(self._figi))

        expected = self._SelectedInstrument() if getattr(self, "iList", None) else {"figi": self._figi}
        self.body = json.dumps({"instrumentId": _ListingKey(expected)})
        tradingStatusURL = self.server + r"/tinkoff.public.invest.api.contract.v1.MarketDataService/GetTradingStatus"
        tradingStatus = self.SendAPIRequest(tradingStatusURL, reqType="POST")
        if (not isinstance(tradingStatus, dict) or _PartialReport(tradingStatus)
                or "code" in tradingStatus or "error" in tradingStatus):
            raise IncompleteQuery("Incomplete trading status.")

        if not self._MatchesListing(tradingStatus, expected):
            raise IncompleteQuery("Trading status belongs to a different instrument.")

        if self.moreDebug:
            uLogger.debug("Records about current trading status successfully received")

        return tradingStatus

    def RequestPortfolio(self) -> dict:
        """
        Requesting actual user's portfolio for current `accountId`.

        REST API for user portfolio: https://tinkoff.github.io/investAPI/swagger-ui/#/OperationsService/OperationsService_GetPortfolio

        Documentation: https://tinkoff.github.io/investAPI/operations/#portfoliorequest

        :return: dictionary with user's portfolio.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if self.moreDebug:
            uLogger.debug("Requesting user's portfolio. Please wait...")

        self.body = json.dumps({"accountId": self.accountId})
        portfolioURL = self.server + r"/tinkoff.public.invest.api.contract.v1.OperationsService/GetPortfolio"
        rawPortfolio = self.SendAPIRequest(portfolioURL, reqType="POST")

        if self.moreDebug:
            uLogger.debug("Records about user's portfolio successfully received")

        return rawPortfolio

    def RequestPositions(self) -> dict:
        """
        Requesting open positions by currencies and instruments for current `accountId`.

        REST API for open positions: https://tinkoff.github.io/investAPI/swagger-ui/#/OperationsService/OperationsService_GetPositions

        Documentation: https://tinkoff.github.io/investAPI/operations/#positionsrequest

        :return: dictionary with open positions by instruments.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if self.moreDebug:
            uLogger.debug("Requesting open positions in currencies and instruments. Please wait...")

        self.body = json.dumps({"accountId": self.accountId})
        positionsURL = self.server + r"/tinkoff.public.invest.api.contract.v1.OperationsService/GetPositions"
        rawPositions = self.SendAPIRequest(positionsURL, reqType="POST")

        if self.moreDebug:
            uLogger.debug("Records about current open positions successfully received")

        return rawPositions

    def RequestPendingOrders(self) -> list:
        """
        Request active regular orders for the current `accountId`.

        REST API: https://developer.tbank.ru/invest/api/orders-service-get-orders

        :return: list of dictionaries with active orders in the provider's format.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if self.moreDebug:
            uLogger.debug("Requesting active orders. Please wait...")

        self.body = json.dumps({"accountId": self.accountId})
        ordersURL = self.server + r"/tinkoff.public.invest.api.contract.v1.OrdersService/GetOrders"
        rawResponse = self.SendAPIRequest(ordersURL, reqType="POST")

        orders = _ActiveOrders(rawResponse, "orders", "orderId", self.accountId)

        if self.moreDebug:
            uLogger.debug("[%s] active pending orders received.", len(orders))

        return orders

    def RequestStopOrders(self) -> list:
        """
        Requesting current actual stop orders for current `accountId`.

        REST API for opened stop-orders: https://tinkoff.github.io/investAPI/swagger-ui/#/StopOrdersService/StopOrdersService_GetStopOrders

        Documentation: https://tinkoff.github.io/investAPI/stoporders/#getstopordersrequest

        :return: list of dictionaries with stop orders.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if self.moreDebug:
            uLogger.debug("Requesting stop orders. Please wait...")

        self.body = json.dumps({"accountId": self.accountId})
        stopOrdersURL = self.server + r"/tinkoff.public.invest.api.contract.v1.StopOrdersService/GetStopOrders"
        rawResponse = self.SendAPIRequest(stopOrdersURL, reqType="POST")

        orders = _ActiveOrders(rawResponse, "stopOrders", "stopOrderId", self.accountId)

        if self.moreDebug:
            uLogger.debug("[%s] active stop orders received.", len(orders))

        return orders

    # noinspection PyTypeChecker
    @_PreserveSelection
    def Overview(self, show: bool = False, details: str = "full", onlyFiles=False) -> dict:
        """
        Get portfolio: all open positions, orders, some statistics for current `accountId`.
        If `overviewFile`, `overviewDigestFile`, `overviewPositionsFile`, `overviewOrdersFile`, `overviewAnalyticsFile`
        and `overviewBondsCalendarFile` are defined, then also save information to file.

        WARNING! It is not recommended to run this method too many times in a loop! The server receives
        many requests about the state of the portfolio, and then, based on the received data, a large number
        of calculations and statistics are collected.

        :param show: if `False` then only dictionary returns if `True` then shows more debug information.
        :param details: how detailed should the information be?
        - `full` — shows full available information about portfolio status (by default),
        - `positions` — shows only open positions,
        - `orders` — shows active regular orders and stop orders.
        - `digest` — shows a short digest of the portfolio status,
        - `analytics` — shows only the analytics section and the distribution of the portfolio by various categories,
        - `calendar` — shows only the bonds calendar section (if these are present in portfolio).
        :param onlyFiles: if `True`, then does not show the Markdown table in the console but only generates report files.

        :return: raw portfolio and statistics. A position has `None` for unavailable FIFO average,
            expected profit, profit percentage, or RUB valuation when the required input is missing.
            Futures keep the broker profit but lack a capital basis for percentProfit.
            Non-cash closes need a matching custody record. A missing balance
            with an active order leaves the available lot count at zero.
            Active orders keep the reported initial security price in targetPrice.
            An incomplete price leaves targetPrice, baseCurrencyName and percentChanges
            unavailable (None). Read currentPriceUnit and initialPriceUnit separately.
            A zero initial price or a book in points has no cash percentage comparison.
            For bonds and futures the initial unit is unverified. The reported
            currency field alone cannot distinguish settlement money from points.
            Bond stop rows compare clean cash per bond. Missing book or nominal data and
            currency conflicts give currentPrice="N/A" and percentChanges=None.
            Each allocation lists its contributing sources. The analytics flag `allocationComplete`
            checks distinct sources, cash quantities, broker categories and total NAV.
            Native cash reconciles in integer billionths. See stat.fundsNanos for exact total,
            blocked and free amounts in each currency. Legacy funds fields remain floats.
            Unknown reservations leave blocked and free amounts unavailable in fundsNanos.
            Repeated cash identities or conflicting native balances suppress free amounts
            and available lots. Unpriced currencies retain their source and native units.
            A missing or zero lot size leaves lotSize and derived lots at None.
            Positions retain their native quantities and cannot authorize a close.
            Converted and accrued valuations retain the absolute RUB tolerance of 1e-8.
            Complete spot subtotals and NAV from the same RUB response reconcile in nanos.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        self._RefreshInstrumentCatalogue()
        view = {
            "raw": {  # --- raw portfolio responses from broker with user portfolio data:
                "headers": {},  # list of dictionaries, response headers without the "positions" section
                "Currencies": [],  # list of dictionaries, open trades with currencies from the "positions" section
                "Shares": [],  # list of dictionaries, open trades with shares from the "positions" section
                "Bonds": [],  # list of dictionaries, open trades with bonds from the "positions" section
                "Etfs": [],  # list of dictionaries, open trades with etfs from the "positions" section
                "Futures": [],  # list of dictionaries, open trades with futures from the "positions" section
                "positions": {},  # raw response from broker: dictionary with current available or blocked currencies and instruments for the client
                "orders": [],  # raw response from broker: list of dictionaries with all pending (market) orders
                "stopOrders": [],  # raw response from broker: list of dictionaries with all stop orders
                "currenciesCurrentPrices": {"rub": {"name": RUBLE_NAME, "currentPrice": 1.}},  # dict with prices of all currencies in RUB
            },
            "stat": {  # --- some statistics calculated using "raw" sections:
                "portfolioCostRUB": 0.,  # portfolio cost in RUB (Russian Rouble)
                "availableRUB": 0.,  # available rubles (without other currencies)
                "blockedRUB": 0.,  # blocked sum in Russian Rouble
                "totalChangesRUB": 0.,  # changes for all open trades in RUB
                "totalChangesPercentRUB": 0.,  # changes for all open trades in percents
                "allCurrenciesCostRUB": 0.,  # costs of all currencies (include rubles) in RUB
                "sharesCostRUB": 0.,  # costs of all shares in RUB
                "bondsCostRUB": 0.,  # costs of all bonds in RUB
                "etfsCostRUB": 0.,  # costs of all etfs in RUB
                "futuresCostRUB": 0.,  # costs of all futures in RUB
                "Currencies": [],  # list of dictionaries of all currencies statistics
                "Shares": [],  # list of dictionaries of all shares statistics
                "Bonds": [],  # list of dictionaries of all bonds statistics
                "Etfs": [],  # list of dictionaries of all etfs statistics
                "Futures": [],  # list of dictionaries of all futures statistics
                "orders": [],  # list of dictionaries of all pending (market) orders and it's parameters
                "stopOrders": [],  # list of dictionaries of all stop orders and it's parameters
                "blockedCurrencies": {},  # dict with blocked instruments and currencies, e.g. {"rub": 1291.87, "usd": 6.21}
                "blockedInstruments": {},  # dict with blocked  by FIGI, e.g. {}
                "fundsNanos": {},  # exact native amounts before float conversion or FX valuation
                "funds": {},  # dict with free funds for trading (total - blocked), by all currencies, e.g. {"rub": {"total": 10000.99, "totalCostRUB": 10000.99, "free": 1234.56, "freeCostRUB": 1234.56}, "usd": {"total": 250.55, "totalCostRUB": 15375.80, "free": 125.05, "freeCostRUB": 7687.50}}
            },
            "analytics": {  # --- some analytics of portfolio:
                "allocationComplete": False,
                "distrByAssets": {},  # portfolio distribution by assets
                "distrByCompanies": {},  # portfolio distribution by companies
                "distrBySectors": {},  # portfolio distribution by sectors
                "distrByCurrencies": {},  # portfolio distribution by currencies
                "distrByCountries": {},  # portfolio distribution by countries
                "bondsCalendar": None,  # bonds payment calendar as Pandas DataFrame (if these present in portfolio)
            }
        }

        details = details.lower()
        availableDetails = ["full", "positions", "orders", "analytics", "calendar", "digest"]
        if details not in availableDetails:
            details = "full"
            uLogger.debug(f"ℹ️ Requested incorrect `details` value: '{details}'. Allowed values: {', '.join(availableDetails)}. Defaulting to 'full'.")

        if self.moreDebug:
            uLogger.debug("Requesting portfolio of a client. Please wait...")

        portfolioResponse = self.RequestPortfolio()  # current user's portfolio (dict)

        if "code" in portfolioResponse:
            raise RuntimeError("Could not retrieve portfolio: {}".format(portfolioResponse["code"]))

        # A legacy error envelope with no positions produces an empty view, never a close request.
        if not portfolioResponse or ("message" in portfolioResponse and not portfolioResponse.get("positions")):
            uLogger.warning("⚠️ Server returned an empty user portfolio. Please check the token and account ID.")

            return view

        if not _OrderRecordMatches(portfolioResponse, self.accountId):
            raise UnresolvedOrder("Incomplete or conflicting portfolio account. Refresh the portfolio before closing.")

        positionLimits = self.RequestPositions()

        if (
            not _OrderRecordMatches(positionLimits, self.accountId) or "message" in positionLimits
            or type(positionLimits.get("limitsLoadingInProgress", False)) is not bool
            or not all(isinstance(positionLimits.get(key, []), list) for key in ("securities", "futures"))
            or any(
                not _OrderRecordMatches(row, self.accountId)
                for key in ("money", "blocked") if isinstance(positionLimits.get(key), list)
                for row in positionLimits[key] if isinstance(row, dict)
            )
        ):
            raise UnresolvedOrder("Incomplete custody response. Refresh reservations before closing.")

        view["raw"]["positions"] = positionLimits

        view["raw"]["orders"] = self.RequestPendingOrders()
        view["raw"]["stopOrders"] = self.RequestStopOrders()  # current actual stop orders (list)

        # save response headers without the "positions" section:
        for key in portfolioResponse.keys():
            if key != "positions":
                view["raw"]["headers"][key] = portfolioResponse[key]

            else:
                continue

        money_nanos, money_known = _CashAmounts(positionLimits.get("money"))
        cash_complete = money_known
        sources = [
            row.get("positionUid") or row.get("instrumentUid") or row.get("figi") or f"GetPortfolio:{index}"
            for index, row in enumerate(portfolioResponse["positions"])
        ]
        source_counts = Counter(sources)
        disputed_cash = set()
        cash_instruments = {}
        cash_nanos = defaultdict(int)
        cash_position_counts = Counter()
        cash_rates = defaultdict(set)
        currency_catalogue = (self.iList or {}).get("Currencies", {})
        cash_codes = set(money_nanos)

        # Re-sorting and separating given raw instruments and currencies by type: https://tinkoff.github.io/investAPI/operations/#operation
        # Type of instrument must be only one of supported types in TKS_INSTRUMENTS
        for index, item in enumerate(portfolioResponse["positions"]):
            kind = item.get("instrumentType")

            if not kind or kind == "currency" or item.get("figi") == RUBLE_FIGI:
                instrument = _CashInstrument(item, currency_catalogue, cash_codes)

                if not kind and instrument["nominal"]["currency"] == UNKNOWN_CURRENCY:
                    # An untyped security must not turn into a cash holding.
                    continue

                view["raw"]["Currencies"].append(item)
                if any(
                    isinstance(row, dict) and not _OrderRecordMatches(row, self.accountId)
                    for row in (item, item.get("quantity"))
                ):
                    raise UnresolvedOrder("Conflicting cash position. Refresh the portfolio before closing.")

                quantity = _CashNanos(item.get("quantity"))

                if quantity is None:
                    cash_complete = False
                    disputed_cash.add(instrument["nominal"]["currency"])
                    continue

                code = instrument["nominal"]["currency"]

                if source_counts[sources[index]] > 1:
                    disputed_cash.add(code)

                if "quantityLots" in item:
                    reported_nanos = _CashNanos(item["quantityLots"])

                    if instrument["lotSizeKnown"]:
                        conflict = reported_nanos is None or reported_nanos * instrument["lot"] != quantity

                    else:
                        # Without a known lot size only opposing signs prove a contradiction.
                        conflict = reported_nanos is not None and reported_nanos * quantity < 0

                    if conflict:
                        disputed_cash.add(code)
                        cash_complete = False

                if code != UNKNOWN_CURRENCY:
                    cash_nanos[code] += quantity
                    cash_position_counts[code] += 1

                mark = item.get("currentPrice")
                price_nanos = _CashNanos(mark)
                quote_currency = _CurrencyCode(mark.get("currency")) if isinstance(mark, dict) else ""
                price = Fraction(price_nanos, NANOS_PER_UNIT) if price_nanos is not None and quote_currency else None
                cash_instruments[index] = (instrument, quantity, price, quote_currency)

                if code not in ("rub", UNKNOWN_CURRENCY) and price is not None and price > 0 and quote_currency == "rub":
                    cash_rates[code].add((price, instrument["name"]))

            elif kind == "share":
                view["raw"]["Shares"].append(item)

            elif kind == "bond":
                view["raw"]["Bonds"].append(item)

            elif kind == "etf":
                view["raw"]["Etfs"].append(item)

            elif kind == "futures":
                view["raw"]["Futures"].append(item)

            else:
                continue

        rates = {"rub": Fraction(1)}

        for code, candidates in cash_rates.items():
            if len({price for price, _ in candidates}) == 1:
                price, name = min(candidates)
                rates[code] = price
                view["raw"]["currenciesCurrentPrices"][code] = {"name": name, "currentPrice": float(price)}

        blocked_nanos, reservations_known = _CashAmounts(positionLimits.get("blocked"), reserved=True)
        reservations_known = reservations_known and not view["raw"]["positions"].get("limitsLoadingInProgress")
        pooled_cash = {code for code, count in cash_position_counts.items() if count > 1 and blocked_nanos.get(code)}

        # Normalize a split only when both completed custody buckets match portfolio gross exactly.
        custody_gross = money_nanos.copy()
        disputed_cash.update(cash_nanos.keys() - cash_codes if money_known else cash_nanos)
        disputed_cash.update(code for code, amount in blocked_nanos.items() if amount > max(0, cash_nanos.get(code, 0)))

        for code in cash_codes & cash_nanos.keys():
            if money_nanos[code] == cash_nanos[code]:
                continue

            combined = money_nanos[code] + blocked_nanos.get(code, 0)
            if (
                code not in disputed_cash and reservations_known
                and positionLimits.get("limitsLoadingInProgress") is False and combined == cash_nanos[code]
            ):
                custody_gross[code] = combined

            else:
                disputed_cash.add(code)

        view["stat"]["blockedCurrencies"] = {
            code: nanos / NANOS_PER_UNIT for code, nanos in blocked_nanos.items() if nanos
        }

        # Do not pool custody balances or pending lots across listings with the same FIGI.
        custody_sections = defaultdict(set)
        custody_ids = set()
        missing_balances = set()
        portfolio_listings = [
            row if index in cash_instruments else self._PortfolioListing(row)
            for index, row in enumerate(portfolioResponse["positions"])
        ]
        # Unidentified cash can be displayed but must never contribute to a tradable balance.
        exposure_keys = [
            "" if index in cash_instruments and cash_instruments[index][0]["nominal"]["currency"] == UNKNOWN_CURRENCY
            else self._ExposureKey(row)
            for index, row in enumerate(portfolio_listings)
        ]
        portfolio_rows = Counter(exposure_keys)
        single_complete_limit = {}
        tradable_reservations = defaultdict(int)
        freeBalances = defaultdict(int)

        for section in ("securities", "futures"):
            for item in positionLimits.get(section, []):
                item = self._PortfolioListing(item)
                _, balance, blocked = _CustodyCounts(item, self.accountId)
                key = self._ExposureKey(item)

                if "instrumentUid" in item:
                    custody_ids.add((key, item["instrumentUid"]))

                if balance is not None or blocked:
                    custody_sections[key].add(section)

                if balance is None and not item.get("exchangeBlocked"):
                    missing_balances.add(key)

                single_complete_limit[key] = (
                    key not in single_complete_limit and "blocked" in item and "balance" in item
                    and not item.get("exchangeBlocked")
                )

                if blocked:
                    reservations = view["stat"]["blockedInstruments"]
                    reservations[key] = reservations.get(key, 0) + blocked

                    if not item.get("exchangeBlocked"):
                        tradable_reservations[key] += blocked

                if item.get("exchangeBlocked") or balance is not None:
                    freeBalances[key] += 0 if item.get("exchangeBlocked") else balance

        pendingLots = defaultdict(int)
        uncertain_orders = set()
        pending_orders = []

        for order in view["raw"]["orders"]:
            row, remaining = _PendingReservation(self._PortfolioListing(order))
            pending_orders.append(row)

            # A legacy blocked-only observation can constrain a holding, but cannot
            # certify the remainder when another order already claims that instrument.
            key = self._ExposureKey(row)
            if remaining is None or key in missing_balances:
                uncertain_orders.add(key)

            else:
                pendingLots[(key, row["direction"])] += remaining

        view["stat"]["blockedRUB"] = view["stat"]["blockedCurrencies"].get("rub", 0.)

        # Every amount used as a RUB subtotal or denominator must be in the same currency.
        for field in ("totalAmountPortfolio", "totalAmountCurrencies", "totalAmountShares", "totalAmountBonds",
                      "totalAmountEtf", "totalAmountFutures", "totalAmountSp", "totalAmountOptions"):
            currency = (portfolioResponse.get(field) or {}).get("currency")

            if currency and currency.lower() != "rub":
                raise ValueError(f"Overview requires {field} in RUB")

        subtotal = _CashNanos(portfolioResponse.get("totalAmountCurrencies"))

        if subtotal is None:
            raise ValueError("Overview requires a complete totalAmountCurrencies value")

        view["stat"]["allCurrenciesCostRUB"] = subtotal / NANOS_PER_UNIT
        view["stat"]["sharesCostRUB"] = NanoToFloat(portfolioResponse["totalAmountShares"]["units"], portfolioResponse["totalAmountShares"]["nano"])
        view["stat"]["bondsCostRUB"] = NanoToFloat(portfolioResponse["totalAmountBonds"]["units"], portfolioResponse["totalAmountBonds"]["nano"])
        view["stat"]["etfsCostRUB"] = NanoToFloat(portfolioResponse["totalAmountEtf"]["units"], portfolioResponse["totalAmountEtf"]["nano"])
        view["stat"]["futuresCostRUB"] = NanoToFloat(portfolioResponse["totalAmountFutures"]["units"], portfolioResponse["totalAmountFutures"]["nano"])
        # Include reported categories outside the legacy allocation tables in the fallback NAV.
        reported_nav = _CashNanos(portfolioResponse.get("totalAmountPortfolio"))

        if "totalAmountPortfolio" in portfolioResponse and reported_nav is None:
            cash_complete = False

        extra_totals = [_CashNanos(portfolioResponse.get(field)) for field in ("totalAmountSp", "totalAmountOptions")]

        if reported_nav is None:
            components = ("Shares", "Bonds", "Etf", "Futures", "Sp", "Options")
            reported_nav = subtotal

            for key in components:
                field = f"totalAmount{key}"
                nanos = _CashNanos(portfolioResponse.get(field))

                if nanos is None and field in portfolioResponse:
                    cash_complete = False

                reported_nav += nanos or 0

        # Keep wire-scale quantities, accruals and FX exact through all allocations.
        nav = Fraction(reported_nav, NANOS_PER_UNIT)
        view["stat"]["portfolioCostRUB"] = float(nav)
        cash_costs = defaultdict(Fraction)
        held_uids = defaultdict(set)
        held_keys = defaultdict(set)
        folded_figis = set()

        for key, uid in custody_ids:
            held_uids[key].add(uid)
            held_keys[uid].add(key)

        for index, item in enumerate(portfolio_listings):
            is_cash = index in cash_instruments
            kind = "currency" if is_cash else item.get("instrumentType")
            figi = item.get("figi", "")

            if is_cash:
                instrument, native_nanos, cash_price, quote_currency = cash_instruments[index]

            else:
                if kind not in ("share", "etf", "bond", "futures"):
                    continue

                self._UseFIGI(figi)
                self._uid = item.get("instrumentUid") or item.get("uid") or ""

                if not (figi or self._uid) and item.get("ticker"):
                    self._ticker = item["ticker"]
                    self._figi = self.SearchByTicker().get("figi", "")

                try:
                    instrument = self.SearchByFIGI(requestPrice=False)

                except ValueError as error:
                    raise UnresolvedOrder("Conflicting portfolio instrument records.") from error

                if instrument and not _OrderInstrumentMatches(item, instrument):
                    raise UnresolvedOrder("Conflicting portfolio instrument identity.")

                if instrument and not figi:
                    figi = instrument["figi"]

            key = exposure_keys[index] if is_cash else exposure_keys[index] or figi
            # Index both sources. A foreign FIGI can still carry the UID of a holding.
            if (pending_orders or custody_ids) and isinstance(figi, str) and figi:
                folded_figis.add(figi.casefold())

                for uid in (item.get("instrumentUid"), (instrument or {}).get("uid")):
                    if uid:
                        held_uids[key].add(uid)
                        held_keys[uid].add(key)

            if instrument:
                currency = (instrument["currency"] if kind in ("share", "etf", "futures") else instrument["nominal"]["currency"]).lower()
                if is_cash:
                    blocked = None
                    if reservations_known and currency != UNKNOWN_CURRENCY and currency not in pooled_cash:
                        blocked = view["stat"]["blockedCurrencies"].get(currency, 0)

                else:
                    blocked = view["stat"]["blockedInstruments"].get(key, 0)

                volume = NanoToFloat(item["quantity"]["units"], item["quantity"]["nano"])  # available volume of instrument
                reported_lots = _OptionalQuotation(item, "quantityLots")
                lotSize = instrument.get("lot")
                if type(lotSize) is not int or lotSize <= 0:
                    lotSize = None

                lots = volume / lotSize if lotSize is not None else None
                # Preserve a broker count for uncatalogued cash. A known zero lot cannot confirm that count.
                if (is_cash and reported_lots is not None and currency not in disputed_cash
                        and (lotSize is not None or not instrument["metadataResolved"])):
                    lots = reported_lots

                # Native units determine direction even when a lot count cannot be derived.
                direction = "Long" if volume >= 0 else "Short"
                balance = freeBalances.get(key)
                exitDirection = "ORDER_DIRECTION_SELL" if direction == "Long" else "ORDER_DIRECTION_BUY"
                pending = pendingLots[(key, exitDirection)]

                if lotSize is None or key in uncertain_orders or item.get("blocked") or positionLimits.get("limitsLoadingInProgress"):
                    availableLots = 0

                elif is_cash:
                    if (
                        not reservations_known or currency in disputed_cash or currency in pooled_cash
                        or not figi or not instrument["lotSizeKnown"]
                    ):
                        availableLots = 0

                    else:
                        availableLots = _CashLotLimit(item, native_nanos, blocked_nanos.get(currency, 0), lotSize, pending)

                        if balance is not None:
                            availableLots = min(availableLots, max(0, balance if lots >= 0 else -balance) // lotSize)

                elif custody_sections[key] != {"futures" if kind == "futures" else "securities"}:
                    availableLots = 0

                else:
                    availableLots = _PositionLotLimit(
                        item, lotSize, balance, tradable_reservations[key], pending,
                        single_position=portfolio_rows[key] == 1 and bool(single_complete_limit.get(key)),
                    )

                if is_cash:
                    curPrice = Fraction(1) if currency == "rub" else cash_price
                    baseCurrencyName = "rub" if currency == "rub" else quote_currency

                else:
                    mark_nanos = _CashNanos(item.get("currentPrice"))
                    curPrice = Fraction(mark_nanos, NANOS_PER_UNIT) if mark_nanos is not None else None
                    baseCurrencyName = (item.get("currentPrice") or {}).get("currency", "").lower()

                average = _OptionalQuotation(item, "averagePositionPriceFifo")
                profit = _OptionalQuotation(item, "expectedYield")
                quantity_nanos = _CashNanos(item["quantity"])
                accrued_nanos = _CashNanos(item.get("currentNkd"))
                cost = None

                if curPrice is not None and quantity_nanos is not None and (accrued_nanos is not None or not item.get("currentNkd")):
                    unit_price = curPrice + Fraction(accrued_nanos or 0, NANOS_PER_UNIT)
                    cost = unit_price * Fraction(quantity_nanos, NANOS_PER_UNIT)

                quote_code = baseCurrencyName or ("" if is_cash else currency)
                rate = rates.get(quote_code)
                costRUB = cost * rate if cost is not None and rate is not None else None
                percentCostRUB = (100 * costRUB / nav if nav > 0 else 0.) if costRUB is not None else None
                country_code, countryName = _PortfolioCountry(instrument)

                percent_profit = None

                # A futures quote times quantity cannot establish capital committed to a position.
                if kind != "futures" and average is not None and profit is not None:
                    percent_profit = 100 * profit / (average * volume) if average and volume else 0.

                statData = {
                    "source": sources[index],
                    "countryCode": country_code,
                    **_PortfolioIdentity(instrument),
                    "figi": figi,  # FIGI from REST API "GetPortfolio" method
                    "ticker": instrument["ticker"],  # ticker by FIGI
                    "currency": currency,  # currency name rub, usd, eur etc. for instrument price
                    "volume": volume,  # available volume of instrument
                    "lots": lots,  # volume in lots of instrument
                    "lotSize": lotSize,  # sizing terms used by this portfolio snapshot
                    "availableLots": availableLots,  # whole lots available to close in this snapshot
                    "direction": direction,  # direction of an instrument's position: short or long
                    "blocked": blocked,
                    "currentPrice": float(curPrice) if curPrice is not None else None,  # current instrument's price in basic asset
                    "average": average,  # current average position price
                    "cost": float(cost) if cost is not None else None,  # current cost of all volume of instrument in basic asset
                    "baseCurrencyName": baseCurrencyName,  # name of base currency (rub)
                    "costRUB": costRUB,  # cost of instrument in ruble
                    "percentCostRUB": float(percentCostRUB) if percentCostRUB is not None else None,  # instrument's part in percent of full portfolio cost in RUB
                    "profit": profit,  # expected profit at current moment
                    "percentProfit": percent_profit,  # expected percents of profit at current moment for this instrument
                    "sector": instrument["sector"] if "sector" in instrument.keys() and instrument["sector"] else "other",
                    "name": instrument["name"] if "name" in instrument.keys() else "",  # human-readable names of instruments
                    "isoCurrencyName": instrument["isoCurrencyName"] if "isoCurrencyName" in instrument.keys() else "",  # ISO name for currencies only
                    "country": countryName,
                    "step": instrument["step"],  # minimum price increment
                }

                # saving statistics for every instrument:
                if is_cash:
                    statData["metadataResolved"] = instrument["metadataResolved"]
                    view["stat"]["Currencies"].append(statData)

                    if currency != UNKNOWN_CURRENCY:
                        previous_cost = cash_costs[currency]
                        cash_costs[currency] = previous_cost + costRUB if previous_cost is not None and costRUB is not None else None

                elif kind == "share":
                    view["stat"]["Shares"].append(statData)

                elif kind == "bond":
                    view["stat"]["Bonds"].append(statData)

                elif kind == "etf":
                    view["stat"]["Etfs"].append(statData)

                elif kind == "futures":
                    view["stat"]["Futures"].append(statData)

        if any(held_uids[key] != {uid} or held_keys[uid] != {key} for key, uid in custody_ids):
            raise UnresolvedOrder("Conflicting custody instrument. Refresh reservations before closing.")

        # Deduct one aggregate reservation before projecting to legacy float fields.
        for code, total in (money_nanos | cash_nanos).items():
            if code not in cash_nanos and (code in disputed_cash or not money_known or not reservations_known):
                continue

            blocked = blocked_nanos.get(code, 0) if reservations_known else None
            free = total - blocked if blocked is not None and code not in disputed_cash else None
            view["stat"]["fundsNanos"][code] = {"total": total, "blocked": blocked, "free": free}
            volume = total / NANOS_PER_UNIT
            available = free / NANOS_PER_UNIT if free is not None else None
            total_cost = cash_costs.get(code)
            free_cost = total_cost if free is not None else None

            if code == "rub":
                total_cost, free_cost = volume, available

            elif blocked and free is not None:
                rate = rates.get(code)
                free_cost = total_cost - Fraction(blocked, NANOS_PER_UNIT) * rate if total_cost is not None and rate is not None else None

            view["stat"]["funds"][code] = {
                "total": volume,
                "totalCostRUB": float(total_cost) if total_cost is not None else None,
                "free": available,
                "freeCostRUB": float(free_cost) if free_cost is not None else None,
            }

        # --- total changes in Russian Ruble:
        view["stat"]["availableRUB"] = view["stat"]["funds"].get("rub", {}).get("total", 0.)

        view["stat"]["totalChangesPercentRUB"] = NanoToFloat(view["raw"]["headers"]["expectedYield"]["units"], view["raw"]["headers"]["expectedYield"]["nano"]) if "expectedYield" in view["raw"]["headers"] else 0.
        change_percent = view["stat"]["totalChangesPercentRUB"]
        # A loss of 100% leaves the original capital indeterminate.
        yield_nanos = _CashNanos(view["raw"]["headers"].get("expectedYield"))
        factor = 1 + Fraction(yield_nanos or 0, 100 * NANOS_PER_UNIT)
        change = float(nav - nav / factor) if factor else None
        view["stat"]["totalChangesRUB"] = change

        # Request the order book only once per active instrument.
        order_instruments = {}

        for item in pending_orders:
            key, instrument = self._PortfolioOrderQuote(item, order_instruments)

            figi = item["figi"]
            uid = instrument.get("uid") if instrument else None

            # Never normalize an identifier to make it match. An unlisted FIGI
            # alone can be unrelated, but an unresolved second identity cannot.
            if (
                not _OrderInstrumentMatches(item, instrument or {"figi": figi})
                or (not instrument and key not in portfolio_rows and figi.casefold() in folded_figis)
                or (uid and key in held_uids and held_uids[key] != {uid})
                or (uid and uid in held_keys and held_keys[uid] != {key})
            ):
                raise UnresolvedOrder("Conflicting active order instrument. Refresh reservations before closing.")

            if instrument:
                action = TKS_ORDER_DIRECTIONS[item["direction"]]
                order_type = _OrderTypeLabel(item.get("orderType"))
                orderState = TKS_ORDER_STATES[item["executionReportStatus"]]
                order_date = item.get("orderDate")

                if not isinstance(order_date, str) or not order_date:
                    order_date = "N/A"

                # The classic book labels executable asks as buy and bids as sell.
                side = {"ORDER_DIRECTION_BUY": "buy", "ORDER_DIRECTION_SELL": "sell"}.get(item["direction"])
                levels = instrument["currentPrice"].get(side) if side else None
                last_price = levels[0]["price"] if levels else "N/A"
                target, base_currency = _InitialOrderPrice(item)
                current_unit, initial_unit = _ActiveOrderUnits(instrument, base_currency)
                currency = item.get("currency") if _CurrencyCode(item.get("currency")) else None
                changes = None

                if (
                    last_price != "N/A" and target is not None and target > 0
                    and currency and initial_unit and current_unit == currency.lower() == initial_unit.lower()
                ):
                    changes = 100 * (last_price - target) / target

                view["stat"]["orders"].append({
                    "orderID": item["orderId"],  # orderId number parameter of current order
                    **_PortfolioIdentity(instrument),
                    "figi": item["figi"],  # FIGI identification
                    "ticker": instrument["ticker"],  # ticker name by FIGI
                    "lotsRequested": item["lotsRequested"],  # requested lots value
                    "lotsExecuted": item["lotsExecuted"],  # how many lots are executed
                    "currentPrice": last_price,
                    "currentPriceUnit": current_unit,
                    "initialPriceUnit": initial_unit,
                    "targetPrice": target,  # Legacy key for the reported initial price per instrument.
                    "baseCurrencyName": base_currency,
                    "percentChanges": changes,  # changes in percent to target from current price
                    "currency": currency,
                    "action": action,  # sell / buy / Unknown from TKS_ORDER_DIRECTIONS
                    "type": order_type,
                    "status": orderState,  # order status from TKS_ORDER_STATES
                    "date": order_date.replace("T", " ").replace("Z", "").split(".")[0],
                })

        # --- stop orders sector data:
        stop_instruments = {}

        for item in view["raw"]["stopOrders"]:
            item = self._PortfolioListing(item)
            _, instrument = self._PortfolioOrderQuote(item, stop_instruments)

            if instrument and not _OrderInstrumentMatches(item, instrument):
                raise UnresolvedOrder("Conflicting stop order instrument identity.")

            if instrument:
                action = TKS_STOP_ORDER_DIRECTIONS[item["direction"]]
                orderType = TKS_STOP_ORDER_TYPES[item["orderType"]]
                createDate = item["createDate"].replace("T", " ").replace("Z", "").split(".")[0]  # date in UTC format, e.g. "2022-12-31T23:59:59.123456Z"

                # hack: server response can't contain "expirationTime" key if it is not "Until date" type of stop order
                if "expirationTime" in item.keys():
                    expType = TKS_STOP_ORDER_EXPIRATION_TYPES["STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_DATE"]
                    expDate = item["expirationTime"].replace("T", " ").replace("Z", "").split(".")[0]

                else:
                    expType = TKS_STOP_ORDER_EXPIRATION_TYPES["STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL"]
                    expDate = TKS_STOP_ORDER_EXPIRATION_TYPES["STOP_ORDER_EXPIRATION_TYPE_UNSPECIFIED"]

                target = NanoToFloat(item["stopPrice"]["units"], item["stopPrice"]["nano"])
                limit = NanoToFloat(item["price"]["units"], item["price"]["nano"])

                if _IsBond(instrument):
                    lastPrice, changes = _BondStopMark(instrument, item)

                else:
                    side = "sell" if item["direction"] == "STOP_ORDER_DIRECTION_BUY" else "buy"
                    levels = instrument["currentPrice"][side]
                    lastPrice = levels[0]["price"] if levels else "N/A"
                    changes = 100 * (lastPrice - target) / target if lastPrice != "N/A" and target > 0 else 0

                view["stat"]["stopOrders"].append({
                    "orderID": item["stopOrderId"],  # stopOrderId number parameter of current stop-order
                    **_PortfolioIdentity(instrument),
                    "figi": item["figi"],  # FIGI identification
                    "ticker": instrument["ticker"],  # ticker name by FIGI
                    "lotsRequested": item["lotsRequested"],  # requested lots value
                    "currentPrice": lastPrice,  # current instrument's price for defined action
                    "targetPrice": target,  # requested price for stop-order execution in base currency
                    "limitPrice": limit,  # price for limit-order, set up when stop-order executed, 0 if market order
                    "baseCurrencyName": item["stopPrice"]["currency"],  # name of base currency
                    "percentChanges": changes,  # changes in percent to target from current price
                    "currency": item["currency"],  # instrument's currency name
                    "action": action,  # sell / buy / Unknown from TKS_STOP_ORDER_DIRECTIONS
                    "type": orderType,  # type of order from TKS_STOP_ORDER_TYPES
                    "expType": expType,  # expiration type of stop-order from TKS_STOP_ORDER_EXPIRATION_TYPES
                    "createDate": createDate,  # string with created order date and time from UTC format (without nanoseconds part)
                    "expDate": expDate,  # string with expiration order date and time from UTC format (without nanoseconds part)
                })

        # A complete, unreserved custody balance can replace the missing RUB row (#71).
        rub_fallback = "rub" not in cash_nanos and "rub" in view["stat"]["fundsNanos"]
        _PortfolioAllocations(view, len(portfolioResponse["positions"]), rub_fallback, custody_gross, nav)

        if not cash_complete or not reservations_known or disputed_cash or any(extra_totals):
            view["analytics"]["allocationComplete"] = False

        # --- Prepare text statistics overview in human-readable:
        if show or onlyFiles:
            actualOnDate = datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)

            change_value = "n/a" if change is None else f"{'+' if change > 0 else ''}{change:.2f} RUB"
            change_text = f"* 💸 **Changes:** {change_value} ({'+' if change_percent > 0 else ''}{change_percent:.2f}%)"

            # Whatever the value `details`, header not changes:
            info = [
                "# 💼 Client's portfolio\n\n",
                "* 📆 **Actual on date:** [{} UTC]\n".format(actualOnDate),
                "* 📄 **Account ID:** [{}]\n".format(self.accountId),
            ]

            if details in ["full", "positions", "digest"]:
                info.extend([
                    "* 💰 **Portfolio cost:** {:.2f} RUB\n".format(view["stat"]["portfolioCostRUB"]),
                    change_text + "\n\n",
                ])

            if details in ["full", "positions"]:
                def _CellWidth(value: str) -> int:
                    """Count display columns for the raw Markdown, including double-width group icons."""

                    if value.isascii():
                        return len(value)

                    return sum(
                        2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
                        for char in value if not unicodedata.combining(char)
                    )

                def _PositionCells(data: dict, isCurr: bool = False) -> tuple[str, ...]:
                    """Format a holding before sizing the columns shared by the entire table."""

                    profit_text = "n/a"

                    if data["profit"] is not None:
                        profit = data["profit"]
                        percent = data["percentProfit"]
                        percent_text = "n/a" if percent is None else f"{'+' if percent > 0 else ''}{percent:.2f}%"
                        profit_text = f"{'+' if profit > 0 else ''}{profit:.2f} {data['currency']} ({percent_text})"

                    blocked = data["blocked"]
                    blocked_text = f"{blocked:.2f}" if blocked is not None else "n/a"

                    return (
                        f"{data['ticker']} [{data['figi']}]",
                        "{:.2f} ({}) {}".format(
                            data["volume"],
                            blocked_text,
                            data["currency"],
                        ) if isCurr else "{:.0f} ({:.0f})".format(
                            data["volume"],
                            data["blocked"],
                        ),
                        "—" if isCurr or data["lots"] is None else "{:.4f}".format(data["lots"]).rstrip("0").rstrip("."),
                        "{:.2f} {}".format(data["currentPrice"], data["baseCurrencyName"]) if data["currentPrice"] and data["currentPrice"] > 0 else "n/a",
                        "{:.2f} {}".format(data["average"], data["baseCurrencyName"]) if data["average"] is not None and data["average"] > 0 else "n/a",
                        "{:.2f} {}".format(data["cost"], data["baseCurrencyName"]) if data["cost"] is not None else "n/a",
                        profit_text,
                    )

                headers = ("Ticker [FIGI]", "Volume (blocked)", "Lots", "Curr. price", "Avg. price", "Current volume cost", "Profit (%)")
                rows: list[tuple[str, ...]] = [headers]

                for section, title, subtotal in (
                    ("Currencies", "💵 **Currencies:**", "allCurrenciesCostRUB"),
                    ("Shares", "📃 **Shares:**", "sharesCostRUB"),
                    ("Bonds", "🧾 **Bonds:**", "bondsCostRUB"),
                    ("Etfs", "🏦 **Etfs:**", "etfsCostRUB"),
                    ("Futures", "⏳ **Futures:**", "futuresCostRUB"),
                ):
                    holdings = view["stat"][section]
                    total = f"**{view['stat'][subtotal]:.2f} RUB**" if holdings else ""
                    rows.append(("",) * len(headers))
                    rows.append((title if holdings else f"{title} no trades", "", "", "", "", total, ""))

                    for item in holdings:
                        rows.append(_PositionCells(item, isCurr=section == "Currencies"))

                # Keep the original layout for short values and expand only overflowing columns.
                widths = [27, 31, 8, 12, 12, 19, 28]

                for row in rows:
                    for index, cell in enumerate(row):
                        widths[index] = max(widths[index], _CellWidth(cell))

                info.append("## 📈 Open positions\n\n")

                for number, row in enumerate(rows):
                    cells = []

                    for index, cell in enumerate(row):
                        padding = " " * (widths[index] - _CellWidth(cell))
                        cells.append(padding + cell if number and index in (1, 3, 4, 5) else cell + padding)

                    info.append("| " + " | ".join(cells) + " |\n")

                    if number == 0:
                        info.append("|" + "|".join("-" * (width + 2) for width in widths) + "|\n")

            if details in ["full", "orders"]:
                if view["stat"]["orders"]:
                    info.extend([
                        "\n## ⏳ Active orders: [{}]\n".format(len(view["stat"]["orders"])),
                        "\n| Ticker [FIGI]               | Order ID       | Lots (exec.) | Current price (Δ%)      | Initial price | Action    | Type      | Created, UTC            |\n",
                        "|-----------------------------|----------------|--------------|-------------------------|---------------|-----------|-----------|-------------------------|\n",
                    ])

                    for item in view["stat"]["orders"]:
                        current = "N/A"
                        initial = "N/A"

                        if item["currentPrice"] != "N/A":
                            unit = item["currentPriceUnit"] or "(unit unverified)"
                            current = f"{_PriceText(item['currentPrice'])} {unit}"
                            difference = item["percentChanges"]

                            if difference is not None:
                                current += f" ({'+' if difference > 0 else ''}{difference:.2f}%)"

                        if item["targetPrice"] is not None:
                            unit = item["initialPriceUnit"] or "(unit unverified)"
                            initial = f"{_PriceText(item['targetPrice'])} {unit}"

                        info.append("| {:<27} | {:<14} | {:<12} | {:>23} | {:>13} | {:<9} | {:<9} | {:<23} |\n".format(
                            "{} [{}]".format(item["ticker"], item["figi"]),
                            item["orderID"],
                            "{} ({})".format(item["lotsRequested"], item["lotsExecuted"]),
                            current,
                            initial,
                            item["action"],
                            item["type"],
                            item["date"],
                        ))

                else:
                    info.append("\n## ⏳ Active orders: [0]\n")

                # --- Show stop orders section:
                if view["stat"]["stopOrders"]:
                    info.extend(["\n## 🔔 Opened stop-orders: [{}]\n".format(len(view["stat"]["stopOrders"]))])

                    grouped = {}  # Group stop-orders by ticker [FIGI]

                    for item in view["stat"]["stopOrders"]:
                        key = "{} [{}]".format(item["ticker"], item["figi"])
                        grouped.setdefault(key, []).append(item)

                    for title, items in grouped.items():
                        info.extend([
                            "\n### {}\n".format(title),
                            "\n| Stop order ID                        | Lots   | Current price (Δ%)       | Target          | Limit           | Action    | Type        | Expiry       | Created, UTC        | Expires, UTC        |\n",
                            "|--------------------------------------|--------|--------------------------|-----------------|-----------------|-----------|-------------|--------------|---------------------|---------------------|\n",
                        ])

                        for item in items:
                            info.append(
                                "| {:<36} | {:<6} | {:>24} | {:>15} | {:>15} | {:<9} | {:<11} | {:<12} | {:<19} | {:<19} |\n".format(
                                    item["orderID"],
                                    item["lotsRequested"],
                                    "N/A" if item["percentChanges"] is None else "{} {} ({}{:.2f}%)".format(
                                        item["currentPrice"] if isinstance(item["currentPrice"], str) else f"{item['currentPrice']:.2f}",
                                        item["baseCurrencyName"], "+" if item["percentChanges"] > 0 else "", item["percentChanges"],
                                    ),
                                    "{:.4f} {}".format(float(item["targetPrice"]), item["baseCurrencyName"]),
                                    "{:.4f} {}".format(float(item["limitPrice"]), item["baseCurrencyName"]) if item["limitPrice"] and item["limitPrice"] != item["targetPrice"] else TKS_ORDER_TYPES["ORDER_TYPE_MARKET"],
                                    item["action"],
                                    item["type"],
                                    item["expType"],
                                    item["createDate"],
                                    item["expDate"],
                                ))

                else:
                    info.append("\n## 🔔 Total stop-orders: [0]\n")

            if details in ["full", "analytics"]:
                if not view["analytics"]["allocationComplete"]:
                    info.append("\n**Incomplete allocation.** Priced positions do not reconcile with the broker snapshot.\n")

                # -- Show analytics section:
                if view["stat"]["portfolioCostRUB"] > 0:
                    info.extend([
                        "\n# 📊 Analytics\n\n"
                        "* 📆 **Actual on date:** [{} UTC]\n".format(actualOnDate),
                        "* 💰 **Current total portfolio cost:** {:.2f} RUB\n".format(view["stat"]["portfolioCostRUB"]),
                        change_text + "\n",
                        "\n## 🎯 Portfolio distribution by assets\n"
                        "\n| Type                               | Uniques | Percent  | Current cost       |\n",
                        "|------------------------------------|---------|----------|--------------------|\n",
                    ])

                    for key in view["analytics"]["distrByAssets"].keys():
                        if view["analytics"]["distrByAssets"][key]["cost"] != 0:
                            info.append("| {:<34} | {:<7} | {:<8} | {:<18} |\n".format(
                                key,
                                view["analytics"]["distrByAssets"][key]["uniques"],
                                "{:.2f}%".format(view["analytics"]["distrByAssets"][key]["percent"]),
                                "{:.2f} rub".format(view["analytics"]["distrByAssets"][key]["cost"]),
                            ))

                    aSepLine = "|----------------------------------------------|----------|--------------------|\n"

                    info.extend([
                        "\n## 🏢 Portfolio distribution by companies\n"
                        "\n| Company                                      | Percent  | Current cost       |\n",
                        aSepLine,
                    ])

                    for company in view["analytics"]["distrByCompanies"].keys():
                        if view["analytics"]["distrByCompanies"][company]["cost"] != 0:
                            companyName = "{}{}".format(
                                "[{}] ".format(view["analytics"]["distrByCompanies"][company]["ticker"]) if view["analytics"]["distrByCompanies"][company]["ticker"] else "",
                                company,
                            )
                            info.append("| {:<44} | {:<8} | {:<18} |\n".format(
                                companyName if len(companyName) <= 44 else "{}...".format(companyName[:41]),
                                "{:.2f}%".format(view["analytics"]["distrByCompanies"][company]["percent"]),
                                "{:.2f} rub".format(view["analytics"]["distrByCompanies"][company]["cost"]),
                            ))

                    info.extend([
                        "\n## 🛠️ Portfolio distribution by sectors\n"
                        "\n| Sector                                       | Percent  | Current cost       |\n",
                        aSepLine,
                    ])

                    for sector in view["analytics"]["distrBySectors"].keys():
                        if view["analytics"]["distrBySectors"][sector]["cost"] != 0:
                            info.append("| {:<44} | {:<8} | {:<18} |\n".format(
                                sector,
                                "{:.2f}%".format(view["analytics"]["distrBySectors"][sector]["percent"]),
                                "{:.2f} rub".format(view["analytics"]["distrBySectors"][sector]["cost"]),
                            ))

                    info.extend([
                        "\n## 💱 Portfolio distribution by currencies\n"
                        "\n| Instruments currencies                       | Percent  | Current cost       |\n",
                        aSepLine,
                    ])

                    for curr in view["analytics"]["distrByCurrencies"].keys():
                        if view["analytics"]["distrByCurrencies"][curr]["cost"] != 0:
                            info.append("| {:<44} | {:<8} | {:<18} |\n".format(
                                "[{}] {}".format(curr, view["analytics"]["distrByCurrencies"][curr]["name"]),
                                "{:.2f}%".format(view["analytics"]["distrByCurrencies"][curr]["percent"]),
                                "{:.2f} rub".format(view["analytics"]["distrByCurrencies"][curr]["cost"]),
                            ))

                    info.extend([
                        "\n## 🌍 Portfolio distribution by countries\n"
                        "\n| Assets by country                            | Percent  | Current cost       |\n",
                        aSepLine,
                    ])

                    for country in view["analytics"]["distrByCountries"].keys():
                        if view["analytics"]["distrByCountries"][country]["cost"] != 0:
                            info.append("| {:<44} | {:<8} | {:<18} |\n".format(
                                country if len(country) <= 44 else "{}...".format(country[:41]),
                                "{:.2f}%".format(view["analytics"]["distrByCountries"][country]["percent"]),
                                "{:.2f} rub".format(view["analytics"]["distrByCountries"][country]["cost"]),
                            ))

            if details in ["full", "calendar"]:
                # -- Show bonds payment calendar section:
                if view["stat"]["Bonds"]:
                    holdings = [_ListingKey(item) for item in view["stat"]["Bonds"]]
                    view["analytics"]["bondsCalendar"] = self.ExtendBondsData(instruments=holdings, xlsx=False)
                    info.append("\n" + self.ShowBondsCalendar(extBonds=view["analytics"]["bondsCalendar"], show=False))

                else:
                    info.append("\n# 📅 Bond payments calendar\n\nNo bonds in the portfolio to create payments calendar\n")

            infoText = "".join(info)

            if show and not onlyFiles:
                uLog._ShowAccountReport(infoText)

            if details == "full" and self.overviewFile:
                filename = self.overviewFile

            elif details == "digest" and self.overviewDigestFile:
                filename = self.overviewDigestFile

            elif details == "positions" and self.overviewPositionsFile:
                filename = self.overviewPositionsFile

            elif details == "orders" and self.overviewOrdersFile:
                filename = self.overviewOrdersFile

            elif details == "analytics" and self.overviewAnalyticsFile:
                filename = self.overviewAnalyticsFile

            elif details == "calendar" and self.overviewBondsCalendarFile:
                filename = self.overviewBondsCalendarFile

            else:
                filename = ""

            if filename and (show or onlyFiles):
                with open(filename, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"💼 Client's portfolio saved to: [{os.path.abspath(filename)}]")

                if self.useHTMLReports:
                    htmlFilePath = filename.replace(".md", ".html") if filename.endswith(".md") else filename + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Client's portfolio", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 Portfolio information was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        return view

    @_PreserveSelection
    def Deals(self, start: str = None, end: str = None, show: bool = False, showCancelled: bool = True, onlyFiles=False) -> tuple[list[dict], dict]:
        """
        Returns history operations between two given dates for current `accountId`.
        An explicit empty list is a valid result. Missing or failed operation lists raise
        IncompleteQuery. InvalidDateRange is raised before a broker request.
        The provider returns at most its latest 1000 operations. A response at that
        ceiling raises IncompleteQuery because it may omit earlier operations.
        If `reportFile` string is not empty then also save human-readable report.
        Shows some statistical data of closed positions.

        :param start: see docstring in `TradeRoutines.GetDatesAsString()` method.
        :param end: see docstring in `TradeRoutines.GetDatesAsString()` method.
        :param show: if `True` then also prints all records to the console.
        :param showCancelled: if `False` then remove information about cancelled operations from the deals report.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: original list of dictionaries with history of deals records from API ("operations" key):
                 https://tinkoff.github.io/investAPI/swagger-ui/#/OperationsService/OperationsService_GetOperations
                 and dictionary with custom stats: operations in different currencies, withdrawals, incomes etc.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        startDate, endDate = _QueryDates(start, end)

        if self.moreDebug:
            uLogger.debug("Requesting history of operations. Please wait...")

        # REST API for request: https://tinkoff.github.io/investAPI/swagger-ui/#/OperationsService/OperationsService_GetOperations
        account_id, origin = self.accountId, self.server
        dealsURL = origin + r"/tinkoff.public.invest.api.contract.v1.OperationsService/GetOperations"
        self.body = json.dumps({"accountId": account_id, "from": startDate, "to": endDate})

        try:
            payload = self.SendAPIRequest(dealsURL, reqType="POST", strict=True)

        except TransportError as error:
            if error.kind is not TransportErrorKind.INVALID_PAYLOAD:
                raise

            raise IncompleteQuery("The broker did not return complete operations") from None

        if self.accountId != account_id or self.server != origin:
            raise IncompleteQuery("The account report scope changed during the request")

        _CheckAccountReportRecord(payload, account_id)
        ops = _QueryRows(payload, "operations")

        if len(ops) >= TKS_LEGACY_OPERATION_LIMIT:
            raise IncompleteQuery("The broker reached the operations limit; use a shorter date range")

        for item in ops:
            _CheckAccountReportRecord(item, account_id)
            payment = item.get("payment")

            if isinstance(payment, dict):
                _CheckAccountReportRecord(payment, account_id)

        customStat = {}  # custom statistics in additional to responseJSON

        # --- output report in human-readable format:
        if self.reportFile and (show or onlyFiles):
            splitLine1 = "|                            |                               |                              |                      |                        |\n"  # Summary section
            splitLine2 = "|                     |              |              |            |           |                 |            |                                                                    |\n"  # Operations section
            nextDay = ""

            info = ["# 🧾 Client's operations\n\n* 📆 **Period:** from [{}] to [{}]\n\n## 📊 Summary (operations executed only)\n\n".format(startDate.split("T")[0], endDate.split("T")[0])]

            if len(ops) > 0:
                customStat = {
                    "opsCount": 0,  # total operations count
                    "buyCount": 0,  # buy operations
                    "sellCount": 0,  # sell operations
                    "buyTotal": {"rub": 0},  # Buy sums in different currencies
                    "sellTotal": {"rub": 0},  # Sell sums in different currencies
                    "payIn": {"rub": 0},  # Deposit brokerage account
                    "payOut": {"rub": 0},  # Withdrawals
                    "divs": {"rub": 0},  # Dividends income
                    "coupons": {"rub": 0},  # Coupon's income
                    "brokerCom": {"rub": 0},  # Broker commissions
                    "serviceCom": {"rub": 0},  # Service commissions
                    "marginCom": {"rub": 0},  # Margin commissions
                    "allTaxes": {"rub": 0},  # Sum of withholding taxes and corrections
                }

                # --- calculating statistics depends on operations type in TKS_OPERATION_TYPES:
                for item in ops:
                    if item["state"] == "OPERATION_STATE_EXECUTED":
                        payment = _PaymentNanos(item["payment"])

                        # count buy operations:
                        if "_BUY" in item["operationType"]:
                            customStat["buyCount"] += 1

                            if item["payment"]["currency"] in customStat["buyTotal"].keys():
                                customStat["buyTotal"][item["payment"]["currency"]] += payment

                            else:
                                customStat["buyTotal"][item["payment"]["currency"]] = payment

                        # count sell operations:
                        elif "_SELL" in item["operationType"]:
                            customStat["sellCount"] += 1

                            if item["payment"]["currency"] in customStat["sellTotal"].keys():
                                customStat["sellTotal"][item["payment"]["currency"]] += payment

                            else:
                                customStat["sellTotal"][item["payment"]["currency"]] = payment

                        # count incoming operations:
                        elif item["operationType"] in ["OPERATION_TYPE_INPUT", "OPERATION_TYPE_INPUT_SWIFT", "OPERATION_TYPE_INPUT_ACQUIRING", "OPERATION_TYPE_ACCRUING_VARMARGIN", "OPERATION_TYPE_INP_MULTI", "OPERATION_TYPE_OVER_INCOME"]:
                            if item["payment"]["currency"] in customStat["payIn"].keys():
                                customStat["payIn"][item["payment"]["currency"]] += payment

                            else:
                                customStat["payIn"][item["payment"]["currency"]] = payment

                        # count withdrawals operations:
                        elif item["operationType"] in ["OPERATION_TYPE_OUTPUT", "OPERATION_TYPE_OUTPUT_SWIFT", "OPERATION_TYPE_OUTPUT_ACQUIRING", "OPERATION_TYPE_OUT_MULTI"]:
                            if item["payment"]["currency"] in customStat["payOut"].keys():
                                customStat["payOut"][item["payment"]["currency"]] += payment

                            else:
                                customStat["payOut"][item["payment"]["currency"]] = payment

                        # count dividends income:
                        elif item["operationType"] in ["OPERATION_TYPE_DIVIDEND", "OPERATION_TYPE_DIVIDEND_TRANSFER", "OPERATION_TYPE_DIV_EXT"]:
                            if item["payment"]["currency"] in customStat["divs"].keys():
                                customStat["divs"][item["payment"]["currency"]] += payment

                            else:
                                customStat["divs"][item["payment"]["currency"]] = payment

                        # count coupon's income:
                        elif item["operationType"] in ["OPERATION_TYPE_COUPON", "OPERATION_TYPE_BOND_REPAYMENT_FULL", "OPERATION_TYPE_BOND_REPAYMENT"]:
                            if item["payment"]["currency"] in customStat["coupons"].keys():
                                customStat["coupons"][item["payment"]["currency"]] += payment

                            else:
                                customStat["coupons"][item["payment"]["currency"]] = payment

                        # count broker commissions:
                        elif item["operationType"] in ["OPERATION_TYPE_BROKER_FEE", "OPERATION_TYPE_SUCCESS_FEE", "OPERATION_TYPE_TRACK_MFEE", "OPERATION_TYPE_TRACK_PFEE", "OPERATION_TYPE_CASH_FEE", "OPERATION_TYPE_OUT_FEE", "OPERATION_TYPE_OUTPUT_PENALTY", "OPERATION_TYPE_OVER_COM"]:
                            if item["payment"]["currency"] in customStat["brokerCom"].keys():
                                customStat["brokerCom"][item["payment"]["currency"]] += payment

                            else:
                                customStat["brokerCom"][item["payment"]["currency"]] = payment

                        # count service commissions:
                        elif item["operationType"] in ["OPERATION_TYPE_SERVICE_FEE", "OPERATION_TYPE_ADVICE_FEE"]:
                            if item["payment"]["currency"] in customStat["serviceCom"].keys():
                                customStat["serviceCom"][item["payment"]["currency"]] += payment

                            else:
                                customStat["serviceCom"][item["payment"]["currency"]] = payment

                        # count margin commissions:
                        elif item["operationType"] in ["OPERATION_TYPE_MARGIN_FEE", "OPERATION_TYPE_WRITING_OFF_VARMARGIN"]:
                            if item["payment"]["currency"] in customStat["marginCom"].keys():
                                customStat["marginCom"][item["payment"]["currency"]] += payment

                            else:
                                customStat["marginCom"][item["payment"]["currency"]] = payment

                        # count withholding taxes:
                        elif "_TAX" in item["operationType"] or item["operationType"] == "OPERATION_TYPE_OUT_STAMP_DUTY":
                            if item["payment"]["currency"] in customStat["allTaxes"].keys():
                                customStat["allTaxes"][item["payment"]["currency"]] += payment

                            else:
                                customStat["allTaxes"][item["payment"]["currency"]] = payment

                        else:
                            continue

                customStat["opsCount"] += customStat["buyCount"] + customStat["sellCount"]

                # Only summary cells use the currency rule. Each row remains the actual posting.
                def _Summary(nanos: int, code: str) -> str:
                    """Format one exact signed aggregate, retaining unknown units verbatim."""

                    amount = Decimal(f"{nanos}e-9")
                    result = CurrencyRule(code).Round(amount)

                    return format(amount if result is None else result, "f")

                # --- view "Actions" lines:
                info.extend([
                    "| Report sections            |                               |                              |                      |                        |\n",
                    "|----------------------------|-------------------------------|------------------------------|----------------------|------------------------|\n",
                    "| 🛒 **Actions:**            | Trades: {:<21} | Trading volumes              |                      |                        |\n".format(customStat["opsCount"]),
                    "|                            |   Buy: {:<22} | {:<28} |                      |                        |\n".format(
                        "{} ({:.1f}%)".format(customStat["buyCount"], 100 * customStat["buyCount"] / customStat["opsCount"]) if customStat["opsCount"] != 0 else 0,
                        "  rub, buy: {:<16}".format(_Summary(customStat["buyTotal"]["rub"], "rub")) if customStat["buyTotal"]["rub"] != 0 else "  —",
                    ),
                    "|                            |   Sell: {:<21} | {:<28} |                      |                        |\n".format(
                        "{} ({:.1f}%)".format(customStat["sellCount"], 100 * customStat["sellCount"] / customStat["opsCount"]) if customStat["opsCount"] != 0 else 0,
                        "  rub, sell: {:<13}".format("+" + _Summary(customStat["sellTotal"]["rub"], "rub")) if customStat["sellTotal"]["rub"] != 0 else "  —",
                    ),
                ])

                opsKeys = sorted(list(set(list(customStat["buyTotal"].keys()) + list(customStat["sellTotal"].keys()))))
                for key in opsKeys:
                    if key == "rub":
                        continue

                    info.extend([
                        "|                            |                               | {:<28} |                      |                        |\n".format(
                            "  {}, buy: {:<16}".format(key, _Summary(customStat["buyTotal"][key], key) if key and key in customStat["buyTotal"].keys() and customStat["buyTotal"][key] != 0 else 0)
                        ),
                        "|                            |                               | {:<28} |                      |                        |\n".format(
                            "  {}, sell: {:<13}".format(key, "+" + _Summary(customStat["sellTotal"][key], key) if key and key in customStat["sellTotal"].keys() and customStat["sellTotal"][key] != 0 else 0)
                        ),
                    ])

                info.append(splitLine1)

                def _InfoStr(data1: dict, data2: dict, data3: dict, data4: dict, cur: str = "") -> str:
                    """Format four cash flow totals for one currency, showing a dash for zero or missing amounts."""

                    return "|                            | {:<29} | {:<28} | {:<20} | {:<22} |\n".format(
                            "  {}: {}{}".format(cur, "+" if data1[cur] > 0 else "", _Summary(data1[cur], cur)) if cur and cur in data1.keys() and data1[cur] != 0 else "  —",
                            "  {}: {}{}".format(cur, "+" if data2[cur] > 0 else "", _Summary(data2[cur], cur)) if cur and cur in data2.keys() and data2[cur] != 0 else "  —",
                            "  {}: {}{}".format(cur, "+" if data3[cur] > 0 else "", _Summary(data3[cur], cur)) if cur and cur in data3.keys() and data3[cur] != 0 else "  —",
                            "  {}: {}{}".format(cur, "+" if data4[cur] > 0 else "", _Summary(data4[cur], cur)) if cur and cur in data4.keys() and data4[cur] != 0 else "  —",
                    )

                # --- view "Payments" lines:
                info.append("| 💳 **Payments:**           | Deposit on broker account     | Withdrawals                  | Dividends income     | Coupons income         |\n")
                paymentsKeys = sorted(list(set(list(customStat["payIn"].keys()) + list(customStat["payOut"].keys()) + list(customStat["divs"].keys()) + list(customStat["coupons"].keys()))))

                for key in paymentsKeys:
                    info.append(_InfoStr(customStat["payIn"], customStat["payOut"], customStat["divs"], customStat["coupons"], key))

                info.append(splitLine1)

                # --- view "Commissions and taxes" lines:
                info.append("| 🪙 **Commissions/taxes:**  | Broker commissions            | Service commissions          | Margin commissions   | All taxes/corrections  |\n")
                comKeys = sorted(list(set(list(customStat["brokerCom"].keys()) + list(customStat["serviceCom"].keys()) + list(customStat["marginCom"].keys()) + list(customStat["allTaxes"].keys()))))

                for key in comKeys:
                    info.append(_InfoStr(customStat["brokerCom"], customStat["serviceCom"], customStat["marginCom"], customStat["allTaxes"], key))

                info.extend([
                    "\n## 🧮 All operations{}\n\n".format("" if showCancelled else " (without cancelled status)"),
                    "| Date and time       | FIGI         | Ticker       | Asset      | Value     | Payment         | Status     | Operation type                                                     |\n",
                    "|---------------------|--------------|--------------|------------|-----------|-----------------|------------|--------------------------------------------------------------------|\n",
                ])

            else:
                info.append("Broker returned no operations during this period\n")

            # --- view "Operations" section:
            for item in ops:
                if not showCancelled and TKS_OPERATION_STATES[item["state"]] == TKS_OPERATION_STATES["OPERATION_STATE_CANCELED"]:
                    continue

                else:
                    self._UseFIGI(item["figi"])
                    self._uid = item.get("instrumentUid") or ""
                    payment = _PaymentNanos(item["payment"])
                    instrument = self.SearchByFIGI(requestPrice=False) if self._figi or self._uid else {}

                    # group of deals during one day:
                    if nextDay and item["date"].split("T")[0] != nextDay:
                        info.append(splitLine2)
                        nextDay = ""

                    else:
                        nextDay = item["date"].split("T")[0]  # saving current day for splitting

                    info.append("| {:<19} | {:<12} | {:<12} | {:<10} | {:<9} | {:>15} | {:<10} | {:<66} |\n".format(
                        item["date"].replace("T", " ").replace("Z", "").split(".")[0],
                        self._figi if self._figi else "—",
                        instrument["ticker"] if instrument else "—",
                        instrument["type"] if instrument else "—",
                        item["quantity"] if int(item["quantity"]) > 0 else "—",
                        "{} {}".format(_PostingText(payment, item["payment"]["currency"]), item["payment"]["currency"]) if payment != 0 else "—",
                        TKS_OPERATION_STATES[item["state"]],
                        TKS_OPERATION_TYPES[item["operationType"]],
                    ))

            infoText = "".join(info)

            if show and not onlyFiles:
                if self.moreDebug:
                    uLogger.debug("Records about history of a client's operations successfully received")

                uLogger.info(infoText)

            if self.reportFile and (show or onlyFiles):
                with open(self.reportFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 Operations report saved to file: [{os.path.abspath(self.reportFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.reportFile.replace(".md", ".html") if self.reportFile.endswith(".md") else self.reportFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Client's operations", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 The report was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        # Classic API values are floats. Convert once, after all reporting and aggregation.
        for amounts in customStat.values():
            if isinstance(amounts, dict):
                for code, nanos in amounts.items():
                    amounts[code] = nanos / NANOS_PER_UNIT

        return ops, customStat

    def _DownloadHistoryBlock(self, blockStart, blockEnd, interval):
        """
        Internal method for downloading a single history block (used in threads).
        """
        # REST API for request: https://tinkoff.github.io/investAPI/swagger-ui/#/MarketDataService/MarketDataService_GetCandles
        historyURL = self.server + r"/tinkoff.public.invest.api.contract.v1.MarketDataService/GetCandles"

        reqBody = json.dumps({
            "instrumentId": self._uid or self._figi,
            "from": blockStart.strftime(TKS_DATE_TIME_FORMAT),
            "to": blockEnd.strftime(TKS_DATE_TIME_FORMAT),
            "interval": TKS_CANDLE_INTERVALS[interval][0]
        })

        if self.moreDebug:
            threadName = threading.current_thread().name
            uLogger.debug(f"Started downloading block [{blockStart} — {blockEnd}] in thread [{threadName}]")

        return blockStart, blockEnd, self.SendAPIRequest(
            historyURL, reqType="POST", methodName="GetCandles", _internalBody=reqBody, strict=True,
        )

    def History(self, start: str = None, end: str = None, interval: str = "hour", onlyMissing: bool = False, csvSep: str = ",", show: bool = True) -> pd.DataFrame:
        """
        This method returns last history candles of the current instrument defined by `ticker` or `figi` (FIGI id).

        History returned between two given dates: `start` and `end`. Minimum requested date in the past is `1970-01-01`.
        A valid empty history returns an empty frame with the usual columns. An incomplete
        block raises IncompleteQuery before writing any file. Invalid ranges and intervals
        raise InvalidDateRange before creating worker threads.
        Warning! Broker server used ISO UTC time by default.

        Set `historyFile` to write headerless UTF-8 CSV with LF endings. OHLC fields use
        fixed-point wire quotations, with at least one decimal place. Saving leaves
        the returned analytical floats untouched. With `onlyMissing`, retain the
        existing decimal prices until the corresponding candle is replaced.

        See also: `LoadHistory()` and `ShowHistoryChart()` methods.

        :param start: see docstring in `TradeRoutines.GetDatesAsString()` method.
        :param end: see docstring in `TradeRoutines.GetDatesAsString()` method.
        :param interval: this is a candle interval. Current available values are `"1min"`, `"5min"`, `"15min"`,
                         `"hour"`, `"day"`. Default: `"hour"`.
        :param onlyMissing: if `True` then add only last missing candles, do not request all history length from `start`.
                            False by default. Warning! History appends only from last candle to current time
                            with always update last candle!
        :param csvSep: separator if csv-file is used, `,` by default.
        :param show: if `True` then also prints Pandas DataFrame to the console.
        :return: Pandas DataFrame with prices history. Headers of columns are defined by default:
                 `["date", "time", "open", "high", "low", "close", "volume"]`.
        """

        strStartDate, strEndDate = _HistoryDates(start, end, interval)
        strStartDateOriginal = strStartDate  # Save original date

        dtStart = datetime.strptime(strStartDate, TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc())  # datetime object from start time string
        dtEnd = datetime.strptime(strEndDate, TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc())  # datetime object from end time string
        if interval.lower() != "day":
            dtEnd += timedelta(seconds=1)  # adds 1 sec for requests, because day end returned by `TradeRoutines.GetDatesAsString()` is 23:59:59

        headers = ["date", "time", "open", "high", "low", "close", "volume"]  # sequence and names of column headers
        price_columns = ["open", "high", "low", "close"]
        history = None  # empty pandas object for history

        if not (self._ticker or self._figi or self._uid):
            uLogger.error("❌ Either `ticker` or `figi` must be defined!")
            raise Exception("Ticker or FIGI required")

        expected = self._SelectedInstrument() if getattr(self, "iList", None) or not self._figi else {"figi": self._figi}
        history_client = _copy(self)

        tempOld = None  # pandas object for old history, if --only-missing key present
        lastTime = None  # datetime object of last old candle in file

        # If onlyMissing == True and history file exist — load it and get date of the last candle:
        if onlyMissing and self.historyFile and os.path.exists(self.historyFile):
            # A headerless OHLCV file carries no evidence of the original listing.
            if expected.get("ticker") and any(
                (row.get("ticker", "").upper() == expected["ticker"].upper()
                 or (expected.get("figi") and row.get("figi") == expected["figi"]))
                and (row.get("figi", ""), row.get("uid", "")) != (expected.get("figi", ""), expected.get("uid", ""))
                for entries in self.iList.values() for row in entries.values()
            ):
                raise _InvalidHistoryFile("Use a new CSV for each listing of a shared ticker or FIGI.")

            try:
                if show and self.moreDebug:
                    uLogger.debug("--only-missing key present, add only last missing candles...")
                    uLogger.debug("History file will be updated: [{}]".format(os.path.abspath(self.historyFile)))

                tempOld = pd.read_csv(self.historyFile, sep=csvSep, header=None, names=headers,
                                      dtype=dict.fromkeys(price_columns, str))
                tempOld["__quotes"] = tempOld[price_columns].to_dict("records")
                tempOld[price_columns] = tempOld[price_columns].astype(float)

                tempOld["date"] = pd.to_datetime(tempOld["date"], format="%Y.%m.%d")  # load date "as is"
                tempOld["date"] = tempOld["date"].dt.strftime("%Y.%m.%d")  # convert date to string
                tempOld["time"] = pd.to_datetime(tempOld["time"], format="%H:%M")  # load time "as is"
                tempOld["time"] = tempOld["time"].dt.strftime("%H:%M")  # convert time to string

                if len(tempOld) > 0:
                    lastTime = datetime.strptime(tempOld.date.iloc[-1] + " " + tempOld.time.iloc[-1], "%Y.%m.%d %H:%M").replace(tzinfo=tzutc())
                    tempOld = tempOld[:-1]  # always remove possibly incomplete last candle

                    # Update dtStart if only file is not empty:
                    dtStart = datetime.strptime(strStartDate, TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc())
                    dtStart = max(dtStart, lastTime)
                    strStartDate = dtStart.strftime(TKS_DATE_TIME_FORMAT)

                else:
                    tempOld = None
                    lastTime = None

            except Exception:
                uLogger.debug("Cannot read the existing history CSV. Check its format and permissions.")

        if dtStart >= dtEnd:
            raise InvalidDateRange("the resume point is outside the requested candle interval")

        delta = dtEnd - dtStart  # current UTC time minus last time in file
        deltaMinutes = delta.days * 1440 + delta.seconds // 60  # minutes between start and end dates

        # calculate history length in candles:
        length = deltaMinutes // TKS_CANDLE_INTERVALS[interval][1]
        if deltaMinutes % TKS_CANDLE_INTERVALS[interval][1] > 0:
            length += 1  # to avoid fraction time

        # calculate data blocks count:
        blocks = 1 if length < TKS_CANDLE_INTERVALS[interval][2] else 1 + length // TKS_CANDLE_INTERVALS[interval][2]

        if show and self.moreDebug:
            uLogger.debug("Original requested time period in local time: from [{}] to [{}]".format(start, end))
            uLogger.debug("Requested time period is about from [{}] UTC to [{}] UTC".format(strStartDate, strEndDate))
            uLogger.debug("Calculated history length: [{}], interval: [{}]".format(length, interval))
            uLogger.debug("Data blocks, count: [{}], max candles in block: [{}]".format(blocks, TKS_CANDLE_INTERVALS[interval][2]))

        responseJSONs = []  # raw history blocks of data
        blockRanges = []
        blockEnd = dtEnd

        maxCandlesPerBlock = TKS_CANDLE_INTERVALS[interval][2]
        minutesPerCandle = TKS_CANDLE_INTERVALS[interval][1]

        # Calculate blocks for downloading:
        for _ in range(blocks):
            blockSize = min(length, maxCandlesPerBlock)
            deltaMinutes = blockSize * minutesPerCandle
            blockStart = blockEnd - timedelta(minutes=deltaMinutes)

            if blockStart < dtStart:
                blockStart = dtStart  # cut last tail

            if blockStart < blockEnd:
                blockRanges.append((blockStart, blockEnd))

            blockEnd = blockStart
            length -= blockSize

        with ThreadPoolExecutor(max_workers=min(CPU_USAGES, len(blockRanges))) as executor:
            futures = [executor.submit(history_client._DownloadHistoryBlock, bStart, bEnd, interval) for bStart, bEnd in blockRanges]

            # Newer time windows win overlapping candles regardless of worker completion order.
            for future in reversed(futures):
                try:
                    bStart, bEnd, responseJSON = future.result()

                except Exception:
                    # Reject outside the handler so broker details never enter the public error chain.
                    responseJSON = None

                rows = _QueryRows(responseJSON, "candles")
                if _PartialReport(responseJSON):
                    raise IncompleteQuery("Incomplete candle history.")

                if not self._MatchesListing(responseJSON, expected, allow_omission=True) or any(
                    not self._MatchesListing(row, expected, allow_omission=True) for row in rows
                ):
                    raise IncompleteQuery("History belongs to a different instrument.")

                if start is not None and (start.lower() == "yesterday" or start == end) and interval == "day" and len(rows) > 1:
                    rows = rows[:-1]

                responseJSONs.extend(rows)

        if responseJSONs:
            tempHistory = pd.DataFrame(
                data={
                    "date": [pd.to_datetime(item["time"]).astimezone(tzutc()) for item in responseJSONs],
                    "time": [pd.to_datetime(item["time"]).astimezone(tzutc()) for item in responseJSONs],
                    "open": [NanoToFloat(item["open"]["units"], item["open"]["nano"]) for item in responseJSONs],
                    "high": [NanoToFloat(item["high"]["units"], item["high"]["nano"]) for item in responseJSONs],
                    "low": [NanoToFloat(item["low"]["units"], item["low"]["nano"]) for item in responseJSONs],
                    "close": [NanoToFloat(item["close"]["units"], item["close"]["nano"]) for item in responseJSONs],
                    "volume": [int(item["volume"]) for item in responseJSONs],
                },
                index=range(len(responseJSONs)),
                columns=["date", "time", "open", "high", "low", "close", "volume"],
            )
            tempHistory["date"] = tempHistory["date"].dt.strftime("%Y.%m.%d")
            tempHistory["time"] = tempHistory["time"].dt.strftime("%H:%M")

            if self.historyFile is not None:
                # Carry original quotations through sorting and de-duplication, outside the analytical columns.
                tempHistory["__quotes"] = responseJSONs

            # Drop duplicates in temp:
            tempHistory.drop_duplicates(subset=["date", "time"], keep="last", inplace=True)
            tempHistory.reset_index(drop=True, inplace=True)

            # append only newest candles to old history if --only-missing key present:
            if onlyMissing and tempOld is not None and lastTime is not None:
                index = len(tempHistory)  # no need for append by default

                for i, item in tempHistory.iterrows():
                    curTime = datetime.strptime(item["date"] + " " + item["time"], "%Y.%m.%d %H:%M").replace(tzinfo=tzutc())

                    if curTime >= lastTime:
                        if show and self.moreDebug:
                            uLogger.debug("History will be updated starting from the date: [{}]".format(curTime.strftime(TKS_PRINT_DATE_TIME_FORMAT)))

                        index = i
                        break

                history = pd.concat([tempOld, tempHistory[index:]], ignore_index=True)

                # Drop duplicates in temp:
                history.drop_duplicates(subset=["date", "time"], keep="last", inplace=True)
                history.reset_index(drop=True, inplace=True)

            else:
                history = tempHistory  # if no `--only-missing` key then load full data from server

            # Sorting blocks by date and time:
            history["__dt"] = pd.to_datetime(history["date"] + " " + history["time"], format="%Y.%m.%d %H:%M")
            history.sort_values(by="__dt", inplace=True)
            history.drop(columns=["__dt"], inplace=True)
            history.reset_index(drop=True, inplace=True)

            if self.historyFile is not None:
                quotes = history.pop("__quotes")

            if show and self.moreDebug:
                uLogger.debug("Last 3 rows of received history:\n{}".format(pd.DataFrame.to_string(history[["date", "time", "open", "high", "low", "close", "volume"]][-3:], max_cols=20, index=False)))

        if show:
            if history is not None and not history.empty:
                printCount = min(len(history), 10)

                uLogger.info(
                    f"📊 Loaded candlestick history between [{strStartDateOriginal.replace('T', ' ').replace('Z', '')}] UTC and "
                    f"[{strEndDate.replace('T', ' ').replace('Z', '')}] UTC. Non-empty candles in history: [{len(history)}], showed last [{printCount}] candles:\n"
                    f"{pd.DataFrame.to_string(history[['date', 'time', 'open', 'high', 'low', 'close', 'volume']][-printCount:], max_cols=20, index=False)}"
                )

            else:
                uLogger.warning("⚠️ Received empty candles history. No data to display.")

        if self.historyFile is not None:
            if history is not None and not history.empty:
                exported = history.copy()

                for column in price_columns:
                    exported[column] = [_PriceText(row[column], minimum=1) for row in quotes]

                exported.to_csv(self.historyFile, sep=csvSep, index=False, header=False,
                                encoding="utf-8", lineterminator="\n")

                if show:
                    uLogger.info(f"📊 Ticker [{self._ticker}], FIGI [{self._figi}], timeframe: [{interval}], candle history saved to file: [{os.path.abspath(self.historyFile)}]")

            else:
                if show:
                    uLogger.warning("⚠️ Empty candles history received. File was not updated: [{}]".format(os.path.abspath(self.historyFile)))

        else:
            if show and self.moreDebug:
                uLogger.debug("`--output` key is not defined. Parsed history was not saved to file, only a Pandas DataFrame was returned.")

        return pd.DataFrame(columns=headers) if history is None else history

    def LoadHistory(self, filePath: str, show: bool = True) -> pd.DataFrame:
        """
        Load candles history from csv-file and return Pandas DataFrame object.

        See also: `History()` and `ShowHistoryChart()` methods.

        :param filePath: path to csv-file to open.
        :param show: if `True` then also prints Pandas DataFrame to the console.
        :return: Pandas DataFrame with columns `["datetime", "open", "high", "low", "close", "volume"]`.
                 Timestamps in broker-exported files represent UTC without a timezone suffix.
        """
        loadedHistory = None  # empty pandas object for history

        if show and self.moreDebug:
            uLogger.debug("Loading candles history. Please wait...")

        if os.path.exists(filePath):
            try:
                loadedHistory = self.priceModel.LoadFromFile(filePath)

            except Exception as e:
                if self._cli_writes is not None:
                    if isinstance(e, OSError):
                        raise

                    raise _InvalidHistoryFile from None

                uLogger.debug(tb.format_exc())
                uLogger.error("📝 Failed to load file [{}]! Possibly due to incorrect string format. Please check the file. Message: {}".format(os.path.abspath(filePath), e))

            if show:
                if loadedHistory is not None and not loadedHistory.empty:
                    timeframe = FormatTimedelta(self.priceModel.timeframe)
                    uLogger.info(
                        f"📊 Loaded [{len(loadedHistory)}] rows of candle data, detected timeframe: [{timeframe}]. Showing last rows:\n"
                        f"{pd.DataFrame.to_string(loadedHistory[-10:], max_cols=20)}"
                    )

                else:
                    uLogger.warning(f"⚠️ Loaded empty candles history from file: [{os.path.abspath(filePath)}]")

        else:
            if self._cli_writes is not None:
                raise FileNotFoundError

            uLogger.error("📄 OHLCV-candles history file not found! Check the path: [{}]".format(filePath))

        return loadedHistory

    def ShowHistoryChart(self, candles: Union[str, pd.DataFrame] = None, interact: bool = True, openInBrowser: bool = False) -> None:
        """
        Render an HTML-file with interact or non-interact candlesticks chart. Candles may be path to the csv-file.

        Self variable `htmlHistoryFile` can be use as html-file name to save interaction or non-interaction chart.
        Default: `index.html` (both for interact and non-interact candlesticks chart).

        See also: `History()` and `LoadHistory()` methods.

        :param candles: string to csv-file with candles in OHLCV-model or like Pandas Dataframe object.
        :param interact: if True (default), render an interactive chart. Otherwise embed a static SVG in HTML.
        :param openInBrowser: if True then immediately open chart in default browser, otherwise only path to
                              html-file prints to console. False by default, to avoid issues with `permissions denied` to html-file.
        """
        if isinstance(candles, str):
            loaded_history = self.LoadHistory(filePath=candles)

            if loaded_history is None or loaded_history.empty:
                raise ValueError("No candles were loaded")

        elif isinstance(candles, pd.DataFrame):
            self.priceModel.SetPrices(candles, self._ticker)

        else:
            uLogger.error("❌ `candles` must be either a path string to a CSV file with OHLCV candles or a Pandas DataFrame object.")
            raise Exception("Incorrect value")

        self.priceModel.Render(self.htmlHistoryFile, interact=interact, view=openInBrowser)

        uLogger.info(f"📊 Rendered candles chart: [{os.path.abspath(self.htmlHistoryFile)}]")

    def _SelectionMatches(self, instrument: dict, native_id: str) -> bool:
        """Check the final target and all selected aliases immediately before each write."""

        return (
            (self._ticker, self._figi, self._uid) == (
                instrument["ticker"], instrument.get("figi", ""), instrument.get("uid", ""),
            )
            and native_id == _ListingKey(instrument)
            and (not self._class_code or self._class_code == instrument.get("classCode"))
        )

    def _DispatchOrder(self, url: str, body: dict, instrument: dict, id_field: str) -> tuple[dict, bool]:
        """Submit once and bar further orders after any uncertain delivery or receipt."""

        if not self._SelectionMatches(instrument, body["instrumentId"]):
            raise _OrderScopeChanged("Instrument selection changed before order submission.")

        self.body = json.dumps(body)

        if self._cli_writes is not None:
            self._cli_writes.Begin()

        try:
            response = self.SendAPIRequest(url, reqType="POST", _internalBody=body)

            if isinstance(response, dict) and _PartialReport(response):
                raise UnresolvedOrder("Incomplete order acknowledgement. Reconcile before continuing.")

            # A stop receipt need not carry an instrument. Never relax checks on fields it does carry.
            if isinstance(response, dict) and not self._MatchesListing(
                response, instrument, allow_omission=id_field == "stopOrderId",
            ):
                raise UnresolvedOrder("Order acknowledgement contains a conflicting instrument identity.")

            # Keep the optional FIGI echo separate from the instrumentId sent on the wire.
            evidence = dict(body, figi=instrument.get("figi", ""))
            accepted = self._ObserveOrder(response, id_field, evidence)

        except (ArithmeticError, LookupError, OSError, RuntimeError, TypeError, ValueError):
            self._PauseTrade()

            raise

        if not accepted:
            refused = _StopDeclined(response) if id_field == "stopOrderId" else _cli_status._Rejected(response, evidence)

            if not refused:
                self._PauseTrade()

        return response, accepted

    def _ObserveOrder(self, receipt: dict, id_field: str, request: dict) -> bool:
        """Bind accepted orders and verified refusals to distinct broker identifiers."""

        accepted = self._OrderAccepted(receipt, id_field, request)

        if accepted or (id_field == "orderId" and _cli_status._Rejected(receipt, request)):
            order_id = receipt[id_field]

            if order_id in self._acknowledged_order_ids:
                self._PauseTrade()

                raise UnresolvedOrder("Order acknowledgement reused an earlier broker identifier. Reconcile before continuing.")

            self._acknowledged_order_ids.add(order_id)

        if self._cli_writes is not None:
            self._cli_writes.Order(accepted, receipt, request)

        return accepted

    @property
    def FillProtectionPolicy(self) -> _FillProtectionPolicyType:
        """Return this client's policy for a fill without individual execution detail."""

        return self._fill_protection_policy

    @property
    def Paused(self) -> bool:
        """Report whether the client requires reconciliation before further order submissions."""

        return self._trade_paused

    def _RequireTradeReady(self) -> None:
        """Block new entries, manual protection and liquidation on this paused client."""

        if self.Paused:
            raise UnresolvedOrder("Trading paused. Reconcile the original order, position and active stops before recovery.")

    def _PauseTrade(self) -> None:
        """Keep the trade paused independently of other successful reads or commands."""

        self._trade_paused = True
        self._order_submission_failed = True

    def _OrderAccepted(self, receipt: dict, id_field: str, request: dict) -> bool:
        """Use only a matching acknowledgement as authority for a follow-up order."""

        if _OrderUnconfirmed(receipt, id_field):
            if self._strict_order_receipts:
                self._order_submission_failed = True

            return False

        identifier = receipt[id_field]
        figi = request.get("figi", request["instrumentId"])

        if (
            not isinstance(identifier, str) or not identifier.strip() or identifier != identifier.strip()
            or ("orderId" if id_field == "stopOrderId" else "stopOrderId") in receipt
            or receipt.get("orderRequestId", request["orderId"]) != request["orderId"]
            or not _OrderRecordMatches(receipt, request["accountId"])
            or receipt.get("figi", figi) != figi
            or receipt.get("direction", request["direction"]) != request["direction"]
            or (id_field == "orderId" and receipt.get("orderType", request["orderType"]) != request["orderType"])
            or (id_field == "stopOrderId" and receipt.get("stopOrderType", request["stopOrderType"]) != request["stopOrderType"])
        ):
            raise UnresolvedOrder("Order acknowledgement does not match the submission. Reconcile before continuing.")

        if not _OrderLotsMatch(receipt, request["quantity"], stop=id_field == "stopOrderId"):
            raise UnresolvedOrder("Inconsistent execution status or lot count. Reconcile before continuing.")

        if receipt.get("executionReportStatus") == "EXECUTION_REPORT_STATUS_PARTIALLYFILL" and "lotsExecuted" not in receipt:
            return False

        if (
            receipt.get("executionReportStatus", "EXECUTION_REPORT_STATUS_NEW") == "EXECUTION_REPORT_STATUS_NEW"
            and not _cli_status._UnfilledOrderDetailMatches(receipt)
        ):
            raise UnresolvedOrder("Execution detail conflicts with an unfilled order acknowledgement.")

        return True

    def _ConfirmedOrderFill(
        self, receipt: dict, request: dict, instrument: dict, *, allow_sandbox_futures_points: bool = False,
    ) -> tuple[int | None, _FillBreakdown]:
        """Check execution evidence before sizing protection or reporting a successful limit fill."""

        if receipt["executionReportStatus"] == "EXECUTION_REPORT_STATUS_NEW":
            return 0, _FillBreakdown.COMPLETE

        # PostOrderResponse reports lotsExecuted. OrderState stages are never a substitute.
        filled = int(receipt["lotsExecuted"]) if "lotsExecuted" in receipt else None
        breakdown = _OrderFillBreakdown(
            receipt, request, filled, instrument, allow_sandbox_futures_points=allow_sandbox_futures_points,
        ) if filled is not None else _FillBreakdown.INVALID

        if filled is None or (request["orderType"] == "ORDER_TYPE_LIMIT" and breakdown is _FillBreakdown.INVALID):
            self._PauseTrade()

            if self._cli_writes is not None:
                self._cli_writes.IncompleteSequence()

            uLogger.warning("Trading paused. Reconcile the original order and executed lots before continuing.")

        return filled, breakdown

    def _ReadOrderFillBreakdown(
        self, receipt: dict, request: dict, instrument: dict, filled: int, server: str,
    ) -> _FillBreakdown:
        """Read stages for the acknowledged exchange order within the original submission scope."""

        account_id = request["accountId"]

        if (str(self.accountId), self.server) != (account_id, server):
            return _FillBreakdown.INVALID

        exchange_id = receipt["orderId"]
        payload = {"accountId": account_id, "orderId": exchange_id, "orderIdType": "ORDER_ID_TYPE_EXCHANGE"}

        try:
            state = self._GetOrderState(server, payload)

        except (ConnectionError, TimeoutError, TransportError) as error:
            if (str(self.accountId), self.server) == (account_id, server) and (
                not isinstance(error, TransportError)
                or error.kind in (TransportErrorKind.NETWORK, TransportErrorKind.NOT_FOUND,
                                  TransportErrorKind.RATE_LIMIT, TransportErrorKind.SERVER)
                or error.status_code == 408
            ):
                return _FillBreakdown.MISSING

            return _FillBreakdown.INVALID

        except (ArithmeticError, LookupError, OSError, RuntimeError, TypeError, ValueError):
            return _FillBreakdown.INVALID

        if "classCode" in receipt:
            instrument = {**instrument, "classCode": receipt["classCode"]}

        if (
            (str(self.accountId), self.server) != (account_id, server)
            or not _OrderRecordMatches(state, account_id)
            or state.get("orderId") != exchange_id
            or state.get("executionReportStatus") != receipt["executionReportStatus"]
            or not {"lotsRequested", "lotsExecuted"}.issubset(state)
            or "stopOrderType" in state
            or not self._MatchesListing(state, instrument)
        ):
            return _FillBreakdown.INVALID

        try:
            accepted = self._OrderAccepted(state, "orderId", dict(request, figi=instrument.get("figi", "")))

        except UnresolvedOrder:
            return _FillBreakdown.INVALID

        if not accepted or int(state["lotsExecuted"]) != filled:
            return _FillBreakdown.INVALID

        # State and submission amounts have different meanings. Validate each in its own response.
        return _OrderFillBreakdown(state, request, filled, instrument, order_state=True)

    def _GetOrderState(self, server: str, payload: dict[str, str]) -> dict:
        """Use the classic strict state route on the selected broker origin."""

        url = server + "/tinkoff.public.invest.api.contract.v1.OrdersService/GetOrderState"

        return self.SendAPIRequest(url, reqType="POST", _internalBody=payload)

    def ReconcileOrder(self, request_id: str) -> dict:
        """Read a market or limit order by its original request key, including after a restart.

        Use the same account and environment as the original submission. A lookup miss,
        ambiguous ID or inconsistent execution evidence raise UnresolvedOrder. Only repeat this read to check
        again. A successful lookup returns the broker state, including its exchange ID,
        without placing any orders or inferring the final commission.
        """

        _ValidateRequestId(request_id)

        if not self.accountId:
            raise ValueError("Account ID required")

        payload = {"accountId": str(self.accountId), "orderId": request_id, "orderIdType": "ORDER_ID_TYPE_REQUEST"}

        try:
            state = self._GetOrderState(self.server, payload)

        except RuntimeError as error:
            raise UnresolvedOrder("Order outcome unresolved. Repeat the lookup, never the submission.") from error

        exchange_id = state.get("orderId")
        status = state.get("executionReportStatus")

        if (
            not _OrderRecordMatches(state, payload["accountId"])
            or not isinstance(exchange_id, str)
            or not exchange_id or exchange_id.strip() != exchange_id
            or not isinstance(status, str)
            or status not in TKS_ORDER_STATES
            or status == "EXECUTION_REPORT_STATUS_UNSPECIFIED"
            or state.get("orderRequestId", request_id) != request_id
            or not _OrderLotsMatch(state)
            or not _OrderStateStagesMatch(state, request_id=request_id)
        ):
            raise UnresolvedOrder("Order outcome unresolved. The broker did not confirm a matching order state.")

        return state

    def Trade(
        self, operation: str, lots: int = 1, tp: float = 0., sl: float = 0., expDate: str = "Undefined",
        *, request_id: str | None = None,
    ) -> dict:
        """
        Universal method to create market order and make deal at the current price for current `accountId`. Returns JSON data with response.
        Stops cover only explicit executed lots. A fill without lotsExecuted pauses before protection.
        If both stops are requested, take profit goes first.
        Both protective prices use points for bonds and futures.
        A refused or unconfirmed stop pauses the session. A fully matched fill needs no stages unless
        protection was requested. In that case the client reads the same exchange order for stages.
        If the breakdown remains unavailable, the default policy allows one validated stop before
        pausing. Strict halt and contradictory evidence pause before any stop. The return value
        remains the primary order receipt.

        See also: `Order()` docstring. More simple methods than `Trade()` are `Buy()` and `Sell()`.

        :param operation: string "Buy" or "Sell".
        :param lots: volume, integer count of lots >= 1.
        :param tp: float > 0, target price for stop-order with "TP" type. It used as take profit parameter `targetPrice` in `self.Order()`.
        :param sl: float > 0, target price for stop-order with "SL" type. It used as stop loss parameter `targetPrice` in `self.Order()`.
        :param expDate: string "Undefined" by default or local date in the future,
                        it is a string with format `%Y-%m-%d %H:%M:%S`.
        :raises ValueError: invalid lots are rejected before instrument lookup or submission.
        :param request_id: optional unique UUID string for a market or limit submission. Persist it
                           before the first attempt. On restart call ReconcileOrder(request_id) only.
        :return: JSON with response from broker server.
        """

        self._RequireTradeReady()
        account_id, server = self.accountId, self.server
        _RequireLots(lots)

        if request_id is not None:
            _ValidateRequestId(request_id)

        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if operation is None or not operation or operation not in ("Buy", "Sell"):
            uLogger.error("❌ Invalid `operation` value! Allowed values are: `Buy` or `Sell`.")
            raise Exception("Incorrect value")

        tp = _NativePrice(0 if tp is None else tp).value
        sl = _NativePrice(0 if sl is None else sl).value

        if tp < 0 or sl < 0:
            raise ValueError("protective prices cannot be negative")

        needs_protection = tp > 0 or sl > 0
        protection_side = "Sell" if operation == "Buy" else "Buy"

        if needs_protection:
            _StopExpiry(expDate)

        if not (self._ticker or self._figi or self._uid):
            uLogger.error("❌ Either `ticker` or `figi` must be defined!")
            raise Exception("Ticker or FIGI required")

        instrument = self._PrepareOrderInstrument(
            operation, "Market", protection_side=protection_side if needs_protection else "",
        )
        self._CheckOrderScope(account_id, server)

        # Even an unpriced entry must not rely on inconsistent listing metadata.
        price_class = _OrderPriceClass(instrument)

        for price in (tp, sl):
            if price > 0:
                _OrderPrice(price, instrument)

        uLogger.debug(
            f"🛒 Opening [{operation}] market order: "
            f"ticker [{self._ticker}], FIGI [{self._figi}], lots [{lots}], "
            f"TP [{tp}], SL [{sl}], "
            f"expiration date of TP/SL orders [{expDate}]. Please wait..."
        )

        openTradeURL = server + r"/tinkoff.public.invest.api.contract.v1.OrdersService/PostOrder"
        body = {
            "instrumentId": _ListingKey(instrument),
            "orderId": request_id or str(uuid4()),
            "quantity": str(lots),
            "direction": "ORDER_DIRECTION_BUY" if operation == "Buy" else "ORDER_DIRECTION_SELL",  # see: TKS_ORDER_DIRECTIONS
            "accountId": str(account_id),
            "orderType": "ORDER_TYPE_MARKET",  # see: TKS_ORDER_TYPES
        }
        response, accepted = self._DispatchOrder(openTradeURL, body, instrument, "orderId")

        if accepted:
            status = response.get("executionReportStatus", "unreported")
            filled, breakdown = self._ConfirmedOrderFill(response, body, instrument)

            if filled is None:
                return response

            uLogger.info(
                f"🛒 [{operation}] market order [{response['orderId']}], ticker [{self._ticker}], "
                f"status [{status}], filled [{filled}/{lots}] lots."
            )

            if filled and breakdown is not _FillBreakdown.INVALID:
                for field, label in (("totalOrderAmount", "Total order amount"), ("initialCommission", "Initial commission"),
                                     ("executedOrderPrice", "Average execution price")):
                    try:
                        amount = _OptionalQuotation(response, field)

                    except (ArithmeticError, AttributeError, TypeError, ValueError):
                        uLogger.warning(f"{label} could not be decoded from the order acknowledgement.")

                        continue

                    if amount is not None:
                        uLogger.info(f"{label}: [{amount:.4f} {response[field].get('currency', '')}]")

            stops = [(kind, price) for kind, price in (("TP", tp), ("SL", sl)) if price > 0]
            protection_statuses = {kind: "not submitted" for kind, _ in stops}

            if needs_protection and breakdown is _FillBreakdown.MISSING:
                breakdown = self._ReadOrderFillBreakdown(response, body, instrument, filled, server)

            close_batch = _CLOSE_BATCH_FILL.get()
            requires_breakdown = (
                needs_protection or status != "EXECUTION_REPORT_STATUS_FILL"
                or (close_batch is not None and close_batch[0] is self)
            )
            incomplete = breakdown is _FillBreakdown.INVALID or (requires_breakdown and breakdown is _FillBreakdown.MISSING)

            if incomplete:
                if self._cli_writes is not None:
                    if needs_protection:
                        self._cli_writes.IncompleteProtection()

                    else:
                        self._cli_writes.IncompleteSequence()

                may_protect = (
                    breakdown is _FillBreakdown.MISSING
                    and self._fill_protection_policy is FillProtectionPolicy.PROTECT_THEN_PAUSE
                )
                stops = stops[:1] if may_protect else []

            elif stops and filled < lots:
                if self._cli_writes is None:
                    uLogger.warning(f"Protective stops can cover only the [{filled}] confirmed filled lots.")

                if self._strict_order_receipts:
                    self._order_submission_failed = True

                if self._cli_writes is not None:
                    self._cli_writes.IncompleteProtection()

            finished = False

            try:
                for stop_type, price in stops if filled else ():
                    if str(self.accountId) != body["accountId"] or self.server != server:
                        raise UnresolvedOrder("Account or endpoint changed while preparing protective orders.")

                    if not self._SelectionMatches(instrument, body["instrumentId"]):
                        raise UnresolvedOrder("Instrument selection changed while preparing protective orders.")

                    # The same ticker can identify a share and an ETF. Pin protection to the fill.
                    self._UseFIGI(instrument["figi"])
                    self._uid = instrument.get("uid", "")
                    stop_instrument = self._PrepareOrderInstrument(protection_side, "Stop")
                    fields = (
                        "figi", "uid", "ticker", "classCode", "lot", "currency", "step", "minPriceIncrement",
                        "type", "instrumentType", "instrumentKind",
                    )

                    if (
                        str(self.accountId) != body["accountId"] or self.server != server
                        or _OrderPriceClass(stop_instrument) != price_class
                        or (price_class == "bond" and stop_instrument.get("nominal") != instrument.get("nominal"))
                        or any(stop_instrument.get(key) != instrument.get(key) for key in fields)
                    ):
                        raise UnresolvedOrder("Endpoint or instrument terms changed while preparing protection.")

                    stop_reply = self._PostStopOrder(
                        instrument, body["accountId"], server, operation=protection_side,
                        lots=filled, target_price=price, limit_price=price, stop_type=stop_type,
                        expires_at=_StopExpiry(expDate), protection_statuses=protection_statuses,
                    )

                    if _OrderUnconfirmed(stop_reply, "stopOrderId"):
                        self._PauseTrade()

                        break

                finished = True

            except (ArithmeticError, LookupError, OSError, RuntimeError, TypeError, ValueError):
                if self._cli_writes is not None:
                    self._cli_writes.IncompleteProtection()

            finally:
                if incomplete or not finished:
                    self._PauseTrade()

                if self.Paused:
                    if needs_protection:
                        exposure = f"[{filled}] filled lots"

                        if filled and "acknowledged" not in protection_statuses.values():
                            exposure += f" and [{filled}] lots without confirmed protection"

                        outcomes = ", ".join(f"{kind} {outcome}" for kind, outcome in protection_statuses.items())
                        uLogger.warning(
                            f"Trading paused with {exposure}. {outcomes}. "
                            "Reconcile the original order, position and active stops."
                        )

                    else:
                        uLogger.warning(f"Trading paused with [{filled}] reported filled lots. Reconcile the original order and position.")

        elif self.Paused and self._cli_writes is None:
            uLogger.warning(f"⚠️ Market order for ticker [{self._ticker}] lacks confirmation. Reconcile before further action.")

        return response

    def Buy(self, lots: int = 1, tp: float = 0., sl: float = 0., expDate: str = "Undefined") -> dict:
        """
        More simple method than `Trade()`. Create `Buy` market order and make deal at the current price. Returns JSON data with response.
        A rejected or uncertain take profit ends the sequence before any requested stop loss.

        See also: `Order()` and `Trade()` docstrings.

        :param lots: volume, integer count of lots >= 1.
        :param tp: float > 0, take profit price of stop-order.
        :param sl: float > 0, stop loss price of stop-order.
        :param expDate: it's a local date in the future.
                        String has a format like this: `%Y-%m-%d %H:%M:%S`.
        :return: JSON with response from broker server.
        """
        return self.Trade(operation="Buy", lots=lots, tp=tp, sl=sl, expDate=expDate)

    def Sell(self, lots: int = 1, tp: float = 0., sl: float = 0., expDate: str = "Undefined") -> dict:
        """
        More simple method than `Trade()`. Create `Sell` market order and make deal at the current price. Returns JSON data with response.
        A rejected or uncertain take profit ends the sequence before any requested stop loss.

        See also: `Order()` and `Trade()` docstrings.

        :param lots: volume, integer count of lots >= 1.
        :param tp: float > 0, take profit price of stop-order.
        :param sl: float > 0, stop loss price of stop-order.
        :param expDate: it's a local date in the future.
                        String has a format like this: `%Y-%m-%d %H:%M:%S`.
        :return: JSON with response from broker server.
        """
        return self.Trade(operation="Sell", lots=lots, tp=tp, sl=sl, expDate=expDate)

    def _HaltClose(self) -> None:
        """Stop the enclosing close operation and keep its failure visible to the CLI."""

        self._close_halted = True
        self._order_submission_failed = True

    def _CheckClosePortfolio(self, portfolio: dict, account_id: str, server: str) -> None:
        """Reject conflicting account evidence while supporting legacy snapshots without raw fields."""

        self._CheckOrderScope(account_id, server)
        raw = portfolio.get("raw", {})

        if not isinstance(raw, dict) or any(
            not _OrderRecordMatches(raw.get(field, {}), str(account_id))
            for field in ("headers", "positions")
        ):
            raise _OrderScopeChanged("Portfolio account mismatch. Read a fresh portfolio before closing positions.")

    def _HoldingMatches(self, row: dict, selected: dict) -> bool:
        """Skip a verified sibling listing. Reject contradictory or insufficient holding data."""

        same_uid = bool(selected.get("uid")) and selected["uid"] in (row.get("instrumentUid"), row.get("uid"))
        same_figi = bool(selected.get("figi")) and selected["figi"] == row.get("figi")
        if not (same_uid or same_figi):
            return False

        if same_figi and not same_uid and self._ExposureKey(row) != self._ExposureKey(selected):
            return False

        if not _OrderInstrumentMatches(row, selected):
            raise UnresolvedOrder("Conflicting instrument identity in the portfolio.")

        return True

    def CloseTrades(self, instruments: list[str], portfolio: dict = None) -> None:
        """
        Close positions in order until a submitted close lacks a confirmed full fill.

        A later buy after a fill requires independent settlement evidence. This
        method pauses before that buy because the classic close API has no settlement source.

        :param instruments: list of instruments defined by tickers or FIGIs that must be closed.
        :param portfolio: pre-received dictionary with open trades, returned by `Overview()` method.
                         This avoids unnecessary downloading data from the server.
        """
        self._RequireTradeReady()
        account_id, server = self.accountId, self.server
        batch = _CLOSE_BATCH_FILL.get()
        has_prior_fill = batch[1] if batch is not None and batch[0] is self else False

        if instruments is None or not instruments:
            uLogger.error("❌ A list of tickers or FIGIs must be provided to use this method!")
            raise Exception("Ticker or FIGI required")

        if isinstance(instruments, str):
            instruments = [instruments]

        self._RefreshInstrumentCatalogue()
        explicitClose = self._cli_writes if self._cli_explicit_close else None

        self.instrumentIssues = ()
        if getattr(self, "iList", None):
            try:
                uniqueInstruments, missing_targets = self._ResolveTargets(instruments, closing=True, allow_uid=True)

            except ValueError as error:
                raise UnresolvedOrder("Inconsistent instrument catalogue. Refresh before closing.") from error

            if missing_targets and self._cli_writes is not None:
                self._cli_writes.preflight_notice = "\n".join(self.instrumentIssues)
                for _ in range(missing_targets):
                    self._cli_writes.MissingTarget()

        else:
            uniqueInstruments = self.GetUniqueFIGIs(instruments)

        if uniqueInstruments:
            if portfolio is None or not portfolio:
                portfolio = self.Overview(show=False)

            self._CheckClosePortfolio(portfolio, account_id, server)
            positions = [item for iType in TKS_INSTRUMENTS for item in portfolio["stat"][iType]]

            matched = []
            for target in uniqueInstruments:
                if isinstance(target, _ExactUID):
                    selected = _ResolveInstrument(self.iList, uid=target)
                    rows = [item for item in positions if self._HoldingMatches(item, selected)]

                else:
                    rows = [item for item in positions if item["figi"] == target]

                if rows:
                    matched.append((target, rows))

                elif self._cli_writes is not None:
                    self._cli_writes.MissingTarget()

            for index, (target, matches) in enumerate(matched):
                # Depository-blocked and tradable rows can refer to the same listing.
                # Only legacy rows may omit availableLots. Never promote a fractional close to one lot.
                if any(type(row.get("availableLots", 0)) is not int or row.get("availableLots", 0) < 0 for row in matches):
                    uLogger.warning("Invalid available lots. Refresh the portfolio before closing this position.")

                    if self._cli_writes is not None:
                        self._cli_writes.steps.append(_ExitCode.CONNECTOR_INVALID_RESPONSE)

                    continue

                instrument = max(matches, key=lambda item: item.get("availableLots", 0))

                lots = instrument.get("lots")
                volume = instrument.get("volume", lots)

                valid_volume = (
                    (type(volume) is int or (type(volume) is float and np.isfinite(volume)))
                    and (volume > 0 and instrument.get("direction") == "Long"
                         or volume < 0 and instrument.get("direction") == "Short")
                )

                # Overview preserves native holdings when it cannot derive a lot count.
                if (valid_volume and "lots" in instrument and lots is None
                        and "lotSize" in instrument and instrument["lotSize"] is None
                        and instrument.get("availableLots") == 0):
                    uLogger.warning(_LOT_SIZE_NOTICE)

                    if self._cli_writes is not None:
                        self._cli_writes.MissingTarget()
                        if not self._cli_writes.preflight_notice:
                            self._cli_writes.preflight_notice = _LOT_SIZE_NOTICE

                    continue

                if (not valid_volume or not (type(lots) is int or (type(lots) is float and np.isfinite(lots)))
                        or not (lots > 0 and volume > 0 or lots < 0 and volume < 0)
                        or instrument.get("availableLots", 0) > abs(lots)):
                    uLogger.warning("Inconsistent position. Refresh the portfolio before closing this position.")

                    if self._cli_writes is not None:
                        self._cli_writes.steps.append(_ExitCode.CONNECTOR_INVALID_RESPONSE)

                    continue

                figi = instrument["figi"]
                self._UseFIGI(figi)
                self._uid = str(target) if isinstance(target, _ExactUID) else instrument.get("instrumentUid", "")
                self._ticker = instrument["ticker"]

                tradeLots = instrument.get("availableLots")

                if instrument.get("blocked") is None:
                    uLogger.warning("Unknown reservation. Refresh the portfolio before closing this position.")

                    if self._cli_writes is not None:
                        self._cli_writes.steps.append(_ExitCode.PLATFORM_CONTEXT_INVALID)

                    continue

                if tradeLots is None:
                    # Historical caller-supplied snapshots use the original lot-based close contract.
                    tradeLots = int(max(0, abs(instrument["lots"]) - abs(instrument["blocked"])))

                if tradeLots == 0 and explicitClose is not None:
                    explicitClose.steps.append(_ExitCode.PLATFORM_CONTEXT_INVALID)
                    uLogger.debug("No available lots for the requested close. Refresh the portfolio and check pending orders.")

                    continue

                uLogger.debug("📤 Closing trade of instrument: ticker [{}], FIGI[{}], lots [{}]{}. Please wait...".format(
                    self._ticker,
                    self._figi,
                    int(instrument["lots"]),
                    ", blocked [{}]".format(instrument["blocked"]) if instrument["blocked"] > 0 else "",
                ))

                if tradeLots > 0:
                    if self._instrument_cache is not None:
                        current_terms = self._CatalogueTerms(self.iList, figi=figi, uid=self._uid)
                        if not _OrderInstrumentMatches(instrument, current_terms):
                            raise UnresolvedOrder("Position identity changed before close.")

                        self._uid = current_terms.get("uid") or ""
                        self._class_code = current_terms.get("classCode") or ""
                        snapshot_lot = instrument.get("lotSize")

                        if snapshot_lot is None and instrument.get("lots") and "volume" in instrument:
                            snapshot_lot = instrument["volume"] / instrument["lots"]

                        if not current_terms or current_terms["lot"] != snapshot_lot:
                            raise RuntimeError("Instrument lot size changed. Please read a new portfolio before closing the position")

                    if instrument["blocked"] > 0:
                        uLogger.info(f"ℹ️ Reservation reported for [{self._ticker}]. Only [{tradeLots}] lots available to close the position.")

                    self._CheckOrderScope(account_id, server)
                    operation = "Sell" if instrument["direction"] == "Long" else "Buy"

                    if operation == "Buy" and has_prior_fill:
                        self._PauseTrade()
                        self._HaltClose()

                        if self._cli_writes is not None:
                            self._cli_writes.steps.append(_ExitCode.CONNECTOR_PARTIAL)

                        uLogger.warning(
                            "Trading paused before buying to close a short position. "
                            "Reconcile available and blocked funds against confirmed fills "
                            "and verify current collateral for futures before continuing."
                        )

                        return

                    self._ticker = ""  # Keep the verified native IDs pinned through the closing order.
                    # A single complete liquidation has no further close steps to authorize.
                    needs_breakdown = len(matched) > 1 or tradeLots < abs(lots)
                    close_token = _CLOSE_BATCH_FILL.set((self, has_prior_fill) if needs_breakdown else batch)

                    try:
                        receipt = self.Trade(operation=operation, lots=tradeLots)

                    finally:
                        _CLOSE_BATCH_FILL.reset(close_token)

                    status = receipt.get("executionReportStatus") if isinstance(receipt, dict) else None

                    if (
                        self.Paused or _OrderUnconfirmed(receipt, "orderId")
                        or status != "EXECUTION_REPORT_STATUS_FILL"
                    ):
                        self._HaltClose()

                        if self._cli_writes is not None and (
                            status == "EXECUTION_REPORT_STATUS_PARTIALLYFILL" or index + 1 < len(matched)
                        ):
                            self._cli_writes.IncompleteSequence()

                        uLogger.warning("Position close incomplete. Reconcile fills and remaining lots before continuing.")

                        return

                    has_prior_fill = True

                    if batch is not None and batch[0] is self:
                        _CLOSE_BATCH_FILL.set((self, True))

                else:
                    uLogger.warning(f"⚠️ No available not blocked lots to close position for ticker [{self._ticker}]. All lots may be reserved by pending orders. Try again later or cancel some orders manually.")

    def CloseAllTrades(self, iType: str, portfolio: dict = None) -> None:
        """
        Close all positions of given instruments with defined type.

        :param iType: type of the instruments that be closed, it must be one of supported types in `TKS_INSTRUMENTS` list.
        :param portfolio: pre-received dictionary with open trades, returned by `Overview()` method.
                         This avoids unnecessary downloading data from the server.
        """
        self._RequireTradeReady()
        account_id, server = self.accountId, self.server

        if iType not in TKS_INSTRUMENTS:
            uLogger.warning(f"⚠️ Instrument type must be one of the supported types: {', '.join(TKS_INSTRUMENTS)}. Given: [{iType}].")

        else:
            if portfolio is None or not portfolio:
                portfolio = self.Overview(show=False)

            self._CheckClosePortfolio(portfolio, account_id, server)
            figis = [_ListingKey(item) for item in portfolio["stat"][iType]]
            if self.moreDebug:
                uLogger.debug("Instrument FIGIs with type [{}] that will be closed: {}".format(iType, figis))

            if figis and portfolio:
                self.CloseTrades(figis, portfolio)

            else:
                uLogger.info(f"ℹ️ Instrument tickers with type [{iType}] not found — nothing to close.")

    def Order(
        self, operation: str, orderType: str, lots: int, targetPrice: float, limitPrice: float = 0.,
        stopType: str = "Limit", expDate: str = "Undefined", *, request_id: str | None = None,
    ) -> dict:
        """
        Universal method to create market or limit orders with all available parameters for current `accountId`.
        See more simple methods: `BuyLimit()`, `BuyStop()`, `SellLimit()`, `SellStop()`.

        If orderType is "Limit" then create pending limit-order below current price if operation is "Buy" and above
        current price if operation is "Sell". A limit order has no expiration date, it lasts until the end of the trading day.

        A marketable limit order may fill immediately at its limit price or better.
        The execution report contains the broker's status and confirmed filled quantity.

        If orderType is "Stop" then creates stop-order with any direction "Buy" or "Sell".
        When current price will go up or down to target price value then broker opens a limit order.
        Stop-order is opened with unlimited expiration date by default, or you can define expiration date with expDate parameter.

        The connector sends the order once. After a network failure, verify the broker's order state before submitting again.

        :param operation: string "Buy" or "Sell".
        :param orderType: string "Limit" or "Stop".
        :param lots: volume, integer count of lots >= 1.
        :param targetPrice: positive price. Bond limit orders take clean settlement currency per bond.
                            Both bond stop-order prices take percentage points of outstanding nominal.
                            Futures limits and both futures stop-order prices use points.
        :param limitPrice: limit price >= 0. This parameter only makes sense for stop-order. If limitPrice = 0, then it set as targetPrice.
                           Broker will create limit-order with price equal to limitPrice, when current price goes to target price of stop-order.
        :param stopType: string "Limit" by default. This parameter only makes sense for stop-order. There are 3 stop-order types
                         "SL", "TP", "Limit" for "Stop loss", "Take profit" and "Stop limit" types accordingly.
                         A missing type or the empty expiry placeholder selects "Limit".
                         An unrecognized value raises ValueError before instrument lookup.
        :param expDate: string "Undefined" by default or local date in the future.
                        String has a format like this: `%Y-%m-%d %H:%M:%S`.
                        This date is converting to UTC format for server. This parameter only makes sense for stop-order.
                        A limit order has no expiration date, it lasts until the end of the trading day.
        :raises ValueError: invalid lots are rejected before instrument lookup or submission.
        :param request_id: optional unique UUID string for a market or limit submission. Persist it
                           before the first attempt. On restart call ReconcileOrder(request_id) only.
        :return: JSON with response from broker server.
        """

        self._RequireTradeReady()
        account_id, server = self.accountId, self.server
        _RequireLots(lots)

        if request_id is not None:
            if orderType != "Limit":
                raise ValueError("Only market and limit orders support request-key recovery")

            _ValidateRequestId(request_id)

        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if operation is None or not operation or operation not in ("Buy", "Sell"):
            uLogger.error("❌ Invalid `operation` value! Allowed values are: `Buy` or `Sell`.")
            raise Exception("Incorrect value")

        if orderType is None or not orderType or orderType not in ("Limit", "Stop"):
            uLogger.error("❌ Invalid `orderType` value! Allowed values are: `Limit` or `Stop`.")
            raise Exception("Incorrect value")

        targetPrice = _NativePrice(targetPrice).value
        limitPrice = _NativePrice(0 if limitPrice is None else limitPrice).value

        if targetPrice <= 0 or limitPrice < 0:
            raise ValueError("target price must be positive and limit price non-negative")

        if limitPrice == 0:
            limitPrice = targetPrice

        if orderType == "Stop":
            stopType = _StopType(stopType)

        expDateUTC = _StopExpiry(expDate) if orderType == "Stop" else ""

        if not (self._ticker or self._figi or self._uid):
            uLogger.error("❌ Either `ticker` or `figi` must be defined!")
            raise Exception("Ticker or FIGI required")

        instrument = self._PrepareOrderInstrument(operation, orderType)
        self._CheckOrderScope(account_id, server)

        if orderType == "Stop":
            return self._PostStopOrder(
                instrument, str(account_id), server, operation=operation, lots=lots, target_price=targetPrice,
                limit_price=limitPrice, stop_type=stopType, expires_at=expDateUTC,
            )

        target_payload = _OrderPrice(targetPrice, instrument, limit_order=True)

        if orderType == "Limit":
            price_class = _OrderPriceClass(instrument)
            quote_unit = "points" if price_class == "future" else instrument["currency"]
            uLogger.debug(
                f"📋 Creating pending limit-order: "
                f"ticker [{self._ticker}], FIGI [{self._figi}], action [{operation}], lots [{lots}] "
                f"and the target price [{targetPrice} {quote_unit}]. Please wait..."
            )

            openOrderURL = server + r"/tinkoff.public.invest.api.contract.v1.OrdersService/PostOrder"
            body = {
                "instrumentId": _ListingKey(instrument),
                "orderId": request_id or str(uuid4()),
                "quantity": str(lots),
                "price": target_payload,
                "direction": "ORDER_DIRECTION_BUY" if operation == "Buy" else "ORDER_DIRECTION_SELL",  # see: TKS_ORDER_DIRECTIONS
                "accountId": str(account_id),
                "orderType": "ORDER_TYPE_LIMIT",  # see: TKS_ORDER_TYPES
            }

            if price_class == "bond":
                body["priceType"] = "PRICE_TYPE_CURRENCY"

            elif price_class == "future":
                body["priceType"] = "PRICE_TYPE_POINT"

            response, accepted = self._DispatchOrder(openOrderURL, body, instrument, "orderId")

            if accepted:
                self._ConfirmedOrderFill(
                    response, body, instrument, allow_sandbox_futures_points=server == TKS_SANDBOX_REST_URL,
                )

                if self.Paused:
                    return response

                uLogger.info(
                    f"📋 Limit-order [{response['orderId']}], ticker [{self._ticker}], FIGI [{self._figi}], "
                    f"action [{operation}], lots [{lots}], target price [{targetPrice} {quote_unit}], "
                    f"broker status [{response.get('executionReportStatus', 'unreported')}]."
                )

            elif self._cli_writes is None:
                uLogger.warning("⚠️ Limit order lacks confirmation. Reconcile before further action.")

        return response

    def _PostStopOrder(
        self, instrument: dict, account_id: str, server: str, *, operation: str, lots: int, target_price: Decimal,
        limit_price: Decimal, stop_type: str, expires_at: str, protection_statuses: dict[str, str] | None = None,
    ) -> dict:
        """Submit a scoped stop and record its outcome for a parent trade when requested."""

        in_points = _OrderPriceClass(instrument) in ("bond", "future")
        quote_unit = "points" if in_points else instrument["currency"]
        uLogger.debug(
            f"🔔 Creating stop-order: ticker [{instrument['ticker']}], FIGI [{instrument['figi']}], "
            f"action [{operation}], lots [{lots}], target price [{target_price} {quote_unit}], "
            f"limit price [{limit_price} {quote_unit}], stop-order type [{stop_type}]. Please wait..."
        )

        url = server + "/tinkoff.public.invest.api.contract.v1.StopOrdersService/PostStopOrder"
        stop_order_type = {
            "SL": "STOP_ORDER_TYPE_STOP_LOSS", "TP": "STOP_ORDER_TYPE_TAKE_PROFIT", "Limit": "STOP_ORDER_TYPE_STOP_LIMIT",
        }[stop_type]
        body = {
            "instrumentId": _ListingKey(instrument),
            "orderId": str(uuid4()),
            "quantity": str(lots),
            "price": _OrderPrice(limit_price, instrument),
            "stopPrice": _OrderPrice(target_price, instrument),
            "direction": "STOP_ORDER_DIRECTION_BUY" if operation == "Buy" else "STOP_ORDER_DIRECTION_SELL",
            "accountId": account_id,
            "expirationType": "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_DATE" if expires_at else "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL",
            "stopOrderType": stop_order_type,
        }

        if in_points:
            body["priceType"] = "PRICE_TYPE_POINT"

        if expires_at:
            body["expireDate"] = expires_at

        self._RequireTradeReady()

        if str(self.accountId) != account_id or self.server != server:
            raise UnresolvedOrder("Account or endpoint changed while preparing a stop order.")

        if protection_statuses is not None:
            protection_statuses[stop_type] = "unconfirmed"

        try:
            response, accepted = self._DispatchOrder(url, body, instrument, "stopOrderId")

        except _OrderScopeChanged:
            if protection_statuses is not None:
                protection_statuses[stop_type] = "not submitted"

            raise

        if accepted:
            if protection_statuses is not None:
                protection_statuses[stop_type] = "acknowledged"

            expiry_label = (
                datetime.strptime(expires_at, TKS_DATE_TIME_FORMAT_EXT).strftime(TKS_PRINT_DATE_TIME_FORMAT)
                if expires_at else TKS_STOP_ORDER_EXPIRATION_TYPES["STOP_ORDER_EXPIRATION_TYPE_UNSPECIFIED"]
            )
            uLogger.info(
                f"🔔 Stop-order [{response['stopOrderId']}] was created: "
                f"ticker [{instrument['ticker']}], FIGI [{instrument['figi']}], action [{operation}], lots [{lots}], "
                f"target price [{target_price} {quote_unit}], limit price [{limit_price} {quote_unit}], "
                f"stop-order type [{TKS_STOP_ORDER_TYPES[stop_order_type]}] and expiration date [{expiry_label}] UTC"
            )

        elif self._cli_writes is None:
            uLogger.warning("⚠️ Stop order lacks confirmation. Reconcile before further action.")

        return response

    def BuyLimit(self, lots: int, targetPrice: float) -> dict:
        """
        Create pending `Buy` limit-order (below current price). You must specify only 2 parameters:
        `lots` and `target price` to open buy limit-order. A marketable limit order may fill immediately at its limit price or better.
        See also: `Order()` docstring.

        :param lots: volume, integer count of lots >= 1.
        :param targetPrice: positive price. Bond limits take clean cash per bond. Futures limits take points.
        :return: JSON with response from broker server.
        """
        return self.Order(operation="Buy", orderType="Limit", lots=lots, targetPrice=targetPrice)

    def BuyStop(self, lots: int, targetPrice: float, limitPrice: float = 0., stopType: str = "Limit", expDate: str = "Undefined") -> dict:
        """
        Create `Buy` stop-order. You must specify at least 2 parameters: `lots` `target price` to open buy stop-order.
        In additional you can specify 3 parameters for buy stop-order: `limit price` >=0, `stop type` = Limit|SL|TP,
        `expiration date` = Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`. When current price will go up or down to
        target price value then broker opens a limit order. See also: `Order()` docstring.

        :param lots: volume, integer count of lots >= 1.
        :param targetPrice: positive trigger price. Both stop prices use points for bonds and futures. Bond points are percentages of nominal.
        :param limitPrice: limit price >= 0 (limitPrice = targetPrice if limitPrice is 0). Broker will create limit-order
                           with price equal to limitPrice, when current price goes to target price of buy stop-order.
        :param stopType: string "Limit" by default. There are 3 stop-order types "SL", "TP", "Limit"
                         for "Stop loss", "Take profit" and "Stop limit" types accordingly.
        :param expDate: string "Undefined" by default or local date in the future.
                        String has a format like this: `%Y-%m-%d %H:%M:%S`.
                        This date is converting to UTC format for server.
        :return: JSON with response from broker server.
        """
        return self.Order(operation="Buy", orderType="Stop", lots=lots, targetPrice=targetPrice, limitPrice=limitPrice, stopType=stopType, expDate=expDate)

    def SellLimit(self, lots: int, targetPrice: float) -> dict:
        """
        Create pending `Sell` limit-order (above current price). You must specify only 2 parameters:
        `lots` and `target price` to open sell limit-order. A marketable limit order may fill immediately at its limit price or better.
        See also: `Order()` docstring.

        :param lots: volume, integer count of lots >= 1.
        :param targetPrice: positive price. Bond limits take clean cash per bond. Futures limits take points.
        :return: JSON with response from broker server.
        """
        return self.Order(operation="Sell", orderType="Limit", lots=lots, targetPrice=targetPrice)

    def SellStop(self, lots: int, targetPrice: float, limitPrice: float = 0., stopType: str = "Limit", expDate: str = "Undefined") -> dict:
        """
        Create `Sell` stop-order. You must specify at least 2 parameters: `lots` `target price` to open sell stop-order.
        In addition, you can specify 3 parameters in sell stop-order: `limit price` >=0, `stop type` = Limit|SL|TP,
        `expiration date` = Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`. When current price will go up or down to
        target price value then broker opens a limit order. See also: `Order()` docstring.

        :param lots: volume, integer count of lots >= 1.
        :param targetPrice: positive trigger price. Both stop prices use points for bonds and futures. Bond points are percentages of nominal.
        :param limitPrice: limit price >= 0 (limitPrice = targetPrice if limitPrice is 0). Broker will create limit-order
                           with price equal to limitPrice, when current price goes to target price of sell stop-order.
        :param stopType: string "Limit" by default. There are 3 stop-order types "SL", "TP", "Limit"
                         for "Stop loss", "Take profit" and "Stop limit" types accordingly.
        :param expDate: string "Undefined" by default or local date in the future.
                        String has a format like this: `%Y-%m-%d %H:%M:%S`.
                        This date is converting to UTC format for server.
        :return: JSON with response from broker server.
        """
        return self.Order(operation="Sell", orderType="Stop", lots=lots, targetPrice=targetPrice, limitPrice=limitPrice, stopType=stopType, expDate=expDate)

    def _CheckOrderScope(self, account_id: str, server: str) -> None:
        """Abort remaining order actions if their account or broker origin has changed."""

        if self.accountId != account_id or self.server != server:
            raise _OrderScopeChanged("Account or endpoint changed during the order operation. Check affected orders before continuing.")

    def CloseOrders(self, orderIDs: list, allOrdersIDs: list = None, allStopOrdersIDs: list = None) -> None:
        """
        Validate duplicate and overlapping targets before writing. Stop on a missing or uncertain cancellation.

        :param orderIDs: list of strings with `orderId` or `stopOrderId`.
        :param allOrdersIDs: pre-received lists of all active pending limit orders.
                             This avoids unnecessary downloading data from the server.
        :param allStopOrdersIDs: pre-received lists of all active stop orders.
        """
        account_id, server = self.accountId, self.server

        if not account_id:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if orderIDs:
            if allOrdersIDs is None:
                self._CheckOrderScope(account_id, server)
                rawOrders = self.RequestPendingOrders()
                self._CheckOrderScope(account_id, server)
                allOrdersIDs = [item["orderId"] for item in rawOrders]  # all pending limit orders ID

            if allStopOrdersIDs is None:
                self._CheckOrderScope(account_id, server)
                rawStopOrders = self.RequestStopOrders()
                self._CheckOrderScope(account_id, server)
                allStopOrdersIDs = [item["stopOrderId"] for item in rawStopOrders]  # all stop orders ID

            if (
                len(set(orderIDs)) != len(orderIDs)
                or len(set(allOrdersIDs)) != len(allOrdersIDs)
                or len(set(allStopOrdersIDs)) != len(allStopOrdersIDs)
                or any(identifier in allOrdersIDs and identifier in allStopOrdersIDs for identifier in orderIDs)
            ):
                self._HaltClose()

                if self._cli_writes is not None:
                    self._cli_writes.MissingTarget()

                    return

                raise ValueError("Duplicate or ambiguous order ID. Check both regular and stop orders before cancelling.")

            for orderID in orderIDs:
                idInPendingOrders = orderID in allOrdersIDs
                idInStopOrders = orderID in allStopOrdersIDs

                if not (idInPendingOrders or idInStopOrders):
                    self._HaltClose()

                    if self._cli_writes is not None:
                        self._cli_writes.MissingTarget()

                    else:
                        uLogger.warning("Order ID missing. Refresh active orders before continuing.")

                    return

                else:
                    if idInPendingOrders:
                        if self.moreDebug:
                            uLogger.debug("Cancelling pending order with ID: [{}]. Please wait...".format(orderID))

                        # REST API for request: https://tinkoff.github.io/investAPI/swagger-ui/#/OrdersService/OrdersService_CancelOrder
                        body = json.dumps({"accountId": account_id, "orderId": orderID})
                        closeURL = server + r"/tinkoff.public.invest.api.contract.v1.OrdersService/CancelOrder"
                        self._CheckOrderScope(account_id, server)
                        self.body = body

                        if self._cli_writes is not None:
                            self._cli_writes.Begin()

                        responseJSON = self.SendAPIRequest(closeURL, reqType="POST", _internalBody=body, strict=True)

                        if _CancellationMatches(responseJSON, self.accountId, "orderId", orderID):
                            if self._cli_writes is not None:
                                self._cli_writes.Cancelled()

                            if self.moreDebug:
                                uLogger.debug("Success time marker received from server: [{}] (UTC)".format(responseJSON["time"]))

                            uLogger.info(f"❎ Pending order with ID [{orderID}] was successfully cancelled.")

                        else:
                            self._HaltClose()

                            if self._cli_writes is None:
                                uLogger.warning(
                                    f"⚠️ Unknown issue occurred while cancelling pending order with ID [{orderID}]. "
                                    "Reconcile the order state before any further action."
                                )

                            return

                    elif idInStopOrders:
                        if self.moreDebug:
                            uLogger.debug("Cancelling stop order with ID: [{}]. Please wait...".format(orderID))

                        # REST API for request: https://tinkoff.github.io/investAPI/swagger-ui/#/StopOrdersService/StopOrdersService_CancelStopOrder
                        body = json.dumps({"accountId": account_id, "stopOrderId": orderID})
                        closeURL = server + r"/tinkoff.public.invest.api.contract.v1.StopOrdersService/CancelStopOrder"
                        self._CheckOrderScope(account_id, server)
                        self.body = body

                        if self._cli_writes is not None:
                            self._cli_writes.Begin()

                        responseJSON = self.SendAPIRequest(closeURL, reqType="POST", _internalBody=body, strict=True)

                        if _CancellationMatches(responseJSON, self.accountId, "stopOrderId", orderID):
                            if self._cli_writes is not None:
                                self._cli_writes.Cancelled()

                            if self.moreDebug:
                                uLogger.debug("Success time marker received from server: [{}] (UTC)".format(responseJSON["time"]))

                            uLogger.info(f"❎ Stop order with ID [{orderID}] was successfully cancelled.")

                        else:
                            self._HaltClose()

                            if self._cli_writes is None:
                                uLogger.warning(
                                    f"⚠️ Unknown issue occurred while cancelling stop order with ID [{orderID}]. "
                                    "Reconcile the order state before any further action."
                                )

                            return

    def CloseAllOrders(self) -> None:
        """
        Gets a list of open pending and stop orders and cancel it all.
        """
        account_id, server = self.accountId, self.server
        self._CheckOrderScope(account_id, server)
        rawOrders = self.RequestPendingOrders()
        self._CheckOrderScope(account_id, server)
        allOrdersIDs = [item["orderId"] for item in rawOrders]  # all pending limit orders ID
        lenOrders = len(allOrdersIDs)

        self._CheckOrderScope(account_id, server)
        rawStopOrders = self.RequestStopOrders()
        self._CheckOrderScope(account_id, server)
        allStopOrdersIDs = [item["stopOrderId"] for item in rawStopOrders]  # all stop orders ID
        lenSOrders = len(allStopOrdersIDs)

        if lenOrders > 0 or lenSOrders > 0:
            uLogger.debug(
                f"🔎 Found [{lenOrders}] pending orders and [{lenSOrders}] stop orders. Attempting to cancel all — please wait..."
            )

            self._CheckOrderScope(account_id, server)
            self.CloseOrders(allOrdersIDs + allStopOrdersIDs, allOrdersIDs, allStopOrdersIDs)

        else:
            uLogger.info("ℹ️ No active orders found — nothing to cancel.")

    def CloseAll(self, *args) -> None:
        """
        Close all available (not blocked) opened trades and orders.

        Also, you can select one or more keywords case-insensitive:
        `orders`, `shares`, `bonds`, `etfs` and `futures` from `TKS_INSTRUMENTS` enum to specify trades type.

        Currency positions you must close manually using buy or sell operations, `CloseTrades()` or `CloseAllTrades()` methods.
        """

        self._RequireTradeReady()
        account_id, server = self.accountId, self.server
        self._close_halted = False
        selected = {name.lower() for name in args}

        if self.moreDebug:
            uLogger.debug("Closing selected orders and available positions. Currency positions require manual closure.")

        if not selected or "orders" in selected:
            self.CloseAllOrders()

            if self._close_halted or selected == {"orders"}:
                return

        self._CheckOrderScope(account_id, server)
        overview = self.Overview(show=False)
        self._CheckClosePortfolio(overview, account_id, server)

        batch_token = _CLOSE_BATCH_FILL.set((self, False))

        try:
            for category in TKS_INSTRUMENTS:
                if category != "Currencies" and (not selected or category.lower() in selected):
                    self._CheckOrderScope(account_id, server)
                    self.CloseAllTrades(category, overview)

                    if self._close_halted:
                        return

        finally:
            _CLOSE_BATCH_FILL.reset(batch_token)

    def CloseAllByTicker(self, instrument: str) -> None:
        """
        Close all available (not blocked) opened trades and orders for one instrument defined by its ticker.

        This method searches opened trade and orders of instrument throw all portfolio and then use
        `CloseTrades()` and `CloseOrders()` methods to close trade and cancel all orders for that instrument.

        See also: `IsInLimitOrders()`, `GetLimitOrderIDs()`, `IsInStopOrders()`, `GetStopOrderIDs()`, `CloseTrades()` and `CloseOrders()`.

        :param instrument: string with ticker.
        """
        self._RequireTradeReady()
        account_id, server = self.accountId, self.server

        if instrument is None or not instrument:
            uLogger.error("❌ Variable `ticker` must be defined to use this method!")
            raise Exception("Ticker required")

        self._UseFIGI("")
        self._ticker = instrument.upper()
        self._selection_used = False
        resolved = self.SearchByTicker()

        if resolved:
            self._CheckOrderScope(account_id, server)
            self.CloseAllByFIGI(_ListingKey(resolved))
            self._ticker, self._figi = resolved["ticker"], resolved["figi"]

    def CloseAllByFIGI(self, instrument: str) -> None:
        """
        Close all available (not blocked) opened trades and orders for one instrument defined by its FIGI id.

        This method searches opened trade and orders of instrument throw all portfolio and then use
        `CloseTrades()` and `CloseOrders()` methods to close trade and cancel all orders for that instrument.

        See also: `IsInLimitOrders()`, `GetLimitOrderIDs()`, `IsInStopOrders()`, `GetStopOrderIDs()`, `CloseTrades()` and `CloseOrders()`.

        :param instrument: string with FIGI id.
        """
        self._RequireTradeReady()
        account_id, server = self.accountId, self.server

        if instrument is None or not instrument:
            uLogger.error("❌ Variable `figi` must be defined to use this method!")
            raise Exception("FIGI required")

        self._close_halted = False
        if getattr(self, "iList", None):
            self._RefreshInstrumentCatalogue()
            selected = (_ResolveInstrument(self.iList, uid=instrument) if isinstance(instrument, _ExactUID)
                        else _ResolveInstrument(self.iList, figi=instrument))
            instrument = _ListingKey(selected)

        else:
            instrument = _ExactFIGI(instrument)

        overview = self.Overview(show=False)  # get user portfolio with all open trades info

        self._CheckClosePortfolio(overview, account_id, server)
        self._UseFIGI(instrument)

        limitAll = [item["orderID"] for item in overview["stat"]["orders"]]  # list of all pending limit order IDs
        stopAll = [item["orderID"] for item in overview["stat"]["stopOrders"]]  # list of all stop order IDs

        if limitAll and self.IsInLimitOrders(portfolio=overview):
            if self.moreDebug:
                uLogger.debug("Closing all opened pending limit orders for the instrument with FIGI [{}]. Please wait...")

            self._CheckOrderScope(account_id, server)
            self.CloseOrders(orderIDs=self.GetLimitOrderIDs(portfolio=overview), allOrdersIDs=limitAll, allStopOrdersIDs=stopAll)

            if self._close_halted:
                return

        if stopAll and self.IsInStopOrders(portfolio=overview):
            if self.moreDebug:
                uLogger.debug("Closing all opened stop orders for the instrument with FIGI [{}]. Please wait...")

            self._CheckOrderScope(account_id, server)
            self.CloseOrders(orderIDs=self.GetStopOrderIDs(portfolio=overview), allOrdersIDs=limitAll, allStopOrdersIDs=stopAll)

            if self._close_halted:
                return

        if limitAll or stopAll:
            self._CheckOrderScope(account_id, server)
            overview = self.Overview(show=False)
            self._CheckClosePortfolio(overview, account_id, server)
            self._UseFIGI(instrument)

        if self.IsInPortfolio(portfolio=overview):
            if self.moreDebug:
                uLogger.debug("Closing all available (not blocked) opened trade for the instrument with FIGI [{}]. Please wait...")

            self._CheckOrderScope(account_id, server)
            self.CloseTrades(instruments=[instrument], portfolio=overview)

    def _HoldingRows(self, portfolio: dict | None, *sections: str) -> list[dict]:
        """Resolve before filtering. A position or active order cannot disambiguate a ticker."""

        if not (self._ticker or self._figi or self._uid):
            return []

        if getattr(self, "iList", None) or not self._figi:
            selected = self._SelectedInstrument()

        else:
            selected = {"figi": self._figi}

        stats = (portfolio or self.Overview(show=False))["stat"]
        matches = []

        for section in sections:
            for row in stats[section]:
                if self._HoldingMatches(row, selected):
                    matches.append(row)

        return matches

    def IsInPortfolio(self, portfolio: dict = None) -> bool:
        """Check for the uniquely selected trading record in the portfolio."""

        return bool(self._HoldingRows(portfolio, *TKS_INSTRUMENTS))

    def GetInstrumentFromPortfolio(self, portfolio: dict = None) -> dict:
        """Return the exact position, or None when that instrument is not held."""

        return next(iter(self._HoldingRows(portfolio, *TKS_INSTRUMENTS)), None)

    def IsInLimitOrders(self, portfolio: dict = None) -> bool:
        """Check for a pending limit order on the selected trading record."""

        return bool(self._HoldingRows(portfolio, "orders"))

    def GetLimitOrderIDs(self, portfolio: dict = None) -> list[str]:
        """List limit order IDs for this instrument only."""

        return [row["orderID"] for row in self._HoldingRows(portfolio, "orders")]

    def IsInStopOrders(self, portfolio: dict = None) -> bool:
        """Check for a pending stop order on the selected trading record."""

        return bool(self._HoldingRows(portfolio, "stopOrders"))

    def GetStopOrderIDs(self, portfolio: dict = None) -> list[str]:
        """List stop order IDs for this instrument only."""

        return [row["orderID"] for row in self._HoldingRows(portfolio, "stopOrders")]

    def RequestLimits(self) -> dict:
        """
        Method for obtaining the available funds for withdrawal for current `accountId`.
        Incomplete broker reports raise IncompleteQuery before any balances are reported.

        See also:
        - REST API for limits: https://tinkoff.github.io/investAPI/swagger-ui/#/OperationsService/OperationsService_GetWithdrawLimits
        - `OverviewLimits()` method

        :return: dict with raw data from server that contains free funds for withdrawal. Example of dict:
                 `{"money": [{"currency": "rub", "units": "100", "nano": 290000000}, {...}], "blocked": [...], "blockedGuarantee": [...]}`.
                 Here `money` is an array of portfolio currency positions, `blocked` is an array of blocked currency
                 positions of the portfolio and `blockedGuarantee` is locked money under collateral for futures.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        if self.moreDebug:
            uLogger.debug("Requesting funds for withdrawal. Please wait...")

        account_id, origin = self.accountId, self.server
        self.body = json.dumps({"accountId": account_id})
        portfolioURL = origin + r"/tinkoff.public.invest.api.contract.v1.OperationsService/GetWithdrawLimits"

        try:
            rawLimits = self.SendAPIRequest(portfolioURL, reqType="POST", strict=True)

        except TransportError as error:
            if error.kind is not TransportErrorKind.INVALID_PAYLOAD:
                raise

            raise IncompleteQuery("The broker did not return complete withdrawal limits") from None

        if self.accountId != account_id or self.server != origin:
            raise IncompleteQuery("The account report scope changed during the request")

        _CheckAccountReportRecord(rawLimits, account_id)

        for field in ("money", "blocked", "blockedGuarantee"):
            rows = _QueryRows(rawLimits, field)

            for item in rows:
                _CheckAccountReportRecord(item, account_id)

            try:
                DecodeMoneyRows(rows, nonnegative=True)

            except (TypeError, ValueError):
                raise IncompleteQuery(f"The broker returned invalid amounts in {field}") from None

        if self.moreDebug:
            uLogger.debug("Records about available funds for withdrawal successfully received")

        return rawLimits

    def OverviewLimits(self, show: bool = False, onlyFiles=False) -> dict:
        """
        Method for parsing and show table with available funds for withdrawal for current `accountId`.

        See also: `RequestLimits()`.

        :param show: if `False` then only dictionary returns, if `True` then also print withdrawal limits to log.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: dict with raw parsed data from server and some calculated statistics about it.
        """
        if self.accountId is None or not self.accountId:
            uLogger.error("❌ Variable `accountId` must be defined to use this method!")
            raise Exception("Account ID required")

        rawLimits = self.RequestLimits()  # raw response with current available funds for withdrawal

        view = {
            "rawLimits": rawLimits,
            "limits": {  # parsed data for every currency:
                "money": {  # this is an array of portfolio currency positions
                    item["currency"]: NanoToFloat(item["units"], item["nano"]) for item in rawLimits["money"]
                },
                "blocked": {  # this is an array of blocked currency
                    item["currency"]: NanoToFloat(item["units"], item["nano"]) for item in rawLimits["blocked"]
                },
                "blockedGuarantee": {  # this is locked money under collateral for futures
                    item["currency"]: NanoToFloat(item["units"], item["nano"]) for item in rawLimits["blockedGuarantee"]
                },
            },
        }

        # --- Prepare text table with limits in human-readable format:
        if show or onlyFiles:
            info = [
                "# Withdrawal limits\n\n",
                "* **Actual on date:** [{} UTC]\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
                "* **Account ID:** [{}]\n".format(self.accountId),
            ]

            if view["limits"]["money"]:
                info.extend([
                    "\n| Currencies | Total         | Available for withdrawal | Blocked for trade | Futures guarantee |\n",
                    "|------------|---------------|--------------------------|-------------------|-------------------|\n",
                ])

            else:
                info.append("\nNo withdrawal limits\n")

            for curr in view["limits"]["money"].keys():
                blocked = view["limits"]["blocked"][curr] if curr in view["limits"]["blocked"].keys() else 0
                blockedGuarantee = view["limits"]["blockedGuarantee"][curr] if curr in view["limits"]["blockedGuarantee"].keys() else 0
                availableMoney = view["limits"]["money"][curr] - (blocked + blockedGuarantee)

                infoStr = "| {:<10} | {:<13} | {:<24} | {:<17} | {:<17} |\n".format(
                    "[{}]".format(curr),
                    "{:.2f}".format(view["limits"]["money"][curr]),
                    "{:.2f}".format(availableMoney),
                    "{:.2f}".format(view["limits"]["blocked"][curr]) if curr in view["limits"]["blocked"].keys() else "—",
                    "{:.2f}".format(view["limits"]["blockedGuarantee"][curr]) if curr in view["limits"]["blockedGuarantee"].keys() else "—",
                )

                if curr == "rub":
                    info.insert(5, infoStr)  # hack: insert "rub" at the first position in table and after headers

                else:
                    info.append(infoStr)

            infoText = "".join(info)

            if show and not onlyFiles:
                uLogger.info(infoText)

            if self.withdrawalLimitsFile and (show or onlyFiles):
                with open(self.withdrawalLimitsFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 Client's withdrawal limits saved to file: [{os.path.abspath(self.withdrawalLimitsFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.withdrawalLimitsFile.replace(".md", ".html") if self.withdrawalLimitsFile.endswith(".md") else self.withdrawalLimitsFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Withdrawal limits", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 The report was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        return view

    def _DiscoverAccounts(self, environment: Environment) -> dict[str, object]:
        """Read all statuses once on the selected origin without changing the legacy client's retry policy."""

        origin = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL

        if self.server != origin:
            raise _InvalidAccountContext("account discovery origin mismatch")

        reader = _copy(self)
        del reader.accountId
        reader.retry = 0
        reader.moreDebug = False

        return reader.SendAPIRequest(
            origin + "/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts",
            reqType="POST", _internalBody={"status": "ACCOUNT_STATUS_ALL"}, strict=True,
        )

    def RequestAccounts(self) -> dict:
        """
        Method for requesting all brokerage accounts (`accountId`s) of current user detected by `token`.

        See also:
        - REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/UsersService/UsersService_GetAccounts
        - What does account fields mean: https://tinkoff.github.io/investAPI/users/#account
        - `OverviewUserInfo()` method

        :return: dict with raw data from server that contains accounts info. Example of dict:
                 `{"accounts": [{"id": "20000xxxxx", "type": "ACCOUNT_TYPE_TINKOFF", "name": "TKSBrokerAPI account",
                   "status": "ACCOUNT_STATUS_OPEN", "openedDate": "2018-05-23T00:00:00Z",
                   "closedDate": "1970-01-01T00:00:00Z", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"}, ...]}`.
                 If `closedDate="1970-01-01T00:00:00Z"` it means that account is active now.
        """
        if self.moreDebug:
            uLogger.debug("Requesting brokerage accounts of current user detected by its token. Please wait...")

        self.body = json.dumps({})
        portfolioURL = self.server + r"/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts"
        rawAccounts = self.SendAPIRequest(portfolioURL, reqType="POST")

        if self.moreDebug:
            uLogger.debug("Records about accounts successfully received")

        return rawAccounts

    def RequestUserInfo(self) -> dict:
        """
        Method for requesting common user information.

        See also:
        - REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/UsersService/UsersService_GetInfo
        - What does user info fields mean: https://tinkoff.github.io/investAPI/users/#getinforequest
        - What does `qualified_for_work_with` field mean: https://tinkoff.github.io/investAPI/faq_users/#qualified_for_work_with
        - `OverviewUserInfo()` method

        :return: dict with raw data from server that contains user's information. Example of dict:
                 `{"premStatus": true, "qualStatus": false, "qualifiedForWorkWith": ["bond", "foreign_shares", "leverage",
                   "russian_shares", "structured_income_bonds"], "tariff": "premium"}`.
        """
        if self.moreDebug:
            uLogger.debug("Requesting common user information. Please wait...")

        self.body = json.dumps({})
        portfolioURL = self.server + r"/tinkoff.public.invest.api.contract.v1.UsersService/GetInfo"
        rawUserInfo = self.SendAPIRequest(portfolioURL, reqType="POST")

        if self.moreDebug:
            uLogger.debug("Records about current user successfully received")

        return rawUserInfo

    def RequestMarginStatus(self, accountId: str = None) -> dict:
        """
        Method for requesting margin calculation for defined account ID.

        See also:
        - REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/UsersService/UsersService_GetMarginAttributes
        - What does margin fields mean: https://tinkoff.github.io/investAPI/users/#getmarginattributesresponse
        - `OverviewUserInfo()` method

        :param accountId: string with numeric account ID. If `None`, then used class field `accountId`.
        :return: dict with raw data from server that contains margin calculation. If margin is disabled then returns empty dict.
                 Example of responses:
                 status code 400: `{"code": 3, "message": "account margin status is disabled", "description": "30051" }`, returns: `{}`.
                 status code 200: `{"liquidPortfolio": {"currency": "rub", "units": "7175", "nano": 560000000},
                                    "startingMargin": {"currency": "rub", "units": "6311", "nano": 840000000},
                                    "minimalMargin": {"currency": "rub", "units": "3155", "nano": 920000000},
                                    "fundsSufficiencyLevel": {"units": "1", "nano": 280000000},
                                    "amountOfMissingFunds": {"currency": "rub", "units": "-863", "nano": -720000000}}`.
        """
        if accountId is None or not accountId:
            if self.accountId is None or not self.accountId:
                uLogger.error("❌ Variable `accountId` must be defined to use this method!")
                raise Exception("Account ID required")

            else:
                accountId = self.accountId  # use `self.accountId` (main ID) by default

        if self.moreDebug:
            uLogger.debug("Requesting margin calculation. Please wait...")

        self.body = json.dumps({"accountId": accountId})
        portfolioURL = self.server + r"/tinkoff.public.invest.api.contract.v1.UsersService/GetMarginAttributes"
        rawMargin = self.SendAPIRequest(portfolioURL, reqType="POST")

        if rawMargin.get("code") == 3 and "30051" in (str(rawMargin.get("description")), str(rawMargin.get("message"))):
            uLogger.debug("🚫 Margin status is disabled")
            rawMargin = {}

        else:
            if self.moreDebug:
                uLogger.debug("Records with margin calculation successfully received")

        return rawMargin

    def RequestTariffLimits(self) -> dict:
        """
        Method for requesting limits of current tariff (connections, API methods etc.) of current user detected by `token`.

        See also:
        - REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/UsersService/UsersService_GetUserTariff
        - What does fields in tariff mean: https://tinkoff.github.io/investAPI/users/#getusertariffrequest
        - Unary limit: https://tinkoff.github.io/investAPI/users/#unarylimit
        - Stream limit: https://tinkoff.github.io/investAPI/users/#streamlimit
        - `OverviewUserInfo()` method

        :return: dict with raw data from server that contains limits of current tariff. Example of dict:
                 `{"unaryLimits": [{"limitPerMinute": 0, "methods": ["methods", "methods"]}, ...],
                   "streamLimits": [{"streams": ["streams", "streams"], "limit": 6}, ...]}`.
        """
        if self.moreDebug:
            uLogger.debug("Requesting limits of current tariff. Please wait...")

        self.body = json.dumps({})
        portfolioURL = self.server + r"/tinkoff.public.invest.api.contract.v1.UsersService/GetUserTariff"
        rawTariffLimits = self.SendAPIRequest(portfolioURL, reqType="POST")

        if self.moreDebug:
            uLogger.debug("Records with limits of current tariff successfully received")

        return rawTariffLimits

    @_PreserveSelection
    def RequestBondCoupons(self, iJSON: dict) -> dict:
        """
        Requesting bond payment calendar from official placement date to maturity date. If these dates are unknown
        then requesting dates `"from": "1970-01-01T00:00:00.000Z"` and `"to": "2099-12-31T23:59:59.000Z"`.
        All dates are in UTC timezone.

        REST API: https://tinkoff.github.io/investAPI/swagger-ui/#/InstrumentsService/InstrumentsService_GetBondCoupons
        Documentation:
        - request: https://tinkoff.github.io/investAPI/instruments/#getbondcouponsrequest
        - response: https://tinkoff.github.io/investAPI/instruments/#coupon

        See also: `ExtendBondsData()`.

        :param iJSON: selected raw bond, for example `self.ResolveInstrument(figi="TCS00A101YV8")`
                      If raw iJSON is not data of bond then server returns an error [400] with message:
                      `{"code": 3, "message": "instrument type is not bond", "description": "30048"}`.
        :return: dictionary with bond payment calendar. Response example
                 `{"events": [{"figi": "TCS00A101YV8", "couponDate": "2023-07-26T00:00:00Z", "couponNumber": "12",
                   "fixDate": "2023-07-25T00:00:00Z", "payOneBond": {"currency": "rub", "units": "7", "nano": 170000000},
                   "couponType": "COUPON_TYPE_CONSTANT", "couponStartDate": "2023-04-26T00:00:00Z",
                   "couponEndDate": "2023-07-26T00:00:00Z", "couponPeriod": 91}, {...}, ...]}`
        """
        if iJSON["figi"] is None or not iJSON["figi"]:
            uLogger.error("❌ Field `figi` in `iJSON` must be defined to use this method!")
            raise Exception("FIGI required")

        startDate = iJSON["placementDate"] if "placementDate" in iJSON.keys() else "1970-01-01T00:00:00.000Z"
        endDate = iJSON["maturityDate"] if DecodeBondMaturity(iJSON) is not None else "2099-12-31T23:59:59.000Z"

        if self.moreDebug:
            uLogger.debug("Requesting bond payment calendar, {}FIGI: [{}], from: [{}], to: [{}]. Please wait...".format(
                "ticker: [{}], ".format(iJSON["ticker"]) if "ticker" in iJSON.keys() else "", self._figi, startDate, endDate,
            ))

        selected = iJSON
        if getattr(self, "iList", None):
            selected = _ResolveInstrument(
                self.iList, figi=iJSON["figi"], uid=iJSON.get("uid", ""), ticker=iJSON.get("ticker", ""),
                class_code=iJSON.get("classCode", ""),
            )

        self.body = json.dumps({"instrumentId": _ListingKey(selected), "from": startDate, "to": endDate})
        calendarURL = self.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/GetBondCoupons"
        calendar = self.SendAPIRequest(calendarURL, reqType="POST")

        if calendar == {"code": 3, "message": "instrument type is not bond", "description": "30048"}:
            uLogger.warning("⚠️ Instrument type is not `bond`.")

        else:
            if self.moreDebug:
                uLogger.debug("Records about bond payment calendar successfully received")

        return calendar

    def _CollectBond(
        self, instrument: dict, *, settlement: CalendarDate | None = None,
        legacy_estimates: bool = False, assume_entitled: bool = False,
    ) -> dict:
        """Attach quotes and coupons to exactly the listing whose terms the caller displays."""

        CheckBondSource(instrument)
        self._UseFIGI(instrument["figi"])
        self._uid = instrument.get("uid", "")
        as_of = settlement or datetime.now(tzutc()).date()

        book = self._ReadOrderBook(_ListingKey(instrument))
        if (_SharedFIGI(getattr(self, "iList", None) or {}, instrument["figi"])
                and (not isinstance(book, dict) or not self._MatchesListing(book, instrument))):
            raise IncompleteQuery("The bond order book did not confirm the requested listing.")
        coupons = self.RequestBondCoupons(iJSON=instrument)
        row = EnrichBond(
            instrument, book, coupons, settlement=as_of, legacy_estimates=legacy_estimates,
            assume_entitled=assume_entitled,
        )

        if instrument.get("uid"):
            row["uid"] = instrument["uid"]

        # A valuation may lack a future cash-flow horizon even when the response is complete.
        if (row.get("schedule_reason") in ("invalid_coupon_schedule", "duplicate_coupon")
                or isinstance(coupons, dict) and _PartialReport(coupons)):
            self._incomplete_schedules += (instrument["figi"],)

        return row

    # noinspection PyTypeChecker
    @_PreserveSelection
    def ExtendBondsData(
        self, instruments: list[str] | str | _Projection, xlsx: bool = False, *, settlement: CalendarDate | None = None,
        legacy_estimates: bool = False, assume_entitled: bool = False,
    ) -> pd.DataFrame:
        """
        Read one order book and coupon calendar per unique bond. Return one row per listing.

        :param instruments: A ticker, TICKER:CLASS, FIGI, list of identifiers or a public bond projection for offline replay.
        :param xlsx: Write the same columns to the configured workbook. Decimal metrics use
            numeric cells at 15 significant digits. The returned table keeps full precision.
        :param settlement: Valuation date for the supplied marks and accruals. The default uses
            the UTC observation date. Changing this date does not retrieve historical prices.
        :param legacy_estimates: Add deprecated coupon-only ratios, never effective yields.
        :param assume_entitled: Assume entitlement only where the coupon record date is absent.
        :return: Prices per security in nominalCurrency, yields in percentage points, dates
            and per-metric status and reason. Missing cash flows cannot imply zero coupons.
            Client tests and client-specific margin terms require a scoped snapshot.
        """

        if isinstance(instruments, _Projection):
            from tksbrokerapi.bond_reports import BondTable, RenderBondReport

            if settlement is not None or legacy_estimates or assume_entitled:
                raise ValueError("a saved bond report cannot be repriced")
            table = BondTable(instruments)
            if xlsx and self.bondsXLSXFile:
                Path(self.bondsXLSXFile).write_bytes(RenderBondReport(instruments, "xlsx"))
            return table

        if not instruments:
            raise ValueError("Ticker or FIGI required")

        if settlement is not None and type(settlement) is not CalendarDate:
            raise TypeError("settlement must be a calendar date")

        if type(legacy_estimates) is not bool or type(assume_entitled) is not bool:
            raise TypeError("bond valuation switches require explicit booleans")

        if legacy_estimates:
            warn(
                "couponsYield and currentYield are deprecated coupon-only estimates. "
                "Use yield_to_maturity_pct for annual effective yield.",
                DeprecationWarning, stacklevel=2,
            )

        observed = datetime.now(tzutc())
        as_of = settlement or observed.date()
        rows = []

        self._incomplete_schedules = ()
        targets = [instruments] if isinstance(instruments, str) else instruments
        if getattr(self, "iList", None):
            targets, _ = self._ResolveTargets(targets, allow_uid=True)

        else:
            targets = self.GetUniqueFIGIs(targets)

        for target in targets:
            self._UseFIGI(target)
            instrument = self.SearchByFIGI(requestPrice=False)

            if not instrument or instrument.get("type") != "Bonds" or not instrument.get("figi"):
                self.instrumentIssues += (f"No confirmed bond FIGI for [{target}].",)
                continue

            if instrument.get("uid" if isinstance(target, _ExactUID) else "figi") != target:
                raise ValueError("bond lookup returned a different listing")

            row = self._CollectBond(
                instrument, settlement=as_of, legacy_estimates=legacy_estimates, assume_entitled=assume_entitled,
            )
            row["actualDateTime"] = observed.strftime(TKS_DATE_TIME_FORMAT)
            row["settlement_basis"] = "explicit" if settlement else "observation_date_utc"
            rows.append(row)

        # Keep Decimal and missing integer observations intact in heterogeneous batches.
        bonds = pd.DataFrame(rows, dtype=object, index=[row["ticker"] for row in rows])
        bonds.attrs["incomplete_schedules"] = self._incomplete_schedules

        # Saving bonds from Pandas DataFrame to XLSX sheet:
        if rows and xlsx and self.bondsXLSXFile:
            with pd.ExcelWriter(
                    path=self.bondsXLSXFile,
                    date_format=TKS_DATE_FORMAT,
                    datetime_format=TKS_DATE_TIME_FORMAT,
                    mode="w",
            ) as writer:
                # pandas 2 and 3 disagree on whether a Decimal is a string or a number in Excel.
                exported = pd.DataFrame(
                    {name: [_BondExcelValue(name, value) for value in series] for name, series in bonds.items()},
                    index=bonds.index, dtype=object,
                )

                exported.to_excel(
                    writer,
                    sheet_name="Extended bonds data",
                    index=True,
                    freeze_panes=(1, 1),
                )  # saving as XLSX-file with freeze first row and column as headers

            uLogger.info(f"📄 XLSX file with extended bond data saved for further use by data scientists or market analysts: [{os.path.abspath(self.bondsXLSXFile)}]")

        return bonds

    def CreateBondsCalendar(self, extBonds: pd.DataFrame, xlsx: bool = False) -> pd.DataFrame:
        """
        Build the bond payment calendar as a Pandas DataFrame. Excel export is optional.

        WARNING! This is too long operation if a lot of bonds requested from broker server.

        See also: `ShowBondsCalendar()`, `ExtendBondsData()`.

        :param extBonds: Pandas DataFrame object returns by `ExtendBondsData()` method and contains
                        extended information about bonds: main info, current prices, bond payment calendar,
                        coupon data and effective yields where supported.
                        If this parameter is `None` then used `figi` or `ticker` as bond name and then calculate `ExtendBondsData()`.
        :param xlsx: if True, export a nonempty calendar to Excel. A trailing `.md` in `calendarFile` becomes `.xlsx`.
                     Otherwise the workbook name appends `.xlsx`. The default is False.
        :return: Pandas DataFrame with only bond payments calendar data. Fields mean: https://tinkoff.github.io/investAPI/instruments/#coupon
        """
        if extBonds is None:
            extBonds = self.ExtendBondsData(instruments=[_ListingKey(self._SelectedInstrument())], xlsx=False)

        if self.moreDebug:
            uLogger.debug("Generating bond payments calendar data. Please wait...")

        colNames = ["Due (date only)", "Payment date", "FIGI", "Ticker", "Name", "No.", "Value", "Currency", "Coupon type", "Period", "End registry date", "Coupon start date", "Coupon end date", "Class", "UID"]
        colID = ["paid", "couponDate", "figi", "ticker", "name", "couponNumber", "payOneBond", "payCurrency", "couponType", "couponPeriod", "fixDate", "couponStartDate", "couponEndDate", "classCode", "uid"]
        # Historical column "paid" is a date flag only. No execution evidence is available here.
        calendar = None
        observed = datetime.now(tzutc())

        for bond in extBonds.iterrows():
            for item in bond[1].get("calendar", ()) or ():
                cData = {
                    "paid": observed >= datetime.strptime(item["couponDate"], TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc()),
                    "couponDate": item["couponDate"],
                    "figi": bond[1]["figi"],
                    "ticker": bond[1]["ticker"],
                    "name": bond[1]["name"],
                    "couponNumber": item["couponNumber"],
                    "payOneBond": item["payOneBond"],
                    "payCurrency": item["payCurrency"],
                    "couponType": item["couponType"],
                    "couponPeriod": item["couponPeriod"],
                    "fixDate": item["fixDate"],
                    "couponStartDate": item["couponStartDate"],
                    "couponEndDate": item["couponEndDate"],
                    "classCode": bond[1].get("classCode", ""),
                    "uid": bond[1].get("uid", ""),
                }

                if calendar is None:
                    calendar = pd.DataFrame(data=pd.DataFrame.from_records(data=[cData], columns=colID))

                else:
                    calendar = pd.concat([calendar, pd.DataFrame.from_records(data=[cData], columns=colID)], axis=0, ignore_index=True)

        if calendar is not None:
            calendar = calendar.sort_values(by=["couponDate"], axis=0, ascending=True)  # sort all payments for all bonds by payment date

            # Saving calendar from Pandas DataFrame to XLSX sheet:
            if xlsx:
                xlsxCalendarFile = self.calendarFile.replace(".md", ".xlsx") if self.calendarFile.endswith(".md") else self.calendarFile + ".xlsx"

                with pd.ExcelWriter(
                        path=xlsxCalendarFile,
                        date_format=TKS_DATE_FORMAT,
                        datetime_format=TKS_DATE_TIME_FORMAT,
                        mode="w",
                ) as writer:
                    humanReadable = calendar.copy(deep=True)
                    humanReadable["payOneBond"] = [
                        _BondExcelValue("payOneBond", amount) for amount in calendar["payOneBond"]
                    ]
                    humanReadable["couponDate"] = humanReadable["couponDate"].apply(lambda x: x.split("T")[0])
                    humanReadable["fixDate"] = humanReadable["fixDate"].apply(lambda x: x.split("T")[0])
                    humanReadable["couponStartDate"] = humanReadable["couponStartDate"].apply(lambda x: x.split("T")[0])
                    humanReadable["couponEndDate"] = humanReadable["couponEndDate"].apply(lambda x: x.split("T")[0])
                    humanReadable.columns = colNames  # human-readable column names

                    humanReadable.to_excel(
                        writer,
                        sheet_name="Bond payments calendar",
                        index=False,
                        freeze_panes=(1, 2),
                    )  # saving as XLSX-file with freeze first row and column as headers

                    del humanReadable  # release df in memory

                uLogger.info(f"📄 XLSX file with bond payment calendar saved for further use by data scientists or market analysts: [{os.path.abspath(xlsxCalendarFile)}]")

        return calendar

    def ShowBondsCalendar(self, extBonds: pd.DataFrame, show: bool = True, onlyFiles=False) -> str:
        """
        Show bond payments calendar as a table. One row in input `bonds` dataframe contains one bond.
        Also, creates Markdown file with calendar data, `calendar.md` by default.

        See also: `ShowInstrumentInfo()`, `RequestBondCoupons()`, `CreateBondsCalendar()` and `ExtendBondsData()`.

        :param extBonds: Pandas DataFrame object returns by `ExtendBondsData()` method and contains
                        extended information about bonds: main info, current prices, bond payment calendar,
                        coupon data and effective yields where supported.
                        If this parameter is `None` then used `figi` or `ticker` as bond name and then calculate `ExtendBondsData()`.
        :param show: if True (the default), display the calendar or a no-data message and save a nonempty Markdown report when configured.
        :param onlyFiles: if True, suppress console output and write a nonempty calendar as Markdown and Excel.
                          With both options False, return the text without writing calendar files.
        :return: multilines text in Markdown format with bonds payment calendar as a table.
        """
        if extBonds is None:
            extBonds = self.ExtendBondsData(instruments=[_ListingKey(self._SelectedInstrument())], xlsx=show or onlyFiles)

        infoText = "# 📅 Bond payments calendar\n\n"
        if isinstance(extBonds, pd.DataFrame) and extBonds.attrs.get("incomplete_schedules"):
            infoText += "**Incomplete coupon schedule** for " + ", ".join(extBonds.attrs["incomplete_schedules"]) + ".\n\n"

        calendar = self.CreateBondsCalendar(extBonds, xlsx=onlyFiles)  # generate Pandas DataFrame with full calendar data

        if not (calendar is None or calendar.empty):
            splitLine = "|       |                 |              |              |     |               |           |        |                   |       |     |\n"

            info = [
                "* **Actual on date:** [{} UTC]\n\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
                "Due marks a scheduled date that has arrived. Payment is unverified.\n\n",
                "| Due   | Payment date    | FIGI         | Ticker       | No. | Value         | Type      | Period | End registry date | Class | UID |\n",
                "|-------|-----------------|--------------|--------------|-----|---------------|-----------|--------|-------------------|-------|-----|\n",
            ]

            newMonth = False
            notOneBond = len(calendar[["uid", "figi"]].drop_duplicates()) > 1
            for i, bond in enumerate(calendar.iterrows()):
                if newMonth and notOneBond:
                    info.append(splitLine)

                info.append(
                    "| {:<5} | {:<15} | {:<12} | {:<12} | {:<3} | {:<13} | {:<9} | {:<6} | {:<17} | {} | {} |\n".format(
                        "  √" if bond[1]["paid"] else "  —",
                        bond[1]["couponDate"].split("T")[0],
                        bond[1]["figi"],
                        bond[1]["ticker"],
                        bond[1]["couponNumber"],
                        "{} {}".format(
                            format(bond[1]["payOneBond"], ".6f").rstrip("0").rstrip(".") if pd.notna(bond[1]["payOneBond"]) else "N/A",
                            bond[1]["payCurrency"],
                        ),
                        bond[1]["couponType"],
                        bond[1]["couponPeriod"],
                        bond[1]["fixDate"].split("T")[0], bond[1]["classCode"], bond[1]["uid"],
                    )
                )

                if i < len(calendar.values) - 1:
                    curDate = datetime.strptime(bond[1]["couponDate"], TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc()).astimezone(tzutc())
                    nextDate = datetime.strptime(calendar["couponDate"].values[i + 1], TKS_DATE_TIME_FORMAT).replace(tzinfo=tzutc()).astimezone(tzutc())
                    newMonth = False if curDate.month == nextDate.month else True

                else:
                    newMonth = False

            infoText += "".join(info)

            if show and not onlyFiles:
                uLogger.info("{}".format(infoText))

            if self.calendarFile is not None and (show or onlyFiles):
                with open(self.calendarFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 Bond payment calendar saved to file: [{os.path.abspath(self.calendarFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.calendarFile.replace(".md", ".html") if self.calendarFile.endswith(".md") else self.calendarFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="Bond payments calendar", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 The bond payment calendar was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        else:
            infoText += "No data. No calendar file was written. Any existing file is unchanged.\n"

            if show and not onlyFiles:
                uLogger.info(infoText)

        return infoText

    def OverviewAccounts(self, show: bool = False, onlyFiles=False) -> dict:
        """
        Method for parsing and show simple table with all available user accounts.

        See also: `RequestAccounts()` and `OverviewUserInfo()` methods.

        :param show: if `False` then only dictionary with accounts data returns, if `True` then also print it to log.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: dict with parsed accounts data received from `RequestAccounts()` method. Example of dict:
                 `view = {"rawAccounts": {rawAccounts from RequestAccounts() method...},
                          "stat": {"accountId string": {"type": "Tinkoff brokerage account", "name": "Test - 1",
                                                        "status": "Opened and active account", "opened": "2018-05-23 00:00:00",
                                                        "closed": "—", "access": "Full access" }, ...}}`
        """
        rawAccounts = self.RequestAccounts()  # Raw responses with accounts

        if isinstance(rawAccounts, dict) and rawAccounts.get("code") == 16 and self._cli_writes is None:
            raise _ReportError("GetAccounts", rawAccounts)

        environment = Environment.SANDBOX if self.server == TKS_SANDBOX_REST_URL else Environment.LIVE

        # Account labels can span lines. Validate the single-cell display form without changing raw data.
        report = rawAccounts

        if isinstance(rawAccounts, dict) and isinstance(rawAccounts.get("accounts"), list):
            report = dict(rawAccounts, accounts=[
                dict(row, name=" ".join(row["name"].splitlines()))
                if isinstance(row, dict) and isinstance(row.get("name"), str) else row
                for row in rawAccounts["accounts"]
            ])

        try:
            directory = DecodeAccounts(report, environment=environment, observed_at=_datetime.now(UTC))

        except ValueError:
            raise IncompleteQuery("Unverified GetAccounts response") from None

        # A dictionary keyed by account ID would silently discard conflicting observations.
        if len({entry.account.account_id for entry in directory.entries}) != len(directory.entries):
            raise IncompleteQuery("Duplicate GetAccounts identity")

        accounts = {item["id"]: _AccountDetails(item) for item in rawAccounts["accounts"]}

        # Raw and parsed data with some fields replaced in "stat" section:
        view = {
            "rawAccounts": rawAccounts,
            "stat": accounts,
        }

        # --- Prepare simple text table with only accounts data in human-readable format:
        if show or onlyFiles:
            id_width = 12

            if self.server == TKS_SANDBOX_REST_URL:
                for account_id in accounts:
                    id_width = max(id_width, len(str(account_id)))

            info = [
                "# User accounts\n\n",
                "* **Actual date:** [{} UTC]\n\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
                f"| {'Account ID':<{id_width}} | Type                      | Status                    | Name                           |\n",
                f"|{'-' * (id_width + 2)}|---------------------------|---------------------------|--------------------------------|\n",
            ]

            for account_id, fields in accounts.items():
                name = " ".join(str(fields["name"]).splitlines()).replace("|", r"\|")
                info.append(f"| {account_id:<{id_width}} | {fields['type']:<25} | {fields['status']:<25} | {name:<30} |\n")

            infoText = "".join(info)

            if show and not onlyFiles:
                uLog._ShowAccountReport(infoText)

            if self.userAccountsFile and (show or onlyFiles):
                with open(self.userAccountsFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 User accounts information saved to file: [{os.path.abspath(self.userAccountsFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.userAccountsFile.replace(".md", ".html") if self.userAccountsFile.endswith(".md") else self.userAccountsFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="User accounts", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 User accounts report was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        return view

    # noinspection PyTypeChecker
    def OverviewUserInfo(self, show: bool = False, onlyFiles=False) -> dict:
        """
        Method for parsing and show all available user's data (`accountId`s, common user information, margin status and tariff connections limit).

        In each margin record, `diff` is the broker's `amountOfMissingFunds`. The historical `missing` key
        holds the selected account's total cash in that currency, including reserved funds. It remains
        `None` for other accounts or when the balance is unavailable.

        See also: `OverviewAccounts()`, `RequestAccounts()`, `RequestUserInfo()`, `RequestMarginStatus()` and `RequestTariffLimits()` methods.

        :param show: if `False` then only dictionary returns, if `True` then also print user's data to log.
        :param onlyFiles: if `True` then do not show Markdown table in the console, but only generates report files.
        :return: dict with raw parsed data from server and some calculated statistics about it.
        """

        return TinkoffBrokerServer._UserInfo(self, show, onlyFiles)

    def _UserInfo(self, show: bool, only_files: bool, *, selected: dict[str, str] | None = None) -> dict[str, object]:
        """Limit the one-shot report and its margin request to the verified account."""

        overview = self.Overview(show=False)
        rawUserInfo = self.RequestUserInfo()

        if selected is None:
            overviewAccount = self.OverviewAccounts(show=False)
            rawAccounts = overviewAccount["rawAccounts"]
            accounts = overviewAccount["stat"]

        else:
            rawAccounts = {"accounts": [selected]}
            accounts = {self.accountId: _AccountDetails(selected)}

        rawMargins = {account: self.RequestMarginStatus(accountId=account) for account in accounts}
        rawTariffLimits = self.RequestTariffLimits()  # Raw response with limits of current tariff

        for method, response in (("GetInfo", rawUserInfo), ("GetUserTariff", rawTariffLimits)):
            if "code" in response:
                raise _ReportError(method, response)

        userInfo = {
            "premium": {True: "Yes", False: "No"}.get(rawUserInfo.get("premStatus"), "n/a"),
            "qualified": {True: "Yes", False: "No"}.get(rawUserInfo.get("qualStatus"), "n/a"),
            "allowed": [TKS_QUALIFIED_TYPES.get(item, item) for item in rawUserInfo.get("qualifiedForWorkWith", [])],
            "tariff": rawUserInfo.get("tariff") or "n/a",
        }

        margins = {}
        for accountId, margin in rawMargins.items():
            if "code" in margin:
                raise _ReportError("GetMarginAttributes", margin)

            if margin:
                currency = margin.get("liquidPortfolio", {}).get("currency")
                # The portfolio snapshot belongs only to the selected account.
                funds = overview["stat"]["funds"].get(currency, {}) if accountId == self.accountId else {}
                margins[accountId] = {
                    "currency": currency,
                    "liquid": _OptionalQuotation(margin, "liquidPortfolio"),
                    "start": _OptionalQuotation(margin, "startingMargin"),
                    "min": _OptionalQuotation(margin, "minimalMargin"),
                    "diff": _OptionalQuotation(margin, "amountOfMissingFunds"),
                    "level": _OptionalQuotation(margin, "fundsSufficiencyLevel"),
                    "missing": funds.get("total"),
                }

            else:
                margins[accountId] = {}  # Margin trading is disabled for this account.

        unary = {}
        for item in rawTariffLimits.get("unaryLimits", []):
            unary.setdefault(item["limitPerMinute"], []).extend(item.get("methods", []))

        stream = {}
        for item in rawTariffLimits.get("streamLimits", []):
            stream.setdefault(item["limit"], []).extend(item.get("streams", []))

        # This is dict with parsed limits of current tariff (connections, API methods etc.):
        limits = {
            "unary": unary,
            "stream": stream,
        }

        # Raw and parsed data as an output result:
        view = {
            "rawUserInfo": rawUserInfo,
            "rawAccounts": rawAccounts,
            "rawMargins": rawMargins,
            "rawTariffLimits": rawTariffLimits,
            "stat": {
                "overview": overview,
                "userInfo": userInfo,
                "accounts": accounts,
                "margins": margins,
                "limits": limits,
            },
        }

        # --- Prepare text table with user information in human-readable format:
        if show or only_files:
            info = [
                "# Full user information\n\n",
                "* **Actual date:** [{} UTC]\n\n".format(datetime.now(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT)),
                "## Common information\n\n",
                "* **Qualified user:** {}\n".format(view["stat"]["userInfo"]["qualified"]),
                "* **Tariff name:** {}\n".format(view["stat"]["userInfo"]["tariff"]),
                "* **Premium user:** {}\n".format(view["stat"]["userInfo"]["premium"]),
                "* **Allowed to work with instruments:**\n{}\n".format("".join(["  - {}\n".format(item) for item in view["stat"]["userInfo"]["allowed"]])),
                "\n## User accounts\n\n",
            ]

            for account in view["stat"]["accounts"].keys():
                info.extend([
                    "### ID: [{}]\n\n".format(account),
                    "| Parameters           | Values                                                       |\n",
                    "|----------------------|--------------------------------------------------------------|\n",
                    "| Account type:        | {:<60} |\n".format(view["stat"]["accounts"][account]["type"]),
                    "| Account name:        | {:<60} |\n".format(view["stat"]["accounts"][account]["name"]),
                    "| Account status:      | {:<60} |\n".format(view["stat"]["accounts"][account]["status"]),
                    "| Access level:        | {:<60} |\n".format(view["stat"]["accounts"][account]["access"]),
                    "| Date opened:         | {:<60} |\n".format(view["stat"]["accounts"][account]["opened"]),
                    "| Date closed:         | {:<60} |\n".format(view["stat"]["accounts"][account]["closed"]),
                ])

                if margins[account]:
                    margin = margins[account]
                    info.append("| Margin status:       | Enabled                                                      |\n")
                    for label, key in (
                        ("Liquid portfolio", "liquid"), ("Margin starting", "start"),
                        ("Margin minimum", "min"), ("Margin difference", "diff"),
                        ("Sufficiency level", "level"), ("Total cash balance", "missing"),
                    ):
                        value = margin[key]
                        if value is None:
                            formatted = "n/a"
                        elif key == "level":
                            formatted = f"{value:.2f} ({value * 100:.2f}%)"
                        else:
                            amount = f"{value:.2f}" if key == "missing" else str(value)
                            formatted = f"{amount} {margin['currency'] or 'n/a'}"
                        info.append(f"| - {label + ':':<18} | {formatted:<60} |\n")
                    info.append("\n")

                else:
                    info.append("| Margin status:       | Disabled                                                     |\n\n")

            info.extend([
                "\n## Current user tariff limits\n",
                "\n### See also\n",
                "* Tinkoff limit policy: https://tinkoff.github.io/investAPI/limits/\n",
                "* Tinkoff Invest API: https://tinkoff.github.io/investAPI/\n",
                "  - More about REST API requests: https://tinkoff.github.io/investAPI/swagger-ui/\n",
                "  - More about gRPC requests for stream connections: https://tinkoff.github.io/investAPI/grpc/\n",
                "\n### Unary limits\n",
            ])

            if unary:
                for key, values in sorted(unary.items()):
                    info.append("\n* Max requests per minute: {}\n".format(key))

                    for value in values:
                        info.append("  - {}\n".format(value))

            else:
                info.append("\nNot available\n")

            info.append("\n### Stream limits\n")

            if stream:
                for key, values in sorted(stream.items()):
                    info.append("\n* Max stream connections: {}\n".format(key))

                    for value in values:
                        info.append("  - {}\n".format(value))

            else:
                info.append("\nNot available\n")

            infoText = "".join(info)

            if show and not only_files:
                uLogger.info(infoText)

            if self.userInfoFile and (show or only_files):
                with open(self.userInfoFile, "w", encoding="UTF-8") as fH:
                    fH.write(infoText)

                uLogger.info(f"📄 User data saved to file: [{os.path.abspath(self.userInfoFile)}]")

                if self.useHTMLReports:
                    htmlFilePath = self.userInfoFile.replace(".md", ".html") if self.userInfoFile.endswith(".md") else self.userInfoFile + ".html"
                    with open(htmlFilePath, "w", encoding="UTF-8") as fH:
                        fH.write(Template(text=MAIN_INFO_TEMPLATE).render(mainTitle="User info", commonCSS=COMMON_CSS, markdown=infoText))

                    uLogger.info(f"🌐 User data report was also saved as an HTML file: [{os.path.abspath(htmlFilePath)}]")

        return view


def _KeepAccountBearer(request: requests.PreparedRequest) -> requests.PreparedRequest:
    """Prevent ambient .netrc credentials from replacing the bearer, even at catalogue startup."""

    return request


def _AccountDetails(item: dict[str, str]) -> dict[str, str]:
    """Translate a listed account or the verified CLI row into report fields."""

    kind = item.get("type") or "—"
    opened = item.get("openedDate")
    closed = item.get("closedDate")

    # Check before isoparse drops sub-microsecond precision.
    if closed and re.fullmatch(r"1970-01-01T00:00:00(?:\.0{1,9})?(?:Z|\+00:00)", closed):
        closed = None

    return {
        "type": TKS_ACCOUNT_TYPES.get(kind, kind),
        "name": item["name"] if item.get("name") is not None else "—",
        "status": TKS_ACCOUNT_STATUSES.get(item["status"], item["status"]),
        "opened": isoparse(opened).astimezone(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT) if opened else "—",
        "closed": isoparse(closed).astimezone(tzutc()).strftime(TKS_PRINT_DATE_TIME_FORMAT) if closed else "—",
        "access": TKS_ACCESS_LEVELS.get(item["accessLevel"], item["accessLevel"]),
    }


class _InvalidAccountContext(ValueError):
    """The configured origin cannot be used with the selected environment."""


class _InvalidHistoryFile(ValueError):
    """The local input cannot provide a usable candle series."""


class InvalidDateRange(ValueError):
    """The requested UTC interval cannot form a valid broker query."""


class IncompleteQuery(RuntimeError):
    """An incomplete result cannot be represented as a successful empty collection."""


def _QueryDates(start: str | None, end: str | None) -> tuple[str, str]:
    """Normalize documented aliases while rejecting ignored or reversed boundaries."""

    explicit = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"

    if end is not None and not all(isinstance(value, str) and re.fullmatch(explicit, value) for value in (start, end)):
        raise InvalidDateRange("an explicit end requires two YYYY-MM-DD dates")

    if start is not None and not (
        isinstance(start, str)
        and (re.fullmatch(explicit, start) or re.fullmatch(r"-[1-9][0-9]*", start)
             or start.lower() in ("today", "yesterday", "week", "month", "year"))
    ):
        raise InvalidDateRange("invalid UTC start date")

    first, last = GetDatesAsString(start, end, userFormat=TKS_DATE_FORMAT, outputFormat=TKS_DATE_TIME_FORMAT)

    if len(first) != 20 or len(last) != 20 or first >= last:
        raise InvalidDateRange("dates must exist and the start must not follow the end")

    return first, last


def _HistoryDates(start: str | None, end: str | None, interval: str) -> tuple[str, str]:
    """Reject unsupported intervals and out-of-bounds dates before starting any worker."""

    if not isinstance(interval, str) or interval not in TKS_CANDLE_INTERVALS or interval == "Undefined":
        raise InvalidDateRange("unsupported candle interval")

    first, last = _QueryDates(start, end)

    if first < "1970-01-01" or (interval != "day" and last.startswith("9999-12-31")):
        raise InvalidDateRange("history boundaries are outside the supported UTC range")

    return first, last


def _QueryRows(payload: dict | None, key: str) -> list[dict]:
    """Only an explicit list of records, including an empty one, is a complete result."""

    if not isinstance(payload, dict) or "code" in payload or not isinstance(payload.get(key), list):
        raise IncompleteQuery(f"expected a successful broker response with a {key} list")

    if not all(isinstance(row, dict) for row in payload[key]):
        raise IncompleteQuery(f"invalid record in {key}")

    if key == "candles":
        for row in payload[key]:
            if not row.get("time") or "volume" not in row:
                raise IncompleteQuery("candle timestamp or volume is missing")

            for column in ("open", "high", "low", "close"):
                if not isinstance(row.get(column), dict) or not {"units", "nano"}.issubset(row[column]):
                    raise IncompleteQuery("candle quotation is missing")

    return payload[key]


def _CheckAccountReportRecord(payload: object, account_id: str) -> None:
    """Reject explicit errors, conflicting scopes and incomplete records before rendering."""

    if not isinstance(payload, dict) or "code" in payload or "error" in payload:
        raise IncompleteQuery("The broker did not return a successful account report")

    if any(payload.get(field, account_id) != account_id for field in ("accountId", "brokerAccountId")):
        raise IncompleteQuery("The broker report belongs to another account")

    if _PartialReport(payload):
        raise IncompleteQuery("The broker returned an incomplete account report")


def _PartialReport(payload: dict) -> bool:
    """Reject partial snapshots before they can prove existence or uniqueness."""

    return (
        payload.get("isPartial", False) is not False or payload.get("partial", False) is not False
        or payload.get("isConsistent", True) is not True or payload.get("hasNext", False) is not False
        or payload.get("nextPageToken", "") not in ("", None) or payload.get("nextCursor", "") not in ("", None)
    )


def _HistoryAutoUpdaterWrapper(task: dict, *, credential: _TInvestToken | None = None) -> str:
    """Return one bounded outcome. Only the scheduler owns the command log."""

    try:
        ticker = task["ticker"]
        options = task["kwargs"].copy()
        token = credential.Value() if credential is not None else options.pop("token", None)
        environ = options.pop("environ", None)
        account_id = options.pop("accountId", None)
        use_cache = options.pop("useCache", True)
        sandbox = options.pop("sandbox", False)
        directory = Path(options.pop("outputDir", None) or "./history")
        # ':' denotes a data stream on Windows. Escape '%' too so distinct selectors stay distinct.
        filename = ticker.replace("%", "%25").replace(":", "%3A")
        path = directory / f"{filename}_{options['interval']}.csv"
        client = TinkoffBrokerServer(token, account_id, use_cache, sandbox=sandbox, environ=environ)
        client.ticker = ticker
        client.historyFile = str(path)
        previous = path.stat() if path.is_file() else None
        history = client.History(**options)

        if isinstance(history, pd.DataFrame) and history.empty:
            return "empty"

        current = path.stat()

        if not current.st_size or not path.is_file():
            return "failed"

        # File-only adapters must provide evidence beyond an old CSV from an earlier run.
        if history is None and previous is not None and (
            current.st_mtime_ns, current.st_size, current.st_ino
        ) == (previous.st_mtime_ns, previous.st_size, previous.st_ino):
            return "failed"

        return "updated"

    except Exception:
        # Provider and filesystem exceptions can contain private values, even in tracebacks.
        return "failed"


def _LogHistoryIteration(iteration: int, tickers: list[str], outcomes: list[str]) -> None:
    """Route ordered per-symbol results and a single summary through the parent command."""

    for index, (ticker, outcome) in enumerate(zip(tickers, outcomes, strict=True), start=1):
        label = ticker if re.fullmatch(r"[\w.@:+-]{1,64}", ticker) else f"item {index}"

        if outcome == "failed":
            uLogger.error("Error in history updater thread for [%s]. Check the symbol, data source and output.", label)

        elif outcome == "empty":
            uLogger.warning("History for [%s] is empty. CSV unchanged.", label)

        else:
            uLogger.info("History for [%s] written to CSV.", label)

    counts = Counter(outcomes)
    total = len(outcomes)

    if counts["failed"] == total:
        log, status = uLogger.error, "failed"

    elif counts["updated"] == total:
        log, status = uLogger.info, "completed"

    else:
        log = uLogger.warning
        status = "empty" if counts["empty"] == total else "partial"

    log(
        "History update iteration [%d] %s. updated=%d, empty=%d, failed=%d, total=%d",
        iteration, status, counts["updated"], counts["empty"], counts["failed"], total,
    )


def HistoryAutoUpdater(
        tickersList: Union[list, str],
        dateStart: str = "-3",
        outputDir: str = None,
        crontabExpr: str = "*/5 10-23 * * 1-5",
        waitAfterIteration: int = 60,
        waitNext: int = 1,
        **kwargs
) -> None:
    """
    Periodically updates history for a list of tickers using cron expression and multithreading.
    The `--history-auto-updater` command runs this loop until interrupted.

    Each ticker writes `TICKER_INTERVAL.csv` in the output directory. For example, `T:TQBR` at
    the hourly interval writes `T%3ATQBR_hour.csv`. The updater runs `History()` with `show=False`.

    Example:
        HistoryAutoUpdater(
            tickersList=["GAZP:TQBR", "SBER:TQBR"],
            crontabExpr="*/2 10-18,19-23 * * 0-6",
            waitAfterIteration=300,
            interval="hour",
            onlyMissing=True,
            csvSep=","
        )

    Each cycle logs updated, empty and failed counts. An empty response leaves the CSV
    untouched. A worker failure does not stop future cycles.

    :param tickersList: List of ticker symbols to update.
    :param dateStart: This is `start` parameter from `TinkoffBrokerServer.History()` method. Default is `-3`.
                      See also `TradeRoutines.GetDatesAsString()` method.
    :param outputDir: Directory for CSV files. Defaults to the current working directory.
    :param crontabExpr: Cron-style schedule string (evaluated by pycron). Default is `*/5 10-23 * * 1-5`.
                        See example at https://crontab.guru/#*/5_10-23_*_*_1-5
    :param waitAfterIteration: Delay in seconds after each iteration completed, default is `60` seconds.
    :param waitNext: Technical pause (in seconds) between two crontab checks, default is `1` second.
    :param kwargs: `sandbox`, `token`, `environ`, `accountId` and `useCache` configure the worker clients.
                   The updater resolves the token once for the selected environment before starting the loop.
                   Pass candle options such as `interval`, `onlyMissing` and `csvSep` to configure `History()`.
    """

    effective_start = dateStart if dateStart is not None else "-3"
    effective_interval = kwargs.get("interval", "hour")
    _ValidateUpdaterRequest(
        tickers=tickersList,
        crontab=crontabExpr,
        date_start=effective_start,
        date_end=kwargs.get("end"),
        interval=effective_interval,
        csv_sep=kwargs.get("csvSep"),
        wait_after_iteration=waitAfterIteration,
        wait_next=waitNext,
    )

    if isinstance(tickersList, str):
        tickersList = [tickersList]

    # Validate before creating files or waiting for cron. Keep credentials out of per-ticker task dictionaries.
    environ = kwargs.pop("environ", None)
    credential = _TInvestToken(kwargs.get("sandbox", False), kwargs.pop("token", None), environ)
    credential.Value()
    worker = partial(_HistoryAutoUpdaterWrapper, credential=credential)

    if environ is not None:
        if not kwargs.get("accountId"):
            kwargs["accountId"] = _ConfiguredAccountId(environ)

        kwargs["environ"] = {}
        del environ

    kwargs["start"] = effective_start
    kwargs["interval"] = effective_interval

    try:
        kwargs["show"] = False  # Silent mode for the `History()` method

        # Create a dir for history files or using the current directory:
        outputDir = Path(outputDir) if outputDir else Path.cwd()
        outputDir.mkdir(parents=True, exist_ok=True)
        kwargs["outputDir"] = str(outputDir)  # A dir for history files

        uLogger.info(f"📊 Auto-update history loop started... Tickers: [{len(tickersList)}], cron: [{crontabExpr}], dir: [{str(outputDir.resolve())}]")

        iteration = 0
        while True:
            if pycron.is_now(crontabExpr):
                iteration += 1

                uLogger.debug(f"🕓 Cron matched. Iteration [{iteration}]: starting history update for all tickers...")

                tasks = [{"ticker": ticker, "kwargs": kwargs} for ticker in tickersList]

                with ThreadPoolExecutor(max_workers=min(CPU_USAGES, len(tasks))) as executor:
                    outcomes = list(executor.map(worker, tasks))

                _LogHistoryIteration(iteration, tickersList, outcomes)
                sleep(waitAfterIteration)  # Wait for the next working cycle

                uLogger.info(f"⏳ Wait for the next iteration...")

            else:
                sleep(waitNext)  # Wait for the next crontab check

    except KeyboardInterrupt:
        uLogger.warning("⚠️ HistoryAutoUpdater stopped by user")

    except Exception:
        uLogger.error("History auto-update failed. Check the output directory and schedule.")

        raise


class Args:
    """
    If the `Main ()` function is imported as module, then this class used to convert arguments from **kwargs as object.
    """
    def __init__(self, **kwargs):
        """Expose keyword arguments passed to Main as attributes."""

        self.__dict__.update(kwargs)

    def __getattr__(self, item):
        """Return None for a command-line option omitted by the caller."""

        return None


class _AccountSelector(Action):
    """Reject repeated IDs without echoing either value in the error."""

    def __call__(self, parser, namespace, values, option_string=None):
        """Require one unambiguous account selector before constructing the client."""

        if getattr(namespace, self.dest, None) is not None:
            parser.Usage("Specify --account-id only once.")

        setattr(namespace, self.dest, values)


class _SingleArgument(Action):
    """Reject repeated actions and schedule options, including equivalent aliases."""

    def __call__(self, parser, namespace, values, option_string=None):
        """Keep explicit zeroes and empty argument lists distinct from omitted options."""

        if self.dest in parser.supplied_options:
            parser.Usage(f"Repeated option {self.option_strings[0]}. Specify it only once.")

        parser.supplied_options.add(self.dest)
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def _ValidateCommandPrice(value, field: str, *, allow_zero: bool = False, check_wire: bool = True) -> None:
    """Validate decimal input and any wire representation that requires no instrument metadata."""

    minimum = "non-negative" if allow_zero else "positive"
    message = f"Invalid {field}. Supply a {minimum} finite decimal price."

    try:
        price = Decimal(value)

    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(message) from None

    if not price.is_finite() or price < 0 or (not allow_zero and price == 0):
        raise ValueError(message)

    if check_wire and price != 0:
        try:
            EncodeQuotation(Quotation(price, "native"))

        except (InvalidOperation, ValueError):
            raise ValueError(f"Invalid {field}. Supply a price representable in signed 64-bit units and billionths.") from None


def _CommandLots(args: Args | Namespace) -> int | None:
    """Reject conflicting trading commands and validate opening lots before broker initialization."""

    commands = (
        ("--trade", args.trade, 1, 5, 1),
        ("--buy", args.buy, 0, 4, 0),
        ("--sell", args.sell, 0, 4, 0),
        ("--order", args.order, 4, 7, 2),
        ("--buy-limit", args.buy_limit, 2, 2, 0),
        ("--sell-limit", args.sell_limit, 2, 2, 0),
        ("--buy-stop", args.buy_stop, 2, 5, 0),
        ("--sell-stop", args.sell_stop, 2, 5, 0),
    )
    selected = [command for command in commands if command[1] is not None]

    closing = int(bool(args.close_trade)) + sum(
        getattr(args, name, None) is not None for name in ("close_order", "close_orders", "close_trades", "close_all")
    )

    if not selected and not closing:
        return None

    # Keep historical precedence between reports, but never silently skip or execute a trading action.
    reports = any((
        args.version, args.list, args.list_xlsx, args.info, args.price, args.overview, args.overview_digest,
        args.overview_positions, args.overview_orders, args.overview_analytics, args.overview_calendar,
        args.limits, args.user_info, args.account,
    )) or any(
        getattr(args, name, None) is not None for name in (
            "history_auto_updater", "bonds_xlsx", "search", "search_literal", "calendar",
            "prices", "deals", "history", "load_history", "render_chart",
        )
    )

    if len(selected) + closing > 1 or reports:
        raise ValueError("Conflicting commands. Specify a single order or position action without other commands.")

    targets = getattr(args, "close_orders", None)

    if targets is not None and (
        not isinstance(targets, (list, tuple)) or not targets
        or any(not isinstance(key, str) or not key or key.strip() != key for key in targets)
        or len(set(targets)) != len(targets)
    ):
        raise ValueError("Specify distinct order IDs for cancellation.")

    if args.close_all is not None:
        allowed = {"orders", *(kind.lower() for kind in TKS_INSTRUMENTS if kind != "Currencies")}

        if not isinstance(args.close_all, (tuple, list)) or any(
            not isinstance(scope, str) or scope.lower() not in allowed for scope in args.close_all
        ):
            raise ValueError("Invalid --close-all scope. Specify orders, shares, bonds, etfs or futures.")

    if not selected:
        return None

    option, values, minimum, maximum, index = selected[0]

    if not isinstance(values, (tuple, list)) or not minimum <= len(values) <= maximum:
        count = str(minimum) if minimum == maximum else f"{minimum} to {maximum}"

        raise ValueError(f"{option} requires {count} arguments. See --help for the argument order.")

    if option in ("--trade", "--order") and values[0] not in ("Buy", "Sell"):
        raise ValueError(f"Invalid {option} direction. Specify Buy or Sell.")

    if option == "--order" and values[1] not in ("Limit", "Stop"):
        raise ValueError("Invalid --order type. Specify Limit or Stop.")

    if len(values) == index:
        return 1

    raw = values[index]

    if type(raw) is str and re.fullmatch(r"[+]?[0-9]{1,19}", raw):
        raw = int(raw)

    lots = _RequireLots(raw, warn=False)
    prices = values[index + 1:]

    if option in ("--trade", "--buy", "--sell"):
        for value, field in zip(prices, ("take-profit price", "stop-loss price")):
            _ValidateCommandPrice(value, field, allow_zero=True)

    else:
        stop_order = option in ("--buy-stop", "--sell-stop") or (option == "--order" and values[1] == "Stop")
        _ValidateCommandPrice(prices[0], "target price")

        if len(prices) > 1:
            # The generic limit command historically accepts an unused stop-limit price.
            _ValidateCommandPrice(prices[1], "limit price", allow_zero=True, check_wire=stop_order)

        if stop_order and len(prices) > 2:
            _StopType(prices[2])

    return lots


def _UpdaterDelay(value: str) -> int:
    """Parse integer delays without exposing the supplied value on stderr."""

    try:
        return int(value)

    except ValueError:
        raise ArgumentTypeError("Supply a non-negative integer number of seconds.") from None


def _ValidateCrontab(expression: str) -> None:
    """Check all pycron fields before waiting, including terms skipped by a nonmatching clock."""

    fields = expression.split(" ") if isinstance(expression, str) else []
    limits = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))

    if len(fields) != len(limits):
        raise ValueError("Invalid --crontab. Supply five space-separated fields, e.g. '*/5 10-23 * * 1-5'.")

    for index, (field, (low, high)) in enumerate(zip(fields, limits, strict=True)):
        if field == "*":
            continue

        weekday = index == 4

        for term in field.split(","):
            span, slash, step = term.partition("/")

            if slash and (not step.isdecimal() or int(step) == 0):
                raise ValueError("Invalid --crontab. Supply a positive integer step.")

            if span == "*" and slash:
                continue

            parts = span.split("-")

            if len(parts) > 2 or (slash and (len(parts) != 2 or not parts[0].isdecimal())):
                raise ValueError("Invalid --crontab. Use steps with a wildcard or a numeric range.")

            bounds = []

            for part in parts:
                if part.isdecimal():
                    value = int(part)

                elif weekday and part.lower() in pycron.DAY_ABBRS:
                    value = pycron.DAY_ABBRS.index(part.lower())

                elif weekday and part.lower() in pycron.DAY_NAMES:
                    value = pycron.DAY_NAMES.index(part.lower())

                else:
                    raise ValueError("Invalid --crontab. Supply a number, range, weekday name or wildcard.")

                if not low <= value <= high:
                    raise ValueError(f"Invalid --crontab. Field {index + 1} must be in {low}..{high}.")

                bounds.append(value)

            if not weekday and bounds[0] > bounds[-1]:
                raise ValueError("Invalid --crontab. Use ascending numeric ranges.")


def _ValidateUpdaterRequest(
        *, tickers: object, date_start: object, date_end: object, interval: object, crontab: object,
        csv_sep: object, wait_after_iteration: object, wait_next: object,
) -> None:
    """Validate every updater input before filesystem, scheduler or client side effects."""

    if crontab is not None:
        _ValidateCrontab(crontab)

    selected = (tickers,) if isinstance(tickers, str) else tickers

    if not isinstance(selected, (list, tuple)) or not selected or any(
        not isinstance(ticker, str) or not ticker.strip() for ticker in selected
    ):
        raise ValueError("Supply at least one ticker after --history-auto-updater.")

    try:
        _HistoryDates(date_start, date_end, interval)

    except InvalidDateRange:
        raise

    except (ValueError, OverflowError):
        raise InvalidDateRange("invalid updater history") from None

    if csv_sep is not None and (not isinstance(csv_sep, str) or len(csv_sep) != 1):
        raise ValueError("Invalid --csv-sep. Supply a single character.")

    for option, delay in (("--wait-next", wait_next), ("--wait-after-iteration", wait_after_iteration)):
        if delay is not None and (type(delay) not in (int, float) or not 0 <= delay < float("inf")):
            raise ValueError(f"Invalid {option}. Supply a non-negative number of seconds.")


def _UpdaterOptions(args: Args | Namespace) -> dict[str, object]:
    """Validate the updater before client setup and preserve omitted Python defaults."""

    selected = args.history_auto_updater

    if selected is None:
        return {}

    try:
        _ValidateUpdaterRequest(
            tickers=selected,
            crontab=args.crontab,
            date_start=args.date_start,
            date_end=None,
            interval="hour" if args.interval is None else args.interval,
            csv_sep=args.csv_sep,
            wait_after_iteration=args.wait_after_iteration,
            wait_next=args.wait_next,
        )

    except InvalidDateRange:
        raise ValueError("Invalid updater history. Check --interval and --date-start.") from None

    options = {
        "crontabExpr": args.crontab, "waitAfterIteration": args.wait_after_iteration, "waitNext": args.wait_next,
        "interval": args.interval, "onlyMissing": args.only_missing, "csvSep": args.csv_sep,
    }

    return {name: value for name, value in options.items() if value is not None}


_CLI_EXAMPLES_URL = "https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/README.md"


class _MainHelpFormatter(_ArgparseHelpFormatter):
    """Reflow help text while leaving the examples URL on its own line."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        """Keep the examples URL intact at every terminal width."""

        body = text.removesuffix(f"\n{_CLI_EXAMPLES_URL}")
        wrapped = super()._fill_text(body, width, indent)
        if body != text:
            wrapped += f"\n{indent}{_CLI_EXAMPLES_URL}"

        return wrapped


def ParseArgs() -> Namespace:
    """Parse command line keys and report malformed selected search patterns as usage errors."""

    if _sandbox_cli.IsManagement(sys.argv[1:]):
        return _sandbox_cli.ParseManagement(sys.argv[1:], _SingleArgument)

    parser = _SearchArgumentParser(
        exit_on_error=False,
        formatter_class=_MainHelpFormatter,
        epilog="Offline report from a saved 2.x snapshot: tksbrokerapi overview SNAPSHOT [--format FORMAT] [--output PATH]. "
        + _sandbox_cli.HELP + " Regular order controls: tksbrokerapi orders --help.",
    )

    parser.description = (
        "TKSBrokerAPI is a trading platform designed to automate and simplify trading scenarios. "
        "It integrates with the Tinkoff Invest API server using the REST protocol. "
        "The platform can be used in two flexible ways: Command-Line Interface (CLI) and Python Library. "
        "This feature-rich API is perfect for trading enthusiasts and professional developers creating advanced "
        f"automation solutions. See examples:\n{_CLI_EXAMPLES_URL}"
    )
    parser.usage = "\n/as module/ python TKSBrokerAPI.py [some options] [one command]\n/as CLI tool/ tksbrokerapi [some options] [one command]"

    # --- options:

    parser.add_argument("--no-cache", action="store_true", default=False, help="Option: not use local cache `dump.json`, but update raw instruments data when starting the platform. `False` by default.")
    parser.add_argument("--sandbox", action="store_true", help="Use the T-Invest sandbox. The default token source is TKS_SANDBOX_TOKEN.")
    parser.add_argument("--token", type=str, help="Override the token for this invocation. Defaults to TKS_SANDBOX_TOKEN with --sandbox or TKS_API_TOKEN in live mode.")
    parser.add_argument("--account-id", action=_AccountSelector, type=str, default=None, help="Use this account ID before TKS_ACCOUNT_ID. With neither set, account reports require one accessible open account. Use --accounts to list IDs.")

    parser.add_argument("--ticker", "-t", action=_SingleArgument, type=str, help="Ticker or TICKER:CLASS, e.g. SBER:TQBR, TMON@ or T:TQBR. USD and EUR are currency aliases.")
    parser.add_argument("--uid", action=_SingleArgument, help="Exact instrument UID, not a position UID.")
    parser.add_argument("--class-code", action=_SingleArgument, help="Trading class to narrow the selection, e.g. --ticker T --class-code TQBR.")
    parser.add_argument("--figi", "-f", action=_SingleArgument, type=str, help="Filter by FIGI. If several listings match, specify the instrument UID with --uid.")

    parser.add_argument("--depth", type=int, default=1, help="Option: Depth of Market (DOM) can be >=1, 1 by default.")
    parser.add_argument("--no-cancelled", "--no-canceled", action="store_true", default=False, help="Option: remove information about cancelled operations from the deals report by the `--deals` key. `False` by default.")

    parser.add_argument("--output", type=str, default=None, help="Option: replace default paths to output files or dirs for some commands. If `None` then used default files or dirs.")
    parser.add_argument("--html", "--HTML", action="store_true", default=False, help="Option: if key present then TKSBrokerAPI generate also HTML reports from Markdown. False by default.")

    parser.add_argument(
        "--interval", action=_SingleArgument, type=str, default="hour",
        help="Candle length for `--history` and `--history-auto-updater`. "
             "Choose `1min`, `5min`, `15min`, `hour` (default) or `day`.",
    )
    parser.add_argument(
        "--only-missing", action="store_true", default=False,
        help="Resume from the last saved CSV candle and refresh it if it falls within the requested range.",
    )
    parser.add_argument("--csv-sep", action=_SingleArgument, type=str, default=",", help="Field separator for history CSV output (default comma).")
    parser.add_argument("--crontab", action=_SingleArgument, type=str, default="*/5 10-23 * * 1-5", help="Option: crontab expression in pycron format. Default: every 5 min during 10:00–23:55 on weekdays.")
    parser.add_argument("--date-start", "-ds", action=_SingleArgument, type=str, default="-3", help="Option: start date to load with `--history-auto-updater`, e.g. `2025-01-02` or `-1` (yesterday). Default: `-3`.")
    parser.add_argument("--wait-after-iteration", "-wa",  action=_SingleArgument, type=_UpdaterDelay, default=60, help="Option: delay in seconds after each iteration completed, default: 60.")
    parser.add_argument("--wait-next", "-wn", action=_SingleArgument, type=_UpdaterDelay, default=1, help="Option: pause in seconds between cron checks, default: 1.")

    parser.add_argument("--debug-level", "--log-level", "--verbosity", "-v", type=int, default=20, help="Option: showing STDOUT messages of minimal debug level, e.g. 10 = DEBUG, 20 = INFO, 30 = WARNING, 40 = ERROR, 50 = CRITICAL. INFO (20) by default.")
    parser.add_argument("--log-file", metavar="PATH", help="Write a rotating diagnostic log in addition to the console. Disabled by default.")
    parser.add_argument("--more", "--more-debug", action="store_true", default=False, help="Include extra diagnostic details. Use --verbosity 10 for debug output.")
    parser.add_argument("--tag", type=str, default="", help="Option: identification TKSBrokerAPI tag in log messages to simplify debugging when platform instances runs in parallel mode. Default: `""` (empty string).")

    # --- commands:

    parser.add_argument("--version", "--ver", action="store_true", help="Action: shows current semantic version, looks like `major.minor.buildnumber`. If TKSBrokerAPI not installed via pip, then used local build number `.dev0`.")

    parser.add_argument("--list", "-l", action="store_true", help="Action: get and print all available instruments and some information from broker server. Also, you can define `--output` key to save list of instruments to file, default: `instruments.md`.")
    parser.add_argument("--list-xlsx", "-x", action="store_true", help="Action: get all available instruments from server for current account and save raw data into xlsx-file for further used by data scientists or stock analytics, default: `dump.xlsx`.")
    parser.add_argument("--bonds-xlsx", "-b", type=str, nargs="*", help="Action: get all available bonds if only key present or list of bonds with FIGIs or tickers and transform it to the wider Pandas DataFrame with more information about bonds: main info, current prices, bonds payment calendar, coupon data and effective yields where supported. And then export data to XLSX-file, default: `ext-bonds.xlsx` or you can change it with `--output` key. WARNING! This is too long operation if a lot of bonds requested from broker server.")
    parser.add_argument("--search", "-s", type=str, nargs=1, help="Search ticker, FIGI or name with a case-insensitive regular expression. Use --search-literal for literal text. Use --output to set the report path (default search-results.md).")
    parser.add_argument("--search-literal", metavar="TEXT", help="Search ticker, FIGI or name for a case-insensitive literal substring. Choose one search option per command. Use --output to set the report path (default search-results.md).")
    parser.add_argument("--info", "-i", action="store_true", help="Action: get information from broker server about instrument by it's ticker or FIGI. Supply --ticker, --figi or --uid.")
    parser.add_argument(
        "--calendar", "-c", type=str, nargs="*",
        help="Show scheduled payments for bond tickers or FIGIs. Without a list, request all bonds, which may take a long time. "
             "Save a nonempty calendar as Markdown in calendar.md or the file selected with --output. "
             "For Excel, use CreateBondsCalendar(..., xlsx=True) in Python.",
    )
    parser.add_argument("--price", action="store_true", help="Action: show actual price list for current instrument. Also, you can use `--depth` key. Supply --ticker, --figi or --uid.")
    parser.add_argument("--prices", "-p", type=str, nargs="+", help="Show prices by ticker, TICKER:CLASS, FIGI or UID. Example: --prices SBER:TQBR GAZP:TQBR T:TQBR T:SPBXM. Save with --output (default: prices.md).")

    parser.add_argument("--overview", "-o", action="store_true", help="Action: shows all open positions, orders and some statistics. Also, you can define `--output` key to save this information to file, default: `overview.md`.")
    parser.add_argument("--overview-digest", action="store_true", help="Action: shows a short digest of the portfolio status. Also, you can define `--output` key to save this information to file, default: `overview-digest.md`.")
    parser.add_argument("--overview-positions", action="store_true", help="Action: shows only open positions. Also, you can define `--output` key to save this information to file, default: `overview-positions.md`.")
    parser.add_argument("--overview-orders", action="store_true", help="Action: shows only sections of open limits and stop orders. Also, you can define `--output` key to save orders to file, default: `overview-orders.md`.")
    parser.add_argument("--overview-analytics", action="store_true", help="Action: shows only the analytics section and the distribution of the portfolio by various categories. Also, you can define `--output` key to save this information to file, default: `overview-analytics.md`.")
    parser.add_argument("--overview-calendar", action="store_true", help="Action: shows only the bonds calendar section (if these present in portfolio). Also, you can define `--output` key to save this information to file, default: `overview-calendar.md`.")

    parser.add_argument("--deals", "-d", type=str, nargs="*", help="Action: show all deals between two given dates. Start day may be an integer number: -1, -2, -3 days ago. Also, you can use keywords: `today`, `yesterday` (-1), `week` (-7), `month` (-30) and `year` (-365). Dates format must be: `%%Y-%%m-%%d`, e.g. 2020-02-03. With `--no-cancelled` key information about cancelled operations will be removed from the deals report. Also, you can define `--output` key to save all deals to file, default: `deals.md`.")
    parser.add_argument("--history",  "--get-history",  "-gh", type=str, nargs="*", help="Action: get last history candles of the current instrument defined by `--ticker` or `--figi` (FIGI id) keys. History returned between two given dates: `start` and `end`. Minimum requested date in the past is `1970-01-01`. This action may be used together with the `--render-chart` key. Also, you can define `--output` key to save history candlesticks to file.")
    parser.add_argument("--load-history", "-lh", type=str, help="Action: try to load history candles from given csv-file as a Pandas Dataframe and print it in to the console. This action may be used together with the `--render-chart` key.")
    parser.add_argument("--render-chart", type=str, help="Action: render candlesticks chart. This key may only used with `--history` or `--load-history` together. Action has 1 parameter with two possible string values: `interact` (`i`) or `non-interact` (`ni`).")
    parser.add_argument(
        "--history-auto-updater", "-hu", action=_SingleArgument, type=str, nargs="*", metavar="TICKER",
        help="Download history for one or more tickers on a cron schedule. "
             "Example: `--history-auto-updater GAZP:TQBR SBER:TQBR YDEX --date-start -1`. "
             "Use `--output` to choose a directory for TICKER_INTERVAL.csv files (default current directory). "
             "Supports `--interval`, `--only-missing` and `--csv-sep`. "
             "Set the schedule with `--crontab`, `--wait-after-iteration` and `--wait-next`.",
    )

    parser.add_argument("--trade", action=_SingleArgument, nargs="*", help="Action: universal action to open market position for defined ticker or FIGI. You must specify 1-5 parameters: [direction `Buy` or `Sell`] [lots, >= 1] [take profit, >= 0] [stop loss, >= 0] [expiration date for TP/SL orders, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`]. See examples in readme.")
    parser.add_argument("--buy", action=_SingleArgument, nargs="*", help="Action: immediately open BUY market position at the current price for defined ticker or FIGI. You must specify 0-4 parameters: [lots, >= 1] [take profit, >= 0] [stop loss, >= 0] [expiration date for TP/SL orders, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`].")
    parser.add_argument("--sell", action=_SingleArgument, nargs="*", help="Action: immediately open SELL market position at the current price for defined ticker or FIGI. You must specify 0-4 parameters: [lots, >= 1] [take profit, >= 0] [stop loss, >= 0] [expiration date for TP/SL orders, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`].")

    parser.add_argument("--order", action=_SingleArgument, nargs="*", help="Action: universal action to open limit or stop-order in any directions. You must specify 4-7 parameters: [direction `Buy` or `Sell`] [order type `Limit` or `Stop`] [lots] [target price] [maybe for stop-order: [limit price, >= 0] [stop type, Limit|SL|TP] [expiration date, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`]]. See examples in readme.")
    parser.add_argument("--buy-limit", action=_SingleArgument, nargs=2, help="Action: open pending BUY limit-order (below current price). You must specify only 2 parameters: [lots] [target price] to open BUY limit-order. A marketable limit order may fill immediately at its limit price or better.")
    parser.add_argument("--sell-limit", action=_SingleArgument, nargs=2, help="Action: open pending SELL limit-order (above current price). You must specify only 2 parameters: [lots] [target price] to open SELL limit-order. A marketable limit order may fill immediately at its limit price or better.")
    parser.add_argument("--buy-stop", action=_SingleArgument, nargs="*", help="Action: open BUY stop-order. You must specify at least 2 parameters: [lots] [target price] to open BUY stop-order. In additional you can specify 3 parameters for stop-order: [limit price, >= 0] [stop type, Limit|SL|TP] [expiration date, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`]. When current price will go up or down to target price value then broker opens a limit order. Stop loss order always executed by market price.")
    parser.add_argument("--sell-stop", action=_SingleArgument, nargs="*", help="Action: open SELL stop-order. You must specify at least 2 parameters: [lots] [target price] to open SELL stop-order. In additional you can specify 3 parameters for stop-order: [limit price, >= 0] [stop type, Limit|SL|TP] [expiration date, Undefined|`%%Y-%%m-%%d %%H:%%M:%%S`]. When current price will go up or down to target price value then broker opens a limit order. Stop loss order always executed by market price.")

    parser.add_argument("--close-order", "--cancel-order", action=_SingleArgument, type=str, nargs=1, help="Action: close only one order by it's `orderId` or `stopOrderId`. You can find out the meaning of these IDs using the key `--overview`.")
    parser.add_argument("--close-orders", "--cancel-orders", action=_SingleArgument, type=str, nargs="+", help="Action: close one or list of orders by it's `orderId` or `stopOrderId`. You can find out the meaning of these IDs using the key `--overview`.")
    parser.add_argument("--close-trade", "--cancel-trade", action=_SingleArgument, nargs=0, default=False, help="Action: close only one position for instrument defined by matching `--ticker`, `--figi` or `--uid` keys, including for currencies tickers.")
    parser.add_argument("--close-trades", "--cancel-trades", action=_SingleArgument, type=str, nargs="+", help="Action: close positions for list of tickers or FIGIs, including for currencies tickers or FIGIs.")
    parser.add_argument("--close-all", "--cancel-all", action=_SingleArgument, type=str, nargs="*", help="Action: close all available (not blocked) opened trades and orders, excluding for currencies. Also you can select one or more keywords case insensitive to specify trades type: `orders`, `shares`, `bonds`, `etfs` and `futures`, but not `currencies`. Currency positions you must closes manually using `--buy`, `--sell`, `--close-trade` or `--close-trades` operations. If the `--close-all` key present with the `--ticker` or `--figi` keys, then positions and all open limit and stop orders for the specified instrument are closed.")

    parser.add_argument("--limits", "--withdrawal-limits", "-w", action="store_true", help="Action: show table of funds available for withdrawal for current `accountId`. You can change `accountId` with the key `--account-id`. Also, you can define `--output` key to save this information to file, default: `limits.md`.")
    parser.add_argument("--user-info", "-u", action="store_true", help="Show user information, the selected account's margin status and tariff limits. Use --output to change the default user-info.md file.")
    parser.add_argument("--account", "--accounts", "-a", action="store_true", help="Action: show simple table with all available user accounts. Also, you can define `--output` key to save this information to file, default: `accounts.md`.")

    cmdArgs = parser.parse_args()

    try:
        _CommandLots(cmdArgs)
        _UpdaterOptions(cmdArgs)

    except ValueError as error:
        parser.Usage(str(error))

    return cmdArgs


def _CommandSearchPattern(args: Args | Namespace) -> str | None:
    """Select one query and return the regular expression for the existing matcher."""

    literal = getattr(args, "search_literal", None)
    expression = args.search

    if literal is not None and expression is not None:
        raise _InvalidSearchOptions("Choose either --search or --search-literal.")

    if args.version or args.history_auto_updater is not None or args.list or args.list_xlsx or args.bonds_xlsx is not None:
        return None

    if literal is not None:
        if not isinstance(literal, str):
            raise _InvalidSearchOptions("Literal instrument search requires text.")

        return re.escape(literal)

    if expression is None or (isinstance(expression, (tuple, list)) and not expression):
        return None

    if isinstance(expression, (tuple, list)):
        expression = expression[0]

    if not isinstance(expression, str):
        raise _InvalidSearchOptions("Instrument search requires a regular expression as text.")

    _CompileInstrumentSearch(expression)

    return expression


class _SearchArgumentParser(_cli_status.CommandParser):
    """Check selected search semantics after argparse handles help and syntax."""

    def parse_args(self, args: Sequence[str] | None = None, namespace: Namespace | None = None) -> Namespace:
        """Report a malformed search pattern without initializing the command."""

        self.supplied_options: set[str] = set()
        try:
            parsed = super().parse_args(args, namespace)

        except ArgumentError as error:
            option = error.argument_name or "command"

            self.Usage(f"Invalid argument for {option}.")

        try:
            _CommandSearchPattern(parsed)

        except (InvalidSearchPattern, _InvalidSearchOptions) as error:
            self.Usage(str(error))

        return parsed


def Main(**kwargs):
    """
    Run a keyword command and return its status, or parse the CLI and exit with that status.

    See examples:
    - in english: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README.md
    - in russian: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/docs/1.x/README_RU.md

    [![gift](https://badgen.net/badge/gift/donate/green)](https://yoomoney.ru/fundraise/4WOyAgNgb7M.230111)
    """

    if kwargs:
        return DebugWrapper(Args(**kwargs))

    if sys.argv[1:2] == ["orders"]:
        from tksbrokerapi.order_cli import RunOrders

        raise SystemExit(RunOrders(sys.argv[2:]))

    if sys.argv[1:2] == ["bonds"] and not _sandbox_cli.IsManagement(sys.argv[1:]):
        from tksbrokerapi.bond_reports import Main as BondReportCommand

        raise SystemExit(BondReportCommand(sys.argv[2:]))

    if sys.argv[1:2] == ["overview"] and not _sandbox_cli.IsManagement(sys.argv[1:]):
        from tksbrokerapi.overview import _RunCommand

        raise SystemExit(_RunCommand(sys.argv[2:]))

    raise SystemExit(DebugWrapper(ParseArgs()))


def _TextForStream(text: str, fallback: str, stream: _TextIO | None) -> str:
    """Use fallback text when the destination encoding cannot represent the preferred text."""

    encoding = getattr(stream, "encoding", None)

    if encoding:
        try:
            text.encode(encoding)

        except UnicodeEncodeError:
            return fallback

    return text


def DebugWrapper(args: Args | Namespace) -> int:
    """Run one legacy command from `Args` or `ParseArgs()` with isolated diagnostics.

    This executes the selected action, including orders. Return its status or
    9 if logging cannot start. Release command-owned handlers on every exit and
    propagate interruptions without logging a successful completion.
    """

    if _sandbox_cli.HasManagement(vars(args)):
        return _sandbox_cli.RunManagement(vars(args), TInvest)

    try:
        _ValidateReportInput(args, args.search if args.search is not None else args.search_literal)

    except ValueError as error:
        return _cli_status.Report(_ExitCode.PLATFORM_USAGE, str(error))

    if args.log_file is not None and not args.version:
        # Validate before opening a file. Forward the snapshot without mutating the caller's arguments.
        args = type(args)(**vars(args))

        try:
            args.token = _TInvestToken(
                vars(args).get("sandbox", False),
                args.token,
                getattr(args, "environ", None),
            ).Value()

        except _TInvestTokenError as error:
            return _cli_status.Report(_ExitCode.PLATFORM_CREDENTIALS_MISSING, str(error))

        except TypeError:
            return _cli_status.Report(_ExitCode.PLATFORM_CONTEXT_INVALID)

    try:
        log_token = uLog._StartCommand(args.log_file, args.debug_level, args.tag)

    except (OSError, ValueError, TypeError):
        return _cli_status.Report(_ExitCode.PLATFORM_IO_ERROR, "Cannot initialize the requested log.")

    notice = ""
    exit_code = _ExitCode.PLATFORM_ERROR

    try:
        start = datetime.now(tzutc())

        if args.more:
            uLogger.debug("=-" * 50)

        uLogger.debug(
            "🚀 TKSBrokerAPI Platform started at: [%s] UTC, it is [%s] local time",
            start.strftime(TKS_PRINT_DATE_TIME_FORMAT),
            start.astimezone(tzlocal()).strftime(TKS_PRINT_DATE_TIME_FORMAT),
        )

        try:
            writes = _cli_status.WriteEvidence()

            with _cli_status.COMMAND_WRITES.set(writes):
                exit_code = _ExitCode(_RunLegacyCommand(args))

            if writes.preflight_notice:
                notice = writes.preflight_notice

            if exit_code != _ExitCode.OK and writes.steps and writes.steps != [exit_code]:
                notice = ("\n" if "\n" in notice else " ").join(filter(None, (notice, writes.Describe())))

            if exit_code == _ExitCode.BROKER_ACCESS_DENIED:
                uLogger.debug("Authentication token or permission denied.")

            if exit_code != _ExitCode.OK:
                uLogger.debug("TKSBrokerAPI command failed with exit code %s.", exit_code)

            elif args.more and args.history_auto_updater is None:
                uLogger.debug("All operations were finished success (summary code is 0).")

        except AccountSelectionError as error:
            notice = error.selection.notice

            if isinstance(error.__cause__, _InvalidAccountContext) or error.selection.directory is not None:
                exit_code = _ExitCode.PLATFORM_CONTEXT_INVALID

            elif isinstance(error.__cause__, Exception):
                exit_code = _cli_status.Failure(error.__cause__)

            else:
                exit_code = _ExitCode.CONNECTOR_INVALID_RESPONSE

        except _TInvestTokenError as error:
            notice = str(error)
            exit_code = _ExitCode.PLATFORM_CREDENTIALS_MISSING

        finally:
            finish = datetime.now(tzutc())
            uLogger.debug("🕒 TKSBrokerAPI Platform work duration: [%s]", finish - start)
            uLogger.debug(
                "🛬 TKSBrokerAPI Platform finished: [%s UTC], it is [%s] local time",
                finish.strftime(TKS_PRINT_DATE_TIME_FORMAT),
                finish.astimezone(tzlocal()).strftime(TKS_PRINT_DATE_TIME_FORMAT),
            )

            if args.more:
                uLogger.debug("=-" * 50)

    finally:
        try:
            uLog._EndCommand(log_token)

        except OSError:
            if exit_code == _ExitCode.OK:
                exit_code = _ExitCode.PLATFORM_IO_ERROR

    return _cli_status.Report(exit_code, notice)


def _BindReadAccount(trader: TinkoffBrokerServer, args: Args | Namespace) -> dict[str, str]:
    """Verify one account for a selected report. Never grant a trading command this binding."""

    environment = Environment.SANDBOX if args.sandbox else Environment.LIVE
    environ = getattr(args, "environ", None)
    source = os.environ if environ is None else environ
    requested = args.account_id if args.account_id is not None else _ConfiguredAccountId(source)

    cause = None

    try:
        payload = trader._DiscoverAccounts(environment)
        directory = DecodeAccounts(payload, environment=environment, observed_at=_datetime.now(UTC))

    except (TransportError, OSError, _InvalidAccountContext) as error:
        # Keep the category until the command boundary. The original message is never rendered.
        cause = error
        directory = None

    except ValueError:
        directory = None

    selection = ResolveAccount(directory, provider="t-invest", environment=environment, account_id=requested)

    if selection.account is None:
        raise AccountSelectionError(selection) from cause

    trader.accountId = selection.account.account_id

    if selection.notice:
        print(selection.notice, file=sys.stderr)

    rows = cast(list[dict[str, str]], payload["accounts"])

    return next(row for row in rows if row["id"] == trader.accountId)


def _OverviewCommand(args: Args | Namespace) -> tuple[str, str] | None:
    """Preserve the historical priority and output path for the first selected overview."""

    for selected, details, filename in (
        (args.overview, "full", "overviewFile"),
        (args.overview_digest, "digest", "overviewDigestFile"),
        (args.overview_positions, "positions", "overviewPositionsFile"),
        (args.overview_orders, "orders", "overviewOrdersFile"),
        (args.overview_analytics, "analytics", "overviewAnalyticsFile"),
        (args.overview_calendar, "calendar", "overviewBondsCalendarFile"),
    ):
        if selected:
            return details, filename

    return None


def _ValidateReportInput(args: Args | Namespace, search: object) -> None:
    """Check selected command arguments before the client downloads its first catalogue."""

    selectors = (args.ticker, args.figi, args.uid, args.class_code)
    if any(value is not None and (not isinstance(value, str) or not value.strip() or value != value.strip())
           for value in selectors):
        raise ValueError("Instrument identifiers must not be blank or padded.")

    if args.class_code and not (args.ticker or args.figi or args.uid):
        raise ValueError("A trading class alone cannot identify an instrument.")

    if any(selectors) and any(value is not None for value in (
        args.prices, args.bonds_xlsx, args.calendar, args.close_trades, args.history_auto_updater,
    )):
        raise ValueError("Supply each target in the command list without separate instrument selectors.")

    if isinstance(args, Namespace) and args.depth < 1:
        raise ValueError("Supply a market depth of at least one.")

    if (
        args.version or getattr(args, "connectors", False) or args.history_auto_updater is not None
        or args.list or args.list_xlsx or args.bonds_xlsx is not None or search is not None
    ):
        return

    if args.info or (args.calendar is None and args.price):
        if not (args.ticker or args.figi or args.uid):
            raise ValueError("Supply --ticker, --figi or --uid.")

        return

    if args.calendar is not None or args.prices is not None or _OverviewCommand(args) is not None:
        return

    dates = args.deals if args.deals is not None else args.history

    if dates is not None:
        if not isinstance(dates, (list, tuple)) or len(dates) > 2:
            raise ValueError("Supply up to two dates.")

        start = dates[0] if dates else None
        end = dates[1] if len(dates) == 2 else None

        try:
            if args.deals is not None:
                _QueryDates(start, end)

            else:
                _HistoryDates(start, end, args.interval or "hour")

        except (ValueError, OverflowError):
            raise ValueError("Invalid date range or interval.") from None

        if args.deals is None and isinstance(args, Namespace) and not (args.ticker or args.figi or args.uid):
            raise ValueError("Supply --ticker, --figi or --uid.")

        return

    if not isinstance(args, Namespace):
        return

    if not (args.ticker or args.figi or args.uid) and (args.close_trade or any(
        getattr(args, action) is not None for action in ("trade", "buy", "sell", "order", "buy_limit", "sell_limit", "buy_stop", "sell_stop")
    )):
        raise ValueError("Supply --ticker, --figi or --uid.")

    if not any((args.account, args.user_info, args.limits, args.close_trade)) and all(
        getattr(args, action) is None for action in (
            "load_history", "trade", "buy", "sell", "order", "buy_limit", "sell_limit", "buy_stop", "sell_stop",
            "close_order", "close_orders", "close_trades", "close_all",
        )
    ):
        raise ValueError("Specify a command.")


def _BatchStatus(trader: TinkoffBrokerServer, writes: _cli_status.WriteEvidence, rows: list | pd.DataFrame) -> int:
    """Preserve valid partial reports and report each unresolved input to the caller."""

    issues = getattr(trader, "instrumentIssues", ())
    if isinstance(rows, pd.DataFrame) and trader._incomplete_schedules:
        writes.preflight_notice = "\n".join((
            "Incomplete coupon schedule for " + ", ".join(trader._incomplete_schedules), *issues,
        ))

        return writes.Result(_ExitCode.CONNECTOR_PARTIAL)

    if isinstance(issues, tuple) and issues:
        writes.preflight_notice = "\n".join(issues)

        if isinstance(rows, list) and trader._invalid_books:
            return writes.Result(_ExitCode.CONNECTOR_PARTIAL if rows else _ExitCode.CONNECTOR_INVALID_RESPONSE)

        return writes.Result(_ExitCode.PLATFORM_PARTIAL if len(rows) else _ExitCode.PLATFORM_INVALID_DATA)

    return writes.Result()


def _RunLegacyCommand(args: Args | Namespace) -> int:
    """Return one legacy command status without owning the caller's file handlers."""

    writes = _cli_status.COMMAND_WRITES.get() or _cli_status.WriteEvidence()

    # trying to calculate full current version:
    buildVersion = __version__
    try:
        v = version("tksbrokerapi")
        buildVersion = v if v.startswith(buildVersion) else buildVersion + ".dev0"  # set version as major.minor.dev0 if run as local build or local script

    except Exception:
        buildVersion = __version__ + ".dev0"  # if an errors occurred then also set version as major.minor.dev0

    uLogger.debug(f"⚙️ TKSBrokerAPI Platform version used: v{buildVersion}")
    if args.more:
        uLogger.debug("Host CPU count: [{}]".format(CPU_COUNT))

    try:
        search_pattern = _CommandSearchPattern(args)

    except (InvalidSearchPattern, _InvalidSearchOptions) as error:
        uLogger.debug("%s", error)

        return _ExitCode.PLATFORM_USAGE

    try:
        command_lots = _CommandLots(args)
        updater_options = _UpdaterOptions(args)

    except ValueError as error:
        uLogger.warning("%s", error)

        return _ExitCode.PLATFORM_USAGE

    trader = None
    try:
        if args.version:
            version_line = f"TKSBrokerAPI Platform by Fuzzy Technologies, v{buildVersion}"
            print(_TextForStream(
                f"⚙️ {version_line}\n\nTechnologies · Knowledge · Science",
                f"{version_line}\n\nTechnologies | Knowledge | Science",
                sys.stdout,
            ))
            uLogger.debug("User requested current TKSBrokerAPI Platform major.minor.build version: [{}]".format(buildVersion))

        else:
            sandbox = vars(args).get("sandbox", False)
            environ = getattr(args, "environ", None)
            account_id = args.account_id

            if isinstance(args, Namespace) and (
                command_lots is not None or args.close_trade or any(
                    getattr(args, action) is not None for action in ("close_order", "close_orders", "close_trades", "close_all")
                )
            ):
                # Mutations require a configured account. Only read commands may discover a default.
                if account_id is None:
                    account_id = _ConfiguredAccountId(os.environ if environ is None else environ)

                if not account_id or account_id != account_id.strip() or not account_id.isprintable():
                    _TInvestToken(sandbox, args.token, environ).Value()

                    return _ExitCode.PLATFORM_CONTEXT_INVALID

            with _cli_status.STARTING_CLIENT.set(writes):
                trader = TinkoffBrokerServer(
                    token=args.token,
                    accountId=account_id,
                    useCache=not args.no_cache,
                    sandbox=sandbox,
                    environ=environ,
                )

            trader._cli_writes = writes
            trader._cli_explicit_close = bool(args.close_trade) or args.close_trades is not None
            trader._strict_order_receipts = True

            if args.tag is not None:
                trader.tag = args.tag  # Identification TKSBrokerAPI tag in log messages to simplify debugging when platform instances runs in parallel mode

            # --- set some options:

            if args.more:
                trader.moreDebug = True  # enables more debug information in class TinkoffBrokerServer class
                trader.rateLimiter.moreDebug = True  # enables more debug information in RateLimiter class

                uLogger.warning(
                    "Extra diagnostics enabled. "
                    "Use `--verbosity 10` to print them directly to console."
                )

            if args.html:
                trader.useHTMLReports = True

            if args.ticker:
                trader.ticker = str(args.ticker).upper()

            if args.figi:
                trader.figi = str(args.figi)  # FIGIs are case-sensitive — do not convert case.

            if args.uid:
                trader.uid = args.uid

            if args.class_code:
                trader.classCode = args.class_code

            if args.depth is not None:
                trader.depth = args.depth

            # --- do one command:

            if args.history_auto_updater is not None:
                HistoryAutoUpdater(
                    tickersList=args.history_auto_updater,
                    dateStart=args.date_start,
                    outputDir=args.output,
                    token=trader.token,
                    accountId=args.account_id,
                    useCache=not args.no_cache,
                    sandbox=sandbox,
                    environ=environ,
                    **updater_options,
                )  # Run auto updater in infinite mode

            elif args.list:
                if args.output is not None:
                    trader.instrumentsFile = args.output

                trader.ShowInstrumentsInfo(show=True)

            elif args.list_xlsx:
                trader.DumpInstrumentsAsXLSX(forceUpdate=False)

            elif args.bonds_xlsx is not None:
                if args.output is not None:
                    trader.bondsXLSXFile = args.output

                targets = args.bonds_xlsx or [_ListingKey(row) for row in trader.iList["Bonds"].values()]
                if not targets:
                    raise InstrumentSelectionError("NotFound")

                bonds = trader.ExtendBondsData(instruments=targets, xlsx=True)

                return _BatchStatus(trader, writes, bonds)

            elif search_pattern is not None:
                if args.output is not None:
                    trader.searchResultsFile = args.output

                trader.SearchInstruments(pattern=search_pattern, show=True)

            elif args.info:
                if not (args.ticker or args.figi or args.uid):
                    return _ExitCode.PLATFORM_USAGE

                if args.output is not None:
                    trader.infoFile = args.output

                if args.ticker:
                    result = trader.SearchByTicker(requestPrice=True, show=True)

                else:
                    result = trader.SearchByFIGI(requestPrice=True, show=True)

                if not result:
                    raise InstrumentSelectionError("NotFound")

                if isinstance(trader._incomplete_schedules, tuple) and trader._incomplete_schedules:
                    writes.preflight_notice = "Incomplete coupon schedule for " + ", ".join(trader._incomplete_schedules)
                    return writes.Result(_ExitCode.CONNECTOR_PARTIAL)

            elif args.calendar is not None:
                if args.output is not None:
                    trader.calendarFile = args.output

                targets = args.calendar or [_ListingKey(row) for row in trader.iList["Bonds"].values()]
                if not targets:
                    raise InstrumentSelectionError("NotFound")

                bondsData = trader.ExtendBondsData(instruments=targets, xlsx=False)

                if isinstance(bondsData, pd.DataFrame) and bondsData.empty:
                    return _BatchStatus(trader, writes, bondsData)

                if isinstance(bondsData, pd.DataFrame):
                    failed = trader._incomplete_schedules
                    if failed:
                        writes.preflight_notice = "Incomplete coupon schedule for " + ", ".join(failed)
                        if not any(bondsData.get("calendar", ())):
                            return writes.Result(_ExitCode.CONNECTOR_INVALID_RESPONSE)

                        trader.ShowBondsCalendar(extBonds=bondsData, show=True, onlyFiles=False)
                        writes.preflight_notice = "\n".join((writes.preflight_notice, *trader.instrumentIssues))

                        return writes.Result(_ExitCode.CONNECTOR_PARTIAL)

                trader.ShowBondsCalendar(extBonds=bondsData, show=True, onlyFiles=False)

                return _BatchStatus(trader, writes, bondsData)

            elif args.price:
                if not (args.ticker or args.figi or args.uid):
                    uLogger.error("❌ Either `--ticker` key or `--figi` key must be defined for this operation!")
                    return _ExitCode.PLATFORM_USAGE

                trader.GetCurrentPrices(show=True)

            elif args.prices is not None:
                if args.output is not None:
                    trader.pricesFile = args.output

                prices = trader.GetListOfPrices(instruments=args.prices, show=True)

                return _BatchStatus(trader, writes, prices)

            elif (overview := _OverviewCommand(args)) is not None:
                details, filename = overview
                _BindReadAccount(trader, args)

                if args.output is not None:
                    setattr(trader, filename, args.output)

                trader.Overview(show=True, details=details)

            elif args.deals is not None:
                if args.output is not None:
                    trader.reportFile = args.output

                if 0 <= len(args.deals) < 3:
                    start = args.deals[0] if args.deals else None
                    end = args.deals[1] if len(args.deals) == 2 else None
                    _BindReadAccount(trader, args)
                    trader.Deals(
                        start=start,
                        end=end,
                        show=True,  # Always show deals report in console
                        showCancelled=not args.no_cancelled,  # If --no-cancelled key then remove cancelled operations from the deals report. False by default.
                    )

                else:
                    uLogger.error("❌ You must specify 0 to 2 values after `--deals`: `[DATE_START] [DATE_END]`.")
                    return _ExitCode.PLATFORM_USAGE

            elif args.history is not None:
                if args.output is not None:
                    trader.historyFile = args.output

                if 0 <= len(args.history) < 3:
                    dataReceived = trader.History(
                        start=args.history[0] if len(args.history) >= 1 else None,
                        end=args.history[1] if len(args.history) == 2 else None,
                        interval="hour" if args.interval is None or not args.interval else args.interval,
                        onlyMissing=False if args.only_missing is None or not args.only_missing else args.only_missing,
                        csvSep="," if args.csv_sep is None or not args.csv_sep else args.csv_sep,
                        show=True,  # shows all downloaded candles in console
                    )

                    if args.render_chart is not None and dataReceived is not None and not dataReceived.empty:
                        iChart = False if args.render_chart.lower() == "ni" or args.render_chart.lower() == "non-interact" else True

                        trader.ShowHistoryChart(
                            candles=dataReceived,
                            interact=iChart,
                            openInBrowser=False,  # False by default, to avoid issues with `permissions denied` to html-file.
                        )

                else:
                    uLogger.error("❌ You must specify 0 to 2 values after `--history`: `[DATE_START] [DATE_END]`.")
                    return _ExitCode.PLATFORM_USAGE

            elif args.load_history is not None:
                histData = trader.LoadHistory(filePath=args.load_history)  # load data from file and show history in console

                if histData is None or histData.empty:
                    raise _InvalidHistoryFile

                if args.render_chart is not None:
                    iChart = False if args.render_chart.lower() == "ni" or args.render_chart.lower() == "non-interact" else True
                    trader.ticker = os.path.basename(args.load_history)  # use filename as ticker name for PriceGenerator's chart

                    trader.ShowHistoryChart(
                        candles=histData,
                        interact=iChart,
                        openInBrowser=False,  # False by default, to avoid issues with `permissions denied` to html-file.
                    )

            elif args.trade is not None:
                trader.Trade(
                    operation=args.trade[0],
                    lots=command_lots,
                    tp=Decimal(args.trade[2]) if len(args.trade) >= 3 else 0.,
                    sl=Decimal(args.trade[3]) if len(args.trade) >= 4 else 0.,
                    expDate=args.trade[4] if len(args.trade) == 5 else "Undefined",
                )

            elif args.buy is not None:
                trader.Buy(
                    lots=command_lots,
                    tp=Decimal(args.buy[1]) if len(args.buy) >= 2 else 0.,
                    sl=Decimal(args.buy[2]) if len(args.buy) >= 3 else 0.,
                    expDate=args.buy[3] if len(args.buy) == 4 else "Undefined",
                )

            elif args.sell is not None:
                trader.Sell(
                    lots=command_lots,
                    tp=Decimal(args.sell[1]) if len(args.sell) >= 2 else 0.,
                    sl=Decimal(args.sell[2]) if len(args.sell) >= 3 else 0.,
                    expDate=args.sell[3] if len(args.sell) == 4 else "Undefined",
                )

            elif args.order is not None:
                trader.Order(
                    operation=args.order[0],
                    orderType=args.order[1],
                    lots=command_lots,
                    targetPrice=Decimal(args.order[3]),
                    limitPrice=Decimal(args.order[4]) if len(args.order) >= 5 else 0.,
                    stopType=args.order[5] if len(args.order) >= 6 else "Limit",
                    expDate=args.order[6] if len(args.order) == 7 else "Undefined",
                )

            elif args.buy_limit:
                trader.BuyLimit(lots=command_lots, targetPrice=Decimal(args.buy_limit[1]))

            elif args.sell_limit:
                trader.SellLimit(lots=command_lots, targetPrice=Decimal(args.sell_limit[1]))

            elif args.buy_stop is not None:
                trader.BuyStop(
                    lots=command_lots,
                    targetPrice=Decimal(args.buy_stop[1]),
                    limitPrice=Decimal(args.buy_stop[2]) if len(args.buy_stop) >= 3 else 0.,
                    stopType=args.buy_stop[3] if len(args.buy_stop) >= 4 else "Limit",
                    expDate=args.buy_stop[4] if len(args.buy_stop) == 5 else "Undefined",
                )

            elif args.sell_stop is not None:
                trader.SellStop(
                    lots=command_lots,
                    targetPrice=Decimal(args.sell_stop[1]),
                    limitPrice=Decimal(args.sell_stop[2]) if len(args.sell_stop) >= 3 else 0.,
                    stopType=args.sell_stop[3] if len(args.sell_stop) >= 4 else "Limit",
                    expDate=args.sell_stop[4] if len(args.sell_stop) == 5 else "Undefined",
                )

            elif args.close_order is not None:
                trader.CloseOrders(args.close_order)  # close only one order

            elif args.close_orders is not None:
                trader.CloseOrders(args.close_orders)  # close list of orders

            elif args.close_trade:
                if not (args.ticker or args.figi or args.uid):
                    return _ExitCode.PLATFORM_USAGE

                trader.CloseTrades([_ListingKey(trader._SelectedInstrument())])

            elif args.close_trades is not None:
                trader.CloseTrades(args.close_trades)  # close trades for list of tickers

            elif args.close_all is not None:
                if args.ticker or args.figi or args.uid:
                    selected = trader._SelectedInstrument()
                    if not selected.get("figi"):
                        writes.preflight_notice = "The classic close operation requires a verified FIGI."
                        return writes.Result(_ExitCode.PLATFORM_INVALID_DATA)

                    trader.CloseAllByFIGI(instrument=_ListingKey(selected))

                else:
                    trader.CloseAll(*args.close_all)

            elif args.limits:
                _BindReadAccount(trader, args)

                if args.output is not None:
                    trader.withdrawalLimitsFile = args.output

                trader.OverviewLimits(show=True)

            elif args.user_info:
                selected = _BindReadAccount(trader, args)

                if args.output is not None:
                    trader.userInfoFile = args.output

                trader._UserInfo(show=True, only_files=False, selected=selected)

            elif args.account:
                if args.output is not None:
                    trader.userAccountsFile = args.output

                trader.OverviewAccounts(show=True)

            else:
                return _ExitCode.PLATFORM_USAGE

    except (AccountSelectionError, _TInvestTokenError):
        raise

    except UnresolvedOrder:
        return _ExitCode.CONNECTOR_WRITE_UNRESOLVED

    except _OffTickGrid:
        writes.preflight_notice = (
            "Check the price tick and units. Bond limits use clean cash per bond. "
            "Bond stops and futures prices use points."
        )

        return writes.Result(_ExitCode.PLATFORM_USAGE)

    except InstrumentSelectionError as error:
        keys = [key for key in (args.ticker, args.figi, args.uid, args.class_code) if key]
        writes.preflight_notice = _InstrumentNotice(
            keys[0] if keys else "instrument", error, sandbox=args.sandbox,
            catalogue=getattr(trader, "iList", None), aliases=getattr(trader, "aliases", None),
        )
        for key in keys[1:]:
            writes.preflight_notice += "\n" + _InstrumentNotice(key, InstrumentSelectionError(error.reason))

        return writes.Result(_ExitCode.PLATFORM_INVALID_DATA)

    except _UnavailableLot:
        writes.preflight_notice = _LOT_SIZE_NOTICE

        return writes.Result(_ExitCode.PLATFORM_CONTEXT_INVALID)

    except _OrderUnavailable as error:
        writes.preflight_notice = f"Check {error.side} availability for this instrument and order type, including protection."

        return writes.Result(_ExitCode.PLATFORM_CONTEXT_INVALID)

    except _OrderScopeChanged:
        return writes.Result(_ExitCode.PLATFORM_CONTEXT_INVALID)

    except IncompleteQuery:
        return writes.Result(_ExitCode.CONNECTOR_INVALID_RESPONSE)

    except InvalidDateRange:
        return writes.Result(_ExitCode.PLATFORM_USAGE)

    except _InvalidHistoryFile as error:
        if error.args:
            writes.preflight_notice = "Cannot resume an unlabelled CSV for a shared ticker or FIGI. Use a new file per listing."

        return writes.Result(_ExitCode.PLATFORM_INVALID_DATA)

    except Exception as error:
        return writes.Result(_cli_status.Failure(error))

    return writes.Result()


if __name__ == "__main__":
    Main()
