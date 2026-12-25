#!/usr/bin/env python3
"""The Order Gate and paper fills for trader-broker. Standard library only.

An Order List or a Flatten is placed only after three Locks:

  Lock 1   trader-risk passed this exact Proposal today, matched by its Fingerprint
  Lock 2   you said yes to this one Proposal, recorded word for word
  Lock 3   Claude's own approval prompt for the place_order_list tool, which "ticket.py mcp" serves

    python3 ticket.py show                             # every ticket, READY or not
    python3 ticket.py show --index 1 --json
    python3 ticket.py approve --index 1 --reply "yes"  # Lock 2: refuses "ok", "sure", "yes to all"
    python3 ticket.py decline --index 1 --reply "no"
    python3 ticket.py result --index 1 --status denied # the prompt was denied, or the order tool failed
    python3 ticket.py flatten --symbol BTCUSDT         # writes the Flatten that closes a position early
    python3 ticket.py catch-up                         # records paper stops and take-profits hit since
    python3 ticket.py log                              # today's decisions, fills and results
    python3 ticket.py mcp                              # the paper order tool, started by Claude, not by hand

No command places an order. Only the place_order_list tool does, so Claude's prompt always comes first.

Paper fills follow the Fill Rules: the buy fills whole at the ask or not at all; the stop fills when a bar's
low reaches it, the take-profit only when a bar's high goes past it, and the stop when a bar does both.
Every command that reads paper state first walks each open position again from its entry fill, so an exit is
recorded at the bar it filled in, however long you were away.

It keeps trader/portfolio.json (the cash, and the net quantity held) and trader/state/broker.json (append
only). Days are UTC. Live trading is refused until Binance's official MCP server is confirmed to take this
Order List.

    python3 ticket.py show --offline DIR --now "2026-12-22 15:42Z"   # recorded answers, as of that moment
"""

import argparse
import json
import os
import re
import sys
import time
from decimal import ROUND_FLOOR

try:
    import fcntl
except ImportError:   # Windows
    fcntl = None
    import msvcrt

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


# --- shared: closed-bars ---
BAR_MS = {"5m": 300_000, "1d": 86_400_000}  # a bar's length, by Binance's interval name
SLOTS_PER_DAY = 288                         # 5-minute slots in a Trading Day


