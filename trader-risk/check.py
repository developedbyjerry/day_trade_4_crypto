#!/usr/bin/env python3
"""Risk Manager for trader-risk: PASS or BLOCK for every Proposal in trader/orders.json, bound to its
Fingerprint. Standard library only. It never places or changes an order.

    python3 check.py                      # reads the trader/ files, writes trader/state/risk.json
    python3 check.py --no-write           # check without recording the verdicts
    python3 check.py --json
    python3 check.py --now "2026-12-22 15:42Z"   # look back at an earlier moment; never recorded when live
    python3 check.py --offline DIR --now "2026-12-22 15:42Z"

An Order List is blocked, with every rule it fails named, by:

  unchecked        its limits or its Pair could not be read (said this way only next to a Flatten)
  form             a field missing, added or altered: so no stop, a sell entry or another order type
  duplicate        the same Proposal twice in the file
  grid             a price or quantity that is not in exact form for the Pair's tick or step
  blocked          a Pair on your blocked list
  trading, opoco   Binance has the Pair halted, or does not take an entry with attached exits on it
  quiet hours      before no_entries_before, or at or after no_entries_after (UTC, optional)
  trades, orders   max_trades_per_day entries, or max_orders_per_day orders, already placed today
  price            no price from within 15 minutes of the run's moment
  exits            the last price is not between the stop and the take-profit, or the take-profit is
                   outside Binance's price band
  open orders      Binance's limits on open orders for the Pair
  net risk         Net Risk over max_loss_per_trade_usdt
  committed risk   the Net Risk of today's entries plus this one over max_daily_loss_usdt, or an entry
                   placed today whose Net Risk is not in the broker log
  reward-to-risk   under min_reward_risk, after fees and slippage
  minimums         too small, or too large, for Binance
  order size       under min_order_usdt, or over max_order_usdt
  position         over max_position_pct of the budget, with what is already held of the Pair
  cash, buffer     more than the cash there is, or into the cash_buffer_pct kept back

A Flatten reduces risk, so none of those limits stop it, except form, duplicate and grid. It must sell no more
than is held (holding) and cancel the order list recorded for that position (order list).

"Today" is the Trading Day, 00:00 to 24:00 UTC. A trade counts on the day it was entered, whenever it
closes. Realized results are shown by the day they closed, and never block. Several Proposals are
checked in order, each as if the ones that passed before it had been placed.

A stop is always required and only long Spot is allowed: no config key changes that.
Exit code 0 when every Proposal passes, 1 when one is blocked or the check could not run.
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
          "max_loss_per_trade_usdt": 50, "max_daily_loss_usdt": 150, "max_trades_per_day": 3, "max_orders_per_day": 10,
          "min_reward_risk": 1, "no_entries_before": None, "no_entries_after": None, "blocked": [],
          "taker_fee_pct": Decimal("0.10"), "maker_fee_pct": Decimal("0.10"), "slippage_pct": Decimal("0.05"),
          "entry_buffer_pct": Decimal("0.05")}
COSTS = ("taker_fee_pct", "maker_fee_pct", "slippage_pct", "entry_buffer_pct")
HARD_CODED = {"require_stop": True, "allow_short": False, "allow_margin": False, "allow_options": False}  # ADR 0002
FRESH_MS = 15 * 60_000
FAILURES = {"entry_min_qty": "the buy is under the smallest quantity",
            "entry_max_qty": "the buy is over the largest quantity",
            "entry_min_notional": "the buy is under the smallest order value",
            "exit_min_qty": "the exits would sell too close to the smallest quantity",
            "exit_min_notional": "the stop would sell too close to the smallest order value"}


class RiskError(Exception):
    pass


def plain(number):
    """A Decimal String without padding zeros."""
    return decimal_string(number.normalize())


def ratio_string(ratio):
    """Reward-to-risk to 4 places, rounded down so it never looks better than it is."""
    return decimal_string(ratio.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR))


# ---------------------------------------------------------------- the files

def read_file(path, missing=None):
    """A JSON file under trader/ -> a dict, or {} when it does not exist and no "missing" line is given."""
    if not os.path.exists(path):
        if missing:
            raise RiskError(missing)
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise RiskError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise RiskError("can't read %s: it is not a JSON object" % path)
    return doc


def read_list(doc, key, path):
    rows = doc.get(key, [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RiskError("can't read %s: %s is not a list of JSON objects" % (path, key))
    return rows


def read_number(value, what):
    try:
        number = parse_decimal(value)
    except BlockError as e:
        raise RiskError("%s: %s" % (what, e))
    if number and abs(number.adjusted()) > 15:
        raise RiskError("%s is out of range: %s" % (what, value))
    return number


def stored_number(doc, key, where):
    """A Decimal String out of a trader/ file, never a bare JSON number."""
    if not isinstance(doc.get(key), str):
        raise RiskError("can't read %s: %s is %r, not a number in quotes" % (where, key, doc.get(key)))
    return read_number(doc[key], "%s in %s" % (key, where))


def read_limits(doc, path):
    """The config's limits on an entry."""
    limits = dict(DEFAULTS, **{key: doc[key] for key in DEFAULTS if key in doc})
    if limits["budget"] is None:
        raise RiskError("no budget: set \"budget\" in %s" % path)
    for key in ("budget", "max_position_pct", "max_order_usdt", "min_order_usdt", "max_loss_per_trade_usdt",
                "max_daily_loss_usdt"):
        limits[key] = read_number(limits[key], "%s in %s" % (key, path))
        if limits[key] <= 0:
            raise RiskError("%s in %s must be above 0" % (key, path))
    for key in COSTS + ("cash_buffer_pct", "min_reward_risk"):
        limits[key] = read_number(limits[key], "%s in %s" % (key, path))
    for key in COSTS + ("cash_buffer_pct",):
        if not 0 <= limits[key] < 100:
            raise RiskError("%s in %s must be at least 0 and below 100" % (key, path))
    if limits["max_position_pct"] > 100:
        raise RiskError("max_position_pct in %s must be at most 100" % path)
    for key in ("max_trades_per_day", "max_orders_per_day"):
        if type(limits[key]) is not int or limits[key] < 0:
            raise RiskError("%s in %s must be a whole number of 0 or more" % (key, path))
    if not isinstance(limits["blocked"], list) or not all(isinstance(pair, str) for pair in limits["blocked"]):
        raise RiskError("blocked in %s must be a list of Pairs" % path)
    for key in ("no_entries_before", "no_entries_after"):
        if limits[key] is not None:
            try:
                limits[key] = parse_hhmm(limits[key])
            except BlockError as e:
                raise RiskError("%s in %s: %s" % (key, path, e))
    before, after = limits["no_entries_before"], limits["no_entries_after"]
    if before is not None and after is not None and before >= after:
        raise RiskError("no_entries_before in %s must be earlier than no_entries_after" % path)
    return limits


