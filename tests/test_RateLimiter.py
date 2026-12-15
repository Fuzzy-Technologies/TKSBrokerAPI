# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""Exercise rate limits without sleeping or depending on scheduling latency."""

import threading
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI
from tksbrokerapi.TKSBrokerAPI import RateLimiter

TKS_METHOD_LIMITS = {
    "testMethod": 3,
    "default": 2
}


class TestRateLimiter:
    """Check request windows, server waits, and isolation across methods."""

    @pytest.fixture(scope="function")
    def limiter(self):
        """Give each limiter a private method-limit mapping."""

        rl = RateLimiter(methodLimits=TKS_METHOD_LIMITS.copy())
        rl.moreDebug = False

        return rl

    @pytest.fixture(name="clock")
    def Clock(self, monkeypatch):
        """Advance the module's fake monotonic clock when the limiter sleeps."""

        monotonic = Mock(return_value=100.0)

        def Advance(seconds):
            """Simulate the requested wait without blocking the test process."""

            monotonic.return_value += seconds

        sleep = Mock(side_effect=Advance)
        monkeypatch.setattr(TKSBrokerAPI, "monotonic", monotonic)
        monkeypatch.setattr(TKSBrokerAPI, "sleep", sleep)

        return monotonic, sleep

    def test_CheckRateLimitCheckType(self, limiter):
        limiter.CheckRateLimit("testMethod")

        assert isinstance(limiter.counters["testMethod"], int)
        assert isinstance(limiter.timestamps["testMethod"], float)

    def test_CheckRateLimitPositive(self, limiter):
        for _ in range(3):
            limiter.CheckRateLimit("testMethod")

        assert limiter.counters["testMethod"] == 3

    def test_CheckRateLimitBlockThenReset(self, limiter, clock):
        """Require a wait for the remaining window and then count the next request."""

        monotonic, sleep = clock

        for _ in range(3):
            limiter.CheckRateLimit("testMethod")

        monotonic.return_value = 159.5
        limiter.CheckRateLimit("testMethod")

        sleep.assert_called_once_with(0.5)
        assert limiter.timestamps["testMethod"] == 160.0, "The new window must start after the wait"
        assert limiter.counters["testMethod"] == 1, "The new window must count the next request"

    def test_HandleServerRateLimitBlocksAndResets(self, limiter, clock):
        """Honor the server's wait duration and reset an existing counter."""

        _, sleep = clock
        limiter.CheckRateLimit("testMethod")
        limiter.HandleServerRateLimit("testMethod", 2)

        sleep.assert_called_once_with(2)
        assert limiter.counters["testMethod"] == 0, "The server wait must clear the existing count"
        assert limiter.timestamps["testMethod"] == 102.0, "The new window must start after the server wait"

    def test_ParallelEventSync(self, limiter):
        def call():
            limiter.CheckRateLimit("testMethod")

        threads = [threading.Thread(target=call) for _ in range(3)]

        for t in threads: t.start()
        for t in threads: t.join()

        assert limiter.counters["testMethod"] == 3

    def test_MultipleMethodsIsolated(self, limiter):
        """
        Verifies that separate method counters are isolated and do not interfere with each other.
        """
        for _ in range(2):
            limiter.CheckRateLimit("testMethod")     # Uses limit = 3
            limiter.CheckRateLimit("anotherMethod")  # Uses default limit = 2

        assert limiter.counters["testMethod"] == 2
        assert limiter.counters["anotherMethod"] == 2

        # Reaching limit on 'anotherMethod' should not block 'testMethod'
        limiter.CheckRateLimit("testMethod")
        assert limiter.counters["testMethod"] == 3

    def test_ManualMethodNameOverride(self, limiter):
        """
        Verifies that manually specified methodName is honored and used for rate limiting.
        """
        limiter.methodLimits["CustomMethod"] = 5  # Set a high enough limit to avoid blocking

        for _ in range(3):
            limiter.CheckRateLimit("CustomMethod")

        assert limiter.counters["CustomMethod"] == 3
