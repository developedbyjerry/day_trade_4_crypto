"""Every Shared Block, tested once through its own interface (ADR 0001).

The identity test in test_repo.py keeps every other copy equal to the ones loaded here."""

import email.message
import gzip
import io
import json
import os
import socket
import tempfile
import unittest
import urllib.error
import urllib.parse
from decimal import Decimal

from _load import load

scan = load("trader-scanner", "scan")
exitp = load("trader-exit", "exit")
budget = load("trader-budget", "size")
ticket = load("trader-broker", "ticket")
BlockError = scan.BlockError
D = Decimal


class Precision(unittest.TestCase):
    def test_parses_strings_integers_and_decimals_exactly(self):
        self.assertEqual(scan.parse_decimal("64250.01000000"), D("64250.01"))
        self.assertEqual(scan.parse_decimal(5), D(5))
        self.assertEqual(scan.parse_decimal(D("0.10")), D("0.10"))

    def test_refuses_anything_that_is_not_an_exact_number(self):
        for bad in (0.1, True, None, "", "abc", "NaN", "Infinity", D("NaN"), []):
            with self.assertRaises(BlockError, msg=repr(bad)):
                scan.parse_decimal(bad)

    def test_json_numbers_arrive_exact_and_nan_is_refused(self):
        doc = scan.load_json('{"taker_fee_pct": 0.10, "budget": 5000}')
        self.assertEqual((str(doc["taker_fee_pct"]), doc["budget"]), ("0.10", 5000))
        for bad in ('{"x": NaN}', '{"x": -Infinity}', "<html>", "", "[1e99999999999999999999]"):
            with self.assertRaises(BlockError, msg=bad):
                scan.load_json(bad)

    def test_a_decimal_string_never_has_an_exponent(self):
        self.assertEqual(scan.decimal_string(D("0.00000001")), "0.00000001")
        self.assertEqual(scan.decimal_string(D("1.23E+3")), "1230")

    def test_aligned_is_an_exact_multiple_of_the_unit(self):
        self.assertTrue(scan.is_aligned(D("64250.01"), D("0.01000000")))
        self.assertFalse(scan.is_aligned(D("64250.015"), D("0.01000000")))
        self.assertTrue(scan.is_aligned(D("7.5"), D("2.5")))  # a tick that is not a power of ten
        self.assertFalse(scan.is_aligned(D("7"), D("2.5")))

    def test_a_price_rounds_to_the_tick_the_way_the_caller_names(self):
        tick = D("0.01000000")
        self.assertEqual(scan.round_price(D("64250.011"), tick, "up"), D("64250.02"))
        self.assertEqual(scan.round_price(D("64250.019"), tick, "down"), D("64250.01"))
        self.assertEqual(scan.round_price(D("64250.01"), tick, "up"), D("64250.01"))
        with self.assertRaises(BlockError):
            scan.round_price(D("1"), tick, "nearest")
        with self.assertRaises(BlockError):
            scan.round_price(D("1"), D("0"), "up")

    def test_a_quantity_always_rounds_down_to_the_step(self):
        self.assertEqual(scan.floor_qty(D("0.0014999"), D("0.00001000")), D("0.00149"))

    def test_canonical_form_has_exactly_the_places_of_its_tick_or_step(self):
        self.assertEqual(scan.canonical(D("64250.01"), D("0.01000000")), "64250.01")
        self.assertEqual(scan.canonical(D("0.0015"), D("0.00001000")), "0.00150")
        self.assertEqual(scan.canonical(D("1230"), D("10.00000000")), "1230")
        with self.assertRaises(BlockError):
            scan.canonical(D("64250.015"), D("0.01"))

    def test_usdt_is_written_at_eight_places_and_shown_at_two(self):
        self.assertEqual(scan.usdt_string(D("1.000000005")), "1.00000000")  # half even
        self.assertEqual(scan.usdt_string(D("50")), "50.00000000")
        self.assertEqual(scan.usdt_shown(D("49.995")), "50.00")             # half up

    def test_a_number_too_large_to_be_exact_is_a_block_error(self):
        huge = D("1e30")
        for call in (lambda: scan.is_aligned(huge, D("0.00001")), lambda: scan.floor_qty(huge, D("0.00001")),
                     lambda: scan.usdt_string(huge), lambda: scan.usdt_shown(huge)):
            with self.assertRaises(BlockError):
                call()