def _read_bar(row, length):
    """One checked kline row -> a bar, or BlockError naming its open time."""
    if not isinstance(row, list) or not row or type(row[0]) is not int:
        raise BlockError("not a Binance kline: %.80r" % (row,))
    open_ms = row[0]
    where = "the kline at %s" % iso(open_ms)
    if len(row) < 8:
        raise BlockError("%s has only %d fields" % (where, len(row)))
    if open_ms % length or row[6] != open_ms + length - 1:
        raise BlockError("%s is not one whole bar of the interval asked for" % where)
    try:
        o, h, l, c, v, v_usdt = (parse_decimal(row[i]) for i in (1, 2, 3, 4, 5, 7))
    except BlockError as e:
        raise BlockError("%s: %s" % (where, e))
    if min(o, h, l, c) <= 0 or min(v, v_usdt) < 0 or h < max(o, c) or l > min(o, c):
        raise BlockError("%s has prices or volumes that cannot be" % where)
    return {"open_ms": open_ms, "o": o, "h": h, "l": l, "c": c, "v": v, "v_usdt": v_usdt,
            "day": trading_day(open_ms), "slot": minute_of_day(open_ms) * 60_000 // length}


def _read_bars(klines, interval):
    if interval not in BAR_MS:
        raise BlockError("no such bar interval: %r (5m or 1d)" % (interval,))
    return [_read_bar(row, BAR_MS[interval]) for row in klines]


def closed_bars(klines, interval, now_ms):
    """Binance kline rows -> the bars that had closed at now_ms, oldest first. A gap stays a gap."""
    bars = {}
    for bar in _read_bars(klines, interval):
        if bar["open_ms"] + BAR_MS[interval] > now_ms:
            continue
        if bars.setdefault(bar["open_ms"], bar) != bar:
            raise BlockError("two different klines at %s" % iso(bar["open_ms"]))
    return [bars[open_ms] for open_ms in sorted(bars)]


def forming_bar(klines, interval, now_ms):
    """The bar still open at now_ms, or None. For display only: no rule reads it."""
    for bar in _read_bars(klines, interval):
        if bar["open_ms"] <= now_ms < bar["open_ms"] + BAR_MS[interval]:
            return bar
    return None
# --- end shared: closed-bars ---


# --- shared: fill-rules ---
def _fill_rates(costs):
    """The three percentages a fill pays, as fractions."""
    rates = []
    for name in ("taker_fee_pct", "maker_fee_pct", "slippage_pct"):
        try:
            pct = parse_decimal(costs.get(name))
        except BlockError as e:
            raise BlockError("%s: %s" % (name, e))
        if not 0 <= pct < 100:
            raise BlockError("%s must be at least 0 and below 100, not %s" % (name, decimal_string(pct)))
        rates.append(pct / 100)
    return rates


def _exit(position, outcome, price, slippage, fee, at_ms):
    """The exit legs' whole quantity sold at price, less slippage, less the fee taken in USDT."""
    slipped = position["exit_qty"] * price * slippage
    gross = position["exit_qty"] * price - slipped
    paid = gross * fee
    return {"outcome": outcome, "exit_ms": at_ms, "exit_price": price * (1 - slippage), "proceeds": gross - paid,
            "exit_fee": paid, "exit_slippage": slipped, "pnl": gross - paid - position["cost"], "bars_read": 0,
            "last_ms": None, "last_close": None}


def enter(limit, qty, stop, take_profit, fill_ms, filters, costs, book=None):
    """The all-or-nothing buy: a position, or None when the best ask is above the limit. With no book, or a best
    ask too thin for the order, it fills at the limit, the worst price it accepts."""
    for name, price in (("entry limit", limit), ("stop", stop), ("take-profit", take_profit)):
        if not is_aligned(parse_decimal(price), filters["tick"]):
            raise BlockError("the %s %s is not on the tick %s"
                             % (name, decimal_string(price), decimal_string(filters["tick"])))
    if not 0 < stop < limit < take_profit:
        raise BlockError("a long trade needs 0 < stop < entry limit < take-profit, not stop %s, limit %s, take-profit %s"
                         % tuple(decimal_string(price) for price in (stop, limit, take_profit)))
    if parse_decimal(qty) <= 0 or not is_aligned(qty, filters["step"]):
        raise BlockError("the quantity %s is not above zero on the step %s"
                         % (decimal_string(qty), decimal_string(filters["step"])))
    taker = _fill_rates(costs)[0]
    price = limit
    if book is not None:
        if not 0 < book["ask"] <= limit:   # an ask of 0 is Binance's way to say nobody is selling
            return None
        if book["ask_qty"] >= qty:
            price = book["ask"]
    exit_qty = floor_qty(qty * (1 - taker), filters["step"])
    return {"fill_ms": fill_ms, "entry_price": price, "qty": qty, "exit_qty": exit_qty, "cost": qty * price,
            "entry_fee": (qty - exit_qty) * price, "stop": stop, "take_profit": take_profit, "costs": dict(costs)}


def walk(position, bars):
    """The position over 5-minute bars, oldest first, up to the bar it exits in. When a bar could have filled
    either exit, the stop fills. A missing bar has no prices, so nothing fills in it."""
    taker, maker, slippage = _fill_rates(position["costs"])
    fill_ms, stop, take_profit, length = position["fill_ms"], position["stop"], position["take_profit"], BAR_MS["5m"]
    before, read, last = None, 0, None
    result = None
    for bar in bars:
        open_ms = bar["open_ms"]
        if open_ms % length or (before is not None and open_ms <= before):
            raise BlockError("the bar at %s is off the 5-minute grid or out of order" % iso(open_ms))
        before = open_ms
        if open_ms + length <= fill_ms:
            continue
        read, last = read + 1, bar
        own = open_ms < fill_ms   # the entry's own bar: its open and its high may have come before the fill
        if bar["l"] <= stop:
            result = _exit(position, "stop", stop if own else min(stop, bar["o"]), slippage, taker, open_ms)
        elif bar["h"] > take_profit and not own:
            result = _exit(position, "take_profit", take_profit, 0, maker, open_ms)
        if result:
            break
    if result is None:
        result = dict.fromkeys(("exit_ms", "exit_price", "proceeds", "exit_fee", "exit_slippage", "pnl"))
        result["outcome"] = "open"
    result.update(bars_read=read, last_ms=last and last["open_ms"], last_close=last and last["c"])
    return result


def market_exit(position, price, at_ms):
    """The position sold at once at a reference price, less slippage and the taker fee."""
    if parse_decimal(price) <= 0:
        raise BlockError("a market sell needs a price above zero, not %s" % decimal_string(price))
    taker, _, slippage = _fill_rates(position["costs"])
    return _exit(position, "market", price, slippage, taker, at_ms)
# --- end shared: fill-rules ---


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


DEFAULTS = {"taker_fee_pct": Decimal("0.10"), "maker_fee_pct": Decimal("0.10"), "slippage_pct": Decimal("0.05"),
            "entry_buffer_pct": Decimal("0.05")}
LIVE = ("live trading is off: Binance's official MCP server is not confirmed to take this Order List yet. "
        "Set \"paper\" back to true in %s")
TOOL = "place_order_list"
NEVER_ALWAYS = "Never set this tool to \"Always allow\": its prompt is the third Lock."
ASKS_AGAIN = {"entry": ("expired",), "flatten": ("declined", "denied", "failed")}   # what may be approved again today
OUTCOMES = {"stop": "stop filled", "take_profit": "take-profit filled", "market": "sold at the market"}

YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later",
               "hold", "unless", "if", "never"}
# the only other words a yes may hold, besides this order's own names and figures: a word not known here could
# name another Coin or set a condition
PLAIN_WORDS = set("""yes y i a an the this that it one order trade list please now go ahead do place approve approved
                  confirm confirmed at or lower under for of with and to max hold minutes net risk take profit limit
                  market usdt thanks thank you""".split())
SIDE_WORDS = {"entry": {"buy", "enter"}, "flatten": {"sell", "flatten", "close", "exit", "position"}}


class TicketError(Exception):
    pass


# ---------------------------------------------------------------- the files

