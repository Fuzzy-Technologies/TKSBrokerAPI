"""Exercise catalogue ownership, recovery and trade sizing without a broker."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier, Event
from time import time
from unittest.mock import Mock

import pytest

from instrument_cache_fixtures import WriteCatalogueCache

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import instrument_cache as cache_module


def Catalogue(lot=100_000):
    """Keep the identity stable across two synthetic trading terms."""

    return {
        **{section: {} for section in broker.TKS_INSTRUMENTS},
        "Shares": {"DEMO": {"ticker": "DEMO", "figi": "TEST-FIGI", "uid": "TEST-UID", "isin": "TEST-ISIN",
                            "type": "Shares", "currency": "rub", "lot": lot, "step": 0.01}},
    }


def Store(path, data, modified=None):
    """Create a current-format JSON fixture with an optional UTC timestamp."""

    WriteCatalogueCache(path, data)

    if modified is not None:
        os.utime(path, (modified, modified))


def NewClient(path, **kwargs):
    """Use a locally isolated sandbox catalogue and fabricated credentials."""

    return broker.TinkoffBrokerServer(token="test-token", accountId="test-account", sandbox=True,
                                      defaultCache=str(path), **kwargs)


@pytest.mark.parametrize(("initial", "fail"), [
    ("missing", False),  # Cold workers share one catalogue request.
    ("stale", False),  # Stale workers recheck the first owner's publication.
    ("forced", False),  # Concurrent useCache=False starts share a replacement.
    ("missing", True),  # Waiting workers share the active failure cooldown.
])
def test_ConcurrentConstruction(tmp_path, monkeypatch, initial, fail):
    """Synchronize competing builders before their native lock acquisition."""

    path = tmp_path / "catalog.json"

    if initial != "missing":
        Store(path, Catalogue(1_000_000), time() - 172_800 if initial == "stale" else None)

    workers = 4
    gate = Barrier(workers)
    lock = cache_module.InstrumentCache._Lock
    listing = Mock(side_effect=RuntimeError("fixture unavailable") if fail else None, return_value=Catalogue())
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Listing", listing)

    @contextmanager
    def SynchronizedLock(cache):
        """Require every worker to observe the same starting revision."""

        gate.wait(timeout=5)

        with lock(cache) as owned:
            yield owned

    monkeypatch.setattr(cache_module.InstrumentCache, "_Lock", SynchronizedLock)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        jobs = [executor.submit(NewClient, path, useCache=initial != "forced") for _ in range(workers)]

        for job in jobs:
            if fail:
                with pytest.raises(RuntimeError, match="fixture unavailable|failed or was interrupted"):
                    job.result(timeout=10)

            else:
                assert job.result(timeout=10).iList["Shares"] == Catalogue()["Shares"], "A worker retained obsolete terms"

    assert listing.call_count == 1, "Concurrent builders issued duplicate catalogue refreshes"

    if fail:
        assert not path.exists(), "Failed fetch published a cache"

    else:
        assert json.loads(path.read_text(encoding="utf-8"))["catalogue"]["Shares"] == Catalogue()["Shares"], "Cache differs from its readers"


@pytest.mark.parametrize("damaged", [
    b'{"Shares":',  # An interrupted write left truncated JSON.
    b'\xff',  # Invalid UTF-8 must follow the same recovery path.
    {"Shares": []},  # A valid JSON value may have the wrong catalogue shape.
    {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": -1}}},
    {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 0.5}}},
    {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "TEST-FIGI"}}},
    {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": True}}},
])
def test_RecoversCorruptDumps(tmp_path, monkeypatch, damaged):
    """Refresh unreadable or malformed current caches even with a fresh timestamp."""

    path = tmp_path / "catalog.json"
    if isinstance(damaged, bytes):
        path.write_bytes(damaged)
    else:
        snapshot = {"schema_version": 2, "scope": broker.TKS_SANDBOX_REST_URL, "catalogue": {**Catalogue(), **damaged}}
        path.write_text(json.dumps(snapshot), encoding="utf-8")
    listing = Mock(return_value=Catalogue())
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Listing", listing)
    client = NewClient(path)

    assert client.iList == json.loads(path.read_text(encoding="utf-8"))["catalogue"], "Recovery did not persist the in-memory snapshot"
    assert listing.call_count == 1, "Corruption triggered multiple refreshes"


def test_InterruptedReplacePreservesPreviousSnapshot(tmp_path, monkeypatch):
    """The live cache stays intact if atomic replacement fails."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    previous = path.read_bytes()
    client = NewClient(path)
    monkeypatch.setattr(client, "Listing", Mock(return_value=Catalogue()))

    def FailReplace(temporary, destination):
        """Observe both files exactly when replacement would commit the refresh."""

        assert destination.read_bytes() == previous, "The writer touched the live file before commit"
        assert json.loads(temporary.read_text(encoding="utf-8"))["catalogue"]["Shares"] == Catalogue()["Shares"], "Incomplete staging file"

        raise OSError("fixture replace failure")

    monkeypatch.setattr(cache_module.os, "replace", FailReplace)

    with pytest.raises(OSError, match="fixture replace failure"):
        client.DumpInstruments()

    assert path.read_bytes() == previous, "Failed replacement destroyed the preceding snapshot"
    assert client.iList["Shares"] == Catalogue(1_000_000)["Shares"], "Client adopted an uncommitted revision"
    assert not list(tmp_path.glob(".catalog.json.*.tmp")), "Failed replacement leaked a temporary file"


