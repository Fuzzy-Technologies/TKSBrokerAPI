"""Exercise the local read-only qualification on synthetic foreign cash without credentials."""

from decimal import Decimal
from functools import partial

import pytest
from live_readonly import _Audit, _HoldingsMismatch, _Overview


def _Replay(nav_nano, *, mark=True, reserved=0, custody_rub=None, expected=None):
    """Value 100 RUB plus 0.42 CNY at 12.35 RUB per CNY. The exact NAV is 105.187 RUB."""

    cash = {"currency": "rub", "units": "100", "nano": 0}
    foreign = {"currency": "cny", "units": "0", "nano": 420000000}
    fx = {"instrumentType": "currency", "figi": "BBG0013HRTL0", "quantity": foreign}

    if mark:
        fx["currentPrice"] = {"currency": "rub", "units": "12", "nano": 350000000}

    replies = [
        {"accounts": [{"id": "fixture", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}]},
        {
            "accountId": "fixture",
            "positions": [{"instrumentType": "currency", "figi": "RUB000UTSTOM", "quantity": cash}, fx],
            "totalAmountPortfolio": {"currency": "rub", "units": "105", "nano": nav_nano},
        },
        {
            "money": [cash if custody_rub is None else custody_rub, foreign], "limitsLoadingInProgress": False,
            "blocked": [{"currency": "rub", "units": "0", "nano": reserved}],
        },
    ]
    outcome = _Audit("fixture", lambda *_: replies.pop(0), partial(_Overview, expected=expected))
    assert not replies, "All three synthetic observations must be consumed"

    return outcome


@pytest.mark.parametrize(("nano", "outcome"), [
    (187000000, "PASS"),
    (177000001, "PASS_BELOW_MINOR_UNIT"),
    (196999999, "PASS_BELOW_MINOR_UNIT"),
    (177000000, "FAIL_OVERVIEW"),
    (197000000, "FAIL_OVERVIEW"),
])
def test_OwnerNavUsesUnroundedBoundary(nano, outcome):
    """Preserve both signs and reject a discrepancy at the exact one-kopeck boundary."""

    assert _Replay(nano) == outcome, "Incorrect qualification result at the NAV boundary"


def test_OwnerNavStillRequiresCompleteValuation():
    """A missing FX observation cannot pass as a small difference."""

    assert _Replay(190000000, mark=False) == "FAIL_OVERVIEW", "Missing FX coverage passed"


@pytest.mark.parametrize("custody_rub", [
    {"currency": "rub", "units": "100", "nano": 0},
    {"currency": "rub", "units": "99", "nano": 999999999},
], ids=["gross", "split"])
def test_OwnerHoldingsStayExactBelowMinorUnit(custody_rub):
    """Require exact gross cash and a one-nano reserve under either custody representation."""

    holdings = {
        ("CASH", "RUB"): (Decimal(100), Decimal("0.000000001")),
        ("CASH", "CNY"): (Decimal("0.42"), Decimal(0)),
    }
    assert _Replay(190000000, reserved=1, custody_rub=custody_rub, expected=holdings) == "PASS_BELOW_MINOR_UNIT"

    holdings["CASH", "RUB"] = (Decimal(100), Decimal(0))
    with pytest.raises(_HoldingsMismatch):
        _Replay(190000000, reserved=1, custody_rub=custody_rub, expected=holdings)


def test_OwnerRejectsCashDriftBelowMinorUnit():
    """A one-nano cash mismatch must fail even while NAV is within one kopeck."""

    custody_rub = {"currency": "rub", "units": "99", "nano": 999999998}
    assert _Replay(190000000, reserved=1, custody_rub=custody_rub) == "FAIL_OVERVIEW"
