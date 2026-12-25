import gzip
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal as D

from _load import FIX, ROOT, load

entry = load("trader-entry", "entry")
exitp = load("trader-exit", "exit")
tm = load("trader-timemachine", "timemachine")

AUTUMN = os.path.join(FIX, "binance", "2026-12-60d")            # BTCUSDT: 5m bars Oct 20 to Dec 22 2026, no gaps
PLAN = os.path.join(FIX, "trader-budget", "plan-btcusdt.json")  # what the exit planner wrote at 15:41
NOW = "2026-12-22 15:41Z"
at = tm.parse_moment
BAR, DAY = 300000, 86400000

with open(PLAN, encoding="utf-8") as _fh:
    GOOD = json.load(_fh)
with gzip.open(os.path.join(AUTUMN, "klines-BTCUSDT-5m.json.gz"), "rb") as _fh:
    RECORDED = json.loads(_fh.read())["klines"]
with open(os.path.join(AUTUMN, "exchangeInfo.json"), encoding="utf-8") as _fh:
    INFO = tm.load_json(_fh.read())


class Answers(object):
    """A Source over kline rows held in memory, so a test need not read the recording again."""
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def get(self, path, params):
        if path == "/api/v3/exchangeInfo":
            return dict(INFO, symbols=[s for s in INFO["symbols"] if s["symbol"] in params["symbols"]])
        self.asked.append((params["startTime"], params["endTime"]))
        return [r for r in self.rows if params["startTime"] <= r[0] <= params["endTime"]][:params["limit"]]


def kline(open_ms, o, h, l, c):
    return [open_ms, str(o), str(h), str(l), str(c), "1", open_ms + BAR - 1, "1", 1, "1", "1", "0"]