def test_ProcessExitReleasesCacheOwnership(tmp_path):
    """A process interruption leaves the prior snapshot and permits recovery."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    worker = """
'''Crash immediately before publishing a new instrument catalogue.'''

import os
import sys
from tksbrokerapi.instrument_cache import InstrumentCache
from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS, TKS_SANDBOX_REST_URL


def Interrupt(temporary, destination):
    '''Exit before the staged catalogue replaces the destination.'''

    os._exit(79)


os.replace = Interrupt
catalogue = {section: {} for section in TKS_INSTRUMENTS}
catalogue['Shares']['DEMO'] = {'ticker': 'DEMO', 'figi': 'TEST-FIGI', 'lot': 100000}
InstrumentCache(sys.argv[1], scope=TKS_SANDBOX_REST_URL).Load(lambda: catalogue, force=True)
"""
    result = subprocess.run([sys.executable, "-B", "-c", worker, str(path)], timeout=15, check=False,
                            cwd=Path(cache_module.__file__).resolve().parents[1])
    assert result.returncode == 79, "Worker did not reach the atomic replacement point"
    assert json.loads(path.read_text(encoding="utf-8"))["catalogue"] == Catalogue(1_000_000), "Process exit leaked uncommitted terms"

    cache = cache_module.InstrumentCache(str(path), scope=broker.TKS_SANDBOX_REST_URL)
    fetch = Mock(return_value=Catalogue())

    with pytest.raises(RuntimeError, match="failed or was interrupted"):
        cache.Load(fetch)

    fetch.assert_not_called()
    expired = time() - cache_module.REFRESH_COOLDOWN - 1
    os.utime(tmp_path / "catalog.json.lock", (expired, expired))
    assert cache.Load(fetch)["Shares"] == Catalogue()["Shares"], "Next owner did not recover the interrupted cache"


@pytest.mark.parametrize(("current", "modified", "fresh"), [
    ((2024, 3, 1, 0), (2024, 2, 29, 23), False),  # A leap-day rollover expires the catalogue.
    ((2024, 3, 1, 14), (2024, 3, 1, 10), True),  # Same UTC date remains fresh.
    ((2024, 3, 1, 14), (2024, 3, 2, 9), False),  # A future timestamp cannot prevent refresh.
])
def test_FreshnessUsesUTCDate(tmp_path, monkeypatch, current, modified, fresh):
    """Use the entire UTC date and protect against clock skew."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000), datetime(*modified, tzinfo=UTC).timestamp())
    monkeypatch.setattr(cache_module, "time", lambda: datetime(*current, tzinfo=UTC).timestamp())
    listing = Mock(return_value=Catalogue())
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Listing", listing)
    client = NewClient(path)

    assert listing.call_count == int(not fresh), "Incorrect refresh decision for the fixture's UTC date"
    assert client.iList["Shares"] == Catalogue(1_000_000 if fresh else 100_000)["Shares"], "Incorrect catalogue revision"