def read_portfolio(path):
    """(the cash, or None without a file; the open positions)."""
    if not os.path.exists(path):
        return None, []
    doc, positions = read_file(path), []
    for row in read_list(doc, "positions", path):
        pair, where = row.get("symbol"), "%s (%s)" % (path, row.get("symbol"))
        if not isinstance(pair, str) or not re.fullmatch(r"[A-Z0-9]+USDT", pair):
            raise RiskError("can't read %s: an open position's symbol is %r, not a USDT Pair" % (path, pair))
        position = {"pair": pair, "qty": stored_number(row, "qty", where), "cost": stored_number(row, "cost", where)}
        if position["qty"] <= 0 or position["cost"] <= 0:
            raise RiskError("can't read %s: qty and cost must be above 0" % where)
        list_id = row.get("order_list_id", "missing")
        if list_id is not None and (type(list_id) is not int or list_id < 0):
            raise RiskError("can't read %s: order_list_id is %r, not a whole number or null" % (where, list_id))
        positions.append(dict(position, list_id=list_id))
    return stored_number(doc, "cash", path), positions


# ---------------------------------------------------------------- the broker's log

def record_day(record):
    """The Trading Day a record was made on, or None when it does not say. "at" is the equities version's."""
    try:
        if type(record.get("at_ms")) is int:
            return trading_day(record["at_ms"])
        return trading_day(parse_moment(record.get("at")))
    except BlockError:
        return None


