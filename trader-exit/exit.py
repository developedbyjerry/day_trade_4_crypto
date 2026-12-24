#!/usr/bin/env python3
"""Exit Planner for trader-exit: sets the stop, the take-profit and Max Hold BEFORE you enter,
so you know how you get out. Standard library only. Long only. It never places an order.

    python3 exit.py plan                                # from trader/entry.json: or-mid stop, 2R target
    python3 exit.py plan --stop or-low --target 1.5R --write        # also save trader/plan.json
    python3 exit.py plan --stop atr:1.5 --max-hold 240  # 4 hours instead of the config's 480 minutes
    python3 exit.py plan BTCUSDT --entry 45594.83 --or-high 45510 --or-low 45248.2
    python3 exit.py plan BTCUSDT --entry 45594.83 --stop pct:1      # no entry.json, no Opening Range
    python3 exit.py show                                # the current trader/plan.json
    python3 exit.py plan --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:41Z"

Entry: the all-or-nothing buy's limit, which is the trigger price plus entry_buffer_pct, rounded
up to the Pair's tick. Every figure assumes this worst price.

Stops (rounded down to the tick; the percent and the ATR count from the trigger price):
  or-mid     the Opening Range midpoint (the default when there is an Opening Range)
  or-low     the Opening Range low
  price:X    your price
  pct:X      X percent under the trigger price
  atr:K      K times the ATR under the trigger price: the average true range of the 14
             5-minute bars up to the trigger. Refused when one of them is missing
A level setup has no Opening Range to lean on: give a stop.

Targets (the take-profit, rounded down to the tick):
  2R (default), 1R, 1.5R ...   where Net Reward is that many times Net Risk
  price:X                      your price

Net Risk counts the entry fee, the exit fee and slippage as well as the price move. Net Reward
counts the fees. Both are worked out for an order of max_order_usdt; trader-budget sizes the trade.

Max Hold: how long the trade may stay open, counted from the entry fill. Whole 5-minute bars.

trader/config.json (optional): max_hold_minutes (480), taker_fee_pct and maker_fee_pct (0.10),
slippage_pct and entry_buffer_pct (0.05), max_order_usdt (4000), and min_reward_risk (1.0: a note
here, trader-risk enforces it).

The tick, the step and the ATR's bars come from Binance's keyless market-data host. Every time
shown is UTC. --offline DIR reads recorded Binance answers instead, and needs --now.

A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Exit code 0 with a plan, 1 when it was refused or could not run (the reason is one plain line).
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


BAR = BAR_MS["5m"]
ATR_BARS = 14
MIN_STOP_PCT = Decimal("0.05")  # a stop closer than this to the trigger is inside normal wiggle
DEFAULTS = {"max_hold_minutes": 480, "taker_fee_pct": Decimal("0.10"), "maker_fee_pct": Decimal("0.10"),
            "slippage_pct": Decimal("0.05"), "entry_buffer_pct": Decimal("0.05"), "max_order_usdt": 4000,
            "min_reward_risk": 1}
COSTS = ("taker_fee_pct", "maker_fee_pct", "slippage_pct", "entry_buffer_pct")
FIGURES = ("cost", "entry_fee", "stop_fee", "stop_slippage", "tp_fee", "net_risk", "net_reward")
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."


class PlanError(Exception):
    pass


def plain(number):
    """A Decimal String without padding zeros."""
    return decimal_string(number.normalize())


def ratio_string(ratio):
    """Reward-to-risk to 4 places, rounded down so it never looks better than it is."""
    return decimal_string(ratio.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR))


# ---------------------------------------------------------------- what was typed, and the files

def read_pair(text):
    pair = str(text).upper()
    if not re.fullmatch(r"[A-Z0-9]+USDT", pair):
        raise PlanError("Not a USDT Pair: %r (write it like BTCUSDT)" % text)
    return pair


def read_above_zero(value, what):
    try:
        number = parse_decimal(value)
    except BlockError as e:
        raise PlanError("%s: %s" % (what, e))
    if number <= 0:
        raise PlanError("%s must be above 0" % what)
    if abs(number.adjusted()) > 15:
        raise PlanError("%s is out of range: %s" % (what, value))
    return number


def read_file(path):
    """A JSON file under trader/ -> a dict."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise PlanError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise PlanError("can't read %s: it is not a JSON object" % path)
    return doc


