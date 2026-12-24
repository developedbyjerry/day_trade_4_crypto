import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import FIX, ROOT, load

entry = load("trader-entry", "entry")

WINTER = os.path.join(FIX, "binance", "2026-12")  # the core five: 5m bars Dec 20 (a Sunday) to 22 2026
SUMMER = os.path.join(FIX, "binance", "2026-07")  # the core five: 5m bars around the open of Jul 14 2026
at = entry.parse_moment


class Command(unittest.TestCase):
    """The entry timer's command line, in a temporary working folder."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def run_entry(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = entry.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def check(self, pair, now, *more, folder=WINTER):
        """(exit code, the --json answer) of one check."""
        code, out, err = self.run_entry("check", pair, "--offline", folder, "--now", now, "--json", *more)
        self.assertEqual(err, "")
        return code, json.loads(out)

    def refused(self, *argv):
        """A run that could not answer: one plain line, a non-zero exit, nothing written."""
        code, out, err = self.run_entry(*argv)
        self.assertEqual((code, out, os.path.exists("trader")), (1, "", False), err)
        self.assertEqual(len(err.splitlines()), 1, err)
        return err.strip()

    def write(self, name, doc):
        os.makedirs("trader", exist_ok=True)
        with open(os.path.join("trader", name), "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def written(self, path=os.path.join("trader", "entry.json")):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def fixture(self, start, klines, pair="BTCUSDT"):
        """A hand-made recording: klines is [(high, low, close) or (high, low, close, volume), or None for a gap]."""
        start, rows = at(start), []
        for i, k in enumerate(klines):
            if k:
                open_ms, volume = start + i * 300000, k[3] if len(k) > 3 else "1"
                rows.append([open_ms, k[2], k[0], k[1], k[2], volume, open_ms + 299999, "100", 1, "1", "1", "0"])
        with open("klines-%s-5m.json" % pair, "w") as fh:
            json.dump({"start_ms": start, "end_ms": start + len(klines) * 300000, "klines": rows}, fh)


class OpeningRange(Command):
    def test_triggers_when_the_bar_closes_above_the_range_high(self):
        code, doc = self.check("BTCUSDT", "2026-12-22 15:40Z")
        self.assertEqual((code, doc["status"], doc["symbol"], doc["setup"], doc["day"]),
                         (0, "triggered", "BTCUSDT", "orb", "2026-12-22"))
        self.assertEqual(doc["trigger"], {"open_ms": at("2026-12-22 15:35Z"), "closed_ms": at("2026-12-22 15:40Z"),
                                          "price": "45594.83", "pct_over": 0.19, "volume_x": 1.11})
        self.assertEqual(doc["opening_range"], {"start_ms": at("2026-12-22 14:30Z"), "end_ms": at("2026-12-22 14:45Z"),
                                                "high": "45510", "low": "45248.2"})
        self.assertEqual(doc["level"], "45510")

    def test_waits_while_the_breakout_bar_is_still_forming(self):
        # the recording holds the finished 15:35 bar, which closed above the range at 15:40
        code, doc = self.check("BTCUSDT", "2026-12-22 15:39:59Z")
        self.assertEqual((code, doc["status"], doc["trigger"]), (1, "waiting", None))
        self.assertEqual((doc["last"]["open_ms"], doc["forming"]),
                         (at("2026-12-22 15:30Z"), {"open_ms": at("2026-12-22 15:35Z"),
                                                    "closes_ms": at("2026-12-22 15:40Z")}))

    def test_a_forming_bars_recorded_close_is_never_shown(self):
        for form in ([], ["--json"]):
            _, out, _ = self.run_entry("check", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 15:39Z", *form)
            self.assertNotIn("45594.83", out)
        self.assertIn("still forming", self.run_entry("check", "BTCUSDT", "--offline", WINTER,
                                                      "--now", "2026-12-22 15:39Z")[1])

    def test_a_wick_above_or_a_close_level_with_the_high_waits(self):
        _, doc = self.check("BTCUSDT", "2026-12-22 14:55Z")     # the 14:50 bar's high is 45539.54, its close 45352.3
        self.assertEqual((doc["status"], doc["last"]["close"]), ("waiting", "45352.3"))
        _, doc = self.check("SOLUSDT", "2026-12-22 15:00Z")     # the 14:55 bar closed at 57.66, the range high
        self.assertEqual((doc["status"], doc["last"]["close"], doc["level"]), ("waiting", "57.66", "57.66"))
        self.assertIn("level with the range high 57.66", doc["reason"])

    def test_a_summer_range_starts_an_hour_earlier_in_utc(self):
        code, doc = self.check("BTCUSDT", "2026-07-14 10:40 NY", folder=SUMMER)
        self.assertEqual((code, doc["trigger"]["price"], doc["trigger"]["closed_ms"], doc["opening_range"]["start_ms"]),
                         (0, "64014.01", at("2026-07-14 14:40Z"), at("2026-07-14 13:30Z")))

    def test_a_weekend_is_refused(self):
        for command in (["check", "BTCUSDT"], ["check", "BTCUSDT", "--json", "--write"], ["watch", "BTCUSDT"]):
            err = self.refused(*command, "--offline", WINTER, "--now", "2026-12-20 15:40Z")
            self.assertIn("no Opening Range today: 2026-12-20 (UTC) is a weekend day", err)

    def test_before_and_while_the_range_forms(self):
        _, doc = self.check("BTCUSDT", "2026-12-22 09:00Z")
        self.assertEqual((doc["status"], doc["opening_range"], doc["level"]), ("waiting", None, None))
        self.assertIn("2026-12-22T14:30:00Z", doc["reason"])
        _, doc = self.check("BTCUSDT", "2026-12-22 14:44Z")
        self.assertEqual((doc["status"], doc["opening_range"]), ("waiting", None))
        self.assertIn("2 of 3", doc["reason"])
        _, doc = self.check("BTCUSDT", "2026-12-22 14:45Z")
        self.assertEqual((doc["status"], doc["level"]), ("waiting", "45510"))

    def test_the_first_close_above_stays_the_trigger(self):
        code, out, _ = self.run_entry("check", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 23:59Z")
        self.assertEqual(code, 0)
        self.assertIn("TRIGGERED 2026-12-22T15:40:00Z at 45594.83", out)
        self.assertIn("499 minutes ago", out)
        self.assertNotIn("This is the moment", out)

    def test_a_missing_range_bar_is_no_data_and_a_later_gap_has_no_price(self):
        flat, above = ("10", "9", "9.5"), ("11", "9", "10.5")
        self.fixture("2026-12-22 14:30Z", [flat, None, flat, above])
        code, doc = self.check("BTCUSDT", "2026-12-22 14:50Z", folder=".")
        self.assertEqual((code, doc["status"], doc["trigger"]), (1, "no-data", None))
        self.assertIn("2 of 3 Opening Range bars", doc["reason"])
        self.write("config.json", {"no_entries_after": "14:50"})
        self.assertEqual(self.check("BTCUSDT", "2026-12-22 14:50Z", folder=".")[1]["status"], "no-data")
        self.write("config.json", {})
        self.fixture("2026-12-22 14:30Z", [flat] * 3 + [None, above])
        code, doc = self.check("BTCUSDT", "2026-12-22 14:55Z", folder=".")
        self.assertEqual((code, doc["trigger"]["closed_ms"]), (0, at("2026-12-22 14:55Z")))

    def test_volume_confirmation_moves_the_trigger(self):
        code, doc = self.check("SOLUSDT", "2026-12-22 15:50Z", "--min-volume-x", "1")
        self.assertEqual((code, doc["status"]), (1, "waiting"))
        self.assertIn("0.56x the range's average volume, under your 1x", doc["reason"])
        code, doc = self.check("SOLUSDT", "2026-12-22 20:00Z", "--min-volume-x", "1")
        self.assertEqual((code, doc["trigger"]["price"], doc["trigger"]["closed_ms"], doc["trigger"]["volume_x"]),
                         (0, "57.95", at("2026-12-22 19:55Z"), 1.34))


class Level(Command):
    def test_a_level_works_on_a_weekend(self):
        self.fixture("2026-12-20 00:00Z", [("10", "9", "9.5"), ("12", "9", "11"), ("12", "9", "11.01"), ("9", "9", "9")])
        code, doc = self.check("BTCUSDT", "2026-12-20 00:20Z", "--setup", "level", "--level", "11.00", folder=".")
        self.assertEqual((code, doc["setup"], doc["level"], doc["opening_range"]), (0, "level", "11", None))
        self.assertEqual((doc["trigger"]["price"], doc["trigger"]["closed_ms"]), ("11.01", at("2026-12-20 00:15Z")))

    def test_flags_that_do_not_fit_the_setup(self):
        now = ["--offline", WINTER, "--now", "2026-12-22 15:40Z"]
        self.assertIn("--setup level needs --level", self.refused("check", "BTCUSDT", "--setup", "level", *now))
        self.assertIn("--level is for --setup level", self.refused("check", "BTCUSDT", "--level", "5", *now))
        self.assertIn("--min-volume-x", self.refused("check", "BTCUSDT", "--setup", "level", "--level", "5",
                                                     "--min-volume-x", "1", *now))
        for bad in ("0", "abc", "NaN"):
            self.refused("check", "BTCUSDT", "--setup", "level", "--level", bad, *now)
            self.refused("check", "BTCUSDT", "--min-volume-x", bad, *now)


class QuietHours(Command):
    def config(self, before=None, after=None):
        self.write("config.json", {"budget": 5000, "taker_fee_pct": 0.1,
                                   "no_entries_before": before, "no_entries_after": after})

    def test_none_by_default(self):
        self.config()
        self.assertEqual(self.check("BTCUSDT", "2026-12-22 15:40Z")[1]["status"], "triggered")

    def test_no_entry_before_the_start(self):
        self.config(before="15:45")
        _, doc = self.check("BTCUSDT", "2026-12-22 15:40Z")
        self.assertEqual(doc["status"], "waiting")
        self.assertIn("no entries before 15:45 UTC", doc["reason"])
        _, doc = self.check("BTCUSDT", "2026-12-22 15:45Z")     # a close at the start counts
        self.assertEqual((doc["trigger"]["closed_ms"], doc["trigger"]["price"]), (at("2026-12-22 15:45Z"), "45593.24"))

    def test_no_entry_at_or_after_the_end(self):
        self.config(after="15:40")
        self.assertEqual(self.check("BTCUSDT", "2026-12-22 15:39Z")[1]["status"], "waiting")
        code, doc = self.check("BTCUSDT", "2026-12-22 15:40Z")
        self.assertEqual((code, doc["status"], doc["trigger"]), (1, "expired", None))
        self.assertIn("15:40", doc["reason"])
        self.config(after="15:45")
        self.assertEqual(self.check("BTCUSDT", "2026-12-22 18:00Z")[1]["status"], "triggered")

    def test_a_bad_config_is_one_line(self):
        now = ["check", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 15:40Z"]
        for doc, says in (({"no_entries_before": "9:45am"}, "no_entries_before"),
                          ({"no_entries_before": "15:00", "no_entries_after": "15:00"}, "earlier"),
                          ("{nope", "not valid JSON"), ("[]", "config.json")):
            self.write("config.json", doc)
            code, out, err = self.run_entry(*now)
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
            self.assertIn(says, err)


class Check(Command):
    def test_words_and_the_file_for_the_exit_planner(self):
        code, out, err = self.run_entry("check", "btcusdt", "--offline", WINTER, "--now", "2026-12-22 15:40Z", "--write")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Opening Range 2026-12-22T14:30:00Z to 2026-12-22T14:45:00Z: high 45510, low 45248.2", out)
        self.assertIn("TRIGGERED 2026-12-22T15:40:00Z at 45594.83: the 15:35 bar closed above the range high 45510 "
                      "(+0.19%)", out)
        self.assertIn("Nothing was placed", out)
        self.assertIn("/trader-exit", out)
        doc = self.written()
        self.assertEqual(doc, self.check("BTCUSDT", "2026-12-22 15:40Z")[1])
        self.assertEqual((doc["created_by"], doc["created_ms"], doc["source"], doc["offline"]),
                         ("trader-entry", at("2026-12-22 15:40Z"), "binance", "2026-12"))

    def test_nothing_is_written_unless_asked(self):
        self.check("BTCUSDT", "2026-12-22 15:40Z")
        self.assertFalse(os.path.exists("trader"))
        self.run_entry("check", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 15:30Z", "--write", "e.json")
        self.assertEqual(self.written("e.json")["status"], "waiting")

    def test_refusals(self):
        for bad in ("TSLA", "BTC/USDT", "../BTCUSDT"):
            self.assertIn("Not a USDT Pair", self.refused("check", bad, "--offline", WINTER, "--now", "2026-12-22 15:40Z"))
        self.assertEqual(self.refused("check", "BTCUSDT", "--offline", WINTER), "--offline needs --now")
        self.assertIn("add Z for UTC", self.refused("check", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 15:40"))
        self.assertIn("no fixture", self.refused("check", "DOGEUSDT", "--offline", WINTER, "--now", "2026-12-22 15:40Z"))
        with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("went online")):
            self.assertIn("--now is in the future", self.refused("check", "BTCUSDT", "--now", "2199-12-23 15:40Z"))

    def test_an_unresolvable_host_is_the_one_dns_line(self):
        gone = socket.gaierror(11001, "getaddrinfo failed")
        for command in ("check", "watch"):
            with mock.patch.object(socket, "getaddrinfo", side_effect=gone):
                self.assertEqual(self.refused(command, "BTCUSDT", "--now", "2026-12-22 15:40Z"),
                                 "can't resolve data-api.binance.vision: your DNS is blocking it, "
                                 "see the README (Network)")


class Watch(Command):
    def watch(self, *argv, folder=WINTER):
        code, out, err = self.run_entry("watch", *argv, "--offline", folder)
        return code, out.splitlines(), err

    def test_replays_bar_by_bar_and_stops_on_the_trigger(self):
        code, lines, err = self.watch("BTCUSDT", "--now", "2026-12-22 14:00Z")
        self.assertEqual((code, err), (0, ""))
        bars = [ln for ln in lines if " bar closed at " in ln and not ln.startswith("TRIGGERED")]
        self.assertEqual([ln.split()[0] for ln in bars], ["14:30", "14:35", "14:40", "14:45", "14:50", "14:55", "15:00",
                                                         "15:05", "15:10", "15:15", "15:20", "15:25", "15:30", "15:35"])
        self.assertIn("Opening Range set: high 45510, low 45248.2", bars[2])
        self.assertEqual(bars[4], "14:50 bar closed at 45352.3, 157.7 under the range high 45510 (-0.35%)")
        self.assertEqual(bars[-1], "15:35 bar closed at 45594.83, above the range high 45510 (+0.19%)")
        self.assertEqual(sum("TRIGGERED" in ln for ln in lines), 1)
        self.assertEqual(self.written()["trigger"], self.check("BTCUSDT", "2026-12-22 15:40Z")[1]["trigger"])

    def test_until_and_expiry_stop_without_writing(self):
        code, lines, _ = self.watch("BTCUSDT", "--now", "2026-12-22 14:50Z", "--until", "15:00")
        self.assertEqual((code, os.path.exists("trader")), (1, False))
        self.assertIn("Stopped at --until 2026-12-22T15:00:00Z", lines[-1])
        self.assertIn("14:55 bar closed", lines[-2])
        self.write("config.json", {"no_entries_after": "15:30"})
        code, lines, _ = self.watch("BTCUSDT", "--now", "2026-12-22 15:20Z")
        self.assertEqual((code, lines[-1].split()[0]), (1, "EXPIRED"))
        self.assertFalse(os.path.exists(os.path.join("trader", "entry.json")))

    def test_an_until_already_past_is_refused(self):
        for until in ("14:00", "15:20"):
            self.assertIn("--until 2026-12-22T%s:00Z is already past" % until, self.refused(
                "watch", "BTCUSDT", "--offline", WINTER, "--now", "2026-12-22 15:20Z", "--until", until))

    def test_a_setup_ends_with_its_trading_day(self):
        flat, above = ("10", "9", "9.5"), ("11", "9", "10.5")
        self.fixture("2026-12-21 00:00Z", [flat] * 287 + [above] * 3)   # the 23:55 bar closes the next Trading Day
        code, lines, err = self.watch("BTCUSDT", "--setup", "level", "--level", "10", "--now", "2026-12-21 23:50Z",
                                      folder=".")
        self.assertEqual((code, err, lines[-1].split()[0]), (1, "", "EXPIRED"))
        self.assertIn("2026-12-22T00:00:00Z", lines[-1])

    def test_a_missing_range_bar_ends_the_watch(self):
        flat = ("10", "9", "9.5")
        self.fixture("2026-12-22 14:30Z", [flat, None, flat, flat, flat])
        code, lines, _ = self.watch("BTCUSDT", "--now", "2026-12-22 14:36Z", folder=".")
        self.assertEqual((code, lines[-1].startswith("NO DATA")), (1, True))

    def test_a_replay_past_the_recording_is_one_line(self):
        code, _, err = self.watch("SOLUSDT", "--now", "2026-07-14 15:00Z", folder=SUMMER)
        self.assertEqual(code, 0)                                # SOLUSDT triggered at 15:35, inside the recording
        self.fixture("2026-12-22 14:30Z", [("10", "9", "9.5")] * 4)
        code, _, err = self.watch("BTCUSDT", "--now", "2026-12-22 14:45Z", folder=".")
        self.assertEqual((code, len(err.splitlines())), (1, 1))
        self.assertIn("klines-BTCUSDT-5m.json", err)


class LiveWatch(unittest.TestCase):
    """watch as it runs live: a real clock and an unreliable network, both faked at the seams main() passes down."""
    RULE = {"setup": "orb", "level": None, "min_volume_x": None, "before": None, "after": None}

    def setUp(self):
        self.t, self.naps, self.asked, self.lines = at("2026-12-22 15:27Z"), [], [], []
        self.answer = lambda path, params: self.source.get(path, params)
        self.source = entry.FixtureSource(WINTER)

    def get(self, path, params):
        self.asked.append(entry.iso(self.t)[11:19])
        return self.answer(path, params)

    def sleep(self, seconds):
        self.naps.append(seconds)
        self.t += int(seconds * 1000)

    def watch(self, until=None):
        clock = entry.LiveClock(lambda: self.t, self.sleep)
        return entry.watch(self, clock, "BTCUSDT", self.RULE, self.lines.append, until)

    def arrives(self, bar, moment):
        """That one bar is missing from Binance's answers until the moment."""
        self.answer = lambda path, params: [r for r in self.source.get(path, params)
                                            if r[0] != at(bar) or self.t >= at(moment)]

    def test_asks_just_after_each_bar_closes(self):
        state, now = self.watch()
        self.assertEqual((state["trigger"]["price"], entry.iso(now)), ("45594.83", "2026-12-22T15:40:02Z"))
        self.assertEqual(self.asked, ["15:27:00", "15:30:02", "15:35:02", "15:40:02"])
        self.assertLessEqual(max(self.naps), 30)

    def test_a_computer_that_slept_catches_up_when_it_wakes(self):
        def sleep(seconds):
            self.sleep(seconds)
            if len(self.naps) == 2:
                self.t += 11 * 60000
        clock = entry.LiveClock(lambda: self.t, sleep)
        state, _ = entry.watch(self, clock, "BTCUSDT", self.RULE, self.lines.append)
        self.assertEqual(self.asked[:2], ["15:27:00", "15:39:00"])
        text = "\n".join(self.lines)
        self.assertIn("15:25 bar closed", text)                  # the bars it slept through, one line each
        self.assertIn("15:30 bar closed", text)
        self.assertEqual(state["trigger"]["closed_ms"], at("2026-12-22 15:40Z"))

    def test_asks_again_soon_when_the_bar_is_late(self):
        def late(path, params):
            rows = self.source.get(path, params)
            return [r for r in rows if self.t >= at("2026-12-22 15:41Z") or r[0] < at("2026-12-22 15:35Z")]
        self.answer = late
        state, now = self.watch()
        self.assertEqual(self.asked[3:], ["15:40:02", "15:40:32", "15:41:02"])
        self.assertEqual(state["status"], "triggered")

    def test_a_dropped_connection_is_tried_again_but_not_forever(self):
        def flaky(path, params):
            if at("2026-12-22 15:30Z") <= self.t < at("2026-12-22 15:31Z"):
                raise entry.BlockError("can't reach Binance")
            return self.source.get(path, params)
        self.answer = flaky
        self.assertEqual(self.watch()[0]["status"], "triggered")
        self.assertEqual(sum("can't reach Binance" in ln for ln in self.lines), 2)

    def test_five_failed_reads_in_a_row_stop_the_watch(self):
        self.answer = lambda path, params: (self.source.get(path, params) if len(self.asked) == 1 else self.fail_read())
        with self.assertRaises(entry.BlockError):
            self.watch()
        self.assertEqual(len(self.asked), 1 + 5)

    def fail_read(self):
        raise entry.BlockError("can't reach Binance")

    def test_a_watch_started_before_the_range_survives_a_dropped_connection(self):
        self.t = at("2026-12-22 14:00Z")
        self.answer = lambda path, params: self.fail_read() if len(self.asked) == 1 else self.source.get(path, params)
        self.assertEqual(self.watch()[0]["status"], "triggered")

    def test_a_refusal_from_binance_is_never_retried(self):
        for says in ("Binance has blocked this IP for 3600 s", "Binance asked us to slow down: try again in 600 s"):
            self.t, self.asked = at("2026-12-22 15:27Z"), []

            def refuse(path, params):
                if len(self.asked) == 1:
                    return self.source.get(path, params)
                raise entry.BlockError(says)
            self.answer = refuse
            with self.assertRaisesRegex(entry.BlockError, says):
                self.watch()
            self.assertEqual(len(self.asked), 2)

    def test_until_waits_a_moment_for_a_late_bar_but_not_forever(self):
        self.arrives("2026-12-22 15:35Z", "2026-12-22 15:40:10Z")
        self.assertEqual(self.watch(at("2026-12-22 15:40Z"))[0]["status"], "triggered")
        self.t = at("2026-12-22 15:27Z")
        self.arrives("2026-12-22 15:35Z", "2026-12-22 16:30Z")
        state, now = self.watch(at("2026-12-22 15:40Z"))
        self.assertEqual((state["status"], entry.iso(now)[11:16]), ("waiting", "15:41"))

    def test_a_late_range_bar_is_waited_for(self):
        self.t = at("2026-12-22 14:41Z")
        self.arrives("2026-12-22 14:35Z", "2026-12-22 14:45:20Z")
        self.assertEqual(self.watch()[0]["status"], "triggered")

    def test_the_moment_passing_between_two_looks_at_the_clock_is_no_error(self):
        looks = iter([0, 5000, 5000])
        entry.LiveClock(lambda: next(looks), lambda s: self.assertGreaterEqual(s, 0)).sleep_until(3000)

    def test_a_replay_reads_up_to_the_present(self):
        clock = entry.ReplayClock(self.t, at("2026-12-22 15:40:01Z"))
        state, _ = entry.watch(self, clock, "BTCUSDT", self.RULE, self.lines.append)
        self.assertEqual(state["status"], "triggered")

    def test_a_first_read_that_fails_stops_at_once(self):
        self.answer = lambda path, params: self.fail_read()
        with self.assertRaises(entry.BlockError):
            self.watch()
        self.assertEqual(len(self.asked), 1)

    def test_a_replay_of_live_data_stops_at_the_present(self):
        clock = entry.ReplayClock(self.t, at("2026-12-22 15:33Z"))
        with self.assertRaisesRegex(entry.EntryError, "without --now"):
            entry.watch(self, clock, "BTCUSDT", self.RULE, self.lines.append)


