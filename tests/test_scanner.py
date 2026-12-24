import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import FIX, load

scan = load("trader-scanner", "scan")

WINTER = os.path.join(FIX, "binance", "2026-12")  # the core five: 5m bars Dec 20 to 22 2026, 1d bars from Sep 1
SUMMER = os.path.join(FIX, "binance", "2026-07")  # the core five: 5m bars around the open of Jul 14 2026
CORE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT"]


class Command(unittest.TestCase):
    """The scanner's command line, in a temporary trader folder."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.out = os.path.join(self.dir, "trader", "watchlist.json")

    def run_scan(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = scan.main(list(argv) + ["--out", self.out])
        return code, out.getvalue(), err.getvalue()

    def watchlist(self):
        with open(self.out, encoding="utf-8") as fh:
            return json.load(fh)

    def refused(self, *argv):
        """A run that could not scan: one plain line, a non-zero exit, nothing written."""
        code, out, err = self.run_scan(*argv)
        self.assertEqual((code, out, os.path.exists(self.out)), (1, "", False), err)
        self.assertEqual(len(err.splitlines()), 1, err)
        return err.strip()

    def fixture(self, pair, interval, start, klines, bar_ms):
        """A hand-made recording: klines is [(high, low, close) or None for a gap]."""
        start = scan.parse_moment(start)
        rows = []
        for i, k in enumerate(klines):
            if k:
                at = start + i * bar_ms
                rows.append([at, k[2], k[0], k[1], k[2], "1", at + bar_ms - 1, "100", 1, "1", "1", "0"])
        with open(os.path.join(self.dir, "klines-%s-%s.json" % (pair, interval)), "w") as fh:
            json.dump({"start_ms": start, "end_ms": start + len(klines) * bar_ms, "klines": rows}, fh)


class OpeningRange(Command):
    def test_a_winter_day_prints_and_writes_the_breakouts(self):
        code, out, err = self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 15:50Z")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Opening Range 2026-12-22T14:30:00Z to 2026-12-22T14:45:00Z", out)
        self.assertIn("3 of 5 Pairs", out)
        lines = [ln.split() for ln in out.splitlines() if ln.startswith("  2026")]
        self.assertEqual(lines, [
            ["2026-12-22T15:40:00Z", "BTCUSDT", "45594.83", "range", "45248.2", "to", "45510", "+0.19%", "over"],
            ["2026-12-22T15:45:00Z", "XRPUSDT", "0.7456", "range", "0.7407", "to", "0.7446", "+0.13%", "over"],
            ["2026-12-22T15:50:00Z", "SOLUSDT", "57.75", "range", "57.28", "to", "57.66", "+0.16%", "over"]])
        doc = self.watchlist()
        self.assertEqual((doc["created_by"], doc["mode"], doc["day"], doc["created_ms"], doc["pairs"], doc["scanned"]),
                         ("trader-scanner", "orb", "2026-12-22", scan.parse_moment("2026-12-22 15:50Z"), CORE, 5))
        self.assertEqual(doc["hits"][0], {
            "symbol": "BTCUSDT", "setups": ["orb"], "price": "45594.83", "range_high": "45510",
            "range_low": "45248.2", "closed_ms": scan.parse_moment("2026-12-22 15:40Z"), "pct_over": 0.19})

    def test_the_forming_bar_is_never_counted(self):
        # the recording holds SOLUSDT's finished 15:45 bar, which closed above the range at 15:50
        code, out, _ = self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 15:49:59Z")
        self.assertEqual([h["symbol"] for h in self.watchlist()["hits"]], ["BTCUSDT", "XRPUSDT"])

    def test_a_summer_day_starts_an_hour_earlier_in_utc(self):
        code, out, _ = self.run_scan("orb", "--offline", SUMMER, "--now", "2026-07-14 11:00 NY", "--json")
        doc = json.loads(out)
        self.assertEqual((code, doc), (0, self.watchlist()))
        self.assertEqual(doc["opening_range"], {"start_ms": scan.parse_moment("2026-07-14 13:30Z"),
                                                "end_ms": scan.parse_moment("2026-07-14 13:45Z")})
        self.assertEqual([(h["symbol"], h["price"], h["range_high"], scan.iso(h["closed_ms"])) for h in doc["hits"]],
                         [("BTCUSDT", "64014.01", "63980.15", "2026-07-14T14:40:00Z"),
                          ("ETHUSDT", "1881.16", "1880.91", "2026-07-14T15:00:00Z"),
                          ("ADAUSDT", "0.1644", "0.1643", "2026-07-14T15:00:00Z")])

    def test_no_breakout_yet_is_a_result(self):
        code, out, err = self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 15:00Z")
        self.assertEqual((code, err), (1, ""))
        self.assertIn("0 of 5 Pairs", out)
        self.assertEqual(self.watchlist()["hits"], [])

    def test_a_weekend_has_no_opening_range(self):
        for command in (["orb"], ["orb", "--json"]):
            err = self.refused(*command, "--offline", WINTER, "--now", "2026-12-20 15:50Z")
            self.assertIn("no Opening Range today: 2026-12-20", err)
            self.assertIn("weekend", err)
        # Friday evening in New York is already Saturday's Trading Day
        err = self.refused("orb", "--offline", WINTER, "--now", "2026-12-18 19:10 NY")
        self.assertIn("2026-12-19 (UTC) is a weekend day", err)

    def test_before_the_first_bar_after_the_range_closes(self):
        for now in ("2026-12-22 00:10Z", "2026-12-22 14:40Z", "2026-12-22 14:49:59Z"):
            self.assertIn("2026-12-22T14:50:00Z", self.refused("orb", "--offline", WINTER, "--now", now))
        self.assertEqual(self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 14:50Z")[2], "")

    def test_only_the_pairs_asked_for(self):
        code, _, _ = self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 15:50Z",
                                   "--pairs", "solusdt, ETHUSDT,SOLUSDT")
        doc = self.watchlist()
        self.assertEqual((code, doc["pairs"], [h["symbol"] for h in doc["hits"]]),
                         (0, ["SOLUSDT", "ETHUSDT"], ["SOLUSDT"]))

    def test_only_usdt_pairs_are_scanned(self):
        for bad in ("TSLA", "BTC/USDT", "../BTCUSDT", ","):
            self.refused("orb", "--offline", WINTER, "--now", "2026-12-22 15:50Z", "--pairs", bad)

    def test_a_breakout_closes_strictly_above_the_range_high(self):
        flat, poke, equal, above = ("10", "9", "9.5"), ("12", "9", "9.5"), ("10", "9", "10"), ("11", "9", "10.5")
        self.fixture("BTCUSDT", "5m", "2026-12-22 14:30Z", [flat] * 3 + [poke, equal, above], 300000)
        self.run_scan("orb", "--offline", self.dir, "--now", "2026-12-22 15:00Z", "--pairs", "BTCUSDT")
        hit, = self.watchlist()["hits"]
        self.assertEqual((hit["price"], scan.iso(hit["closed_ms"])), ("10.5", "2026-12-22T15:00:00Z"))

    def test_a_range_with_a_missing_bar_is_unusable_and_a_later_gap_has_no_price(self):
        flat, above = ("10", "9", "9.5"), ("11", "9", "10.5")
        self.fixture("BTCUSDT", "5m", "2026-12-22 14:30Z", [flat, None, flat, above], 300000)
        self.fixture("ETHUSDT", "5m", "2026-12-22 14:30Z", [flat] * 3 + [None, above], 300000)
        for pair, now in (("BTCUSDT", "14:50Z"), ("ETHUSDT", "14:55Z")):
            code, out, _ = self.run_scan("orb", "--offline", self.dir, "--now", "2026-12-22 " + now, "--pairs", pair)
            doc = self.watchlist()
            if pair == "BTCUSDT":
                self.assertEqual((code, doc["hits"], doc["scanned"], list(doc["unusable"])), (1, [], 0, ["BTCUSDT"]))
                self.assertIn("BTCUSDT: 2 of 3 Opening Range bars", out)
            else:
                self.assertEqual((code, scan.iso(doc["hits"][0]["closed_ms"])), (0, "2026-12-22T14:55:00Z"))


class Daily(Command):
    def test_setups_through_the_last_whole_trading_day(self):
        code, out, err = self.run_scan("daily", "--offline", WINTER, "--now", "2026-12-23 00:00Z")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2026-12-22", out)
        doc = self.watchlist()
        self.assertEqual((doc["mode"], doc["day"], doc["scanned"]), ("daily", "2026-12-22", 5))
        self.assertEqual([(h["symbol"], h["setups"], h["price"], h["rsi"]) for h in doc["hits"]],
                         [("BTCUSDT", ["reclaim_ma20"], "48033.77", 43.3), ("SOLUSDT", ["reclaim_ma20"], "60.41", 45.5),
                          ("XRPUSDT", ["reclaim_ma20"], "0.7795", 41.6), ("ADAUSDT", ["reclaim_ma20"], "0.1304", 45.9)])
        self.assertEqual(doc["hits"][0]["volume_usdt"], "1518643877.64185510")

    def test_todays_forming_bar_is_left_out(self):
        code, _, _ = self.run_scan("daily", "--offline", WINTER, "--now", "2026-12-22 23:59:59Z")
        self.assertEqual((code, self.watchlist()["day"], self.watchlist()["hits"]), (1, "2026-12-21", []))

    def test_oversold_and_its_bounce(self):
        self.run_scan("daily", "--offline", WINTER, "--now", "2026-12-07 09:00Z")
        self.assertEqual([(h["symbol"], h["setups"], h["rsi"]) for h in self.watchlist()["hits"]],
                         [("BTCUSDT", ["oversold", "oversold_bounce"], 22.5),
                          ("ETHUSDT", ["oversold", "oversold_bounce"], 27.6),
                          ("SOLUSDT", ["oversold_bounce"], 31.2),
                          ("XRPUSDT", ["oversold", "oversold_bounce"], 25.0),
                          ("ADAUSDT", ["oversold_bounce"], 31.3)])

    def daily(self, closes):
        """The setups of a Pair whose last Trading Days closed at `closes`, or why it was unusable."""
        self.fixture("BTCUSDT", "1d", "2026-09-23 00:00Z",
                     [None] * (90 - len(closes)) + [c and (str(c), str(c), str(c)) for c in closes] + [None], 86400000)
        self.run_scan("daily", "--offline", self.dir, "--now", "2026-12-22 09:00Z", "--pairs", "BTCUSDT")
        doc = self.watchlist()
        return doc["unusable"].get("BTCUSDT") or [s for h in doc["hits"] for s in h["setups"]]

    def test_breakout_and_bull_flag_count_trading_days(self):
        self.assertEqual(self.daily([99, 100] * 20 + [100]), [])                 # level with the high is no breakout
        self.assertEqual(self.daily([99, 100] * 20 + [101]), ["breakout_20d"])
        pole = [100] * 25 + list(range(102, 122, 2))                             # up 20 % over 10 Trading Days
        self.assertEqual(self.daily(pole + [119, 118, 119, 118, 119]), ["bull_flag"])
        self.assertEqual(self.daily(pole + [119, 118, 119, 112, 119]), [])       # not inside a 5 % range

    def test_a_missing_trading_day_is_never_counted_across(self):
        self.assertEqual(self.daily([100, 99] * 15), [])
        self.assertIn("29 whole Trading Days", self.daily([100] * 20 + [None] + [100, 99] * 14 + [100]))
        self.assertIn("0 whole Trading Days", self.daily([100] * 40 + [None]))   # yesterday is missing


class Refusals(Command):
    def test_an_unresolvable_host_is_the_one_dns_line(self):
        gone = socket.gaierror(11001, "getaddrinfo failed")
        for command in ("orb", "daily"):
            with mock.patch.object(socket, "getaddrinfo", side_effect=gone):
                self.assertEqual(self.refused(command, "--now", "2026-12-22 15:50Z"),
                                 "can't resolve data-api.binance.vision: your DNS is blocking it, "
                                 "see the README (Network)")

    def test_offline_needs_now_and_now_needs_a_zone(self):
        self.assertEqual(self.refused("orb", "--offline", WINTER), "--offline needs --now")
        self.assertIn("add Z for UTC, or NY for New York time",
                      self.refused("orb", "--offline", WINTER, "--now", "2026-12-22 15:50"))

    def test_a_live_run_cannot_be_pinned_to_the_future(self):
        # a kline still forming now would look closed to a later moment
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("went online")):
            self.assertIn("--now is in the future", self.refused("orb", "--now", "2199-12-23 15:50Z"))

    def test_outside_the_recording(self):
        self.assertIn("klines-BTCUSDT-5m", self.refused("orb", "--offline", SUMMER, "--now", "2026-07-15 15:00Z"))
        self.assertIn("no fixture for klines-BTCUSDT-5m",
                      self.refused("orb", "--offline", self.dir, "--now", "2026-12-22 15:50Z"))

    def test_no_write_leaves_the_watchlist_alone(self):
        code, _, _ = self.run_scan("orb", "--offline", WINTER, "--now", "2026-12-22 15:50Z", "--no-write")
        self.assertEqual((code, os.path.exists(self.out)), (0, False))


if __name__ == "__main__":
    unittest.main()
