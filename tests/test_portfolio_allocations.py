"""Reconcile portfolio allocations against independent offline source and report oracles."""

import json
import re
import sys
from collections import Counter
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from instrument_cache_fixtures import PublishCatalogueFixture, WriteCatalogueCache

import tksbrokerapi.TKSBrokerAPI as broker

RUB, USD, EUR, CNY = "RUB000UTSTOM", "BBG0013HGFT4", "BBG0013HJJ31", "BBG0013HRTL0"
CASH = "All money cash"
UNKNOWN = "Unknown country"
MIXED = (("rub", RUB, 3699, 1), ("usd", USD, 1, 53), ("eur", EUR, 1, 41), ("cny", CNY, 1, 5))
OFFSET = (("rub", RUB, 100, 1), ("usd", USD, 1, 60), ("eur", EUR, 1, 40))


def Amount(value, currency="rub"):
    """Build a whole-unit broker amount."""

    return {"currency": currency, "units": str(value), "nano": 0}


def Client(tmp_path, monkeypatch, cash, missing=(), shares=0, mixed=False):
    """Provide an isolated broker snapshot with no transport or account access."""

    monkeypatch.chdir(tmp_path)
    catalogue = {section: {} for section in ("Shares", "Futures", "Etfs", "Bonds", "Currencies")}
    positions = []
    countries = {"rub": "RU", "usd": "US", "eur": "EU", "cny": "CN"}

    for code, figi, units, rate in cash:
        positions.append({
            "figi": figi, "instrumentType": "currency",
            "quantity": {"units": str(units), "nano": 0}, "currentPrice": Amount(rate),
        })

        if code not in missing:
            catalogue["Currencies"][code.upper()] = {
                "figi": figi, "ticker": code.upper(), "lot": 1, "step": .01,
                "nominal": Amount(1, code), "countryOfRisk": countries[code], "name": code.upper(),
            }

    for section, kind, figi, value, sector in (
        ("Shares", "share", "S", shares, "Energy"),
        ("Bonds", "bond", "B", 1980 if mixed else 0, "Banks"),
        ("Etfs", "etf", "F", 802 if mixed else 0, "Funds"),
    ):
        if value:
            catalogue[section][figi] = {
                "figi": figi, "ticker": figi, "currency": "rub", "type": section, "name": figi,
                "lot": 1, "step": .01, "sector": sector, "nominal": Amount(1000),
                "countryOfRisk": "RU", "countryOfRiskName": "Russia" if figi == "S" else "Russian Federation",
            }
            positions.append({"figi": figi, "instrumentType": kind, "quantity": Amount(1), "currentPrice": Amount(value)})

            if kind == "bond":
                positions[-1]["currentNkd"] = Amount(20)

    # The 1.x constructor refreshes a completely empty catalogue, even offline.
    catalogue["Shares"]["UNHELD"] = {"figi": "UNHELD", "ticker": "UNHELD", "lot": 1, "step": .01}
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", Mock(side_effect=AssertionError("Unexpected broker call")))
    WriteCatalogueCache(Path("cache.json"), catalogue)
    client = broker.TinkoffBrokerServer(token="fake", accountId="fixture", defaultCache="cache.json", sandbox=True)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    client._DiscoverAccounts = Mock(return_value={"accounts": [{
        "id": "fixture", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    }]})
    cash_value = sum(units * rate for _, _, units, rate in cash)
    client.RequestPortfolio = Mock(return_value={
        "positions": positions, "totalAmountCurrencies": Amount(cash_value), "totalAmountShares": Amount(shares),
        "totalAmountBonds": Amount(2000 if mixed else 0), "totalAmountEtf": Amount(802 if mixed else 0),
        "totalAmountFutures": Amount(0), "totalAmountPortfolio": Amount(shares + cash_value + (2802 if mixed else 0)),
        "expectedYield": Amount(0),
    })
    client.RequestPositions = Mock(return_value={
        "money": [Amount(units, code) for code, _, units, _ in reversed(cash)], "blocked": [],
    })
    client.RequestPendingOrders = client.RequestStopOrders = Mock(return_value=[])

    return client


def Label(group, key):
    """Compare stable currency and country codes across localized display labels."""

    if group == "Companies" and key.startswith("["):
        return key.split("] ", 1)[1]

    if group in ("Countries", "Currencies") and key.startswith("["):
        return key[1:key.index("]")]

    return key


def CheckAllocations(view, expected, nav):
    """Check constituents, multiplicity, absolute values and weights before display rounding."""

    assert view["stat"]["portfolioCostRUB"] == nav, "The broker NAV changed"
    assert view["analytics"]["allocationComplete"], "The complete fixture failed reconciliation"

    for group, rows in expected.items():
        buckets = view["analytics"]["distrBy" + group]
        active = [(Label(group, key), row) for key, row in buckets.items() if row["cost"] or row["sources"]]
        assert len(active) == len(rows) and dict(active).keys() == rows.keys(), f"Unexpected {group} buckets"

        for key, bucket in active:
            cost, percent, sources = rows[key]
            assert Counter(bucket["sources"]) == Counter(sources), f"Incorrect sources in {group}/{key}"
            assert bucket["cost"] == cost, f"Incorrect RUB value in {group}/{key}"
            assert bucket["percent"] == pytest.approx(percent), f"Incorrect weight in {group}/{key}"

        assert sum(row["cost"] for row in buckets.values()) == nav, f"{group} NAV mismatch"
        assert sum(row["percent"] for row in buckets.values()) == pytest.approx(100), f"{group} weight mismatch"


def HtmlRows(document, heading):
    """Read the rendered allocation cells below a particular heading."""

    selected = False

    for block in document.findall("body/main/*"):
        if block.tag == "h2":
            selected = heading in "".join(block.itertext())

        elif selected and block.tag == "table":
            rows = []

            for row in block.findall("tbody/tr"):
                cells = ["".join(cell.itertext()) for cell in row.findall("td")]
                assert cells[-2].endswith("%") and cells[-1].endswith(" rub"), "Missing allocation units"
                rows.append((cells[0], cells[-2][:-1], cells[-1][:-4]))

            return rows

    raise AssertionError(f"Missing HTML table for {heading}")


def CheckReports(monkeypatch, client, view, expected):
    """Exercise the CLI parser, Markdown file and embedded HTML tables separately."""

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--overview-analytics", "--html", "--output", "check.md"])
    output = StringIO()
    monkeypatch.setattr(broker.uLog.streamHandler, "stream", output)

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "The analytics CLI exited unsuccessfully"
    reports = {
        "CLI": output.getvalue(),
        "Markdown": Path("check.md").read_text(encoding="utf-8"),
    }
    document = ElementTree.parse("check.html")

    for group, rows in expected.items():
        python_rows = {
            Label(group, key): (row["cost"], round(row["percent"], 2))
            for key, row in view["analytics"]["distrBy" + group].items() if row["cost"]
        }
        oracle = {key: (cost, percent) for key, (cost, percent, _) in rows.items()}

        heading = "Portfolio distribution by " + group.lower()
        displayed = {"HTML": HtmlRows(document, heading)}

        for name, report in reports.items():
            table = report.split(heading, 1)[1].split("## ", 1)[0]
            pattern = r"\|\s*([^|\n]+?)\s*\|\s*(?:\d+\s*\|\s*)?([-0-9.]+)%\s*\|\s*([-0-9.]+) rub"
            displayed[name] = re.findall(pattern, table)

        for name, parsed in displayed.items():
            seen = {Label(group, key): (float(cost), float(percent)) for key, percent, cost in parsed}
            assert len(parsed) == len(rows) and seen == oracle, f"Wrong {group} table in {name}"
            assert seen == python_rows, f"{name} and Python disagree on {group}"


