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
    """Constant input exposes accidental DFA evaluation through a logarithm of zero."""

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        result = TradeRoutines.ChaosMeasure(np.ones(24), model)

    assert result == expected, f"Unexpected result on constant prices for {model}."