def read_config(path):
    config = dict(DEFAULTS)
    if os.path.exists(path):
        doc = read_file(path)
        config.update((key, doc[key]) for key in DEFAULTS if key in doc)
    for key in COSTS + ("min_reward_risk",):
        try:
            config[key] = parse_decimal(config[key])
        except BlockError as e:
            raise PlanError("%s in %s: %s" % (key, path, e))
    config["max_order_usdt"] = read_above_zero(config["max_order_usdt"], "max_order_usdt in %s" % path)
    return config


def read_max_hold(typed, config, path):
    what, minutes = "max_hold_minutes in %s" % path, config["max_hold_minutes"]
    if typed is not None:
        what, minutes = "--max-hold", int(typed) if re.fullmatch(r"[0-9]{1,9}", typed) else typed
    if type(minutes) is not int or minutes <= 0 or minutes % 5:
        raise PlanError("%s must be a whole number of minutes above 0 and a multiple of 5 (5-minute bars), not %s"
                        % (what, minutes))
    return minutes


def read_stop(text):
    """(or-mid, or-low, price, pct or atr; its number or None)."""
    if text in ("or-mid", "or-low"):
        return text, None
    kind, _, number = text.partition(":")
    if kind not in ("price", "pct", "atr"):
        raise PlanError("--stop is or-mid, or-low, price:X, pct:X or atr:K, not %r" % text)
    number = read_above_zero(number, "--stop " + kind)
    if kind == "pct" and number >= 100:
        raise PlanError("--stop pct:X needs X under 100")
    return kind, number


def read_target(text):
    """("r", how many times the Net Risk) or ("price", the price)."""
    if text.startswith("price:"):
        return "price", read_above_zero(text[len("price:"):], "--target price")
    if text[-1:] not in ("r", "R"):
        raise PlanError("--target is 2R, 1R, 1.5R ... or price:X, not %r" % text)
    return "r", read_above_zero(text[:-1], "--target")


def file_price(doc, key, where):
    """A Decimal String out of a trader/ file."""
    if not isinstance(doc.get(key), str):
        raise PlanError("can't read %s: %s is %r, not a price in quotes" % (where, key, doc.get(key)))
    return read_above_zero(doc[key], "%s in %s" % (key, where))


def entry_from_file(path, ahead):
    """The entry timer's answer. `ahead` is a price to plan at instead of its trigger."""
    if not os.path.exists(path):
        raise PlanError("No entry at %s: run /trader-entry first, or give a Pair and --entry PRICE." % path)
    doc = read_file(path)
    pair, window, trigger = read_pair(doc.get("symbol")), doc.get("opening_range"), doc.get("trigger")
    if window is not None:
        if not isinstance(window, dict):
            raise PlanError("can't read %s: opening_range is %r" % (path, window))
        window = {key: file_price(window, key, path) for key in ("high", "low")}
    if doc.get("setup") not in ("orb", "level"):
        raise PlanError("can't read %s: setup is %r" % (path, doc.get("setup")))
    entry = {"pair": pair, "setup": doc["setup"], "window": window, "open_ms": None, "closed_ms": None}
    if ahead is not None:
        return dict(entry, price=ahead)
    if doc.get("status") != "triggered":
        raise PlanError("%s is %s, not triggered (%s): plan once it triggers, or give --entry PRICE to plan ahead"
                        % (pair, doc.get("status"), path))
    if not isinstance(trigger, dict):
        raise PlanError("can't read %s: it has no trigger. Run /trader-entry again." % path)
    for key in ("open_ms", "closed_ms"):
        if type(trigger.get(key)) is not int:
            raise PlanError("can't read %s: %s is %r" % (path, key, trigger.get(key)))
    return dict(entry, price=file_price(trigger, "price", path), open_ms=trigger["open_ms"],
                closed_ms=trigger["closed_ms"])


