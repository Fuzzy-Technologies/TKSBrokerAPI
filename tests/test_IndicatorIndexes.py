"""Verify deterministic display precision and label-preserving analytical results."""

import numpy as np
import pandas as pd
import pytest

from tksbrokerapi import TradeRoutines as analytics


@pytest.mark.parametrize("batch_size", [1, 7, 100, 10_000])
def test_PrecisionIncludesRarePrices(monkeypatch, batch_size):
    """Test a single high-precision value well beyond the old sample size."""

    def NoRandomChoice(*args, **kwargs):
        """Detect any attempt to draw from the global generator."""

        raise AssertionError("Precision selection consulted the random generator")

    monkeypatch.setattr(np.random, "choice", NoRandomChoice)
    prices = np.full(1201, 1.25)
    prices[899] = 0.000000001
    prices[900:902] = [np.inf, np.nan]

    for order in (prices, prices[::-1]):
        digits = analytics.DetermineDecimalPrecision(order, sampleSize=batch_size)
        assert digits == 9, "A rare price disappeared from the display precision"


@pytest.mark.parametrize(("values", "precision"), [
    ([0.000000001, -1.25], 9),
    ([1_000_000_000_000.125, -0.5], 3),
    ([1.123456789012345], 15),
    ([np.inf, np.nan, 0.01], 2),
])
def test_DisplayPrecisionBoundary(values, precision):
    """Keep the original fixed-point float64 convention for small and large values."""

    assert analytics.DetermineDecimalPrecision(pd.Series(values)) == precision, "Unexpected fractional depth"
    assert analytics.DetermineDecimalPrecision(values, maxDigits=2) <= 2, "Precision exceeded the requested cap"


@pytest.mark.parametrize("index", [
    pd.date_range("2026-10-25", periods=8, freq="h", tz="Europe/Vienna", name="candle"),
    pd.Index([40, 30, 30, 15, 5, 3, 2, 1], name="source"),
])
def test_IndicatorsPreserveLabelsAndValues(index):
    """Restore source labels without aligning or modifying the analytical arrays."""

    close = pd.Series([5., 7., 6., 9., 7., 5., 4., 6.], index=index)
    high, low = close + 1, close - 1
    bands = analytics.FastBBands(close, length=3)
    reference = analytics.FastBBands(close.to_numpy(), length=3)
    pd.testing.assert_index_equal(bands.index, index, exact=True)
    pd.testing.assert_frame_equal(bands.reset_index(drop=True), reference, check_exact=True)

    reference = analytics.FastPSAR(high.to_numpy(), low.to_numpy())

    for upper, lower in [(high, low), (high.to_numpy(), low), (high, low.to_numpy())]:
        sar = analytics.FastPSAR(upper, lower)
        pd.testing.assert_index_equal(sar.index, index, exact=True)
        pd.testing.assert_frame_equal(sar.reset_index(drop=True), reference, check_exact=True)

    pd.testing.assert_index_equal(analytics.LogReturns(close).index, index[1:], exact=True)
    pd.testing.assert_index_equal(analytics.HampelFilter(close).index, index, exact=True)


def test_RejectMisalignedHighAndLow():
    """Never pair two different trading sessions merely because their arrays have the same size."""

    high = pd.Series([10., 11., 12.], index=["A", "B", "C"])
    low = pd.Series([8., 7., 8.], index=["C", "B", "A"])

    assert analytics.FastPSAR(high, low) is None, "Mismatched candles were combined by position"
    assert analytics.FastPSAR(high[:1], low[-1:]) is None, "Two candles are required to establish direction"
