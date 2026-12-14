"""Verify post-fill cash reconciliation against synthetic GetPositions replies."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from unittest.mock import Mock, call

import pytest

from tksbrokerapi.buying_power import BuyingPowerGate, RateLimited
from tksbrokerapi.execution import ExecutionBatch, InstrumentTerms, OrderIntent, Receipt
from tksbrokerapi.tinvest_buying_power import CashLedger, PositionsEvidence, TInvestPositionsReader

_ACCOUNT = "sandbox/account"
_NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
_TERMS = InstrumentTerms("A", 1, Decimal("0.01"), _NOW + timedelta(hours=1), True)
_ORDER = OrderIntent("entry", "A", 1, 2, "buy", "market")
_NEXT = replace(_ORDER, request_id="next", instrument_id="B")
_NEXT_TERMS = replace(_TERMS, instrument_id="B")
_LEDGER = CashLedger(_ACCOUNT, "RUB", 1, 100_000_000_000, (("fill-A", -10_000_000_001),), 2_000_000_001)
_CASH = {"currency": "rub", "units": "89", "nano": 999_999_999}
_BLOCKED = {"currency": "rub", "units": "2", "nano": 1}
_PAYLOAD = {"money": [_CASH], "blocked": [_BLOCKED], "limitsLoadingInProgress": False}
_OBSERVED = PositionsEvidence(_ACCOUNT, 1, ("fill-A",), _PAYLOAD)


@pytest.mark.parametrize("change", [
    {"accountId": "foreign"}, {"limitsLoadingInProgress": True}, {"limitsLoadingInProgress": 0},
    {"code": 16}, {"error": {}}, {"blocked": None}, {"blocked": []}, {"money": []},
    {"money": [_CASH, _CASH]}, {"money": [dict(_CASH, currency="usd")]},
    {"money": [dict(_CASH, units=True)]}, {"money": [dict(_CASH, units=str(2**63))]},
    {"money": [dict(_CASH, nano=999_999_998)]}, {"money": [dict(_CASH, nano=1_000_000_000)]},
    {"blocked": [dict(_BLOCKED, nano=False)]}, {"blocked": [dict(_BLOCKED, nano=0)]},
    {"blocked": [dict(_BLOCKED, nano=-1)]}, {"blocked": [dict(_BLOCKED, currency="")]},
])
def test_IncompleteOrConflictingPositions(change):
    """Neither missing reservations nor a one-nano difference can unlock a second order."""

    source = Mock(return_value=replace(_OBSERVED, payload=_PAYLOAD | change))
    reader = TInvestPositionsReader(_ACCOUNT, "rub", lambda: _LEDGER, source)
    gate = BuyingPowerGate(_ACCOUNT, reader, attempts=1)
    submit = Mock(side_effect=[Receipt("entry", "A", True, "broker", 1), Receipt("next", "B", False)])
    batch = ExecutionBatch(submit, lambda: _NOW, gate=gate)
    result = batch.Execute(_ORDER, _TERMS)
    assert result.FilledLots == 1 and batch.Paused, "A partial fill left the previous funds current"

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS)

    submit.assert_called_once_with(_ORDER)
    source.return_value = _OBSERVED
    batch.Execute(_NEXT, _NEXT_TERMS)
    assert submit.call_args_list == [call(_ORDER), call(_NEXT)], "The entry was replayed during recovery"
    assert source.call_count == 2, "Each attempt should perform exactly one positions read"


@pytest.mark.parametrize("change", [
    {"account": "other"}, {"revision": True}, {"revision": 2}, {"settled_ids": ()},
    {"settled_ids": ("other",)}, {"settled_ids": ("fill-A", "fill-A")},
])
def test_SettlementIdentityIsIndependentOfBalance(change):
    """A matching balance does not prove which execution is reflected."""

    reader = TInvestPositionsReader(_ACCOUNT, "rub", lambda: _LEDGER, Mock(return_value=replace(_OBSERVED, **change)))
    row = reader(_ACCOUNT, 1, 3)
    assert not row.reconciled and row.available is None and row.blocked is None


def test_OffsettingFillsRequireBothIdentities():
    """Two equal and opposite charges can leave a stale balance numerically correct."""

    ledger = replace(
        _LEDGER, revision=2, opening_nanos=89_999_999_999,
        movements=(("fill-A", -50_000), ("fill-B", 50_000)),
    )
    source = Mock(side_effect=[
        replace(_OBSERVED, revision=2, settled_ids=("fill-A", "fill-A")),
        replace(_OBSERVED, revision=2, settled_ids=("fill-B", "fill-A")),
    ])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: ledger, source)
    assert not reader(_ACCOUNT, 2, 1).reconciled, "A duplicate fill replaced a missing execution"

    with localcontext() as context:
        context.prec = 3
        row = reader(_ACCOUNT, 2, 1)

    assert row.reconciled and row.available == Decimal("87.999999998")
    assert row.blocked == Decimal("2.000000001"), "A reservation was rounded or deducted twice"


def test_AcceptedProtectionNeedsFreshReservationEvidence():
    """A stop changes the gate revision without changing the execution ID or cash balance."""

    stop = replace(_ORDER, request_id="guard", kind="stop", side="sell", trigger=Decimal(9))
    source = Mock(return_value=_OBSERVED)
    journal = Mock(return_value=_LEDGER)
    gate = BuyingPowerGate(_ACCOUNT, TInvestPositionsReader(_ACCOUNT, "RUB", journal, source), attempts=1)
    submit = Mock(side_effect=[
        Receipt("entry", "A", True, "broker", 1), Receipt("guard", "A", True, "stop"),
        Receipt("next", "B", False),
    ])
    batch = ExecutionBatch(submit, lambda: _NOW, gate=gate)
    batch.Execute(_ORDER, _TERMS, protection=stop)

    with pytest.raises(RuntimeError, match="unresolved"):
        batch.Execute(_NEXT, _NEXT_TERMS)

    assert submit.call_count == 2 and gate.Generation == 1, "A pre-stop read unlocked another purchase"
    journal.return_value = replace(_LEDGER, revision=2)
    source.return_value = replace(_OBSERVED, revision=2)
    batch.Execute(_NEXT, _NEXT_TERMS)
    assert submit.call_args_list == [call(_ORDER), call(replace(stop, lots=1)), call(_NEXT)]


def test_CashEvidenceCannotSubstituteForCollateral():
    """A futures gate requires a separate current collateral source."""

    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, Mock(return_value=_OBSERVED))
    gate = BuyingPowerGate(_ACCOUNT, reader, futures=True, attempts=1)
    gate.Invalidate()
    assert not gate.Refresh() and not gate.Current, "Cash alone authorized futures"


def test_OneRetryOwnerAndNoReadsForForeignAccounts():
    """Keep the original retry budget and avoid passing the gate generation to the source."""

    source = Mock(side_effect=[RateLimited(.5), _OBSERVED])
    reader = TInvestPositionsReader(_ACCOUNT, "RUB", lambda: _LEDGER, source)
    assert not reader("other", 1, 3).reconciled
    source.assert_not_called()
    waits = []
    gate = BuyingPowerGate(_ACCOUNT, reader, clock=lambda: sum(waits), wait=waits.append)
    gate.Invalidate()
    assert gate.Refresh() and waits == [.5], "The reader retried without the shared gate"
    assert source.call_args_list == [call(_ACCOUNT, 3), call(_ACCOUNT, 2.5)]