def read_entry(a):
    """The Pair, the trigger price and the Opening Range, from the flags or trader/entry.json."""
    ahead = None if a.entry is None else read_above_zero(a.entry, "--entry")
    window = None
    if (a.or_high is None) != (a.or_low is None):
        raise PlanError("give both --or-high and --or-low, or neither")
    if a.or_high is not None:
        window = {"high": read_above_zero(a.or_high, "--or-high"), "low": read_above_zero(a.or_low, "--or-low")}
    if a.pair is not None:
        if a.from_path:
            raise PlanError("give a Pair or --from, not both")
        if ahead is None:
            raise PlanError("a Pair needs --entry PRICE (or leave the Pair out to read trader/entry.json)")
        entry = {"pair": read_pair(a.pair), "setup": "orb" if window else "level", "price": ahead,
                 "window": None, "open_ms": None, "closed_ms": None}
    else:
        entry = entry_from_file(a.from_path or "trader/entry.json", ahead)
    entry["window"] = window or entry["window"]
    if entry["window"] and entry["window"]["high"] <= entry["window"]["low"]:
        raise PlanError("the range high %s must be above the range low %s"
                        % (plain(entry["window"]["high"]), plain(entry["window"]["low"])))
    return entry


# ---------------------------------------------------------------- the prices

def average_true_range(source, pair, end, now):
    """Of the 14 bars up to `end`; the bar before them gives the first one its previous close."""
    end = end // BAR * BAR
    start = end - (ATR_BARS + 1) * BAR
    bars = closed_bars(fetch_klines(source, pair, "5m", start, end), "5m", now)
    if len(bars) != ATR_BARS + 1:
        raise PlanError("an ATR stop needs every bar: Binance has %d of the %d before %s. Give another stop."
                        % (len(bars), ATR_BARS + 1, iso(end)))
    return sum(max(b["h"], prev["c"]) - min(b["l"], prev["c"]) for prev, b in zip(bars, bars[1:])) / ATR_BARS


def place_stop(source, entry, rule, tick, now):
    """(the stop on the tick, where it came from)."""
    (kind, number), price, window = rule, entry["price"], entry["window"]
    if kind in ("or-mid", "or-low"):
        if window is None:
            raise PlanError("an %s stop needs the Opening Range (--or-high and --or-low)" % kind)
        raw, why = (((window["high"] + window["low"]) / 2, "the Opening Range midpoint") if kind == "or-mid"
                    else (window["low"], "the Opening Range low"))
    elif kind == "price":
        raw, why = number, "your price"
    elif kind == "pct":
        raw, why = price * (1 - number / 100), "%s%% under the trigger" % plain(number)
    else:
        atr = average_true_range(source, entry["pair"], entry["closed_ms"] or now, now)
        raw, why = price - number * atr, "%s times the ATR (%s) under the trigger" % (
            plain(number), plain(round_price(atr, tick, "up")))
    stop = round_price(raw, tick, "down")
    if stop <= 0:
        raise PlanError("the stop works out to %s: it must be above 0" % decimal_string(stop))
    if stop >= price:
        raise PlanError("the stop %s (%s) is not under the entry trigger %s: a long's stop goes under it"
                        % (decimal_string(stop), why, plain(price)))
    if price - stop < price * MIN_STOP_PCT / 100:
        raise PlanError("the stop %s is less than %s%% under the trigger %s: too tight, normal wiggle would stop you "
                        "out. Widen it." % (decimal_string(stop), plain(MIN_STOP_PCT), plain(price)))
    return stop, why


def example_trade(limit, stop, max_order, filters, costs):
    """The trade max_order_usdt buys, which the plan's figures are for. Its take-profit is only one tick
    over the limit: place_take_profit scales it to the target."""
    qty = floor_qty(min(max_order / limit, filters["max_qty"]), filters["step"])
    trade = assess(limit, stop, limit + filters["tick"], qty, filters, costs)
    if not trade["exit_qty"]:
        raise PlanError("max_order_usdt %s is too small to buy this Pair at %s" % (plain(max_order), decimal_string(limit)))
    return trade


def place_take_profit(limit, target, example, tick):
    kind, number = target
    if kind == "price":
        raw = number
    else:
        # the proceeds rise in proportion to the price
        raw = (limit + tick) * (example["cost"] + number * example["net_risk"]) / example["tp_proceeds"]
    take_profit = round_price(raw, tick, "down")
    if take_profit <= limit:
        raise PlanError("the take-profit %s is not above the entry limit %s"
                        % (decimal_string(take_profit), decimal_string(limit)))
    return take_profit


