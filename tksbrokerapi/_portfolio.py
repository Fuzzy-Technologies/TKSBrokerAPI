"""Read-only currency identity and country attribution for portfolio reports."""

from math import isclose

from tksbrokerapi.TKSEnums import TKS_TICKER_ALIASES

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


def _CurrencyCode(value: str) -> str:
    """Normalize an explicitly named three-letter currency."""

    if isinstance(value, str) and len(value) == 3 and value.isascii() and value.isalpha():
        return value.lower()

    return ""


def _CashInstrument(row: dict, catalogue: dict, cash_codes: set[str]) -> dict:
    """Describe a cash row using broker identities and, when available, local metadata."""

    figi = row.get("figi")
    ticker = row.get("ticker")
    instrument_uid = row.get("instrumentUid")
    position_uid = row.get("positionUid")
    matches = [entry for entry in catalogue.values() if (
        (figi and entry.get("figi") == figi)
        or (instrument_uid and entry.get("uid") == instrument_uid)
        or (position_uid and entry.get("positionUid") == position_uid)
        or (ticker and not (figi or instrument_uid or position_uid) and entry.get("ticker") == ticker)
    )]
    instrument = matches[0] if len(matches) == 1 else {}
    catalogue_code = _CurrencyCode(instrument.get("isoCurrencyName") or (instrument.get("nominal") or {}).get("currency"))
    ticker_code = _CASH_TICKER_CODES.get(ticker) or _CurrencyCode(ticker)
    broker_codes = {
        _CASH_FIGI_CODES.get(figi), _CurrencyCode(row.get("isoCurrencyName")),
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

    return {
        "ticker": ticker,
        "name": name,
        "nominal": {"currency": code},
        "isoCurrencyName": "" if code == UNKNOWN_CURRENCY else code,
        "countryOfRisk": country[0],
        "countryOfRiskName": country[1],
        "lot": instrument.get("lot") or 1,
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


def _PortfolioAllocations(view: dict, source_count: int, rub_fallback: float | None, money_balances: dict) -> None:
    """Group each priced source once per dimension, independently of broker totals."""

    stat = view["stat"]
    nav = stat["portfolioCostRUB"]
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
        "Currencies": "allCurrenciesCostRUB", "Shares": "sharesCostRUB",
        "Bonds": "bondsCostRUB", "Etfs": "etfsCostRUB", "Futures": "futuresCostRUB",
    }

    def Bucket(groups: dict, key: str, **labels) -> dict:
        """Keep the original display fields alongside the contributing identifiers."""

        return groups.setdefault(key, {"cost": 0., "percent": 0., "sources": [], **labels})

    def Contribute(bucket: dict, source: str, cost: float) -> None:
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
    cash_units = {}

    for category in categories:
        for row in stat[category]:
            cost = row["costRUB"]

            if cost is None:
                continue

            source = row["source"]
            sources.add(source)
            code = row["currency"]
            is_cash = category == "Currencies"

            if is_cash:
                cash_units[code] = cash_units.get(code, 0.) + row["volume"]

            asset = "Ruble" if is_cash and code == "rub" else category
            sector = cash if is_cash else row["sector"]
            company = cash if is_cash else row["name"] or row["ticker"]
            name = quotes.get(code, {}).get("name", row["name"] if is_cash else code.upper())
            country = row["countryCode"]

            if country not in country_labels or country_labels[country] == f"[{country}]":
                country_labels[country] = row["country"]

            Contribute(assets[asset], source, cost)
            Contribute(Bucket(sectors, sector), source, cost)
            Contribute(Bucket(companies, company, ticker=row["ticker"]), source, cost)
            Contribute(Bucket(currencies, code, name=name), source, cost)
            Contribute(Bucket(countries, country), source, cost)

    if rub_fallback is not None:
        cash_units["rub"] = rub_fallback

        for group in (assets["Ruble"], sectors[cash], companies[cash], currencies["rub"], countries["RU"]):
            Contribute(group, "GetPositions:rub", rub_fallback)

    for bucket in assets.values():
        bucket["uniques"] = len(bucket["sources"])

    for groups in (assets, sectors, companies, currencies, countries):
        for bucket in groups.values():
            bucket["percent"] = 100 * bucket["cost"] / nav if nav > 0 else 0.

    analytics["distrByCountries"] = {country_labels[code]: bucket for code, bucket in countries.items()}
    # Equal RUB amounts can conceal one duplicated source and one omitted denomination.
    complete = len(sources) == source_count and UNKNOWN_CURRENCY not in cash_units

    for code, units in money_balances.items():
        complete = complete and isclose(cash_units.get(code, 0.), units, rel_tol=0., abs_tol=1e-8)

    total = sum(bucket["cost"] for bucket in assets.values())

    for category, field in categories.items():
        amount = assets[category]["cost"] + (assets["Ruble"]["cost"] if category == "Currencies" else 0.)
        complete = complete and isclose(amount, stat[field], rel_tol=0., abs_tol=1e-8)

    analytics["allocationComplete"] = complete and isclose(total, nav, rel_tol=0., abs_tol=1e-8)
