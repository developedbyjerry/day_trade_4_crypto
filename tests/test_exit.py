import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, ROOT, load

entry = load("trader-entry", "entry")
exitp = load("trader-exit", "exit")

WINTER = os.path.join(FIX, "binance", "2026-12")  # the core five: 5m bars Dec 20 to 22 2026, and exchangeInfo
NOW = "2026-12-22 15:41Z"                         # BTCUSDT triggered at 15:40 at 45594.83, range 45248.2 to 45510
at = exitp.parse_moment


class Command(unittest.TestCase):
    """The exit planner's command line, in a temporary working folder."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def run_script(self, script, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = script.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def run_plan(self, *argv, now=NOW, folder=WINTER):
        return self.run_script(exitp, "plan", "--offline", folder, "--now", now, *argv)

    def time_entry(self, pair="BTCUSDT", now="2026-12-22 15:40Z", *more):
        """trader/entry.json, as the entry timer writes it."""
        self.run_script(entry, "check", pair, "--offline", WINTER, "--now", now, "--write", *more)

    def plan(self, *argv, **where):
        code, out, err = self.run_plan("--json", *argv, **where)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def refused(self, *argv, **where):
        """A run with no plan: one plain line, a non-zero exit, nothing written."""
        code, out, err = self.run_plan(*argv, "--write", **where)
        self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
        self.assertFalse(os.path.exists(os.path.join("trader", "plan.json")))
        return err.strip()

    def write(self, name, doc):
        os.makedirs("trader", exist_ok=True)
        with open(os.path.join("trader", name), "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def read(self, name):
        with open(os.path.join("trader", name), encoding="utf-8") as fh:
            return json.load(fh)


class Plan(Command):
    """The expected figures were computed apart from the script, in exact fractions."""

    def test_an_entry_becomes_a_net_plan_on_the_tick(self):
        self.time_entry()
        code, out, err = self.run_plan("--write")
        self.assertEqual((code, err), (0, ""))
        plan = self.read("plan.json")
        self.assertEqual((plan["created_by"], plan["created_ms"], plan["source"], plan["offline"]),
                         ("trader-exit", at(NOW), "binance", "2026-12"))
        self.assertEqual((plan["symbol"], plan["setup"], plan["day"]), ("BTCUSDT", "orb", "2026-12-22"))
        self.assertEqual(plan["trigger"], {"price": "45594.83", "open_ms": at("2026-12-22 15:35Z"),
                                           "closed_ms": at("2026-12-22 15:40Z")})
        # the limit is 0.05% over the trigger, rounded up; the stop is the range midpoint
        self.assertEqual((plan["entry"], plan["stop"], plan["take_profit"], plan["max_hold_minutes"]),
                         ("45617.63", "45379.10", "46417.81", 480))
        self.assertEqual(plan["figures"], {
            "qty": "0.08768", "exit_qty": "0.08759", "cost": "3999.75379840", "entry_fee": "4.10558670",
            "stop_fee": "3.97276799", "stop_slippage": "1.98737768", "tp_fee": "4.06573598",
            "net_risk": "30.95857508", "net_reward": "61.91644352", "failures": []})
        self.assertEqual(plan["reward_risk"], "1.9999")        # rounding the take-profit down keeps it under 2
        self.assertNotIn("flat_by", plan)
        self.assertIn("Wrote", out)

    def test_the_plan_in_words(self):
        self.time_entry()
        _, out, _ = self.run_plan()
        for says in ("BTCUSDT", "45617.63", "45379.10", "46417.81", "30.96 USDT", "61.92 USDT", "1.9999", "0.08768 BTC)",
                     "480 minutes", "not a guarantee", "Nothing was placed", "/trader-timemachine"):
            self.assertIn(says, out)
        self.assertNotIn("flat", out.lower())
        self.assertFalse(os.path.exists(os.path.join("trader", "plan.json")))

    def test_reward_to_risk_falls_as_costs_rise(self):
        self.time_entry()
        asked = ["--target", "price:46000"]
        self.write("config.json", '{"taker_fee_pct": 0, "maker_fee_pct": 0, "slippage_pct": 0, "entry_buffer_pct": 0}')
        # 405.17 over a risk of 215.73 per Coin, with nothing taken off
        self.assertEqual(self.plan(*asked)["reward_risk"], "1.8781")
        self.write("config.json", {})
        self.assertEqual(self.plan(*asked)["reward_risk"], "0.8190")

    def test_other_stops(self):
        self.time_entry()
        for rule, stop, take_profit in (("or-low", "45248.20", "46679.48"), ("pct:1", "45138.88", "46898.01"),
                                        ("atr:1.5", "45351.89", "46472.21"), ("price:45379.109", "45379.10", "46417.81")):
            plan = self.plan("--stop", rule)
            self.assertEqual((plan["stop"], plan["take_profit"], plan["stop_rule"]), (stop, take_profit, rule))

    def test_the_tick_is_the_pairs_own(self):
        self.time_entry("XRPUSDT", "2026-12-22 15:45Z")
        plan = self.plan(now="2026-12-22 15:46Z")
        self.assertEqual((plan["trigger"]["price"], plan["entry"], plan["stop"]), ("0.7456", "0.7460", "0.7426"))
        self.assertRegex(plan["take_profit"], r"^0\.\d{4}$")

    def test_a_losing_ratio_rounds_down_too(self):
        self.time_entry()
        self.assertEqual(self.plan("--target", "price:45650")["reward_risk"], "-0.1702")  # -5.26878190 / 30.95857508

    def test_a_price_target_rounds_down(self):
        self.time_entry()
        plan = self.plan("--target", "price:46417.819")
        self.assertEqual((plan["take_profit"], plan["reward_risk"], plan["target_rule"]),
                         ("46417.81", "1.9999", "price:46417.819"))

    def test_a_thin_reward_is_a_note_not_a_refusal(self):
        self.time_entry()
        self.assertEqual(self.plan()["notes"], [])
        plan = self.plan("--target", "1R")
        self.assertEqual((plan["take_profit"], plan["reward_risk"]), ("46064.01", "0.9999"))
        self.assertIn("min_reward_risk", plan["notes"][0])

    def test_figures_are_for_the_config_order_size(self):
        self.time_entry()
        self.write("config.json", {"max_order_usdt": 5})
        plan = self.plan()
        self.assertEqual((plan["figures"]["qty"], plan["figures"]["failures"]),
                         ("0.00010", ["entry_min_notional", "exit_min_notional"]))
        self.assertIn("too small for Binance", " ".join(plan["notes"]))
        self.write("config.json", {"max_order_usdt": 0.1})
        self.assertIn("max_order_usdt", self.refused())

    def test_a_pair_and_a_price_without_an_entry_file(self):
        plan = self.plan("btcusdt", "--entry", "45594.83", "--or-high", "45510", "--or-low", "45248.2")
        self.assertEqual((plan["setup"], plan["entry"], plan["stop"], plan["take_profit"]),
                         ("orb", "45617.63", "45379.10", "46417.81"))
        self.assertEqual(plan["trigger"], {"price": "45594.83", "open_ms": None, "closed_ms": None})
        plan = self.plan("BTCUSDT", "--entry", "45594.83", "--stop", "pct:1")
        self.assertEqual((plan["setup"], plan["opening_range"], plan["stop"]), ("level", None, "45138.88"))

    def test_planning_ahead_of_a_waiting_entry(self):
        self.time_entry(now="2026-12-22 15:30Z")
        self.assertIn("BTCUSDT is waiting, not triggered", self.refused())
        plan = self.plan("--entry", "45520")
        self.assertEqual((plan["stop"], plan["trigger"]["price"], plan["trigger"]["closed_ms"]),
                         ("45379.10", "45520", None))

    def test_an_entry_from_another_trading_day_says_so(self):
        self.time_entry()
        self.assertIn("2026-12-22", self.plan(now="2026-12-23 00:05Z")["notes"][0])


class MaxHold(Command):
    def test_from_the_config_or_the_flag(self):
        self.time_entry()
        self.write("config.json", {"max_hold_minutes": 240})
        self.assertEqual(self.plan()["max_hold_minutes"], 240)
        self.assertEqual(self.plan("--max-hold", "1445")["max_hold_minutes"], 1445)  # it may cross midnight

    def test_anything_but_whole_bars_is_refused(self):
        self.time_entry()
        for bad in ("7", "482", "0", "-5", "4h", "5.0"):
            self.assertIn("multiple of 5", self.refused("--max-hold=" + bad), bad)
        for bad in (481, 0, "480", 480.5, True, None):
            self.write("config.json", {"max_hold_minutes": bad})
            self.assertIn("max_hold_minutes in ", self.refused(), bad)


class Refusals(Command):
    def test_stops_and_targets_that_cannot_work(self):
        self.time_entry()
        for argv, says in ((["--stop", "price:45594.83"], "under the entry"), (["--stop", "price:45700"], "under the entry"),
                           (["--stop", "price:45594"], "too tight"), (["--stop", "pct:0.04"], "too tight"),
                           (["--stop", "price:0.001"], "above 0"), (["--stop", "atr:9999"], "above 0"),
                           (["--target", "price:45600"], "above the entry limit"),
                           (["--stop", "mid"], "--stop"), (["--stop", "pct:100"], "--stop"), (["--stop", "atr:0"], "--stop"),
                           (["--target", "0R"], "--target"), (["--target", "lots"], "--target"),
                           (["--target", "price:x"], "--target")):
            self.assertIn(says, self.refused(*argv), argv)

    def test_a_level_needs_a_stop_you_name(self):
        self.time_entry("BTCUSDT", "2026-12-22 15:40Z", "--setup", "level", "--level", "45000")
        self.assertIn("give --stop", self.refused())
        self.assertIn("Opening Range", self.refused("--stop", "or-low"))

    def test_entry_files_it_cannot_plan_from(self):
        self.assertIn("/trader-entry", self.refused())
        self.time_entry()
        good = self.read("entry.json")
        for doc, says in (("{nope", "not valid JSON"), ([], "not a JSON object"), (dict(good, symbol="TSLA"), "USDT Pair"),
                          (dict(good, trigger=None), "trigger"), (dict(good, status="waiting"), "waiting"),
                          (dict(good, trigger=dict(good["trigger"], price=45594.83)), "price"),
                          (dict(good, trigger=dict(good["trigger"], closed_ms="x")), "closed_ms"),
                          (dict(good, opening_range={"high": 1, "low": 2}), "high"),
                          (dict(good, opening_range={"high": "1", "low": "2"}), "range high"),
                          # the equities entry timer's file
                          ({"symbol": "BTCUSDT", "setup": "orb", "status": "triggered", "price": 364.18}, "trigger")):
            self.write("entry.json", doc)
            self.assertIn(says, self.refused())

    def test_the_command_line(self):
        self.time_entry()
        for argv, says in ((["BTCUSDT"], "--entry"), (["TSLA", "--entry", "5"], "USDT Pair"),
                           (["BTCUSDT", "--entry", "x"], "--entry"), (["BTCUSDT", "--entry", "0"], "--entry"),
                           (["BTCUSDT", "--entry", "45594", "--from", "x.json"], "not both"),
                           (["BTCUSDT", "--entry", "45594", "--or-high", "45510"], "--or-low"),
                           (["DOGEUSDT", "--entry", "1", "--stop", "pct:1"], "DOGEUSDT")):
            self.assertIn(says, self.refused(*argv), argv)
        # argparse would take a Pair after --write as the file's name
        code, out, err = self.run_plan("--write", "BTCUSDT", "--entry", "45594.83")
        self.assertEqual((code, out, os.path.exists("BTCUSDT")), (1, "", False))
        self.assertIn(".json", err)
        self.assertIn("before the entry triggered", self.refused(now="2026-12-22 15:39Z"))
        code, _, err = self.run_script(exitp, "plan", "--offline", WINTER)
        self.assertEqual((code, err.strip()), (1, "--offline needs --now"))
        code, _, err = self.run_script(exitp, "plan", "--now", "2099-01-01 00:00Z")
        self.assertEqual(code, 1)
        self.assertIn("in the future", err)

    def test_config_values_that_are_not_sound(self):
        self.time_entry()
        for key, bad in (("taker_fee_pct", "abc"), ("slippage_pct", -1), ("entry_buffer_pct", 100), ("maker_fee_pct", None),
                         ("max_order_usdt", 0), ("min_reward_risk", "x")):
            self.write("config.json", {key: bad})
            self.assertIn(key, self.refused(), key)

    def test_an_atr_stop_never_fills_a_gap(self):
        self.time_entry()
        with open("exchangeInfo.json", "w") as out, open(os.path.join(WINTER, "exchangeInfo.json")) as fh:
            out.write(fh.read())
        end, rows = at("2026-12-22 15:40Z"), []
        for back in range(15, 0, -1):
            open_ms = end - back * 300000
            if back != 4:
                rows.append([open_ms, "45500", "45600", "45400", "45500", "1", open_ms + 299999, "1", 1, "1", "1", "0"])
        with open("klines-BTCUSDT-5m.json", "w") as fh:
            json.dump({"start_ms": end - 15 * 300000, "end_ms": end + 60000, "klines": rows}, fh)
        self.assertIn("14 of the 15", self.refused("--stop", "atr:1.5", folder="."))


    def test_numbers_too_large_or_small_to_mean_anything(self):
        self.time_entry()
        for argv in (["--target", "1e999999R"], ["--stop", "atr:1e999999"], ["--stop", "price:1e-999999"]):
            self.assertIn("out of range", self.refused(*argv), argv)

    def test_a_failed_run_leaves_the_last_plan_alone(self):
        self.time_entry()
        self.run_plan("--write")
        good = self.read("plan.json")
        self.write("entry.json", json.dumps(dict(self.read("entry.json"), setup=1.5)))
        code, out, err = self.run_plan("--write")
        self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
        self.assertIn("setup", err)
        self.assertEqual(self.read("plan.json"), good)

    def test_a_file_it_cannot_write_is_one_plain_line(self):
        self.time_entry()
        os.mkdir("folder.json")
        for path in ("folder.json", os.path.join("trader", "entry.json", "plan.json")):
            code, out, err = self.run_plan("--write", path)
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
            self.assertIn("can't write", err)


class Show(Command):
    def show(self, now=NOW):
        return self.run_script(exitp, "show", "--now", now)

    def test_shows_the_written_plan(self):
        self.time_entry()
        _, planned, _ = self.run_plan("--write")
        code, out, err = self.show()
        self.assertEqual((code, err), (0, ""))
        self.assertIn(out.strip(), planned)
        self.assertIn("46417.81", out)
        self.assertIn("2026-12-22", self.show("2026-12-23 00:05Z")[1].splitlines()[-1])

    def test_without_a_plan_it_can_read(self):
        code, _, err = self.show()
        self.assertEqual(code, 1)
        self.assertIn("No plan", err)
        self.time_entry()
        good = self.plan()
        for doc in ({"symbol": "TSLA", "stop": 358.32, "flat_by": "15:55"}, {"symbol": "BTCUSDT", "figures": 5},
                    dict(good, stop=45379.1), dict(good, entry=45617), dict(good, max_hold_minutes=480.5),
                    dict(good, figures=dict(good["figures"], net_risk=30.95857508)), dict(good, extra=1.5)):
            self.write("plan.json", doc)
            for form in ([], ["--json"]):
                code, out, err = self.run_script(exitp, "show", "--now", NOW, *form)
                self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
                self.assertIn("make a new plan", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-exit", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        with open(os.path.join(ROOT, "trader-risk", "SKILL.md"), encoding="utf-8") as fh:
            risk = fh.read()
        self.assertEqual(text[text.index("## Safety"):], risk[risk.index("## Safety"):])
        low = " ".join(text.lower().split())
        for must in ("before the entry", "a stop is a plan, not a guarantee", "day trading loses most people money",
                     "/trader-timemachine", "/trader-budget", "long only", "max hold", "net risk", "binance", "usdt",
                     "45379.10", "46417.81", "30.96", "multiple of 5"):
            self.assertIn(must, low)
        for gone in ("yahoo", "nyse", "tsla", "early close", "a share", "--flat-by", "15:55"):
            self.assertNotIn(gone, low)
        self.assertIsNone(re.search(r"\$\d", text))


if __name__ == "__main__":
    unittest.main()