def build_plan(a, source, now):
    if a.write and not a.write.endswith(".json"):
        raise PlanError("--write takes a .json file, not %r (a Pair goes before --write)" % a.write)
    config = read_config(a.config)
    max_hold = read_max_hold(a.max_hold, config, a.config)
    entry = read_entry(a)
    if entry["closed_ms"] is not None and entry["closed_ms"] > now:
        raise PlanError("--now %s is before the entry triggered, at %s" % (iso(now), iso(entry["closed_ms"])))
    if a.stop is None and entry["window"] is None:
        raise PlanError("there is no Opening Range to put a stop at: give --stop price:X, pct:X or atr:K")
    stop_rule = a.stop or "or-mid"
    stop_at, target = read_stop(stop_rule), read_target(a.target)
    costs = {name: config[name] for name in COSTS}
    filters = fetch_pairs(source, [entry["pair"]])[entry["pair"]]["filters"]
    tick, step = filters["tick"], filters["step"]

    limit = entry_limit(entry["price"], filters, costs)
    stop, why = place_stop(source, entry, stop_at, tick, now)
    example = example_trade(limit, stop, config["max_order_usdt"], filters, costs)
    take_profit = place_take_profit(limit, target, example, tick)
    trade = assess(limit, stop, take_profit, example["qty"], filters, costs)

    day = trading_day(now if entry["closed_ms"] is None else entry["closed_ms"])
    notes = []
    if day != trading_day(now):
        notes.append("The entry triggered on %s, not today (%s)." % (day, trading_day(now)))
    if trade["reward_risk"] < config["min_reward_risk"]:
        notes.append("Reward-to-risk %s is under your min_reward_risk %s: /trader-risk will block it."
                     % (ratio_string(trade["reward_risk"]), plain(config["min_reward_risk"])))
    if trade["failures"]:
        notes.append("An order of max_order_usdt is too small for Binance at this stop: %s."
                     % ", ".join(trade["failures"]))
    plan = {"created_by": "trader-exit", "created_ms": now, "source": "binance"}
    if a.offline:
        plan["offline"] = os.path.basename(os.path.normpath(a.offline))
    figures = {"qty": canonical(trade["qty"], step), "exit_qty": canonical(trade["exit_qty"], step)}
    figures.update((name, usdt_string(trade[name])) for name in FIGURES)
    plan.update({
        "symbol": entry["pair"], "setup": entry["setup"], "day": day,
        "trigger": {"price": plain(entry["price"]), "open_ms": entry["open_ms"], "closed_ms": entry["closed_ms"]},
        "opening_range": entry["window"] and {key: plain(price) for key, price in entry["window"].items()},
        "entry": canonical(limit, tick), "stop": canonical(stop, tick), "take_profit": canonical(take_profit, tick),
        "max_hold_minutes": max_hold, "stop_rule": stop_rule, "stop_why": why, "target_rule": a.target,
        "costs": {name: plain(costs[name]) for name in COSTS},
        "figures": dict(figures, failures=trade["failures"]),
        "reward_risk": ratio_string(trade["reward_risk"]), "notes": notes})
    return plan


# ---------------------------------------------------------------- words

def describe(plan):
    figures, costs, trigger = plan["figures"], plan["costs"], plan["trigger"]

    def usdt(name):
        return usdt_shown(parse_decimal(figures[name]))

    when = "a price you gave" if trigger["closed_ms"] is None else "triggered %s" % iso(trigger["closed_ms"])
    target = "your price" if plan["target_rule"].startswith("price:") else (
        "%s: Net Reward %s times Net Risk, rounded down" % (plan["target_rule"], plan["target_rule"][:-1]))
    hours, minutes = divmod(plan["max_hold_minutes"], 60)
    return [
        "Exit plan: %s long on Binance Spot, Trading Day %s, trigger %s (%s)." % (
            plan["symbol"], plan["day"], trigger["price"], when),
        "  Entry limit     %s  the trigger plus %s%%, all or nothing" % (plan["entry"], costs["entry_buffer_pct"]),
        "  Stop            %s  %s" % (plan["stop"], plan["stop_why"]),
        "  Take-profit     %s  %s" % (plan["take_profit"], target),
        "  Max Hold        %d minutes (%dh%02d) from the entry fill" % (plan["max_hold_minutes"], hours, minutes),
        "For an order of %s USDT (%s %s), after fees and slippage:" % (usdt("cost"), figures["qty"], plan["symbol"][:-len("USDT")]),
        "  Net Risk        %s USDT if the stop is hit (entry fee %s, exit fee %s, slippage %s)" % tuple(
            usdt(name) for name in ("net_risk", "entry_fee", "stop_fee", "stop_slippage")),
        "  Net Reward      %s USDT if the take-profit fills (entry fee %s, exit fee %s)" % tuple(
            usdt(name) for name in ("net_reward", "entry_fee", "tp_fee")),
        "  Reward-to-risk  %s" % plan["reward_risk"],
        NOTE]