def read_file(path, read=load_json):
    """A JSON file under trader/ -> a dict, or None when it does not exist."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = read(fh.read())
    except (OSError, ValueError, BlockError) as e:
        raise TicketError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise TicketError("can't read %s: it is not a JSON object" % path)
    return doc


def read_list(doc, key, path):
    rows = doc.setdefault(key, [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise TicketError("can't read %s: %s is not a list of JSON objects" % (path, key))
    return rows


def stored_number(doc, key, where):
    """A Decimal String out of a trader/ file, never a bare JSON number."""
    if not isinstance(doc.get(key), str):
        raise TicketError("can't read %s: %s is %r, not a number in quotes" % (where, key, doc.get(key)))
    try:
        return parse_decimal(doc[key])
    except BlockError as e:
        raise TicketError("can't read %s: %s: %s" % (where, key, e))


def write_file(path, doc):
    """All of it or none of it."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=2) + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        raise TicketError("can't write %s: %s" % (path, e))


def lock_file(path, tries=300):
    """The open file, locked until it is closed (or the program ends), so two runs never work at once."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fh = open(path, "a+")
    except OSError as e:
        raise TicketError("can't write %s: %s" % (path, e))
    while True:
        try:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return fh
        except OSError:
            tries -= 1
            if tries <= 0:
                fh.close()
                raise TicketError("another ticket.py is still working in this folder: try again in a moment")
            time.sleep(0.1)


# ---------------------------------------------------------------- a paper position in the portfolio

FILL_NUMBERS = ("entry_price", "qty", "exit_qty", "cost", "entry_fee", "stop", "take_profit")


def fill_doc(position):
    """The Fill Rules' position as it is stored: exact Decimal Strings, with the costs it was entered with."""
    doc = {"fill_ms": position["fill_ms"]}
    doc.update((name, decimal_string(position[name])) for name in FILL_NUMBERS)
    doc["costs"] = {name: decimal_string(value) for name, value in position["costs"].items()}
    return doc


def read_fill(row, path):
    """The position in one row of the portfolio, as the Fill Rules take it."""
    where, fill = "%s (%s)" % (path, row["symbol"]), row.get("fill")
    if not isinstance(fill, dict) or type(fill.get("fill_ms")) is not int or not isinstance(fill.get("costs"), dict):
        raise TicketError("can't read %s: the position has no entry fill to work from" % where)
    position = {"fill_ms": fill["fill_ms"]}
    position.update((name, stored_number(fill, name, where)) for name in FILL_NUMBERS)
    position["costs"] = {name: stored_number(fill["costs"], name, where) for name in fill["costs"]}
    return position