@pytest.mark.parametrize("missing", [(), ("usd", "eur"), ("rub", "usd", "eur")])
def test_MixedAllocations(tmp_path, monkeypatch, missing):
    """Keep foreign cash visible and count the bond coupon exactly once."""

    client = Client(tmp_path, monkeypatch, MIXED, missing, shares=3400, mixed=True)
    client.RequestPositions.return_value["blocked"] = [Amount(1, "usd")]
    original = deepcopy(client.RequestPortfolio.return_value)
    view = client.Overview()
    expected = {
        "Currencies": {"rub": (9901, 99.01, [RUB, "S", "B", "F"]), "usd": (53, .53, [USD]),
                       "eur": (41, .41, [EUR]), "cny": (5, .05, [CNY])},
        "Countries": {"RU": (9901, 99.01, [RUB, "S", "B", "F"]), "CN": (5, .05, [CNY])},
        "Assets": {"Ruble": (3699, 36.99, [RUB]), "Currencies": (99, .99, [USD, EUR, CNY]),
                   "Shares": (3400, 34, ["S"]), "Bonds": (2000, 20, ["B"]), "Etfs": (802, 8.02, ["F"])},
        "Sectors": {CASH: (3798, 37.98, [RUB, USD, EUR, CNY]), "Energy": (3400, 34, ["S"]),
                    "Banks": (2000, 20, ["B"]), "Funds": (802, 8.02, ["F"])},
    }

    if missing:
        expected["Countries"][UNKNOWN] = (94, .94, [USD, EUR])

    else:
        expected["Countries"].update({"US": (53, .53, [USD]), "EU": (41, .41, [EUR])})

    CheckAllocations(view, expected, 10000)
    CheckReports(monkeypatch, client, view, expected)
    assert original == client.RequestPortfolio.return_value, "Overview modified the raw snapshot"
    assert view["stat"]["funds"]["usd"] == {"total": 1, "free": 0, "totalCostRUB": 53, "freeCostRUB": 0}
    assert view["stat"]["Currencies"][1]["blocked"] == 1, "Reserved foreign cash was dropped"


def test_OffsettingErrors(tmp_path, monkeypatch):
    """Duplicated RUB and missing USD/EUR cancel exactly in 1.6 despite the wrong allocations."""

    client = Client(tmp_path, monkeypatch, OFFSET, ("rub", "usd", "eur"), shares=800)
    view = client.Overview()
    expected = {
        "Currencies": {"rub": (900, 90, [RUB, "S"]), "usd": (60, 6, [USD]), "eur": (40, 4, [EUR])},
        "Countries": {"RU": (900, 90, [RUB, "S"]), UNKNOWN: (100, 10, [USD, EUR])},
        "Assets": {"Ruble": (100, 10, [RUB]), "Currencies": (100, 10, [USD, EUR]), "Shares": (800, 80, ["S"])},
        "Sectors": {CASH: (200, 20, [RUB, USD, EUR]), "Energy": (800, 80, ["S"])},
        "Companies": {CASH: (200, 20, [RUB, USD, EUR]), "S": (800, 80, ["S"])},
    }
    amounts = {code: (row["cost"], row["percent"]) for code, row in view["analytics"]["distrByCurrencies"].items()}
    assert amounts == {"rub": (900, 90), "usd": (60, 6), "eur": (40, 4)}, "A correct total hides wrong buckets"
    CheckAllocations(view, expected, 1000)
    CheckReports(monkeypatch, client, view, expected)


@pytest.mark.parametrize(("missing", "blank", "reserved"), [
    ((), False, 0), (("usd", "eur"), False, 0), (("usd", "eur"), False, 1),
    ((), True, 0), (("rub",), False, 0),
])
def test_PreserveBalances(tmp_path, monkeypatch, missing, blank, reserved):
    """Cover the five independent cash-detail regressions from the legacy client."""

    cash = (("rub", RUB, 500, 1), ("usd", USD, 2, 80), ("eur", EUR, 3, 90), ("cny", CNY, 5, 12))
    client = Client(tmp_path, monkeypatch, cash, missing)

    if blank:
        client.RequestPortfolio.return_value["positions"][1]["instrumentType"] = ""

    if reserved:
        client.RequestPositions.return_value["blocked"] = [Amount(reserved, "usd")]

    view = client.Overview(details="positions", onlyFiles=True)
    detail = view["stat"]["Currencies"]
    report = Path(client.overviewPositionsFile).read_text(encoding="utf-8")
    assert len(view["raw"]["Currencies"]) == len(detail) == 4, "A lookup filtered a cash position"
    assert view["analytics"]["allocationComplete"], "The cash marks must reconcile to RUB 990"

    for row, (code, figi, units, rate) in zip(detail, cash, strict=True):
        blocked = reserved if code == "usd" else 0
        assert (row["source"], row["currency"], row["volume"], row["blocked"]) == (figi, code, units, blocked)
        assert row["costRUB"] == units * rate and report.count(figi) == 1, "The detail report lost a holding"
        assert view["stat"]["funds"][code]["freeCostRUB"] == (units - blocked) * rate, "Wrong free cash"

        if code in missing:
            assert not row["metadataResolved"] and row["availableLots"] == 0, "Display metadata enabled trading"

    # The independent 990 RUB control includes the reserved dollar exactly once.
    amounts = {"rub": (500, RUB), "usd": (160, USD), "eur": (270, EUR), "cny": (60, CNY)}
    expected = {code: (cost, 100 * cost / 990, [source]) for code, (cost, source) in amounts.items()}
    CheckAllocations(view, {"Currencies": expected}, 990)
    CheckReports(monkeypatch, client, view, {"Currencies": {
        "rub": (500, 50.51, [RUB]), "usd": (160, 16.16, [USD]),
        "eur": (270, 27.27, [EUR]), "cny": (60, 6.06, [CNY]),
    }})


@pytest.mark.parametrize("fallback", [False, True])
def test_PureRuble(tmp_path, monkeypatch, fallback):
    """Use one RUB source even when the balance endpoint is its only source."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 1000, 1),), ("rub",))

    if fallback:
        client.RequestPortfolio.return_value["positions"] = []

    view = client.Overview()
    single = (1000, 100, ["GetPositions:rub" if fallback else RUB])
    expected = {"Currencies": {"rub": single}, "Countries": {"RU": single},
                "Assets": {"Ruble": single}, "Sectors": {CASH: single}}
    CheckAllocations(view, expected, 1000)
    CheckReports(monkeypatch, client, view, expected)


def test_NoRubleCash(tmp_path, monkeypatch):
    """Do not invent a RUB cash contribution for a foreign-currency-only account."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 1, 60),))
    view = client.Overview()
    single = (60, 100, [USD])
    expected = {"Currencies": {"usd": single}, "Countries": {"US": single},
                "Assets": {"Currencies": single}, "Sectors": {CASH: single}}
    CheckAllocations(view, expected, 60)
    CheckReports(monkeypatch, client, view, expected)
    assert view["analytics"]["distrByAssets"]["Ruble"]["uniques"] == 0, "Invented a RUB position"


def test_ZeroNav(tmp_path, monkeypatch):
    """Keep weights zero when the snapshot has no value."""

    client = Client(tmp_path, monkeypatch, ())
    client.RequestPortfolio.return_value["expectedYield"] = Amount(-100)
    view = client.Overview(onlyFiles=True, details="analytics")
    assert view["stat"]["portfolioCostRUB"] == 0, "Empty portfolio has nonzero NAV"

    for group, rows in view["analytics"].items():
        if group.startswith("distrBy"):
            assert all(row["percent"] == 0 and not row["sources"] for row in rows.values()), "Invented allocation"


def test_StructuredNoteOutsideLegacyCategories(tmp_path, monkeypatch):
    """Use the broker NAV when legacy categories miss a structured note."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 900, 1),))
    snapshot = client.RequestPortfolio.return_value
    snapshot["totalAmountPortfolio"] = Amount(1000)
    snapshot["totalAmountSp"] = Amount(100)
    snapshot["positions"].append({"figi": "NOTE", "instrumentType": "structured_note",
                                  "quantity": Amount(1), "currentPrice": Amount(100)})
    view = client.Overview(onlyFiles=True, details="analytics")
    assert view["stat"]["portfolioCostRUB"] == 1000, "Dropped an unrepresented category from the denominator"
    assert view["analytics"]["distrByCurrencies"]["rub"]["percent"] == 90, "Rescaled incomplete allocations"
    assert not view["analytics"]["allocationComplete"], "Partial data reported as complete"
    report = Path(client.overviewAnalyticsFile).read_text(encoding="utf-8")
    assert "Incomplete allocation" in report and "90.00%" in report, "The report concealed incomplete attribution"


def test_StableIdentityWithoutFigi(tmp_path, monkeypatch):
    """Resolve the currency by UID without authorizing an unidentified trade."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 1, 60),))
    client.iList["Currencies"]["USD"]["uid"] = "FOREIGN"
    PublishCatalogueFixture(client)
    position = client.RequestPortfolio.return_value["positions"][0]
    del position["figi"]
    position.update(instrumentUid="FOREIGN", positionUid="P1", instrumentType="")
    view = client.Overview()
    row = view["stat"]["Currencies"][0]
    assert (row["currency"], row["availableLots"], row["source"]) == ("usd", 0, "P1")
    assert view["analytics"]["distrByCurrencies"]["usd"]["sources"] == ["P1"]


