"""The testnet checks of issue #30, against a small stand-in for the exchange. Nothing here goes online.

The stand-in follows a rule the test picks (which price the stop's minimum is checked at, and so on): the
checks have to name that rule, whichever it is."""

import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from decimal import Decimal
from unittest import mock

import check_opoco_testnet as check
from _load import load

D = Decimal
budget = load("trader-budget", "size")
EXCHANGE_INFO = {"symbols": [{"symbol": "BTCUSDT", "ocoAllowed": True, "otoAllowed": True, "opoAllowed": True, "filters": [
    {"filterType": "PRICE_FILTER", "tickSize": "0.01000000"}, {"filterType": "LOT_SIZE", "stepSize": "0.00001000"},
    {"filterType": "NOTIONAL", "minNotional": "5.00000000"}]}]}   # the testnet's own, 2026-12-25


class Exchange(object):
    BID, ASK, AVG = D("49485.26"), D("49485.27"), D("49470.04")

    def __init__(self, basis="stop", fok=True, gap="FILLED", dips=True, taker="0"):
        self.basis, self.fok, self.gap, self.dips, self.taker = basis, fok, gap, dips, taker
        self.free, self.orders, self.lists, self.calls = D(1), {}, {}, []

    def urlopen(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        path = url.path.replace("/api/v3/", "")
        self.calls.append((request.method, url.hostname, path, q))
        try:
            answer = getattr(self, (request.method + "_" + path).replace("/", "_"))(q)
        except ValueError as e:
            body = io.BytesIO(json.dumps({"code": -2010, "msg": str(e)}).encode())
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, body)
        return contextlib.closing(io.BytesIO(json.dumps(answer).encode()))

    def GET_time(self, q): return {"serverTime": 1798183736947}
    def GET_exchangeInfo(self, q): return EXCHANGE_INFO
    def GET_ticker_bookTicker(self, q): return {"bidPrice": str(self.BID), "askPrice": str(self.ASK)}
    def GET_ticker_price(self, q): return {"price": str(self.ASK)}
    def GET_avgPrice(self, q): return {"price": str(self.AVG)}
    def GET_account(self, q): return {"balances": [{"asset": "BTC", "free": str(self.free), "locked": "0"}]}
    def GET_account_commission(self, q): return {"standardCommission": {"taker": self.taker, "maker": self.taker}}
    def GET_myTrades(self, q): return []
    def GET_order(self, q): return self.orders[int(q["orderId"])]
    def GET_orderList(self, q): return self.lists[int(q["orderListId"])]
    def GET_openOrderList(self, q): return [x for x in self.lists.values() if x["listOrderStatus"] == "EXECUTING"]

    def DELETE_orderList(self, q):
        row = self.lists[int(q["orderListId"])]
        if row["listOrderStatus"] != "EXECUTING":
            raise ValueError("Unknown order sent.")
        row["listOrderStatus"] = "ALL_DONE"
        return row

    def POST_order(self, q):
        self.free -= D(q["quantity"])
        return {}

    def POST_orderList_opoco(self, q):
        limit, stop, target = (D(q[k]) for k in ("workingPrice", "pendingBelowStopPrice", "pendingAbovePrice"))
        qty = D(q["workingQuantity"])
        if not target > self.ASK > stop:
            raise ValueError("The relationship of the prices for the orders is not correct.")
        if limit * qty < 5 or limit > self.AVG * D("1.2"):
            raise ValueError("Filter failure")
        if q["workingTimeInForce"] == "FOK" and not self.fok:
            raise ValueError("Time in force is not supported.")
        n = len(self.orders)
        legs = [{"orderId": n + i, "type": t, "status": s, "timeInForce": q["workingTimeInForce"], "origQty": str(qty),
                 "executedQty": "0"} for i, (t, s) in enumerate(
                     (("LIMIT", "NEW"), ("LIMIT_MAKER", "PENDING_NEW"), ("STOP_LOSS", "PENDING_NEW")))]
        self.orders.update((o["orderId"], o) for o in legs)
        row = self.lists[n] = {"orderListId": n, "symbol": "BTCUSDT", "listClientOrderId": q["listClientOrderId"],
                               "listStatusType": "EXEC_STARTED", "listOrderStatus": "EXECUTING"}
        reports = [dict(o) for o in legs]
        if limit >= self.ASK or self.dips:
            self.fill(row, legs, qty, limit, stop, target)
        return {"orderListId": n, "orderReports": reports}

    def fill(self, row, legs, qty, limit, stop, target):
        self.free += qty
        legs[0].update(status="FILLED", executedQty=str(qty))
        small = min(target, stop if self.basis == "stop" else self.AVG) * qty < 5
        small = small or stop < self.AVG * D("0.8")   # PERCENT_PRICE_BY_SIDE, should it read the stop price
        past = limit < stop
        if small or (past and self.gap == "EXPIRED"):
            for leg in legs[1:]:
                leg.update(status="EXPIRED", expiryReason="REJECTED")
        elif past:
            legs[1]["status"], legs[2]["status"] = "EXPIRED", self.gap
            self.free -= qty
        else:
            legs[1]["status"] = legs[2]["status"] = "NEW"
        if legs[2]["status"] != "NEW":
            row.update(listStatusType="ALL_DONE", listOrderStatus="ALL_DONE")