class Desk(object):
    """The trader/ folder at one moment, held by one run at a time ("with"). Opening it catches paper up, so
    nothing reads stale state; "news" says what that found."""

    def __init__(self, folder, source, now, offline=None):
        if not os.path.isdir(folder):
            raise TicketError("no folder at %s: run this from your project, or pass --folder" % folder)
        self.now, self.today, self.offline, self.source = now, trading_day(now), offline, source
        self.orders_path = os.path.join(folder, "orders.json")
        self.config_path = os.path.join(folder, "config.json")
        self.risk_path = os.path.join(folder, "state", "risk.json")
        self.log_path = os.path.join(folder, "state", "broker.json")
        self.portfolio_path = os.path.join(folder, "portfolio.json")
        self.pending_path = os.path.join(folder, "state", "broker.pending.json")
        self.held = lock_file(os.path.join(folder, "state", "broker.lock"))
        try:
            self.finish_save()
            self.read_folder()
            self.news = self.catch_up()
        except BaseException:
            self.held.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.held.close()

    def read_folder(self):
        self.config = read_file(self.config_path) or {}
        self.paper = self.config.get("paper", True)
        if type(self.paper) is not bool:
            raise TicketError("paper in %s must be true or false" % self.config_path)
        # these two are written back, so a bare number in an old record stays as it was; no figure is read from one
        self.log = read_file(self.log_path, json.loads) or {}
        self.records = read_list(self.log, "orders", self.log_path)
        self.portfolio = read_file(self.portfolio_path, json.loads)
        self.positions = []
        if self.portfolio is not None:
            stored_number(self.portfolio, "cash", self.portfolio_path)
            self.positions = read_list(self.portfolio, "positions", self.portfolio_path)
        for row in self.positions:
            list_id = row.get("order_list_id", "missing")
            if not isinstance(row.get("symbol"), str) or (
                    list_id is not None and (type(list_id) is not int or list_id < 0)):
                raise TicketError("can't read %s: a position needs a symbol, and an order_list_id that is a whole "
                                  "number or null" % self.portfolio_path)

    def need_paper(self):
        if not self.paper:
            raise TicketError(LIVE % self.config_path)

    def number(self, key):
        """A config number, or its default."""
        try:
            return parse_decimal(self.config.get(key, DEFAULTS.get(key)))
        except BlockError as e:
            raise TicketError("%s in %s: %s" % (key, self.config_path, e))

    # ------------------------------------------------------------ the log and the portfolio

    def record(self, status, **fields):
        self.records.append(dict({"at_ms": self.now, "status": status, "paper": True}, **fields))

    def latest(self, fingerprint):
        """Today's newest record for this Fingerprint, or None."""
        for record in reversed(self.records):
            if record.get("fingerprint") == fingerprint and day_of(record) == self.today:
                return record
        return None

    def save(self):
        """The log and the portfolio together: once the pending file is there, an interrupted run is finished by
        the next one, so they never disagree."""
        write_file(self.pending_path, {"log": self.log, "portfolio": self.portfolio})
        self.finish_save()

    def finish_save(self):
        pending = read_file(self.pending_path, json.loads)
        if pending is None:
            return
        for path, doc in ((self.log_path, pending.get("log")), (self.portfolio_path, pending.get("portfolio"))):
            if doc is not None:
                write_file(path, doc)
        try:
            os.remove(self.pending_path)
        except OSError as e:
            raise TicketError("can't remove %s: %s" % (self.pending_path, e))

    def open_portfolio(self):
        """The first paper trade starts the portfolio from the budget."""
        if self.portfolio is None:
            if self.config.get("budget") is None:
                raise TicketError("no %s, and no \"budget\" in %s to start it from"
                                  % (self.portfolio_path, self.config_path))
            self.portfolio = {"cash": usdt_string(self.number("budget")), "positions": self.positions}

    def cash(self):
        return stored_number(self.portfolio, "cash", self.portfolio_path)

    def next_list_id(self):
        """Paper's own order list ids: never one that was used before."""
        used = [row.get("order_list_id") for row in self.records + self.positions]
        return max([0] + [list_id for list_id in used if type(list_id) is int]) + 1

    def close(self, row, position, result):
        """Take a position off the portfolio and record its result. Coin too small to sell stays on record."""
        left = stored_number(row, "qty", self.portfolio_path) - position["exit_qty"]
        self.positions[:] = [other for other in self.positions if other is not row]
        self.portfolio["cash"] = usdt_string(self.cash() + result["proceeds"])
        if left > 0:
            dust = self.portfolio.setdefault("dust", {})
            kept = stored_number(dust, row["symbol"], self.portfolio_path) if row["symbol"] in dust else 0
            dust[row["symbol"]] = decimal_string(left + kept)
        self.record("closed", symbol=row["symbol"], order_list_id=row["order_list_id"], outcome=result["outcome"],
                    exit_ms=result["exit_ms"], qty=decimal_string(position["exit_qty"]),
                    exit_price=decimal_string(result["exit_price"]),
                    **{name: usdt_string(result[name]) for name in ("proceeds", "exit_fee", "exit_slippage", "pnl")})
        return "%s order list %s: %s at %s, %s, net result %s USDT" % (
            row["symbol"], json.dumps(row["order_list_id"]), OUTCOMES[result["outcome"]],
            decimal_string(result["exit_price"].normalize()),
            iso(result["exit_ms"]) if result["outcome"] == "market" else "in the bar of " + iso(result["exit_ms"]),
            usdt_shown(result["pnl"]))

    def catch_up(self):
        """Walk every open paper position again from its entry fill, and record the exits that filled."""
        length, exits = BAR_MS["5m"], []
        for row in self.positions:
            if row["order_list_id"] is None:
                continue   # its exit legs are gone, so nothing can fill
            position = read_fill(row, self.portfolio_path)
            first = position["fill_ms"] // length * length
            if first + length > self.now:
                continue   # no bar has closed since the fill
            klines = fetch_klines(self.source, row["symbol"], "5m", first, self.now)
            result = walk(position, closed_bars(klines, "5m", self.now))
            if result["outcome"] != "open":
                exits.append((result["exit_ms"], row["order_list_id"], row, position, result))
        exits.sort(key=lambda found: found[:2])
        news = [self.close(*found[2:]) for found in exits]
        if news:
            self.save()
        return news

    # ------------------------------------------------------------ a Flatten's position

    def matching(self, pair, list_id):
        """The open positions a Flatten closes: its Pair's, with the order list it cancels."""
        return [row for row in self.positions if row["symbol"] == pair and row["order_list_id"] == list_id]

    def sellable(self, rows):
        return sum(read_fill(row, self.portfolio_path)["exit_qty"] for row in rows)

    def flatten_refusal(self, order):
        """Why this Flatten does not close a position held now, or None."""
        rows = self.matching(order["pair"], order["cancel_order_list_id"])
        if not rows:
            return "no open %s position has order list %s: it may have closed already" % (
                order["pair"], json.dumps(order["cancel_order_list_id"]))
        held = self.sellable(rows)
        if order["qty"] != held:
            return "it sells %s, and a Flatten sells all that can be sold, %s" % (
                decimal_string(order["qty"]), decimal_string(held))
        return None


def day_of(record):
    """The Trading Day a record was made on, or None for an equities one."""
    return trading_day(record["at_ms"]) if type(record.get("at_ms")) is int else None


# ---------------------------------------------------------------- the Order Gate

def lock_1(desk, order, retried=None):
    """(today's PASS for this Fingerprint, None), or (None, why there is none)."""
    risk = read_file(desk.risk_path)
    if risk is None:
        return None, "trader-risk has not checked it"
    if risk.get("date") != desk.today:
        return None, "the risk check is from %s, not today (UTC): run trader-risk again" % risk.get("date")
    if bool(risk.get("offline")) != bool(desk.offline):
        return None, "the risk check and this run do not both read recorded answers: run trader-risk again"
    for result in read_list(risk, "results", desk.risk_path):
        if result.get("fingerprint") == order["fingerprint"]:
            break
    else:
        return None, "this exact Proposal is not in the last risk check (it changed, or is new): run trader-risk again"
    if result.get("verdict") != "PASS":
        reasons = result.get("reasons")
        return None, "BLOCKED by trader-risk: " + "; ".join(map(str, reasons if isinstance(reasons, list) else []))
    if order["kind"] == "entry":
        try:
            stored_number(result, "net_risk", desk.risk_path)
        except TicketError:
            return None, "its risk PASS carries no Net Risk: run trader-risk again"
    checked = risk.get("checked_ms")
    if retried and (type(checked) is not int or checked <= retried["at_ms"]):
        return None, "it %s at %s, and the risk check is older: run trader-risk again" % (
            "expired unfilled" if retried["status"] == "expired" else "was " + retried["status"], iso(retried["at_ms"]))
    return result, None