class NetRisk(unittest.TestCase):
    """Every figure is worked by hand. The entry is 100, and a Coin sold at the stop 98 brings in
    98 x 0.998 (slippage) x 0.999 (taker fee) = 97.706196 USDT."""
    FILTERS = {"tick": D("0.01"), "step": D("0.001"), "min_qty": D("0.001"), "max_qty": D(100), "min_notional": D(5)}
    COSTS = {"taker_fee_pct": D("0.10"), "maker_fee_pct": D("0.05"), "slippage_pct": D("0.20"),
             "entry_buffer_pct": D("0.05")}

    def assess(self, qty="1", entry="100", stop="98", take_profit="105", filters=None, costs=None):
        return exitp.assess(D(entry), D(stop), D(take_profit), D(qty), dict(self.FILTERS, **filters or {}),
                            dict(self.COSTS, **costs or {}))

    def size(self, max_loss, max_spend, **filters):
        return exitp.size(D(100), D(98), D(105), dict(self.FILTERS, **filters), self.COSTS, D(max_loss), D(max_spend))

    def test_a_trade_is_net_of_both_fees_and_slippage(self):
        trade = self.assess()
        self.assertEqual({k: trade[k] for k in trade if k != "reward_risk"}, {
            "qty": D(1), "exit_qty": D("0.999"), "cost": D(100), "entry_fee": D("0.1"),
            "stop_proceeds": D("97.608489804"), "stop_fee": D("0.097706196"), "stop_slippage": D("0.195804"),
            "tp_proceeds": D("104.8425525"), "tp_fee": D("0.0524475"),
            "net_risk": D("2.391510196"), "net_reward": D("4.8425525"), "failures": []})
        self.assertEqual(round(trade["reward_risk"], 4), D("2.0249"))

    def test_the_fee_is_taken_from_the_coin_and_the_rest_rounds_down_to_the_step(self):
        trade = self.assess("1.234")                          # 1.234 x 0.999 = 1.232766
        self.assertEqual((trade["exit_qty"], trade["entry_fee"], trade["cost"]), (D("1.232"), D("0.2"), D("123.4")))

    def test_slippage_only_costs_the_stop(self):
        none, some = self.assess(costs={"slippage_pct": D(0)}), self.assess()
        self.assertEqual(none["net_risk"], D("2.195902"))      # 100 - 0.999 x 98 x 0.999
        self.assertEqual(none["net_reward"], some["net_reward"])

    def test_the_entry_limit_is_the_trigger_plus_the_buffer_rounded_up(self):
        self.assertEqual(exitp.entry_limit(D("45594.83"), self.FILTERS, self.COSTS), D("45617.63"))  # 45617.627415
        self.assertEqual(exitp.entry_limit(D(100), self.FILTERS, self.COSTS), D("100.05"))

    def test_exit_legs_need_headroom_over_the_venue_minimums(self):
        # 0.09 leaves 0.089 to sell: 5.34 USDT at the stop, over the minimum of 5 but under 5.50
        self.assertEqual(self.assess("0.09", stop="60")["failures"], ["exit_min_notional"])
        self.assertEqual(self.assess("0.093", stop="60")["failures"], [])                      # 0.092 x 60 = 5.52
        self.assertEqual(self.assess("0.010", "1000", "900", "1100", {"min_qty": D("0.01")})["failures"],
                         ["exit_min_qty"])                                                     # sells 0.009
        self.assertEqual(self.assess("0.04", stop="99")["failures"], ["entry_min_notional", "exit_min_notional"])
        self.assertEqual(self.assess("100.001")["failures"], ["entry_max_qty"])

    def test_size_steps_down_to_the_loss_cap(self):
        trade = self.size("50", "100000")     # 50 / 2.391510196 is 20.907, but that quantity loses 50.008
        self.assertEqual((trade["qty"], trade["bound_by"]), (D("20.903"), "max_loss"))
        self.assertLessEqual(trade["net_risk"], 50)
        self.assertGreater(self.assess("20.904")["net_risk"], 50)

    def test_size_stops_at_whichever_cap_comes_first(self):
        trade = self.size("50", "1000")
        self.assertEqual((trade["qty"], trade["cost"], trade["bound_by"]), (D(10), D(1000), "max_spend"))
        trade = self.size("1000000", "1000000000", max_qty=D("50.0005"))
        self.assertEqual((trade["qty"], trade["bound_by"], trade["failures"]), (D(50), "max_qty", []))

    def test_too_small_a_trade_comes_back_with_its_failures(self):
        trade = self.size("0.01", "1000")
        self.assertEqual((trade["qty"], trade["net_risk"], trade["reward_risk"], trade["bound_by"]),
                         (0, 0, None, "max_loss"))
        self.assertEqual(trade["failures"], ["entry_min_qty", "entry_min_notional", "exit_min_qty", "exit_min_notional"])

    def test_malformed_input_is_refused(self):
        for bad in ({"stop": "100"}, {"stop": "0"}, {"stop": "-1"}, {"take_profit": "100"}, {"stop": "98.001"},
                    {"entry": "100.005"}, {"take_profit": "105.001"}, {"qty": "1.0001"}, {"qty": "-1"},
                    {"costs": {"taker_fee_pct": D(100)}}, {"costs": {"slippage_pct": D(-1)}},
                    {"costs": {"maker_fee_pct": 0.1}}, {"costs": {"entry_buffer_pct": None}}):
            with self.assertRaises(exitp.BlockError, msg=bad):
                self.assess(**bad)
        for caps in (("0", "10"), ("10", "0")):
            with self.assertRaises(exitp.BlockError):
                self.size(*caps)
        with self.assertRaises(exitp.BlockError):
            exitp.entry_limit(D(0), self.FILTERS, self.COSTS)