def is_entry(record):
    """Any placed record not known to be an exit: a Flatten, the equities "exit", or a sell with no kind."""
    if record.get("kind") is None:
        return str(record.get("side")).lower() != "sell"
    return record["kind"] not in ("flatten", "exit")


def logged_number(record, key):
    """A Decimal String out of the log, or None when there is none to trust."""
    try:
        return stored_number(record, key, "the broker log")
    except RiskError:
        return None


def closing(record):
    """(the Trading Day it closed on, its pnl), or None when the record does not say."""
    pnl = logged_number(record, "pnl")
    try:
        return None if pnl is None or type(record.get("exit_ms")) is not int else (trading_day(record["exit_ms"]), pnl)
    except BlockError:
        return None


def read_day(records, today):
    """What the log says about one Trading Day: entries by the day they were placed, results by the day they closed."""
    day = {"trades": 0, "orders": 0, "committed": Decimal(0), "unmeasured": None, "closed": 0, "realized": Decimal(0),
           "warnings": []}
    for number, record in enumerate(records, 1):
        name = "record %d (%s)" % (number, record.get("symbol"))
        if record.get("status") == "placed":
            placed_on = record_day(record)
            if placed_on != today and not (placed_on is None and is_entry(record)):
                continue
            day["orders"] += 1
            if not is_entry(record):
                continue
            day["trades"] += 1
            net_risk = logged_number(record, "net_risk")
            if placed_on is None:
                day["unmeasured"] = day["unmeasured"] or "%s in the broker log does not say when it was placed" % name
            elif net_risk is None or net_risk < 0:
                day["unmeasured"] = day["unmeasured"] or (
                    "%s in the broker log was placed today with no net_risk to read: no new entries until the "
                    "Trading Day ends" % name)
            else:
                day["committed"] += net_risk
        elif record.get("status") == "closed":
            closed = closing(record)
            if closed is None:
                day["warnings"].append("%s in the broker log is closed with no exit_ms and pnl to read: its result is not "
                                       "counted" % name)
            elif closed[0] == today:
                day["closed"] += 1
                day["realized"] += closed[1]
    return day


# ---------------------------------------------------------------- the rules for an entry
# each takes the case (one entry and all it is judged against) and says what is wrong, or None

def rule_blocked(case):
    if case["pair"] in [pair.upper() for pair in case["limits"]["blocked"]]:
        return "%s is on your blocked list" % case["pair"]


def rule_trading(case):
    if case["info"]["status"] != "TRADING":
        return "Binance has %s as %s, not TRADING" % (case["pair"], case["info"]["status"])


def rule_opoco(case):
    if not case["info"]["opo_allowed"]:
        return "Binance does not take an entry with attached exits (OPOCO) on %s" % case["pair"]


def rule_quiet_hours(case):
    minute = minute_of_day(case["now"])
    before, after = case["limits"]["no_entries_before"], case["limits"]["no_entries_after"]
    if before is not None and minute < before:
        return "no new entries before %02d:%02d UTC (it is %02d:%02d)" % (divmod(before, 60) + divmod(minute, 60))
    if after is not None and minute >= after:
        return "no new entries from %02d:%02d UTC (it is %02d:%02d)" % (divmod(after, 60) + divmod(minute, 60))


def rule_trades(case):
    if case["day"]["trades"] >= case["limits"]["max_trades_per_day"]:
        return "%d entries today already, and max_trades_per_day is %d" % (
            case["day"]["trades"], case["limits"]["max_trades_per_day"])


def rule_orders(case):
    if case["day"]["orders"] >= case["limits"]["max_orders_per_day"]:
        return "%d orders today already, and max_orders_per_day is %d" % (
            case["day"]["orders"], case["limits"]["max_orders_per_day"])


def is_fresh(case):
    return abs(case["now"] - case["price_ms"]) <= FRESH_MS


def rule_price(case):
    if not is_fresh(case):
        return "the last price is from %s, more than 15 minutes from the moment checked, %s" % (
            iso(case["price_ms"]), iso(case["now"]))