class Checks(unittest.TestCase):
    def run_checks(self, exchange, *args, minutes=1):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state", "out.json")
            a = mock.Mock(dry_run=False, checks=list(args) or list(check.CHECKS), gap_minutes=minutes, out=path)
            net = check.Testnet("the-key", "the-secret", urlopen=exchange.urlopen)
            self.out = io.StringIO()
            with contextlib.redirect_stdout(self.out):
                self.code = check.run(net, a, sleep=lambda s: None)
            with open(path, encoding="utf-8") as fh:
                self.text = fh.read()
        return list(json.loads(self.text)["answers"].values())

    def test_a_stop_checked_at_its_own_price_is_told_from_one_checked_at_the_market(self):
        for taker in ("0", "0.00100000"):
            self.assertRegex(self.run_checks(Exchange("stop", taker=taker))[0], r"^the stop price \(same quantity")
            self.assertRegex(self.run_checks(Exchange("average", taker=taker))[0], r"^the average or last price, not")

    def test_the_statuses_of_refused_exits_are_reported_on_either_rule(self):
        for basis in ("stop", "average"):
            self.assertEqual(self.run_checks(Exchange(basis))[1],
                             "take-profit EXPIRED (REJECTED), stop EXPIRED (REJECTED); list ALL_DONE / ALL_DONE; "
                             "the Coin is free again")

    def test_a_price_already_past_the_stop(self):
        self.assertRegex(self.run_checks(Exchange(gap="FILLED"))[2], "^the stop sells at once")
        self.assertRegex(self.run_checks(Exchange(gap="EXPIRED"))[2], "^the stop is refused or expires")
        exchange = Exchange(dips=False)
        self.assertRegex(self.run_checks(exchange)[2], "^no answer: the entry below the market did not fill in 2 tries")
        self.assertEqual(self.code, 1)

    def test_fok_accepted_or_refused(self):
        self.assertRegex(self.run_checks(Exchange())[3], r"^accepted; entry FILLED; take-profit NEW, stop NEW; bought ")
        self.assertRegex(self.run_checks(Exchange(fok=False))[3], r"^refused: Time in force is not supported\.")

    def test_the_fok_check_sends_exactly_what_the_budget_writes(self):
        m = check.read_market(check.Testnet(urlopen=Exchange().urlopen))
        order = check.build("fok", m, D(0))
        prices = [D(order[k]) for k in ("workingPrice", "pendingBelowStopPrice", "pendingAbovePrice", "workingQuantity")]
        self.assertEqual(budget.entry_order("BTCUSDT", *prices, 480, m)["order"], order)

    def test_nothing_is_left_open_or_held(self):
        for exchange in (Exchange(), Exchange(gap="EXPIRED"), Exchange(dips=False)):
            self.run_checks(exchange)
            self.assertEqual(exchange.GET_openOrderList({}), [])
            self.assertLess(abs(exchange.free - 1) * exchange.BID, 6)   # at most a remainder too small to sell

    def test_only_the_testnet_is_asked_and_no_secret_is_shown_or_kept(self):
        exchange = Exchange()
        self.run_checks(exchange)
        self.assertEqual({host for _, host, _, _ in exchange.calls}, {"testnet.binance.vision"})
        for text in (self.text, self.out.getvalue()):
            self.assertNotIn("the-key", text)
            self.assertNotIn("the-secret", text)

    def test_the_signature_is_the_one_in_binances_own_example(self):
        # rest-api.md, SIGNED Endpoint Examples, HMAC Keys: Binance's published sample secret
        net = check.Testnet(secret="NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j")
        self.assertEqual(net.sign("symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
                                  "&recvWindow=5000&timestamp=1499827319559"),
                         "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71")

    def test_without_a_key_it_sends_nothing(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"BINANCE_TESTNET_KEY": "", "BINANCE_TESTNET_SECRET": ""}):
            with contextlib.redirect_stderr(err):
                self.assertEqual(check.main([]), 2)
        self.assertIn("Set BINANCE_TESTNET_KEY", err.getvalue())


if __name__ == "__main__":
    unittest.main()