class Watchlist(Command):
    def test_every_pair_the_scanner_found(self):
        self.write("watchlist.json", {"created_by": "trader-scanner", "hits": [
            {"symbol": "BTCUSDT", "setups": ["orb"]}, {"symbol": "ETHUSDT", "setups": ["orb"]}]})
        code, out, err = self.run_entry("watchlist", "--offline", WINTER, "--now", "2026-12-22 15:40Z")
        self.assertEqual((code, err), (0, ""))
        rows = [ln.split() for ln in out.splitlines()]
        self.assertIn(["BTCUSDT", "triggered", "2026-12-22T15:40:00Z", "45594.83", "45510", "45594.83", "+0.19%"], rows)
        self.assertIn("1 of 2 triggered", out)
        code, out, _ = self.run_entry("watchlist", "--offline", WINTER, "--now", "2026-12-22 15:39Z", "--json")
        self.assertEqual((code, [d["status"] for d in json.loads(out)]), (1, ["waiting", "waiting"]))
        self.assertFalse(os.path.exists(os.path.join("trader", "entry.json")))

    def test_a_list_from_another_trading_day_says_so(self):
        for made, says in (("2026-12-22 14:55Z", ""), ("2026-12-18 15:00Z", "the watchlist is from 2026-12-18")):
            self.write("watchlist.json", {"created_ms": at(made), "hits": [{"symbol": "BTCUSDT"}]})
            code, _, err = self.run_entry("watchlist", "--offline", WINTER, "--now", "2026-12-22 15:40Z")
            self.assertEqual(code, 0)
            self.assertIn(says, err)
            self.assertEqual(bool(err), bool(says))

    def test_refusals(self):
        run = ["watchlist", "--offline", WINTER, "--now", "2026-12-22 15:40Z"]
        self.assertIn("/trader-scanner", self.refused(*run))
        for doc, says in (({"hits": []}, "no hits"), ({"hits": [{"symbol": "TSLA"}]}, "Not a USDT Pair"),
                          ({"hits": [5]}, "hits"), ("{nope", "not valid JSON")):
            self.write("watchlist.json", doc)
            code, out, err = self.run_entry(*run)
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
            self.assertIn(says, err)
        self.write("watchlist.json", {"hits": [{"symbol": "BTCUSDT"}]})
        code, _, err = self.run_entry("watchlist", "--offline", WINTER, "--now", "2026-12-20 15:40Z")
        self.assertEqual(code, 1)
        self.assertIn("no Opening Range today", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-entry", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        with open(os.path.join(ROOT, "trader-risk", "SKILL.md"), encoding="utf-8") as fh:
            risk = fh.read()
        self.assertEqual(text[text.index("## Safety"):], risk[risk.index("## Safety"):])
        low = " ".join(text.lower().split())
        for must in ("binance", "opening range", "weekend", "bar by bar", "usdt pair", "utc", "/trader-exit",
                     "nothing was placed", "45594.83", "most people who day trade lose money"):
            self.assertIn(must, low)
        for gone in ("yahoo", "nyse", "tsla", "holiday list", "--or-minutes", "early close"):
            self.assertNotIn(gone, low)


if __name__ == "__main__":
    unittest.main()