def test_ExportPreservesCatalogueAge(tmp_path):
    """Writing an existing catalogue keeps its retrieval timestamp."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue())
    client = NewClient(path)
    original_timestamp = path.stat().st_mtime_ns
    client.Listing = Mock(side_effect=AssertionError("Unexpected refresh on export"))
    client.iListDumpFile = str(tmp_path / "export.json")
    exported = client.DumpInstruments(forceUpdate=False)

    assert json.loads(exported)["catalogue"]["Shares"] == Catalogue()["Shares"], "Export changed the existing instrument data"
    assert (tmp_path / "export.json").stat().st_mtime_ns == original_timestamp, "Export marked old terms as recently fetched"
    client.Listing.assert_not_called()
    updater = NewClient(path)
    updater.Listing = Mock(return_value=Catalogue(10))
    updater.DumpInstruments()
    client._RefreshInstrumentCatalogue()
    assert client.iList == updater.iList, "Export disconnected the client from its original cache"


def test_RefreshUpdatesDerivedLotsAndKeepsHistoricalUnits(tmp_path, monkeypatch):
    """Replay the lot change with the same FIGI, UID and ISIN and reserved units."""

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    client = NewClient(path)
    refresher = NewClient(path)
    refresher.Listing = Mock(return_value=Catalogue())
    instrument = Catalogue()["Shares"]["DEMO"]
    amount = {"units": "1", "nano": 0, "currency": "rub"}
    portfolio = dict.fromkeys(("totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf",
                               "totalAmountFutures"), amount)
    portfolio["positions"] = [{"figi": instrument["figi"], "instrumentType": "share", "currentPrice": amount,
                               "quantity": dict(amount, units="2000000")}]
    client.RequestPortfolio = Mock(return_value=portfolio)
    client.RequestPositions = Mock(return_value={"securities": [{"figi": instrument["figi"], "balance": "1000000", "blocked": "1000000"}]})
    client.RequestPendingOrders = client.RequestStopOrders = Mock(return_value=[])
    historical_fill = {"figi": instrument["figi"], "date": "2024-02-29T12:00:00Z", "quantity": "2000000",
                       "state": "OPERATION_STATE_EXECUTED", "operationType": "OPERATION_TYPE_BUY", "payment": amount}
    client.SendAPIRequest = Mock(return_value={"operations": [historical_fill]})

    before = client.Overview()
    initial = before["stat"]["Shares"][0]
    assert (initial["volume"], initial["lots"], initial["availableLots"]) == (2_000_000, 2, 1), "Wrong original sizing"
    refresher.DumpInstruments()

    with pytest.raises(RuntimeError, match="read a new portfolio"):
        client.CloseTrades([instrument["figi"]], before)

    del initial["lotSize"]

    with pytest.raises(RuntimeError, match="read a new portfolio"):
        client.CloseTrades([instrument["figi"]], before)

    client.SendAPIRequest.assert_not_called()
    portfolio["positions"][0]["quantityLots"] = dict(amount, units="2")
    delayed = client.Overview()["stat"]["Shares"][0]
    assert (delayed["lots"], delayed["availableLots"]) == (20, 0), "Stale lot count permitted a close"
    portfolio["positions"][0]["quantityLots"] = dict(amount, units="20")
    refreshed = client.Overview()
    after = refreshed["stat"]["Shares"][0]
    assert (after["volume"], after["lots"], after["availableLots"]) == (2_000_000, 20, 10), "Refreshed lot size did not reach sizing"
    client.Trade = Mock()
    client.CloseTrades([instrument["figi"]], refreshed)
    client.Trade.assert_called_once_with(operation="Sell", lots=10)
    reopened = NewClient(path)
    reopened.RequestPortfolio = client.RequestPortfolio
    reopened.RequestPositions = client.RequestPositions
    reopened.RequestPendingOrders = reopened.RequestStopOrders = Mock(return_value=[])
    assert reopened.Overview()["stat"]["Shares"][0] == after, "Reopened client derived different lot quantities"
    history, _ = client.Deals("2024-02-29", "2024-02-29")
    assert history[0]["quantity"] == "2000000", "Catalogue refresh rescaled historical fill units"
    assert client.iList["Shares"]["DEMO"] == instrument, "Trading terms or stable IDs differ from the refreshed catalogue"


def test_OneOldLotWithPartialReservationAcrossMidnight(tmp_path, monkeypatch):
    """Replay the TGKN lot revision with a synthetic holding and a fixed reserve of 100,000 units."""

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "catalog.json"
    before = datetime(2024, 2, 29, 23, 59, 59, tzinfo=UTC)
    change = datetime(2024, 3, 1, tzinfo=UTC)
    monkeypatch.setattr(cache_module, "time", before.timestamp)
    Store(path, Catalogue(1_000_000), before.timestamp())
    client = NewClient(path)
    figi = client.iList["Shares"]["DEMO"]["figi"]
    uid = client.iList["Shares"]["DEMO"]["uid"]
    client.RequestPendingOrders = client.RequestStopOrders = list
    client.GetCurrentPrices = Mock(return_value={"buy": [], "sell": [], "closePrice": 1, "lastPrice": 1})
    client.SendAPIRequest = Mock(return_value={
        "orderId": "sold", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "9",
        "stages": [{"tradeId": "complete-sale", "quantity": "9"}],
    })

    def Close(units, reported_lots, expected_lots, available_lots):
        """Close against one consistent custody observation and the current broker lot count."""

        zero = {"currency": "rub", "units": "0", "nano": 0}
        portfolio = dict.fromkeys(("totalAmountCurrencies", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures"), zero)
        portfolio["totalAmountShares"] = portfolio["totalAmountPortfolio"] = dict(zero, units=str(units))
        portfolio["positions"] = [{
            "figi": figi, "instrumentType": "share", "currentPrice": dict(zero, units="1"),
            "quantity": {"units": str(units), "nano": 0}, "quantityLots": {"units": str(reported_lots), "nano": 0},
        }]
        custody = {"figi": figi, "balance": str(units - 100_000), "blocked": "100000"}
        client.RequestPortfolio = Mock(return_value=portfolio)
        client.RequestPositions = Mock(return_value={"securities": [custody]})
        snapshot = client.Overview(show=False)
        share, = snapshot["stat"]["Shares"]
        assert (share["volume"], share["lots"], share["availableLots"]) == (
            units, expected_lots, available_lots,
        ), "The lot revision changed the holding or released reserved units"
        client.CloseTrades([figi], snapshot)

    Close(1_000_000, 1, 1, 0)
    monkeypatch.setattr(cache_module, "time", change.timestamp)
    Store(path, Catalogue(100_000), change.timestamp())
    # The catalogue changed before the broker updated its lot count.
    Close(1_000_000, 1, 10, 0)
    client.SendAPIRequest.assert_not_called()
    Close(1_000_000, 10, 10, 9)
    client.SendAPIRequest.assert_called_once()
    request = client.SendAPIRequest.call_args
    assert request.args[0].endswith("/PostOrder"), "Unexpected request during close"
    payload = request.kwargs["_internalBody"]
    assert (payload["instrumentId"], payload["direction"], payload["quantity"]) == (
        uid, "ORDER_DIRECTION_SELL", "9",
    ), "The close must sell only nine newly sized lots"
    Close(100_000, 1, 1, 0)
    client.SendAPIRequest.assert_called_once()


@pytest.mark.parametrize("force", [False, True])
def test_FailedRefreshBlocksTradeSizing(tmp_path, force):
    """Fail closed after the UTC rollover or after an explicit refresh fails."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    client = NewClient(path)
    client.ticker = "DEMO"
    client.Listing = Mock(side_effect=RuntimeError("fixture unavailable"))
    client.SendAPIRequest = Mock(side_effect=AssertionError("Unexpected broker request"))

    if force:
        with pytest.raises(RuntimeError, match="fixture unavailable"):
            client.DumpInstruments()

    else:
        yesterday = time() - 172_800
        os.utime(path, (yesterday, yesterday))

    with pytest.raises(RuntimeError, match="fixture unavailable|failed or was interrupted"):
        client.Trade("Buy")

    with pytest.raises(RuntimeError, match="failed or was interrupted"):
        client.BuyLimit(1, 100)

    assert client.Listing.call_count == 1, "Order entry ignored refresh suppression"
    client.SendAPIRequest.assert_not_called()


