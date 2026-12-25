#!/usr/bin/env python3
"""Budget Manager for trader-budget: sizes one trade to your budget and your max loss, and writes it
as one Order List. Standard library only. Long only. It never places an order.

    python3 size.py                       # trader/plan.json and trader/config.json
    python3 size.py --write               # also save trader/orders.json
    python3 size.py --budget 2000         # another budget for this one run
    python3 size.py --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:42Z"

The size is the largest quantity, on the Pair's step, that stays inside every limit:

  max loss    Net Risk is at most max_loss_per_trade_usdt: the price move to the stop, the entry
              fee, the exit fee and slippage
  position    the cost, with what you already hold of this Pair, is at most max_position_pct of the budget
  max order   the cost is at most max_order_usdt
  cash        the cost is at most what is left of the budget after open positions, or the cash in
              trader/portfolio.json when that is less, after the cash buffer (cash_buffer_pct of the budget)

Binance's own largest market sell is a limit too. A trade that comes out too small for Binance, or
under min_order_usdt, or with a reward-to-risk under min_reward_risk, is refused: no Order List.

The Order List: a buy limit at the plan's entry (the trigger plus entry_buffer_pct) that fills
completely or not at all, then a maker-only take-profit and a market-trigger stop, which sell what the
buy left after its fee. It carries the plan's Max Hold.

trader/config.json: budget (no default), cash_buffer_pct (10), max_position_pct (75), max_order_usdt
(4000), min_order_usdt (5), max_loss_per_trade_usdt (50), min_reward_risk (1.0), taker_fee_pct and
maker_fee_pct (0.10), slippage_pct and entry_buffer_pct (0.05), blocked, paper.

The tick, the step and the smallest order come from Binance's keyless market-data host. --offline DIR
reads recorded Binance answers instead, and needs --now. Every time shown is UTC.

A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Exit code 0 with an Order List, 1 when it was refused or could not run (the reason is one plain line).
"""

import argparse
import json
import os
import re
import sys
from decimal import ROUND_FLOOR

# --- shared: errors ---
class BlockError(Exception):
    """The one error a Shared Block raises: one plain line, printed by the script's main()."""
# --- end shared: errors ---


# --- shared: precision ---
import json
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation


def parse_decimal(value):
    """A str, an int or a Decimal -> an exact, finite Decimal. A float is never accepted."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise BlockError("not an exact number: %r" % (value,))
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise BlockError("not a number: %r" % (value,))
    if not number.is_finite():
        raise BlockError("not a finite number: %r" % (value,))
    return number


def _refuse_constant(name):
    raise BlockError("not a finite number: %s" % name)


def load_json(text):
    """JSON text or bytes, with every decimal number read as a Decimal and NaN refused."""
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_refuse_constant)
    except (ValueError, InvalidOperation) as e:
        raise BlockError("not valid JSON: %s" % e)


def decimal_string(number):
    """The one way a Decimal is written: plain notation, never an exponent."""
    return format(number, "f")


def _unit(unit):
    if unit <= 0:
        raise BlockError("a tick or step must be above zero, not %s" % decimal_string(unit))
    return unit


def _too_large(number):
    return BlockError("too large to compute exactly: %s" % number)


def is_aligned(number, unit):
    """True when number is an exact multiple of its tick or step."""
    try:
        return number % _unit(unit) == 0
    except InvalidOperation:
        raise _too_large(number)


def round_price(price, tick, direction):
    """price on the tick, rounded "up" or "down": the caller names the worse case."""
    if direction not in ("up", "down"):
        raise BlockError('a price rounds "up" or "down", not %r' % (direction,))
    try:
        below = price // _unit(tick) * tick
    except InvalidOperation:
        raise _too_large(price)
    return below + tick if direction == "up" and below < price else below


def floor_qty(qty, step):
    """qty rounded down to the step."""
    return round_price(qty, step, "down")


def canonical(number, unit):
    """The one spelling of an aligned price or quantity: exactly its tick's or step's decimal places."""
    if not is_aligned(number, unit):
        raise BlockError("%s is not a multiple of %s" % (decimal_string(number), decimal_string(unit)))
    places = max(0, -unit.normalize().as_tuple().exponent)
    return format(number, ".%df" % places)


def _usdt(amount, unit, rounding):
    try:
        return decimal_string(amount.quantize(Decimal(unit), rounding=rounding))
    except InvalidOperation:
        raise _too_large(amount)


def usdt_string(amount):
    """A USDT amount as it is stored: 8 decimal places."""
    return _usdt(amount, "0.00000001", ROUND_HALF_EVEN)


def usdt_shown(amount):
    """A USDT amount as people see it: 2 decimal places."""
    return _usdt(amount, "0.01", ROUND_HALF_UP)
# --- end shared: precision ---


# --- shared: net-risk ---
from decimal import Decimal

MIN_HEADROOM = Decimal("0.10")  # on the exit legs: Binance checks them only after the entry has filled


def _rates(costs):
    """The four config percentages as fractions, by their config names."""
    rates = {}
    for name in ("taker_fee_pct", "maker_fee_pct", "slippage_pct", "entry_buffer_pct"):
        try:
            pct = parse_decimal(costs.get(name))
        except BlockError as e:
            raise BlockError("%s: %s" % (name, e))
        if not 0 <= pct < 100:
            raise BlockError("%s must be at least 0 and below 100, not %s" % (name, decimal_string(pct)))
        rates[name] = pct / 100
    return rates


def _check_prices(entry, stop, take_profit, tick):
    for name, price in (("entry", entry), ("stop", stop), ("take-profit", take_profit)):
        if not is_aligned(parse_decimal(price), tick):
            raise BlockError("the %s %s is not on the tick %s" % (name, decimal_string(price), decimal_string(tick)))
    if not 0 < stop < entry < take_profit:
        raise BlockError("a long trade needs 0 < stop < entry < take-profit, not stop %s, entry %s, take-profit %s"
                         % tuple(decimal_string(price) for price in (stop, entry, take_profit)))


def _trade(entry, stop, take_profit, qty, filters, rates):
    """The one formula. The entry fee is taken from the Coin bought, so it is never added to the cost."""
    exit_qty = floor_qty(qty * (1 - rates["taker_fee_pct"]), filters["step"])
    cost = qty * entry
    stop_slippage = exit_qty * stop * rates["slippage_pct"]
    stop_gross = exit_qty * stop - stop_slippage
    stop_fee = stop_gross * rates["taker_fee_pct"]
    tp_gross = exit_qty * take_profit
    tp_fee = tp_gross * rates["maker_fee_pct"]
    net_risk, net_reward = cost - (stop_gross - stop_fee), tp_gross - tp_fee - cost
    headroom = 1 + MIN_HEADROOM
    checks = (("entry_min_qty", qty < filters["min_qty"] or qty == 0),
              ("entry_max_qty", qty > filters["max_qty"]),
              ("entry_min_notional", cost < filters["min_notional"]),
              ("exit_min_qty", exit_qty < filters["min_qty"] * headroom),
              ("exit_min_notional", exit_qty * stop < filters["min_notional"] * headroom))
    return {"qty": qty, "exit_qty": exit_qty, "cost": cost, "entry_fee": (qty - exit_qty) * entry,
            "stop_proceeds": stop_gross - stop_fee, "stop_fee": stop_fee, "stop_slippage": stop_slippage,
            "tp_proceeds": tp_gross - tp_fee, "tp_fee": tp_fee, "net_risk": net_risk, "net_reward": net_reward,
            "reward_risk": net_reward / net_risk if qty else None,
            "failures": [code for code, failed in checks if failed]}


def entry_limit(trigger, filters, costs):
    """The all-or-nothing buy's limit: the trigger plus the entry buffer, rounded up to the tick."""
    if parse_decimal(trigger) <= 0:
        raise BlockError("the trigger price must be above zero, not %s" % decimal_string(trigger))
    return round_price(trigger * (1 + _rates(costs)["entry_buffer_pct"]), filters["tick"], "up")


