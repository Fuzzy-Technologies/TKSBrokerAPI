"""Manual sandbox acceptance for the installed candidate. Output contains case names and public status codes."""
import contextlib
import csv
import io
import json
import os
import runpy
import sys
import time
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import patch

import requests
from openpyxl import load_workbook

from tksbrokerapi import TKSBrokerAPI as api


def SingleAccount(client, rpc, account: str) -> bool:
    """Check the same default list that legacy --user-info uses for per-account margin reads."""

    response = rpc(client, "UsersService/GetAccounts")
    rows = response.get("accounts")

    if not isinstance(rows, list) or response.get("hasNext", False) is not False or response.get("nextPageToken", "") != "":
        raise RuntimeError("Incomplete sandbox account inventory")

    ids = {row["id"] for row in rows}

    if len(ids) != len(rows) or account not in ids or any(row.get("status") != "ACCOUNT_STATUS_OPEN" for row in rows):
        raise RuntimeError("Unexpected sandbox account inventory")

    return len(ids) == 1


def RejectInvalidLots(cli, positions) -> None:
    """Require a usage error and no broker request for explicit nonpositive sizes."""

    before = positions()

    with patch.object(requests.Session, "send", side_effect=AssertionError("unexpected broker request")) as send:
        for side in ("--buy", "--sell"):
            for size in ("0", "-1"):
                with contextlib.redirect_stderr(io.StringIO()) as diagnostics:
                    cli("-t", "SBER", side, size, expected=2)

                send.assert_not_called()
                assert "invalid lots" in diagnostics.getvalue().lower(), "missing lots diagnostic"

    assert positions() == before, "invalid size changed the position"


def MultiLotCandidates(catalogue: dict, allowed_instruments: frozenset[tuple[str, str]] | None) -> list[dict]:
    """Select eligible RUB listings before their prices or trading status are requested."""

    return [
        row for group in ("Shares", "Etfs") for row in catalogue[group].values()
        if row.get("currency") == "rub" and row.get("lot", 0) > 1
        and row.get("apiTradeAvailableFlag") and row.get("buyAvailableFlag") and row.get("sellAvailableFlag")
        and row.get("uid") and row.get("figi") and row.get("minPriceIncrement")
        and (allowed_instruments is None or (row["figi"], row["uid"]) in allowed_instruments)
    ]


