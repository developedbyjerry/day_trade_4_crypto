import copy
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import FIX, ROOT, load

check = load("trader-risk", "check")
size = load("trader-budget", "size")

EXCHANGE_INFO = os.path.join(FIX, "binance", "2026-12", "exchangeInfo.json")
NOW = "2026-12-22 15:42Z"
LAST = {"BTCUSDT": "45593.24000000", "ETHUSDT": "3000.00000000"}   # BTCUSDT: the close of the recorded 15:40 bar

# the Order List the budget writes from the recorded plan (test_budget.py). Its Net Risk is 29.278538812549 USDT,
# its cost 3749.769186 and its reward-to-risk 1.9736, worked out apart from the script in exact fractions
ENTRY = {"kind": "entry",
         "order": {"symbol": "BTCUSDT", "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
                   "workingPrice": "45617.63", "workingQuantity": "0.08220", "pendingSide": "SELL",
                   "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "46417.81",
                   "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "45379.10"},
         "max_hold_minutes": 480}
NET_RISK = "29.27853881"
# Net Risk 2.3456531 USDT, cost 300.10, reward-to-risk 1.4036
SMALL = {"kind": "entry",
         "order": dict(ENTRY["order"], symbol="ETHUSDT", workingPrice="3001.00", workingQuantity="0.1000",
                       pendingAbovePrice="3040.00", pendingBelowStopPrice="2985.00"),
         "max_hold_minutes": 480}


def entry(**order):
    """The Order List, with some of its order fields changed; None takes a field out."""
    proposal = copy.deepcopy(ENTRY)
    proposal["order"].update(order)
    proposal["order"] = {name: value for name, value in proposal["order"].items() if value is not None}
    return proposal


def ms(text):
    return check.parse_moment(text)


def flatten(qty="0.08211", cancel=1234):
    return {"kind": "flatten", "order": {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": qty},
            "cancel_order_list_id": cancel}


def position(cost="3749.76918600", qty="0.08211", list_id=1234, symbol="BTCUSDT"):
    return {"symbol": symbol, "qty": qty, "cost": cost, "order_list_id": list_id}


def placed(net_risk="10.00000000", at="2026-12-22 14:00Z", **over):
    return dict({"status": "placed", "kind": "entry", "symbol": "SOLUSDT", "at_ms": ms(at), "net_risk": net_risk}, **over)


class Command(unittest.TestCase):
    """The risk check's command line, in a temporary working folder with its own market answers."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.market()
        self.config()

    def write(self, path, doc):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def config(self, **over):
        self.write("trader/config.json", dict({"budget": 5000}, **over))

    def market(self, last=None, filters=None, **pair):
        """Binance's answers: the recorded exchangeInfo, with BTCUSDT's fields changed, and the last prices."""
        with open(EXCHANGE_INFO, encoding="utf-8") as fh:
            info = json.load(fh)
        info["symbols"][0].update(pair)
        for venue_filter in info["symbols"][0]["filters"]:
            venue_filter.update((filters or {}).get(venue_filter["filterType"], {}))
        self.write("market/exchangeInfo.json", info)
        prices = dict(LAST, BTCUSDT=last or LAST["BTCUSDT"])
        self.write("market/ticker-price.json", [{"symbol": s, "price": p} for s, p in prices.items()])

    def log(self, *records):
        self.write("trader/state/broker.json", {"orders": list(records)})

    def portfolio(self, *positions, cash="5000"):
        self.write("trader/portfolio.json", {"cash": cash, "positions": list(positions)})

    def run_check(self, *orders, now=NOW, argv=()):
        """(exit code, printed, error line) of one run."""
        self.write("trader/orders.json", {"orders": list(orders)})
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = check.main(["--offline", "market", "--now", now] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def recorded(self, *orders, **how):
        """What a run wrote to trader/state/risk.json."""
        code, _, err = self.run_check(*orders, **how)
        self.assertEqual(err, "")
        with open("trader/state/risk.json", encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(code, 1 if doc["block"] else 0)
        return doc

    def failed(self, *orders, **how):
        """The names of the rules the last Proposal of a run failed."""
        result = self.recorded(*orders, **how)["results"][-1]
        self.assertEqual(result["verdict"], "BLOCK" if result["reasons"] else "PASS")
        return [reason.split(":")[0] for reason in result["reasons"]]


class OneOrderList(Command):
    def test_a_pass_is_bound_to_the_fingerprint_and_carries_net_risk(self):
        doc = self.recorded(dict(ENTRY, plan={"net_risk": "1.00000000"}))     # the plan's figure is never read
        self.assertEqual((doc["date"], doc["checked_ms"], doc["paper"]), ("2026-12-22", ms(NOW), True))
        result = doc["results"][0]
        self.assertEqual((result["verdict"], result["kind"], result["symbol"], result["net_risk"], result["reasons"]),
                         ("PASS", "entry", "BTCUSDT", NET_RISK, []))
        self.assertEqual(result["fingerprint"], check.read_order(ENTRY)["fingerprint"])

    def test_a_refused_proposal_is_a_block_and_the_others_are_still_checked(self):
        doc = self.recorded(entry(pendingBelowStopPrice=None), ENTRY)
        first, second = doc["results"]
        self.assertEqual((first["verdict"], first["fingerprint"], first["net_risk"]), ("BLOCK", None, None))
        self.assertIn("no pendingBelowStopPrice", first["reasons"][0])
        self.assertEqual(second["verdict"], "PASS")

    def test_what_the_budget_writes_passes(self):
        with open(os.path.join(FIX, "trader-budget", "plan-btcusdt.json"), encoding="utf-8") as fh:
            self.write("trader/plan.json", fh.read())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(size.main(["--offline", "market", "--now", NOW, "--write"]), 0)
        with open("trader/orders.json", encoding="utf-8") as fh:
            order = json.load(fh)["orders"][0]
        result = self.recorded(order)["results"][0]
        self.assertEqual((result["verdict"], result["net_risk"]), ("PASS", order["plan"]["net_risk"]))

    def test_in_words(self):
        code, out, _ = self.run_check(ENTRY)
        self.assertEqual(code, 0)
        for says in ("PASS  #1 entry BTCUSDT", "0.08220 at 45617.63", "45379.10", "46417.81", "480 minutes",
                     "Net Risk 29.28 USDT, cost 3749.77 USDT, reward-to-risk 1.9736", "1 passed, 0 blocked",
                     "2026-12-22T15:42:00Z", "paper", "not a yes"):
            self.assertIn(says, out)
        self.config(max_loss_per_trade_usdt=20)
        code, out, _ = self.run_check(ENTRY)
        self.assertEqual(code, 1)
        self.assertIn("- net risk: 29.28 USDT if the stop is hit, over your max_loss_per_trade_usdt 20.00", out)

    def test_a_refusal_prints_on_any_terminal(self):
        out = self.run_check(entry(symbol="BTC\u2192USDT"))[1]
        self.assertTrue(out.isascii())
        self.assertIn("form: symbol must be a USDT Pair", out)

    def test_looking_without_recording(self):
        code, out, _ = self.run_check(ENTRY, argv=["--no-write", "--json"])
        self.assertEqual((code, json.loads(out)["results"][0]["verdict"]), (0, "PASS"))
        self.assertFalse(os.path.exists("trader/state/risk.json"))


class EveryRule(Command):
    """One rule at a time, on both sides of its limit where it has one."""
    def with_config(self, **over):
        self.config(**over)
        return self.failed(ENTRY)

    def test_net_risk(self):
        self.assertEqual(self.with_config(max_loss_per_trade_usdt=29.2785388125), ["net risk"])    # not the rounded figure
        self.assertEqual(self.with_config(max_loss_per_trade_usdt=29.2785388126), [])

    def test_committed_risk(self):
        self.log(placed("60.72146118"), placed("60.00000000"))
        self.assertEqual(self.failed(ENTRY), [])                                                  # 149.99999999
        self.log(placed("60.72146119"), placed("60.00000000"))
        self.assertEqual(self.failed(ENTRY), ["committed risk"])                                  # 150.000000002

    def test_trades_per_day(self):
        self.log(placed(), placed())
        self.assertEqual(self.failed(ENTRY), [])
        self.log(placed(), placed(), placed())
        self.assertEqual(self.failed(ENTRY), ["trades"])

    def test_orders_per_day_count_what_was_sent(self):
        self.log(placed(), placed(kind="flatten", net_risk=None))
        self.assertEqual(self.with_config(max_orders_per_day=3), [])
        self.assertEqual(self.with_config(max_orders_per_day=2), ["orders"])

    def test_reward_to_risk_is_net(self):
        self.assertEqual(self.with_config(min_reward_risk=1.9736), [])
        self.assertEqual(self.with_config(min_reward_risk=1.9737), ["reward-to-risk"])

    def test_quiet_hours(self):                                                                   # it is 15:42 UTC
        self.assertEqual(self.with_config(no_entries_before="15:42", no_entries_after="15:43"), [])
        self.assertEqual(self.with_config(no_entries_before="15:43"), ["quiet hours"])
        self.assertEqual(self.with_config(no_entries_after="15:42"), ["quiet hours"])

    def test_cash_and_buffer(self):                                                               # the buffer is 500
        self.portfolio(cash="4249.77")
        self.assertEqual(self.failed(ENTRY), [])
        self.portfolio(cash="4249.76")
        self.assertEqual(self.failed(ENTRY), ["buffer"])
        self.portfolio(cash="3749.76")
        self.assertEqual(self.failed(ENTRY), ["cash", "buffer"])

    def test_open_positions_use_up_the_budget_whatever_the_cash(self):
        self.portfolio(position("750.24", symbol="ETHUSDT"), cash="90000")
        self.assertEqual(self.failed(ENTRY), ["buffer"])
        self.portfolio(position("750.23", symbol="ETHUSDT"), cash="90000")
        self.assertEqual(self.failed(ENTRY), [])

    def test_position(self):                                                                      # 3750 at most
        self.portfolio(position("0.23"))
        self.assertEqual(self.failed(ENTRY), [])
        self.portfolio(position("0.24"))
        self.assertEqual(self.failed(ENTRY), ["position"])

    def test_order_size(self):
        self.assertEqual(self.with_config(max_order_usdt=3749.76), ["order size"])
        self.assertEqual(self.with_config(max_order_usdt=3749.77, min_order_usdt=3749.76), [])
        self.assertEqual(self.with_config(min_order_usdt=3749.77), ["order size"])

    def test_minimum_notional_and_quantity(self):
        self.config(min_order_usdt=1, min_reward_risk=-1)
        self.assertEqual(self.failed(entry(workingQuantity="0.00014")), [])
        # the buy is 5.93 USDT, but its stop would sell 0.00012 for 5.45: under 5 plus the headroom
        doc = self.recorded(entry(workingQuantity="0.00013"))
        self.assertEqual(doc["results"][0]["reasons"],
                         ["minimums: Binance would refuse it (the stop would sell too close to the smallest order value)"])
        self.assertEqual(doc["results"][0]["net_risk"], "0.49296542")                             # a BLOCK carries it too
        self.market(filters={"LOT_SIZE": {"minQty": "0.08221"}})
        self.assertIn("under the smallest quantity", self.recorded(ENTRY)["results"][0]["reasons"][0])

    def test_tick_and_step(self):
        for field, value in (("workingQuantity", "0.0822"), ("workingQuantity", "0.082205"),
                             ("workingPrice", "45617.630"), ("pendingBelowStopPrice", "45379.105")):
            result = self.recorded(entry(**{field: value}))["results"][0]
            self.assertEqual((len(result["reasons"]), result["net_risk"]), (1, None), value)
            self.assertRegex(result["reasons"][0], "^grid: .*" + field)
            self.assertEqual(len(result["fingerprint"]), 16)

    def test_opoco_allowed_and_trading(self):
        self.market(opoAllowed=False)
        self.assertEqual(self.failed(ENTRY), ["opoco"])
        self.market(status="HALT")
        self.assertEqual(self.failed(ENTRY), ["trading"])

    def test_a_stop_is_always_there_and_only_long(self):
        for changed in ({"pendingBelowStopPrice": None}, {"pendingBelowType": None}, {"pendingBelowType": "STOP_LOSS_LIMIT"},
                        {"workingSide": "SELL"}, {"pendingSide": "BUY"}, {"pendingBelowStopPrice": "45617.63"},
                        {"sideEffectType": "MARGIN_BUY"}):
            self.assertEqual(self.failed(entry(**changed)), ["form"], changed)

    def test_the_last_price_is_between_the_exits(self):
        for last, rules in (("45379.10", ["exits"]), ("45379.11", []), ("46417.80", []), ("46417.81", ["exits"])):
            self.market(last=last)
            self.assertEqual(self.failed(ENTRY), rules, last)
        self.assertIn("would not fill", self.recorded(ENTRY)["results"][0]["warnings"][0])

    def test_the_take_profit_is_inside_binances_price_band(self):
        self.market(filters={"PERCENT_PRICE_BY_SIDE": {"askMultiplierUp": "1.018"}})              # up to 46413.92
        self.assertEqual(self.failed(ENTRY), ["exits"])
        self.market(filters={"PERCENT_PRICE_BY_SIDE": {"askMultiplierUp": "1.019"}})
        self.assertEqual(self.failed(ENTRY), [])

    def test_price_freshness(self):
        # a live price is from the real clock's moment, so a check as of an earlier one may not lean on it
        for clock, rules in (("2026-12-22 15:57Z", []), ("2026-12-22 15:58Z", ["price"])):
            with mock.patch.object(check, "HttpSource", lambda: check.FixtureSource("market")), \
                    mock.patch.object(check, "now_ms", lambda: ms(clock)):
                self.write("trader/orders.json", {"orders": [ENTRY]})
                out = io.StringIO()
                with redirect_stdout(out):
                    check.main(["--now", NOW, "--json"])
                reasons = json.loads(out.getvalue())["results"][0]["reasons"]
                self.assertEqual([reason.split(":")[0] for reason in reasons], rules, clock)

    def test_a_live_check_of_an_earlier_moment_records_nothing(self):
        # or a PASS as of 15:39 would get an entry past quiet hours that began at 15:40
        self.config(no_entries_after="15:40")
        self.write("trader/orders.json", {"orders": [ENTRY]})
        for argv, code, written in ((["--now", "2026-12-22 15:39Z"], 0, False), ([], 1, True)):
            with mock.patch.object(check, "HttpSource", lambda: check.FixtureSource("market")), \
                    mock.patch.object(check, "now_ms", lambda: ms(NOW)):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(check.main(argv), code)
            self.assertEqual(os.path.exists("trader/state/risk.json"), written)
            self.assertEqual("Not recorded" in out.getvalue(), not written)

    def test_open_stops_on_one_pair(self):                                                        # Binance takes 5
        self.portfolio(*[position("0.01", list_id=n) for n in range(4)] + [position("0.01", list_id=None)])
        self.assertEqual(self.failed(ENTRY), [])
        self.portfolio(*[position("0.01", list_id=n) for n in range(5)])
        self.assertEqual(self.failed(ENTRY), ["open orders"])

    def test_a_blocked_pair(self):
        self.assertEqual(self.with_config(blocked=["ETHUSDT", "btcusdt"]), ["blocked"])

    def test_every_failed_rule_is_named(self):
        self.market(opoAllowed=False)
        self.log(placed("140"), placed(), placed())
        self.config(max_loss_per_trade_usdt=20, max_order_usdt=1000)
        self.assertEqual(self.failed(ENTRY), ["opoco", "trades", "net risk", "committed risk", "order size"])


class SeveralInOneRun(Command):
    def test_each_is_checked_as_if_the_ones_that_passed_were_placed(self):
        # together 31.6241919 USDT of Net Risk and 4049.87 of cost
        for over, rules in (({"max_daily_loss_usdt": 31.63}, []), ({"max_daily_loss_usdt": 31.62}, ["committed risk"]),
                            ({"max_trades_per_day": 1}, ["trades"]), ({"max_orders_per_day": 1}, ["orders"]),
                            ({"cash_buffer_pct": 20}, ["buffer"])):
            self.config(**over)
            self.assertEqual(self.failed(ENTRY, SMALL), rules, over)
        self.portfolio(cash="4549.86")
        self.config()
        self.assertEqual(self.failed(ENTRY, SMALL), ["buffer"])

    def test_the_ones_that_passed_count_as_open_stops(self):
        two = [entry(workingQuantity=qty) for qty in ("0.01000", "0.02000")]
        self.portfolio(*[position("0.01", list_id=n) for n in range(3)])
        self.assertEqual(self.failed(*two), [])
        self.portfolio(*[position("0.01", list_id=n) for n in range(4)])
        self.assertEqual(self.failed(*two), ["open orders"])

    def test_a_blocked_one_uses_up_nothing(self):
        self.config(max_loss_per_trade_usdt=20, max_trades_per_day=1)
        self.assertEqual(self.failed(ENTRY, SMALL), [])

    def test_the_same_proposal_twice(self):
        self.assertEqual(self.failed(SMALL, dict(SMALL, why="again")), ["duplicate"])
        self.assertEqual(self.recorded(ENTRY, ENTRY)["results"][1]["net_risk"], NET_RISK)


class TradingDays(Command):
    def test_a_trade_counts_only_on_the_day_it_was_entered(self):
        self.log(placed("130.00000000", at="2026-12-22 23:50Z"),
                 {"status": "closed", "symbol": "SOLUSDT", "at_ms": ms("2026-12-23 00:41Z"),
                  "exit_ms": ms("2026-12-23 00:40Z"), "pnl": "-131.50000000"})
        self.config(max_trades_per_day=1)
        self.assertEqual(self.failed(ENTRY, now="2026-12-22 23:59Z"), ["trades", "committed risk"])
        doc = self.recorded(ENTRY, now="2026-12-23 00:45Z")
        self.assertEqual(doc["results"][0]["verdict"], "PASS")
        self.assertEqual(doc["today"], {"trades": 0, "orders": 0, "committed_risk": "0.00000000",
                                        "closed": 1, "realized": "-131.50000000"})     # a loss past the limit: no block
        doc = self.recorded(ENTRY, now="2026-12-22 23:59Z")
        self.assertEqual((doc["today"]["closed"], doc["today"]["committed_risk"]), (0, "130.00000000"))

    def test_only_placed_entries_count(self):
        self.log(*[placed("100", status=status) for status in ("approved", "declined", "denied", "failed", "expired")])
        self.assertEqual(self.recorded(ENTRY)["today"]["trades"], 0)
        self.log(placed("7"), dict(placed("7"), status="expired"))                    # it never filled: still counted
        self.assertEqual(self.recorded(ENTRY)["today"]["committed_risk"], "7.00000000")

    def test_an_entry_with_no_net_risk_in_the_log_blocks_new_entries_that_day(self):
        old = {"status": "placed", "side": "buy", "symbol": "TSLA", "date": "2026-12-22", "max_loss": 46.88,
               "at": "2026-12-22T10:20:00-05:00"}                                     # as the equities version logs it
        for record in (old, placed(None), placed(29.27), placed("-1"), placed("lots"), placed("1e30"), placed(at_ms=None)):
            self.log(record)
            result = self.recorded(ENTRY)["results"][0]
            self.assertRegex(" ".join(result["reasons"]), "^committed risk: record 1 ", record)
            self.assertEqual(self.failed(SMALL, now="2026-12-23 09:00Z"),
                             ["committed risk"] if record.get("at_ms", 0) is None else [], record)
        self.log(dict(old, side="sell"))
        self.assertEqual(self.failed(ENTRY), [])

    def test_a_closing_it_cannot_read_is_said_and_does_not_block(self):
        for bad in ({}, {"pnl": -5.5}, {"pnl": "1e30"}, {"pnl": "1", "exit_ms": 10 ** 20}):
            self.log(dict({"status": "closed", "symbol": "SOLUSDT", "exit_ms": ms(NOW)}, **bad))
            doc = self.recorded(ENTRY)
            self.assertEqual((doc["results"][0]["verdict"], doc["today"]["closed"]), ("PASS", 0), bad)
            self.assertIn("record 1 (SOLUSDT)", doc["warnings"][0])

    def test_only_a_known_exit_is_left_out_of_the_entries(self):
        for kind, trades in (("flatten", 0), ("exit", 0), ("entry", 1), ("Entry", 1), (["entry"], 1), (None, 1)):
            self.log(placed(kind=kind))
            self.assertEqual(self.recorded(ENTRY)["today"]["trades"], trades, kind)

    def test_an_exit_with_no_moment_is_not_counted_every_day(self):
        self.log(*[placed(None, kind="flatten", at_ms=None) for _ in range(10)])
        self.assertEqual(self.failed(ENTRY), [])


class Flatten(Command):
    def setUp(self):
        super().setUp()
        self.portfolio(position())

    def test_it_passes_on_a_day_already_at_its_limits(self):
        self.log(*[placed("150") for _ in range(10)] + [placed(None)])
        self.config(no_entries_after="00:00", blocked=["BTCUSDT"], max_order_usdt=10, max_position_pct=1,
                    max_loss_per_trade_usdt=1, min_reward_risk=9)
        self.market(opoAllowed=False, status="HALT", last="1.00")
        result = self.recorded(flatten())["results"][0]
        self.assertEqual((result["verdict"], result["kind"], result["net_risk"], result["reasons"]),
                         ("PASS", "flatten", None, []))
        self.assertEqual(result["fingerprint"], check.read_order(flatten())["fingerprint"])
        self.assertGreater(len(self.failed(ENTRY)), 5)                                # the same day stops an entry

    def test_a_config_that_stops_entries_does_not_stop_it(self):
        self.write("trader/config.json", {"max_daily_loss_usdt": "lots"})
        self.assertEqual(self.failed(flatten()), [])
        self.assertIn("no budget", self.run_check(ENTRY)[2])

    def test_an_entry_that_cannot_be_checked_does_not_stop_it(self):
        nines = "9" * 40
        for bad, over in ((ENTRY, {"max_order_usdt": "abc"}), (ENTRY, {"taker_fee_pct": 100}),
                          (entry(symbol="DOGEUSDT"), {}), (entry(workingQuantity=nines), {}),
                          (entry(workingQuantity="1" + "0" * 21 + ".00000"), {})):
            self.config(**over)
            for orders in ([bad, flatten()], [flatten(), bad]):
                results = {r["kind"]: r for r in self.recorded(*orders)["results"]}
                self.assertEqual((results["flatten"]["verdict"], results["entry"]["verdict"]), ("PASS", "BLOCK"), over)
        self.config()
        self.market(filters={"MAX_NUM_ORDERS": {"maxNumOrders": None}})
        self.assertEqual(self.failed(ENTRY, flatten()), [])

    def test_it_sells_no_more_than_is_held(self):
        self.assertEqual(self.failed(flatten("0.08212")), ["holding"])
        self.assertEqual(self.failed(flatten("0.05000"), flatten("0.03211")), [])
        self.assertEqual(self.failed(flatten("0.05000"), flatten("0.03212")), ["holding"])
        self.portfolio()
        self.assertEqual(self.failed(flatten()), ["holding"])
        self.portfolio(position(qty="0.082119"))                                      # what is under one step stays
        self.assertEqual(self.failed(flatten()), [])

    def test_it_cancels_the_order_list_of_that_position(self):
        self.assertEqual(self.failed(flatten(cancel=1235)), ["order list"])
        self.assertEqual(self.failed(flatten(cancel=None)), ["order list"])
        self.portfolio(position(list_id=None))
        self.assertEqual(self.failed(flatten(cancel=None)), [])
        self.assertEqual(self.failed(flatten()), ["order list"])
        self.portfolio(position(qty="0.02000", list_id=0), position())                # two trades on one Pair
        self.assertEqual(self.failed(flatten("0.02001", cancel=0)), ["holding"])

    def test_form_grid_and_duplicate_still_apply(self):
        self.assertEqual(self.failed(flatten("0.0821")), ["grid"])
        self.assertEqual(self.failed(dict(flatten(), plan={})), ["form"])
        self.assertEqual(self.failed(flatten("0.01000"), flatten("0.01000")), ["duplicate"])


class Config(Command):
    def test_no_key_turns_on_shorting_margin_or_options_or_turns_off_the_stop(self):
        self.config(require_stop=False, allow_short=True, allow_margin=True, allow_options=True)
        for changed in ({"pendingBelowStopPrice": None, "pendingBelowType": None}, {"workingSide": "SELL"},
                        {"symbol": "BTC-261225-50000-C"}):
            self.assertEqual(self.failed(entry(**changed)), ["form"], changed)
        self.portfolio(cash="3000")
        self.assertEqual(self.failed(ENTRY), ["cash", "buffer"])
        said = " ".join(self.recorded(ENTRY)["warnings"])
        for key in ("require_stop", "allow_short", "allow_margin", "allow_options"):
            self.assertIn(key + " in trader/config.json is ignored", said)

    def test_the_example_config_is_read_without_a_warning(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json"), encoding="utf-8") as fh:
            self.write("trader/config.json", fh.read())
        doc = self.recorded(ENTRY)
        self.assertEqual((doc["pass"], doc["warnings"]), (1, []))

    def test_live_is_said(self):
        self.config(paper=False)
        self.assertIn("real money", self.recorded(ENTRY)["warnings"][0])

    def refused(self, *orders, **how):
        """A run that could not check: one plain line, a non-zero exit, no verdict written."""
        code, out, err = self.run_check(*orders, **how)
        self.assertEqual((code, out, len(err.splitlines())), (1, "", 1), err)
        self.assertFalse(os.path.exists("trader/state/risk.json"))
        return err

    def test_values_that_are_not_sound(self):
        for key, bad in (("budget", None), ("budget", 0), ("max_daily_loss_usdt", None), ("max_loss_per_trade_usdt", -1),
                         ("cash_buffer_pct", 100), ("max_position_pct", 101), ("max_trades_per_day", 2.5),
                         ("max_trades_per_day", None), ("max_orders_per_day", True), ("min_reward_risk", "x"),
                         ("no_entries_before", "9.45am"), ("blocked", "BTCUSDT"), ("taker_fee_pct", -1), ("paper", "no")):
            self.config(**{key: bad})
            self.assertIn(key, self.refused(ENTRY), (key, bad))
        self.config(no_entries_before="09:00", no_entries_after="09:00")
        self.assertIn("earlier than", self.refused(ENTRY))

    def test_files_it_cannot_read(self):
        for row in (position(qty=0.08211), position(cost=None), position(list_id="1234"), position(symbol="TSLA"),
                    {"symbol": "BTCUSDT", "cost": "5", "qty": "1"}, position(qty="0"), "BTCUSDT"):
            self.portfolio(row)
            self.assertIn("portfolio.json", self.refused(ENTRY), row)
        self.portfolio(cash=5000)
        self.assertIn("cash", self.refused(ENTRY))
        self.portfolio()
        self.write("trader/state/broker.json", "{nope")
        self.assertIn("broker.json", self.refused(ENTRY))
        os.remove("trader/state/broker.json")
        self.assertIn("no orders", self.refused())
        self.assertIn("DOGEUSDT", self.refused(entry(symbol="DOGEUSDT")))

    def test_the_moment(self):
        for argv, says in ((["--offline", "market"], "--offline needs --now"), (["--now", "2099-01-01 00:00Z"], "in the future"),
                           (["--now", "2026-12-22 15:42"], "time zone"), ([], "/trader-budget")):
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(check.main(argv), 1)
            self.assertIn(says, err.getvalue())


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-risk", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        low = " ".join(text.lower().split())
        for must in ("order list", "net risk", "committed risk", "fingerprint", "flatten", "trading day", "quiet hours", "usdt",
                     "a stop is always required", "never block", "most people who day trade lose money", "29.28", "1.9736"):
            self.assertIn(must, low)
        for name, _ in check.ORDER_RULES + check.FIGURE_RULES:
            self.assertIn("`%s`" % name, text)
        for gone in ("alpaca", "tsla", "bracket", "a share", "nyse", "pdt", "yahoo", "flat_by", "new york"):
            self.assertNotIn(gone, low)
        self.assertIsNone(re.search(r"\$\d", text))


if __name__ == "__main__":
    unittest.main()
