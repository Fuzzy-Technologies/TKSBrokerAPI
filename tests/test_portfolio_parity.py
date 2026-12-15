"""Check common holding fields at the public Python and CLI boundaries without broker access."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
from test_overview import CashSnapshot
from tinvest_fixtures import AccountList

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)


def test_PortfolioAndOfflineOverview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compare holdings independently, keeping reservations and valuations exclusive to Overview."""

    expected = (("R", "id-R", Decimal(500)), ("U", "id-U", Decimal(2)),
                ("E", "id-E", Decimal(3)), ("C", "id-C", Decimal(5)))
    snapshot = CashSnapshot()
    snapshot["provider"] = "t-invest"
    source = tmp_path / "snapshot.json"
    target = tmp_path / "report.json"
    source.write_text(SerializeProjection("overview_snapshot", snapshot), encoding="utf-8")
    reply = requests.Response()
    reply.status_code = 200
    reply._content_consumed = True
    reply._content = json.dumps({
        "accountId": snapshot["account_id"],
        "positions": [
            {
                "positionUid": row["source_id"], "instrumentUid": row["instrument_id"], "instrumentType": "currency",
                "quantity": {"units": str(row["quantity"]), "nano": 0},
            }
            for row in snapshot["positions"]
        ],
    }).encode()

    directory = requests.Response()
    directory.status_code = 200
    directory._content_consumed = True
    directory._content = json.dumps(AccountList(snapshot["account_id"])).encode()

    with patch.object(requests.Session, "send", side_effect=[directory, reply]) as send:
        with broker.TInvest(token="synthetic", accountId=snapshot["account_id"], sandbox=True) as trader:
            portfolio = trader.ReadPortfolio()

        assert tuple(
            (item.source_id, item.instrument.primary.value, item.quantity) for item in portfolio.positions
        ) == expected, "The public portfolio lost an unresolved currency or changed units"

        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "overview", str(source), "--format", "json", "--output", str(target)])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code == 0, "The offline CLI rejected the valued snapshot"
        assert send.call_count == 2, "Offline CLI changed the discovery and portfolio request count"

    data = DeserializeProjection(target.read_text(encoding="utf-8"))["data"]
    assert tuple(
        (row["source_id"], row["instrument_id"], row["quantity"]) for row in data["positions"]
    ) == expected, "The CLI lost an unresolved currency or changed units"
    assert data["account"] == {
        "provider": "t-invest", "environment": "sandbox", "account_id": portfolio.account.account_id,
    }, "Portfolio and report cover different accounts"
    assert data["positions"][1]["reserved_units"] == 1, "The report lost a separate reservation"
