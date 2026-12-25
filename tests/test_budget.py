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
size = load("trader-budget", "size")

WINTER = os.path.join(FIX, "binance", "2026-12")               # exchangeInfo for the core five
PLAN = os.path.join(FIX, "trader-budget", "plan-btcusdt.json")  # what the exit planner wrote at 15:41
NOW = "2026-12-22 15:42Z"


class Command(unittest.TestCase):
    """The budget's command line, in a temporary working folder that holds the recorded plan.

    The expected figures were computed apart from the script, in exact fractions."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        with open(PLAN, encoding="utf-8") as fh:
            self.good = json.load(fh)
        self.write("plan.json", self.good)
        self.config()

    def write(self, name, doc):
        os.makedirs("trader", exist_ok=True)
        with open(os.path.join("trader", name), "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def config(self, **over):
        self.write("config.json", dict({"budget": 5000}, **over))

    def run_size(self, *argv, now=NOW, folder=WINTER):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = size.main(["--offline", folder, "--now", now] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def sized(self, *argv, **where):
        """The one Proposal of a run that made one."""
        code, out, err = self.run_size("--json", *argv, **where)
        self.assertEqual((code, err), (0, ""))
        orders = json.loads(out)["orders"]
        self.assertEqual(len(orders), 1)
        return orders[0]

    def bound(self, *argv):
        order = self.sized(*argv)
        return order["order"]["workingQuantity"], order["plan"]["bound_by"]

    def refused(self, *argv, **where):
        """A run with no Order List: one plain line, a non-zero exit, nothing written."""
        code, out, err = self.run_size("--write", *argv, **where)
        self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
        self.assertFalse(os.path.exists(os.path.join("trader", "orders.json")))
        return err.strip()


class OneOrderList(Command):
    def test_a_plan_becomes_one_order_list(self):
        code, out, err = self.run_size("--write")
        self.assertEqual((code, err), (0, ""))
        with open(os.path.join("trader", "orders.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        order = doc["orders"][0]
        self.assertIn("breakout", order.pop("why"))
        self.assertEqual(doc, {
            "created_by": "trader-budget", "created_ms": size.parse_moment(NOW), "source": "binance",
            "offline": "2026-12", "status": "proposed", "paper": True, "orders": [{
                "kind": "entry",
                "order": {"symbol": "BTCUSDT", "workingType": "LIMIT", "workingSide": "BUY",
                          "workingTimeInForce": "FOK", "workingPrice": "45617.63", "workingQuantity": "0.08220",
                          "pendingSide": "SELL", "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "46417.81",
                          "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "45379.10"},
                "max_hold_minutes": 480,
                "plan": {"setup": "orb", "day": "2026-12-22", "bound_by": "max_position", "exit_qty": "0.08211",
                         "cost": "3749.76918600", "entry_fee": "4.10558670", "net_risk": "29.27853881",
                         "net_reward": "57.78582672", "reward_risk": "1.9736"}}]})
        self.assertIn("Wrote", out)

    def test_the_recorded_plan_is_what_the_exit_planner_writes(self):
        for script, argv in ((entry, ["check", "BTCUSDT", "--now", "2026-12-22 15:40Z", "--write"]),
                             (exitp, ["plan", "--now", "2026-12-22 15:41Z", "--write"])):
            with redirect_stdout(io.StringIO()):
                script.main(argv + ["--offline", WINTER])
        with open(os.path.join("trader", "plan.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), self.good)

    def test_in_words(self):
        code, out, err = self.run_size()
        self.assertEqual((code, err), (0, ""))
        for says in ("0.08220 BTC", "45617.63", "45379.10", "46417.81", "480 minutes", "29.28 USDT", "57.79 USDT",
                     "1.9736", "3749.77", "all or nothing", "Nothing was placed", "/trader-risk", "not a guarantee"):
            self.assertIn(says, out)
        bound = [line for line in out.splitlines() if "decides" in line]
        self.assertEqual(len(bound), 1)
        self.assertIn("Position", bound[0])
        self.assertFalse(os.path.exists(os.path.join("trader", "orders.json")))

    def test_the_same_trade_keeps_its_fingerprint(self):
        first, later = self.sized(), self.sized(now="2026-12-22 16:10Z")
        self.assertEqual(size.read_order(first)["fingerprint"], size.read_order(later)["fingerprint"])
        self.write("plan.json", dict(self.good, max_hold_minutes=240))
        self.assertNotEqual(size.read_order(first)["fingerprint"], size.read_order(self.sized())["fingerprint"])


class Limits(Command):
    def test_whichever_limit_comes_first_decides(self):
        for over, qty, bound_by in (({}, "0.08220", "max_position"),
                                    ({"max_loss_per_trade_usdt": 20}, "0.05636", "max_loss"),
                                    ({"max_order_usdt": 1000}, "0.02192", "max_order"),
                                    ({"cash_buffer_pct": 86}, "0.01534", "cash")):
            self.config(**over)
            self.assertEqual(self.bound(), (qty, bound_by))

    def test_binances_largest_market_sell_is_a_limit_too(self):
        self.config(budget=100000000, max_order_usdt=90000000, max_loss_per_trade_usdt=9000000)
        self.assertEqual(self.bound(), ("239.83159", "max_qty"))
        self.assertIn("sized by the Binance market-sell limit:", self.sized()["why"])
        self.assertIn("The Binance market-sell limit decides the size", self.run_size()[1])

    def test_the_budget_can_be_given_for_one_run(self):
        self.assertEqual(self.bound("--budget", "1333.34"), ("0.02192", "max_position"))   # 75% is 1000.005

    def test_cash_in_the_portfolio_counts_after_the_buffer(self):
        self.write("portfolio.json", {"cash": "1200.00000000", "positions": []})
        self.assertEqual(self.bound(), ("0.01534", "cash"))
        self.write("portfolio.json", {"cash": "9000", "positions": []})    # never more than the budget
        self.config(max_position_pct=100, max_order_usdt=9000)
        self.assertEqual(self.bound(), ("0.09864", "cash"))

    def test_what_is_already_held_of_the_pair_uses_up_the_position_limit(self):
        self.write("portfolio.json", {"cash": "4000", "positions": [
            {"symbol": "BTCUSDT", "cost": "600.00000000"}, {"symbol": "ETHUSDT", "cost": "100"},
            {"symbol": "BTCUSDT", "cost": "400"}]})
        self.assertEqual(self.bound(), ("0.06028", "max_position"))


    def test_what_is_held_of_any_pair_uses_up_the_budget(self):
        # 5000 less 3800 held less the 500 buffer is 700, however much cash there is
        self.write("portfolio.json", {"cash": "9000", "positions": [{"symbol": "ETHUSDT", "cost": "3800"}]})
        self.assertEqual(self.bound(), ("0.01534", "cash"))


class Blocks(Command):
    def test_a_trade_too_small_for_binance(self):
        self.config(max_loss_per_trade_usdt=0.01)              # not even one step fits
        self.assertIn("smallest quantity", self.refused())
        self.config(max_order_usdt=4)                          # 0.00008 BTC is 3.65 USDT
        self.assertIn("the buy is under the smallest order value", self.refused())
        # 0.00013 BTC is 5.93 USDT, but the stop would sell 0.00012 for 5.45: under 5 plus the 10% headroom
        self.config(max_order_usdt=6)
        said = self.refused()
        self.assertIn("the stop would sell too close to the smallest order value", said)
        self.assertNotIn("the buy", said)
        self.assertIn("max order", said)

    def test_a_trade_under_the_minimum_order(self):
        self.config(max_order_usdt=1000, min_order_usdt=1000)  # the step leaves 999.94
        self.assertIn("999.94 USDT, under your min_order_usdt 1000.00", self.refused())

    def test_a_thin_reward(self):
        self.config(min_reward_risk=1.9737)
        self.assertIn("reward-to-risk 1.9736", self.refused())
        self.config(min_reward_risk=1.9736)
        self.assertEqual(self.sized()["plan"]["reward_risk"], "1.9736")

    def test_nothing_left_to_spend(self):
        self.write("portfolio.json", {"cash": "500", "positions": []})
        self.assertIn("cash", self.refused())
        self.write("portfolio.json", {"cash": "5000", "positions": [{"symbol": "BTCUSDT", "cost": "3750"}]})
        self.assertIn("position", self.refused())

    def test_a_blocked_pair(self):
        self.config(blocked=["ETHUSDT", "btcusdt"])
        self.assertIn("blocked list", self.refused())

    def test_a_plan_from_another_trading_day(self):
        self.assertIn("2026-12-22, not today (2026-12-23)", self.refused(now="2026-12-23 00:05Z"))

    def test_a_plan_whose_entry_has_not_triggered_yet(self):
        self.assertIn("before the entry triggered", self.refused(now="2026-12-22 15:39Z"))
        self.write("plan.json", dict(self.good, trigger=dict(self.good["trigger"], open_ms=None, closed_ms=None)))
        self.sized(now="2026-12-22 15:39Z")                    # planned ahead, at a price given by hand

    def test_a_plan_priced_with_another_entry_buffer(self):
        self.config(entry_buffer_pct=0.1)
        self.assertIn("entry_buffer_pct", self.refused())


class Refusals(Command):
    def test_plans_it_cannot_size(self):
        trigger = self.good["trigger"]
        for doc, says in (("{nope", "not valid JSON"), ([], "not a JSON object"), (dict(self.good, symbol="TSLA"), "USDT Pair"),
                          (dict(self.good, entry=45617.63), "entry"), (dict(self.good, stop=None), "stop"),
                          (dict(self.good, stop="0"), "stop"), (dict(self.good, stop="45617.63"), "stop"),
                          (dict(self.good, stop="45379.105"), "tick"), (dict(self.good, take_profit="45000.00"), "take-profit"),
                          (dict(self.good, trigger=None), "/trader-exit"), (dict(self.good, setup=["orb"]), "/trader-exit"),
                          (dict(self.good, trigger=dict(trigger, price=45594.83)), "price"),
                          (dict(self.good, max_hold_minutes=482), "multiple of 5"),
                          (dict(self.good, max_hold_minutes=None), "max_hold_minutes"),
                          (dict(self.good, symbol="DOGEUSDT"), "DOGEUSDT"),
                          # the equities exit planner's file
                          ({"symbol": "TSLA", "entry": 364.18, "stop": 358.32, "target": 370.04}, "USDT Pair")):
            self.write("plan.json", doc)
            self.assertIn(says, self.refused(), doc)
        os.remove(os.path.join("trader", "plan.json"))
        self.assertIn("/trader-exit", self.refused())

    def test_config_values_that_are_not_sound(self):
        for key, bad in (("budget", 0), ("budget", None), ("budget", "lots"), ("cash_buffer_pct", 100),
                         ("cash_buffer_pct", -1), ("max_position_pct", 0), ("max_position_pct", 101),
                         ("max_order_usdt", None), ("min_order_usdt", 0), ("max_loss_per_trade_usdt", None),
                         ("max_loss_per_trade_usdt", -50), ("min_reward_risk", "x"), ("taker_fee_pct", -1),
                         ("slippage_pct", 100), ("blocked", "BTCUSDT"), ("blocked", [5]), ("paper", "no")):
            self.config(**{key: bad})
            self.assertIn(key, self.refused(), (key, bad))
        os.remove(os.path.join("trader", "config.json"))
        self.assertIn("no budget", self.refused())
        self.assertIn("--budget", self.refused("--budget", "0"))

    def test_portfolios_it_cannot_read(self):
        for doc, says in (({"cash": 1200.5, "positions": []}, "cash"), ({"positions": []}, "cash"),
                          ({"cash": "5000", "positions": {}}, "positions"),
                          ({"cash": "5000", "positions": [{"ticker": "TSLA", "shares": 8}]}, "symbol"),
                          ({"cash": "5000", "positions": [{"symbol": "BTCUSDT"}]}, "cost"),
                          ({"cash": "5000", "positions": [{"symbol": "btcusdt", "cost": "3750"}]}, "symbol")):
            self.write("portfolio.json", doc)
            self.assertIn(says, self.refused(), doc)

    def test_the_moment(self):
        for argv, says in ((["--offline", WINTER], "--offline needs --now"), (["--now", "2099-01-01 00:00Z"], "in the future"),
                           (["--now", "2026-12-22 15:42"], "time zone")):
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(size.main(argv), 1)
            self.assertIn(says, err.getvalue())

    def test_a_refused_run_leaves_the_last_order_list_alone(self):
        self.run_size("--write")
        path = os.path.join("trader", "orders.json")
        with open(path, encoding="utf-8") as fh:
            before = fh.read()
        self.config(max_order_usdt=6)
        self.assertEqual(self.run_size("--write")[0], 1)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(sorted(os.listdir("trader")), ["config.json", "orders.json", "plan.json"])

    def test_a_file_it_cannot_write_is_one_plain_line(self):
        os.mkdir("folder.json")
        for path in ("folder.json", os.path.join("trader", "plan.json", "orders.json")):
            code, out, err = self.run_size("--write", path)
            self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
            self.assertIn("can't write", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-budget", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        with open(os.path.join(ROOT, "trader-risk", "SKILL.md"), encoding="utf-8") as fh:
            risk = fh.read()
        self.assertEqual(text[text.index("## Safety"):], risk[risk.index("## Safety"):])
        low = " ".join(text.lower().split())
        for must in ("order list", "net risk", "all or nothing", "max hold", "binance", "usdt", "/trader-exit", "/trader-risk",
                     "day trading loses most people money", "0.08220", "29.28", "max_loss_per_trade_usdt", "never places"):
            self.assertIn(must, low)
        for gone in ("alpaca", "tsla", "bracket", "a share", "whole shares", "flat_by", "--weights", "yahoo", "--limit"):
            self.assertNotIn(gone, low)
        self.assertIsNone(re.search(r"\$\d", text))


if __name__ == "__main__":
    unittest.main()
