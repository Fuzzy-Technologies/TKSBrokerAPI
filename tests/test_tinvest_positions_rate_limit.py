"""Verify one shared retry budget for typed T-Invest positions failures."""

from unittest.mock import Mock, call

import pytest

from tksbrokerapi.buying_power import BuyingPowerGate, RateLimited
from tksbrokerapi.tinvest_buying_power import TInvestPositionsReader
from tksbrokerapi.transport_errors import (
    ClassifyHTTPError,
    ParseRateLimitHeaders,
    TransportError,
    TransportErrorKind,
)


@pytest.mark.parametrize(("headers", "delay"), [
    ({"Retry-After": "1"}, 1),
    ({"Retry-After": "1", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "2"}, 2),
    ({"Retry-After": "2", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"}, 2),
    ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "2"}, 2),
    ({"x-ratelimit-remaining": "1", "x-ratelimit-reset": "2"}, 0),
    ({"Retry-After": "invalid"}, 0),
    (None, 0),
])
def test_TranslatePositionsThrottle(headers, delay):
    """Retry only through the gate, respecting the larger applicable server delay or the polling interval."""

    hints = ParseRateLimitHeaders(headers) if headers is not None else None
    read = Mock(side_effect=ClassifyHTTPError(429, rate_limit=hints))
    journal = Mock()
    reader = TInvestPositionsReader("account", "RUB", journal, read)
    waits = []
    gate = BuyingPowerGate("account", reader, attempts=2, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Current, "A throttle was treated as reconciled positions"
    assert waits == [max(delay, .25)], "The shared gate ignored the provider delay or its own interval"
    assert read.call_args_list == [call("account", 3), call("account", 3 - waits[0])]
    journal.assert_not_called()


@pytest.mark.parametrize("delay", ["5", "9" * 100])
def test_PositionsThrottleSurvivesRefresh(delay):
    """Do not restart the provider delay when the caller immediately requests another refresh."""

    hints = ParseRateLimitHeaders({"Retry-After": delay})
    read = Mock(side_effect=ClassifyHTTPError(429, rate_limit=hints))
    reader = TInvestPositionsReader("account", "RUB", Mock(), read)
    waits = []
    gate = BuyingPowerGate("account", reader, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Refresh() and not waits, "An excessive wait exceeded the read budget"
    read.assert_called_once_with("account", 3)


@pytest.mark.parametrize("retry_after", [None, "0", "1"])
def test_PositionsThrottlePreservesThePollingIntervalAcrossRefreshes(retry_after):
    """A new read budget cannot bypass the account cooldown when a server hint is absent or short."""

    headers = ParseRateLimitHeaders({"Retry-After": retry_after}) if retry_after is not None else None
    read = Mock(side_effect=ClassifyHTTPError(429, rate_limit=headers))
    reader = TInvestPositionsReader("account", "RUB", Mock(), read)
    waits = []
    gate = BuyingPowerGate("account", reader, attempts=1, interval=2, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate()

    assert not gate.Refresh() and not gate.Refresh(), "A throttle authorized unresolved positions"
    assert waits == [2], "A new refresh bypassed the shared polling interval"
    assert read.call_args_list == [call("account", 3), call("account", 1)], "The cooldown did not use the read budget"


@pytest.mark.parametrize("error", [
    RateLimited(.5), TransportError(TransportErrorKind.NETWORK), ClassifyHTTPError(503), ClassifyHTTPError(401),
])
def test_PreserveOtherPositionsErrors(error):
    """Leave already normalized throttles and unrelated transport failures unchanged."""

    reader = TInvestPositionsReader("account", "RUB", Mock(), Mock(side_effect=error))

    with pytest.raises(type(error)) as raised:
        reader("account", 1, 3)

    assert raised.value is error, "An unrelated error was replaced or swallowed"
