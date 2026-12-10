"""Manual sandbox acceptance for the installed candidate. Output contains case names and public status codes."""
import contextlib
import csv
import io
import json
import os
import re
import runpy
import sys
import time
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import requests
from openpyxl import load_workbook
from tksbrokerapi import TKSBrokerAPI as api


def RunMatrix(client, rpc):
    account = client.accountId
    os.environ["TKS_ACCOUNT_ID"] = account
    root = Path(__file__).resolve().parents[1] / "docs/examples"
    calls = []
    results = []
    notes = []
    traces = []
    send = requests.Session.send

    def Send(session, request, **kwargs):
        assert request.url.startswith("https://sandbox-invest-public-api.tbank.ru/rest/")
        method = request.url.rsplit("/", 1)[-1]
        if method.startswith(("Post", "Cancel", "Replace")):
            assert json.loads(request.body)["accountId"] == account
        response = send(session, request, **kwargs)
        data = response.json()
        calls.append((method, response.status_code, data))
        return response

    def Check(label, action):
        calls.clear()
        notes.clear()
        traces.clear()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                action()
            failed = [(m, s) for m, s, _ in calls if s >= 400]
            if failed:
                raise AssertionError(str(sorted(set(failed))))
            status = "PASS"
        except Exception as error:
            import traceback
            frame = traceback.extract_tb(error.__traceback__)[-1]
            note = str(error)[:150] if isinstance(error, AssertionError) else ""
            status = f"FAIL {type(error).__name__} {Path(frame.filename).name}:{frame.lineno} {note}"
        results.append((label, status))
        print(f"CASE {label} | {status} {notes} {traces[-2:]}", flush=True)

    def CLI(*args, expected=0):
        def Diagnostic(message, *unused, **kwargs):
            if not isinstance(message, str) or "Traceback (most recent call last)" not in message:
                return
            locations = re.findall(r'File "[^"]*/([a-zA-Z0-9_]+[.]py)", line (\d+)', message)
            keys = re.findall(r"KeyError: '([a-zA-Z_]{1,40})'", message)
            typ = re.findall(r"(?m)^([a-zA-Z_]+Error):", message)
            traces.append((locations[-2:], typ[-1:], keys[-1:]))
        with patch.object(api.uLogger, "debug", Diagnostic), patch.object(sys, "argv", ["tksbrokerapi", "--sandbox", *map(str, args)]):
            try:
                api.Main()
            except SystemExit as ex:
                assert ex.code == expected, f"exit={ex.code} expected={expected}"
            else:
                raise AssertionError("CLI did not return an exit status")

    def File(path):
        output = Path(path)
        assert output.is_file() and output.stat().st_size > 20, f"missing/empty {output.name}"
        if output.suffix == ".xlsx":
            with contextlib.closing(load_workbook(output, read_only=True)) as book:
                assert any(sheet.max_row > 1 for sheet in book.worksheets)
        return output

    def Report(label, args, ext="md", marker=None, html=False):
        output = f"qa-{label}.{ext}"
        CLI(*args, "--output", output, *(["--html"] if html else []))
        path = File(output)
        if marker:
            assert marker.casefold() in path.read_text().casefold(), "expected content missing"
        if html:
            File(path.with_suffix(".html"))

    def Active(stop=False):
        method, key, field = ("StopOrdersService/GetStopOrders", "stopOrders", "stopOrderId") if stop else ("OrdersService/GetOrders", "orders", "orderId")
        return {r[field] for r in rpc(client, method, accountId=account).get(key, [])}

    def Positions():
        rows = rpc(client, "OperationsService/GetPortfolio", accountId=account)["positions"]
        return sum(int(row["quantityLots"]["units"]) for row in rows if row["figi"] == figi)

    def Change(args, delta):
        before = Positions()
        CLI("-t", "sber", *args)
        for _ in range(8):
            if Positions() == before + delta:
                return
            time.sleep(0.5)
        raise AssertionError("unexpected position change")

    def Pending(args, stop, cancel):
        before = Active(stop)
        CLI("-t", "SBER", *args)
        added = Active(stop) - before
        assert len(added) == 1, "expected one new active order"
        CLI(cancel, *added)
        assert not (Active(stop) & added), "order remains after cancellation"

    def History():
        CLI("-t", "sber", "-gh", "-3", "--interval", "hour", "--output", "candles.csv")
        rows = list(csv.reader(File("candles.csv").open()))
        assert len(rows) > 2 and all(len(row) == 7 for row in rows), "invalid OHLCV"
        CLI("-f", figi, "--history", "-3", "--only-missing", "--output", "candles.csv")
        keys = [tuple(r[:2]) for r in csv.reader(File("candles.csv").open())]
        assert len(keys) >= len(rows) and len(keys) == len(set(keys)), "duplicate/lost candles"

    def Chart(mode):
        html = Path(client.htmlHistoryFile)
        html.unlink(missing_ok=True)
        CLI("-lh", "candles.csv", "--render-chart", mode)
        assert "<html" in File(html).read_text().lower(), "invalid chart"

    def Updater():
        def StopAfterCycle(seconds):
            if seconds == 813:
                raise KeyboardInterrupt
            time.sleep(seconds)
        with patch.object(api, "sleep", StopAfterCycle):
            CLI("-hu", "SBER", "--interval", "hour", "-ds", "-2", "--crontab", "* * * * *",
                "-wa", "813", "-wn", "1", "--csv-sep", ";", "--output", "updates")
        assert ";" in File("updates/SBER_hour.csv").read_text().splitlines()[0]

    def Example(name):
        initialize = api.TinkoffBrokerServer.__init__
        def Init(self, *args, **kwargs):
            kwargs["sandbox"] = True
            initialize(self, *args, **kwargs)
            assert self.accountId == account
        with patch.object(api.TinkoffBrokerServer, "__init__", Init):
            if "/" not in name:
                runpy.run_path(str(root / name), run_name="__main__")
            else:
                strategy = runpy.run_path(str(root / name))["TradeScenario"](
                    userToken="", userAccount=account, userName="QA", comment="", botToken="", chatId="", pipelineId=1)
                strategy.count = 2
                result = strategy.Run(["SBER"])
                assert len(result) == 1 and result[0]["result"] not in ("failure", "error"), "scenario result failure/error"

    figi = "BBG004730N88"
    with patch.object(requests.Session, "send", Send):
        for label, args, marker, html in [
            ("catalog", ["-l", "--no-cache"], "SBER", False),
            ("search", ["-s", "SBER", "--tag", "QA", "-v", "30"], "SBER", True),
            ("info", ["-f", figi, "-i"], "SBER", True),
            ("prices", ["-p", "SBER", "GAZP"], "GAZP", False),
            ("accounts", ["-a"], account, False),
            ("limits", ["-w", "--account-id", account], None, False),
            ("user-info", ["-u"], None, False),
            ("deals", ["-d", "today", "--no-canceled"], None, True),
            *[(name, ["--" + name], None, False) for name in ("overview", "overview-digest", "overview-positions", "overview-orders", "overview-analytics", "overview-calendar")],
        ]:
            Check(label, lambda: Report(label, args, marker=marker, html=html))
        Check("price", lambda: CLI("-t", "sber", "--depth", "5", "--price"))
        Check("catalog-xlsx", lambda: (CLI("-x"), File("dump.sandbox.xlsx")))
        bond = next(row["figi"] for row in client.iList["Bonds"].values() if row.get("ticker","").startswith("SU") and row.get("apiTradeAvailableFlag"))
        Check("bonds-xlsx", lambda: Report("bond", ["-b", bond], "xlsx"))
        Check("coupon-calendar", lambda: Report("coupons", ["-c", bond]))
        Check("history+increment", History)
        for mode in ("i", "ni"):
            Check("chart-" + mode, lambda: Chart(mode))
        Check("updater-one-cycle", Updater)
        Check("bad-price-no-instrument", lambda: CLI("--price", expected=255))
        Check("bad-buy-limit-arity", lambda: CLI("--buy-limit", "1", expected=2))
        client.figi = figi
        security = client.SearchByFIGI(requestPrice=True)
        price = Decimal(str(security["currentPrice"]["lastPrice"]))
        tick = Decimal(str(security["step"]))
        low, high = [str((price * k // tick) * tick) for k in (Decimal(".99"), Decimal("1.01"))]
        for label, args, delta in [
            ("buy", ["--buy", "1"], 1), ("sell", ["--sell", "1"], -1),
            ("trade-buy", ["--trade", "Buy", "1"], 1),
            ("buy-limit-cross", ["--buy-limit", "1", high], 1),
        ]:
            Check(label, lambda: Change(args, delta))
        def Money(value):
            return Decimal(value["units"]) + Decimal(value.get("nano", 0)) / Decimal(10**9)

        def Crossing(direction):
            bound = Decimal(high if direction == "buy" else low)
            CLI("-t", "SBER", "--" + direction + "-limit", "1", str(bound))
            order = next(body for method, _, body in calls if method == "PostOrder")
            for _ in range(12):
                state = rpc(client, "OrdersService/GetOrderState", accountId=account, orderId=order["orderId"])
                if state["executionReportStatus"] == "EXECUTION_REPORT_STATUS_FILL":
                    break
                time.sleep(0.5)
            assert int(state["lotsExecuted"]) == 1
            prices = [Money(stage["price"]) for stage in state.get("stages", [])]
            if not prices:
                prices = [Money(state["executedOrderPrice"])]
            notes.append(f"lots=1 limit={bound} executions={prices}")
            assert all(0 < price <= bound if direction == "buy" else price >= bound for price in prices), "fill outside limit"

        Check("buy-limit-price", lambda: Crossing("buy"))
        Check("sell-limit-price", lambda: Crossing("sell"))

        def ZeroLots():
            before = Positions()
            CLI("-t", "SBER", "--buy", "0")
            after = Positions()
            notes.append(f"specified=0 positionDelta={after-before}")
            assert after == before, "zero lots traded"

        Check("zero-lots", ZeroLots)

        def Trigger():
            before = Positions()
            CLI("-t", "SBER", "--buy-stop", "1", low, "0", "SL")
            stop = next(body["stopOrderId"] for method, _, body in calls if method=="PostStopOrder")
            for _ in range(15):
                if Positions() == before + 1:
                    assert stop not in Active(True)
                    notes.append("positionDelta=1 and stop left active list")
                    return
                time.sleep(1)
            if stop in Active(True):
                CLI("--cancel-order", stop)
                assert stop not in Active(True)
                notes.append("accepted; still pending at observation deadline; cancellation verified")
            raise AssertionError("trigger not confirmed within observation window")

        Check("marketable-buy-stop", Trigger)
        for label, args, stop, cancel in [
            ("buy-limit", ["--buy-limit", "1", low], False, "--close-order"),
            ("sell-limit", ["--sell-limit", "1", high], False, "--cancel-orders"),
            ("buy-stop", ["--buy-stop", "1", high], True, "--cancel-order"),
            ("sell-stop", ["--sell-stop", "1", low, "0", "SL"], True, "--close-orders"),
            ("order-generic", ["--order", "Buy", "Limit", "1", low], False, "--close-order"),
        ]:
            Check(label, lambda: Pending(args, stop, cancel))
        def Close(args):
            if not Positions():
                Change(["--buy", "1"], 1)
            CLI(*args)
            for _ in range(8):
                if not Positions(): return
                time.sleep(.5)
            raise AssertionError("position remains")
        for label, args in [("close-trade", ["-f", figi, "--close-trade"]), ("close-trades", ["--close-trades", "SBER"]), ("close-all", ["--close-all", "shares", "orders"])]:
            Check(label, lambda: Close(args))
        def GridLive():
            name = "OrdersGridSetter/TKSOrdersGridSetter.py"
            initialize = api.TinkoffBrokerServer.__init__
            def Init(self, *args, **kwargs):
                kwargs["sandbox"] = True
                initialize(self, *args, **kwargs)
                assert self.accountId == account
            with patch.object(api.TinkoffBrokerServer, "__init__", Init):
                strategy = runpy.run_path(str(root / name))["TradeScenario"](userToken="", userAccount=account, userName="QA", comment="", pipelineId=1)
                strategy.count = 2
                strategy.testMode = False
                before = Active()
                result = strategy.Run(["SBER"])
                added = Active() - before
                try:
                    assert result[0]["result"] == "success" and len(added) == 2, "grid was not posted as two pending orders"
                finally:
                    if added:
                        CLI("--close-orders", *added)
                        assert not (added & Active())

        Check("grid-2-live-cancel", GridLive)
        for name in ["scenario1.py", "scenario1a.py", "OrdersGridSetter/TKSOrdersGridSetter.py", "AnomalyVolumesDetector/TKSAVDetector.py"]:
            Check(name, lambda: Example(name))
    failed = sum(status != "PASS" for _, status in results)
    print(f"MATRIX cases={len(results)} failed={failed}", flush=True)
    if failed:
        raise RuntimeError("Matrix found failing cases")