class FillRules(unittest.TestCase):
    """Worked by hand on NetRisk's trade: 1 Coin at 100, stop 98, take-profit 105. The taker fee leaves 0.999 to sell,
    which brings in 0.999 x 98 x 0.998 x 0.999 = 97.608489804 USDT at the stop."""
    FILTERS, COSTS = NetRisk.FILTERS, NetRisk.COSTS
    T = 1766410800000                                    # 2025-12-22 13:40Z, on the 5-minute grid

    def enter(self, fill_ms=T, qty="1", limit="100", stop="98", take_profit="105", **book):
        book = {name: D(value) for name, value in book.items()} or None
        return ticket.enter(D(limit), D(qty), D(stop), D(take_profit), fill_ms, self.FILTERS, self.COSTS, book)

    def bar(self, slot, o="100", h="101", l="99", c="100"):
        return {"open_ms": self.T + slot * 300000, "o": D(o), "h": D(h), "l": D(l), "c": D(c)}

    def walk(self, *bars, fill_ms=T):
        return ticket.walk(self.enter(fill_ms), bars)

    def test_the_entry_fills_at_the_ask(self):
        position = self.enter(bid="99", bid_qty="1", ask="99.5", ask_qty="1")
        self.assertEqual({name: position[name] for name in ("fill_ms", "entry_price", "qty", "exit_qty", "cost",
                                                            "entry_fee", "stop", "take_profit", "costs")},
                         {"fill_ms": self.T, "entry_price": D("99.5"), "qty": D(1), "exit_qty": D("0.999"),
                          "cost": D("99.5"), "entry_fee": D("0.0995"), "stop": D(98), "take_profit": D(105),
                          "costs": self.COSTS})

    def test_a_best_ask_too_thin_for_the_order_fills_at_the_limit(self):
        self.assertEqual(self.enter(bid="99", bid_qty="1", ask="99.5", ask_qty="0.999")["entry_price"], D(100))
        self.assertEqual(self.enter()["entry_price"], D(100))                                # and so does no book

    def test_all_or_nothing_does_not_fill_above_the_limit_or_with_nobody_selling(self):
        self.assertIsNotNone(self.enter(bid="99", bid_qty="1", ask="100", ask_qty="5"))
        self.assertIsNone(self.enter(bid="99", bid_qty="1", ask="100.01", ask_qty="5"))
        self.assertIsNone(self.enter(bid="0", bid_qty="0", ask="0", ask_qty="0"))

    def test_the_stop_fills_when_the_low_reaches_it(self):
        result = self.walk(self.bar(0, l="98.01"), self.bar(1, l="98"), self.bar(2))
        self.assertEqual((result["outcome"], result["exit_ms"], result["bars_read"]), ("stop", self.T + 300000, 2))
        self.assertEqual((result["exit_price"], result["proceeds"], result["exit_slippage"], result["pnl"]),
                         (D("97.804"), D("97.608489804"), D("0.195804"), D("-2.391510196")))

    def test_the_take_profit_fills_only_past_its_price(self):
        self.assertEqual(self.walk(self.bar(0, h="105"))["outcome"], "open")
        result = self.walk(self.bar(0, h="105"), self.bar(1, o="107", h="108", l="106", c="107"))
        self.assertEqual((result["outcome"], result["exit_ms"], result["exit_price"], result["exit_slippage"]),
                         ("take_profit", self.T + 300000, D(105), D(0)))
        self.assertEqual((result["exit_fee"], result["pnl"]), (D("0.0524475"), D("4.8425525")))   # maker 0.05%

    def test_a_bar_that_touches_both_fills_the_stop(self):
        self.assertEqual(self.walk(self.bar(0, h="106", l="98"))["outcome"], "stop")

    def test_a_stop_gapped_through_fills_at_the_open(self):
        result = self.walk(self.bar(0), self.bar(4, o="95", h="106", l="94", c="96"))          # three bars missing
        self.assertEqual((result["outcome"], result["exit_price"]), ("stop", D("94.81")))      # 95 x 0.998

    def test_only_the_stop_can_fill_in_the_entrys_own_bar(self):
        middle = self.T + 120000
        self.assertEqual(self.walk(self.bar(0, h="106"), fill_ms=middle)["outcome"], "open")
        self.assertEqual(self.walk(self.bar(0, h="106"), self.bar(1, h="106"), fill_ms=middle)["exit_ms"], self.T + 300000)
        result = self.walk(self.bar(0, o="97", l="96"), fill_ms=middle)                        # its open came before the fill
        self.assertEqual((result["outcome"], result["exit_price"]), ("stop", D("97.804")))

    def test_bars_closed_by_the_fill_are_not_read(self):
        result = self.walk(self.bar(-1, l="90"), self.bar(0, c="100.5"))
        self.assertEqual((result["outcome"], result["bars_read"], result["last_ms"], result["last_close"]),
                         ("open", 1, self.T, D("100.5")))
        for name in ("exit_ms", "exit_price", "proceeds", "exit_fee", "exit_slippage", "pnl"):
            self.assertIsNone(result[name], name)
        self.assertEqual((self.walk()["bars_read"], self.walk()["last_ms"]), (0, None))

    def test_no_bar_is_drawn_after_the_exit(self):
        bars = iter([self.bar(0, l="98"), self.bar(1), self.bar(2)])
        ticket.walk(self.enter(), bars)
        self.assertEqual(next(bars)["open_ms"], self.T + 300000)

    def test_bars_out_of_order_or_off_the_grid_are_refused(self):
        off = dict(self.bar(0), open_ms=self.T + 1)
        for bars in ((self.bar(1), self.bar(0)), (self.bar(0), self.bar(0)), (off,)):
            with self.assertRaises(ticket.BlockError):
                self.walk(*bars)

    def test_a_market_exit_pays_slippage_and_the_taker_fee(self):
        result = ticket.market_exit(self.enter(), D(101), self.T + 7)
        # 0.999 x 101 = 100.899, less 0.2% = 100.697202, less 0.1% = 100.596504798
        self.assertEqual((result["outcome"], result["exit_ms"], result["exit_price"], result["proceeds"], result["pnl"]),
                         ("market", self.T + 7, D("100.798"), D("100.596504798"), D("0.596504798")))
        with self.assertRaises(ticket.BlockError):
            ticket.market_exit(self.enter(), D(0), self.T)

    def test_an_entry_out_of_shape_is_refused(self):
        for bad in ({"limit": "100.001"}, {"stop": "100"}, {"take_profit": "100"}, {"stop": "0"}, {"qty": "0"},
                    {"qty": "1.0001"}):
            with self.assertRaises(ticket.BlockError, msg=bad):
                self.enter(**bad)
        with self.assertRaisesRegex(ticket.BlockError, "taker_fee_pct"):
            ticket.enter(D(100), D(1), D(98), D(105), self.T, self.FILTERS, dict(self.COSTS, taker_fee_pct=D(100)))

    def test_it_realizes_exactly_net_risk_and_net_reward(self):
        filters = dict(self.FILTERS, step=D("0.00001"))
        costs = {"taker_fee_pct": D("0.10"), "maker_fee_pct": D("0.10"), "slippage_pct": D("0.05"),
                 "entry_buffer_pct": D("0.05")}
        for entry, stop, take_profit, qty in (("45617.63", "45379.10", "46417.81", "0.08220"),
                                              ("3001.00", "2985.00", "3040.00", "0.10007")):
            prices = [D(entry), D(stop), D(take_profit)]
            trade = exitp.assess(*prices, D(qty), filters, costs)
            position = ticket.enter(prices[0], D(qty), prices[1], prices[2], self.T, filters, costs)
            stopped = ticket.walk(position, [self.bar(0, entry, entry, stop, entry)])
            taken = ticket.walk(position, [self.bar(0, entry, "99999", entry, entry)])
            self.assertEqual((stopped["pnl"], taken["pnl"]), (-trade["net_risk"], trade["net_reward"]))