def assess(entry, stop, take_profit, qty, filters, costs):
    """The trade at one quantity, net of fees and slippage. "failures" names the venue filters it fails."""
    _check_prices(entry, stop, take_profit, filters["tick"])
    if parse_decimal(qty) < 0 or not is_aligned(qty, filters["step"]):
        raise BlockError("the quantity %s is not zero or more on the step %s"
                         % (decimal_string(qty), decimal_string(filters["step"])))
    return _trade(entry, stop, take_profit, qty, filters, _rates(costs))


def size(entry, stop, take_profit, filters, costs, max_loss_usdt, max_spend_usdt):
    """The trade at the largest quantity inside both caps and max_qty. "bound_by" names the cap that stopped it."""
    _check_prices(entry, stop, take_profit, filters["tick"])
    for name, cap in (("max_loss_usdt", max_loss_usdt), ("max_spend_usdt", max_spend_usdt)):
        if parse_decimal(cap) <= 0:
            raise BlockError("%s must be above zero, not %s" % (name, decimal_string(cap)))
    rates, step = _rates(costs), filters["step"]

    def at(steps):
        return _trade(entry, stop, take_profit, steps * step, filters, rates)

    def fits(trade):
        return trade["net_risk"] <= max_loss_usdt and trade["cost"] <= max_spend_usdt

    # Net Risk and cost both rise with every step, so the largest quantity that fits is found by halving
    most = int(floor_qty(filters["max_qty"], step) / step)
    low, high = 0, most
    while low < high:
        middle = (low + high + 1) // 2
        if fits(at(middle)):
            low = middle
        else:
            high = middle - 1
    if low == most:
        bound_by = "max_qty"
    else:
        bound_by = "max_loss" if at(low + 1)["net_risk"] > max_loss_usdt else "max_spend"
    return dict(at(low), bound_by=bound_by)
# --- end shared: net-risk ---


# --- shared: order-list ---
import hashlib
import json
import re

_ORDERS = {  # Binance's own field names, in the order they are shown; None marks a value that varies
    "entry": {"symbol": None, "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
              "workingPrice": None, "workingQuantity": None, "pendingSide": "SELL",
              "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": None,
              "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": None},
    "flatten": {"symbol": None, "side": "SELL", "type": "MARKET", "quantity": None},
}
_NUMBERS = {  # the names read_order gives the prices and quantities
    "entry": {"qty": "workingQuantity", "entry": "workingPrice", "stop": "pendingBelowStopPrice",
              "take_profit": "pendingAbovePrice"},
    "flatten": {"qty": "quantity"},
}
_BESIDE = {"entry": "max_hold_minutes", "flatten": "cancel_order_list_id"}  # outside the order, but in the Fingerprint
_NOTES = {"entry": ("why", "plan"), "flatten": ("why",)}                    # display only, never hashed


def _check_keys(where, found, required, optional=()):
    for name in required:
        if name not in found:
            raise BlockError("%s has no %s" % (where, name))
    for name in found:
        if name not in required and name not in optional:
            raise BlockError("%s has a field that is not expected: %r" % (where, name))


def _check_beside(kind, value):
    if kind == "entry":
        if type(value) is not int or value <= 0 or value % 5:
            raise BlockError("max_hold_minutes must be a whole number above 0 and a multiple of 5, not %r" % (value,))
    elif value is not None and (type(value) is not int or value < 0):
        raise BlockError("cancel_order_list_id must be a whole number of 0 or more, or null, not %r" % (value,))