def rule_exits(case):
    order, last = case["order"], case["last"]
    if not is_fresh(case):
        return None  # the price rule says it
    if not order["stop"] < last < order["take_profit"]:
        return "the last price %s is not between the stop %s and the take-profit %s: make a new plan" % (
            plain(last), plain(order["stop"]), plain(order["take_profit"]))
    # Binance measures from its 5-minute average, which is not read here: the last price stands in for it
    times = venue_number(case, "PERCENT_PRICE_BY_SIDE", "askMultiplierUp")
    if times is not None and order["take_profit"] > last * times:
        return "the take-profit %s is over %s times the last price %s, outside Binance's price band" % (
            plain(order["take_profit"]), plain(times), plain(last))


def venue_number(case, filter_type, field):
    """One number out of the Pair's raw filters, or None when Binance sets no such filter."""
    found = case["info"]["venue_filters"].get(filter_type)
    if found is None:
        return None
    return read_number(found.get(field), "%s: Binance's %s %s" % (case["pair"], filter_type, field))


def rule_open_orders(case):
    lists = case["account"]["lists"].count(case["pair"])
    # an open position has two exits waiting, one of them a stop; a new Order List adds three orders
    for filter_type, field, needs, what in (("MAX_NUM_ORDERS", "maxNumOrders", 2 * lists + 3, "open orders"),
                                            ("MAX_NUM_ALGO_ORDERS", "maxNumAlgoOrders", lists + 1, "open stops"),
                                            ("MAX_NUM_ORDER_LISTS", "maxNumOrderLists", lists + 1, "order lists")):
        most = venue_number(case, filter_type, field)
        if most is not None and needs > most:
            return "%s would have %d %s, and Binance allows %s" % (case["pair"], needs, what, plain(most))


def rule_net_risk(case):
    cap = case["limits"]["max_loss_per_trade_usdt"]
    if case["trade"]["net_risk"] > cap:
        return "%s USDT if the stop is hit, over your max_loss_per_trade_usdt %s" % (
            usdt_shown(case["trade"]["net_risk"]), usdt_shown(cap))


def rule_committed_risk(case):
    day, cap = case["day"], case["limits"]["max_daily_loss_usdt"]
    if day["unmeasured"]:
        return day["unmeasured"]
    if day["committed"] + case["trade"]["net_risk"] > cap:
        return "%s USDT committed today plus %s for this one is over your max_daily_loss_usdt %s" % (
            usdt_shown(day["committed"]), usdt_shown(case["trade"]["net_risk"]), usdt_shown(cap))


def rule_reward_to_risk(case):
    least = case["limits"]["min_reward_risk"]
    if case["trade"]["reward_risk"] < least:
        return "%s after fees and slippage, under your min_reward_risk %s" % (
            ratio_string(case["trade"]["reward_risk"]), plain(least))


def rule_minimums(case):
    if case["trade"]["failures"]:
        return "Binance would refuse it (%s)" % "; ".join(FAILURES[code] for code in case["trade"]["failures"])


def rule_order_size(case):
    cost, limits = case["trade"]["cost"], case["limits"]
    if cost < limits["min_order_usdt"]:
        return "%s USDT, under your min_order_usdt %s" % (usdt_shown(cost), usdt_shown(limits["min_order_usdt"]))
    if cost > limits["max_order_usdt"]:
        return "%s USDT, over your max_order_usdt %s" % (usdt_shown(cost), usdt_shown(limits["max_order_usdt"]))


def rule_position(case):
    limits, held = case["limits"], case["account"]["held"].get(case["pair"], Decimal(0))
    most = limits["budget"] * limits["max_position_pct"] / 100
    if held + case["trade"]["cost"] > most:
        return "%s USDT held of %s plus %s is over %s%% of the budget, %s" % (
            usdt_shown(held), case["pair"], usdt_shown(case["trade"]["cost"]), plain(limits["max_position_pct"]),
            usdt_shown(most))


def available(case):
    """What is left to spend: the budget less open positions, or the cash when that is less."""
    account = case["account"]
    left = case["limits"]["budget"] - sum(account["held"].values())
    return left if account["cash"] is None else min(left, account["cash"])


def rule_cash(case):
    if case["trade"]["cost"] > available(case):
        return "it costs %s USDT and %s is available; Spot is paid for in full" % (
            usdt_shown(case["trade"]["cost"]), usdt_shown(available(case)))


