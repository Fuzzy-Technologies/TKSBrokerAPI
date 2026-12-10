"""Opt-in acceptance test against the T-Invest sandbox, using the installed wheel."""
import logging
import re
import runpy
import subprocess
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer


def broker_error(receipt):
    # Report the bank's public error identifiers without logging account or order identifiers.
    message = str(receipt.get("message", ""))
    description = str(receipt.get("description", ""))
    codes = re.findall(r"(?<![A-Za-z0-9-])(?:[0-9]{5}|[A-Z][0-9]{1,4})(?![A-Za-z0-9-])",
                       f"{message} {description}", re.I)
    # Error prose can contain identifiers. Keep short alphabetic words only.
    words = re.findall(r"(?<![\w-])[A-Za-z]{2,18}(?![\w-])", message)
    return f"gRPC {receipt.get('code')}, T-Invest {','.join(codes) or 'unspecified'} ({' '.join(words[:20])})"



def rpc(client, method, **body):
    """Use the package transport against the sandbox only."""
    if client.server != "https://sandbox-invest-public-api.tbank.ru/rest":
        raise RuntimeError("Sandbox endpoint required")
    response = client.SendAPIRequest(
        f"{client.server}/tinkoff.public.invest.api.contract.v1.{method}",
        reqType="POST", _internalBody=body,
    )
    if not isinstance(response, dict) or "code" in response:
        code = str(response.get("code", "unknown")) if isinstance(response, dict) else "unknown"
        raise RuntimeError(f"{method} failed (broker code {code})")
    return response


def account_ids(client):
    return {account["id"] for account in rpc(client, "UsersService/GetAccounts")["accounts"]}


def market_round_trip(client, instrument):
    """Check both legacy market methods against broker-confirmed fills."""
    trading = rpc(client, "MarketDataService/GetTradingStatus", instrumentId=instrument["figi"])
    if not trading.get("marketOrderAvailableFlag"):
        raise RuntimeError("Instrument is currently unavailable for market orders")
    for submit in (client.Buy, client.Sell):
        receipt = submit(lots=1)
        if not receipt.get("orderId"):
            raise RuntimeError(f"{submit.__name__} rejected: {broker_error(receipt)}")
        for attempt in range(10):
            state = rpc(client, "OrdersService/GetOrderState", accountId=client.accountId, orderId=receipt["orderId"])
            if state["executionReportStatus"] == "EXECUTION_REPORT_STATUS_FILL" and int(state["lotsExecuted"]) == 1:
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"{submit.__name__} did not fill one lot")
        print(f"{submit.__name__}: broker confirmed one filled lot.", flush=True)


def VerifyPortfolioClose(client, instrument):
    """Read a funded position from the installed CLI and verify that closing it flattens the account."""

    figi = instrument["figi"]
    account_id = client.accountId
    client.figi = figi
    receipt = client.Buy(lots=1)

    if not receipt.get("orderId"):
        raise RuntimeError(f"Portfolio test purchase rejected: {broker_error(receipt)}")

    def Quantity():
        """Read the number of securities directly from the sandbox portfolio."""

        positions = rpc(client, "OperationsService/GetPortfolio", accountId=account_id)["positions"]

        for position in positions:
            if position["figi"] == figi:
                quantity = position["quantity"]

                return Decimal(quantity["units"]) + Decimal(quantity.get("nano", 0)) / 10**9

        return Decimal(0)

    for _ in range(10):
        if Quantity() > 0:
            break
        time.sleep(1)

    else:
        raise RuntimeError("Sandbox portfolio never showed the purchased position")

    for action in (
        "--overview", "--overview-digest", "--overview-positions", "--overview-orders",
        "--overview-analytics", "--overview-calendar", "--close-trade",
    ):
        result = subprocess.run(
            ["tksbrokerapi", "--sandbox", "--account-id", account_id, "--figi", figi, action],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )

        if result.returncode:
            raise RuntimeError(f"Portfolio CLI {action} failed with exit code {result.returncode}")

    for _ in range(10):
        if Quantity() == 0:
            print("Portfolio reports completed and the sandbox confirmed zero securities after --close-trade.", flush=True)

            return

        time.sleep(1)

    raise RuntimeError("Sandbox position remained open after the CLI close command")


