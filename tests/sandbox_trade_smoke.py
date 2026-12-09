"""Opt-in acceptance test against the T-Invest sandbox, using the installed wheel."""
import logging
import time
from decimal import Decimal
from uuid import uuid4

from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer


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


def exercise_order(client):
    client.ticker = "SBER"
    instrument = client.SearchByTicker(requestPrice=True)
    quote = instrument["currentPrice"]
    reference = Decimal(str(quote.get("lastPrice") or quote.get("closePrice") or 0))
    tick = Decimal(str(instrument["step"]))
    if reference <= 0 or tick <= 0:
        raise RuntimeError("No reference price or price increment for SBER")
    floor = Decimal(str(quote.get("limitDown") or 0))
    target = max(reference * Decimal("0.99"), floor + tick)
    target = (target // tick) * tick
    receipt = client.BuyLimit(lots=1, targetPrice=float(target))
    if not receipt.get("orderId"):
        raise RuntimeError(f"BuyLimit returned no order ID (broker code {receipt.get('code')})")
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
    finally:
        rpc(client, "SandboxService/CloseSandboxAccount", accountId=temporary_id)
        if temporary_id in account_ids(client):
            raise RuntimeError("Temporary sandbox account is still open")
        print("Temporary sandbox account closed and closure verified.", flush=True)


if __name__ == "__main__":
    main()
