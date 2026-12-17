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

    @pytest.mark.parametrize("start", [100.0, 0.0])
    def test_ParallelEventSync(self, monkeypatch, start):
        """Two waiters share a wakeup, but only one can claim each new window."""

        from concurrent.futures import ThreadPoolExecutor

        limiter = RateLimiter({"default": 1})
        now = start
        waiting = threading.Barrier(2, timeout=5)
        first_return = threading.Event()

        def Sleep(seconds):
            """Wake both original waiters together and advance subsequent windows once."""

            nonlocal now

            target = now + seconds

            if target == start + 60:
                waiting.wait()

            else:
                assert first_return.wait(timeout=5), "The first admitted waiter did not complete"

            now = max(now, target)

        def Request():
            """Keep the first observed return time stable until it is recorded."""

            limiter.CheckRateLimit("quotes")
            admission = now
            first_return.set()

            return admission

        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.monotonic", lambda: now)
        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.sleep", Sleep)

        limiter.CheckRateLimit("quotes")

        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(Request) for _ in range(2)]
            admitted = sorted(future.result(timeout=10) for future in futures)

        assert admitted == [start + 60, start + 120], "Two requests consumed the same minute's slot"
        assert limiter.counters["quotes"] == 1, "The final window must hold one reservation"

    def test_ServerCooldownIsShared(self, monkeypatch):
        """A longer nested server wait covers callers and cannot erase a subsequent admission."""

        limiter = RateLimiter({"default": 1})
        now = 100.0
        waits = []

        def Sleep(seconds):
            """Interleave a second cooldown and a new request with the first sleeper."""

            nonlocal now
            waits.append(seconds)

            if len(waits) == 1:
                limiter.CheckRateLimit("orders")
                limiter.HandleServerRateLimit("quotes", 5)

            elif len(waits) == 2:
                limiter.CheckRateLimit("quotes")

            else:
                now += seconds

        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.monotonic", lambda: now)
        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.sleep", Sleep)
        limiter.HandleServerRateLimit("quotes", 2)

        assert waits == [2, 5, 5], "Every overlapping reader must observe the longest server cooldown"
        assert limiter.timestamps["orders"] == 100, "Waiting on quotes must not delay orders"
        assert limiter.timestamps["quotes"] == 105, "The server delay establishes a new window"
        assert limiter.counters["quotes"] == 1, "Returning sleepers must not erase a fresh reservation"

    def test_InspectedTimestampDoesNotStartWindow(self, monkeypatch):
        """Inspecting the public counter state before use must not shorten the first window."""

        limiter = RateLimiter({"default": 1})
        now = 55.0

        def Advance(seconds):
            """Move the virtual clock forward by exactly one requested delay."""

            nonlocal now

            now += seconds

        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.monotonic", lambda: now)
        monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.sleep", Advance)
        assert limiter.timestamps["quotes"] == 0.0, "A new instance should expose an empty timestamp"
        limiter.CheckRateLimit("quotes")
        limiter.CheckRateLimit("quotes")
        assert now == 115, "Reading a missing key must not open a window before the first admission"

    def test_CustomEndpointWaitRedactsMethod(self, limiter, clock, monkeypatch):
        """Keep caller-provided paths out of shared diagnostics when a window fills."""

        _, sleep = clock
        debug = Mock()
        monkeypatch.setattr(TKSBrokerAPI.uLogger, "debug", debug)
        limiter.moreDebug = True

        for _ in range(3):
            limiter.CheckRateLimit("private/path?test_marker")

        sleep.assert_called_once_with(60)
        assert "custom endpoint" in str(debug.call_args_list)
        assert "test_marker" not in str(debug.call_args_list)

    def test_InvalidWaitCannotSpin(self):
        """Reject impossible windows before waiting or mutating any request count."""

        limiter = RateLimiter({"default": 0})

        with pytest.raises(ValueError, match="positive integer"):
            limiter.CheckRateLimit("quotes")

        with pytest.raises(ValueError, match="nonnegative"):
            limiter.HandleServerRateLimit("quotes", -1)

        with pytest.raises(ValueError, match="delay"):
            limiter.HandleServerRateLimit("quotes", 10 ** 20)

        assert not limiter.counters, "Invalid requests must not claim slots"
        limiter.methodLimits["default"] = 1
        limiter.CheckRateLimit("quotes")
        assert limiter.counters["quotes"] == 1, "An invalid wait must not poison future requests"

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