def test_LockIsExclusiveAcrossProcesses(tmp_path):
    """A competing process must time out before it can read or refresh the catalogue."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue())
    cache = cache_module.InstrumentCache(str(path), scope=broker.TKS_SANDBOX_REST_URL)
    worker = """
'''Attempt to read a catalogue whose lock is held by the parent process.'''

import sys
from tksbrokerapi import instrument_cache
from tksbrokerapi.TKSEnums import TKS_SANDBOX_REST_URL

instrument_cache.LOCK_TIMEOUT = 0

try:
    instrument_cache.InstrumentCache(sys.argv[1], scope=TKS_SANDBOX_REST_URL).Load(dict)

except TimeoutError:
    sys.exit(71)
"""

    with cache._Lock():
        result = subprocess.run([sys.executable, "-B", "-c", worker, str(path)], timeout=15, check=False,
                                cwd=Path(cache_module.__file__).resolve().parents[1])

    assert result.returncode == 71, "Another process bypassed the active cache owner"
    assert cache.Load(dict)["Shares"] == Catalogue()["Shares"], "Timing out modified the active catalogue"


def test_DelayedWriterCannotRollBackNewTerms(tmp_path, monkeypatch):
    """Serialize a delayed refresh with a second explicit refresh and reject a stale export."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    first, second, reader = (NewClient(path) for _ in range(3))
    first.Listing = Mock(return_value=Catalogue(1_000_000))
    second.Listing = Mock(return_value=Catalogue())
    staged, waiting, release = Event(), Event(), Event()
    publish = first._instrument_cache._Write
    lock = second._instrument_cache._Lock

    def DelayedWrite(payload):
        """Pause the first owner after fetching the old terms."""

        staged.set()
        assert release.wait(timeout=10), "Second owner failed to reach the critical section"
        publish(payload)

    @contextmanager
    def WaitingWriter():
        """Signal only after the second owner has observed the initial revision."""

        waiting.set()

        with lock() as owned:
            yield owned

    monkeypatch.setattr(first._instrument_cache, "_Write", DelayedWrite)
    monkeypatch.setattr(second._instrument_cache, "_Lock", WaitingWriter)

    with ThreadPoolExecutor(max_workers=2) as pool:
        older = pool.submit(first.DumpInstruments)

        try:
            assert staged.wait(timeout=5), "First owner never staged a catalogue"
            newer = pool.submit(second.DumpInstruments)
            assert waiting.wait(timeout=5), "Second owner never attempted a refresh"

        finally:
            release.set()

        older.result(timeout=10)
        newer.result(timeout=10)

    second.Listing.assert_called_once_with()

    with pytest.raises(RuntimeError, match="reload before saving"):
        first.DumpInstruments(forceUpdate=False)

    reader._RefreshInstrumentCatalogue()
    expected = Catalogue()["Shares"]
    assert reader.iList["Shares"] == expected, "Existing reader saw the delayed writer's terms"
    assert NewClient(path).iList["Shares"] == expected, "New reader saw the delayed writer's terms"
    assert json.loads(path.read_text(encoding="utf-8"))["catalogue"]["Shares"] == expected, "Delayed publication rolled back the disk cache"