def gate(desk, order):
    """(ready for a yes, what the ticket says, the PASS)."""
    if not desk.paper:
        return False, "NOT READY: " + LIVE % desk.config_path, None
    last = desk.latest(order["fingerprint"])
    if last and last["status"] == "approved":
        return False, "APPROVED by you at %s: waiting for %s and Claude's prompt" % (iso(last["at_ms"]), TOOL), None
    if last and last["status"] not in ASKS_AGAIN[order["kind"]]:
        return False, "DONE: %s at %s" % (last["status"], iso(last["at_ms"])), None
    passed, why = lock_1(desk, order, last)
    if passed is None:
        return False, why if why.startswith("BLOCKED") else "NOT READY: " + why, None
    if order["kind"] == "flatten":
        why = desk.flatten_refusal(order)
        if why:
            return False, "NOT READY: " + why, None
    return True, "READY: trader-risk PASS, waiting for your yes", passed


def coin(pair):
    return pair[:-len("USDT")]


def parse_yes(reply, order, net_risk=None):
    """Is this reply an explicit yes for THIS one Proposal? Returns (ok, why not)."""
    raw = (reply or "").strip().replace("\u2019", "'")
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it"
    own = {order["pair"], coin(order["pair"])}
    names = {name.lower() for name in own} | PLAIN_WORDS | SIDE_WORDS[order["kind"]]
    unknown = [word for word in re.findall(r"[^\W_]*[^\W\d_][^\W_]*", raw.lower()) if word not in names]
    if unknown:
        return False, "\"%s\" is not part of a plain yes for this %s order" % (unknown[0], order["pair"])
    figures = [order[name] for name in ("qty", "entry", "stop", "take_profit") if name in order]
    if net_risk is not None:
        figures.append(parse_decimal(usdt_shown(net_risk)))
    amounts = re.sub(r"\b(%s)\b" % "|".join(own), " ", raw.upper())
    for said in re.findall(r"\d[\d,]*(?:\.\d+)?", amounts):
        if parse_decimal(said.replace(",", "")) not in figures:
            return False, "the reply says %s, and no figure on this ticket is that" % said
    return True, None


# ---------------------------------------------------------------- the ticket

def names_of(order):
    """What a log record says about its order."""
    return {name: order[key] for name, key in (("kind", "kind"), ("symbol", "pair"), ("fingerprint", "fingerprint"))}


def tool_input(proposal):
    """Exactly what the order tool is called with: all the Fingerprint covers, and none of the notes."""
    return {name: value for name, value in proposal.items() if name not in ("why", "plan")}


def plain(order):
    if order["kind"] == "entry":
        return "buy %s %s at %s or lower, stop %s, take-profit %s" % (
            decimal_string(order["qty"]), order["pair"], decimal_string(order["entry"]),
            decimal_string(order["stop"]), decimal_string(order["take_profit"]))
    return "Flatten: cancel order list %s and sell %s %s at the market" % (
        json.dumps(order["cancel_order_list_id"]), decimal_string(order["qty"]), order["pair"])


def legs(order, passed):
    """The ticket's legs in plain words, one a line."""
    if order["kind"] == "flatten":
        exits = order["cancel_order_list_id"]
        return ["cancel the stop and take-profit of order list %d" % exits if exits is not None else
                "no exit legs are left to cancel",
                "sell %s %s at the market" % (decimal_string(order["qty"]), order["pair"])]
    said = ["buy %s %s at %s or lower, all or nothing" % (
                decimal_string(order["qty"]), order["pair"], decimal_string(order["entry"])),
            "take-profit: sell at %s" % decimal_string(order["take_profit"]),
            "stop: sell at the market if the price falls to %s" % decimal_string(order["stop"]),
            "Max Hold %d minutes: an alert rings then, and nothing is sold without your yes" % order["max_hold_minutes"]]
    if passed:
        said.append("Net Risk %s USDT if the stop is hit, fees and slippage counted (a gap can lose more)"
                    % usdt_shown(parse_decimal(passed["net_risk"])))
    return said


def ticket(desk, proposal, index):
    """One ticket as a dict: what show prints, and what --json gives."""
    try:
        order = read_order(proposal)
    except BlockError as e:
        return {"index": index, "ready": False, "status": "NOT READY: %s" % e, "paper": desk.paper}
    ready, status, passed = gate(desk, order)
    if passed is None and order["kind"] == "entry":
        passed, _ = lock_1(desk, order)   # a ticket already decided on still shows its Net Risk
    return {"index": index, "ready": ready, "status": status, "paper": desk.paper, "kind": order["kind"],
            "symbol": order["pair"], "fingerprint": order["fingerprint"], "net_risk": (passed or {}).get("net_risk"),
            "legs": legs(order, passed), "why": str(proposal.get("why", "")),
            "notes": (passed or {}).get("warnings") or [], "tool": TOOL, "tool_input": tool_input(proposal)}


