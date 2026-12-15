"""Check unshifted PSAR against hand calculations, TA-Lib and every shorter history."""

import numpy as np
import pandas as pd
import pytest

from tksbrokerapi.TradeRoutines import FastPSAR


@pytest.mark.parametrize("falling", [False, True])
def test_PSARFirstTwoCandles(falling: bool) -> None:
    """The fourth candle cannot change the direction, clamp or acceleration at the second."""

    high = np.array([11., 12., 13., 14.])
    low = np.array([9., 10., 11., 5.])
    expected = pd.DataFrame({
        "long": [np.nan, 9.0, 9.0],
        "short": [np.nan, np.nan, np.nan],
        "af": [0.02, 0.04, 0.06],
        "reversal": np.zeros(3, dtype=np.int32),
    })

    if falling:
        high, low = 20 - low, 20 - high
        expected["long"], expected["short"] = expected["short"], 20 - expected["long"]

    for size in (2, 3, 4):
        actual = FastPSAR(high[:size], low[:size])
        pd.testing.assert_frame_equal(actual.iloc[:3], expected.iloc[:size], check_exact=True)


@pytest.mark.parametrize("falling", [False, True])
def test_PSARPrefixStability(falling: bool) -> None:
    """The complete result through each bar must agree with a run ending there."""

    high = 11 + np.arange(20) / 8
    low = high - 2
    low[-1] = 5

    if falling:
        high, low = 20 - low, 20 - high

    full = FastPSAR(high, low)

    for stop in range(2, len(high)):
        earlier = FastPSAR(high[:stop], low[:stop])
        pd.testing.assert_frame_equal(full.iloc[:stop], earlier, check_exact=True)


@pytest.mark.parametrize("falling", [False, True])
def test_PSARReversalsAgainstReference(falling: bool) -> None:
    """Compare prices on a reversal path shared with TA-Lib 0.6.4 TA_SAR(0.02, 0.2)."""

    # The reversal at index 2 resets the differing acceleration seeds of the two implementations.
    close = np.array([10., 11., 9., 8., 7., 6., 8., 10., 11., 12., 13., 14., 7., 6.])
    sar = np.array([np.nan, 9., 12., 12., 11.8, 11.452, 10.93584, 5., 5.12, 5.3952, 5.851488, 6.50336896, 15., 15.])
    reversal = np.zeros(len(close), dtype=np.int32)
    reversal[[2, 7, 12]] = 1

    if falling:
        close, sar = 20 - close, 20 - sar

    short = (reversal.cumsum() % 2 == 1) ^ falling
    expected = pd.DataFrame({
        "long": np.where(short, np.nan, sar),
        "short": np.where(short, sar, np.nan),
        "af": [0.02, 0.04, 0.02, 0.04, 0.06, 0.08, 0.08, 0.02, 0.04, 0.06, 0.08, 0.1, 0.02, 0.04],
        "reversal": reversal,
    })
    pd.testing.assert_frame_equal(FastPSAR(close + 1, close - 1), expected, atol=1e-12, rtol=0)