class OrderList(unittest.TestCase):
    FILTERS = {"tick": D("0.01000000"), "step": D("0.00001000"), "min_qty": D("0.00001"), "max_qty": D(100),
               "min_notional": D(5)}
    # both Fingerprints were taken apart from the script, with sha256sum over the JSON typed out by hand
    ENTRY_PRINT = "83d59b5cb945f2e0"
    FLATTEN_PRINT = "19e54b86e26026ef"

    def entry(self, **over):
        asked = dict({"pair": "BTCUSDT", "entry": D("64250.01"), "stop": D(63600), "take_profit": D(65500),
                      "qty": D("0.0015"), "max_hold_minutes": 480, "filters": self.FILTERS}, **over)
        return budget.entry_order(**asked)

    def flatten(self, **over):
        asked = dict({"pair": "BTCUSDT", "qty": D("0.00149"), "cancel_order_list_id": 1234,
                      "filters": self.FILTERS}, **over)
        return budget.flatten_order(**asked)

    def refused(self, proposal, says):
        for read in (budget.read_order, lambda p: budget.off_grid(p, self.FILTERS)):
            with self.assertRaises(budget.BlockError, msg=repr(proposal)) as caught:
                read(proposal)
            self.assertIn(says, str(caught.exception))
            self.assertNotIn("\n", str(caught.exception))

    def test_an_entry_is_one_opoco_order_list_in_binances_own_fields(self):
        self.assertEqual(self.entry(why="a breakout", plan={"net_risk": "1.00000000"}), {
            "kind": "entry",
            "order": {"symbol": "BTCUSDT", "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
                      "workingPrice": "64250.01", "workingQuantity": "0.00150", "pendingSide": "SELL",
                      "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "65500.00",
                      "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "63600.00"},
            "max_hold_minutes": 480, "why": "a breakout", "plan": {"net_risk": "1.00000000"}})

    def test_a_flatten_is_a_market_sell_and_the_list_it_cancels(self):
        self.assertEqual(self.flatten(why="Max Hold ran out"), {
            "kind": "flatten", "order": {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.00149"},
            "cancel_order_list_id": 1234, "why": "Max Hold ran out"})

    def test_reading_gives_the_values_back_with_the_fingerprint(self):
        self.assertEqual(budget.read_order(self.entry()), {
            "kind": "entry", "pair": "BTCUSDT", "qty": D("0.0015"), "entry": D("64250.01"), "stop": D(63600),
            "take_profit": D(65500), "max_hold_minutes": 480, "fingerprint": self.ENTRY_PRINT})
        self.assertEqual(budget.read_order(self.flatten()), {
            "kind": "flatten", "pair": "BTCUSDT", "qty": D("0.00149"), "cancel_order_list_id": 1234,
            "fingerprint": self.FLATTEN_PRINT})

    def test_a_change_to_any_leg_or_max_hold_changes_the_fingerprint(self):
        changed = [self.entry(**{name: value}) for name, value in (
            ("pair", "ETHUSDT"), ("entry", D("64250.02")), ("stop", D("63600.01")), ("take_profit", D("65500.01")),
            ("qty", D("0.00151")), ("max_hold_minutes", 485))]
        changed += [self.flatten(), self.flatten(pair="ETHUSDT"), self.flatten(qty=D("0.00148")),
                    self.flatten(cancel_order_list_id=1235), self.flatten(cancel_order_list_id=None)]
        prints = {budget.read_order(p)["fingerprint"] for p in [self.entry()] + changed}
        self.assertEqual(len(prints), 12)

    def test_the_fingerprint_ignores_the_notes_and_the_order_of_the_keys(self):
        noted = self.entry(why="other words", plan={"net_risk": "9"})
        turned = dict(reversed(list(noted.items())), order=dict(reversed(list(noted["order"].items()))))
        for proposal in (noted, turned, json.loads(json.dumps(noted))):
            self.assertEqual(budget.read_order(proposal)["fingerprint"], self.ENTRY_PRINT)

    def test_every_field_is_required_and_no_other_is_accepted(self):
        for good, notes in ((self.entry(why="x", plan={}), ("why", "plan")), (self.flatten(why="x"), ("why",))):
            for name in good:
                if name not in notes:
                    self.refused({k: v for k, v in good.items() if k != name}, name)
            for name in good["order"]:
                self.refused(dict(good, order={k: v for k, v in good["order"].items() if k != name}), name)
            self.refused(dict(good, order=dict(good["order"], workingIcebergQty="0.00010")), "workingIcebergQty")
            self.refused(dict(good, listClientOrderId="mine"), "listClientOrderId")
        self.refused(dict(self.flatten(), plan={}), "plan")

    def test_a_fixed_field_cannot_be_altered(self):
        entry, flatten = self.entry(), self.flatten()
        for good, name, bad in ((entry, "workingSide", "SELL"), (entry, "workingType", "MARKET"),
                                (entry, "workingTimeInForce", "GTC"), (entry, "pendingSide", "BUY"),
                                (entry, "pendingAboveType", "LIMIT"), (entry, "pendingBelowType", "STOP_LOSS_LIMIT"),
                                (entry, "pendingBelowType", None), (flatten, "side", "BUY"), (flatten, "type", "LIMIT")):
            self.refused(dict(good, order=dict(good["order"], **{name: bad})), name)

    def test_values_that_are_not_sound_are_refused(self):
        entry, flatten = self.entry(), self.flatten()
        for name in ("workingPrice", "workingQuantity", "pendingAbovePrice", "pendingBelowStopPrice"):
            for bad in (D("64250.01"), 64250, 64250.01, None, "", "0", "0.00", "-1", "+1", " 1", "1_0", "1E+4", "NaN",
                        "abc", "1\n"):
                self.refused(dict(entry, order=dict(entry["order"], **{name: bad})), name)
        for bad in ("BTCUSD", "btcusdt", "BTC/USDT", "USDT", "BTCUSDT\n", None, 5):
            self.refused(dict(entry, order=dict(entry["order"], symbol=bad)), "symbol")
        for bad in (0, -5, 482, "480", 480.0, D(480), True, None):
            self.refused(dict(entry, max_hold_minutes=bad), "max_hold_minutes")
        for bad in (-1, "1234", 1.0, True):
            self.refused(dict(flatten, cancel_order_list_id=bad), "cancel_order_list_id")
        self.assertEqual(budget.read_order(self.flatten(cancel_order_list_id=0))["cancel_order_list_id"], 0)
        for bad in (None, [], "entry", {}, dict(entry, kind="exit"), dict(entry, kind=["entry"])):
            self.refused(bad, "kind")
        self.refused(dict(entry, order=[]), "order")

    def test_a_stop_goes_under_the_entry_and_the_take_profit_over_it(self):
        order = self.entry()["order"]
        for name in ("pendingBelowStopPrice", "pendingAbovePrice"):
            self.refused(dict(self.entry(), order=dict(order, **{name: "64250.01"})), name)

    def test_off_grid_names_what_is_not_in_canonical_form(self):
        good, flatten = self.entry(), self.flatten()
        self.assertEqual(budget.off_grid(good, self.FILTERS), [])
        self.assertEqual(budget.off_grid(flatten, self.FILTERS), [])
        off = dict(good["order"], workingQuantity="0.0015", workingPrice="64250.015", pendingBelowStopPrice="063600.00")
        self.assertEqual(budget.off_grid(dict(good, order=off), self.FILTERS),
                         ["workingPrice", "workingQuantity", "pendingBelowStopPrice"])
        self.assertEqual(budget.off_grid(dict(flatten, order=dict(flatten["order"], quantity="0.001495")), self.FILTERS),
                         ["quantity"])

    def test_the_builders_refuse_rather_than_round(self):
        for name, bad in (("entry", D("64250.015")), ("stop", D("63600.001")), ("take_profit", D("65500.001")),
                          ("qty", D("0.001505")), ("qty", D(0)), ("qty", 0.0015), ("stop", D(64300)), ("pair", "BTCUSD"),
                          ("max_hold_minutes", 7)):
            with self.assertRaises(budget.BlockError, msg=name):
                self.entry(**{name: bad})
        for name, bad in (("qty", D("0.001495")), ("qty", D(0)), ("cancel_order_list_id", "1234")):
            with self.assertRaises(budget.BlockError, msg=name):
                self.flatten(**{name: bad})


def ms(text):
    return scan.parse_moment(text)


class Clock(unittest.TestCase):
    def test_a_typed_moment_says_its_zone(self):
        want = 1792419300000  # 2026-10-19 14:15:00 UTC
        for text in ("2026-10-19 14:15Z", "2026-10-19T14:15:00Z", "2026-10-19T10:15:00-04:00",
                     "2026-10-19 10:15 NY", "2026-10-19 15:15+01:00"):
            self.assertEqual(scan.parse_moment(text), want, text)
        self.assertEqual(scan.iso(want), "2026-10-19T14:15:00Z")

    def test_a_moment_with_no_zone_is_refused(self):
        with self.assertRaisesRegex(BlockError, "add Z for UTC, or NY for New York time"):
            scan.parse_moment("2026-10-19 10:15")

    def test_things_that_are_not_moments_are_refused(self):
        for bad in ("10:15", "2026-10-19", "1792419300000", "2026-02-30 10:00Z", "2026-10-19 25:00Z", "", "now Z",
                    "2026-10-19 10:15+99:00", 1792419300000, None):
            with self.assertRaises(BlockError, msg=bad):
                scan.parse_moment(bad)

    def test_new_york_hours_that_do_not_exist_or_happen_twice_are_refused(self):
        with self.assertRaisesRegex(BlockError, "does not exist"):
            scan.parse_moment("2026-03-08 02:30 NY")
        with self.assertRaisesRegex(BlockError, "happens twice"):
            scan.parse_moment("2026-11-01 01:30 NY")
        self.assertEqual(scan.iso(ms("2026-03-08 01:59 NY")), "2026-03-08T06:59:00Z")
        self.assertEqual(scan.iso(ms("2026-03-08 03:00 NY")), "2026-03-08T07:00:00Z")
        self.assertEqual(scan.iso(ms("2026-11-01 02:00 NY")), "2026-11-01T07:00:00Z")

    def test_a_trading_day_runs_midnight_to_midnight_utc(self):
        start, end = scan.day_span("2026-12-22")
        self.assertEqual((scan.iso(start), scan.iso(end)), ("2026-12-22T00:00:00Z", "2026-12-23T00:00:00Z"))
        self.assertEqual(scan.trading_day(start - 1), "2026-12-21")
        self.assertEqual(scan.trading_day(start), "2026-12-22")
        self.assertEqual(scan.trading_day(end - 1), "2026-12-22")

    def test_a_typed_day_must_be_a_real_date(self):
        for bad in ("2026-02-30", "20261222", "2026-12-22 ", "today", "", 20261222, None):
            with self.assertRaises(BlockError, msg=bad):
                scan.day_span(bad)

    def test_the_opening_range_follows_new_york_summer_and_winter_time(self):
        for day, start, end in (("2026-07-14", "13:30", "13:45"), ("2026-12-22", "14:30", "14:45"),
                                ("2026-03-06", "14:30", "14:45"), ("2026-03-09", "13:30", "13:45"),
                                ("2026-10-30", "13:30", "13:45"), ("2026-11-02", "14:30", "14:45")):
            got = scan.opening_range(day)
            self.assertEqual([scan.iso(x) for x in got], ["%sT%s:00Z" % (day, start), "%sT%s:00Z" % (day, end)])

    def test_weekends_have_no_opening_range_and_stock_holidays_do(self):
        self.assertIsNone(scan.opening_range("2026-12-19"))
        self.assertIsNone(scan.opening_range("2026-12-20"))
        self.assertIsNotNone(scan.opening_range("2026-12-25"))

    def test_days_before_the_current_us_rule_are_refused(self):
        with self.assertRaises(BlockError):
            scan.opening_range("2007-03-09")
        with self.assertRaises(BlockError):
            scan.parse_moment("2006-07-03 10:00 NY")
        self.assertIsNotNone(scan.opening_range("2007-03-12"))

    def test_minutes_of_the_utc_day(self):
        self.assertEqual(scan.minute_of_day(ms("2026-12-22 00:00Z")), 0)
        self.assertEqual(scan.minute_of_day(ms("2026-12-22 23:59:59Z")), 1439)
        self.assertEqual(scan.parse_hhmm("13:45"), 825)
        for bad in ("24:00", "9:30", "13:60", "", None):
            with self.assertRaises(BlockError, msg=repr(bad)):
                scan.parse_hhmm(bad)

    def test_now_is_unix_milliseconds(self):
        self.assertIsInstance(scan.now_ms(), int)
        self.assertGreater(scan.now_ms(), ms("2026-01-01 00:00Z"))


def row(open_ms, o="10", h="12", l="9", c="11", length=300000):
    """One Binance kline row, as sent."""
    return [open_ms, o, h, l, c, "3.5", open_ms + length - 1, "38.5", 7, "1.0", "11.0", "0"]


class ClosedBars(unittest.TestCase):
    T = ms("2026-12-22 23:50Z")

    def test_a_bar_carries_exact_prices_its_trading_day_and_its_slot(self):
        rows = [row(self.T + 300000), row(self.T)]
        bars = scan.closed_bars(rows, "5m", ms("2026-12-23 00:00Z"))
        self.assertEqual([b["open_ms"] for b in bars], [self.T, self.T + 300000])  # oldest first
        self.assertEqual(bars[1], {"open_ms": self.T + 300000, "o": D(10), "h": D(12), "l": D(9), "c": D(11),
                                   "v": D("3.5"), "v_usdt": D("38.5"), "day": "2026-12-22", "slot": 287})
        self.assertEqual((scan.BAR_MS, scan.SLOTS_PER_DAY), ({"5m": 300000, "1d": 86400000}, 288))

    def test_the_forming_bar_is_never_a_bar(self):
        rows = [row(self.T), row(self.T + 300000)]
        closed = self.T + 300000
        self.assertEqual(scan.closed_bars(rows, "5m", closed - 1), [])
        self.assertEqual(len(scan.closed_bars(rows, "5m", closed)), 1)  # a whole-minute moment sees it
        self.assertEqual(scan.forming_bar(rows, "5m", closed)["open_ms"], closed)
        self.assertIsNone(scan.forming_bar(rows, "5m", closed + 300000))

    def test_a_daily_bar_is_one_trading_day(self):
        day = ms("2026-12-22 00:00Z")
        bars = scan.closed_bars([row(day, length=86400000)], "1d", day + 86400000)
        self.assertEqual((bars[0]["day"], bars[0]["slot"]), ("2026-12-22", 0))
        self.assertEqual(scan.closed_bars([row(day, length=86400000)], "1d", day + 86399999), [])

    def test_a_gap_stays_a_gap_and_identical_repeats_collapse(self):
        rows = [row(self.T - 600000), row(self.T), row(self.T)]
        self.assertEqual([b["open_ms"] for b in scan.closed_bars(rows, "5m", self.T + 300000)],
                         [self.T - 600000, self.T])

    def test_two_different_bars_at_one_time_are_refused(self):
        with self.assertRaisesRegex(BlockError, "2026-12-22T23:50:00Z"):
            scan.closed_bars([row(self.T), row(self.T, c="10")], "5m", self.T + 300000)

    def test_bad_rows_are_refused_by_their_open_time_even_while_forming(self):
        off_close = row(self.T)
        off_close[6] += 1
        for bad in (row(self.T)[:7], off_close, row(self.T, c="0"), row(self.T, h="10.5"), row(self.T, l="10.5"),
                    row(self.T, o=10.5), row(self.T, length=86400000)):
            with self.assertRaisesRegex(BlockError, "2026-12-22T23:50:00Z", msg=bad):
                scan.closed_bars([bad], "5m", self.T)
        for bad in (row(self.T + 1000), ["x"] * 8, None):
            with self.assertRaises(BlockError, msg=bad):
                scan.closed_bars([bad], "5m", self.T)
        with self.assertRaises(BlockError):
            scan.closed_bars([], "15m", self.T)


class Dns(unittest.TestCase):
    def test_an_unresolvable_host_is_told_from_other_failures(self):
        gone = socket.gaierror(11001, "getaddrinfo failed")
        self.assertTrue(scan.is_dns_failure(gone))
        self.assertTrue(scan.is_dns_failure(urllib.error.URLError(gone)))
        self.assertFalse(scan.is_dns_failure(urllib.error.URLError("refused")))
        self.assertFalse(scan.is_dns_failure(TimeoutError()))

    def test_the_one_line(self):
        self.assertEqual(scan.dns_message("data-api.binance.vision"),
                         "can't resolve data-api.binance.vision: your DNS is blocking it, see the README (Network)")


class Answer(io.BytesIO):
    """What urlopen returns: a body with headers."""
    def __init__(self, body, headers=None):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = headers or {}


def http_error(code, body=b"", headers=None):
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError("https://x", code, "no", msg, io.BytesIO(body))


class Http(unittest.TestCase):
    """HttpSource against a scripted Binance: each answer is returned or raised in turn."""
    def source(self, *answers):
        self.urls, self.slept, left = [], [], list(answers)

        def urlopen(request, timeout=None):
            self.assertEqual(timeout, 20)
            self.urls.append(request.full_url)
            answer = left.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return scan.HttpSource(urlopen=urlopen, sleep=self.slept.append)

    def fails(self, source, path="/api/v3/klines", params=None):
        with self.assertRaises(BlockError) as caught:
            source.get(path, params or {"symbol": "BTCUSDT"})
        self.assertNotIn("\n", str(caught.exception))
        return str(caught.exception)

    def test_asks_the_market_data_host_and_reads_numbers_exactly(self):
        s = self.source(Answer(b'[{"price": 0.10}]'))
        got = s.get("/api/v3/ticker/price", {"symbols": ["BTCUSDT", "ETHUSDT"]})
        self.assertEqual(str(got[0]["price"]), "0.10")
        url = urllib.parse.urlsplit(self.urls[0])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "data-api.binance.vision", "/api/v3/ticker/price"))
        self.assertEqual(urllib.parse.parse_qs(url.query), {"symbols": ['["BTCUSDT","ETHUSDT"]']})

    def test_an_unresolvable_host_is_the_dns_line_and_is_not_retried(self):
        s = self.source(urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")))
        self.assertEqual(self.fails(s), scan.dns_message("data-api.binance.vision"))
        self.assertEqual((len(self.urls), self.slept), (1, []))

    def test_429_waits_as_told_and_tries_once_more(self):
        s = self.source(http_error(429, headers={"Retry-After": "7"}), Answer([]))
        self.assertEqual(s.get("/api/v3/klines", {"symbol": "BTCUSDT"}), [])
        self.assertEqual(self.slept, [7])
        s = self.source(http_error(429, headers={"Retry-After": "7"}), http_error(429, headers={"Retry-After": "9"}))
        self.assertEqual(self.fails(s), "Binance asked us to slow down: try again in 9 s")
        s = self.source(http_error(429, headers={"Retry-After": "61"}))
        self.assertEqual(self.fails(s), "Binance asked us to slow down: try again in 61 s")
        self.assertEqual(self.slept, [])

    def test_418_is_never_retried(self):
        s = self.source(http_error(418, headers={"Retry-After": "120"}))
        self.assertEqual(self.fails(s), "Binance has blocked this IP for 120 s")
        self.assertEqual(self.slept, [])

    def test_a_dropped_connection_or_5xx_is_retried_once(self):
        s = self.source(http_error(503), Answer([]))
        self.assertEqual(s.get("/api/v3/klines", {"symbol": "BTCUSDT"}), [])
        self.assertEqual(self.slept, [1])
        s = self.source(socket.timeout("timed out"), socket.timeout("timed out"))
        self.assertEqual(self.fails(s), "can't reach data-api.binance.vision: timed out")
        s = self.source(http_error(503), http_error(502))
        self.assertEqual(self.fails(s), "can't reach data-api.binance.vision: HTTP 502")

    def test_any_other_4xx_is_binances_own_words(self):
        s = self.source(http_error(400, b'{"code":-1121,"msg":"Invalid symbol."}'))
        self.assertEqual(self.fails(s), "Binance refused /api/v3/klines: Invalid symbol. (code -1121)")
        s = self.source(http_error(403, b"<html>"))
        self.assertEqual(self.fails(s), "Binance refused /api/v3/klines: HTTP 403")
        self.assertEqual(self.slept, [])

    def test_an_answer_that_is_not_json_names_the_reader(self):
        s = self.source(Answer(b"<html>"))
        self.assertEqual(self.fails(s), "Binance sent an answer fetch_klines can't read")

    def test_an_unknown_path_is_refused_without_a_request(self):
        s = self.source()
        self.fails(s, "/api/v3/order")
        self.assertEqual(self.urls, [])

    def test_counts_published_request_weights(self):
        pairs = ["P%dUSDT" % i for i in range(101)]
        for path, params, weight in (
                ("klines", {"symbol": "BTCUSDT"}, 2), ("exchangeInfo", {}, 20),
                ("ticker/24hr", {"symbol": "BTCUSDT"}, 2), ("ticker/24hr", {"symbols": pairs[:20]}, 2),
                ("ticker/24hr", {"symbols": pairs[:21]}, 40), ("ticker/24hr", {"symbols": pairs}, 80),
                ("ticker/24hr", {}, 80), ("ticker/price", {"symbol": "BTCUSDT"}, 2),
                ("ticker/price", {"symbols": pairs[:2]}, 4), ("ticker/bookTicker", {}, 4)):
            s = self.source(Answer({}))
            s.get("/api/v3/" + path, params)
            self.assertEqual(s.used_weight, weight, (path, len(params)))

    def test_sleeps_out_the_minute_before_passing_the_limit(self):
        near = {"X-MBX-USED-WEIGHT-1M": "5999"}
        s = self.source(Answer([], near), Answer([], {"X-MBX-USED-WEIGHT-1M": "2"}), Answer([]))
        for _ in range(3):
            s.get("/api/v3/klines", {"symbol": "BTCUSDT"})
        self.assertEqual(self.slept, [60])

    def test_the_limit_comes_from_exchange_info(self):
        info = {"rateLimits": [{"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1,
                                "limit": 21}], "symbols": []}
        s = self.source(Answer(info), Answer([]))
        s.get("/api/v3/exchangeInfo", {})
        s.get("/api/v3/klines", {"symbol": "BTCUSDT"})
        self.assertEqual(self.slept, [60])


INFO = {"symbol": "BTCUSDT", "status": "TRADING", "opoAllowed": True, "baseAsset": "BTC", "quoteAsset": "USDT",
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001000", "minQty": "0.00001000", "maxQty": "9000.0"},
                    {"filterType": "MARKET_LOT_SIZE", "maxQty": "120.5"},
                    {"filterType": "NOTIONAL", "minNotional": "5.00000000"}]}