def describe(shown, total):
    lines = ["ORDER %d of %d, %s" % (shown["index"], total, "PAPER (simulated fills, no real money)"
                                     if shown["paper"] else "LIVE, real money")]
    if "kind" in shown:
        lines.append("  %s %s, Fingerprint %s" % (shown["kind"], shown["symbol"], shown["fingerprint"]))
        lines.extend("  " + leg for leg in shown["legs"])
        if shown["why"]:
            lines.append("  why: " + shown["why"])
        lines.extend("  note: %s" % note for note in shown["notes"])
    lines.append("  " + shown["status"])
    if shown["ready"]:
        lines.append("  After your yes, Claude calls %s with exactly:" % TOOL)
        lines.extend("    " + line for line in json.dumps(shown["tool_input"], indent=2).splitlines())
        lines.append("  Claude's own prompt then asks you once more. " + NEVER_ALWAYS)
        lines.append("  Reply \"yes\" to place this one order, or \"no\" to skip it.")
    return lines


# ---------------------------------------------------------------- placing, behind Claude's prompt

def place(desk, proposal):
    """What the order tool does once Claude's prompt allowed it (Lock 3): checks the other two Locks, then fills."""
    desk.need_paper()
    order = read_order(proposal)
    yes = desk.latest(order["fingerprint"])
    if yes is None or yes["status"] != "approved":
        raise TicketError("not placed: there is no open yes from today for exactly this order (%s)" % (
            "none recorded" if yes is None else "it is already %s" % yes["status"]))
    passed, why = lock_1(desk, order)
    if passed is None:
        raise TicketError("not placed: " + why)
    known = names_of(order)
    return (place_entry if order["kind"] == "entry" else place_flatten)(desk, order, known, yes)


def fail(desk, known, why):
    """The order was refused after its yes: that uses the yes up."""
    desk.record("failed", note=why, **known)
    desk.save()
    raise TicketError("not placed: " + why)


def place_entry(desk, order, known, yes):
    desk.open_portfolio()
    filters = fetch_pairs(desk.source, [order["pair"]])[order["pair"]]["filters"]
    costs = {name: desk.number(name) for name in DEFAULTS}
    book = fetch_book(desk.source, order["pair"])
    if 0 < book["ask"] <= order["stop"]:
        fail(desk, known, "the price is already at the stop or under it (ask %s): make a new plan"
             % decimal_string(book["ask"].normalize()))
    position = enter(order["entry"], order["qty"], order["stop"], order["take_profit"], desk.now, filters, costs, book)
    if position and position["cost"] > desk.cash():
        fail(desk, known, "it costs %s USDT and the paper cash is %s"
             % (usdt_shown(position["cost"]), usdt_shown(desk.cash())))
    list_id = desk.next_list_id()
    desk.record("placed", order_list_id=list_id, net_risk=yes["net_risk"], **known)
    if position is None:
        desk.record("expired", order_list_id=list_id, **known)
        desk.save()
        return ("PAPER: order list %d expired unfilled, the ask %s was above the limit %s. Nothing was bought. It still "
                "counts as one of today's trades. Trying again needs a new risk check and a new yes."
                % (list_id, decimal_string(book["ask"].normalize()), decimal_string(order["entry"])))
    # what the account holds once the fee is taken out of the Coin, at Binance's 8 places
    held = (order["qty"] * (1 - costs["taker_fee_pct"] / 100)).quantize(Decimal("0.00000001"), rounding=ROUND_FLOOR)
    desk.portfolio["cash"] = usdt_string(desk.cash() - position["cost"])
    desk.positions.append({"symbol": order["pair"], "qty": decimal_string(held), "cost": usdt_string(position["cost"]),
                           "order_list_id": list_id, "max_hold_minutes": order["max_hold_minutes"],
                           "fill": fill_doc(position)})
    desk.record("filled", order_list_id=list_id, qty=decimal_string(order["qty"]),
                price=decimal_string(position["entry_price"].normalize()), cost=usdt_string(position["cost"]), **known)
    desk.save()
    return ("PAPER: order list %d filled, bought %s %s at %s for %s USDT, holding %s after the fee. The stop %s and the "
            "take-profit %s are working. Max Hold ends %s."
            % (list_id, decimal_string(order["qty"]), order["pair"], decimal_string(position["entry_price"].normalize()),
               usdt_shown(position["cost"]), decimal_string(held), decimal_string(order["stop"]),
               decimal_string(order["take_profit"]), iso(desk.now + order["max_hold_minutes"] * 60_000)))


def place_flatten(desk, order, known, yes):
    why = desk.flatten_refusal(order)
    if why:
        raise TicketError("not placed: " + why)
    bid = fetch_book(desk.source, order["pair"])["bid"]
    sold = []
    for row in desk.matching(order["pair"], order["cancel_order_list_id"]):
        position = read_fill(row, desk.portfolio_path)
        sold.append((row, position, market_exit(position, bid, desk.now)))
    desk.record("placed", order_list_id=order["cancel_order_list_id"], **known)
    said = [desk.close(*sale) for sale in sold]
    desk.save()
    return "PAPER: exit legs cancelled and position closed. " + ". ".join(said) + "."


