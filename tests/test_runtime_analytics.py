"""Preserve 1.6.287 indicator gaps and fuzzy labels across supported runtimes."""

import numpy as np
import pandas as pd
import pytest

from tksbrokerapi.TradeRoutines import FastBBands, FastPSAR, RiskLong

CLOSE = (10.0, 11.0, 12.0, 13.0, 12.0, 9.0, 8.0, 12.0)


@pytest.mark.parametrize("method", ["ffill", "bfill", "pad", "backfill"])
@pytest.mark.filterwarnings("error::FutureWarning")
def test_DirectionalFill(method):
    """Compare every column to the unfilled values recorded with 1.6.287 on CPython 3.13."""

    values = pd.Series(CLOSE)
    missing = np.nan
    bands = pd.DataFrame({
        "BBL_3_2.0": [missing, missing, 9.367006838, 10.367006838, 11.390524292, 7.933986991, 6.267320324, 6.267320324],
        "BBM_3_2.0": [missing, missing, 11.0, 12.0, 37 / 3, 34 / 3, 29 / 3, 29 / 3],
        "BBU_3_2.0": [missing, missing, 12.632993162, 13.632993162, 13.276142375, 14.732679676, 13.066013009, 13.066013009],
        "BBB_3_2.0": [missing, missing, 29.690784761, 27.216552698, 15.288795269, 59.988464866, 70.331303636, 70.331303636],
        "BBP_3_2.0": [missing, missing, 0.806186218, 0.806186218, 0.323223305, 0.156796764, 0.254854831, 0.843203236],
    })
    sar = pd.DataFrame({
        "long": [missing, 9.0, 9.0, 9.24, 9.6208, missing, missing, missing],
        "short": [missing, missing, missing, missing, missing, 14.0, 13.88, 13.6048],
        "af": [0.02, 0.04, 0.06, 0.08, 0.08, 0.02, 0.04, 0.04],
        "reversal": np.array([0, 0, 0, 0, 0, 1, 0, 0], dtype=np.int32),
    })
    fill = pd.DataFrame.ffill if method in ("ffill", "pad") else pd.DataFrame.bfill
    pd.testing.assert_frame_equal(FastBBands(values, length=3, fill_method=method), fill(bands), atol=1e-9, rtol=0)
    pd.testing.assert_frame_equal(FastPSAR(values + 1, values - 1, fill_method=method), fill(sar), atol=1e-9, rtol=0)


def test_InvalidFillMethod():
    """Reject invalid directions even when scalar filling already filled all gaps."""

    with pytest.raises(ValueError, match="fill_method"):
        FastBBands(pd.Series(CLOSE), fillna=0, fill_method="sideways")


def test_FuzzyRiskBaseline():
    """Exercise the FuzzyRoutines scale against the same closing prices as the 1.6 baseline."""

    assert RiskLong(CLOSE[-1], max(CLOSE), min(CLOSE)) == {
        "riskFuzzy": "High",
        "riskPercent": 80.0,
    }, "The fuzzy label or percentage departed from the 1.6.287 result"