class FixtureAndReaders(unittest.TestCase):
    """FixtureSource, and the readers driven through it."""
    T = ms("2026-12-22 14:30Z")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.source = scan.FixtureSource(self.dir)

    def put(self, name, doc):
        path = os.path.join(self.dir, name)
        with (gzip.open if name.endswith(".gz") else open)(path, "wt", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def klines(self, n, name="klines-BTCUSDT-5m.json"):
        self.put(name, {"start_ms": self.T, "end_ms": self.T + n * 300000,
                        "klines": [row(self.T + i * 300000) for i in range(n)]})

    def test_klines_are_read_page_by_page(self):
        self.klines(2005, "klines-BTCUSDT-5m.json.gz")
        rows = scan.fetch_klines(self.source, "BTCUSDT", "5m", self.T + 300000, self.T + 2004 * 300000)
        self.assertEqual([r[0] for r in rows], [self.T + i * 300000 for i in range(1, 2004)])
        self.assertEqual(self.source.used_weight, 6)  # three pages
        self.source.used_weight = 0
        self.assertEqual(len(scan.fetch_klines(self.source, "BTCUSDT", "5m", self.T, self.T + 1000 * 300000)), 1000)
        self.assertEqual(self.source.used_weight, 2)  # a full page that reaches the end asks for no other

    def test_a_request_outside_the_recorded_span_is_refused(self):
        self.klines(3)
        for start, end in ((self.T - 1, self.T + 300000), (self.T, self.T + 900001)):
            with self.assertRaisesRegex(BlockError, "klines-BTCUSDT-5m.json"):
                scan.fetch_klines(self.source, "BTCUSDT", "5m", start, end)
        with self.assertRaises(BlockError):
            self.source.get("/api/v3/klines", {"symbol": "BTCUSDT", "interval": "5m"})

    def test_a_refusal_names_the_file_that_was_read(self):
        self.klines(3, "klines-BTCUSDT-5m.json.gz")
        with self.assertRaisesRegex(BlockError, r"klines-BTCUSDT-5m\.json\.gz"):
            scan.fetch_klines(self.source, "BTCUSDT", "5m", self.T - 1, self.T)

    def test_a_missing_recording_is_said_not_answered_as_binance(self):
        with self.assertRaisesRegex(BlockError, "no fixture for klines-DOGEUSDT-5m in "):
            scan.fetch_klines(self.source, "DOGEUSDT", "5m", self.T, self.T + 1)
        self.put("ticker-price.json", [{"symbol": "BTCUSDT", "price": "1.0"}])
        with self.assertRaisesRegex(BlockError, "no fixture for .*DOGEUSDT"):
            scan.fetch_prices(self.source, ["DOGEUSDT"])
        with self.assertRaises(BlockError):
            self.source.get("/api/v3/order", {})

    def test_an_unknown_interval_is_refused(self):
        with self.assertRaises(BlockError):
            scan.fetch_klines(self.source, "BTCUSDT", "15m", self.T, self.T + 1)

    def test_pairs_carry_the_filters_net_risk_takes(self):
        self.put("exchangeInfo.json", {"rateLimits": [], "symbols": [INFO, dict(INFO, symbol="ETHUSDT")]})
        got = scan.fetch_pairs(self.source, ["BTCUSDT"])
        self.assertEqual(list(got), ["BTCUSDT"])
        info = got["BTCUSDT"]
        self.assertEqual({k: info[k] for k in ("status", "opo_allowed", "base", "quote")},
                         {"status": "TRADING", "opo_allowed": True, "base": "BTC", "quote": "USDT"})
        self.assertEqual(info["filters"], {"tick": D("0.01"), "step": D("0.00001"), "min_qty": D("0.00001"),
                                           "max_qty": D("120.5"), "min_notional": D(5)})
        self.assertEqual(info["venue_filters"]["MARKET_LOT_SIZE"]["maxQty"], "120.5")
        self.assertEqual(sorted(scan.fetch_pairs(self.source)), ["BTCUSDT", "ETHUSDT"])

    def test_a_zero_market_lot_size_is_no_limit(self):
        filters = [dict(f, maxQty="0.00000000") if f["filterType"] == "MARKET_LOT_SIZE" else f
                   for f in INFO["filters"]]
        self.put("exchangeInfo.json", {"symbols": [dict(INFO, filters=filters)]})
        self.assertEqual(scan.fetch_pairs(self.source)["BTCUSDT"]["filters"]["max_qty"], D(9000))

    def test_a_pair_without_a_needed_filter_is_refused_by_name(self):
        for gone in ("PRICE_FILTER", "LOT_SIZE", "NOTIONAL"):
            filters = [f for f in INFO["filters"] if f["filterType"] != gone]
            self.put("exchangeInfo.json", {"symbols": [dict(INFO, filters=filters)]})
            with self.assertRaisesRegex(BlockError, "BTCUSDT", msg=gone):
                scan.fetch_pairs(self.source)

    def test_the_tickers(self):
        self.put("ticker-24hr.json", [{"symbol": "BTCUSDT", "lastPrice": "47746.29", "priceChangePercent": "-1.250",
                                       "quoteVolume": "1957097.23", "closeTime": self.T}])
        self.put("ticker-price.json", [{"symbol": "BTCUSDT", "price": "47746.29"}, {"symbol": "ETHUSDT", "price": "9"}])
        self.put("ticker-bookTicker.json", [{"symbol": "BTCUSDT", "bidPrice": "1.1", "bidQty": "2", "askPrice": "1.2",
                                             "askQty": "3"}])
        self.assertEqual(scan.fetch_24hr(self.source),
                         {"BTCUSDT": {"last": D("47746.29"), "change_pct": D("-1.25"),
                                      "quote_volume": D("1957097.23"), "close_ms": self.T}})
        self.assertEqual(scan.fetch_prices(self.source, ["ETHUSDT"]), {"ETHUSDT": D(9)})
        self.assertEqual(scan.fetch_book(self.source, "BTCUSDT"),
                         {"bid": D("1.1"), "bid_qty": D(2), "ask": D("1.2"), "ask_qty": D(3)})

    def test_a_bad_field_is_refused_by_pair(self):
        self.put("ticker-price.json", [{"symbol": "BTCUSDT", "price": None}])
        with self.assertRaisesRegex(BlockError, "BTCUSDT"):
            scan.fetch_prices(self.source)
        self.put("ticker-bookTicker.json", [{"symbol": "BTCUSDT", "bidPrice": "1"}])
        with self.assertRaisesRegex(BlockError, "BTCUSDT"):
            scan.fetch_book(self.source, "BTCUSDT")


if __name__ == "__main__":
    unittest.main()