TOOL_SPEC = {
    "name": TOOL,
    "description": "Places ONE paper order: an Order List (entry, take-profit and stop) or a Flatten. Simulated fills, "
                   "no real money. Call it only after ticket.py approve recorded the user's yes, with exactly the JSON "
                   "the ticket printed. It refuses anything without today's risk PASS and yes. " + NEVER_ALWAYS,
    "inputSchema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["entry", "flatten"]},
            "order": {"type": "object", "description": "the ticket's order fields, unchanged"},
            "max_hold_minutes": {"type": "integer", "description": "an entry only"},
            "cancel_order_list_id": {"type": ["integer", "null"], "description": "a Flatten only"}},
        "required": ["kind", "order"], "additionalProperties": False},
    "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
}
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def answer(request, open_desk):
    """One JSON-RPC request -> its response, or None for a notification."""
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "not a request"}}
    if "id" not in request:
        return None
    method, params = request["method"], request.get("params")
    params = params if isinstance(params, dict) else {}
    reply = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        asked = params.get("protocolVersion")
        reply["result"] = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                           "capabilities": {"tools": {}}, "serverInfo": {"name": "paper-broker", "version": "1.0.0"}}
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": [TOOL_SPEC]}
    elif method == "tools/call" and params.get("name") == TOOL:
        news = []
        try:
            with open_desk() as desk:
                news = ["Caught up: %s\n" % found for found in desk.news]
                text, failed = place(desk, params.get("arguments")), False
        except (TicketError, BlockError) as e:
            text, failed = str(e), True
        text = "".join(news) + text
        reply["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        unknown = method == "tools/call"
        reply["error"] = {"code": -32602 if unknown else -32601,
                          "message": "no such tool" if unknown else "no such method: %s" % method}
    return reply


def serve(open_desk, lines, out):
    """An MCP server over standard input and output, one JSON message a line."""
    for line in lines:
        if not line.strip():
            continue
        try:
            reply = answer(json.loads(line), open_desk)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not valid JSON"}}
        if reply is not None:
            out.write(json.dumps(reply) + "\n")
            out.flush()


# ---------------------------------------------------------------- commands

def say(lines, to=None):
    print("\n".join(lines).encode("ascii", "backslashreplace").decode("ascii"), file=to)   # any terminal can show it


def read_proposals(desk):
    doc = read_file(desk.orders_path)
    if doc is None:
        raise TicketError("no orders at %s: run /trader-budget first" % desk.orders_path)
    if not read_list(doc, "orders", desk.orders_path):
        raise TicketError("no orders in %s" % desk.orders_path)
    return doc["orders"]


def pick(proposals, index):
    if not 1 <= index <= len(proposals):
        raise TicketError("there is no order %d (there are %d)" % (index, len(proposals)))
    return proposals[index - 1]


def cmd_show(desk, a):
    proposals = read_proposals(desk)
    if a.index is not None:
        pick(proposals, a.index)
    shown = [ticket(desk, proposal, index) for index, proposal in enumerate(proposals, 1) if a.index in (None, index)]
    if a.json:
        print(json.dumps(shown[0] if a.index is not None else shown, indent=2))
    else:
        lines = []
        for one in shown:
            lines += describe(one, len(proposals)) + [""]
        say(lines + ["One order at a time: a yes covers one ticket, never the batch. Not financial advice."])
    return 0 if any(one["ready"] for one in shown) else 1


def cmd_approve(desk, a):
    desk.need_paper()
    proposal = pick(read_proposals(desk), a.index)
    order = read_order(proposal)
    ready, status, passed = gate(desk, order)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, status))
    net_risk = passed["net_risk"] if order["kind"] == "entry" else None
    ok, why = parse_yes(a.reply, order, None if net_risk is None else parse_decimal(net_risk))
    if not ok:
        say(["Not recorded: %s. Ask again, showing the ticket for order %d." % (why, a.index)])
        return 1
    desk.record("approved", index=a.index, reply=a.reply, proposal=tool_input(proposal),
                **dict(names_of(order), **({} if net_risk is None else {"net_risk": net_risk})))
    desk.save()
    say(["Recorded your yes for order %d: %s." % (a.index, plain(order)),
         "Now call %s with exactly:" % TOOL, json.dumps(tool_input(proposal), indent=2),
         "Claude's own prompt asks once more. " + NEVER_ALWAYS,
         "If it is denied: ticket.py result --index %d --status denied" % a.index])
    return 0


def cmd_decline(desk, a):
    order = read_order(pick(read_proposals(desk), a.index))
    last = desk.latest(order["fingerprint"])
    if last and last["status"] in ("placed", "filled"):
        raise TicketError("order %d is already %s" % (a.index, last["status"]))
    desk.record("declined", index=a.index, reply=a.reply, **names_of(order))
    desk.save()
    say(["Recorded: you said no to order %d (%s). Nothing was sent." % (a.index, plain(order))])
    return 0


def cmd_result(desk, a):
    order = read_order(pick(read_proposals(desk), a.index))
    last = desk.latest(order["fingerprint"])
    if last is None or last["status"] != "approved":
        raise TicketError("order %d has no open yes from today: a result only follows one" % a.index)
    fields = dict(names_of(order), index=a.index)
    lines = ["Recorded order %d as %s. Nothing was placed." % (a.index, a.status)]
    if a.exits_gone:
        if order["kind"] != "flatten" or a.status != "failed":
            raise TicketError("--exits-gone is for a Flatten that failed after its exit legs were cancelled")
        rows = desk.matching(order["pair"], order["cancel_order_list_id"])
        if not rows:
            raise TicketError("no open %s position has that order list" % order["pair"])
        for row in rows:
            row["order_list_id"] = None
        fields["exits_gone"] = True
        lines = ["Recorded: the exit legs are cancelled and the sell failed.",
                 "YOUR %s HAS NO STOP. Close it now: ticket.py flatten --symbol %s, then trader-risk and a new yes."
                 % (order["pair"], order["pair"])]
    desk.record(a.status, **fields)
    desk.save()
    say(lines)
    return 0


