"""Read-only currency identity and country attribution for portfolio reports."""

from fractions import Fraction

from tksbrokerapi.TKSEnums import TKS_TICKER_ALIASES

NANOS_PER_UNIT = 1_000_000_000
RUBLE_FIGI = "RUB000UTSTOM"
RUBLE_COUNTRY = "[RU] Российская Федерация"
RUBLE_NAME = "Российский рубль"
UNKNOWN_COUNTRY = "Unknown country"
UNKNOWN_CURRENCY = "unknown"

# Broker identifiers for cash sometimes remain in GetPortfolio after the same currency
# disappears from the instrument catalogue. These report-only mappings are verified
# against the versioned tests/InstrumentsDump.json snapshot.
_CASH_FIGI_CODES = {
    RUBLE_FIGI: "rub",
    "BBG000VHQTD1": "xag",
    "BBG000VJ5YR4": "xau",
    "BBG0013HG026": "kzt",
    "BBG0013HGFT4": "usd",
    "BBG0013HJ924": "aed",
    "BBG0013HJJ31": "eur",
    "BBG0013HLF18": "zar",
    "BBG0013HQ310": "uzs",
    "BBG0013HQ524": "jpy",
    "BBG0013HQ5K4": "chf",
    "BBG0013HRTL0": "cny",
    "BBG0013HSW87": "hkd",
    "BBG0013J12N1": "try",
    "BBG0013J7V24": "amd",
    "BBG00D87WQY7": "byn",
}
_CASH_TICKER_CODES = {ticker: code.lower() for code, ticker in TKS_TICKER_ALIASES.items()}
_CASH_TICKER_CODES.update({RUBLE_FIGI: "rub", "RUB": "rub"})


def _CashNanos(value: object) -> int | None:
    """Read signed wire billionths without inventing a missing component or passing through float."""

    if not isinstance(value, dict):
        return None

    units, nano = value.get("units"), value.get("nano")

    if isinstance(units, str) and len(units) <= 20 and units.isascii() and units.removeprefix("-").isdigit():
        units = int(units)

    if type(units) is not int or not -(2 ** 63) <= units < 2 ** 63:
        return None

    if type(nano) is not int or abs(nano) >= NANOS_PER_UNIT or units * nano < 0:
        return None

    return units * NANOS_PER_UNIT + nano


def _CurrencyCode(value: str) -> str:
    """Normalize an explicitly named three-letter currency."""

    if isinstance(value, str) and len(value) == 3 and value.isascii() and value.isalpha():
        return value.lower()

    return ""


def _CashAmounts(rows: object, *, reserved: bool = False) -> tuple[dict[str, int], bool]:
    """Collect signed balances or nonnegative reservations by unambiguous wire currency."""

    if not isinstance(rows, list):
        return {}, False

    amounts: dict[str, int] = {}
    complete = True

    for row in rows:
        code = _CurrencyCode(row.get("currency")) if isinstance(row, dict) else ""
        nanos = _CashNanos(row)

        if not code or nanos is None or (reserved and nanos < 0):
            complete = False
            continue

        amounts[code] = amounts.get(code, 0) + nanos

    return amounts, complete


