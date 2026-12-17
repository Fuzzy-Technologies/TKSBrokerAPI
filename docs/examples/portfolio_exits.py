"""Estimate a five-lot exit with a synthetic, read-only T-Invest portfolio."""

import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    NativeIdentifier,
)
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import BrokerMark, ExitBasis, ExitSale, SaleFee
from tksbrokerapi.portfolio_exit import ExitPlan, ExitSelection
from tksbrokerapi.tinvest import TInvest


def Main() -> None:
    """Compare supplied broker P&L with a hypothetical sale of 50 out of 80 units."""

    account = AccountRef("t-invest", Environment.SANDBOX, "demo")
    instrument = NativeIdentifier("instrument_uid", "A")
    now = datetime.now(UTC)
    basis = ExitBasis(
        "A", InstrumentKind.SHARE, 50, now - timedelta(days=1), "allocated",
        Money(5000, "RUB"), OrderCharges(posted_fee=Money(2, "RUB")), receipts=(),
    )
    sale = ExitSale(
        "A", 50, now, "assumed price", Quotation(110, "RUB"), OrderCharges(),
        fee_schedule=SaleFee("flat assumption", Money(3, "RUB")), tick=Quotation("0.01", "RUB"),
    )
    mark = BrokerMark("A", 50, now, "sample mark", Money(500, "RUB"))
    request = ExitSelection(instrument, lots=5, lot_size=10, basis=basis, sale=sale, broker_mark=mark)
    plan = ExitPlan(account, (request,))

    with patch("tksbrokerapi.tinvest._PortfolioTransport", autospec=True) as transport:
        read = transport.return_value.Post
        portfolio = {"accountId": "demo", "positions": [{
            "instrumentUid": "A", "instrumentType": "share",
            "quantity": {"units": "80", "nano": 0}, "quantityLots": {"units": "8", "nano": 0},
        }]}
        read.side_effect = lambda route, _request: (
            {"accounts": [{
                "id": "demo", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
            }]}
            if route.endswith("UsersService/GetAccounts") else portfolio
        )

        with TInvest(token="fixture-token", accountId="demo", sandbox=True) as trader:
            exits = trader.EstimateExits(plan)

        offline = plan.Estimate(exits.snapshot)
        assert exits == offline, "Offline calculation differs from the facade"
        assert read.call_count == 2
        assert read.call_args_list[0].args[0].endswith("UsersService/GetAccounts"), "Discovery route changed"
        assert read.call_args_list[1].args[0].endswith("SandboxService/GetSandboxPortfolio"), "Unexpected operation"

    row = offline.rows[0].Fields()
    if sys.argv[1:] == ["--ru"]:
        print(f"Сценарий продажи {row['units']} акций по {row['assumed_price']} RUB")
        print(f"Результат брокера {row['broker_profit_loss']} RUB")
        print(f"Оценка до налога {row['estimated_pretax_profit_loss']} RUB")
    elif sys.argv[1:] == ["--en"]:
        print(f"Hypothetical sale of {row['units']} shares at {row['assumed_price']} RUB")
        print(f"Broker P&L {row['broker_profit_loss']} RUB")
        print(f"Pre-tax estimate {row['estimated_pretax_profit_loss']} RUB")
    else:
        print(row["price_origin"], row["units"], row["broker_profit_loss"], row["estimated_pretax_profit_loss"])


if __name__ == "__main__":
    Main()
