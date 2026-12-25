import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import FIX, ROOT, load

alerts = load("trader-alerts", "alerts")

BARS = os.path.join(FIX, "binance", "2026-12")          # 5m bars, Dec 20 to 22 2026
TICKERS = os.path.join(FIX, "binance", "2026-12-25")    # the 24-hour tickers of 2026-12-25 04:37:44Z
PLAN = os.path.join(FIX, "trader-budget", "plan-btcusdt.json")   # Dec 22: stop 45379.10, take-profit 46417.81
ms = alerts.parse_moment


def recorded(folder, name):
    with gzip.open(os.path.join(folder, name + ".json.gz"), "rb") as fh:
        return json.load(fh)


class Command(unittest.TestCase):
    """The alerts' command line, in a temporary project with recorded Binance prices."""
    @classmethod
    def setUpClass(cls):
        # the last price at a moment is the close of the 5-minute bar that ended then
        cls.closes = {pair: {row[0] + 300000: row[4] for row in recorded(BARS, "klines-%s-5m" % pair)["klines"]}
                      for pair in ("BTCUSDT", "ETHUSDT")}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        os.mkdir("market")
        os.mkdir("trader")

    def write(self, path, doc):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def run_alerts(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = alerts.main(list(argv))
        self.assertNotIn("Traceback", err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def add(self, *argv, now="2026-12-22 15:41Z"):
        code, out, err = self.run_alerts("add", *argv, "--now", now)
        self.assertEqual((code, err), (0, ""))
        return out

    def check(self, now, *argv):
        """Check at a moment of Dec 20 to 22, at the prices recorded for it."""
        self.write("market/ticker-price.json", [{"symbol": pair, "price": closes[ms(now)]}
                                                for pair, closes in self.closes.items() if ms(now) in closes])
        return self.run_alerts("check", "--offline", "market", "--now", now, *argv)

    def rings(self, now):
        """What rang at that moment, as {rule id: message}."""
        code, out, err = self.check(now, "--json")
        doc = json.loads(out)
        self.assertEqual((err, doc["errors"]), ("", []))
        self.assertEqual(code, 0 if doc["rings"] else 1)
        return {ring["id"]: ring["message"] for ring in doc["rings"]}

    def tickers(self):
        """The market of 2026-12-25 04:37:44Z: BTCUSDT 49325.26, up 4.484% in 24 hours."""
        rows = recorded(TICKERS, "ticker-24hr")
        self.write("market/ticker-24hr.json", rows)
        self.write("market/ticker-price.json", [{"symbol": row["symbol"], "price": row["lastPrice"]} for row in rows])

    def ring_ids(self, now):
        """What rang at a moment, at the prices already in the market folder."""
        code, out, err = self.run_alerts("check", "--offline", "market", "--now", now, "--json")
        self.assertEqual(err, "")
        return [ring["id"] for ring in json.loads(out)["rings"]]

    def hold(self, *trades, stop="30000.00", take_profit="90000.00"):
        """The broker's open positions: (order list id, entry fill, Max Hold minutes)."""
        self.write("trader/portfolio.json", {"cash": "1000.00000000", "positions": [
            {"symbol": "BTCUSDT", "qty": "0.08211780", "cost": "3748.32000000", "order_list_id": list_id,
             "max_hold_minutes": minutes, "fill": {"fill_ms": ms(filled), "stop": stop, "take_profit": take_profit}} for list_id, filled, minutes in trades]})

    def plan(self, **over):
        self.write("trader/plan.json", dict(self.read(PLAN), **over))


class FromThePlan(Command):
    FAR = {"stop": "30000.00", "take_profit": "90000.00"}    # never reached

    def test_the_plans_stop_rings_once_at_the_recorded_price(self):
        self.plan()
        self.add("--from-plan")
        self.assertEqual(self.rings("2026-12-22 16:10Z"), {})                      # 45427.45
        rang = self.rings("2026-12-22 16:15Z")                                     # 45258.19
        self.assertEqual(list(rang), ["btcusdt-plan-stop"])
        self.assertIn("BTCUSDT is at 45258.19, at or below your stop 45379.10.", rang["btcusdt-plan-stop"])
        self.assertEqual(self.rings("2026-12-22 16:20Z"), {})                      # 45343.14, still under it

    def test_max_hold_rings_at_its_utc_time_after_midnight(self):
        self.plan(day="2026-12-24", **self.FAR)
        self.add("--from-plan", now="2026-12-24 20:36Z")
        self.tickers()
        self.assertEqual(self.ring_ids("2026-12-24 20:36Z"), [])                    # no trade yet, nothing to count
        self.hold((7, "2026-12-24 20:38:10Z", 480))
        self.assertEqual(self.ring_ids("2026-12-25 04:38:09Z"), [])
        code, out, _ = self.run_alerts("check", "--offline", "market", "--now", "2026-12-25 04:38:10Z")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Max Hold ran out for BTCUSDT order list 7: bought 2026-12-24T20:38:10Z, "
                      "480 minutes ended 2026-12-25T04:38:10Z", out)
        self.assertIn("flatten --symbol BTCUSDT --order-list 7", out)
        self.assertEqual(self.ring_ids("2026-12-25 04:45Z"), [])

    def test_each_trade_has_its_own_max_hold(self):
        self.plan(**self.FAR)
        self.add("--from-plan")
        self.hold((1, "2026-12-22 15:42Z", 480), (2, "2026-12-22 16:00Z", 60))
        name = "btcusdt-plan-max-hold"
        self.assertEqual(list(self.rings("2026-12-22 17:00Z")), [name])
        self.add("--from-plan", now="2026-12-22 17:01Z")                            # the next plan does not ring it again
        self.assertEqual(self.rings("2026-12-22 23:40Z"), {})
        self.assertIn("order list 1", self.rings("2026-12-22 23:45Z")[name])

    def test_a_trade_closed_before_max_hold_does_not_ring(self):
        self.plan(**self.FAR)
        self.add("--from-plan")
        self.hold((1, "2026-12-22 15:42Z", 480))
        self.assertEqual(self.rings("2026-12-22 20:00Z"), {})
        self.hold()
        self.assertEqual(self.rings("2026-12-22 23:45Z"), {})

    def test_a_trades_own_stop_and_target_are_watched_past_midnight(self):
        self.plan(day="2026-12-24", stop="49400.00", take_profit="51000.00")
        self.add("--from-plan", now="2026-12-24 23:55Z")
        self.tickers()
        self.assertEqual(self.ring_ids("2026-12-25 04:37:44Z"), [])                 # never entered
        self.hold((7, "2026-12-25 00:01Z", 480), stop="49400.00", take_profit="51000.00")   # filled after midnight
        code, out, _ = self.run_alerts("check", "--offline", "market", "--now", "2026-12-25 04:37:44Z")
        self.assertEqual((code, out), (0, "ALERT BTCUSDT is at 49325.26, at or below the stop 49400.00 of "
                                          "order list 7.\n"))
        self.assertEqual(self.ring_ids("2026-12-25 04:38Z"), [])

    def test_a_stop_that_rang_before_the_entry_rings_again_for_the_trade(self):
        self.plan()
        self.add("--from-plan")
        self.assertEqual(len(self.rings("2026-12-22 16:15Z")), 1)
        self.hold((1, "2026-12-22 16:34Z", 480), stop="45440.00")
        self.assertEqual(self.rings("2026-12-22 16:35Z"), {})                       # 45507.73
        self.assertIn("order list 1", self.rings("2026-12-22 16:40Z")["btcusdt-plan-stop"])    # 45436.96
        self.hold()                                                                 # recorded as closed
        self.assertEqual(self.rings("2026-12-22 16:45Z"), {})

    def test_a_stop_rings_once_even_after_its_trade_is_recorded_as_closed(self):
        self.plan()
        self.add("--from-plan")
        self.hold((1, "2026-12-22 15:42Z", 480), stop="45379.10")
        self.assertEqual(len(self.rings("2026-12-22 16:15Z")), 1)
        self.hold()
        self.assertEqual(self.rings("2026-12-22 16:20Z"), {})

    def test_a_second_plan_keeps_the_open_trades_stop(self):
        self.plan()
        self.add("--from-plan")
        self.hold((1, "2026-12-22 15:42Z", 480), stop="45379.10")
        self.plan(stop="40000.00")
        self.add("--from-plan")
        self.assertIn("the stop 45379.10 of order list 1", self.rings("2026-12-22 16:15Z")["btcusdt-plan-stop"])


class NoStop(Command):
    """An open trade whose exits are gone: order_list_id is null in the portfolio (#31)."""
    def test_a_trade_with_no_stop_rings_on_every_check_until_it_is_closed(self):
        self.add("--symbol", "BTCUSDT", "--above", "90000")
        self.hold((None, "2026-12-22 15:42Z", 480))
        for now in ("2026-12-22 16:10Z", "2026-12-22 16:15Z", "2026-12-22 16:20Z"):
            rang = self.rings(now)
            self.assertEqual(list(rang), ["btcusdt-no-stop"])
            self.assertIn("BTCUSDT HAS NO STOP: bought 2026-12-22T15:42:00Z", rang["btcusdt-no-stop"])
            self.assertIn("flatten --symbol BTCUSDT --order-list none", rang["btcusdt-no-stop"])
        self.hold((1, "2026-12-22 15:42Z", 480))
        self.assertEqual(self.rings("2026-12-22 16:20Z"), {})
        self.hold()
        self.assertEqual(self.rings("2026-12-22 16:20Z"), {})

    def test_it_rings_with_no_rules_and_when_rules_or_state_cannot_be_read(self):
        self.hold((None, "2026-12-22 15:42Z", 480))
        for path, bad in ((None, None), ("trader/alerts.json", {"rules": 3}), ("trader/state/alerts.json", {"rung": 3})):
            if path:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                self.write(path, bad)
            code, out, err = self.check("2026-12-22 16:15Z")
            self.assertEqual((code, err, out.count("HAS NO STOP")), (0, "", 1))
            self.assertEqual(out.count("error: "), 1)
            if path:
                self.assertIn(path, out)
                self.assertEqual(self.read(path), bad)                             # left for the user to mend
                os.remove(path)

    def test_a_damaged_position_with_no_stop_still_rings(self):
        for rules in (False, True):
            if rules:
                self.add("--symbol", "BTCUSDT", "--above", "90000")
            for row in ({"symbol": "BTCUSDT", "order_list_id": None},
                        {"symbol": "BTCUSDT", "order_list_id": None, "fill": {"fill_ms": 10 ** 30}},
                        {"symbol": "BTCUSDT", "order_list_id": None, "fill": 3}):
                self.write("trader/portfolio.json", {"positions": [row]})
                code, out, err = self.check("2026-12-22 16:15Z")
                self.assertEqual((code, err, out.count("YOUR BTCUSDT HAS NO STOP")), (0, "", 1))
                self.assertIn("error: a position in trader/portfolio.json", out)

    def test_a_portfolio_that_cannot_be_read_is_said_even_with_no_rules(self):
        self.write("trader/portfolio.json", {"positions": 3})
        code, _, err = self.check("2026-12-22 16:15Z")
        self.assertEqual((code, err.count("\n")), (1, 1))
        self.assertIn("no rules in trader/alerts.json", err)
        self.assertIn("positions is not a list", err)


class PriceRules(Command):
    def test_above_and_below_ring_once_until_reset(self):
        self.add("--symbol", "btcusdt", "--below", "45300", "--note", "range low")
        self.add("--symbol", "BTCUSDT", "--above", "45500")
        self.assertEqual(self.rings("2026-12-22 16:15Z"),
                         {"btcusdt-below-45300": "BTCUSDT is at 45258.19, at or below 45300 (range low)."})
        self.assertEqual(self.rings("2026-12-22 16:20Z"), {})                      # 45343.14, back over it
        self.assertEqual(self.rings("2026-12-22 16:25Z"), {})                      # 45293.26, under it again
        self.assertEqual(self.rings("2026-12-22 16:35Z"),
                         {"btcusdt-above-45500": "BTCUSDT is at 45507.73, at or above 45500."})
        self.assertEqual(self.run_alerts("reset", "btcusdt-below-45300")[0], 0)
        self.assertEqual(list(self.rings("2026-12-22 16:25Z")), ["btcusdt-below-45300"])
        self.assertEqual(self.run_alerts("reset", "btcusdt-below-1")[0], 1)

    def test_a_rearmed_rule_rings_again_after_the_price_crossed_back(self):
        self.add("--symbol", "BTCUSDT", "--stop", "45300", "--rearm")
        self.assertEqual([len(self.rings("2026-12-22 16:%s" % at)) for at in ("15Z", "20Z", "25Z", "35Z")], [1, 0, 1, 0])

    def test_a_rule_with_a_day_is_watched_on_that_trading_day_only(self):
        self.add("--symbol", "BTCUSDT", "--below", "90000", "--day", "2026-12-21", now="2026-12-21 09:00Z")
        self.assertEqual(self.rings("2026-12-22 00:00Z"), {})
        self.assertEqual(len(self.rings("2026-12-21 23:55Z")), 1)

    def test_reset_rearms_max_hold(self):
        self.plan(stop="30000.00", take_profit="90000.00")
        self.add("--from-plan")
        self.hold((1, "2026-12-22 15:42Z", 60))
        self.assertEqual(len(self.rings("2026-12-22 17:00Z")), 1)
        self.assertEqual(self.run_alerts("reset", "btcusdt-plan-max-hold")[0], 0)
        self.assertEqual(len(self.rings("2026-12-22 17:05Z")), 1)

    def test_a_mistyped_pair_does_not_silence_the_others(self):
        self.add("--symbol", "BTCUSTUSDT", "--below", "1")
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        code, out, _ = self.check("2026-12-22 16:15Z")
        self.assertEqual(code, 0)
        self.assertIn("ALERT BTCUSDT is at 45258.19", out)
        self.assertIn("error: Binance has no price for BTCUSTUSDT", out)

    def test_nothing_hit_says_what_was_watched(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        code, out, _ = self.check("2026-12-22 16:20Z")
        self.assertEqual((code, out), (1, "Nothing rang at 2026-12-22T16:20:00Z. 1 rule watched, BTCUSDT 45343.14.\n"))

    def test_list_shows_every_rule_and_when_it_rang(self):
        self.assertEqual(self.run_alerts("list")[0], 1)
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        self.rings("2026-12-22 16:15Z")
        code, out, _ = self.run_alerts("list")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^btcusdt-below-45300 .*rang 2026-12-22T16:15:00Z")

    def test_a_rule_that_could_not_ring_is_refused(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        for argv, says in ((["--symbol", "BTCUSDT", "--below", "45300"], "already"),
                           (["--symbol", "TSLA", "--stop", "358.32"], "not a USDT Pair"),
                           (["--below", "45300"], "--symbol"), (["--symbol", "BTCUSDT"], "give"),
                           (["--symbol", "BTCUSDT", "--below", "-1"], "above 0"),
                           (["--symbol", "BTCUSDT", "--below", "cheap"], "not a number"),
                           (["--symbol", "BTCUSDT", "--below", "1", "--day", "tomorrow"], "YYYY-MM-DD")):
            code, _, err = self.run_alerts("add", *argv)
            self.assertEqual((code, err.count("\n")), (1, 1), argv)
            self.assertIn(says, err)
        self.assertEqual(len(self.read("trader/alerts.json")["rules"]), 1)

    def test_a_rules_file_from_the_equities_version_is_refused_in_one_line(self):
        for rule, says in (({"id": "opening-bell", "type": "opening_bell"}, "opening_bell"),
                           ({"id": "a", "type": ["stop"]}, "no such type"),
                           ({"id": "a", "type": "stop", "symbol": "BTCUSDT", "price": 45300.5}, "in quotes"),
                           ({"id": "a", "type": "stop", "symbol": "BTCUSDT", "price": "1", "date": "2026-12-22"}, "date")):
            self.write("trader/alerts.json", {"rules": [rule]})
            code, _, err = self.check("2026-12-22 16:15Z")
            self.assertEqual((code, err.count("\n")), (1, 1))
            self.assertIn(says, err)


class DayMoves(Command):
    def setUp(self):
        super().setUp()
        self.tickers()                      # over 24 hours: BTCUSDT up 4.484%, ETHUSDT up 2.194%

    def test_a_24_hour_move_rings_once_a_trading_day(self):
        self.add("--symbol", "BTCUSDT", "--pct", "4.484")
        self.add("--symbol", "ETHUSDT", "--pct", "2.195")
        code, out, _ = self.run_alerts("check", "--offline", "market", "--now", "2026-12-25 04:37:44Z")
        self.assertEqual((code, out.splitlines()[0]),
                         (0, "ALERT BTCUSDT moved +4.484% in 24 hours, to 49325.26."))
        self.assertNotIn("ETHUSDT moved", out)
        self.assertEqual(self.ring_ids("2026-12-25 23:59:59Z"), [])
        self.assertEqual(self.ring_ids("2026-12-26 00:00Z"), ["btcusdt-pct_move-4.484"])

    def test_a_direction_counts_only_that_way(self):
        self.add("--symbol", "BTCUSDT", "--pct", "3", "--direction", "down")
        self.add("--symbol", "BTCUSDT", "--pct", "3", "--direction", "up")
        self.assertEqual(self.ring_ids("2026-12-25 04:38Z"), ["btcusdt-pct_move-3-up"])

    def test_a_fall_rings_too(self):
        row = min(recorded(TICKERS, "ticker-24hr"), key=lambda row: float(row["priceChangePercent"])
                  if row["symbol"].endswith("USDT") else 0)
        self.assertLess(float(row["priceChangePercent"]), -5)
        self.add("--symbol", row["symbol"], "--pct", "5")
        self.assertEqual(len(self.ring_ids("2026-12-25 04:38Z")), 1)

    def test_only_the_pairs_with_a_move_rule_are_asked_for_their_24_hours(self):
        os.remove("market/ticker-24hr.json")
        self.add("--symbol", "BTCUSDT", "--above", "49000")
        self.assertEqual(len(self.ring_ids("2026-12-25 04:38Z")), 1)


class TimeRules(Command):
    def test_a_utc_time_rings_once_a_trading_day(self):
        out = self.add("--at", "15:55", "--label", "check the position")
        self.assertIn("next at 2026-12-22T15:55:00Z", out)
        self.assertEqual(self.ring_ids("2026-12-22 15:54:59Z"), [])
        code, out, _ = self.run_alerts("check", "--offline", "market", "--now", "2026-12-22 15:56Z")
        self.assertEqual((code, out), (0, "ALERT check the position: set for 2026-12-22T15:55:00Z, it is now "
                                          "2026-12-22T15:56:00Z.\n"))
        self.assertEqual(self.ring_ids("2026-12-22 23:59Z"), [])
        self.assertEqual(self.ring_ids("2026-12-23 15:54Z"), [])
        self.assertEqual(self.ring_ids("2026-12-23 15:55Z"), ["time-1555"])

    def test_a_time_already_past_when_it_was_added_waits_for_tomorrow(self):
        self.assertIn("next at 2026-12-23T09:00:00Z", self.add("--at", "09:00"))
        self.assertEqual(self.ring_ids("2026-12-22 16:00Z"), [])
        self.assertEqual(self.ring_ids("2026-12-23 09:00Z"), ["time-0900"])

    def test_a_time_just_before_midnight_is_not_lost_between_two_checks(self):
        self.add("--at", "23:58", "--day", "2026-12-22")
        self.assertEqual(self.ring_ids("2026-12-22 23:57Z"), [])
        self.assertEqual(self.ring_ids("2026-12-23 00:02Z"), ["time-2358"])
        self.assertEqual(self.ring_ids("2026-12-23 23:59Z"), [])

    def test_a_time_written_by_hand_without_its_start_is_refused(self):
        self.write("trader/alerts.json", {"rules": [{"id": "t", "type": "time", "at": "15:55"}]})
        code, _, err = self.check("2026-12-22 16:15Z")
        self.assertEqual((code, err.count("\n")), (1, 1))
        self.assertIn("added_ms", err)

    def test_a_time_that_is_not_utc_hh_mm_is_refused(self):
        code, _, err = self.run_alerts("add", "--at", "3:55 PM")
        self.assertEqual((code, err.count("\n")), (1, 1))
        self.assertIn("not a UTC time of day: '3:55 PM' (write HH:MM)", err)


class WhenSomethingIsMissing(Command):
    def test_the_clock_still_rings_when_binance_does_not_answer(self):
        self.plan()
        self.add("--from-plan")
        self.add("--at", "16:00")
        self.hold((1, "2026-12-22 15:42Z", 30))
        code, out, _ = self.run_alerts("check", "--offline", "market", "--now", "2026-12-22 16:15Z")
        self.assertEqual((code, out.count("ALERT")), (0, 2))
        self.assertIn("error: no fixture for ticker-price", out)

    def test_an_unreadable_position_does_not_silence_the_stop(self):
        self.plan()
        self.add("--from-plan")
        odd = {"symbol": "BTCUSDT", "order_list_id": 7.5, "max_hold_minutes": 5,
               "fill": {"fill_ms": 1, "stop": "1", "take_profit": "2"}}
        for portfolio in ({"positions": [{"symbol": "BTCUSDT", "qty": "1"}]}, {"positions": [odd]}, {"positions": 3}, []):
            self.write("trader/portfolio.json", portfolio)
            self.run_alerts("reset", "btcusdt-plan-stop")
            code, out, _ = self.check("2026-12-22 16:15Z")
            self.assertEqual((code, out.count("ALERT"), out.count("error: ")), (0, 1, 1))

    def test_prices_that_cannot_be_saved_do_not_silence_an_alert(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        os.mkdir("trader/prices.json")
        code, out, err = self.check("2026-12-22 16:15Z")
        self.assertEqual((code, out.count("ALERT")), (0, 1))
        self.assertIn("can't write trader/prices.json", err)
        self.assertEqual(self.check("2026-12-22 16:15Z")[0], 1)                    # it still counts as rung

    def test_a_note_the_terminal_cannot_show_does_not_lose_the_alert(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300", "--note", "buy \U0001F680")
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as out, mock.patch("sys.stdout", out):
            self.write("market/ticker-price.json", [{"symbol": "BTCUSDT", "price": "45258.19"}])
            code = alerts.main(["check", "--offline", "market", "--now", "2026-12-22 16:15Z"])
            out.flush()
            self.assertIn(b"ALERT BTCUSDT is at 45258.19", out.buffer.getvalue())
        self.assertEqual(code, 0)

    def test_a_rule_reset_while_a_check_reads_prices_stays_reset(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        self.rings("2026-12-22 16:15Z")
        fetch = alerts.fetch_prices

        def reset_meanwhile(source):
            self.run_alerts("reset", "btcusdt-below-45300")
            return fetch(source)

        with mock.patch.object(alerts, "fetch_prices", reset_meanwhile):
            self.rings("2026-12-22 16:20Z")
        self.assertEqual(len(self.rings("2026-12-22 16:25Z")), 1)

    def test_a_plan_from_another_day_with_no_open_trade_is_refused(self):
        self.plan()
        code, _, err = self.run_alerts("add", "--from-plan", "--now", "2026-12-23 00:01Z")
        self.assertEqual(code, 1)
        self.assertIn("2026-12-22, not today (2026-12-23)", err)
        self.hold((1, "2026-12-22 23:42Z", 480))
        self.add("--from-plan", now="2026-12-23 00:01Z")

    def test_a_plan_that_cannot_be_read_is_refused(self):
        self.assertIn("no plan at", self.run_alerts("add", "--from-plan")[2])
        for over in ({"stop": 45379.1}, {"symbol": "TSLA"}, {"day": None}):
            self.plan(**over)
            code, _, err = self.run_alerts("add", "--from-plan", "--now", "2026-12-22 15:41Z")
            self.assertEqual((code, err.count("\n")), (1, 1))
            self.assertIn("can't use the plan", err)

    def test_offline_and_now_go_together(self):
        self.add("--at", "16:00")
        for argv in (["--offline", "market"], ["--now", "2026-12-22 16:15Z"]):
            code, _, err = self.run_alerts("check", *argv)
            self.assertEqual((code, err.count("\n")), (1, 1))
            self.assertIn("--offline", err)


class Quotes(Command):
    def test_quote_prints_and_writes_the_last_prices(self):
        self.tickers()
        self.plan()
        self.hold((1, "2026-12-24 20:38Z", 480))
        code, out, _ = self.run_alerts("quote", "ethusdt", "--holdings", "--write", "--offline", "market",
                                       "--now", "2026-12-25 04:37:44Z")
        self.assertEqual((code, out.splitlines()[:2]), (0, [
            "ETHUSDT 1565.68, +2.194% in 24 hours", "BTCUSDT 49325.26, +4.484% in 24 hours"]))
        self.assertEqual(self.read("trader/prices.json"), {
            "created_by": "trader-alerts", "as_of_ms": ms("2026-12-25 04:37:44Z"), "source": "binance",
            "prices": {"ETHUSDT": "1565.68", "BTCUSDT": "49325.26"}})

    def test_a_check_writes_the_prices_it_read(self):
        self.add("--symbol", "BTCUSDT", "--below", "45300")
        self.check("2026-12-22 16:15Z", "--no-write")
        self.assertFalse(os.path.exists("trader/prices.json"))
        self.check("2026-12-22 16:15Z")
        self.assertEqual(self.read("trader/prices.json")["prices"], {"BTCUSDT": "45258.19"})

    def test_quote_needs_a_pair_binance_has(self):
        self.tickers()
        for argv in ([], ["TSLAUSDTUSDT"], ["TSLA"]):
            code, _, err = self.run_alerts("quote", *argv, "--offline", "market", "--now", "2026-12-25 04:37:44Z")
            self.assertEqual((code, err.count("\n")), (1, 1), argv)


class Example(Command):
    def test_the_example_rules_can_be_used_as_they_are(self):
        shutil.copy(os.path.join(ROOT, "trader-alerts", "alerts.example.json"), "trader/alerts.json")
        code, out, _ = self.run_alerts("list")
        self.assertEqual(code, 0)
        for kind in ("stop", "target", "max_hold", "above", "below", "pct_move", "time"):
            self.assertIn('"type": "%s"' % kind, out)


if __name__ == "__main__":
    unittest.main()
