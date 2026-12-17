"""Verify model selection independently of timing, compilation and input size."""

import warnings
from unittest.mock import Mock

import numpy as np
import pytest

from tksbrokerapi import TradeRoutines


@pytest.mark.parametrize(("model", "selected"), [
    (None, "FastHurst"),
    ("HuRsT", "FastHurst"),
    ("DFA", "FastDfa"),
    ("sampen", "FastSampEn"),
    ("unknown", None),
])
def test_OnlySelectedEstimatorRuns(monkeypatch: pytest.MonkeyPatch, model: str | None, selected: str | None) -> None:
    """Fail on any unrequested work, including evaluation before the neutral fallback."""

    prices = np.arange(24, dtype=float)
    estimator = Mock(return_value=0.125)

    for name in ("FastHurst", "FastDfa", "FastSampEn"):
        unused = Mock(side_effect=AssertionError(f"{name} ran without being selected"))
        monkeypatch.setattr(TradeRoutines, name, estimator if name == selected else unused)

    result = TradeRoutines.ChaosMeasure(prices) if model is None else TradeRoutines.ChaosMeasure(prices, model)

    if selected is None:
        assert result == 0.5, "An unsupported model lost its neutral fallback."

    else:
        estimator.assert_called_once_with(prices)
        assert result == 0.125, "Dispatch changed the selected estimator's result."


@pytest.mark.parametrize(("model", "function"), [
    ("hurst", "FastHurst"), ("dfa", "FastDfa"), ("sampen", "FastSampEn"),
])
def test_DispatchPreservesModelOutput(model: str, function: str) -> None:
    """Compare each real implementation on the same deterministic nonconstant input."""

    ticks = np.arange(48)
    prices = 100.0 + ((ticks * 7) % 31 - 15) / 16
    expected = getattr(TradeRoutines, function)(prices)

    assert TradeRoutines.ChaosMeasure(prices, model) == expected, f"Unexpected numerical change in {model}."


@pytest.mark.parametrize(("model", "expected"), [("hurst", 0.5), ("sampen", 0.0), ("unknown", 0.5)])
def test_UnusedDfaCannotWarn(model: str, expected: float) -> None:
    """Keep the other estimators warning-free on a constant series."""

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        result = TradeRoutines.ChaosMeasure(np.ones(24), model)

    assert result == expected, f"Unexpected result on constant prices for {model}."


@pytest.mark.parametrize("price", [0.0, 1.0, 100.0, 125.25, 99.99, 0.1, 127.38])
def test_ZeroDfaFluctuationPreservesConfidence(price: float) -> None:
    """An exactly flat profile retains the existing log limit and zero confidence."""

    prices = np.full(240, price)

    with np.errstate(divide="raise", invalid="raise"):
        direct = TradeRoutines.FastDfa(prices)
        selected = TradeRoutines.ChaosMeasure(prices, "dfa")

    assert direct == selected == -np.inf, "Zero fluctuation changed the historical DFA output."
    assert TradeRoutines.ChaosConfidence(selected, "dfa") == 0.0, "A flat series gained DFA confidence."
    assert TradeRoutines.FastDfa(prices[:12]) == 0.5, "The short-series fallback must take precedence."


@pytest.mark.parametrize("amplitude", [1.0, 1e-20])
def test_PositiveDfaFluctuationKeepsItsScale(amplitude: float) -> None:
    """Each detrended four-point profile has residuals (2, -1, -4, 3) / 5."""

    prices = amplitude * np.tile([1.0, -1.0, -1.0, 1.0], 3)
    expected = np.log(amplitude * np.sqrt(0.3)) / np.log(4)

    assert TradeRoutines.FastDfa(prices, scale=4) == pytest.approx(expected, rel=1e-13), (
        "A positive fluctuation was rounded away or the scaling formula changed."
    )


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_ExactDfaBoundaryAndSmallChange(dtype: type[np.floating]) -> None:
    """Distinguish a constant sample from a one-step change without an epsilon."""

    prices = np.full(240, 0.1, dtype=dtype)

    with np.errstate(divide="raise", invalid="raise"):
        assert TradeRoutines.FastDfa(prices[:24], scale=24) == 0.5, "a single box stays neutral"
        assert TradeRoutines.FastDfa(prices[:25], scale=24) == -np.inf, "the constant limit starts after one box"
        prices[5] = np.nextafter(prices[5], dtype(1.0))
        assert np.isfinite(TradeRoutines.FastDfa(prices)), "a representable change was discarded"