@pytest.mark.parametrize("order", ["market", "limit", "stop"])
@pytest.mark.parametrize("during_quote", [False, True])
def test_TradeStopsWhenLotChanges(tmp_path, order, during_quote):
    """A price lookup must not bridge two different lot revisions."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue(1_000_000))
    trader = NewClient(path)
    trader.ticker = "DEMO"
    trader.SendAPIRequest = Mock(side_effect=AssertionError("Trade sent with obsolete sizing"))
    updater = NewClient(path)
    updater.Listing = Mock(return_value=Catalogue())

    def Quote(**kwargs):
        """Publish the new catalogue while the trader is waiting for its quote."""

        updater.DumpInstruments()

        return {"closePrice": None, "lastPrice": None}

    if during_quote:
        trader.GetCurrentPrices = Quote

    else:
        updater.DumpInstruments()

    with pytest.raises(RuntimeError, match="Instrument terms changed"):
        if order == "market":
            trader.Trade("Buy")

        elif order == "limit":
            trader.BuyLimit(1, 100)

        else:
            trader.Order("Sell", "Stop", 1, 100, 100, "SL")

    trader.SendAPIRequest.assert_not_called()
    assert trader.iList["Shares"] == Catalogue()["Shares"], "Updated terms are unavailable after the rejected trade"


def test_CatalogueRejectsPartialBrokerResponse(tmp_path):
    """A single unavailable instrument group must not overwrite a complete catalogue."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue())
    previous = path.read_bytes()
    client = NewClient(path)
    client.SendAPIRequest = Mock(side_effect=lambda url, **kwargs: (
        {"code": 14} if url.endswith("/Futures") else {"instruments": []}
    ))

    with pytest.raises(RuntimeError, match="Futures instrument catalogue"):
        client.DumpInstruments()

    assert path.read_bytes() == previous, "Incomplete refresh overwrote the usable snapshot"


