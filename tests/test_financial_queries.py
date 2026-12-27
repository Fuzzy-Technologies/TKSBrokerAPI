"""Test UTC query windows and the difference between failed and empty broker replies."""

import json
import traceback
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def client():
    """Provide an isolated broker instance without opening any real session."""

    api = object.__new__(broker.TinkoffBrokerServer)
    api.accountId = "demo"
    api.server = "https://fixture.invalid/rest"
    api.moreDebug = False
    api.ticker = "DEMO"
    api.figi = "offline"
    api.historyFile = None
    api.reportFile = None
    api.SendAPIRequest = Mock(side_effect=AssertionError("unexpected broker request"))

    return api


@pytest.mark.parametrize(("start", "end"), [
    ("2025-02-29", "2025-03-01"), ("2024-02-29", "2024-02-28"), ("2025-02-02", "invalid"),
    ("yesterday", "2025-01-01"), (None, "2024-02-29"), ("-0", None), ("", None), (False, None),
    ("2024-2-2", None), ("2025-01-01", "2025-01-32"), ("-99999999999", None),
    ("2026-02-30", None), ("2026-01-01T25:00:00Z", None), ("2026-01-01", "2026-01-01 12:99"),
])
def test_InvalidRangeStopsBeforeBrokerOrWorker(client, monkeypatch, start, end):
    """Both public query methods must reject ignored, empty, malformed and reversed dates."""

    pool = Mock()
    monkeypatch.setattr(broker, "ThreadPoolExecutor", pool)

    with pytest.raises(broker.InvalidDateRange):
        client.Deals(start, end)

    with pytest.raises(broker.InvalidDateRange):
        client.History(start, end)

    client.SendAPIRequest.assert_not_called()
    pool.assert_not_called()


@pytest.mark.parametrize(("start", "end", "interval"), [
    ("1969-12-31", "1970-01-02", "day"), ("9999-12-31", "9999-12-31", "hour"),
    ("week", None, "Undefined"), ("today", None, None), ("-2", None, "2min"),
])
def test_UnsupportedCandleBoundariesFailBeforeDispatch(client, monkeypatch, start, end, interval):
    """Reject the zero-duration placeholder, bad intervals and unsupported history bounds."""

    pool = Mock()
    monkeypatch.setattr(broker, "ThreadPoolExecutor", pool)

    with pytest.raises(broker.InvalidDateRange):
        client.History(start, end, interval)

    with pytest.raises(broker.InvalidDateRange):
        broker.HistoryAutoUpdater(["DEMO"], dateStart=start, end=end, interval=interval)

    pool.assert_not_called()
    client.SendAPIRequest.assert_not_called()


def test_ResumeAfterEndPreservesExistingHistory(client, monkeypatch, tmp_path):
    """A later existing candle cannot create a zero-worker pool or truncate a file."""

    pool = Mock()
    monkeypatch.setattr(broker, "ThreadPoolExecutor", pool)
    history = tmp_path / "existing.csv"
    original = b"2024.03.02,03:00,10,20,10,20,1\n"
    history.write_bytes(original)
    client.historyFile = str(history)

    with pytest.raises(broker.InvalidDateRange):
        client.History("2024-02-29", "2024-03-01", onlyMissing=True)

    pool.assert_not_called()
    assert history.read_bytes() == original, "Invalid resume rewrote existing history"


def test_LeapDayAndExplicitEmptyListsAreValid(client):
    """One day covers the entire UTC date and yields typed empty collections."""

    sent = []

    def Send(url, **kwargs):
        request_body = kwargs["_internalBody"] if "_internalBody" in kwargs else client.body
        sent.append(json.loads(request_body))
        return {"operations": []} if url.endswith("/GetOperations") else {"candles": []}

    client.SendAPIRequest = Mock(side_effect=Send)
    operations, summary = client.Deals("2024-02-29", "2024-02-29")
    assert (operations, summary) == ([], {}), "An empty operation list acquired synthetic data"
    assert sent[0] == {
        "from": "2024-02-29T00:00:00Z", "to": "2024-02-29T23:59:59Z", "accountId": "demo",
    }, "The query discarded part of the leap day"
    frame = client.History("2024-02-29", "2024-02-29", show=False)
    assert frame.empty and list(frame) == [
        "date", "time", "open", "high", "low", "close", "volume",
    ], "A valid empty result lost its candle schema"
    payload = sent[1]
    assert (payload["from"], payload["to"]) == (
        "2024-02-29T00:00:00Z", "2024-03-01T00:00:00Z",
    ), "Intraday history did not use an exclusive upper bound"