def _PositionLotLimit(
    row: dict, lot: int, balance: int | None, blocked: int, pending: int, *, single_position: bool,
) -> int:
    """Reconcile signed position units, custody limits and open lots before any display rounding."""

    quantity = _CashNanos(row.get("quantity"))

    if not quantity or type(lot) is not int or lot <= 0:
        return 0

    # Legacy portfolio rows can omit a zero fractional part on optional lot counts.
    locked = 0

    for field in ("quantityLots", "blockedLots"):
        if field not in row:
            continue

        value = row[field]

        if not isinstance(value, dict):
            return 0

        nanos = _CashNanos({"nano": 0, **value})

        if nanos is None:
            return 0

        if field == "quantityLots":
            if nanos * lot != quantity:
                return 0

        else:
            locked = abs(nanos)

    scale = lot * NANOS_PER_UNIT
    custody = blocked * NANOS_PER_UNIT
    confirmed = None
    total = abs(balance) + blocked if balance is not None else None

    if lot > 1:
        if total is not None and total * NANOS_PER_UNIT == abs(quantity):
            if single_position and balance is not None and balance * quantity >= 0:
                confirmed = custody

        else:
            # A matching total alone cannot promote a stale balance from securities to lots.
            custody *= lot

            if (
                single_position and balance is not None and balance * quantity > 0
                and total is not None and total * scale == abs(quantity)
                and locked in (0, blocked * NANOS_PER_UNIT, custody) and pending in (0, blocked)
            ):
                balance *= lot
                confirmed = custody

    # Interpret legacy blockedLots as units only if lots cannot fit and another source agrees.
    portfolio = locked * lot

    if portfolio > abs(quantity) and locked in (confirmed, pending * scale):
        portfolio = locked

    free = abs(quantity) - max(custody, portfolio, pending * scale)

    if balance is not None:
        free = min(free, (balance if quantity > 0 else -balance) * NANOS_PER_UNIT)

    return max(0, free) // scale