@pytest.mark.parametrize("lookup", ["ticker", "figi"])
def test_ReassignedInstrumentDuringQuote(tmp_path, lookup):
    """Abort if the broker reuses a ticker or renames the selected FIGI mid-request."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue())
    trader, updater = NewClient(path), NewClient(path)
    trader.SendAPIRequest = Mock(side_effect=AssertionError("Trade sent after the selected identity changed"))
    changed = Catalogue()

    if lookup == "ticker":
        trader.ticker = "DEMO"
        trader.figi = "TEST-FIGI"
        changed["Shares"]["DEMO"]["figi"] = "NEW-FIGI"

    else:
        trader.figi = "TEST-FIGI"
        changed["Shares"]["OTHER"] = dict(changed["Shares"].pop("DEMO"), ticker="OTHER")

    updater.Listing = Mock(return_value=changed)

    def Quote(**kwargs):
        """Refresh both the cached and persisted mapping before returning the quote."""

        updater.DumpInstruments()

        return {"closePrice": None, "lastPrice": None}

    trader.GetCurrentPrices = Quote

    with pytest.raises(RuntimeError, match="Instrument terms changed"):
        trader.Buy()

    trader.SendAPIRequest.assert_not_called()


def test_RejectInconsistentSelection(tmp_path):
    """Never use ticker precedence to override a conflicting FIGI."""

    path = tmp_path / "catalog.json"
    Store(path, Catalogue())
    trader = NewClient(path)
    trader.ticker, trader.figi = "DEMO", "OTHER"
    trader.SendAPIRequest = Mock(side_effect=AssertionError("Conflicting identities reached the provider"))

    with pytest.raises(RuntimeError, match="Ticker and FIGI"):
        trader.Buy()

    trader.SendAPIRequest.assert_not_called()


@pytest.mark.parametrize("change", [
    {"nominal": {"units": "750", "nano": 0, "currency": "rub"}},
    {"minPriceIncrement": {"units": "0", "nano": 20_000_000}},
    {"currency": "usd"},
    {"classCode": "OTHER"},
    {"type": "Futures"},
    {"instrumentType": "future"},
    {"instrumentKind": "INSTRUMENT_TYPE_FUTURES"},
    {"instrumentKind": None},
])
def test_BondPriceTermsChangeDuringQuote(tmp_path, change):
    """Stop when a bond's order terms change while its legacy step and lot stay constant."""

    path = tmp_path / "catalog.json"
    bond = dict(
        Catalogue(1)["Shares"]["DEMO"], type="Bonds", classCode="BOND",
        nominal={"units": "800", "nano": 0, "currency": "rub"},
        minPriceIncrement={"units": "0", "nano": 10_000_000},
    )
    Store(path, {"Bonds": {"DEMO": bond}})
    trader, updater = NewClient(path), NewClient(path)
    trader.ticker = "DEMO"
    trader.SendAPIRequest = Mock(side_effect=AssertionError("Trade sent with obsolete bond terms"))
    updater.Listing = Mock(return_value={**{section: {} for section in broker.TKS_INSTRUMENTS}, "Bonds": {"DEMO": {**bond, **change}}})

    def Quote(**kwargs):
        """Replace the catalogue before returning the requested price."""

        updater.DumpInstruments()

        return {"closePrice": None, "lastPrice": None}

    trader.GetCurrentPrices = Quote

    with pytest.raises(RuntimeError, match="Instrument terms changed"):
        trader.BuyLimit(1, 780)

    trader.SendAPIRequest.assert_not_called()