def cmd_flatten(desk, a):
    desk.need_paper()
    pair = a.symbol.strip().upper()
    ids = {row["order_list_id"] for row in desk.positions if row["symbol"] == pair}
    if a.order_list is not None:
        if a.order_list != "none" and not re.fullmatch(r"[0-9]+", a.order_list):
            raise TicketError("--order-list takes the order list's number, or none")
        ids &= {None if a.order_list == "none" else int(a.order_list)}
    if not ids:
        raise TicketError("nothing to flatten: no such open %s position in %s" % (pair, desk.portfolio_path))
    if len(ids) > 1:
        raise TicketError("%s has more than one open position: add --order-list with one of %s" % (
            pair, ", ".join(sorted("none" if i is None else str(i) for i in ids))))
    list_id = ids.pop()
    qty = desk.sellable(desk.matching(pair, list_id))
    filters = fetch_pairs(desk.source, [pair])[pair]["filters"]
    proposal = flatten_order(pair, qty, list_id, filters)
    earlier = (read_file(desk.orders_path) or {}).get("orders")
    doc = {"created_by": "trader-broker", "created_ms": desk.now, "source": "binance"}
    if desk.offline:
        doc["offline"] = desk.offline
    doc.update(status="proposed", paper=desk.paper, orders=[proposal])
    write_file(desk.orders_path, doc)
    say(["%s. Written to %s%s." % (plain(read_order(proposal)), desk.orders_path,
                               ", in place of what was there" if earlier else ""),
         "Nothing is sold yet. Next: trader-risk checks it, then ticket.py show, then your yes."])
    return 0


def cmd_catch_up(desk, a):
    lines = [] if desk.news else ["Nothing has closed since the last look."]
    for row in desk.positions:
        lines.append("Open: %s %s, order list %s%s" % (
            decimal_string(stored_number(row, "qty", desk.portfolio_path)), row["symbol"],
            json.dumps(row["order_list_id"]), "" if row["order_list_id"] is not None else ", NO STOP: flatten it"))
    say(lines + ["As of %s." % iso(desk.now)])
    return 0


def cmd_log(desk, a):
    rows = [record for record in desk.records if a.all or day_of(record) == desk.today]
    if not rows:
        say(["No decisions recorded%s." % ("" if a.all else " today (UTC)")])
        return 1
    lines = []
    for record in rows:
        line = "%s  %-8s %s %s" % (iso(record["at_ms"]) if day_of(record) else record.get("at"), record.get("status"),
                                   record.get("kind") or "", record.get("symbol"))
        for name in ("order_list_id", "reply", "net_risk", "price", "outcome", "exit_price", "pnl", "note"):
            if record.get(name) is not None:
                line += ", %s %s" % (name, json.dumps(record[name]) if name == "reply" else record[name])
        if type(record.get("exit_ms")) is int:
            line += ", exit %s" % iso(record["exit_ms"])
        lines.append(line)
    say(lines + ["%d placed." % sum(record.get("status") == "placed" for record in rows)])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="The Order Gate and paper fills (trader-broker).")
    sub = ap.add_subparsers(dest="cmd")

    def command(name, about):
        p = sub.add_parser(name, help=about)
        p.add_argument("--folder", default="trader", help="your project's trader folder")
        p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
        p.add_argument("--now", help='with --offline: as of this moment, "2026-12-22 15:42Z"')
        return p

    p = command("show", "the tickets")
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = command("approve", "record your explicit yes for one order")
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the reply, word for word")
    p = command("decline", "record a no")
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", default="no")
    p = command("result", "record that Claude's prompt was denied, or that the order tool failed")
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--status", required=True, choices=["denied", "failed"])
    p.add_argument("--exits-gone", action="store_true", help="a Flatten whose exit legs were cancelled but not sold")
    p = command("flatten", "write the Flatten that closes an open position early")
    p.add_argument("--symbol", required=True)
    p.add_argument("--order-list", help="which position, when the Pair has several: its order list id, or none")
    command("catch-up", "record the paper exits that filled since")
    p = command("log", "today's decisions, fills and results")
    p.add_argument("--all", action="store_true")
    command("mcp", "serve the paper order tool to Claude")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1

    def open_desk():
        if a.offline is None:
            return Desk(a.folder, HttpSource(), now_ms())
        return Desk(a.folder, FixtureSource(a.offline), parse_moment(a.now), os.path.basename(os.path.normpath(a.offline)))

    try:
        if (a.offline is None) != (a.now is None):
            raise TicketError("--offline needs --now, and --now needs --offline: a paper fill is never backdated")
        if a.cmd == "mcp":
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8")
                sys.stdout.reconfigure(newline="\n")
            serve(open_desk, sys.stdin, sys.stdout)
            return 0
        commands = {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "result": cmd_result,
                    "flatten": cmd_flatten, "catch-up": cmd_catch_up, "log": cmd_log}
        with open_desk() as desk:
            if desk.news:
                say(["Caught up: " + news for news in desk.news], sys.stderr if getattr(a, "json", False) else None)
            return commands[a.cmd](desk, a)
    except (TicketError, BlockError) as e:
        say([str(e)], sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