def read_order(proposal):
    """A Proposal's values and its Fingerprint, or BlockError unless it is in the exact expected form."""
    kind = proposal.get("kind") if isinstance(proposal, dict) else None
    if not isinstance(kind, str) or kind not in _ORDERS:
        raise BlockError('a Proposal needs a kind, "entry" or "flatten", not %r' % (kind,))
    fixed, beside = _ORDERS[kind], _BESIDE[kind]
    _check_keys("the %s" % kind, proposal, ("kind", "order", beside), _NOTES[kind])
    order = proposal["order"]
    if not isinstance(order, dict):
        raise BlockError("the %s's order is not a JSON object" % kind)
    _check_keys("the %s's order" % kind, order, fixed)
    for name, value in fixed.items():
        if value is not None and order[name] != value:
            raise BlockError("%s must be %s, not %r" % (name, value, order[name]))
    if not isinstance(order["symbol"], str) or not re.fullmatch(r"[A-Z0-9]+USDT", order["symbol"]):
        raise BlockError("symbol must be a USDT Pair such as BTCUSDT, not %r" % (order["symbol"],))
    read = {"kind": kind, "pair": order["symbol"]}
    for name, field in _NUMBERS[kind].items():
        text = order[field]
        if not isinstance(text, str) or not re.fullmatch(r"[0-9]+(\.[0-9]+)?", text) or parse_decimal(text) <= 0:
            raise BlockError('%s must be a number above 0 in quotes, such as "0.00150", not %r' % (field, text))
        read[name] = parse_decimal(text)
    if kind == "entry" and not read["stop"] < read["entry"] < read["take_profit"]:
        raise BlockError("a long entry needs pendingBelowStopPrice < workingPrice < pendingAbovePrice, not %s, %s, %s"
                         % (order["pendingBelowStopPrice"], order["workingPrice"], order["pendingAbovePrice"]))
    _check_beside(kind, proposal[beside])
    read[beside] = proposal[beside]
    core = {"kind": kind, "order": order, beside: proposal[beside]}
    text = json.dumps(core, sort_keys=True, separators=(",", ":"))
    read["fingerprint"] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return read


def _units(kind, filters):
    """{order field: the tick or step its value sits on}."""
    return {field: filters["step" if name == "qty" else "tick"] for name, field in _NUMBERS[kind].items()}


def off_grid(proposal, filters):
    """The order fields not written in canonical form for the Pair's tick or step."""
    read = read_order(proposal)
    order, units = proposal["order"], _units(read["kind"], filters)
    off = []
    for field in _ORDERS[read["kind"]]:
        if field in units:
            number = parse_decimal(order[field])
            if not is_aligned(number, units[field]) or canonical(number, units[field]) != order[field]:
                off.append(field)
    return off


def _build(kind, pair, numbers, beside, filters, why, plan=None):
    order, units = dict(_ORDERS[kind], symbol=pair), _units(kind, filters)
    for name, field in _NUMBERS[kind].items():
        try:
            order[field] = canonical(parse_decimal(numbers[name]), units[field])
        except BlockError as e:
            raise BlockError("%s: %s" % (field, e))
    proposal = {"kind": kind, "order": order, _BESIDE[kind]: beside}
    if why:
        proposal["why"] = why
    if plan is not None:
        proposal["plan"] = plan
    read_order(proposal)
    return proposal


def entry_order(pair, entry, stop, take_profit, qty, max_hold_minutes, filters, why="", plan=None):
    """An entry Proposal: an all-or-nothing buy limit, then a maker take-profit and a market-trigger stop."""
    numbers = {"entry": entry, "stop": stop, "take_profit": take_profit, "qty": qty}
    return _build("entry", pair, numbers, max_hold_minutes, filters, why, plan)


def flatten_order(pair, qty, cancel_order_list_id, filters, why=""):
    """A Flatten Proposal: cancel the exit legs (null when none are left), then sell what is held at the market."""
    return _build("flatten", pair, {"qty": qty}, cancel_order_list_id, filters, why)
# --- end shared: order-list ---


# --- shared: clock ---
import datetime
import re
import time

_EPOCH = datetime.datetime(1970, 1, 1)
_MINUTE_MS = 60_000
_DAY_MS = 86_400_000
_US_RULE_SINCE = "2007-03-11"  # the first day of the current US daylight-saving rule
_MOMENT = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2})?(Z|[+-]\d{2}:\d{2}| NY)?", re.ASCII)


def _to_ms(utc):
    return (utc - _EPOCH) // datetime.timedelta(milliseconds=1)


def _sunday(year, month, nth):
    first = datetime.datetime(year, month, 1)
    return first + datetime.timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))


def _new_york_offset(utc):
    """Hours from UTC in New York: daylight time from 2:00 a.m. on the second Sunday in March
    to 2:00 a.m. on the first Sunday in November."""
    start = _sunday(utc.year, 3, 2) + datetime.timedelta(hours=7)   # 2:00 a.m. standard time
    end = _sunday(utc.year, 11, 1) + datetime.timedelta(hours=6)    # 2:00 a.m. daylight time
    return -4 if start <= utc < end else -5


def _new_york_to_ms(local, text):
    if local.strftime("%Y-%m-%d") < _US_RULE_SINCE:
        raise BlockError("%s is before %s, when the current US daylight-saving rule began" % (text, _US_RULE_SINCE))
    found = [utc for off, utc in ((off, local - datetime.timedelta(hours=off)) for off in (-4, -5))
             if _new_york_offset(utc) == off]
    if len(found) != 1:
        raise BlockError("%s %s when New York changes its clocks: give the time in UTC, with Z"
                         % (text, "happens twice" if found else "does not exist"))
    return _to_ms(found[0])