def rule_buffer(case):
    left = available(case) - case["trade"]["cost"]
    buffer = case["limits"]["budget"] * case["limits"]["cash_buffer_pct"] / 100
    if left < buffer:
        return "it would leave %s USDT, under the %s you keep back (cash_buffer_pct %s)" % (
            usdt_shown(left), usdt_shown(buffer), plain(case["limits"]["cash_buffer_pct"]))


ORDER_RULES = (("blocked", rule_blocked), ("trading", rule_trading), ("opoco", rule_opoco),
               ("quiet hours", rule_quiet_hours), ("trades", rule_trades), ("orders", rule_orders),
               ("price", rule_price), ("exits", rule_exits), ("open orders", rule_open_orders))
# these need the trade's figures, which exist only when every price and quantity is on the grid
FIGURE_RULES = (("net risk", rule_net_risk), ("committed risk", rule_committed_risk),
                ("reward-to-risk", rule_reward_to_risk), ("minimums", rule_minimums), ("order size", rule_order_size),
                ("position", rule_position), ("cash", rule_cash), ("buffer", rule_buffer))


# ---------------------------------------------------------------- the check

def check_entry(result, case, on_grid):
    order, limits = case["order"], case["limits"]
    rules = ORDER_RULES
    if on_grid:
        trade = assess(order["entry"], order["stop"], order["take_profit"], order["qty"], case["info"]["filters"],
                       {name: limits[name] for name in COSTS})
        case["trade"] = trade
        result.update(net_risk=usdt_string(trade["net_risk"]), cost=usdt_string(trade["cost"]),
                      reward_risk=ratio_string(trade["reward_risk"]))
        rules += FIGURE_RULES
    for name, rule in rules:
        said = rule(case)
        if said:
            result["reasons"].append("%s: %s" % (name, said))
    if is_fresh(case) and case["last"] > order["entry"]:
        result["warnings"].append("the last price %s is above the buy limit %s: all or nothing, it would not fill now"
                                  % (plain(case["last"]), plain(order["entry"])))
    if not result["reasons"]:   # the next Proposal is checked as if this one had been placed
        day, account, pair, cost = case["day"], case["account"], case["pair"], case["trade"]["cost"]
        day["trades"] += 1
        day["orders"] += 1
        day["committed"] += case["trade"]["net_risk"]
        account["held"][pair] = account["held"].get(pair, Decimal(0)) + cost
        account["lists"].append(pair)
        if account["cash"] is not None:
            account["cash"] -= cost


def check_flatten(result, order, account, day):
    """A Flatten may only close what is held, and cancel the exits that belong to it."""
    pair, list_id = order["pair"], order["cancel_order_list_id"]
    of_pair = [position for position in account["positions"] if position["pair"] == pair]
    matching = [position for position in of_pair if position["list_id"] == list_id]
    if not of_pair:
        result["reasons"].append("holding: no open %s position is recorded" % pair)
    elif not matching:
        result["reasons"].append("order list: it cancels %s, but the exits recorded for %s are %s" % (
            json.dumps(list_id), pair, ", ".join(json.dumps(position["list_id"]) for position in of_pair)))
    else:
        held = sum(position["qty"] for position in matching)
        if order["qty"] > held:
            result["reasons"].append("holding: it sells %s and only %s is held" % (plain(order["qty"]), plain(held)))
    if not result["reasons"]:
        day["orders"] += 1
        left = order["qty"]
        for position in matching:
            sold = min(left, position["qty"])
            position["qty"] -= sold
            left -= sold


def check_all(proposals, market, limits, cash, positions, day, now):
    """One result for each Proposal, in order. "day" and the account move on with each PASS."""
    account = {"cash": cash, "positions": positions, "held": {},
               "lists": [position["pair"] for position in positions if position["list_id"] is not None]}
    for position in positions:
        account["held"][position["pair"]] = account["held"].get(position["pair"], Decimal(0)) + position["cost"]
    results, seen = [], {}
    for index, (proposal, order, refusal) in enumerate(proposals, 1):
        result = {"index": index, "kind": None, "symbol": None, "verdict": None, "fingerprint": None, "net_risk": None,
                  "reasons": [], "warnings": []}
        results.append(result)
        if order is None:
            result["reasons"].append("form: %s" % refusal)
        else:
            result.update(kind=order["kind"], symbol=order["pair"], fingerprint=order["fingerprint"])
            try:
                check_one(result, proposal, order, market, limits, account, day, now, seen)
            except (RiskError, BlockError) as e:   # a number too large to compute with, or a filter it can't read
                result["reasons"].append("form: %s" % e)
        result["verdict"] = "BLOCK" if result["reasons"] else "PASS"
    return results


