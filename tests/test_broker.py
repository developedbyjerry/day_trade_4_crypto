import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from unittest import mock

from _load import FIX, ROOT, load

ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")

BINANCE = os.path.join(FIX, "binance", "2026-12")
TICKET = os.path.join(ROOT, "trader-broker", "ticket.py")
NOW = "2026-12-22 15:42Z"
# the budget's Order List (test_risk.py has its figures): Net Risk 29.278538812549, cost 3749.769186 at the limit
ENTRY = {"kind": "entry",
         "order": {"symbol": "BTCUSDT", "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
                   "workingPrice": "45617.63", "workingQuantity": "0.08220", "pendingSide": "SELL",
                   "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "46417.81",
                   "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "45379.10"},
         "max_hold_minutes": 480}
NET_RISK = "29.27853881"
FLATTEN = {"kind": "flatten", "order": {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.08211"},
           "cancel_order_list_id": 1}


def ms(text):
    return ticket.parse_moment(text)


class Command(unittest.TestCase):
    """The broker's command line and its order tool, in a temporary project with its own market answers.
    Lock 1 is always trader-risk's own command, never a verdict written by hand."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        os.mkdir("market")
        for name in ("exchangeInfo.json", "klines-BTCUSDT-5m.json.gz"):
            shutil.copy(os.path.join(BINANCE, name), "market")
        self.book()
        self.config()
        self.orders(dict(ENTRY, why="Opening Range breakout", plan={"net_risk": "1.00000000"}))

    def write(self, path, doc):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def config(self, **over):
        self.write("trader/config.json", dict({"budget": 5000}, **over))

    def orders(self, *proposals):
        self.write("trader/orders.json", {"orders": list(proposals)})

    def book(self, ask="45600.00", ask_qty="3", bid="45599.99", last="45593.24"):
        self.write("market/ticker-price.json", [{"symbol": "BTCUSDT", "price": last}])
        self.write("market/ticker-bookTicker.json", [{"symbol": "BTCUSDT", "bidPrice": bid, "bidQty": "3",
                                                      "askPrice": ask, "askQty": ask_qty}])

    def bars(self, *rows, start="2026-12-22 15:40Z", end="2026-12-23 12:00Z"):
        """Klines of our own: (minutes after start, open, high, low, close)."""
        if os.path.exists("market/klines-BTCUSDT-5m.json.gz"):
            os.remove("market/klines-BTCUSDT-5m.json.gz")
        first = ms(start)
        self.write("market/klines-BTCUSDT-5m.json", {"start_ms": first, "end_ms": ms(end), "klines": [
            [first + at * 60000, o, h, l, c, "1", first + at * 60000 + 299999, "1"] for at, o, h, l, c in rows]})

    def run_ticket(self, *argv, now=NOW):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ticket.main(list(argv) + ["--offline", "market", "--now", now])
        return code, out.getvalue(), err.getvalue()

    def risk(self, now=NOW):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return check.main(["--offline", "market", "--now", now])

    def approve(self, reply="yes", now=NOW):
        return self.run_ticket("approve", "--index", "1", "--reply", reply, now=now)

    def call_tool(self, proposal=ENTRY, now=NOW):
        """(refused, words): the order tool called over MCP, as Claude does once its prompt is allowed."""
        lines = [json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                             "params": {"name": "place_order_list", "arguments": proposal}}) + "\n"]
        out = io.StringIO()
        ticket.serve(lambda: ticket.Desk("trader", ticket.FixtureSource("market"), ms(now), "market"), lines, out)
        result = json.loads(out.getvalue())["result"]
        return result["isError"], result["content"][0]["text"]

    def place(self, now=NOW):
        """All three Locks for the first order, and what the tool said."""
        self.assertEqual(self.risk(now), 0)
        self.assertEqual(self.approve(now=now)[0], 0)
        refused, said = self.call_tool(self.proposal(), now)
        self.assertFalse(refused, said)
        return said

    def proposal(self):
        order = self.read("trader/orders.json")["orders"][0]
        return {name: value for name, value in order.items() if name not in ("why", "plan")}

    def log(self):
        return self.read("trader/state/broker.json")["orders"]

    def statuses(self):
        return [record["status"] for record in self.log()]

    def portfolio(self):
        return self.read("trader/portfolio.json")


class TheThreeLocks(Command):
    def test_lock_1_refuses_without_a_risk_pass(self):
        code, out, _ = self.run_ticket("show")
        self.assertEqual(code, 1)
        self.assertIn("NOT READY: trader-risk has not checked it", out)
        self.assertNotIn("Reply \"yes\"", out)
        code, _, err = self.approve()
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)
        self.assertTrue(self.call_tool()[0])
        self.assertFalse(os.path.exists("trader/state/broker.json"))

    def test_lock_1_refuses_a_block_an_edit_and_yesterday(self):
        self.config(max_loss_per_trade_usdt=20)
        self.risk()
        self.assertIn("BLOCKED by trader-risk: net risk", self.run_ticket("show")[1])
        self.config()
        self.risk()
        edited = copy.deepcopy(ENTRY)
        edited["order"]["pendingBelowStopPrice"] = "45379.00"
        self.orders(edited)
        self.assertIn("not in the last risk check", self.run_ticket("show")[1])
        self.orders(ENTRY)
        self.assertEqual(self.run_ticket("show")[0], 0)
        code, out, _ = self.run_ticket("show", now="2026-12-23 00:00Z")
        self.assertEqual(code, 1)
        self.assertIn("from 2026-12-22, not today", out)

    def test_lock_1_needs_net_risk_in_an_entrys_pass(self):
        self.risk()
        risk = self.read("trader/state/risk.json")
        risk["results"][0]["net_risk"] = None
        self.write("trader/state/risk.json", risk)
        self.assertIn("carries no Net Risk", self.run_ticket("show")[1])

    def test_lock_2_refuses_without_an_explicit_yes(self):
        self.risk()
        refused, said = self.call_tool()
        self.assertTrue(refused)
        self.assertIn("no open yes", said)
        code, out, _ = self.approve("sure")
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", out)
        self.assertTrue(self.call_tool()[0])
        self.assertFalse(os.path.exists("trader/portfolio.json"))

    def test_lock_3_denied_places_nothing_and_closes_the_order_for_the_day(self):
        self.risk()
        self.approve()
        code, out, _ = self.run_ticket("result", "--index", "1", "--status", "denied")
        self.assertEqual(code, 0)
        self.assertIn("Nothing was placed", out)
        self.assertEqual(self.statuses(), ["approved", "denied"])
        self.assertIn("already denied", self.call_tool()[1])
        self.risk("2026-12-22 15:43Z")
        self.assertIn("DONE: denied", self.run_ticket("show", now="2026-12-22 15:44Z")[1])
        self.assertFalse(os.path.exists("trader/portfolio.json"))

    def test_no_command_places_an_order(self):
        self.risk()
        self.approve()
        for argv in (["place", "--index", "1"], ["result", "--index", "1", "--status", "placed"]):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                ticket.main(argv)

    def test_all_three_pass_and_the_paper_entry_fills_at_the_ask(self):
        said = self.place()
        self.assertIn("filled, bought 0.08220 BTCUSDT at 45600 for 3748.32 USDT", said)
        self.assertIn("Max Hold ends 2026-12-22T23:42:00Z", said)
        self.assertEqual(self.statuses(), ["approved", "placed", "filled"])
        yes, placed, _ = self.log()
        self.assertEqual((yes["reply"], yes["net_risk"], yes["at_ms"]), ("yes", NET_RISK, ms(NOW)))
        self.assertEqual((placed["kind"], placed["symbol"], placed["net_risk"], placed["order_list_id"]),
                         ("entry", "BTCUSDT", NET_RISK, 1))
        portfolio = self.portfolio()
        self.assertEqual(portfolio["cash"], "1251.68000000")                          # 5000 - 0.0822 x 45600
        held = portfolio["positions"][0]
        self.assertEqual((held["symbol"], held["qty"], held["cost"], held["order_list_id"]),
                         ("BTCUSDT", "0.08211780", "3748.32000000", 1))               # 0.0822 less the 0.1% fee

    def test_one_yes_places_one_order(self):
        self.place()
        refused, said = self.call_tool()
        self.assertTrue(refused)
        self.assertIn("already filled", said)
        self.assertEqual(len(self.portfolio()["positions"]), 1)

    def test_a_yes_covers_only_the_exact_order(self):
        self.risk()
        self.approve()
        for name, value in (("workingQuantity", "0.08221"), ("pendingBelowStopPrice", "45000.00")):
            changed = copy.deepcopy(ENTRY)
            changed["order"][name] = value
            self.assertTrue(self.call_tool(changed)[0], name)
        self.assertTrue(self.call_tool(dict(ENTRY, max_hold_minutes=485))[0])
        self.assertTrue(self.call_tool(dict(ENTRY, note="x"))[0])
        self.assertTrue(self.call_tool(None)[0])
        self.assertEqual(self.statuses(), ["approved"])

    def test_a_yes_ends_with_the_trading_day(self):
        self.risk()
        self.approve(now="2026-12-22 23:59Z")
        self.assertIn("no open yes from today", self.call_tool(now="2026-12-23 00:00Z")[1])

    def test_a_later_block_stops_an_approved_order(self):
        self.risk()
        self.approve()
        self.config(max_loss_per_trade_usdt=20)
        self.risk()
        self.assertIn("BLOCKED", self.call_tool()[1])
        self.assertEqual(self.statuses(), ["approved"])

    def test_live_refuses_with_a_plain_message(self):
        self.risk()
        self.approve()
        self.config(paper=False)
        for code, _, err in (self.approve(), self.run_ticket("flatten", "--symbol", "BTCUSDT")):
            self.assertEqual(code, 1)
            self.assertIn("live trading is off", err)
            self.assertEqual(err.count("\n"), 1)
        code, out, _ = self.run_ticket("show")
        self.assertEqual(code, 1)
        self.assertIn("LIVE, real money", out)
        self.assertIn("live trading is off", out)
        refused, said = self.call_tool()
        self.assertTrue(refused)
        self.assertIn("live trading is off", said)

    def test_declining(self):
        self.risk()
        self.assertEqual(self.run_ticket("decline", "--index", "1", "--reply", "no thanks")[0], 0)
        self.assertEqual((self.log()[0]["status"], self.log()[0]["reply"]), ("declined", "no thanks"))
        self.assertEqual(self.approve()[0], 1)


class TheTicket(Command):
    def test_it_shows_every_leg_the_net_risk_and_the_exact_call(self):
        self.risk()
        code, out, _ = self.run_ticket("show")
        self.assertEqual(code, 0)
        for says in ("ORDER 1 of 1, PAPER", "buy 0.08220 BTCUSDT at 45617.63 or lower, all or nothing",
                     "take-profit: sell at 46417.81", "falls to 45379.10", "Max Hold 480 minutes", "Net Risk 29.28 USDT",
                     "why: Opening Range breakout", "READY", "Never set this tool to \"Always allow\""):
            self.assertIn(says, out)
        self.assertEqual(json.loads(re.search(r"(?s)exactly:\n(.*?\n    \})\n", out).group(1)), ENTRY)

    def test_as_json(self):
        self.risk()
        shown = json.loads(self.run_ticket("show", "--index", "1", "--json")[1])
        self.assertEqual((shown["ready"], shown["net_risk"], shown["tool_input"]), (True, NET_RISK, ENTRY))
        self.assertEqual(shown["fingerprint"], check.read_order(ENTRY)["fingerprint"])

    def test_a_malformed_proposal_is_not_ready(self):
        broken = copy.deepcopy(ENTRY)
        del broken["order"]["pendingBelowStopPrice"]
        self.orders(broken)
        code, out, _ = self.run_ticket("show")
        self.assertEqual(code, 1)
        self.assertIn("NOT READY: the entry's order has no pendingBelowStopPrice", out)

    def test_every_failure_is_one_plain_line(self):
        os.remove("trader/orders.json")
        for argv in (["show"], ["approve", "--index", "1", "--reply", "yes"], ["show", "--folder", "nowhere"],
                     ["flatten", "--symbol", "BTCUSDT"]):
            code, _, err = self.run_ticket(*argv)
            self.assertEqual((code, err.count("\n")), (1, 1), argv)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(ticket.main(["show", "--now", NOW]), 1)                  # a fill is never backdated
        self.assertIn("--now needs --offline", err.getvalue())


class ExplicitYes(unittest.TestCase):
    def yes(self, reply, proposal=ENTRY):
        return ticket.parse_yes(reply, ticket.read_order(proposal), Decimal(NET_RISK))[0]

    def test_a_plain_yes_counts(self):
        for reply in ("yes", "Yes.", "YES", "y", "yes place it", "Yes, buy it", "yes BTC", "yes 0.0822 BTCUSDT",
                      "yes at 45,617.63", "yes net risk 29.28", "yes to this one, please"):
            self.assertTrue(self.yes(reply), reply)

    def test_anything_else_does_not(self):
        for reply in ("", "sure", "ok", "okay", "go", "do it", "yeah", "yep", "send it", "yes to all",
                      "yes, all of them", "yes both", "yes ETH", "yes DOGE", "yes PEPEUSDT", "yes 0.5",
                      "yes 0.0822 at 45000", "yes but make it 1000", "yes?", "no", "yes, wait", "yes don\u2019t",
                      "yes if it is under 45000", "yes sell it", "yes, buy PEPE", "yes half", "yes tomorrow",
                      "yes skip it", "yes nope", "yes 1000SATS", "yes \u0431\u0438\u0442"):
            self.assertFalse(self.yes(reply), reply)

    def test_a_flatten(self):
        for reply, counts in (("yes sell 0.08211 BTC", True), ("yes sell 1", False), ("yes buy", False)):
            self.assertEqual(self.yes(reply, FLATTEN), counts, reply)


class PaperEntry(Command):
    def test_unfilled_above_the_limit_and_it_may_be_tried_again(self):
        self.book(ask="45617.64")
        self.assertIn("expired unfilled", self.place())
        self.assertEqual(self.statuses(), ["approved", "placed", "expired"])
        self.assertEqual(self.log()[1]["net_risk"], NET_RISK)                         # it still uses up the day's limit
        self.assertFalse(self.portfolio()["positions"] if os.path.exists("trader/portfolio.json") else [])
        self.assertIn("expired unfilled at 2026-12-22T15:42:00Z, and the risk check is older", self.run_ticket("show")[1])
        self.book()
        self.place("2026-12-22 15:43Z")
        self.assertEqual(self.statuses()[3:], ["approved", "placed", "filled"])
        self.assertEqual(self.log()[-1]["order_list_id"], 2)

    def test_a_retry_can_be_declined(self):
        self.book(ask="45617.64")
        self.place()
        later = "2026-12-22 15:43Z"
        self.risk(later)
        self.assertEqual(self.run_ticket("decline", "--index", "1", now=later)[0], 0)
        self.assertIn("DONE: declined", self.run_ticket("show", now=later)[1])

    def test_a_thin_ask_fills_at_the_limit(self):
        self.book(ask_qty="0.08219")
        self.assertIn("at 45617.63 for 3749.77 USDT", self.place())

    def test_a_price_already_through_the_stop_is_not_bought(self):
        self.risk()
        self.approve()
        self.book(ask="45379.10")
        refused, said = self.call_tool()
        self.assertTrue(refused)
        self.assertIn("already at the stop", said)
        self.assertEqual(self.statuses(), ["approved", "failed"])
        self.book()
        self.assertIn("already failed", self.call_tool()[1])                          # that yes is used up

    def test_it_never_spends_more_than_the_paper_cash(self):
        self.risk()
        self.approve()
        self.write("trader/portfolio.json", {"cash": "3748.31", "positions": []})
        self.assertIn("the paper cash is 3748.31", self.call_tool()[1])


class CatchUp(Command):
    def test_a_stop_hit_while_away_is_recorded_at_its_bar(self):
        self.place()
        # in the recorded bars the 16:10 one is the first to touch 45379.10; the user looks almost eight hours later
        code, out, _ = self.run_ticket("catch-up", now="2026-12-22 23:59Z")
        self.assertEqual(code, 0)
        self.assertIn("stop filled at 45356.41045, in the bar of 2026-12-22T16:10:00Z, net result -27.83 USDT", out)
        closed = self.log()[-1]
        self.assertEqual((closed["status"], closed["symbol"], closed["outcome"], closed["exit_ms"], closed["pnl"]),
                         ("closed", "BTCUSDT", "stop", ms("2026-12-22 16:10Z"), "-27.82935281"))
        portfolio = self.portfolio()
        self.assertEqual((portfolio["cash"], portfolio["positions"]), ("4972.17064719", []))
        self.assertEqual(portfolio["dust"], {"BTCUSDT": "0.00000780"})                # too small to sell, still held

    def test_nothing_is_recorded_before_the_bar_has_closed_or_twice(self):
        self.place()
        self.assertIn("Nothing has closed", self.run_ticket("catch-up", now="2026-12-22 16:14Z")[1])
        self.assertEqual(len(self.portfolio()["positions"]), 1)
        self.run_ticket("catch-up", now="2026-12-22 16:15Z")
        self.assertIn("Nothing has closed", self.run_ticket("catch-up", now="2026-12-22 20:00Z")[1])
        self.assertEqual(self.statuses().count("closed"), 1)

    def test_every_command_that_reads_paper_state_catches_up_first(self):
        self.place()
        later = "2026-12-22 17:00Z"
        before = {name: self.read(name) for name in ("trader/portfolio.json", "trader/state/broker.json")}
        for argv in (["show"], ["log"], ["flatten", "--symbol", "BTCUSDT"], ["approve", "--index", "1", "--reply", "yes"]):
            for name, doc in before.items():
                self.write(name, doc)
            self.assertIn("Caught up: BTCUSDT order list 1: stop filled", self.run_ticket(*argv, now=later)[1], argv)
            self.assertEqual(self.portfolio()["positions"], [], argv)

    def test_an_interrupted_save_is_finished_by_the_next_run(self):
        self.place()
        replace, later = os.replace, "2026-12-22 17:00Z"

        def stopped(source, target):
            if target.endswith("portfolio.json"):
                raise KeyboardInterrupt
            replace(source, target)
        with mock.patch.object(ticket.os, "replace", stopped), self.assertRaises(KeyboardInterrupt):
            self.run_ticket("catch-up", now=later)
        self.assertEqual(len(self.portfolio()["positions"]), 1)                       # the log knows, this file does not
        self.run_ticket("catch-up", now=later)
        self.assertEqual((self.portfolio()["positions"], self.portfolio()["cash"]), ([], "4972.17064719"))
        self.assertEqual(self.statuses().count("closed"), 1)

    def test_a_second_run_waits_for_the_first(self):
        self.risk()
        self.approve()
        said = []
        with ticket.Desk("trader", ticket.FixtureSource("market"), ms(NOW), "market") as first:
            second = threading.Thread(target=lambda: said.append(self.call_tool()))
            second.start()
            second.join(0.5)
            self.assertTrue(second.is_alive())                                        # it has not read the log yet
            self.assertIn("filled", ticket.place(first, ENTRY))
        second.join(30)
        self.assertIn("already filled", said[0][1])
        self.assertEqual(self.statuses(), ["approved", "placed", "filled"])

    def test_a_bar_that_touches_both_fills_the_stop_and_the_take_profit_needs_to_be_passed(self):
        quiet, at_target = ("45600", "45700", "45500", "45600"), ("45600", "46417.81", "45500", "45600")
        for last, outcome in ((("45600", "46417.82", "45500", "45600"), "take_profit"),
                              (("45600", "46500", "45379.10", "45600"), "stop")):
            self.bars((0,) + quiet, (5,) + at_target, (10,) + last)
            for name in ("trader/portfolio.json", "trader/state/broker.json"):
                if os.path.exists(name):
                    os.remove(name)
            self.place()
            self.run_ticket("catch-up", now="2026-12-22 15:50Z")
            self.assertEqual(self.statuses()[-1], "filled")                           # touched, not passed
            self.run_ticket("catch-up", now="2026-12-22 15:55Z")
            self.assertEqual((self.log()[-1]["outcome"], self.log()[-1]["exit_ms"]), (outcome, ms("2026-12-22 15:50Z")))

    def test_a_trade_closed_after_midnight_still_counts_on_its_entry_day(self):
        self.bars(*[(at, "45600", "45700", "45500", "45600") for at in range(0, 520, 5)]
                  + [(520, "45600", "45600", "45000", "45100")])                      # 00:20 on the 23rd
        self.place()
        now = "2026-12-23 01:00Z"
        self.run_ticket("catch-up", now=now)
        self.assertEqual(self.log()[-1]["exit_ms"], ms("2026-12-23 00:20Z"))
        self.risk(now)
        today = self.read("trader/state/risk.json")["today"]
        self.assertEqual((today["trades"], today["committed_risk"], today["closed"], today["realized"]),
                         (0, "0.00000000", 1, "-27.82935281"))

    def test_a_config_change_does_not_alter_a_trade_already_open(self):
        self.place()
        self.config(slippage_pct=5, taker_fee_pct=5)
        self.run_ticket("catch-up", now="2026-12-22 17:00Z")
        self.assertEqual(self.log()[-1]["pnl"], "-27.82935281")

    def test_a_position_that_cannot_be_read_is_said_not_skipped(self):
        self.place()
        portfolio = self.portfolio()
        del portfolio["positions"][0]["fill"]
        self.write("trader/portfolio.json", portfolio)
        code, _, err = self.run_ticket("show")
        self.assertEqual(code, 1)
        self.assertIn("no entry fill", err)


class Flatten(Command):
    LATER = "2026-12-22 16:00Z"

    def open_and_flatten(self):
        self.place()
        self.book(bid="45700", ask="45700.01")
        code, out, err = self.run_ticket("flatten", "--symbol", "BTCUSDT", now=self.LATER)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("cancel order list 1 and sell 0.08211 BTCUSDT", out)
        self.assertEqual(self.proposal(), FLATTEN)

    def test_it_goes_through_all_three_locks(self):
        self.open_and_flatten()
        self.assertEqual(self.approve(now=self.LATER)[0], 1)                          # Lock 1
        self.assertTrue(self.call_tool(FLATTEN, self.LATER)[0])
        self.assertEqual(self.risk(self.LATER), 0)
        self.assertIn("no open yes", self.call_tool(FLATTEN, self.LATER)[1])          # Lock 2
        self.assertEqual(self.approve("sure", self.LATER)[0], 1)
        self.assertEqual(self.approve("yes sell 0.08211 BTC", self.LATER)[0], 0)
        self.assertEqual(len(self.portfolio()["positions"]), 1)                       # nothing sold before Lock 3
        refused, said = self.call_tool(FLATTEN, self.LATER)
        self.assertFalse(refused, said)
        self.assertIn("sold at the market at 45677.15", said)
        self.assertEqual(self.statuses()[3:], ["approved", "placed", "closed"])
        closed = self.log()[-1]
        self.assertEqual((closed["outcome"], closed["exit_ms"], closed["pnl"]), ("market", ms(self.LATER), "-1.51976429"))
        self.assertEqual((self.portfolio()["cash"], self.portfolio()["positions"]), ("4998.48023571", []))
        self.run_ticket("catch-up", now="2026-12-22 17:00Z")                          # its stop was cancelled
        self.assertEqual(self.statuses().count("closed"), 1)

    def test_denied_it_can_be_approved_again_after_a_new_check(self):
        self.open_and_flatten()
        self.risk(self.LATER)
        self.approve(now=self.LATER)
        self.run_ticket("result", "--index", "1", "--status", "denied", now=self.LATER)
        self.assertIn("the risk check is older", self.run_ticket("show", now=self.LATER)[1])
        self.place("2026-12-22 16:01Z")
        self.assertEqual(self.portfolio()["positions"], [])

    def test_the_stop_filling_first_ends_the_flatten(self):
        self.open_and_flatten()
        self.risk(self.LATER)
        self.approve(now=self.LATER)
        refused, said = self.call_tool(FLATTEN, "2026-12-22 16:15Z")
        self.assertTrue(refused)
        self.assertIn("may have closed already", said)
        self.assertEqual(self.log()[-1]["outcome"], "stop")

    def test_it_sells_all_that_is_held(self):
        self.open_and_flatten()
        part = copy.deepcopy(FLATTEN)
        part["order"]["quantity"] = "0.04000"
        self.orders(part)
        self.risk(self.LATER)
        self.assertIn("sells all that can be sold, 0.08211", self.run_ticket("show", now=self.LATER)[1])

    def test_exit_legs_gone_and_the_sell_failed(self):
        self.open_and_flatten()
        self.risk(self.LATER)
        self.approve(now=self.LATER)
        code, out, _ = self.run_ticket("result", "--index", "1", "--status", "failed", "--exits-gone", now=self.LATER)
        self.assertEqual(code, 0)
        self.assertIn("YOUR BTCUSDT HAS NO STOP", out)
        self.assertIsNone(self.portfolio()["positions"][0]["order_list_id"])
        after = "2026-12-22 16:20Z"
        self.assertIn("NO STOP", self.run_ticket("catch-up", now=after)[1])           # the 16:10 bar fills nothing now
        self.assertEqual(self.run_ticket("flatten", "--symbol", "BTCUSDT", now=after)[0], 0)
        self.assertIsNone(self.proposal()["cancel_order_list_id"])
        self.place(after)
        self.assertEqual(self.portfolio()["positions"], [])

    def test_nothing_held_is_nothing_to_flatten(self):
        code, _, err = self.run_ticket("flatten", "--symbol", "BTCUSDT")
        self.assertEqual(code, 1)
        self.assertIn("nothing to flatten", err)

    def test_two_positions_in_one_pair_are_told_apart(self):
        self.place()
        portfolio = self.portfolio()
        portfolio["positions"].append(dict(portfolio["positions"][0], order_list_id=2))
        self.write("trader/portfolio.json", portfolio)
        code, _, err = self.run_ticket("flatten", "--symbol", "BTCUSDT")
        self.assertEqual(code, 1)
        self.assertIn("--order-list with one of 1, 2", err)
        self.assertEqual(self.run_ticket("flatten", "--symbol", "BTCUSDT", "--order-list", "2")[0], 0)
        self.assertEqual(self.proposal()["cancel_order_list_id"], 2)


class OrderTool(Command):
    def test_a_real_mcp_session(self):
        self.risk()
        self.approve()
        ask = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
               {"method": "notifications/initialized"},
               {"id": 2, "method": "tools/list"},
               {"id": 3, "method": "tools/call", "params": {"name": "place_order_list", "arguments": ENTRY}},
               {"id": 4, "method": "tools/call", "params": {"name": "other", "arguments": {}}},
               {"id": 5, "method": "resources/list"}]
        sent = "not json\n" + "".join(json.dumps(dict(message, jsonrpc="2.0")) + "\n" for message in ask)
        done = subprocess.run([sys.executable, TICKET, "mcp", "--folder", "trader", "--offline", "market", "--now", NOW],
                              input=sent.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertNotIn(b"\r", done.stdout)
        bad, hello, tools, placed, other, method = map(json.loads, done.stdout.decode("utf-8").splitlines())
        self.assertEqual(bad["error"]["code"], -32700)
        self.assertEqual((hello["id"], hello["result"]["protocolVersion"]), (1, "2025-06-18"))
        tool, = tools["result"]["tools"]
        self.assertEqual(tool["name"], "place_order_list")
        self.assertIn("Never set this tool to \"Always allow\"", tool["description"])
        self.assertFalse(placed["result"]["isError"])
        self.assertIn("filled", placed["result"]["content"][0]["text"])
        self.assertEqual((other["error"]["code"], method["error"]["code"]), (-32602, -32601))


class ExampleSetup(unittest.TestCase):
    TOOL = "mcp__paper-broker__place_order_list"

    def test_the_example_mcp_config_serves_paper_and_does_not_pre_approve_the_order_tool(self):
        with open(os.path.join(ROOT, "trader-broker", "claude_desktop_config.example.json"), encoding="utf-8") as fh:
            text = fh.read()
        doc = json.loads(text)
        self.assertEqual(list(doc), ["mcpServers"])                                   # so no permissions either
        self.assertEqual(list(doc["mcpServers"]), ["paper-broker"])
        server = doc["mcpServers"]["paper-broker"]
        self.assertEqual(sorted(server), ["args", "command"])                         # no keys, and no auto-approval field
        self.assertIn("mcp", server["args"])
        self.assertNotRegex(text.lower(), r"allow|approve|api_key|secret")

    def test_the_skill_says_never_to_always_allow_and_its_settings_ask(self):
        with open(os.path.join(ROOT, "trader-broker", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertRegex(" ".join(text.split()), r"[Nn]ever (set it to )?\"?[Aa]lways allow")
        settings = [json.loads(block) for block in re.findall(r"(?s)```json\n(.*?)```", text) if "permissions" in block]
        self.assertEqual(settings, [{"permissions": {"ask": [self.TOOL]}}])


if __name__ == "__main__":
    unittest.main()