def now_ms():
    """The current moment. Only main() calls it; everything below takes the moment as an argument."""
    return int(time.time() * 1000)


def parse_moment(text):
    """A typed date and time that says its zone (Z, +HH:MM or NY) -> Unix milliseconds in UTC."""
    m = _MOMENT.fullmatch(text.strip()) if isinstance(text, str) else None
    if not m:
        raise BlockError('not a moment: %r (write "2026-12-22 15:15Z" or "2026-12-22 10:15 NY")' % (text,))
    day, minute, second, zone = m.groups()
    if not zone:
        raise BlockError("%s has no time zone: add Z for UTC, or NY for New York time" % text.strip())
    try:
        local = datetime.datetime.strptime(day + minute + (second or ":00"), "%Y-%m-%d%H:%M:%S")
    except ValueError:
        raise BlockError("no such date or time: %s" % text.strip())
    if zone == " NY":
        return _new_york_to_ms(local, text.strip())
    if zone == "Z":
        return _to_ms(local)
    hours, minutes = int(zone[1:3]), int(zone[4:6])
    if hours > 23 or minutes > 59:
        raise BlockError("no such time zone: %s" % text.strip())
    ahead = (hours * 60 + minutes) * _MINUTE_MS
    return _to_ms(local) - (ahead if zone[0] == "+" else -ahead)


def iso(ms):
    """A moment as people see it: 2026-12-22T15:15:00Z."""
    try:
        return (_EPOCH + datetime.timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, TypeError):
        raise BlockError("not a moment in Unix milliseconds: %r" % (ms,))


def trading_day(ms):
    """The Trading Day (UTC date) a moment falls in."""
    return iso(ms)[:10]


def day_span(day):
    """(start_ms, end_ms) of a Trading Day; end_ms is the next day's midnight UTC."""
    try:
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day, re.ASCII):
            raise ValueError
        start = _to_ms(datetime.datetime.strptime(day, "%Y-%m-%d"))
    except ValueError:
        raise BlockError("not a date: %r (write YYYY-MM-DD)" % (day,))
    return start, start + _DAY_MS


def opening_range(day):
    """(start_ms, end_ms) of the day's Opening Range, 09:30 to 09:45 New York time, or None on a
    weekend. A bar belongs to it when start_ms <= open_ms < end_ms."""
    midnight = _EPOCH + datetime.timedelta(milliseconds=day_span(day)[0])
    start = _new_york_to_ms(midnight + datetime.timedelta(hours=9, minutes=30), day)
    return None if midnight.weekday() >= 5 else (start, start + 15 * _MINUTE_MS)


def minute_of_day(ms):
    """Minutes since midnight UTC, 0 to 1439."""
    return ms // _MINUTE_MS % 1440


def parse_hhmm(text):
    """A UTC time of day, HH:MM -> minutes since midnight."""
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text, re.ASCII) if isinstance(text, str) else None
    if not m:
        raise BlockError("not a UTC time of day: %r (write HH:MM)" % (text,))
    return int(m.group(1)) * 60 + int(m.group(2))
# --- end shared: clock ---


# --- shared: dns ---
import socket
import urllib.error


def is_dns_failure(exc):
    """True when a network error means the host's name could not be looked up."""
    return isinstance(exc, socket.gaierror) or (isinstance(exc, urllib.error.URLError)
                                                and isinstance(exc.reason, socket.gaierror))


def dns_message(host):
    return "can't resolve %s: your DNS is blocking it, see the README (Network)" % host
# --- end shared: dns ---


# --- shared: market-data ---
import gzip
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

MARKET_HOST = "data-api.binance.vision"
_READERS = {  # every endpoint, and the reader that reads it
    "/api/v3/klines": "fetch_klines",
    "/api/v3/exchangeInfo": "fetch_pairs",
    "/api/v3/ticker/24hr": "fetch_24hr",
    "/api/v3/ticker/price": "fetch_prices",
    "/api/v3/ticker/bookTicker": "fetch_book",
}
_KLINE_PAGE = 1000
_KLINE_MS = {"5m": 300_000, "1d": 86_400_000}  # the intervals asked for, and their length


def _request_weight(path, params):
    """Binance's published weight of one request (2026-12-24)."""
    if path not in _READERS:
        raise BlockError("not a market-data endpoint: %s" % path)
    if path == "/api/v3/klines":
        return 2
    if path == "/api/v3/exchangeInfo":
        return 20
    if "symbol" in params:
        return 2
    if path == "/api/v3/ticker/24hr":
        asked = len(params["symbols"]) if "symbols" in params else 101
        return 2 if asked <= 20 else 40 if asked <= 100 else 80
    return 4


def _unreadable(path):
    return BlockError("Binance sent an answer %s can't read" % _READERS[path])