def check_one(result, proposal, order, market, limits, account, day, now, seen):
    """Judge one well-formed Proposal, adding what is wrong to its result."""
    if order["fingerprint"] in seen:
        result["reasons"].append("duplicate: the same Proposal as #%d" % seen[order["fingerprint"]])
    seen.setdefault(order["fingerprint"], result["index"])
    if order["kind"] == "entry" and market["no_entries"]:
        result["reasons"].append("unchecked: %s" % market["no_entries"])
        return
    info = market["pairs"][order["pair"]]
    off = off_grid(proposal, info["filters"])
    if off:
        result["reasons"].append("grid: not in exact form for %s's tick %s and step %s: %s" % (
            order["pair"], plain(info["filters"]["tick"]), plain(info["filters"]["step"]), ", ".join(off)))
    if order["kind"] == "entry":
        check_entry(result, {"order": order, "pair": order["pair"], "info": info, "limits": limits, "now": now,
                             "last": market["prices"][order["pair"]], "price_ms": market["price_ms"],
                             "day": day, "account": account}, not off)
    else:
        check_flatten(result, order, account, day)


# ---------------------------------------------------------------- words, and the file

def describe(doc, proposals):
    lines = ["WARNING: " + warning for warning in doc["warnings"]]
    for result, (_, order, _) in zip(doc["results"], proposals):
        lines.append("%-5s #%d %s" % (result["verdict"], result["index"], "Proposal" if order is None else "%s %s, "
                                      "Fingerprint %s" % (order["kind"], order["pair"], order["fingerprint"])))
        if order and order["kind"] == "entry":
            lines.append("        buy %s at %s or lower, stop %s, take-profit %s, Max Hold %d minutes" % (
                decimal_string(order["qty"]), decimal_string(order["entry"]), decimal_string(order["stop"]),
                decimal_string(order["take_profit"]), order["max_hold_minutes"]))
        elif order:
            lines.append("        sell %s at the market, cancel order list %s" % (
                decimal_string(order["qty"]), json.dumps(order["cancel_order_list_id"])))
        if result["net_risk"]:
            lines.append("        Net Risk %s USDT, cost %s USDT, reward-to-risk %s" % (
                usdt_shown(Decimal(result["net_risk"])), usdt_shown(Decimal(result["cost"])), result["reward_risk"]))
        lines.extend("      - " + reason for reason in result["reasons"])
        lines.extend("      ~ " + warning for warning in result["warnings"])
    today = doc["today"]
    lines.append("Trading Day %s before this run: %d trades, %d orders, Committed Risk %s USDT." % (
        doc["date"], today["trades"], today["orders"], usdt_shown(Decimal(today["committed_risk"]))))
    lines.append("Closed today: %d, realized %s USDT (reported only, it never blocks)." % (
        today["closed"], usdt_shown(Decimal(today["realized"]))))
    lines.append("%d passed, %d blocked at %s, %s." % (doc["pass"], doc["block"], iso(doc["checked_ms"]),
                                                       "paper" if doc["paper"] else "LIVE, real money"))
    lines.append("A BLOCK does not go to the broker." if doc["block"] else
                 "A PASS is not a yes: /trader-broker asks you for each one.")
    return lines


def write_file(path, text):
    """All of it or none of it, so a failed write never leaves half a verdict."""
    folder = os.path.dirname(path)
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        raise RiskError("can't write %s: %s" % (path, e))


# ---------------------------------------------------------------- command line