def RunMatrix(client, rpc, *, expected_rejection=contextlib.nullcontext, allowed_instruments=None) -> bool:
    """Stop on first failure. Skip only --user-info when it would query other accounts.

    Return whether user info was exercised. The smoke command and CI emit
    a fixed skip code when the default account list has multiple entries.
    """

    account = client.accountId

    if (
        not __debug__ or os.environ.get("SANDBOX_TRADE") != "true"
        or not account or account != os.environ.get("TKS_ACCOUNT_ID")
        or client.server != "https://sandbox-invest-public-api.tbank.ru/rest"
    ):
        raise RuntimeError("Sandbox trading scope required")

    root = Path(__file__).resolve().parents[1] / "docs/examples"
    calls = []
    user_info = False
    writes_allowed = False
    rejected = False
    send = requests.Session.send

    def Send(session, request, **kwargs):
        """Forbid mutations in reporting and input-validation cases, even if the CLI catches errors."""

        nonlocal rejected
        method = request.url.rsplit("/", 1)[-1]

        if not request.url.startswith("https://sandbox-invest-public-api.tbank.ru/rest/"):
            rejected = True

            raise RuntimeError("Unexpected sandbox endpoint")

        if method.startswith(("Post", "Cancel", "Replace")) and (
            not writes_allowed or json.loads(request.body).get("accountId") != account
        ):
            rejected = True

            raise RuntimeError("Unapproved sandbox mutation")

        response = send(session, request, **kwargs)
        data = response.json()
        calls.append((method, response.status_code, data))

        return response

    def Check(label, action):
        """End the entire run on failure without leaking a private response or exception."""

        calls.clear()

        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                action()

            failed = [
                method for method, status, body in calls if not 200 <= status < 300
                and not (label == "user-info" and method == "GetMarginAttributes" and body.get("description") == "30051")
                and not (label == "marketable-buy-stop" and method == "PostStopOrder" and status == 400 and body.get("code") == 3)
            ]

            if rejected or failed:
                raise RuntimeError("Unexpected sandbox response")

        except Exception:  # noqa: BLE001 - expose the failing case name only.
            raise RuntimeError(f"FAIL {label}") from None

        print(f"CASE {label} | PASS", flush=True)

    def CLI(*args, expected=0):
        """Invoke the installed entry point and verify its exit status."""

        with patch.object(sys, "argv", ["tksbrokerapi", "--sandbox", *map(str, args)]):
            try:
                api.Main()
            except SystemExit as ex:
                if expected is not None:
                    if expected == "failure":
                        assert ex.code != 0, "CLI reported success"
                    else:
                        assert ex.code == expected, f"exit={ex.code} expected={expected}"
                return ex.code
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
        Path(output).unlink(missing_ok=True)
        CLI(*args, "--output", output, *(["--html"] if html else []))
        path = File(output)
        if marker:
            assert marker.casefold() in path.read_text().casefold(), "expected content missing"
        if html:
            File(path.with_suffix(".html"))

    def Active(stop=False):
        """Read a complete active order list from the selected account."""

        method, key, field = ("StopOrdersService/GetStopOrders", "stopOrders", "stopOrderId") if stop else ("OrdersService/GetOrders", "orders", "orderId")
        response = rpc(client, method, accountId=account, **({"status": "STOP_ORDER_STATUS_ACTIVE"} if stop else {}))
        rows = response.get(key, [])

        if (
            (response and key not in response) or not isinstance(rows, list)
            or response.get("hasNext", False) is not False or response.get("nextPageToken", "") != ""
        ):
            raise RuntimeError("Incomplete order list")

        keys = {row[field] for row in rows}

        if len(keys) != len(rows) or any(row.get("accountId", account) != account for row in rows):
            raise RuntimeError("Unverified order list")

        return keys

    def Money(value):
        return Decimal(value["units"]) + Decimal(value.get("nano", 0)) / Decimal(10**9)

    def SameListing(row, instrument):
        """Check all supplied native keys for the smoke run's preverified pair."""

        uid, figi = instrument["uid"], instrument["figi"]
        if row.get("instrumentUid") != uid and row.get("figi") != figi:
            return False

        if row.get("instrumentUid", uid) != uid or row.get("figi", figi) != figi:
            raise RuntimeError("Conflicting sandbox holding identifiers")

        return True

    def Positions(instrument=None):
        instrument = security if instrument is None else instrument
        rows = rpc(client, "OperationsService/GetPortfolio", accountId=account)["positions"]
        units = sum(
            Decimal(row["quantity"]["units"]) + Decimal(row["quantity"].get("nano", 0)) / 10**9
            for row in rows if SameListing(row, instrument)
        )
        return units / instrument["lot"]

    def Change(args, delta, instrument=None):
        instrument = security if instrument is None else instrument
        before = Positions(instrument)
        CLI("--uid", instrument["uid"], *args)
        for _ in range(8):
            if Positions(instrument) == before + delta:
                return
            time.sleep(0.5)
        raise AssertionError("unexpected position change")

    def ReservedPosition(instrument, limit, check_contract=False):
        """Close the free lot, leave the reserved lot alone, then cancel and close the rest."""

        position_figi = instrument["figi"]
        lot_size = instrument["lot"]
        def Snapshot(stage, total, reserved):
            """Poll separately delivered wallet and portfolio snapshots for the observed sandbox contract."""

            expected = (total * lot_size, (total - reserved) * lot_size, reserved * lot_size, reserved)
            for attempt in range(8):
                raw_positions = rpc(client, "OperationsService/GetPositions", accountId=account)
                raw_portfolio = rpc(client, "OperationsService/GetPortfolio", accountId=account)
                wallets = [item for item in raw_positions.get("securities", []) if SameListing(item, instrument)]
                holdings = [item for item in raw_portfolio["positions"] if SameListing(item, instrument)]
                assert len(wallets) <= 1 and len(holdings) <= 1, "duplicate positions in fresh account"
                wallet = wallets[0] if wallets else {}
                holding = holdings[0] if holdings else {}
                quantity, blocked_lots = holding.get("quantity"), holding.get("blockedLots")
                balance, blocked = wallet.get("balance"), wallet.get("blocked")
                try:
                    if wallet or total:
                        assert type(balance) is str and type(blocked) is str, "balance/blocked must be INT64 strings"
                    if holding or total:
                        for value in (quantity, blocked_lots):
                            assert isinstance(value, dict) and type(value.get("units")) is str, "missing quotation/units"
                            assert type(value.get("nano")) is int, "quotation.nano must be an integer"
                    observed = (
                        Money(quantity) if holding else 0, int(balance) if wallet else 0,
                        int(blocked) if wallet else 0, Money(blocked_lots) if holding else 0,
                    )
                    # The sandbox can clear both reserve fields while the passive sell remains active.
                    active_only = stage == "partial-close" and observed == (lot_size, lot_size, 0, 0)
                    assert active_only or observed == expected, "Unexpected reservation units"

                    return
                except (AssertionError, ValueError) as error:
                    if attempt == 7:
                        raise AssertionError(f"{stage}: {error}") from error
                    time.sleep(.5)

        assert Positions(instrument) == 0 and not Active(), "reservation scenario needs a flat account"
        if check_contract:
            Snapshot("flat-before", 0, 0)
        Change(["--buy", "2"], 2, instrument)
        if check_contract:
            Snapshot("bought", 2, 0)
        CLI("--uid", instrument["uid"], "--sell-limit", "1", limit)
        orders = Active()
        assert len(orders) == 1, "passive sell was not listed"
        order_id = orders.pop()
        try:
            order = rpc(client, "OrdersService/GetOrderState", accountId=account, orderId=order_id,
                        expected_figi=position_figi, expected_uid=instrument.get("uid"), expected_side="SELL")
            assert order["figi"] == position_figi
            assert order["direction"] == "ORDER_DIRECTION_SELL"
            assert int(order["lotsRequested"]) == 1 and int(order.get("lotsExecuted", 0)) == 0

            raw = rpc(client, "OperationsService/GetPositions", accountId=account)
            records = [item for item in raw.get("securities", []) if SameListing(item, instrument)]
            assert records, "purchased security absent from GetPositions"
            assert all(int(item.get("blocked", 0)) >= 0 for item in records), "invalid blocked securities"
            portfolio = rpc(client, "OperationsService/GetPortfolio", accountId=account)
            position = next(row for row in portfolio["positions"] if SameListing(row, instrument))
            assert Money(position["quantity"]) == 2 * instrument["lot"], "incorrect quantity before partial close"
            assert not position.get("blockedLots") or Money(position["blockedLots"]) >= 0, "invalid blocked lots"

            if check_contract:
                Snapshot("reserved", 2, 1)

            before_close = len(calls)
            Change(["--close-trade"], -1, instrument)
            submitted = [body for method, _, body in calls[before_close:] if method == "PostOrder"]
            assert len(submitted) == 1 and int(submitted[0]["lotsRequested"]) == 1
            fill = rpc(client, "OrdersService/GetOrderState", accountId=account, orderId=submitted[0]["orderId"],
                       expected_figi=position_figi, expected_uid=instrument.get("uid"), expected_side="SELL")
            assert fill["figi"] == position_figi and int(fill.get("lotsExecuted", 0)) == 1
            assert order_id in Active(), "partial close removed the original passive sell"
            if check_contract:
                Snapshot("partial-close", 1, 1)

            before_close = len(calls)
            CLI("--close-trades", instrument["uid"])
            assert all(method != "PostOrder" for method, _, _ in calls[before_close:]), "fully reserved close sent an order"
            assert Positions(instrument) == 1 and order_id in Active()
            if check_contract:
                CLI("--close-order", order_id)
                for _ in range(8):
                    cancelled = rpc(client, "OrdersService/GetOrderState", accountId=account, orderId=order_id,
                                    expected_figi=position_figi, expected_uid=instrument.get("uid"), expected_side="SELL")
                    if cancelled["executionReportStatus"] == "EXECUTION_REPORT_STATUS_CANCELLED" and order_id not in Active():
                        break
                    time.sleep(.5)
                else:
                    raise AssertionError("sandbox did not confirm cancellation")
                assert int(cancelled["lotsRequested"]) == 1 and int(cancelled["lotsExecuted"]) == 0
                Snapshot("released", 1, 0)
            CLI("--uid", instrument["uid"], "--close-all")
            for _ in range(10):
                if Positions(instrument) == 0 and order_id not in Active():
                    break
                time.sleep(.5)
            else:
                raise AssertionError("cancel-and-close did not flatten the position")
            if check_contract:
                Snapshot("flat-after", 0, 0)
        finally:
            if order_id in Active():
                CLI("--close-order", order_id)

    def ReserveMultipleUnitsPerLot():
        """Select an affordable RUB instrument with multiple units per lot and executable quotes."""

        preferred = ("GAZP", "MTSS", "MOEX", "ALRS", "NLMK", "AFKS", "SNGS", "VTBR")
        rank = {ticker: index for index, ticker in enumerate(preferred)}
        candidates = MultiLotCandidates(client.iList, allowed_instruments)
        candidates.sort(key=lambda row: rank.get(row["ticker"], len(rank)))
        for start in range(0, len(candidates), 100):
            group = candidates[start:start + 100]
            response = rpc(client, "MarketDataService/GetTradingStatuses", instrumentId=[row["uid"] for row in group])
            available = {
                item["instrumentUid"] for item in response["tradingStatuses"] if item.get("apiTradeAvailableFlag")
                and item.get("marketOrderAvailableFlag") and item.get("limitOrderAvailableFlag")
            }
            for row in group:
                if row["uid"] not in available:
                    continue
                quote = rpc(client, "MarketDataService/GetOrderBook", instrumentId=row["uid"], depth=1)
                if not quote.get("bids") or not quote.get("asks"):
                    continue
                bid, ask = quote["bids"][0], quote["asks"][0]
                if int(bid["quantity"]) < 2 or int(ask["quantity"]) < 2:
                    continue
                ask_price, bid_price = Money(ask["price"]), Money(bid["price"])
                tick = Money(row["minPriceIncrement"])
                if not (0 < tick <= bid_price <= ask_price and ask_price * row["lot"] * 2 < 80000):
                    continue
                target = ((ask_price * Decimal("1.02") // tick) + 1) * tick
                if quote.get("limitUp") and Money(quote["limitUp"]) > 0:
                    target = min(target, (Money(quote["limitUp"]) // tick) * tick)
                if target <= ask_price + tick:
                    continue
                ReservedPosition(row, str(target), check_contract=True)
                return

        raise AssertionError(f"No affordable multi-unit lot had two-sided depth among {len(candidates)} candidates")

    def Pending(args, stop, cancel):
        before = Active(stop)
        CLI("--uid", security["uid"], *args)
        added = Active(stop) - before
        assert len(added) == 1, "expected one new active order"
        CLI(cancel, *added)
        assert not (Active(stop) & added), "order remains after cancellation"

    def History():
        CLI("-t", "SBER:TQBR", "-gh", "-3", "--interval", "hour", "--output", "candles.csv")
        rows = list(csv.reader(File("candles.csv").open()))
        assert len(rows) > 2 and all(len(row) == 7 for row in rows), "invalid OHLCV"
        shared = sum(
            row.get("ticker") == "SBER" or row.get("figi") == figi
            for section in client.iList.values() for row in section.values()
        ) > 1
        CLI("-f", figi, "--history", "-3", "--only-missing", "--output", "candles.csv", expected=8 if shared else 0)
        if shared:
            assert list(csv.reader(File("candles.csv").open())) == rows, "unidentified CSV was modified"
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
            CLI("-hu", "SBER:TQBR", "--interval", "hour", "-ds", "-2", "--crontab", "* * * * *",
                "-wa", "813", "-wn", "1", "--csv-sep", ";", "--output", "updates")
        assert ";" in File("updates/SBER%3ATQBR_hour.csv").read_text().splitlines()[0]

    def Example(name):
        initialize = api.TinkoffBrokerServer.__init__
        initialized = []

        def Init(self, *args, **kwargs):
            assert kwargs.get("sandbox") is True, "example did not select sandbox"
            initialize(self, *args, **kwargs)
            assert self.accountId == account
            initialized.append(type(self).__name__)

        with patch.object(api.TinkoffBrokerServer, "__init__", Init):
            if "/" not in name:
                runpy.run_path(str(root / name), run_name="__main__")
                assert initialized, "no broker client created"
                return

            import yaml

            script = root / name
            config = yaml.safe_load(script.with_name("config.yaml").read_text())
            assert config["sandbox"] is True
            config.update(tickers=["SBER:TQBR"], infiniteWorkMode=False)
            config_path = Path(f"{script.stem}-qa.yaml")
            config_path.write_text(yaml.safe_dump(config))
            scenario = runpy.run_path(str(script))
            run = scenario["TradeScenario"].Run
            worker_results = []

            def RunAndRecord(worker, *args, **kwargs):
                result = run(worker, *args, **kwargs)
                worker_results.extend(result)
                return result

            with patch.object(scenario["TradeScenario"], "Run", RunAndRecord):
                scenario["TradeManager"](config=str(config_path), secrets=str(script.with_name("secrets.example.yaml")))
            assert "TinkoffBrokerServer" in initialized and "TradeScenario" in initialized
            outcomes = {"partial", "cancel"} if script.stem == "TKSAVDetector" else {"success"}
            assert len(worker_results) == 1 and worker_results[0]["result"] in outcomes, "unexpected worker result"

    figi = "BBG004730N88"
    with patch.object(requests.Session, "send", Send):
        for label, args, marker, html in [
            ("catalog", ["-l", "--no-cache"], "SBER", False),
            ("search", ["-s", "SBER", "--tag", "QA", "-v", "30"], "SBER", True),
            ("info", ["-f", figi, "-i"], "SBER", True),
            ("prices", ["-p", "SBER:TQBR", "GAZP:TQBR"], "GAZP", False),
            ("accounts", ["-a"], account, False),
            ("limits", ["-w", "--account-id", account], None, False),
            ("user-info", ["-u"], None, False),
            ("deals", ["-d", "today", "--no-canceled"], None, True),
            *[(name, ["--" + name], None, False) for name in ("overview", "overview-digest", "overview-positions", "overview-orders", "overview-analytics", "overview-calendar")],
        ]:
            if label == "user-info":
                user_info = SingleAccount(client, rpc, account)

                if not user_info:
                    continue

            Check(label, partial(Report, label, args, marker=marker, html=html))
        Check("price", lambda: CLI("-t", "SBER:TQBR", "--depth", "5", "--price"))
        Check("catalog-xlsx", lambda: (CLI("-x"), File("dump.sandbox.xlsx")))
        bond = next(row["uid"] for row in client.iList["Bonds"].values() if row.get("ticker","").startswith("SU") and row.get("apiTradeAvailableFlag"))
        Check("bonds-xlsx", lambda: Report("bond", ["-b", bond], "xlsx"))
        Check("coupon-calendar", lambda: Report("coupons", ["-c", bond]))
        Check("history+increment", History)
        for mode in ("i", "ni"):
            Check("chart-" + mode, partial(Chart, mode))
        Check("updater-one-cycle", Updater)
        Check("bad-price-no-instrument", lambda: CLI("--price", expected=2))
        Check("bad-buy-limit-arity", lambda: CLI("--buy-limit", "1", expected=2))
        Check("bad-empty-trade", lambda: CLI("--trade", expected="failure"))
        Check("bad-stop-arity", lambda: CLI("--sell-stop", "1", "2", "0", "SL", "Undefined", "extra", expected="failure"))
        Check("missing-csv", lambda: CLI("--load-history", "absent-source.csv", expected=9))
        Check("missing-csv-with-chart", lambda: CLI("--load-history", "absent-source.csv", "--render-chart", "ni", expected=9))
        client.figi = figi
        security = client.SearchByFIGI(requestPrice=True)
        price = Decimal(str(security["currentPrice"]["lastPrice"]))
        tick = Decimal(str(security["step"]))
        low, high = [str((price * k // tick) * tick) for k in (Decimal(".99"), Decimal("1.01"))]
        writes_allowed = True
        Check("blocked-partial-full-and-release", lambda: ReservedPosition(security, high))
        Check("blocked-multiple-units-per-lot", ReserveMultipleUnitsPerLot)
        for label, args, delta in [
            ("buy", ["--buy", "1"], 1), ("sell", ["--sell", "1"], -1),
            ("trade-buy", ["--trade", "Buy", "1"], 1),
            ("buy-limit-cross", ["--buy-limit", "1", high], 1),
        ]:
            Check(label, partial(Change, args, delta))
        def Crossing(direction):
            bound = Decimal(high if direction == "buy" else low)
            CLI("--uid", security["uid"], "--" + direction + "-limit", "1", str(bound))
            order = next(body for method, _, body in calls if method == "PostOrder")
            for _ in range(12):
                state = rpc(client, "OrdersService/GetOrderState", accountId=account, orderId=order["orderId"],
                            expected_figi=figi, expected_uid=security.get("uid"), expected_side=direction.upper())
                if state["executionReportStatus"] == "EXECUTION_REPORT_STATUS_FILL":
                    break
                time.sleep(0.5)
            assert int(state["lotsExecuted"]) == 1
            prices = [Money(stage["price"]) for stage in state.get("stages", [])]
            if not prices:
                prices = [Money(state["executedOrderPrice"])]
            assert all(0 < price <= bound if direction == "buy" else price >= bound for price in prices), "fill outside limit"

        Check("buy-limit-price", lambda: Crossing("buy"))
        Check("sell-limit-price", lambda: Crossing("sell"))

        Check("invalid-lots-no-submission", partial(RejectInvalidLots, CLI, Positions))
        Check("omitted-lots-default-one", lambda: Change(["--buy"], 1))

        def Trigger():
            """Only this one marketable buy stop may return an explicit validation rejection."""

            before = Positions()

            with expected_rejection():
                exit_code = CLI("--uid", security["uid"], "--buy-stop", "1", low, "0", "SL", expected=None)

            status, body = next((status, body) for method, status, body in calls if method == "PostStopOrder")
            if status == 400 and body.get("code") == 3:
                assert exit_code != 0 and not body.get("stopOrderId") and Positions() == before
                return
            assert 200 <= status < 300 and exit_code == 0
            stop = body["stopOrderId"]
            for _ in range(15):
                if Positions() == before + 1:
                    assert stop not in Active(True)
                    return
                time.sleep(1)
            if stop in Active(True):
                CLI("--cancel-order", stop)
                assert stop not in Active(True)
                return
            raise AssertionError("stop disappeared without confirmed fill")

        Check("marketable-buy-stop", Trigger)
        for label, args, stop, cancel in [
            ("buy-limit", ["--buy-limit", "1", low], False, "--close-order"),
            ("sell-limit", ["--sell-limit", "1", high], False, "--cancel-orders"),
            ("buy-stop", ["--buy-stop", "1", high], True, "--cancel-order"),
            ("sell-stop", ["--sell-stop", "1", low, "0", "SL"], True, "--close-orders"),
            ("order-generic", ["--order", "Buy", "Limit", "1", low], False, "--close-order"),
        ]:
            Check(label, partial(Pending, args, stop, cancel))
        def Close(args):
            if not Positions():
                Change(["--buy", "1"], 1)
            CLI(*args)
            for _ in range(8):
                if not Positions(): return
                time.sleep(.5)
            raise AssertionError("position remains")
        for label, args in [("close-trade", ["-f", figi, "--close-trade"]), ("close-trades", ["--close-trades", security["uid"]]), ("close-all", ["--close-all", "shares", "orders"])]:
            Check(label, partial(Close, args))
        def GridLive():
            name = "OrdersGridSetter/TKSOrdersGridSetter.py"
            initialize = api.TinkoffBrokerServer.__init__
            def Init(self, *args, **kwargs):
                assert kwargs.get("sandbox") is True, "example did not select sandbox"
                initialize(self, *args, **kwargs)
                assert self.accountId == account
            with patch.object(api.TinkoffBrokerServer, "__init__", Init):
                strategy = runpy.run_path(str(root / name))["TradeScenario"](userToken=None, userAccount=account, userName="QA", comment="", pipelineId=1)
                strategy.count = 2
                strategy.testMode = False
                before = Active()
                result = strategy.Run(["SBER:TQBR"])
                added = Active() - before
                try:
                    assert result[0]["result"] == "success" and len(added) == 2, "grid was not posted as two pending orders"
                finally:
                    if added:
                        CLI("--close-orders", *added)
                        assert not (added & Active())

        Check("grid-2-live-cancel", GridLive)
        for name in ["scenario1.py", "scenario1a.py", "OrdersGridSetter/TKSOrdersGridSetter.py", "AnomalyVolumesDetector/TKSAVDetector.py"]:
            Check(name, partial(Example, name))

    return user_info
