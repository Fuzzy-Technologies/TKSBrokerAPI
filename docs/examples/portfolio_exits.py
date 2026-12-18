"""Estimate a five-lot exit with a synthetic, read-only T-Invest portfolio."""

import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    NativeIdentifier,
    SessionConfig,
)
from tksbrokerapi.connectors.tinvest.overview import PortfolioFromTInvestOverview, ReadTInvestOverviewSnapshot
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import BrokerMark, ExitBasis, ExitSale, SaleFee
from tksbrokerapi.overview import QueryOverview
from tksbrokerapi.portfolio_exit import ExitPlan, ExitRow, ExitSelection
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import Projection
from tksbrokerapi.tinvest import TInvest


def FromOverview(plan: ExitPlan) -> tuple[ExitRow, Decimal]:
    """Append the estimate to a valued Overview using its original observation."""

    def Rub(units: int) -> dict[str, int | str]:
        return {"currency": "rub", "units": str(units), "nano": 0}

    transport = Mock(spec_set=["Post", "Close"])
    transport.Post.side_effect = [
        {"accountId": plan.account.account_id, "totalAmountPortfolio": Rub(8800), "positions": [{
            "instrumentUid": "A", "instrumentType": "share", "currentPrice": Rub(110),
            "quantity": {"units": "80", "nano": 0}, "quantityLots": {"units": "8", "nano": 0},
        }]},
        {"money": [], "blocked": [], "securities": [], "limitsLoadingInProgress": False},
    ]
    config = SessionConfig(plan.account, "https://fixture.invalid/rest")
    snapshot = ReadTInvestOverviewSnapshot(config, lambda _: transport, include_exit_holdings=True)
    wire = SerializeProjection(snapshot.name, snapshot.data)
    saved = DeserializeProjection(wire)
    restored = Projection(saved["name"], saved["data"])
    no_transport = Mock(side_effect=AssertionError("offline replay opened a transport"))
    replayed = ReadTInvestOverviewSnapshot(
        config, no_transport, snapshot=restored, include_exit_holdings=True,
    )
    no_transport.assert_not_called()

    overview = QueryOverview(replayed.data, Projection)
    exits = plan.Estimate(PortfolioFromTInvestOverview(replayed))
    combined = exits.Project(overview)
    assert combined.data == {**overview.data, "exit_estimates": exits.Project().data["rows"]}
    assert [item.args[0].rsplit("/", 1)[-1] for item in transport.Post.call_args_list] == [
        "GetSandboxPortfolio", "GetPositions",
    ]
    transport.Close.assert_called_once_with()
    nav = combined.data["totals"]["nav"]
    assert isinstance(nav, Decimal)
    return exits.rows[0], nav


def FromFacade(plan: ExitPlan) -> ExitRow:
    """Read the selected holdings through the facade and verify offline parity."""

    with patch("tksbrokerapi.tinvest._PortfolioTransport", autospec=True) as transport:
        read = transport.return_value.Post
        account_id = plan.account.account_id
        portfolio = {"accountId": account_id, "positions": [{
            "instrumentUid": "A", "instrumentType": "share",
            "quantity": {"units": "80", "nano": 0}, "quantityLots": {"units": "8", "nano": 0},
        }]}
        read.side_effect = lambda route, _request: (
            {"accounts": [{
                "id": account_id, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
            }]}
            if route.endswith("UsersService/GetAccounts") else portfolio
        )

        with TInvest(token="fixture-token", accountId=account_id, sandbox=True) as trader:
            exits = trader.EstimateExits(plan)

        offline = plan.Estimate(exits.snapshot)
        assert exits == offline, "Offline calculation differs from the facade"
        assert read.call_count == 2
        assert read.call_args_list[0].args[0].endswith("UsersService/GetAccounts"), "Discovery route changed"
        assert read.call_args_list[1].args[0].endswith("SandboxService/GetSandboxPortfolio"), "Unexpected operation"

    return offline.rows[0]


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

    arguments = sys.argv[1:]
    if "--overview" in arguments:
        estimate, nav = FromOverview(plan)
        print(f"СЧА портфеля {nav:.0f} RUB" if "--ru" in arguments else f"Portfolio NAV {nav:.0f} RUB")
    else:
        estimate = FromFacade(plan)

    row = estimate.Fields()
    if "--ru" in arguments:
        print(f"Сценарий продажи {row['units']} акций по {row['assumed_price']} RUB")
        print(f"Результат брокера {row['broker_profit_loss']} RUB")
        print(f"Оценка до налога {row['estimated_pretax_profit_loss']} RUB")
    elif "--en" in arguments:
        print(f"Hypothetical sale of {row['units']} shares at {row['assumed_price']} RUB")
        print(f"Broker P&L {row['broker_profit_loss']} RUB")
        print(f"Pre-tax estimate {row['estimated_pretax_profit_loss']} RUB")
    else:
        print(row["price_origin"], row["units"], row["broker_profit_loss"], row["estimated_pretax_profit_loss"])


if __name__ == "__main__":
    Main()