def _CashLotLimit(row: dict, units: int, blocked: int, lot: int, pending: int) -> int:
    """Cap a cash close in whole lots before a float can round away a reservation."""

    if type(lot) is not int or lot <= 0:
        return 0

    scale = lot * NANOS_PER_UNIT
    reserved = max(blocked, pending * scale)

    if "blockedLots" in row:
        locked = _CashNanos(row["blockedLots"])

        if locked is None:
            return 0

        reserved = max(reserved, abs(locked) * lot)

    limit = max(0, abs(units) - reserved) // scale

    if "quantityLots" in row:
        lots = _CashNanos(row["quantityLots"])

        if lots is None:
            return 0

        limit = min(limit, abs(lots) // NANOS_PER_UNIT)

    return limit


def _CashInstrument(row: dict, catalogue: dict, cash_codes: set[str]) -> dict:
    """Describe a cash row using broker identities and, when available, local metadata."""

    figi = row.get("figi")
    ticker = row.get("ticker")
    instrument_uid = row.get("instrumentUid")
    position_uid = row.get("positionUid")
    figi_matches = [entry for entry in catalogue.values() if figi and entry.get("figi") == figi]

    if instrument_uid:
        matches = [entry for entry in catalogue.values() if entry.get("uid") == instrument_uid]

    elif figi:
        matches = figi_matches

    else:
        field, value = ("positionUid", position_uid) if position_uid else ("ticker", ticker)
        matches = [entry for entry in catalogue.values() if value and entry.get(field) == value]

    instrument = matches[0] if len(matches) == 1 else {}
    catalogue_code = _CurrencyCode(instrument.get("isoCurrencyName") or (instrument.get("nominal") or {}).get("currency"))
    ticker_code = _CASH_TICKER_CODES.get(ticker) or _CurrencyCode(ticker)
    broker_codes = {
        _CASH_FIGI_CODES.get(figi) if len(figi_matches) <= 1 else None, _CurrencyCode(row.get("isoCurrencyName")),
        ticker_code if ticker in _CASH_TICKER_CODES or ticker_code in cash_codes else "",
    } - {"", None}

    if len(broker_codes) > 1:
        # Contradictory broker identifiers cannot be resolved by a catalogue lookup.
        instrument = {}
        catalogue_code = ""

    broker_code = next(iter(broker_codes)) if len(broker_codes) == 1 else ""

    if instrument and any(
        supplied and instrument.get(field) and supplied != instrument[field]
        for field, supplied in (("figi", figi), ("uid", instrument_uid), ("positionUid", position_uid))
    ):
        instrument = {}
        catalogue_code = ""

    if catalogue_code and broker_code and catalogue_code != broker_code:
        instrument = {}

    code = broker_code or catalogue_code or UNKNOWN_CURRENCY
    ticker = instrument.get("ticker") or ticker or (code.upper() if code != UNKNOWN_CURRENCY else "Unknown currency")
    name = instrument.get("name") or (code.upper() if code != UNKNOWN_CURRENCY else "Unknown currency")
    country = instrument.get("countryOfRisk"), instrument.get("countryOfRiskName")

    if code == "rub":
        ticker, name = "[RU] Ruble", RUBLE_NAME
        country = "RU", ""

    lot = instrument.get("lot")
    lot_known = type(lot) is int and lot > 0 and code != UNKNOWN_CURRENCY

    return {
        "ticker": ticker,
        "uid": instrument.get("uid"),
        "classCode": instrument.get("classCode"),
        "name": name,
        "nominal": {"currency": code},
        "isoCurrencyName": "" if code == UNKNOWN_CURRENCY else code,
        "countryOfRisk": country[0],
        "countryOfRiskName": country[1],
        "lot": lot if lot_known else None,
        "lotSizeKnown": lot_known,
        "step": instrument.get("step", 0.0025 if code == "rub" else 0.),
        "metadataResolved": bool(instrument) and code != UNKNOWN_CURRENCY,
    }


def _PortfolioCountry(instrument: dict) -> tuple[str, str]:
    """Return the country code and its display label independently."""

    code = (instrument.get("countryOfRisk") or "").upper()
    name = instrument.get("countryOfRiskName")

    if code == "RU":
        return code, RUBLE_COUNTRY

    if code:
        return code, f"[{code}] {name}" if name else f"[{code}]"

    return "", UNKNOWN_COUNTRY


def _SpotHeaderTotal(headers: dict) -> int | None:
    """Sum only complete, same-response RUB spot subtotals, independently of position marks."""

    spot = ("totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf")
    other = ("totalAmountFutures", "totalAmountOptions", "totalAmountSp")
    known = {*spot, *other, "totalAmountPortfolio"}

    if any(key.startswith("totalAmount") and key not in known for key in headers):
        return None

    if "totalAmountFutures" not in headers or any(_CashNanos(headers[key]) != 0 for key in other if key in headers):
        return None

    total = 0

    for key in (*spot, "totalAmountPortfolio"):
        amount = headers.get(key)
        nanos = _CashNanos(amount)

        if nanos is None or _CurrencyCode(amount.get("currency")) != "rub":
            return None

        if key in spot:
            total += nanos

    return total


def _PortfolioAllocations(view: dict, source_count: int, rub_fallback: bool, custody_gross: dict[str, int], nav: Fraction) -> None:
    """Group each priced source once per dimension, independently of broker totals."""

    stat = view["stat"]
    quotes = view["raw"]["currenciesCurrentPrices"]
    analytics = view["analytics"]
    assets = analytics["distrByAssets"]
    sectors = analytics["distrBySectors"]
    companies = analytics["distrByCompanies"]
    currencies = analytics["distrByCurrencies"]
    countries = {}
    country_labels = {"RU": RUBLE_COUNTRY, "": UNKNOWN_COUNTRY}
    cash = "All money cash"
    categories = {
        "Currencies": "totalAmountCurrencies", "Shares": "totalAmountShares",
        "Bonds": "totalAmountBonds", "Etfs": "totalAmountEtf", "Futures": "totalAmountFutures",
    }

    def Bucket(groups: dict, key: str, **labels) -> dict:
        """Keep the original display fields alongside the contributing identifiers."""

        return groups.setdefault(key, {"cost": Fraction(), "percent": 0., "sources": [], **labels})

    def Contribute(bucket: dict, source: str, cost: Fraction) -> None:
        """Count a single marked position without redistributing any residual."""

        bucket["sources"].append(source)
        bucket["cost"] += cost

    for key in ("Ruble", *categories):
        Bucket(assets, key)

    Bucket(sectors, cash)
    Bucket(companies, cash, ticker="")
    Bucket(currencies, "rub", name=RUBLE_NAME)
    Bucket(countries, "RU")
    Bucket(countries, "")
    sources = set()
    cash_codes = set()
    rub_groups = (assets["Ruble"], sectors[cash], companies[cash], currencies["rub"], countries["RU"])
    rub_nanos = stat["fundsNanos"].get("rub", {}).get("total", 0)

    for category in categories:
        for row in stat[category]:
            cost = row["costRUB"]

            if cost is None:
                continue

            row["costRUB"] = float(cost)
            source = row["source"]
            sources.add(source)
            code = row["currency"]
            is_cash = category == "Currencies"

            if is_cash:
                cash_codes.add(code)

            # Keep each custody identity, but add their exact native sum only once below.
            if is_cash and code == "rub":
                for group in rub_groups:
                    group["sources"].append(source)

                continue

            sector = cash if is_cash else row["sector"]
            company = cash if is_cash else row["name"] or row["ticker"]
            name = quotes.get(code, {}).get("name", row["name"] if is_cash else code.upper())
            country = row["countryCode"]

            if country not in country_labels or country_labels[country] == f"[{country}]":
                country_labels[country] = row["country"]

            Contribute(assets[category], source, cost)
            Contribute(Bucket(sectors, sector), source, cost)
            Contribute(Bucket(companies, company, ticker=row["ticker"]), source, cost)
            Contribute(Bucket(currencies, code, name=name), source, cost)
            Contribute(Bucket(countries, country), source, cost)

    if rub_fallback:
        cash_codes.add("rub")

        for group in rub_groups:
            group["sources"].append("GetPositions:rub")

    for group in rub_groups:
        group["cost"] += Fraction(rub_nanos, NANOS_PER_UNIT)

    for bucket in assets.values():
        bucket["uniques"] = len(bucket["sources"])

    for groups in (assets, sectors, companies, currencies, countries):
        for bucket in groups.values():
            bucket["percent"] = float(100 * bucket["cost"] / nav) if nav > 0 else 0.

    analytics["distrByCountries"] = {country_labels[code]: bucket for code, bucket in countries.items()}
    # Equal RUB amounts can conceal one duplicated source and one omitted denomination.
    complete = len(sources) == source_count and UNKNOWN_CURRENCY not in cash_codes

    for code, nanos in custody_gross.items():
        held = stat["fundsNanos"][code]["total"] if code in cash_codes else 0
        complete = complete and held == nanos

    # A native quantity is comparable to a RUB subtotal only if there was no FX conversion.
    headers = view["raw"]["headers"]
    rub_only = cash_codes <= {"rub"}

    # Preserve the classic 1e-8 RUB comparison for derived marks, expressed in wire units.
    # Native cash and the independent spot header check remain exact.
    legacy_mark_nanos = 10

    for category, field in categories.items():
        if category == "Currencies" and rub_only:
            complete = complete and rub_nanos == _CashNanos(headers["totalAmountCurrencies"])
            continue

        amount = assets[category]["cost"] + (assets["Ruble"]["cost"] if category == "Currencies" else 0)
        header = _CashNanos(headers.get(field))
        complete = complete and header is not None and abs(amount * NANOS_PER_UNIT - header) <= legacy_mark_nanos

    # Derived marks (including FX and accrued interest) retain the legacy valuation tolerance.
    if rub_only and source_count == len(stat["Currencies"]):
        if headers.get("totalAmountPortfolio") is not None:
            complete = complete and rub_nanos == _CashNanos(headers["totalAmountPortfolio"])

    else:
        total = sum(bucket["cost"] for bucket in assets.values())
        complete = complete and abs(total - nav) * NANOS_PER_UNIT <= legacy_mark_nanos

    # Only the independently rounded position marks need tolerance. All spot
    # subtotals in a single GetPortfolio response share the NAV's wire unit.
    if complete and not stat["Futures"]:
        spot_total = _SpotHeaderTotal(headers)

        if spot_total is not None:
            complete = spot_total == _CashNanos(headers["totalAmountPortfolio"])

    for groups in (assets, sectors, companies, currencies, countries):
        for bucket in groups.values():
            bucket["cost"] = float(bucket["cost"])

    analytics["allocationComplete"] = complete