class HttpSource(object):
    """Live answers from Binance's keyless market-data host, inside its request weights."""

    def __init__(self, urlopen=urllib.request.urlopen, sleep=time.sleep):
        self.used_weight = 0        # of every call answered
        self._urlopen, self._sleep = urlopen, sleep
        self._minute_weight = 0     # Binance's own count for the current minute
        self._minute_limit = 6000   # until an exchangeInfo says otherwise

    def get(self, path, params):
        weight = _request_weight(path, params)
        if self._minute_weight + weight > self._minute_limit:
            self._sleep(60)
            self._minute_weight = 0
        query = {k: json.dumps(v, separators=(",", ":")) if isinstance(v, list) else v for k, v in params.items()}
        body, headers = self._send(path, "https://%s%s?%s" % (MARKET_HOST, path, urllib.parse.urlencode(query)))
        self.used_weight += weight
        used = str(headers.get("X-MBX-USED-WEIGHT-1M") or "")
        self._minute_weight = int(used) if used.isdigit() else self._minute_weight + weight
        try:
            answer = load_json(body)
        except BlockError:
            raise _unreadable(path)
        if path == "/api/v3/exchangeInfo":
            self._read_limit(path, answer)
        return answer

    def _read_limit(self, path, answer):
        try:
            for rule in answer.get("rateLimits", []):
                if (rule["rateLimitType"], rule["interval"], rule["intervalNum"]) == ("REQUEST_WEIGHT", "MINUTE", 1):
                    self._minute_limit = int(rule["limit"])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise _unreadable(path)

    def _send(self, path, url):
        """(body, headers), after at most one wait for a 429 and one retry of a dropped connection."""
        slowed = dropped = False
        while True:
            try:
                with self._urlopen(urllib.request.Request(url), timeout=20) as answer:
                    return answer.read(), answer.headers
            except urllib.error.HTTPError as e:
                with e:
                    told = str(e.headers.get("Retry-After") or "")
                    wait = int(told) if told.isdigit() else 60
                    if e.code == 418:
                        raise BlockError("Binance has blocked this IP for %s s" % (told or "an unknown number of"))
                    if e.code == 429:
                        if slowed or wait > 60:
                            raise BlockError("Binance asked us to slow down: try again in %d s" % wait)
                        slowed = True
                        self._sleep(wait)
                        continue
                    if e.code < 500:
                        raise BlockError("Binance refused %s: %s" % (path, self._refusal(e)))
                    reason = "HTTP %d" % e.code
            except (OSError, http.client.HTTPException) as e:
                if is_dns_failure(e):
                    raise BlockError(dns_message(MARKET_HOST))
                reason = str(getattr(e, "reason", None) or e) or type(e).__name__
            if dropped:
                raise BlockError("can't reach %s: %s" % (MARKET_HOST, reason))
            dropped = True
            self._sleep(1)

    @staticmethod
    def _refusal(error):
        try:
            said = load_json(error.read())
            return "%s (code %s)" % (said["msg"], said["code"])
        except (BlockError, KeyError, TypeError, OSError, http.client.HTTPException):
            return "HTTP %d" % error.code


class FixtureSource(object):
    """Answers from a folder of recorded Binance answers. Never goes online."""

    def __init__(self, folder):
        self.used_weight = 0
        self._folder = folder

    def get(self, path, params):
        weight = _request_weight(path, params)
        answer = self._klines(params) if path == "/api/v3/klines" else self._snapshot(path, params)
        self.used_weight += weight
        return answer

    def _missing(self, what):
        return BlockError("no fixture for %s in %s" % (what, self._folder))

    def _load(self, name):
        """(the recorded answer, the file it came from)."""
        for file_name, opener in ((name + ".json", open), (name + ".json.gz", gzip.open)):
            path = os.path.join(self._folder, file_name)
            if os.path.isfile(path):
                try:
                    with opener(path, "rb") as fh:
                        return load_json(fh.read()), path
                except (OSError, EOFError, BlockError) as e:
                    raise BlockError("can't read the fixture %s: %s" % (path, e))
        raise self._missing(name)

    def _klines(self, params):
        """The rows Binance would send for this request, from the one recorded span."""
        name = "klines-%s-%s" % (params.get("symbol"), params.get("interval"))
        doc, path = self._load(name)
        try:
            first, end, rows = doc["start_ms"], doc["end_ms"], doc["klines"]
        except (KeyError, TypeError):
            raise BlockError("the fixture %s has no start_ms, end_ms and klines" % path)
        start, last = params.get("startTime"), params.get("endTime")
        if start is None or last is None or start < first or last >= end:
            raise BlockError("the fixture %s holds %s to %s, not the %s to %s asked for"
                             % (path, first, end - 1, start, last))
        return [row for row in rows if start <= row[0] <= last][:params.get("limit", 500)]

    def _snapshot(self, path, params):
        """An all-Pairs answer, cut to the Pairs asked for."""
        name = path[len("/api/v3/"):].replace("/", "-")
        doc, file_path = self._load(name)
        wanted = [params["symbol"]] if "symbol" in params else params.get("symbols")
        if wanted is None:
            return doc
        info = path == "/api/v3/exchangeInfo"
        try:
            by_pair = {item["symbol"]: item for item in (doc["symbols"] if info else doc)}
        except (KeyError, TypeError):
            raise BlockError("the fixture %s is not a Binance answer" % file_path)
        for pair in wanted:
            if pair not in by_pair:
                raise self._missing("%s %s" % (name, pair))
        found = [by_pair[pair] for pair in wanted]
        if info:
            return dict(doc, symbols=found)
        return found[0] if "symbol" in params else found


def fetch_klines(source, pair, interval, start_ms, end_ms):
    """Raw kline rows with open time in [start_ms, end_ms), oldest first. closed_bars() checks them."""
    path = "/api/v3/klines"
    if interval not in _KLINE_MS:
        raise BlockError("no such kline interval: %r (5m or 1d)" % (interval,))
    rows = []
    while start_ms < end_ms:
        page = source.get(path, {"symbol": pair, "interval": interval, "startTime": start_ms,
                                 "endTime": end_ms - 1, "limit": _KLINE_PAGE})
        if not isinstance(page, list):
            raise _unreadable(path)
        rows.extend(page)
        if len(page) < _KLINE_PAGE:
            break
        newest = page[-1][0] if isinstance(page[-1], list) and page[-1] else None
        if type(newest) is not int or newest < start_ms:
            raise _unreadable(path)
        start_ms = newest + _KLINE_MS[interval]
    return rows