def exercise_order(client):
    client.figi = "BBG004730N88"  # SBER ordinary shares on MOEX
    instrument = client.SearchByFIGI(requestPrice=True)
    quote = instrument["currentPrice"]
    reference = Decimal(str(quote.get("lastPrice") or quote.get("closePrice") or 0))
    tick = Decimal(str(instrument["step"]))
    if reference <= 0 or tick <= 0:
        raise RuntimeError("No reference price or price increment for SBER")
    trading = rpc(client, "MarketDataService/GetTradingStatus", instrumentId=instrument["figi"])
    print(f"SBER: session={trading.get('tradingStatus')}, limit={trading.get('limitOrderAvailableFlag')}, "
          f"reference={reference}, tick={tick}.", flush=True)

    def verify_stop():
        price = float(((reference * Decimal("1.02")) // tick) * tick)
        receipt = client.BuyStop(lots=1, targetPrice=price)
        if not receipt.get("stopOrderId"):
            raise RuntimeError(f"BuyStop rejected: {broker_error(receipt)}")
        stop_id = receipt["stopOrderId"]
        if not any(row["stopOrderId"] == stop_id for row in client.RequestStopOrders()):
            raise RuntimeError("New stop order not listed")
        client.CloseOrders([stop_id], allOrdersIDs=[], allStopOrdersIDs=[stop_id])
        rows = rpc(client, "StopOrdersService/GetStopOrders", accountId=client.accountId)["stopOrders"]
        if any(row["stopOrderId"] == stop_id for row in rows):
            raise RuntimeError("Stop order still active after cancellation")
        print("BuyStop: one lot accepted, listed and cancelled.", flush=True)

    stop_error = None
    try:
        verify_stop()
    except (RuntimeError, KeyError) as error:
        stop_error = error
        print(f"Stop-order check: {error}", flush=True)

    if not trading.get("limitOrderAvailableFlag"):
        # Some instruments may be tradeable outside the primary MOEX session.
        shares = [item for item in client.iList["Shares"].values()
                  if item.get("currency") == "rub" and item.get("apiTradeAvailableFlag")
                  and item.get("buyAvailableFlag") and item.get("lot", 0) > 0]
        available = set()
        for start in range(0, len(shares), 100):
            ids = [item["uid"] for item in shares[start:start + 100]]
            statuses = rpc(client, "MarketDataService/GetTradingStatuses", instrumentId=ids)
            available.update(row["instrumentUid"] for row in statuses["tradingStatuses"]
                             if row.get("limitOrderAvailableFlag") and row.get("apiTradeAvailableFlag"))
        print(f"RUB shares flagged for limit orders: {len(available)} of {len(shares)}.", flush=True)
        for item in shares:
            if item["uid"] not in available:
                continue
            client.ticker = item["ticker"]
            candidate = client.SearchByTicker(requestPrice=True)
            candidate_quote = candidate["currentPrice"]
            candidate_reference = Decimal(str(candidate_quote.get("lastPrice") or candidate_quote.get("closePrice") or 0))
            candidate_tick = Decimal(str(candidate["step"]))
            if 0 < candidate_reference * item["lot"] < 90000 and 0 < candidate_tick < candidate_reference:
                instrument, quote, reference, tick = candidate, candidate_quote, candidate_reference, candidate_tick
                print(f"Testing one sandbox lot of {item['ticker']}.", flush=True)
                break
        else:
            client.ticker = "SBER"

    floor = Decimal(str(quote.get("limitDown") or 0))
    target = max(reference * Decimal("0.99"), floor + tick)
    target = (target // tick) * tick
    receipt = client.BuyLimit(lots=1, targetPrice=float(target))
    if not receipt.get("orderId"):
        raise RuntimeError(f"BuyLimit rejected: {broker_error(receipt)}")
    order_id = receipt["orderId"]
    print("BuyLimit: broker accepted one lot.", flush=True)

    def state():
        return rpc(client, "OrdersService/GetOrderState", accountId=client.accountId, orderId=order_id)

    status = state()["executionReportStatus"]
    if status == "EXECUTION_REPORT_STATUS_NEW":
        client.CloseOrders([order_id], allOrdersIDs=[order_id], allStopOrdersIDs=[])
    for attempt in range(8):
        result = state()
        status = result["executionReportStatus"]
        executed = int(result["lotsExecuted"])
        if (status, executed) in {("EXECUTION_REPORT_STATUS_CANCELLED", 0), ("EXECUTION_REPORT_STATUS_FILL", 1)}:
            print(f"GetOrderState: {status}, executed lots: {executed}.", flush=True)
            market_round_trip(client, instrument)
            VerifyPortfolioClose(client, instrument)
            if stop_error:
                raise stop_error
            return
        time.sleep(1)
    raise RuntimeError(f"Unexpected final order state: {status}, executed lots: {executed}")


def main():
    logging.disable(logging.CRITICAL)
    client = TinkoffBrokerServer(token=None, sandbox=True)
    client.retry = 0
    existing = account_ids(client)
    created = rpc(client, "SandboxService/OpenSandboxAccount", name=f"TKSBrokerAPI test {uuid4().hex[:12]}")
    temporary_id = created["accountId"]
    if not temporary_id or temporary_id in existing:
        raise RuntimeError("A fresh sandbox account ID was required")
    try:
        client.accountId = temporary_id
        amount = {"currency": "rub", "units": "100000", "nano": 0}
        balance = rpc(client, "SandboxService/SandboxPayIn", accountId=temporary_id, amount=amount)["balance"]
        if int(balance["units"]) != 100000 or balance["currency"].lower() != "rub":
            raise RuntimeError("Virtual funding was not confirmed")
        portfolio = client.RequestPortfolio()
        if int(portfolio["totalAmountPortfolio"]["units"]) != 100000:
            raise RuntimeError("Portfolio did not show the virtual deposit")
        print("Temporary sandbox account opened. Portfolio confirmed 100000 virtual RUB.", flush=True)
        exercise_order(client)
        matrix_path = Path(__file__).with_name("sandbox_matrix.py")
        runpy.run_path(str(matrix_path))["RunMatrix"](client, rpc)
    finally:
        rpc(client, "SandboxService/CloseSandboxAccount", accountId=temporary_id)
        if temporary_id in account_ids(client):
            raise RuntimeError("Temporary sandbox account is still open")
        print("Temporary sandbox account closed and closure verified.", flush=True)


if __name__ == "__main__":
    main()