@pytest.mark.parametrize("reply", [{}, {"code": 5, "operations": []}, {"operations": None}, {"operations": [1]}])
def test_DealFailureIsNotAnEmptyAccount(client, reply):
    """Refuse absent, failed and malformed operation collections."""

    client.SendAPIRequest = Mock(return_value=reply)

    with pytest.raises(broker.IncompleteQuery):
        client.Deals("2024-02-29", "2024-02-29")


@pytest.mark.parametrize("action", ["Deals", "RequestLimits"])
@pytest.mark.parametrize(("field", "replacement"), [
    ("accountId", "other-account"), ("server", "https://other.invalid/rest"),
])
def test_AccountReportRejectsScopeChangesDuringTransport(client, action, field, replacement):
    """The request's selected account and origin must still match when accepting a response."""

    def Reply(url: str, **kwargs: object) -> dict:
        """Change the caller's scope while returning an otherwise complete response."""

        setattr(client, field, replacement)

        if action == "Deals":
            return {"operations": []}

        return {"money": [], "blocked": [], "blockedGuarantee": []}

    client.SendAPIRequest = Mock(side_effect=Reply)

    with pytest.raises(broker.IncompleteQuery, match="scope changed"):
        getattr(client, action)()

    client.SendAPIRequest.assert_called_once()


@pytest.mark.parametrize("action", ["Deals", "RequestLimits"])
@pytest.mark.parametrize("kind", [
    broker.TransportErrorKind.AUTHENTICATION, broker.TransportErrorKind.AUTHORIZATION, broker.TransportErrorKind.NETWORK,
])
def test_AccountReportPreservesClassifiedTransportFailure(client, action, kind):
    """Authorization, credential and network failures retain their CLI status mapping."""

    original = broker.TransportError(kind)
    client.SendAPIRequest = Mock(side_effect=original)

    with pytest.raises(broker.TransportError) as failure:
        getattr(client, action)()

    assert failure.value is original, "The report replaced the transport category"


@pytest.mark.parametrize("failure", [
    {}, {"code": 13, "candles": []}, {"candles": None}, {"candles": [{}]}, TimeoutError("offline"),
])
def test_IncompleteHistoryDoesNotOverwritePriorExport(client, monkeypatch, tmp_path, failure):
    """An earlier successful window cannot hide a missing block in a multi-window query."""

    path = tmp_path / "history.csv"
    path.write_bytes(b"previous")
    client.historyFile = str(path)
    monkeypatch.setitem(broker.TKS_CANDLE_INTERVALS, "hour", ["CANDLE_INTERVAL_HOUR", 60, 12])
    monkeypatch.setattr(broker, "CPU_USAGES", 1)
    quotation = {"units": "1", "nano": 0}
    row = dict.fromkeys(("open", "high", "low", "close"), quotation)
    row.update(time="2024-02-29T12:00:00Z", volume="1")
    client.SendAPIRequest = Mock(side_effect=[{"candles": [row]}, failure])

    with pytest.raises(broker.IncompleteQuery):
        client.History("2024-02-29", "2024-02-29", show=False)

    assert client.SendAPIRequest.call_count == 2, "The fixture failed to exercise overlapping worker results"
    assert path.read_bytes() == b"previous", "An incomplete result replaced the prior export"


def test_HistoryErrorsDoNotRetainRawWorkerExceptions(client):
    """Foreign libraries can include tokens in exception text, causes and contexts."""

    marker = "synthetic-credential"
    client.SendAPIRequest = Mock(side_effect=RuntimeError(marker))

    with pytest.raises(broker.IncompleteQuery) as failure:
        client.History("2024-02-29", "2024-02-29", show=False)

    error = failure.value
    assert error.__cause__ is None and error.__context__ is None, "A foreign error crossed the client boundary"
    assert marker not in "".join(traceback.format_exception(error)), "A worker secret reached the traceback"