def _by_pair(source, path, pairs, read):
    """{pair: read(item)} from one request for the named Pairs, or for all of them."""
    answer = source.get(path, {} if pairs is None else {"symbols": list(pairs)})
    if path == "/api/v3/exchangeInfo" and isinstance(answer, dict):
        answer = answer.get("symbols")
    if not isinstance(answer, list):
        raise _unreadable(path)
    out = {}
    for item in answer:
        if not isinstance(item, dict) or not isinstance(item.get("symbol"), str):
            raise _unreadable(path)
        out[item["symbol"]] = _read_fields(path, item["symbol"], item, read)
    for pair in pairs or ():
        if pair not in out:
            raise BlockError("Binance sent nothing for %s" % pair)
    return out


def _read_fields(path, pair, item, read):
    try:
        return read(item)
    except KeyError as e:
        raise BlockError("%s: Binance sent no %s" % (pair, e.args[0]))
    except BlockError as e:
        raise BlockError("%s: %s" % (pair, e))
    except (AttributeError, TypeError):
        raise BlockError("%s: %s" % (pair, _unreadable(path)))


def _typed(item, key, kind):
    if type(item[key]) is not kind:
        raise BlockError("%s is %r" % (key, item[key]))
    return item[key]


def _read_pair(item):
    venue = {f["filterType"]: f for f in item["filters"]}
    price, lot, notional = venue["PRICE_FILTER"], venue["LOT_SIZE"], venue["NOTIONAL"]
    max_qty = parse_decimal(lot["maxQty"])
    market_max = parse_decimal(venue.get("MARKET_LOT_SIZE", {}).get("maxQty", 0))
    return {"status": _typed(item, "status", str), "opo_allowed": _typed(item, "opoAllowed", bool),
            "base": _typed(item, "baseAsset", str), "quote": _typed(item, "quoteAsset", str),
            "filters": {"tick": parse_decimal(price["tickSize"]), "step": parse_decimal(lot["stepSize"]),
                        "min_qty": parse_decimal(lot["minQty"]),
                        "max_qty": min(max_qty, market_max) if market_max else max_qty,
                        "min_notional": parse_decimal(notional["minNotional"])},
            "venue_filters": venue}


def fetch_pairs(source, pairs=None):
    """{pair: status, opo_allowed, base, quote, filters, venue_filters} from exchangeInfo."""
    return _by_pair(source, "/api/v3/exchangeInfo", pairs, _read_pair)


def fetch_24hr(source, pairs=None):
    """{pair: last, change_pct, quote_volume, close_ms} over the last 24 hours."""
    return _by_pair(source, "/api/v3/ticker/24hr", pairs, lambda item: {
        "last": parse_decimal(item["lastPrice"]), "change_pct": parse_decimal(item["priceChangePercent"]),
        "quote_volume": parse_decimal(item["quoteVolume"]), "close_ms": _typed(item, "closeTime", int)})


def fetch_prices(source, pairs=None):
    """{pair: last price}."""
    return _by_pair(source, "/api/v3/ticker/price", pairs, lambda item: parse_decimal(item["price"]))


def fetch_book(source, pair):
    """The best bid and ask, with their quantities."""
    path = "/api/v3/ticker/bookTicker"
    return _read_fields(path, pair, source.get(path, {"symbol": pair}), lambda item: {
        "bid": parse_decimal(item["bidPrice"]), "bid_qty": parse_decimal(item["bidQty"]),
        "ask": parse_decimal(item["askPrice"]), "ask_qty": parse_decimal(item["askQty"])})
# --- end shared: market-data ---


DEFAULTS = {"budget": None, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_usdt": 4000, "min_order_usdt": 5,
            "max_loss_per_trade_usdt": 50, "min_reward_risk": 1, "taker_fee_pct": Decimal("0.10"),
            "maker_fee_pct": Decimal("0.10"), "slippage_pct": Decimal("0.05"), "entry_buffer_pct": Decimal("0.05"),
            "blocked": [], "paper": True}
COSTS = ("taker_fee_pct", "maker_fee_pct", "slippage_pct", "entry_buffer_pct")
SETUPS = {"orb": "Opening Range breakout", "level": "close above your level"}
LIMITS = {"max_loss": "max loss", "max_position": "position", "max_order": "max order", "cash": "cash",
          "max_qty": "Binance market-sell"}
FAILURES = {"entry_min_qty": "the buy is under the smallest quantity",
            "entry_max_qty": "the buy is over the largest quantity",
            "entry_min_notional": "the buy is under the smallest order value",
            "exit_min_qty": "the exits would sell too close to the smallest quantity",
            "exit_min_notional": "the stop would sell too close to the smallest order value"}
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."


class SizeError(Exception):
    pass


def plain(number):
    """A Decimal String without padding zeros."""
    return decimal_string(number.normalize())


def ratio_string(ratio):
    """Reward-to-risk to 4 places, rounded down so it never looks better than it is."""
    return decimal_string(ratio.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR))


# ---------------------------------------------------------------- what was typed, and the files

def read_number(value, what):
    try:
        number = parse_decimal(value)
    except BlockError as e:
        raise SizeError("%s: %s" % (what, e))
    if number and abs(number.adjusted()) > 15:
        raise SizeError("%s is out of range: %s" % (what, value))
    return number


def read_above_zero(value, what):
    number = read_number(value, what)
    if number <= 0:
        raise SizeError("%s must be above 0" % what)
    return number