def read_proposals(path):
    """[(the Proposal, what read_order says, or None with its refusal)]."""
    orders = read_file(path, "No orders at %s: run /trader-budget first." % path).get("orders")
    if not isinstance(orders, list) or not orders:
        raise RiskError("no orders in %s" % path)
    read = []
    for proposal in orders:
        try:
            read.append((proposal, read_order(proposal), None))
        except BlockError as e:
            read.append((proposal, None, str(e)))
    return read


def pairs_of(proposals, kind):
    return sorted({order["pair"] for _, order, _ in proposals if order and order["kind"] == kind})


def read_for_entries(source, pairs, config, path):
    """(the limits, what Binance says about the Pairs, their last prices)."""
    return read_limits(config, path), fetch_pairs(source, pairs), fetch_prices(source, pairs)


def run(a, source, now, price_ms):
    today = trading_day(now)
    proposals = read_proposals(a.orders)
    config = read_file(a.config)
    paper = config.get("paper", True)
    if type(paper) is not bool:
        raise RiskError("paper in %s must be true or false" % a.config)
    cash, positions = read_portfolio(a.portfolio)
    day = read_day(read_list(read_file(a.state), "orders", a.state), today)
    before = {"trades": day["trades"], "orders": day["orders"], "committed_risk": usdt_string(day["committed"]),
              "closed": day["closed"], "realized": usdt_string(day["realized"])}
    entries, flattens = pairs_of(proposals, "entry"), pairs_of(proposals, "flatten")
    limits, market = None, {"pairs": {}, "prices": {}, "price_ms": price_ms, "no_entries": None}
    if entries:
        try:
            limits, market["pairs"], market["prices"] = read_for_entries(source, entries, config, a.config)
        except (RiskError, BlockError) as e:
            if not flattens:
                raise
            market["no_entries"] = str(e)   # what is wrong for an entry never stops a Flatten
    if set(flattens) - set(market["pairs"]):
        market["pairs"].update(fetch_pairs(source, flattens))
    results = check_all(proposals, market, limits, cash, positions, day, now)
    warnings = [] if paper else ["LIVE: \"paper\" is false, so these Proposals use real money"]
    warnings += ["%s in %s is ignored: a stop is always required and only long Spot is allowed" % (key, a.config)
                 for key, value in HARD_CODED.items() if config.get(key, value) is not value]
    doc = {"created_by": "trader-risk", "checked_ms": now, "date": today, "source": "binance"}
    if a.offline:
        doc["offline"] = os.path.basename(os.path.normpath(a.offline))
    passed = sum(result["verdict"] == "PASS" for result in results)
    doc.update({"orders_file": a.orders, "paper": paper, "pass": passed, "block": len(results) - passed,
                "today": before, "warnings": warnings + day["warnings"], "results": results})
    text = json.dumps(doc, indent=2)
    looking_back = not a.offline and now != price_ms   # a PASS as of an earlier moment could get past quiet hours
    if not a.no_write and not looking_back:
        write_file(a.out, text)
    if a.json:
        print(text)
    else:
        lines = describe(doc, proposals)
        if looking_back:
            lines.append("Not recorded: a live check with --now only looks back.")
        print("\n".join(lines).encode("ascii", "backslashreplace").decode("ascii"))   # any terminal can show it
    return 1 if doc["block"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Risk Manager (trader-risk): PASS or BLOCK each Proposal.")
    ap.add_argument("--orders", default="trader/orders.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json", help="your cash and open positions, if it exists")
    ap.add_argument("--state", default="trader/state/broker.json", help="the broker's log, if it exists")
    ap.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
    ap.add_argument("--now", help='as of this past moment: "2026-12-22 15:42Z" or "2026-12-22 10:42 NY"')
    ap.add_argument("--out", default="trader/state/risk.json", help="where the verdicts are recorded")
    ap.add_argument("--no-write", action="store_true", help="do not record the verdicts")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.offline and a.now is None:
            raise RiskError("--offline needs --now")
        clock = None if a.offline else now_ms()
        now = clock if a.now is None else parse_moment(a.now)
        if clock is not None and now > clock:
            raise RiskError("--now is in the future")
        # Binance's last price carries no time: live it is from the real clock's moment, offline from --now
        return run(a, FixtureSource(a.offline) if a.offline else HttpSource(), now, now if a.offline else clock)
    except (RiskError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