def cmd_plan(a, source, now):
    plan = build_plan(a, source, now)
    text = json.dumps(plan, indent=2)
    if a.write:
        folder = os.path.dirname(a.write)
        try:
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(a.write, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError as e:
            raise PlanError("can't write %s: %s" % (a.write, e))
    if a.json:
        print(text)
        return 0
    print("\n".join(describe(plan) + ["Note: " + note for note in plan["notes"]]))
    if a.write:
        print("Wrote %s." % a.write)
    print("Nothing was placed. Next: replay it with /trader-timemachine, then size it with /trader-budget.")
    return 0


def cmd_show(a, source, now):
    if not os.path.exists(a.plan):
        raise PlanError("No plan at %s yet. Make one: exit.py plan --write" % a.plan)
    plan = read_file(a.plan)
    try:
        prices = [plan[key] for key in ("entry", "stop", "take_profit", "reward_risk")] + [plan["trigger"]["price"]]
        prices += [plan["figures"][key] for key in ("qty", "exit_qty") + FIGURES]
        if not all(isinstance(price, str) for price in prices) or type(plan["max_hold_minutes"]) is not int:
            raise TypeError
        text = json.dumps(plan, indent=2)  # refuses any other bare decimal number
        lines = describe(plan)
        lines += ["Note: " + note for note in plan["notes"]]
        stale = plan["day"] != trading_day(now)
    except (AttributeError, KeyError, TypeError, ValueError, BlockError):
        raise PlanError("can't read %s: make a new plan with exit.py plan --write" % a.plan)
    if a.json:
        print(text)
        return 0
    print("\n".join(lines))
    if stale:
        print("Note: this plan is for %s, not today (%s)." % (plan["day"], trading_day(now)))
    return 0


# ---------------------------------------------------------------- command line

def read_now(typed, offline):
    """The run's one moment: --now, or the real clock."""
    if typed is None:
        if offline:
            raise PlanError("--offline needs --now")
        return now_ms()
    now = parse_moment(typed)
    if not offline and now > now_ms():
        raise PlanError("--now is in the future")
    return now


def main(argv=None):
    ap = argparse.ArgumentParser(description="Exit Planner (trader-exit): stop, take-profit and Max Hold before the entry.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="set the stop, the take-profit and Max Hold")
    p.set_defaults(run=cmd_plan)
    p.add_argument("pair", nargs="?", help="a USDT Pair, like BTCUSDT, with --entry (default: read trader/entry.json)")
    p.add_argument("--from", dest="from_path", metavar="FILE", help="the entry file (default trader/entry.json)")
    p.add_argument("--entry", metavar="PRICE", help="the trigger price, or a price to plan ahead at")
    p.add_argument("--or-high", metavar="PRICE", help="the Opening Range high")
    p.add_argument("--or-low", metavar="PRICE", help="the Opening Range low")
    p.add_argument("--stop", metavar="RULE", help="or-mid, or-low, price:X, pct:X or atr:K")
    p.add_argument("--target", metavar="RULE", default="2R", help="2R (default), 1R, 1.5R ... or price:X")
    p.add_argument("--max-hold", metavar="MINUTES", help="a multiple of 5 (default: max_hold_minutes in the config, 480)")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
    p.add_argument("--now", help='as of this past moment: "2026-12-22 15:41Z" or "2026-12-22 10:41 NY"')
    p.add_argument("--write", nargs="?", const="trader/plan.json", metavar="FILE",
                   help="save the plan (default trader/plan.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show", help="print the current plan")
    p.set_defaults(run=cmd_show, offline=None)
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        now = read_now(a.now, a.offline)
        return a.run(a, FixtureSource(a.offline) if a.offline else HttpSource(), now)
    except (PlanError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
