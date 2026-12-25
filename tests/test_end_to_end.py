import contextlib
import gzip
import io
import json
import os
import shutil
import socket
import tempfile
import unittest
from unittest import mock

from _load import FIX, load

scan = load("trader-scanner", "scan")
entry = load("trader-entry", "entry")
exit_plan = load("trader-exit", "exit")
timemachine = load("trader-timemachine", "timemachine")
size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
alerts = load("trader-alerts", "alerts")

THREE_DAYS = os.path.join(FIX, "binance", "2026-12")        # the core five's 5m bars, Dec 20 to 22 2026
SIXTY_DAYS = os.path.join(FIX, "binance", "2026-12-60d")    # BTCUSDT's 5m bars, Oct 20 to Dec 22 2026
CORE_FIVE = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT")
BAR_MS = 5 * 60000
ms = ticket.parse_moment


class RecordedDay(unittest.TestCase):
    """December 22 2026 through the command lines of the Order Path skills and the alerts, each reading the
    trader files the ones before it wrote."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        os.mkdir("trader")
        self.write("trader/config.json", {"budget": 5000})
        os.mkdir("market")
        shutil.copy(os.path.join(THREE_DAYS, "exchangeInfo.json"), "market")
        for pair in CORE_FIVE:
            folder = SIXTY_DAYS if pair == "BTCUSDT" else THREE_DAYS
            shutil.copy(os.path.join(folder, "klines-%s-5m.json.gz" % pair), "market")
        with gzip.open("market/klines-BTCUSDT-5m.json.gz", "rb") as fh:
            self.closes = {row[0] + BAR_MS: row[4] for row in json.load(fh)["klines"]}
        for name in ("socket", "create_connection", "getaddrinfo"):
            blocked = mock.patch.object(socket, name, side_effect=AssertionError("the test went online"))
            blocked.start()
            self.addCleanup(blocked.stop)

    def write(self, path, doc):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def run_at(self, time, script, *argv, expect=0, stdin="", offline=("--offline", "market")):
        """What a command said at a UTC time of the day. No order book was recorded for it, so the last price
        and both sides of the book are the close of the last whole BTCUSDT bar."""
        now = "2026-12-22 %sZ" % time
        last = self.closes[ms(now) // BAR_MS * BAR_MS]
        self.write("market/ticker-price.json", [{"symbol": "BTCUSDT", "price": last}])
        self.write("market/ticker-bookTicker.json", [{"symbol": "BTCUSDT", "bidPrice": last, "bidQty": "3",
                                                      "askPrice": last, "askQty": "3"}])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", io.StringIO(stdin)):
            code = script.main([*argv, *offline, "--now", now])
        said = out.getvalue() + err.getvalue()
        self.assertEqual(code, expect, said)
        return said

    def place(self, time, proposal):
        """(refused, words): the broker's order tool, called over MCP as Claude does once its prompt is allowed."""
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "place_order_list", "arguments": proposal}}
        result = json.loads(self.run_at(time, ticket, "mcp", stdin=json.dumps(call) + "\n"))["result"]
        return result["isError"], result["content"][0]["text"]

    def log(self):
        return self.read("trader/state/broker.json")["orders"]

    def test_a_breakout_goes_from_the_scan_to_its_paper_stop(self):
        # the 15:35 bar is the first to close above the Opening Range high, 45510
        self.run_at("15:40", scan, "orb", "--pairs", ",".join(CORE_FIVE))
        self.assertRegex(self.run_at("15:40", entry, "watchlist"), r"BTCUSDT +triggered +2026-12-22T15:40:00Z +45594.83")
        self.run_at("15:40", entry, "check", "BTCUSDT", "--write")
        self.run_at("15:41", exit_plan, "plan", "--write")
        self.run_at("15:41", timemachine, "run", "--write")
        replay = self.read("trader/timemachine.json")
        self.assertEqual((replay["symbol"], replay["stop"], replay["take_profit"]), ("BTCUSDT", "45379.10", "46417.81"))
        self.assertEqual((replay["pool"]["usable"], replay["replays"]["counts"]),
                         (60, {"take_profit": 1796, "stop": 7976, "open": 228}))

        # one Order List, and a risk PASS for its Fingerprint
        self.run_at("15:42", size, "--write")
        order, = self.read("trader/orders.json")["orders"]
        proposal = {name: order[name] for name in ("kind", "order", "max_hold_minutes")}
        self.assertEqual(proposal, {
            "kind": "entry",
            "order": {"symbol": "BTCUSDT", "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
                      "workingPrice": "45617.63", "workingQuantity": "0.08220", "pendingSide": "SELL",
                      "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "46417.81",
                      "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "45379.10"},
            "max_hold_minutes": 480})
        self.run_at("15:42", check)
        verdict, = self.read("trader/state/risk.json")["results"]
        self.assertEqual((verdict["verdict"], verdict["fingerprint"]), ("PASS", "dddcf880ab9f291e"))

        # no yes, nothing placed: neither the order tool nor "ok" gets past the broker
        refused, said = self.place("15:42", proposal)
        self.assertTrue(refused)
        self.assertIn("there is no open yes from today for exactly this order", said)
        self.assertIn("Not recorded", self.run_at("15:42", ticket, "approve", "--index", "1", "--reply", "ok", expect=1))
        self.assertFalse(os.path.exists("trader/state/broker.json"))
        self.assertFalse(os.path.exists("trader/portfolio.json"))

        # an approved one is recorded, and filled on paper at the ask
        self.run_at("15:42", ticket, "approve", "--index", "1", "--reply", "yes")
        approved, = self.log()
        self.assertEqual((approved["status"], approved["reply"], approved["fingerprint"]),
                         ("approved", "yes", "dddcf880ab9f291e"))
        refused, said = self.place("15:42", proposal)
        self.assertFalse(refused, said)
        self.assertEqual([record["status"] for record in self.log()], ["approved", "placed", "filled"])
        position, = self.read("trader/portfolio.json")["positions"]
        self.assertEqual((position["symbol"], position["qty"]), ("BTCUSDT", "0.08211780"))     # less the 0.1% fee

        # the 16:10 bar is the first to reach the stop: the alert rings once it closed, not before
        self.run_at("15:42", alerts, "add", "--from-plan", offline=())    # it reads no price
        self.assertIn("Nothing rang", self.run_at("16:10", alerts, "check", expect=1))
        self.assertIn("BTCUSDT is at 45258.19, at or below the stop 45379.10 of order list 1", self.run_at("16:15", alerts, "check"))

        # the broker, asked only at the end of the day, records the exit at that bar
        self.run_at("23:55", ticket, "catch-up")
        closed = self.log()[-1]
        self.assertEqual((closed["status"], closed["outcome"], closed["exit_ms"]),
                         ("closed", "stop", ms("2026-12-22 16:10Z")))
        # bought 0.08220 at 45594.83; sold 0.08211 at the stop less 0.05% slippage, less the 0.1% fee
        self.assertEqual(closed["pnl"], "-27.40437881")
        portfolio = self.read("trader/portfolio.json")
        self.assertEqual((portfolio["positions"], portfolio["cash"]), ([], "4972.59562119"))


if __name__ == "__main__":
    unittest.main()