def read_file(path):
    """A JSON file under trader/ -> a dict."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise SizeError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise SizeError("can't read %s: it is not a JSON object" % path)
    return doc


def read_config(path, typed_budget):
    config = dict(DEFAULTS)
    if os.path.exists(path):
        doc = read_file(path)
        config.update((key, doc[key]) for key in DEFAULTS if key in doc)
    if typed_budget is not None:
        config["budget"] = read_above_zero(typed_budget, "--budget")
    elif config["budget"] is None:
        raise SizeError("no budget: set \"budget\" in %s, or give --budget" % path)
    for key in ("budget", "max_position_pct", "max_order_usdt", "min_order_usdt", "max_loss_per_trade_usdt"):
        config[key] = read_above_zero(config[key], "%s in %s" % (key, path))
    for key in COSTS + ("cash_buffer_pct", "min_reward_risk"):
        config[key] = read_number(config[key], "%s in %s" % (key, path))
    if not 0 <= config["cash_buffer_pct"] < 100:
        raise SizeError("cash_buffer_pct in %s must be at least 0 and below 100" % path)
    if config["max_position_pct"] > 100:
        raise SizeError("max_position_pct in %s must be at most 100" % path)
    blocked = config["blocked"]
    if not isinstance(blocked, list) or not all(isinstance(pair, str) for pair in blocked):
        raise SizeError("blocked in %s must be a list of Pairs" % path)
    if type(config["paper"]) is not bool:
        raise SizeError("paper in %s must be true or false" % path)
    return config


def is_pair(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]+USDT", value) is not None


def stored_number(doc, key, where, read):
    """A Decimal String out of a trader/ file, never a bare JSON number."""
    if not isinstance(doc.get(key), str):
        raise SizeError("can't read %s: %s is %r, not a number in quotes" % (where, key, doc.get(key)))
    return read(doc[key], "%s in %s" % (key, where))


def read_plan(path, now):
    """The exit planner's trade, for today only."""
    today = trading_day(now)
    if not os.path.exists(path):
        raise SizeError("No plan at %s: run /trader-exit first." % path)
    doc = read_file(path)
    pair, trigger = doc.get("symbol"), doc.get("trigger")
    if not is_pair(pair):
        raise SizeError("can't read %s: %r is not a USDT Pair. Make a new plan with /trader-exit." % (path, pair))
    if not isinstance(trigger, dict) or doc.get("setup") not in ("orb", "level"):
        raise SizeError("can't read %s: make a new plan with /trader-exit" % path)
    if doc.get("day") != today:
        raise SizeError("the plan is for %s, not today (%s): time a new entry with /trader-entry" % (doc.get("day"), today))
    if type(trigger.get("closed_ms")) is int and trigger["closed_ms"] > now:  # null for a price given by hand
        raise SizeError("--now %s is before the entry triggered, at %s" % (iso(now), iso(trigger["closed_ms"])))
    plan = {key: stored_number(doc, key, path, read_above_zero) for key in ("entry", "stop", "take_profit")}
    return dict(plan, pair=pair, setup=doc["setup"], day=today, max_hold_minutes=doc.get("max_hold_minutes"),
                trigger=stored_number(trigger, "price", path, read_above_zero))


def read_portfolio(path):
    """(the cash, or None without a file; what the open positions cost, by Pair)."""
    held = {}
    if not os.path.exists(path):
        return None, held
    doc = read_file(path)
    positions = doc.get("positions", [])
    if not isinstance(positions, list):
        raise SizeError("can't read %s: positions is not a list" % path)
    for position in positions:
        pair = position.get("symbol") if isinstance(position, dict) else None
        if not is_pair(pair):
            raise SizeError("can't read %s: an open position's symbol is %r, not a USDT Pair" % (path, pair))
        held[pair] = held.get(pair, 0) + stored_number(position, "cost", "%s (%s)" % (path, pair), read_above_zero)
    return stored_number(doc, "cash", path, read_number), held


# ---------------------------------------------------------------- the size

def spending_limits(config, cash, held, pair):
    """[(name, the most the buy may cost, where that comes from)]."""
    budget = config["budget"]
    buffer = budget * config["cash_buffer_pct"] / 100
    position = "%s%% of the %s budget" % (plain(config["max_position_pct"]), usdt_shown(budget))
    if pair in held:
        position += ", less %s already held" % usdt_shown(held[pair])
    money, source = budget - sum(held.values()), "the budget less open positions" if held else "the budget"
    if cash is not None and cash < money:
        money, source = cash, "your cash"
    return [("max_position", budget * config["max_position_pct"] / 100 - held.get(pair, 0), position),
            ("max_order", config["max_order_usdt"], "max_order_usdt"),
            ("cash", money - buffer, "%s, %s, less the %s buffer" % (source, usdt_shown(money), usdt_shown(buffer)))]


def size_plan(plan, config, limits, filters):
    """The trade at the largest quantity inside every limit, or SizeError saying why there is none.
    "bound_by" names the limit that decided it."""
    costs = {name: config[name] for name in COSTS}
    limit = entry_limit(plan["trigger"], filters, costs)
    if limit != plan["entry"]:
        raise SizeError("the plan's entry %s is not its trigger plus the entry_buffer_pct of %s%% (%s): make a new plan "
                        "with /trader-exit" % (plain(plan["entry"]), plain(costs["entry_buffer_pct"]), plain(limit)))
    tightest, most, why = min(limits, key=lambda row: row[1])
    if most <= 0:
        raise SizeError("No Order List: nothing is left to spend under the %s limit (%s)." % (LIMITS[tightest], why))
    trade = size(limit, plan["stop"], plan["take_profit"], filters, costs, config["max_loss_per_trade_usdt"], most)
    if trade["bound_by"] == "max_spend":
        trade["bound_by"] = tightest
    sized = "%s %s, the most the %s limit allows" % (canonical(trade["qty"], filters["step"]), coin(plan["pair"]),
                                                   LIMITS[trade["bound_by"]])
    if trade["failures"]:
        raise SizeError("No Order List: %s, is too small for Binance (%s)."
                        % (sized, "; ".join(FAILURES[code] for code in trade["failures"])))
    if trade["cost"] < config["min_order_usdt"]:
        raise SizeError("No Order List: %s, costs %s USDT, under your min_order_usdt %s."
                        % (sized, usdt_shown(trade["cost"]), usdt_shown(config["min_order_usdt"])))
    if trade["reward_risk"] < config["min_reward_risk"]:
        raise SizeError("No Order List: reward-to-risk %s, after fees and slippage, is under your min_reward_risk %s."
                        % (ratio_string(trade["reward_risk"]), plain(config["min_reward_risk"])))
    return trade