def test_AmbiguousCurrencies(tmp_path, monkeypatch):
    """Never infer the identity of two indistinguishable balances from response order."""

    client = Client(tmp_path, monkeypatch, OFFSET, ("rub", "usd", "eur"), shares=800)
    positions = client.RequestPortfolio.return_value["positions"]
    positions[1]["figi"], positions[2]["figi"] = "X", "Y"
    view = client.Overview(onlyFiles=True, details="positions")
    unknown = view["analytics"]["distrByCurrencies"]["unknown"]
    assert unknown["sources"] == ["X", "Y"] and unknown["cost"] == 100, "Ambiguous cash was guessed or dropped"
    assert view["stat"]["funds"]["usd"]["freeCostRUB"] is None, "A missing FX rate became executable"
    assert all(row["availableLots"] == 0 for row in view["stat"]["Currencies"]), "Unknown cash enabled trading"


def test_SplitBalance(tmp_path, monkeypatch):
    """Deduct an aggregate reservation once even with two custody rows."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 2, 60), ("usd", USD, 3, 60)), ("usd",))
    client.RequestPositions.return_value["blocked"] = [Amount(1, "usd"), Amount(1, "usd")]
    first, second = client.RequestPortfolio.return_value["positions"]
    first["positionUid"], second["positionUid"] = "A", "B"
    view = client.Overview()
    funds = view["stat"]["funds"]["usd"]
    assert funds == {"total": 5, "free": 3, "totalCostRUB": 300, "freeCostRUB": 180}, "Reservation counted twice"
    assert view["analytics"]["distrByCurrencies"]["usd"]["sources"] == ["A", "B"]
    assert view["analytics"]["allocationComplete"], "Distinct custody rows were treated as duplicate sources"


def test_UnpricedCurrency(tmp_path, monkeypatch):
    """Report unpriced cash without deriving a fictitious rate from the category total."""

    client = Client(tmp_path, monkeypatch, OFFSET, ("usd", "eur"), shares=800)
    del client.RequestPortfolio.return_value["positions"][1]["currentPrice"]
    view = client.Overview(details="positions", onlyFiles=True)
    assert not view["analytics"]["allocationComplete"], "Unpriced cash passed reconciliation"
    assert view["stat"]["funds"]["usd"]["totalCostRUB"] is None, "A missing mark became a zero valuation"
    assert view["stat"]["Currencies"][1]["costRUB"] is None, "A missing price became a marked asset"
    assert view["analytics"]["distrByCurrencies"]["rub"]["percent"] == 90, "A partial portfolio was rescaled"


def test_FallbackIdentifiersMatchCatalogue():
    """Limit the offline identity fallback to evidence in the broker catalogue fixture."""

    from tksbrokerapi._portfolio import _CASH_FIGI_CODES

    catalogue = json.loads(Path(__file__).with_name("InstrumentsDump.json").read_text(encoding="utf-8"))
    observed = {row["figi"]: row["nominal"]["currency"] for row in catalogue["Currencies"].values()}
    assert _CASH_FIGI_CODES.items() <= observed.items(), "An unsupported currency mapping entered the fallback"


@pytest.mark.parametrize("kind", [None, ""])
def test_UntypedSecurity(tmp_path, monkeypatch, kind):
    """Missing type alone does not establish that a holding is cash."""

    client = Client(tmp_path, monkeypatch, OFFSET, shares=800)
    security = client.RequestPortfolio.return_value["positions"][-1]
    security["figi"] = "UNLISTED"

    if kind is None:
        del security["instrumentType"]

    else:
        security["instrumentType"] = kind

    view = client.Overview()
    assert not view["analytics"]["allocationComplete"], "An unclassified security passed reconciliation"
    assert len(view["raw"]["Currencies"]) == len(view["stat"]["Currencies"]) == 3, "A security became cash"
    assert view["analytics"]["distrBySectors"][CASH]["cost"] == 200, "The cash bucket contains untyped exposure"


def test_ForeignDenominator(tmp_path, monkeypatch):
    """Reject a non-RUB broker total rather than combining incompatible currencies."""

    client = Client(tmp_path, monkeypatch, OFFSET, shares=800)
    client.RequestPortfolio.return_value["totalAmountPortfolio"] = Amount(10, "usd")

    with pytest.raises(ValueError, match="totalAmountPortfolio in RUB"):
        client.Overview()


def test_UndefinedStartingCapital(tmp_path, monkeypatch):
    """Keep the supplied percentage visible even when the absolute change cannot be reconstructed."""

    client = Client(tmp_path, monkeypatch, OFFSET, shares=800)
    client.RequestPortfolio.return_value["expectedYield"] = Amount(-100)
    view = client.Overview(details="analytics", onlyFiles=True)
    assert view["stat"]["totalChangesRUB"] is None, "A full loss implies no unique starting capital"
    report = Path(client.overviewAnalyticsFile).read_text(encoding="utf-8")
    assert "n/a (-100.00%)" in report, "The rendered report fabricated the change in RUB"


@pytest.mark.parametrize("change", ["duplicate_figi", "duplicate_position", "different_balances", "conflict", "swapped"])
def test_CashIdentityReconciliation(tmp_path, monkeypatch, change):
    """Distinguish source and currency substitutions even when all RUB amounts still add up."""

    client = Client(tmp_path, monkeypatch, OFFSET, ("rub", "usd", "eur"), shares=800)
    usd, eur = client.RequestPortfolio.return_value["positions"][1:3]

    if change == "duplicate_figi":
        eur["figi"] = USD

    elif change == "duplicate_position":
        usd["positionUid"] = eur["positionUid"] = "DUPLICATE"

    elif change == "different_balances":
        usd["positionUid"] = "A"
        eur.update(positionUid="B", figi=USD)

    elif change == "conflict":
        eur.update(positionUid="B", figi=USD, isoCurrencyName="eur")

    else:
        usd["ticker"], eur["ticker"] = "USD", "EUR"
        usd["figi"], eur["figi"] = EUR, USD

    view = client.Overview(details="analytics", onlyFiles=True)
    analytics = view["analytics"]
    assert sum(row["cost"] for row in analytics["distrByCurrencies"].values()) == 1000, "NAV residual changed"
    assert not analytics["allocationComplete"], "A matching total hid inconsistent cash identities"
    assert "Incomplete allocation" in Path(client.overviewAnalyticsFile).read_text(encoding="utf-8")

    if change in ("conflict", "swapped"):
        row = view["stat"]["Currencies"][2]
        assert row["currency"] == "unknown" and not row["availableLots"], "Conflicting cash became actionable"


@pytest.mark.parametrize("field", ["totalAmountSp", "totalAmountOptions"])
def test_FallbackNavIncludesOtherCategories(tmp_path, monkeypatch, field):
    """Keep the original denominator when standalone subtotals are the only valuation source."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 900, 1),))
    snapshot = client.RequestPortfolio.return_value
    del snapshot["totalAmountPortfolio"]
    snapshot[field] = Amount(100)
    view = client.Overview()
    assert view["stat"]["portfolioCostRUB"] == 1000, "The fallback denominator lost an unrepresented category"
    assert view["analytics"]["distrByCurrencies"]["rub"]["percent"] == 90, "The marked fraction was rescaled"
    assert not view["analytics"]["allocationComplete"], "Partial attribution appeared complete"


@pytest.mark.parametrize("field", ["totalAmountCurrencies", "totalAmountShares", "totalAmountSp"])
def test_ForeignFallbackSubtotal(tmp_path, monkeypatch, field):
    """Reject mixed denominations before summing the fallback NAV."""

    client = Client(tmp_path, monkeypatch, OFFSET, shares=800)
    snapshot = client.RequestPortfolio.return_value
    del snapshot["totalAmountPortfolio"]
    snapshot[field] = Amount(100, "usd")

    with pytest.raises(ValueError, match=f"{field} in RUB"):
        client.Overview()


def test_OffsettingUnsupportedCategories(tmp_path, monkeypatch):
    """Unrepresented categories do not disappear when their net value is zero."""

    client = Client(tmp_path, monkeypatch, OFFSET, shares=800)
    client.RequestPortfolio.return_value.update(totalAmountSp=Amount(100), totalAmountOptions=Amount(-100))
    view = client.Overview()
    assert view["stat"]["portfolioCostRUB"] == 1000, "The known broker NAV was changed"
    assert not view["analytics"]["allocationComplete"], "Two unrepresented positions appeared complete"


