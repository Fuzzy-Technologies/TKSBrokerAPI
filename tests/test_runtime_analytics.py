"""Preserve 1.6.287 indicator gaps and fuzzy labels across supported runtimes."""

import numpy as np
import pandas as pd
import pytest

from tksbrokerapi.TradeRoutines import FastBBands, FastPSAR, RiskLong

CLOSE = (10.0, 11.0, 12.0, 13.0, 12.0, 9.0, 8.0, 12.0)


@pytest.mark.parametrize("offset", [0, 2, -2, 8, -8, 9, -9])
@pytest.mark.parametrize("fill", [None, "ffill", "bfill", "pad", "backfill", -1])
@pytest.mark.filterwarnings("error::FutureWarning")
def test_NonWrappingOffsetsAndOptionalFills(offset, fill):
    """Index the 1.6.287 numerical reference by explicit source position, then apply optional fills."""

    index = pd.date_range("2026-10-25", periods=len(CLOSE), freq="h", tz="Europe/Vienna", name="candle")
    values = pd.Series(CLOSE, index=index)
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
    options = {}

    if isinstance(fill, str):
        options["fill_method"] = fill

    elif fill is not None:
        options["fillna"] = fill

    positions = pd.RangeIndex(-offset, len(values) - offset)
    cases = (
        (FastBBands(values, length=3, offset=offset, **options), bands),
        (FastPSAR(values + 1, values - 1, offset=offset, **options), sar),
    )

    for actual, reference in cases:
        expected = reference.reindex(positions)
        expected.index = index

        if fill in ("ffill", "pad"):
            expected = expected.ffill()

        elif fill in ("bfill", "backfill"):
            expected = expected.bfill()

        elif fill is not None:
            expected = expected.fillna(fill)

        pd.testing.assert_frame_equal(actual, expected, atol=1e-9, rtol=0)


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