def coin(pair):
    return pair[:-len("USDT")]


def propose(plan, trade, filters):
    """The trade as one entry Proposal."""
    figures = {name: usdt_string(trade[name]) for name in ("cost", "entry_fee", "net_risk", "net_reward")}
    why = "%s on %s, sized by the %s limit: Net Risk %s USDT if the stop is hit" % (
        SETUPS[plan["setup"]], plan["pair"], LIMITS[trade["bound_by"]], usdt_shown(trade["net_risk"]))
    return entry_order(plan["pair"], plan["entry"], plan["stop"], plan["take_profit"], trade["qty"],
                       plan["max_hold_minutes"], filters, why,
                       dict(figures, setup=plan["setup"], day=plan["day"], bound_by=trade["bound_by"],
                            exit_qty=canonical(trade["exit_qty"], filters["step"]),
                            reward_risk=ratio_string(trade["reward_risk"])))


# ---------------------------------------------------------------- words, and the file

def describe(proposal, trade, limits, config):
    order = read_order(proposal)
    pair = order["pair"]
    hours, minutes = divmod(proposal["max_hold_minutes"], 60)
    rows = [("max_loss", config["max_loss_per_trade_usdt"], "max_loss_per_trade_usdt")] + limits
    lines = ["Order List: %s long on Binance Spot, Trading Day %s, %s." % (
                 pair, proposal["plan"]["day"], "paper" if config["paper"] else "LIVE, real money"),
             "  Buy             %s %s at %s or lower, all or nothing" % (
                 decimal_string(order["qty"]), coin(pair), decimal_string(order["entry"])),
             "  Stop            %s  a market sell once the price gets there" % decimal_string(order["stop"]),
             "  Take-profit     %s  a maker-only limit sell" % decimal_string(order["take_profit"]),
             "  Max Hold        %d minutes (%dh%02d) from the entry fill" % (proposal["max_hold_minutes"], hours, minutes),
             "  Cost            %s USDT. The exits sell %s %s, what the entry fee leaves" % (
                 usdt_shown(trade["cost"]), proposal["plan"]["exit_qty"], coin(pair)),
             "  Net Risk        %s USDT if the stop is hit, after fees and slippage" % usdt_shown(trade["net_risk"]),
             "  Net Reward      %s USDT if the take-profit fills, after fees" % usdt_shown(trade["net_reward"]),
             "  Reward-to-risk  %s" % proposal["plan"]["reward_risk"],
             "Limits, in USDT:"]
    for name, most, why in rows:
        lines.append("  %-10s %10s  %s%s" % (LIMITS[name].capitalize(), usdt_shown(most), why,
                                             "  <- decides the size" if name == trade["bound_by"] else ""))
    if trade["bound_by"] == "max_qty":
        lines.append("  The %s limit decides the size." % LIMITS["max_qty"])
    return lines + [NOTE]


def write_file(path, text):
    """All of it or none of it, so a failed write never leaves half an Order List."""
    folder = os.path.dirname(path)
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        raise SizeError("can't write %s: %s" % (path, e))


# ---------------------------------------------------------------- command line

def read_now(typed, offline):
    """The run's one moment: --now, or the real clock."""
    if typed is None:
        if offline:
            raise SizeError("--offline needs --now")
        return now_ms()
    now = parse_moment(typed)
    if not offline and now > now_ms():
        raise SizeError("--now is in the future")
    return now


def run(a, source, now):
    config = read_config(a.config, a.budget)
    plan = read_plan(a.plan, now)
    if plan["pair"] in [pair.upper() for pair in config["blocked"]]:
        raise SizeError("No Order List: %s is on your blocked list." % plan["pair"])
    cash, held = read_portfolio(a.portfolio)
    limits = spending_limits(config, cash, held, plan["pair"])
    filters = fetch_pairs(source, [plan["pair"]])[plan["pair"]]["filters"]
    trade = size_plan(plan, config, limits, filters)
    proposal = propose(plan, trade, filters)
    doc = {"created_by": "trader-budget", "created_ms": now, "source": "binance"}
    if a.offline:
        doc["offline"] = os.path.basename(os.path.normpath(a.offline))
    doc.update({"status": "proposed", "paper": config["paper"], "orders": [proposal]})
    text = json.dumps(doc, indent=2)
    if a.write:
        write_file(a.write, text)
    if a.json:
        print(text)
        return 0
    print("\n".join(describe(proposal, trade, limits, config)))
    if a.write:
        print("Wrote %s." % a.write)
    print("Nothing was placed. Next: /trader-risk checks it, then /trader-broker asks you yes or no.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Budget Manager (trader-budget): size one trade and write its Order List.")
    ap.add_argument("--plan", default="trader/plan.json", help="the exit plan (default trader/plan.json)")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json", help="your cash and open positions, if it exists")
    ap.add_argument("--budget", metavar="USDT", help="use this budget instead of the config's")
    ap.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
    ap.add_argument("--now", help='as of this past moment: "2026-12-22 15:42Z" or "2026-12-22 10:42 NY"')
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="FILE",
                    help="save the Order List (default trader/orders.json)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        now = read_now(a.now, a.offline)
        return run(a, FixtureSource(a.offline) if a.offline else HttpSource(), now)
    except (SizeError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