def test_MissingCurrencyName(tmp_path, monkeypatch):
    """Use the verified currency code when a catalogue row lacks its display name (#135)."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 2, 80),))
    del client.iList["Currencies"]["USD"]["name"]
    view = client.Overview(show=False)
    row = view["stat"]["Currencies"][0]
    assert (row["name"], row["currency"], row["costRUB"]) == ("USD", "usd", 160)
    assert view["raw"]["currenciesCurrentPrices"]["usd"]["currentPrice"] == 80
    assert view["analytics"]["allocationComplete"], "A missing label changed the allocation"


@pytest.mark.parametrize("quoted", [False, True])
def test_CnyShareValuation(tmp_path, monkeypatch, quoted):
    """Keep a CNY share in the full report even without a separate CNY cash quote (#163)."""

    cash = (("cny", CNY, 1, 10),) if quoted else ()
    client = Client(tmp_path, monkeypatch, cash, shares=200)
    client.iList["Shares"]["S"]["currency"] = "cny"
    client.RequestPortfolio.return_value["positions"][-1]["currentPrice"] = Amount(20, "cny")
    view = client.Overview(show=False)
    row = view["stat"]["Shares"][0]
    assert (row["cost"], row["currency"]) == (20, "cny"), "The native holding changed"
    assert row["costRUB"] == (200 if quoted else None), "The missing rate became a valuation"
    assert view["analytics"]["allocationComplete"] is quoted

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--overview", "--output", "check.md"])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "The full portfolio command failed"
    report = Path("check.md").read_text(encoding="utf-8")
    assert "20.00 cny" in report, "The holding vanished from the report"
    assert ("Incomplete allocation" in report) is not quoted


@pytest.mark.parametrize("fallback", [False, True])
def test_CashAtWirePrecision(tmp_path, monkeypatch, fallback):
    """Keep the one-nano cash balance consistent across legacy fields and the RUB fallback."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 1, 1),))
    snapshot = client.RequestPortfolio.return_value
    money = client.RequestPositions.return_value["money"][0]

    for amount in (snapshot["positions"][0]["quantity"], snapshot["totalAmountCurrencies"],
                   snapshot["totalAmountPortfolio"], money):
        amount["nano"] = 1

    if fallback:
        snapshot["positions"] = []

    report = client.Overview(show=False)
    stat = report["stat"]
    assert stat["funds"]["rub"]["total"] == stat["portfolioCostRUB"] == 1.000000001, "Cash lost a nano unit"
    assert stat["funds"]["rub"]["totalCostRUB"] == stat["availableRUB"] == 1.000000001, "RUB was rounded"
    assert report["analytics"]["allocationComplete"], "Matching one-nano cash failed reconciliation"


@pytest.mark.parametrize("units", [1, 9007199254740993])
@pytest.mark.parametrize("field", ["totalAmountPortfolio", "totalAmountCurrencies", "quantity", "money"])
def test_OneNanoDifference(tmp_path, monkeypatch, units, field):
    """Reject a one-nano difference even where binary floats make both amounts identical."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, units, 1),))
    snapshot = client.RequestPortfolio.return_value

    if field == "quantity":
        amount = snapshot["positions"][0]["quantity"]

    elif field == "money":
        amount = client.RequestPositions.return_value["money"][0]

    else:
        amount = snapshot[field]

    amount["nano"] = 1
    assert not client.Overview(show=False)["analytics"]["allocationComplete"], f"{field} lost a one-nano mismatch"


def test_ExactCashReservation(tmp_path, monkeypatch):
    """Sum reservation rows before projecting a large gross balance to legacy floats."""

    units = 9007199254740993
    client = Client(tmp_path, monkeypatch, (("rub", RUB, units, 1),))
    limits = client.RequestPositions.return_value
    limits["blocked"] = [Amount(units - 1), dict(Amount(0), nano=999999999)]
    view = client.Overview()
    funds = view["stat"]["funds"]["rub"]
    assert funds["free"] == funds["freeCostRUB"] == 1e-9, "Reservation subtraction lost one free nano"
    total = units * 1_000_000_000
    assert view["stat"]["fundsNanos"]["rub"] == {"total": total, "blocked": total - 1, "free": 1}
    assert view["analytics"]["allocationComplete"], "A matching large balance failed reconciliation"


@pytest.mark.parametrize("case", ["split", "fully_reserved", "one_nano_mismatch", "missing", "loading"])
def test_AvailableCashAndGrossCashCanReconcileTogether(tmp_path, monkeypatch, case):
    """Reconcile each denomination before exposing exact free cash or available lots."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 100, 1), ("usd", USD, 2, 80)))
    limits = client.RequestPositions.return_value
    limits.update(
        money=[Amount(20), Amount(70), Amount(2, "usd")],
        blocked=[Amount(3), Amount(7), Amount(1, "usd")],
        limitsLoadingInProgress=False,
    )

    if case == "fully_reserved":
        limits["money"][:2] = [Amount(0)]
        limits["blocked"][:2] = [Amount(100)]

    elif case == "one_nano_mismatch":
        limits["money"][0]["nano"] = 1

    elif case == "missing":
        del limits["money"][:2]

    elif case == "loading":
        limits["limitsLoadingInProgress"] = True

    original_limits = deepcopy(limits)
    report = client.Overview()
    funds = report["stat"]["fundsNanos"]
    ruble = report["stat"]["Currencies"][0]
    reconciled = case in ("split", "fully_reserved")
    free_nanos = {"split": 90_000_000_000, "fully_reserved": 0}.get(case)

    assert funds["rub"]["total"] == 100_000_000_000
    assert funds["rub"]["free"] == free_nanos
    assert ruble["availableLots"] == (90 if case == "split" else 0)
    assert funds["usd"]["free"] == (None if case == "loading" else 1_000_000_000)
    assert report["analytics"]["allocationComplete"] is reconciled
    assert report["stat"]["portfolioCostRUB"] == 260
    assert report["raw"]["positions"] == original_limits and limits == original_limits


def test_CustodyCashWithReservationNeedsAnIndependentGrossAmount(tmp_path, monkeypatch):
    """Withhold free cash when no portfolio holding corroborates the custody buckets."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 100, 1),))
    client.RequestPortfolio.return_value["positions"] = []
    limits = client.RequestPositions.return_value
    limits.update(money=[Amount(90)], blocked=[Amount(10)], limitsLoadingInProgress=False)
    report = client.Overview()

    assert report["raw"]["positions"] == limits
    assert not report["analytics"]["allocationComplete"]
    assert report["stat"]["fundsNanos"].get("rub", {}).get("free") is None


@pytest.mark.parametrize("field", ["portfolio", "position", "quantity", "money", "blocked"])
@pytest.mark.parametrize("alias", ["accountId", "brokerAccountId"])
def test_SplitCashRejectsAnotherAccount(tmp_path, monkeypatch, field, alias):
    """Even a perfect numerical match cannot combine two accounts."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 100, 1),))
    portfolio = client.RequestPortfolio.return_value
    position, = portfolio["positions"]
    custody = client.RequestPositions.return_value
    custody.update(money=[Amount(90)], blocked=[Amount(10)], limitsLoadingInProgress=False)
    evidence = {
        "portfolio": portfolio, "position": position, "quantity": position["quantity"],
        "money": custody["money"][0], "blocked": custody["blocked"][0],
    }
    evidence[field][alias] = "foreign"

    with pytest.raises(broker.UnresolvedOrder):
        client.Overview()


def test_PooledSplitCashKeepsOneReservation(tmp_path, monkeypatch):
    """Keep the currency total while withholding the reservation for each custody pool."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 6, 80), ("usd", USD, 4, 80)))
    first, second = client.RequestPortfolio.return_value["positions"]
    first["positionUid"], second["positionUid"] = "first", "second"
    client.RequestPositions.return_value.update(
        money=[Amount(8, "usd")], blocked=[Amount(2, "usd")], limitsLoadingInProgress=False,
    )
    report = client.Overview()

    assert report["analytics"]["allocationComplete"]
    assert report["stat"]["fundsNanos"]["usd"] == {
        "total": 10_000_000_000, "blocked": 2_000_000_000, "free": 8_000_000_000,
    }
    assert [(row["source"], row["blocked"], row["availableLots"]) for row in report["stat"]["Currencies"]] == [
        ("first", None, 0), ("second", None, 0),
    ]
    client._RefreshInstrumentCatalogue = Mock()
    client.GetUniqueFIGIs = Mock(return_value=[USD])
    client.Trade = Mock()
    client.CloseTrades([USD], portfolio=report)
    client.Trade.assert_not_called()


def test_NativeCashAndConvertedValuation(tmp_path, monkeypatch):
    """Distinguish a rounded FX valuation from a mismatch in the original denomination."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 1, 60),), mixed=True)
    snapshot = client.RequestPortfolio.return_value
    snapshot["totalAmountPortfolio"]["nano"] = 1
    snapshot["totalAmountCurrencies"]["nano"] = 1
    assert client.Overview()["analytics"]["allocationComplete"], "A derived valuation used native cash precision"

    client.RequestPositions.return_value["money"][0]["nano"] = 1
    assert not client.Overview()["analytics"]["allocationComplete"], "An inconsistent USD balance passed"


@pytest.mark.parametrize("partial", ["loading", "blocked", "missing_blocked", "money", "nav", "quantity"])
def test_PartialCashEvidence(tmp_path, monkeypatch, partial):
    """Do not certify partial cash data or invent available lots when reservations are unknown."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 10, 1),))
    snapshot = client.RequestPortfolio.return_value
    limits = client.RequestPositions.return_value

    if partial == "loading":
        limits["limitsLoadingInProgress"] = True

    elif partial == "blocked":
        limits["blocked"] = [{"currency": "rub", "units": "8"}]

    elif partial == "missing_blocked":
        del limits["blocked"]

    elif partial == "money":
        del limits["money"][0]["nano"]

    elif partial == "quantity":
        del snapshot["positions"][0]["quantity"]["nano"]

    else:
        del snapshot["totalAmountPortfolio"]["nano"]

    view = client.Overview()
    assert not view["analytics"]["allocationComplete"], f"Incomplete {partial} evidence passed"

    if partial in ("blocked", "loading", "missing_blocked"):
        assert view["stat"]["funds"]["rub"]["free"] is None, "Missing reservations became free cash"
        assert view["stat"]["fundsNanos"]["rub"]["blocked"] is None, "Missing reservations became zero"
        assert not view["stat"]["Currencies"][0]["availableLots"], "Unknown reservations enabled trading"


def test_SplitCashAtWirePrecision(tmp_path, monkeypatch):
    """Two signed custody rows must reconcile before converting the sum to a float."""

    units = 9007199254740993
    client = Client(tmp_path, monkeypatch, (("rub", RUB, units, 1), ("rub", RUB, -units, 1)))
    snapshot = client.RequestPortfolio.return_value
    first, second = snapshot["positions"]
    first["positionUid"], second["positionUid"] = "A", "B"
    first["quantity"]["nano"] = 3
    snapshot["totalAmountPortfolio"]["nano"] = snapshot["totalAmountCurrencies"]["nano"] = 3
    client.RequestPositions.return_value["money"] = [dict(Amount(0), nano=3)]
    report = client.Overview()
    assert report["analytics"]["allocationComplete"], "Signed custody evidence was compared as floats"
    assert report["stat"]["funds"]["rub"]["total"] == report["stat"]["portfolioCostRUB"] == 3e-9
    assert report["analytics"]["distrByAssets"]["Ruble"]["cost"] == 3e-9, "Custody aggregation lost native cash"


@pytest.mark.parametrize("subtotal", [
    {"units": "1"}, {"units": "1", "nano": -1}, {"units": "0", "nano": 1_000_000_000},
    {"units": "9223372036854775808", "nano": 0}, {"units": True, "nano": 0},
])
def test_InvalidWireSubtotal(tmp_path, monkeypatch, subtotal):
    """Reject missing or impossible components of the required currency subtotal."""

    client = Client(tmp_path, monkeypatch, (("rub", RUB, 1, 1),))
    client.RequestPortfolio.return_value["totalAmountCurrencies"] = subtotal

    with pytest.raises(ValueError, match="complete totalAmountCurrencies"):
        client.Overview()


@pytest.mark.parametrize("lot", [1, 10])
@pytest.mark.parametrize("reservation", ["cash", "lots"])
def test_CashLotFloorBeforeFloatRounding(tmp_path, monkeypatch, lot, reservation):
    """One reserved nano below an integral lot boundary must survive a legacy close."""

    units = 100_000_000
    client = Client(tmp_path, monkeypatch, (("usd", USD, units, 60),))
    client.iList["Currencies"]["USD"]["lot"] = lot
    tiny = dict(Amount(0, "usd"), nano=1)

    if reservation == "cash":
        client.RequestPositions.return_value["blocked"] = [tiny]

    else:
        client.RequestPortfolio.return_value["positions"][0]["blockedLots"] = tiny

    view = client.Overview()
    expected = units // lot - 1
    assert view["stat"]["Currencies"][0]["availableLots"] == expected, "A reserved fraction rounded into a whole lot"

    # Isolate the consumer from catalogue refresh and replace the only submission boundary.
    client._RefreshInstrumentCatalogue = Mock()
    client.GetUniqueFIGIs = Mock(return_value=[USD])
    client.Trade = Mock()
    client.CloseTrades([USD], portfolio=view)
    client.Trade.assert_called_once_with(operation="Sell", lots=expected)


@pytest.mark.parametrize("blocked", [
    [Amount(2, "usd ")], [Amount(2, "u\u017fd")], [Amount(2, True)], [Amount(-1, "usd"), Amount(2, "usd")], [None], None,
])
def test_InvalidReservationIdentity(tmp_path, monkeypatch, blocked):
    """An unreadable currency must never turn a reservation into a confirmed zero."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 10, 60),))
    client.RequestPositions.return_value["blocked"] = blocked
    view = client.Overview()
    assert not view["analytics"]["allocationComplete"], "An ambiguous reservation passed reconciliation"
    assert view["stat"]["fundsNanos"]["usd"]["blocked"] is None, "A missing identity became zero blocked"
    assert view["stat"]["funds"]["usd"]["free"] is None, "Unverified USD became free cash"
    assert view["stat"]["Currencies"][0]["availableLots"] == 0, "Missing evidence enabled a close"


def test_SeparateSecurityAndCurrencyKeys(tmp_path, monkeypatch):
    """An unrelated security ID must never lower a cash reservation."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 10, 60),))
    limits = client.RequestPositions.return_value
    limits["blocked"] = [Amount(8, "USD")]
    limits["securities"] = [{"figi": "usd", "blocked": 1}]
    row = client.Overview()["stat"]["Currencies"][0]
    assert (row["blocked"], row["availableLots"]) == (8, 2), "A security replaced the USD reservation"


@pytest.mark.parametrize("change", ["duplicate", "mismatch"])
def test_DisputedCashCannotFundAnotherAction(tmp_path, monkeypatch, change):
    """Suppress available funds and lots without dropping the evidence behind the conflict."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 10, 60),))
    snapshot = client.RequestPortfolio.return_value
    limits = client.RequestPositions.return_value
    limits["blocked"] = [Amount(1, "usd")]

    if change == "duplicate":
        snapshot["positions"].append(deepcopy(snapshot["positions"][0]))
        snapshot["totalAmountPortfolio"] = snapshot["totalAmountCurrencies"] = Amount(1200)
        limits["money"] = [Amount(20, "usd")]

    else:
        limits["money"] = [Amount(7, "usd")]

    view = client.Overview()
    stat = view["stat"]
    assert not view["analytics"]["allocationComplete"], "Disputed evidence reconciled"
    assert len(stat["Currencies"]) == len(snapshot["positions"]), "A conflicting row disappeared"
    assert all(row["availableLots"] == 0 for row in stat["Currencies"]), "Disputed currency authorized a close"
    assert stat["fundsNanos"]["usd"]["free"] is None, "The exact balance masked a conflicting identity"
    assert stat["funds"]["usd"]["freeCostRUB"] is None, "Disputed funds entered a converted free balance"


@pytest.mark.parametrize("mark", [{"currency": "rub"}, {"currency": "rub", "units": "60"}, None, "invalid"])
def test_PreserveUnpricedCashIdentity(tmp_path, monkeypatch, mark):
    """Keep typed currency positions and reservations without inventing a partial FX price."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 10, 60),))
    client.RequestPortfolio.return_value["positions"][0]["currentPrice"] = mark
    client.RequestPositions.return_value["blocked"] = [Amount(2, "usd")]
    view = client.Overview(details="positions", onlyFiles=True)
    row = view["stat"]["Currencies"][0]
    actual = row["source"], row["currency"], row["volume"], row["blocked"]
    assert actual == (USD, "usd", 10, 2), "Missing prices changed native USD holdings"
    assert row["currentPrice"] is None and row["costRUB"] is None, "A partial quote was used to value cash"
    assert view["stat"]["funds"]["usd"]["freeCostRUB"] is None, "An incomplete quote funded another action"
    assert not view["analytics"]["allocationComplete"], "An unpriced position appeared fully reconciled"


@pytest.mark.parametrize(("units", "lot", "lots", "nano", "expected"), [
    (10, 1, -10, 0, 0), (-10, 1, 10, 0, 0), (10, 1, 9, 0, 0), (10, 1, 11, 0, 0),
    (100_000_000, 1, 100_000_000, 1, 0), (15, 10, 1, 500_000_000, 1), (-15, 10, -1, -500_000_000, 1),
])
def test_CashLotEvidenceBeforeClose(tmp_path, monkeypatch, units, lot, lots, nano, expected):
    """Require signed native units to match reported lots before allowing a whole-lot close."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, units, 60),))
    client.iList["Currencies"]["USD"]["lot"] = lot
    row = client.RequestPortfolio.return_value["positions"][0]
    row["quantityLots"] = {"units": str(lots), "nano": nano}
    view = client.Overview()
    cash = view["stat"]["Currencies"][0]
    client._RefreshInstrumentCatalogue = Mock()
    client.GetUniqueFIGIs = Mock(return_value=[USD])
    client.Trade = Mock()
    client.CloseTrades([USD], portfolio=view)

    if expected:
        assert view["analytics"]["allocationComplete"], "Matching fractional lots failed reconciliation"
        client.Trade.assert_called_once_with(operation="Sell" if units > 0 else "Buy", lots=expected)

    else:
        client.Trade.assert_not_called()
        assert not view["analytics"]["allocationComplete"], "Conflicting cash was marked complete"
        assert view["stat"]["funds"]["usd"]["free"] is None, "Conflicting cash became spendable"

    assert cash["availableLots"] == expected, "Reported lots contradicted the native holding"
    assert cash["direction"] == ("Long" if units > 0 else "Short"), "Inconsistent lots reversed the holding"


@pytest.mark.parametrize(("units", "lots", "consistent"), [(10, -1, False), (-10, 1, False), (10, 1, True), (-10, -1, True)])
def test_CashLotSignWithoutMetadata(tmp_path, monkeypatch, units, lots, consistent):
    """Check signs without assuming a lot size for cash missing from the catalogue."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, units, 60),), missing=("usd",))
    client.RequestPortfolio.return_value["positions"][0]["quantityLots"] = {"units": str(lots), "nano": 0}
    view = client.Overview()
    cash = view["stat"]["Currencies"][0]
    assert not cash["metadataResolved"] and cash["availableLots"] == 0, "Unknown terms permitted a close"
    assert cash["volume"] == units and cash["direction"] == ("Long" if units > 0 else "Short"), "Cash direction changed"
    assert view["analytics"]["allocationComplete"] is consistent, "A missing lot size changed the sign check"
    assert view["stat"]["funds"]["usd"]["free"] == (units if consistent else None), "Unexpected spendable cash"
    assert view["stat"]["fundsNanos"]["usd"]["free"] == (units * 1_000_000_000 if consistent else None)

    if consistent:
        assert cash["lots"] == lots, "A fallback lot size replaced the reported lot count"

    client.GetUniqueFIGIs = Mock(return_value=[USD])
    client.Trade = Mock()
    client.CloseTrades([USD], portfolio=view)
    client.Trade.assert_not_called()


@pytest.mark.parametrize("field", ["totalAmountPortfolio", "totalAmountCurrencies", "totalAmountShares"])
def test_MixedHeaderPrecision(tmp_path, monkeypatch, field):
    """Distinguish a mixed-account header mismatch from rounding an individual FX mark."""

    client = Client(tmp_path, monkeypatch, MIXED, ("usd", "eur"), shares=3400, mixed=True)
    snapshot = client.RequestPortfolio.return_value
    snapshot[field]["nano"] = 1
    assert not client.Overview()["analytics"]["allocationComplete"], f"{field} differs by a single nano"

    other = "totalAmountCurrencies" if field == "totalAmountPortfolio" else "totalAmountPortfolio"
    snapshot[other]["nano"] = 1
    assert client.Overview()["analytics"]["allocationComplete"], "A matching header was compared to rounded marks"


@pytest.mark.parametrize("field", ["totalAmountOptions", "totalAmountFutures", "totalAmountSp", "totalAmountOther"])
def test_ExcludeNonSpotHeaders(tmp_path, monkeypatch, field):
    """Never use the spot identity for unknown or derivative exposures and partial observations."""

    from tksbrokerapi._portfolio import _SpotHeaderTotal

    client = Client(tmp_path, monkeypatch, MIXED, shares=3400, mixed=True)
    headers = client.RequestPortfolio.return_value
    assert _SpotHeaderTotal(headers) == 10_000_000_000_000
    assert _SpotHeaderTotal(headers | {field: Amount(1)}) is None, "A non-spot category entered a spot check"
    del headers["totalAmountBonds"]["nano"]
    assert _SpotHeaderTotal(headers) is None, "A partial subtotal became zero"


@pytest.mark.parametrize("lot", [None, 0, False, True, -1, 1.5, "1"])
def test_CashIdentityWithoutValidLot(tmp_path, monkeypatch, lot):
    """A known currency and country do not establish its trading lot size."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 10, 60),))
    client._RefreshInstrumentCatalogue = Mock()
    entry = client.iList["Currencies"]["USD"]

    if lot is None:
        del entry["lot"]

    else:
        entry["lot"] = lot

    client.RequestPositions.return_value["blocked"] = [Amount(2, "usd")]
    view = client.Overview()
    row = view["stat"]["Currencies"][0]
    assert row["metadataResolved"] and row["countryCode"] == "US", "The catalogue identity was lost"
    assert row["lotSize"] is None and row["availableLots"] == 0, "A display default enabled a close"
    assert view["stat"]["funds"]["usd"]["free"] == 8, "Missing lot information erased native cash"
    assert view["analytics"]["allocationComplete"], "A missing lot size changed the valuation"
    client.GetUniqueFIGIs = Mock(return_value=[USD])
    client.Trade = Mock()
    client.CloseTrades([USD], portfolio=view)
    client.Trade.assert_not_called()


@pytest.mark.parametrize("details", ["positions", "full"])
@pytest.mark.parametrize(("ticker", "figi"), [
    ("EUR_RUB__TOM_CETS", EUR), ("EUR", "LONG-FIGI-01234567890123456789"), ("EUR", EUR), ("", ""),
])
def test_PositionColumns(tmp_path, monkeypatch, details, ticker, figi):
    """Keep Markdown delimiters aligned and preserve the complete identifier in rendered reports."""

    cash = tuple((code, figi if code == "eur" else source, units, rate) for code, source, units, rate in MIXED)
    client = Client(tmp_path, monkeypatch, cash if ticker else (), shares=3400)
    client.useHTMLReports = True

    if ticker:
        row = client.iList["Currencies"].pop("EUR")
        client.iList["Currencies"][ticker] = dict(row, ticker=ticker)
        PublishCatalogueFixture(client)
        client.RequestPositions.return_value["blocked"] = [Amount(1, "usd")]
        client.RequestPortfolio.return_value["positions"][2].update(
            averagePositionPriceFifo=Amount(40), expectedYield=Amount(1, "eur"),
        )

    client.Overview(details=details, onlyFiles=True)
    path = Path(client.overviewPositionsFile if details == "positions" else client.overviewFile)
    section = path.read_text(encoding="utf-8").split("Open positions\n", 1)[1].strip()
    lines = section.split("\n\n", 1)[0].splitlines()
    label = f"{ticker} [{figi}]" if ticker else "💵 **Currencies:** no trades"
    assert any(label in line for line in lines[2:]), "Missing position or empty group"

    # Each group icon occupies two display columns in a monospace terminal.
    icons = str.maketrans({icon: "  " for icon in "💵📃🧾🏦⏳"})
    expected = [match.start() for match in re.finditer(r"\|", lines[0])]
    assert len(expected) == 8 and expected[1] == max(27, len(label.translate(icons))) + 3

    for line in lines[1:]:
        assert [match.start() for match in re.finditer(r"\|", line.translate(icons))] == expected, line

    html = ElementTree.parse(path.with_suffix(".html"))
    table = next(item for item in html.iter("table") if item.findtext("thead/tr/th") == "Ticker [FIGI]")
    rows = table.findall("tbody/tr")
    assert len(rows) == len(lines) - 2 and all(len(row) == 7 for row in rows)
    values = {"".join(row[0].itertext()): [cell.text for cell in row[1:]] for row in rows}
    assert "S [S]" in values and values["S [S]"][3] == "n/a", "Missing share or unknown average price"

    if ticker:
        assert values[label][-1] == "+1.00 eur (+2.50%)", "Lost the identifier or signed profit"
        assert values[f"USD [{USD}]"][0] == "1.00 (1.00) usd", "Lost the blocked balance"


def _ActiveOrderReports() -> tuple[str, str]:
    """Read the rendered Markdown and HTML report contents without measuring stylesheet percentages."""

    page = ElementTree.parse("overview-orders.html")
    body = page.find("body/main")
    assert body is not None, "Missing order report"

    return Path("overview-orders.md").read_text(encoding="utf-8"), " ".join(body.itertext())


@pytest.mark.parametrize(("kind", "label"), [
    ("ORDER_TYPE_BESTPRICE", "Best price"),
    ("ORDER_TYPE_FUTURE", "ORDER_TYPE_FUTURE"),
    ("ORDER_TYPE_BAD|FIELD", "Unknown"),
    ("ORDER_TYPE_LIMIT", "Limit"),
    ("ORDER_TYPE_MARKET", "Market"),
])
def test_ActiveOrderTypesAcrossReports(tmp_path, monkeypatch, kind, label):
    """Keep the native type and initial price without reclassifying every active order as a limit."""

    client = Client(tmp_path, monkeypatch, (), shares=100)
    client.GetCurrentPrices = Mock(return_value={"buy": [{"price": 102}], "sell": [{"price": 99}], "closePrice": None})
    order = {
        "figi": "S", "orderId": "active", "direction": "ORDER_DIRECTION_BUY", "orderType": kind,
        "lotsRequested": "3", "lotsExecuted": "1", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
        "orderDate": "2026-01-01T10:00:00Z", "initialSecurityPrice": Amount(100), "currency": "rub",
    }
    original = deepcopy(order)
    client.RequestPendingOrders = Mock(return_value=[order])
    client.useHTMLReports = True
    view = client.Overview(details="orders", onlyFiles=True)
    row, = view["stat"]["orders"]
    assert row["type"] == label and row["orderID"] == "active", "The order type or identity changed"
    assert (row["targetPrice"], row["baseCurrencyName"], row["percentChanges"]) == (100, "rub", 2)
    assert view["raw"]["orders"] == [original] and original == order, "Reporting changed the native order"

    for report in _ActiveOrderReports():
        assert label in report and "100.00 rub" in report and "102.00 rub (+2.00%)" in report
        assert "pending limit-orders" not in report, "The heading classified all orders as limit orders"
        assert "ORDER_TYPE_BAD|FIELD" not in report, "Invalid wire text split a report cell"


@pytest.mark.parametrize(("side", "quote", "initial", "expected"), [
    ("BUY", 10_000, 10_001, ["0.00001 rub (-0.01%)", "0.000010001 rub"]),
    ("BUY", 1, 1, ["0.000000001 rub (0.00%)", "0.000000001 rub"]),
    ("SELL", 10_001, 10_001, ["0.000010001 rub (0.00%)", "0.000010001 rub"]),
])
def test_ActiveOrderSmallPricesAcrossReports(tmp_path, monkeypatch, side, quote, initial, expected):
    """Keep distinct small prices in their own columns without a second quote lookup."""

    client = Client(tmp_path, monkeypatch, (), shares=100)
    sent = []

    def Book(url, **kwargs):
        sent.append(json.loads(client.body))
        return {
            "figi": "S",
            "asks": [{"price": {"units": "0", "nano": quote if side == "BUY" else 11_000}, "quantity": "2"}],
            "bids": [{"price": {"units": "0", "nano": quote}, "quantity": "1"}] if side == "SELL" else [],
        }

    client.SendAPIRequest = Mock(side_effect=Book)
    client.RequestPendingOrders = Mock(return_value=[{
        "figi": "S", "orderId": "active", "direction": "ORDER_DIRECTION_" + side, "orderType": "ORDER_TYPE_LIMIT",
        "lotsRequested": "1", "lotsExecuted": "0", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
        "initialSecurityPrice": dict(Amount(0), nano=initial), "currency": "rub",
    }])
    client.useHTMLReports = True
    order, = client.Overview(details="orders", onlyFiles=True)["stat"]["orders"]
    markdown = Path("overview-orders.md").read_text(encoding="utf-8")
    line = next(line for line in markdown.splitlines() if "| active " in line)
    cells = [cell.strip() for cell in line.split("|")[1:-1]]
    row, = ElementTree.parse("overview-orders.html").findall("body/main/table/tbody/tr")
    assert order["currentPrice"] == quote / 1_000_000_000, "The order book lost nanounits before rendering"
    assert cells[3:5] == expected, "Markdown lost the difference of one nanounit"
    assert [cell.text for cell in row[3:5]] == expected, "HTML lost the difference of one nanounit"
    client.RequestPendingOrders.assert_called_once_with()
    client.SendAPIRequest.assert_called_once_with(
        client.server + "/tinkoff.public.invest.api.contract.v1.MarketDataService/GetOrderBook", reqType="POST",
    )
    request, = sent
    assert request["instrumentId"] == "S", "Looked up the wrong instrument"


def test_ActiveCurrencyOrderWithUnverifiedScale(tmp_path, monkeypatch):
    """A matching settlement currency cannot establish the nominal scale of a currency pair."""

    client = Client(tmp_path, monkeypatch, ())
    client.iList["Currencies"]["JPY"] = {
        "figi": "J", "ticker": "JPY", "currency": "rub", "type": "Currencies", "lot": 1, "nominal": Amount(100, "jpy"),
    }
    PublishCatalogueFixture(client)
    client.GetCurrentPrices = Mock(return_value={"buy": [{"price": 55}], "sell": [], "closePrice": None})
    client.RequestPendingOrders = Mock(return_value=[{
        "figi": "J", "orderId": "currency", "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
        "lotsRequested": "1", "lotsExecuted": "0", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
        "initialSecurityPrice": dict(Amount(0), nano=550_000_000), "currency": "rub",
    }])
    order, = client.Overview(details="orders", onlyFiles=True)["stat"]["orders"]
    assert order["percentChanges"] is None, "A currency scale difference became a percentage"
    report = Path("overview-orders.md").read_text(encoding="utf-8")
    assert "55.00 (unit unverified)" in report and "9900.00%" not in report, "The raw quote lost its scale caveat"


@pytest.mark.parametrize(("section", "initial"), [("Bonds", 97.5), ("Futures", 780)])
def test_ActiveOrderPointQuotes(tmp_path, monkeypatch, section, initial):
    """Keep order-state and book units explicit even when the currency fields agree."""

    client = Client(tmp_path, monkeypatch, ())
    client.iList[section]["X"] = {"figi": "X", "ticker": "X", "type": section, "currency": "rub", "lot": 1}
    PublishCatalogueFixture(client)
    client.GetCurrentPrices = Mock(return_value={"buy": [{"price": 98}], "sell": [{"price": 97.5}], "closePrice": None})
    client.RequestPendingOrders = Mock(return_value=[{
        "figi": "X", "orderId": "active", "direction": "ORDER_DIRECTION_SELL", "orderType": "ORDER_TYPE_LIMIT",
        "lotsRequested": "1", "lotsExecuted": "0", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
        "initialSecurityPrice": dict(Amount(97), nano=500_000_000) if section == "Bonds" else Amount(780),
        "currency": "rub",
    }])
    client.useHTMLReports = True
    row, = client.Overview(details="orders", onlyFiles=True)["stat"]["orders"]
    assert row["percentChanges"] is None, "A point quote became a cash comparison"
    assert row["currentPrice"] == 97.5 and row["currentPriceUnit"] == "points", "Expected the bid in points"
    assert row["targetPrice"] == initial and row["initialPriceUnit"] is None, "A unit was inferred from the currency"
    assert row["baseCurrencyName"] == "rub", "The provider's original currency field disappeared"

    for report in _ActiveOrderReports():
        assert "97.50 points" in report and f"{initial:.2f} (unit unverified)" in report
        assert "97.50 rub" not in report and not re.search(r"[0-9]%", report)


def test_BestPriceOrderWithoutOptionalFields(tmp_path, monkeypatch):
    """Keep the order and its outstanding lots when neither an initial price nor a quote is available."""

    client = Client(tmp_path, monkeypatch, (), shares=100)
    client.GetCurrentPrices = Mock(return_value={"buy": [], "sell": [], "closePrice": None})
    client.RequestPendingOrders = Mock(return_value=[{
        "figi": "S", "orderId": "active", "direction": "ORDER_DIRECTION_SELL", "orderType": "ORDER_TYPE_BESTPRICE",
        "lotsRequested": "1", "lotsExecuted": "0", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
    }])
    view = client.Overview(details="orders", onlyFiles=True)
    row, = view["stat"]["orders"]
    assert (row["type"], row["orderID"], row["date"]) == ("Best price", "active", "N/A")
    assert row["targetPrice"] is None and row["percentChanges"] is None and row["currency"] is None
    assert view["stat"]["Shares"][0]["availableLots"] == 0, "Display fallback discarded a pending sell"
    assert "Best price" in Path("overview-orders.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("price", [
    {}, {"initialSecurityPrice": None}, {"initialSecurityPrice": {}},
    {"initialSecurityPrice": {"units": "8", "currency": "rub"}},
    {"initialSecurityPrice": {"nano": 0, "currency": "rub"}},
    {"initialSecurityPrice": {"units": "8", "nano": 0}}, {"initialSecurityPrice": Amount(0)},
])
def test_ActiveOrderWithoutComparablePrice(tmp_path, monkeypatch, price):
    """Expose an unavailable initial price separately from an explicit zero and suppress unsupported percentages."""

    client = Client(tmp_path, monkeypatch, (), shares=100)
    client.GetCurrentPrices = Mock(return_value={"buy": [{"price": 102}], "sell": [{"price": 102}], "closePrice": None})
    client.RequestPendingOrders = Mock(return_value=[{
        "figi": "S", "orderId": "active", "direction": "ORDER_DIRECTION_BUY", "orderType": "ORDER_TYPE_LIMIT",
        "lotsRequested": "3", "lotsExecuted": "0", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
        "orderDate": "2026-01-01T10:00:00Z", "currency": "rub", **price,
    }])
    client.useHTMLReports = True
    row, = client.Overview(details="orders", onlyFiles=True)["stat"]["orders"]
    zero = price.get("initialSecurityPrice") == Amount(0)
    assert row["targetPrice"] == (0 if zero else None), "The initial price became a fabricated zero"
    assert row["baseCurrencyName"] == ("rub" if zero else None), "A missing money value acquired a currency"
    assert row["percentChanges"] is None, "An unavailable comparison was reported as an exact match"

    for report in _ActiveOrderReports():
        assert "102.00 rub" in report and "0.00%" not in report
        assert ("0.00 rub" if zero else "N/A") in report, "The report lost the initial price status"


def _BondStopClient(tmp_path, monkeypatch):
    """Provide one book and a stop reported in cash, with a different original face amount."""

    client = Client(tmp_path, monkeypatch, ())
    client.iList["Bonds"]["B"] = {
        "figi": "B", "ticker": "B", "currency": "rub", "type": "Bonds", "lot": 5,
        "nominal": Amount(800), "initialNominal": Amount(1000), "aciValue": Amount(3),
    }
    PublishCatalogueFixture(client)
    client.GetCurrentPrices = Mock(return_value={
        "buy": [{"price": 97.5}], "sell": [{"price": 96.525}], "closePrice": None,
    })
    client.RequestStopOrders = Mock(return_value=[{
        "figi": "B", "stopOrderId": "stop", "direction": "STOP_ORDER_DIRECTION_BUY",
        "orderType": "STOP_ORDER_TYPE_STOP_LIMIT", "createDate": "2026-01-01T00:00:00Z",
        "stopPrice": Amount(780), "price": Amount(781), "currency": "rub", "lotsRequested": "3",
    }])

    return client


def test_BondStopCashAcrossReports(tmp_path, monkeypatch, capsys):
    """Use asks to buy, bids to sell and current nominal once per bond without interest or lots."""

    client = _BondStopClient(tmp_path, monkeypatch)
    orders = client.RequestStopOrders.return_value
    orders.append(dict(orders[0], stopOrderId="second", direction="STOP_ORDER_DIRECTION_SELL"))
    raw = deepcopy(orders)
    buy, sell = client.Overview(details="orders")["stat"]["stopOrders"]
    assert (buy["currentPrice"], buy["targetPrice"], buy["limitPrice"]) == (780, 780, 781)
    assert buy["percentChanges"] == 0, "A stop at the ask must have zero difference"
    assert (sell["currentPrice"], sell["percentChanges"]) == (772.2, -1), "Wrong side or cash unit"
    client.GetCurrentPrices.assert_called_once_with(show=False)

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--overview-orders", "--html", "--output", "stop.md"])
    # The account report goes to the command console independently of diagnostic logging.
    monkeypatch.setattr(broker.uLog.streamHandler, "stream", sys.stdout)

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "Orders CLI failed"
    for report in (
        capsys.readouterr().out,
        Path("stop.md").read_text(encoding="utf-8"),
        " ".join(ElementTree.parse("stop.html").getroot().itertext()),
    ):
        assert "780.00 rub (0.00%)" in report and "772.20 rub (-1.00%)" in report

    assert orders == raw, "Reporting changed stop terms"


@pytest.mark.parametrize("defect", ["book", "nominal", "zero", "currency", "target", "direction"])
def test_BondStopUnavailable(tmp_path, monkeypatch, defect):
    """Keep the original stop when a matching cash comparison is unavailable."""

    client = _BondStopClient(tmp_path, monkeypatch)
    bond = client.iList["Bonds"]["B"]
    order = client.RequestStopOrders.return_value[0]

    if defect == "book":
        client.GetCurrentPrices.return_value["buy"] = []
    elif defect == "nominal":
        del bond["nominal"]
    elif defect == "zero":
        bond["nominal"] = Amount(0)
    elif defect == "currency":
        bond["nominal"] = Amount(800, "usd")
    elif defect == "target":
        order["stopPrice"] = Amount(780, "usd")
    else:
        order["direction"] = "STOP_ORDER_DIRECTION_UNSPECIFIED"

    row = client.Overview(details="orders", onlyFiles=True)["stat"]["stopOrders"][0]
    assert row["targetPrice"] == 780 and row["currentPrice"] == "N/A"
    assert row["percentChanges"] is None, "A missing comparison cannot imply a match"
    assert "N/A" in Path(client.overviewOrdersFile).read_text(encoding="utf-8")


@pytest.mark.parametrize("profit", [-10, 0, 10])
def test_FuturesProfitIndependentOfRendering(tmp_path, monkeypatch, profit):
    """A broker cash mark and a contract price cannot establish a return on committed capital."""

    client = Client(tmp_path, monkeypatch, ())
    client.iList["Futures"]["F"] = {
        "figi": "F", "ticker": "F", "currency": "rub", "type": "Futures", "lot": 1, "step": 1,
    }
    PublishCatalogueFixture(client)
    client.RequestPortfolio.return_value.update(
        totalAmountFutures=Amount(200), totalAmountPortfolio=Amount(200),
        positions=[{
            "figi": "F", "instrumentType": "futures", "quantity": Amount(2), "currentPrice": Amount(100),
            "averagePositionPriceFifo": Amount(90), "expectedYield": {"units": str(profit), "nano": 0},
        }],
    )
    row = client.Overview()["stat"]["Futures"][0]
    assert row["profit"] == profit and row["percentProfit"] is None

    for detail, file in (("positions", client.overviewPositionsFile), ("full", client.overviewFile)):
        exported = client.Overview(onlyFiles=True, details=detail)["stat"]["Futures"][0]
        assert exported == row, "Rendering modified portfolio statistics"
        assert f"{profit:.2f} rub (n/a)" in Path(file).read_text(encoding="utf-8")


def test_FxWireProductsAndReservations(tmp_path, monkeypatch):
    """Keep sub-micro marks and one booked reservation through the legacy float boundary."""

    client = Client(tmp_path, monkeypatch, (("usd", USD, 3, 1),))
    position = client.RequestPortfolio.return_value["positions"][0]
    position["currentPrice"]["nano"] = 123_456_789
    client.RequestPositions.return_value["blocked"] = [Amount(1, "usd")]
    view = client.Overview()
    assert view["stat"]["funds"]["usd"]["totalCostRUB"] == 3.370370367
    assert view["stat"]["funds"]["usd"]["freeCostRUB"] == 2.246913578
    assert view["analytics"]["distrByCurrencies"]["usd"]["cost"] == 3.370370367