class Command(unittest.TestCase):
    """The Time Machine in a temporary working folder that holds the recorded plan."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.write("plan.json", GOOD)

    def write(self, name, doc):
        os.makedirs("trader", exist_ok=True)
        with open(os.path.join("trader", name), "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def read(self, name):
        with open(os.path.join("trader", name), encoding="utf-8") as fh:
            return fh.read()

    def run_script(self, script, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = script.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def run_tm(self, *argv, now=NOW, folder=AUTUMN):
        return self.run_script(tm, argv[0], "--offline", folder, "--now", now, *argv[1:])

    def refused(self, *argv, **where):
        """A refused run: one plain line, a non-zero exit, nothing written."""
        code, out, err = self.run_tm("run", "--write", *argv, **where)
        self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
        self.assertFalse(os.path.exists(os.path.join("trader", "timemachine.json")))
        return err.strip()

    def machine(self, rows=RECORDED, now=NOW, config=None, count=20, **run):
        """The document for the plan in trader/, over rows in memory."""
        self.write("config.json", config or {})
        now = at(now)
        plan = tm.read_plan("trader/plan.json", now)
        return tm.time_machine(plan, tm.read_config("trader/config.json"), Answers(rows), now, count=count, **run)


class Recorded(Command):
    """The recorded plan on the recorded bars. The expected figures come from a separate program."""

    def test_a_seeded_run_is_reproducible(self):
        code, first, err = self.run_tm("run", "--write")
        self.assertEqual((code, err), (0, ""))
        saved = self.read("timemachine.json")
        self.assertEqual(self.run_tm("run", "--write")[1], first)
        self.assertEqual(self.read("timemachine.json"), saved)
        doc = json.loads(saved)
        replays = doc["replays"]
        self.assertEqual(replays["counts"], {"take_profit": 1796, "stop": 7976, "open": 228})
        self.assertEqual((replays["count"], replays["seed"], replays["bars"], replays["net_winners"], replays["average_r"]),
                         (10000, 19, 96, 1954, "-0.4299"))
        self.assertEqual(replays["share_pct"], {"take_profit": "17.96", "stop": "79.76", "open": "2.28"})
        self.assertEqual(doc["pool"], {"days": 60, "usable": 60, "from": "2026-10-23", "to": "2026-12-21", "left_out": []})
        self.assertEqual((doc["created_by"], doc["created_ms"], doc["offline"], doc["symbol"], doc["day"], doc["entered_ms"]),
                         ("trader-timemachine", at(NOW), "2026-12-60d", "BTCUSDT", "2026-12-22", at("2026-12-22 15:40Z")))

    def test_another_seed_gives_other_replays_and_the_same_past(self):
        one, two = self.machine(count=300, days=25), self.machine(count=300, days=25, seed=7)
        self.assertNotEqual(one["replays"]["counts"], two["replays"]["counts"])
        self.assertEqual(one["past"], two["past"])

    def test_the_figures_are_the_exit_planners(self):
        doc = self.machine()
        self.assertEqual((doc["qty"], doc["net_risk"], doc["reward_risk"]),
                         (GOOD["figures"]["qty"], GOOD["figures"]["net_risk"], GOOD["reward_risk"]))

    def test_the_past_check(self):
        past = self.machine()["past"]
        self.assertEqual({key: past[key] for key in ("days", "traded", "no_trigger", "no_data", "refused", "unfinished",
                                                     "counts", "net_winners", "average_r")},
                         {"days": 42, "traded": 27, "no_trigger": 15, "no_data": 0, "refused": 0, "unfinished": 0,
                          "counts": {"take_profit": 2, "stop": 19, "open": 6}, "net_winners": 5, "average_r": "-0.4908"})
        self.assertEqual(past["trades"][1], {
            "day": "2026-10-27", "entered_ms": past["trades"][1]["entered_ms"], "entry": "80387.48", "stop": "80146.50",
            "take_profit": "81433.85", "outcome": "open", "r": "0.7478"})
        self.assertTrue(all(tm.opening_range(trade["day"]) for trade in past["trades"]))    # New York weekdays only

    def test_a_past_day_gets_the_plan_the_exit_planner_would_have_made(self):
        for stop, target in (("or-mid", "2R"), ("or-low", "1.5R"), ("pct:1", "2R"), ("atr:1.5", "3R")):
            self.write("plan.json", dict(GOOD, stop_rule=stop, target_rule=target))
            trades = {trade["day"]: trade for trade in self.machine(days=25)["past"]["trades"]}
            for day in ("2026-12-09", "2026-12-16"):
                late = day + " 23:59Z"
                self.run_script(entry, "check", "BTCUSDT", "--offline", AUTUMN, "--now", late, "--write")
                code, out, err = self.run_script(exitp, "plan", "--offline", AUTUMN, "--now", late, "--stop", stop,
                                                 "--target", target, "--json")
                self.assertEqual((code, err), (0, ""))
                plan = json.loads(out)
                self.assertEqual([plan[key] for key in ("entry", "stop", "take_profit")] + [plan["trigger"]["closed_ms"]],
                                 [trades[day][key] for key in ("entry", "stop", "take_profit", "entered_ms")])

    def test_nothing_after_the_entry_is_read(self):
        source = Answers(RECORDED)
        now = at("2026-12-22 23:00Z")
        tm.time_machine(tm.read_plan("trader/plan.json", now), tm.read_config("none"), source, now, count=1)
        self.assertEqual(max(last for _, last in source.asked), at("2026-12-22 15:40Z") - 1)

    def test_the_words(self):
        code, out, _ = self.run_tm("run", "--replays", "500")
        self.assertEqual(code, 0)
        for says in ("BTCUSDT", "45617.63", "45379.10", "46417.81", "Max Hold 480 minutes", "500 replays", "seed 19",
                     "60 usable days", "after fees and slippage", "42 New York weekdays", "27 trades", "Average R",
                     "toward the stop: at a net 2R", "33.3%", "not a prediction", "Nothing was placed", "/trader-budget"):
            self.assertIn(says, out)
        shown = [D(found) for found in re.findall(r"(?:first|open) +([0-9.]+)%", out)]
        self.assertEqual((len(shown), sum(shown)), (3, D(100)))

    def test_the_chart_draws_a_saved_run(self):
        self.run_tm("run", "--replays", "50", "--days", "20", "--write")
        code, drawn, err = self.run_script(tm, "chart", "--from")
        self.assertEqual((code, err), (0, ""))
        for says in ("46417.81 |", "45379.10 |", "45617.63 |", "take-profit", "15:40", "23:40  UTC", "* median"):
            self.assertIn(says, drawn)
        self.assertEqual(self.run_tm("chart", "--replays", "50", "--days", "20")[1], drawn)
        for doc in ({}, {"bands": 5}, dict(GOOD), "[]", "{"):
            self.write("timemachine.json", doc)
            code, out, err = self.run_script(tm, "chart", "--from")
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)


class Shares(unittest.TestCase):
    def test_the_three_shares_always_sum_to_100(self):
        for counts in ((1, 1, 1), (1, 0, 0), (2, 1, 0), (1, 5, 1), (3333, 3333, 3334), (1, 1, 99999), (7, 11, 13)):
            shares = tm.shares(dict(zip(tm.OUTCOMES, counts)))
            self.assertEqual(sum(D(share) for share in shares.values()), 100, counts)
            for name, count in zip(tm.OUTCOMES, counts):
                self.assertLess(abs(D(shares[name]) - D(count) * 100 / sum(counts)), D("0.01"))
        self.assertEqual(tm.shares({"take_profit": 1, "stop": 5, "open": 1}),
                         {"take_profit": "14.29", "stop": "71.43", "open": "14.28"})


class Made(Command):
    """Bars made up so that the answer is known: every day is flat at 1000 but for the slots a test names.
    Drawn from 25 days, 17 of them New York weekdays, to keep the tests quick.

    The plan buys at 1000.50 (trigger 1000) at 15:40, with the stop at 990 and the take-profit at 1020."""
    PLAN = dict(GOOD, setup="level", opening_range=None, trigger=dict(GOOD["trigger"], price="1000"), entry="1000.50",
                stop="990.00", take_profit="1020.00", stop_rule="pct:1", target_rule="price:1020")

    def setUp(self):
        super().setUp()
        self.write("plan.json", self.PLAN)

    def machine(self, rows, days=25, **run):
        return super().machine(rows, days=days, **run)

    def rows(self, slots=None, days=26, gaps=(), skip=()):
        """`slots` maps HH:MM to that bar's (o, h, l, c) on every day before the plan's. `gaps` are moments, and
        `skip` numbers of days back, with no bar."""
        slots = {tm.parse_hhmm(name) // 5: bar for name, bar in (slots or {}).items()}
        gaps, today, rows = {at(moment) for moment in gaps}, at("2026-12-22 00:00Z"), []
        for back in range(days, -1, -1):
            for slot in range(288 if back else 188):
                open_ms = today - back * DAY + slot * BAR
                if open_ms not in gaps and back not in skip:
                    rows.append(kline(open_ms, *(slots.get(slot, (1000,) * 4) if back else (1000,) * 4)))
        return rows

    def outcome(self, slots, **over):
        self.write("plan.json", dict(self.PLAN, **over))
        doc = self.machine(self.rows(slots))
        counts = doc["replays"]["counts"]
        self.assertIn(20, counts.values())          # every day is the same, so every replay is
        return next(name for name in counts if counts[name] == 20), doc

    def test_a_bar_is_drawn_from_its_own_utc_time_of_day(self):
        spike = (1000, 1021, 1000, 1000)
        self.assertEqual(self.outcome({"15:40": spike})[0], "take_profit")    # the first bar after the entry
        self.assertEqual(self.outcome({"23:35": spike})[0], "take_profit")    # the 96th, the last of Max Hold
        self.assertEqual(self.outcome({"15:35": spike})[0], "open")           # the entry's own bar
        self.assertEqual(self.outcome({"23:40": spike})[0], "open")

    def test_max_hold_crosses_midnight(self):
        dip = (1000, 1000, 989, 1000)
        self.assertEqual(self.outcome({"00:05": dip})[0], "open")
        self.assertEqual(self.outcome({"00:05": dip}, max_hold_minutes=505)[0], "open")      # its last bar is 00:00's
        self.assertEqual(self.outcome({"00:05": dip}, max_hold_minutes=510)[0], "stop")

    def test_the_outcomes_are_net_and_follow_the_fill_rules(self):
        outcome, doc = self.outcome({"16:00": (1000, 1021, 1000, 1000)})
        self.assertEqual((outcome, doc["replays"]["average_r"]), ("take_profit", doc["reward_risk"]))
        outcome, doc = self.outcome({"16:00": (1000, 1021, 990, 1000)})                 # both touched: the stop
        self.assertEqual((outcome, doc["replays"]["average_r"]), ("stop", "-1.0000"))
        outcome, doc = self.outcome({"16:00": (1000, 1020, 1000, 1000)})                # not strictly past
        self.assertEqual(outcome, "open")
        self.assertEqual(self.outcome({"16:00": (980, 980, 980, 980)})[0], "stop")      # opened under the stop
        self.assertLess(D(self.outcome({"16:00": (980, 980, 980, 980)})[1]["replays"]["average_r"]), D("-1.5"))

    def test_a_trade_still_open_is_sold_at_the_last_close(self):
        _, doc = self.outcome({"23:35": (1000, 1010, 1000, 1010)})
        filters = tm.fetch_pairs(Answers([]), ["BTCUSDT"])["BTCUSDT"]["filters"]
        costs = {name: tm.DEFAULTS[name] for name in tm.COSTS}
        trade = exitp.assess(D("1000.50"), D("990.00"), D("1020.00"), D(doc["qty"]), filters, costs)
        # sold at 1010, less 0.05% slippage, less the 0.1% taker fee
        pnl = trade["exit_qty"] * D(1010) * D("0.9995") * D("0.999") - trade["cost"]
        self.assertLess(abs(D(doc["replays"]["average_r"]) - pnl / trade["net_risk"]), D("0.0002"))
        self.assertEqual((doc["replays"]["net_winners"], doc["replays"]["share_pct"]["open"]), (20, "100.00"))
        self.assertIn("No replay reached", doc["verdict"])
        _, flat = self.outcome({})
        self.assertLess(D(flat["replays"]["average_r"]), 0)      # a flat price still pays the costs
        self.assertEqual(flat["replays"]["net_winners"], 0)

    def test_a_thin_pool_is_refused_in_one_plain_line(self):
        folder = "fixture"
        os.makedirs(folder)
        with open(os.path.join(folder, "exchangeInfo.json"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(INFO, default=str))
        rows = self.rows(days=61, skip=range(20, 61))            # 19 whole days, the first with no bar before it
        with open(os.path.join(folder, "klines-BTCUSDT-5m.json"), "w", encoding="utf-8") as fh:
            json.dump({"start_ms": rows[0][0], "end_ms": at(NOW), "klines": rows}, fh)
        said = self.refused(folder=folder)
        self.assertEqual(said, "only 18 usable days of BTCUSDT in the 60 before 2026-12-22 (a usable day has every "
                               "5-minute bar): the Time Machine needs at least 20")

    def test_twenty_usable_days_are_enough(self):
        self.assertEqual(self.machine(self.rows(skip=range(22, 27)))["pool"]["usable"], 20)
        with self.assertRaisesRegex(tm.TimeMachineError, "only 19 usable days"):
            self.machine(self.rows(skip=range(21, 27)))
        with self.assertRaisesRegex(tm.TimeMachineError, "only 19 usable days"):
            self.machine(self.rows(), days=19)

    def test_a_day_with_a_gap_is_left_out(self):
        pool = self.machine(self.rows(gaps=["2026-12-01 03:00Z", "2026-12-05 23:55Z"]))["pool"]
        # Dec 6 has all its bars, but its first one has no close before it
        self.assertEqual((pool["usable"], pool["left_out"]), (22, ["2026-12-01", "2026-12-05", "2026-12-06"]))

    def test_a_level_plan_is_checked_at_the_same_time_on_every_day(self):
        past = self.machine(self.rows({"16:00": (1000, 1021, 1000, 1000)}))["past"]
        self.assertEqual((past["days"], past["traded"], past["counts"]["take_profit"]), (25, 25, 25))
        self.assertEqual({key: past["trades"][0][key] for key in ("day", "entry", "stop", "take_profit")},
                         {"day": "2026-11-27", "entry": "1000.50", "stop": "990.00", "take_profit": "1020.00"})
        self.assertEqual(past["trades"][0]["entered_ms"], at("2026-11-27 15:40Z"))

    def test_past_days_with_missing_bars_or_an_unfinished_hold(self):
        spike = {"16:00": (1000, 1021, 1000, 1000)}
        # no trigger bar on Dec 1; on Dec 3 every bar after 15:45 is missing, so it is sold at the last one there is
        gaps = ["2026-12-01 15:35Z"] + [tm.iso(at("2026-12-03 15:45Z") + k * BAR) for k in range(96)]
        past = self.machine(self.rows(spike, gaps=gaps))["past"]
        self.assertEqual((past["no_data"], past["counts"]), (1, {"take_profit": 23, "stop": 0, "open": 1}))
        self.write("plan.json", dict(self.PLAN, max_hold_minutes=1445))   # yesterday's ends 5 minutes after today's entry
        past = self.machine(self.rows(spike))["past"]
        self.assertEqual((past["unfinished"], past["traded"]), (1, 24))

    def test_a_past_stop_the_exit_planner_would_refuse(self):
        self.write("plan.json", dict(self.PLAN, stop_rule="atr:1"))       # a flat price has no range: no room at all
        past = self.machine(self.rows())["past"]
        self.assertEqual((past["refused"], past["traded"], past["trades"]), (25, 0, []))

    def test_quiet_hours_end_and_start_the_past_triggers(self):
        self.write("plan.json", dict(self.PLAN, setup="orb", stop_rule="pct:1"))
        rows = self.rows({"16:00": (1000, 1001, 1000, 1001)})             # closes over the flat range at 16:05
        self.assertEqual(self.machine(rows)["past"]["traded"], 17)
        for hours, traded in (({"no_entries_after": "16:05"}, 0), ({"no_entries_after": "16:10"}, 17),
                              ({"no_entries_before": "16:05"}, 17), ({"no_entries_before": "16:10"}, 0)):
            past = self.machine(rows, config=hours)["past"]
            self.assertEqual((past["traded"], past["no_trigger"]), (traded, 17 - traded), hours)

    def test_an_opening_range_bar_missing(self):
        self.write("plan.json", dict(self.PLAN, setup="orb", stop_rule="pct:1"))
        self.assertEqual(self.machine(self.rows(gaps=["2026-12-01 14:35Z"]))["past"]["no_data"], 1)


class Verdict(unittest.TestCase):
    def say(self, take_profit, stop, still_open, reward_risk, average="-0.1000"):
        counts = {"take_profit": take_profit, "stop": stop, "open": still_open}
        return tm.verdict({"count": sum(counts.values()), "counts": counts, "share_pct": tm.shares(counts),
                           "average_r": average}, D(reward_risk), 480)

    def test_the_thresholds_count_the_reward(self):
        for counts, reward_risk, head in (
                ((54, 46, 0), "1", "Close to a coin flip"), ((55, 45, 0), "1", "Leans toward the take-profit"),
                ((45, 55, 0), "0.9999", "Leans toward the stop"), ((65, 35, 0), "1", "Strongly toward the take-profit"),
                ((35, 65, 0), "1", "Strongly toward the stop"), ((33, 67, 0), "2", "Close to break-even"),
                ((40, 60, 0), "2", "Leans toward the take-profit"), ((10, 90, 0), "2", "Strongly toward the stop")):
            self.assertTrue(self.say(*counts, reward_risk)[0].startswith(head), (counts, reward_risk))

    def test_the_notes(self):
        self.assertEqual(self.say(30, 30, 40, "1")[1], [])
        self.assertIn("41.00% of the replays were still open", self.say(30, 29, 41, "1")[1][0])
        self.assertIn("Average R is -0.100 all the same", self.say(65, 35, 0, "1")[1][0])
        self.assertEqual(self.say(65, 35, 0, "1", "0.1000")[1], [])

    def test_a_plan_that_cannot_win(self):
        self.assertIn("cannot win", self.say(90, 10, 0, "-0.17")[0])


class Refusals(Command):
    def test_the_plan(self):
        def said(**over):
            self.write("plan.json", dict(GOOD, **over))
            return self.refused()
        trigger = GOOD["trigger"]
        for over, says in (
                ({"symbol": "TSLA"}, "not a USDT Pair"), ({"symbol": None}, "not a USDT Pair"),
                ({"setup": "gap"}, "make a new plan"), ({"trigger": None}, "make a new plan"),
                ({"day": "2026-12-21"}, "2026-12-21, not today"), ({"max_hold_minutes": 481}, "multiple of 5"),
                ({"max_hold_minutes": "480"}, "multiple of 5"), ({"max_hold_minutes": 10085}, "7 days"),
                ({"stop": 45379.1}, "not a price in quotes"), ({"stop": "45379.101"}, "tick"),
                ({"stop": "45700.00"}, "a long trade needs"), ({"entry": "45617.64"}, "entry_buffer_pct"),
                ({"stop_rule": None}, "stop_rule"), ({"target_rule": "high"}, "target_rule"),
                ({"stop_rule": "pct:x"}, "stop_rule"), ({"trigger": dict(trigger, closed_ms=trigger["closed_ms"] + 1)}, "5-minute bar"),
                ({"trigger": dict(trigger, closed_ms=trigger["closed_ms"] + BAR)}, "before the entry triggered")):
            self.assertIn(says, said(**over), over)
        self.write("plan.json", {"symbol": "TSLA", "side": "buy", "entry": 364.18, "stop": 358.32, "flat_by": "15:55"})
        self.refused()
        os.remove(os.path.join("trader", "plan.json"))
        self.assertIn("run /trader-exit first", self.refused())

    def test_a_trigger_binance_does_not_have(self):
        self.write("plan.json", dict(GOOD, trigger=dict(GOOD["trigger"], price="45594.831")))   # the same limit
        self.assertIn("not the close of BTCUSDT's 2026-12-22T15:35:00Z bar", self.refused())

    def test_a_price_given_by_hand_starts_at_the_last_closed_bar(self):
        self.write("plan.json", dict(GOOD, trigger=dict(GOOD["trigger"], open_ms=None, closed_ms=None)))
        self.assertEqual(self.machine(now="2026-12-22 15:44Z")["entered_ms"], at("2026-12-22 15:40Z"))

    def test_the_command_line(self):
        for argv, says in ((["--replays", "0"], "--replays"), (["--replays", "many"], "--replays"),
                           (["--days", "0"], "--days"), (["--days", "366"], "--days"), (["--seed", "-1"], "--seed")):
            self.assertIn(says, self.refused(*argv))
        self.assertIn("no time zone", self.refused(now="2026-12-22 15:41"))
        code, _, err = self.run_script(tm, "run", "--offline", AUTUMN)
        self.assertEqual((code, err.strip()), (1, "--offline needs --now"))

    def test_the_config(self):
        for config, says in (({"taker_fee_pct": None}, "taker_fee_pct"), ({"slippage_pct": 100}, "below 100"),
                             ({"max_order_usdt": 0}, "max_order_usdt"), ({"max_order_usdt": 0.1}, "too small"),
                             ({"no_entries_after": "9:00"}, "no_entries_after"),
                             ({"no_entries_before": "10:00", "no_entries_after": "09:00"}, "earlier than")):
            self.write("config.json", config)
            self.assertIn(says, self.refused(), config)

    def test_a_write_that_fails(self):
        for path, says in (("folder", ".json"), (os.path.join("trader", "plan.json", "tm.json"), "can't write")):
            code, out, err = self.run_tm("run", "--replays", "1", "--days", "20", "--write", path)
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
            self.assertIn(says, err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-timemachine", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        with open(os.path.join(ROOT, "trader-risk", "SKILL.md"), encoding="utf-8") as fh:
            risk = fh.read()
        self.assertEqual(text[text.index("## Safety"):], risk[risk.index("## Safety"):])
        low = " ".join(text.lower().split())
        for must in ("not a prediction", "day trading loses most people money", "/trader-exit", "/trader-budget",
                     "max hold", "net of fees and slippage", "new york weekdays", "20 usable days", "seed", "binance",
                     "17.96%", "79.76%", "2.28%", "-0.430", "coin flip"):
            self.assertIn(must, low)
        for gone in ("yahoo", "nyse", "tsla", "the close,", "a share", "--until", "--window", "4:00 pm", "earnings"):
            self.assertNotIn(gone, low)


if __name__ == "__main__":
    unittest.main()
