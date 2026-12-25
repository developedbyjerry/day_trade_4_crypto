#!/usr/bin/env python3
"""Time Machine for trader-timemachine: replays a planned trade before you risk a dollar.
Standard library only. Long only. It never places an order.

    python3 timemachine.py run                          # trader/plan.json, 10,000 replays, seed 19
    python3 timemachine.py run --write                  # also save trader/timemachine.json
    python3 timemachine.py run --seed 7 --replays 20000 --json
    python3 timemachine.py chart                        # ASCII fan chart of where the price could go
    python3 timemachine.py chart --from                 # the same, of the saved run
    python3 timemachine.py run --offline tests/fixtures/binance/2026-12-60d --now "2026-12-22 15:41Z"

How a replay works:
  1. The pool: the Pair's 5-minute bars on the 60 Trading Days before the plan's (--days). A day is
     usable when it has all 288 bars and the bar before them. Fewer than 20 usable days is refused.
     Each bar is kept as its open, high, low and close over the close of the bar before it.
  2. One replay starts at the trigger price, with the buy filled at the plan's entry limit. For each
     5-minute bar up to Max Hold, across midnight UTC if need be, it draws one pool bar from the same
     UTC time of day and scales it to the price so far.
  3. The Fill Rules decide the exit, the same code paper trading uses: the stop first when a bar
     touches both, the take-profit only once the price goes past it, and a stop the price opens
     under filled at that open. Still open at Max Hold: sold at the market at the last close.
  4. Every result is net of fees and slippage. 1R is the plan's Net Risk.

The past check runs the plan's own rule on the same 60 days, on the bars as they really were. An
Opening Range breakout looks at New York weekdays only: the first close above that day's range, with
the plan's stop and target rules. A level setup has no level at older prices, so it buys at the same
UTC time each day, with the plan's stop and target rules. A stop or target you gave as a price keeps
its distance in percent. A day whose Max Hold runs past the plan's own entry is left out.

The verdict compares the take-profit's share of the replays that hit one side with the share that
breaks even at the plan's reward-to-risk R, 1 / (1 + R):
  less than 5 points    "Close to a coin flip" (1R) / "Close to break-even" (other R)
  5 to 15 points        "Leans toward the take-profit" / "Leans toward the stop"
  15 points or more     "Strongly toward the take-profit" / "Strongly toward the stop"

trader/config.json (optional): taker_fee_pct and maker_fee_pct (0.10), slippage_pct and
entry_buffer_pct (0.05), max_order_usdt (4000: the order replayed), and the quiet hours
no_entries_before and no_entries_after (for the past check).

The bars, the tick and the step come from Binance's keyless market-data host. Every time shown is
UTC. --offline DIR reads recorded Binance answers instead, and needs --now. Same plan, same bars and
same --seed: the same numbers, on any machine.

A simulation built from the Pair's own recent bars is not a prediction.
Exit code 0 with a result, 1 when it was refused or could not run (the reason is one plain line).
"""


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


import argparse
import json
import os
import random
import re
import sys
from decimal import ROUND_FLOOR

BAR, DAY = BAR_MS["5m"], BAR_MS["1d"]
MIN_DAYS = 20                   # usable days, or the pool is too thin to draw from
ATR_BARS = 14                   # as in trader-exit
MIN_STOP_PCT = Decimal("0.05")  # as in trader-exit: a tighter stop is refused
MAX_HOLD = 7 * 1440              # minutes: a longer one would take minutes to replay
BAND_PATHS = 2000
BAND_PCTS = (5, 25, 50, 75, 95)
CHART_COLUMNS = 100
COIN_FLIP, STRONG, MANY_OPEN = Decimal("0.05"), Decimal("0.15"), Decimal("0.40")  # verdict thresholds, see above
DEFAULTS = {"taker_fee_pct": Decimal("0.10"), "maker_fee_pct": Decimal("0.10"), "slippage_pct": Decimal("0.05"),
            "entry_buffer_pct": Decimal("0.05"), "max_order_usdt": 4000, "no_entries_before": None,
            "no_entries_after": None}
COSTS = ("taker_fee_pct", "maker_fee_pct", "slippage_pct", "entry_buffer_pct")
OUTCOMES = ("take_profit", "stop", "open")


class TimeMachineError(Exception):
    pass


def plain(number):
    """A Decimal String without padding zeros."""
    return decimal_string(number.normalize())


def ratio_string(ratio):
    """A multiple of Net Risk to 4 places, rounded down so it never looks better than it is."""
    return decimal_string(ratio.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR))


# ---------------------------------------------------------------- what was typed, and the files

def read_count(typed, what, most):
    if not re.fullmatch(r"[0-9]{1,18}", typed) or not 1 <= int(typed) <= most:
        raise TimeMachineError("%s must be a whole number from 1 to %d, not %s" % (what, most, typed))
    return int(typed)


def read_seed(typed):
    if not re.fullmatch(r"[0-9]{1,18}", typed):
        raise TimeMachineError("--seed must be a whole number, 0 or more, not %s" % typed)
    return int(typed)


def read_above_zero(value, what):
    try:
        number = parse_decimal(value)
    except BlockError as e:
        raise TimeMachineError("%s: %s" % (what, e))
    if number <= 0:
        raise TimeMachineError("%s must be above 0" % what)
    if abs(number.adjusted()) > 15:
        raise TimeMachineError("%s is out of range: %s" % (what, value))
    return number


def read_file(path):
    """A JSON file under trader/ -> a dict."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise TimeMachineError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise TimeMachineError("can't read %s: it is not a JSON object" % path)
    return doc


def read_config(path):
    config = dict(DEFAULTS)
    if os.path.exists(path):
        doc = read_file(path)
        config.update((key, doc[key]) for key in DEFAULTS if key in doc)
    for key in COSTS:
        try:
            config[key] = parse_decimal(config[key])
        except BlockError as e:
            raise TimeMachineError("%s in %s: %s" % (key, path, e))
        if not 0 <= config[key] < 100:
            raise TimeMachineError("%s in %s must be at least 0 and below 100" % (key, path))
    config["max_order_usdt"] = read_above_zero(config["max_order_usdt"], "max_order_usdt in %s" % path)
    for key in ("no_entries_before", "no_entries_after"):
        try:
            config[key] = None if config[key] is None else parse_hhmm(config[key])
        except BlockError as e:
            raise TimeMachineError("%s in %s: %s" % (key, path, e))
    before, after = config["no_entries_before"], config["no_entries_after"]
    if None not in (before, after) and before >= after:
        raise TimeMachineError("no_entries_before must be earlier than no_entries_after in %s" % path)
    return config


def read_rules(doc, path):
    """The plan's stop and target rules, as trader-exit writes them: ("pct", 1), ("r", 2) ..."""
    stop, target = doc.get("stop_rule"), doc.get("target_rule")
    found = re.fullmatch(r"(or-mid|or-low)|(price|pct|atr):(.+)", stop) if isinstance(stop, str) else None
    aimed = re.fullmatch(r"price:(.+)|(.+)[rR]", target) if isinstance(target, str) else None
    if not found or not aimed:
        raise TimeMachineError("can't read %s: its stop_rule or target_rule is not one of trader-exit's" % path)
    return {"stop": (found.group(1), None) if found.group(1) else
            (found.group(2), read_above_zero(found.group(3), "stop_rule in %s" % path)),
            "target": ("price", None) if aimed.group(1) else
            ("r", read_above_zero(aimed.group(2), "target_rule in %s" % path))}


def read_plan(path, now):
    """The exit planner's trade, for today only."""
    today = trading_day(now)
    if not os.path.exists(path):
        raise TimeMachineError("No plan at %s: run /trader-exit first." % path)
    doc = read_file(path)
    pair, trigger, max_hold = doc.get("symbol"), doc.get("trigger"), doc.get("max_hold_minutes")
    if not isinstance(pair, str) or not re.fullmatch(r"[A-Z0-9]+USDT", pair):
        raise TimeMachineError("can't read %s: %r is not a USDT Pair. Make a new plan with /trader-exit." % (path, pair))
    if not isinstance(trigger, dict) or doc.get("setup") not in ("orb", "level"):
        raise TimeMachineError("can't read %s: make a new plan with /trader-exit" % path)
    if doc.get("day") != today:
        raise TimeMachineError("the plan is for %s, not today (%s): time a new entry with /trader-entry, or replay "
                               "it as of then with --now" % (doc.get("day"), today))
    if type(max_hold) is not int or max_hold <= 0 or max_hold % 5:
        raise TimeMachineError("max_hold_minutes in %s must be a whole number above 0 and a multiple of 5, not %s"
                               % (path, max_hold))
    if max_hold > MAX_HOLD:
        raise TimeMachineError("the Time Machine replays a Max Hold of up to %d minutes (7 days), not %d"
                               % (MAX_HOLD, max_hold))
    closed = trigger.get("closed_ms")   # null for a price given by hand: replayed from the last closed bar
    if closed is not None and (type(closed) is not int or closed % BAR or trading_day(closed) != today):
        raise TimeMachineError("can't read %s: its trigger did not close with a 5-minute bar of %s" % (path, today))
    if closed is not None and closed > now:
        raise TimeMachineError("--now %s is before the entry triggered, at %s" % (iso(now), iso(closed)))
    rules, prices = read_rules(doc, path), {}
    for where, key in ((doc, "entry"), (doc, "stop"), (doc, "take_profit"), (trigger, "price")):
        if not isinstance(where.get(key), str):
            raise TimeMachineError("can't read %s: %s is %r, not a price in quotes" % (path, key, where.get(key)))
        prices[key] = read_above_zero(where[key], "%s in %s" % (key, path))
    return {"pair": pair, "setup": doc["setup"], "day": today, "max_hold": max_hold, "by_hand": closed is None,
            "fill_ms": now // BAR * BAR if closed is None else closed, "entry": prices["entry"],
            "stop": prices["stop"], "take_profit": prices["take_profit"], "trigger": prices["price"],
            "stop_rule": doc["stop_rule"], "target_rule": doc["target_rule"], "rules": rules}


# ---------------------------------------------------------------- the trade, through the Fill Rules

def entry_price(trigger, costs, tick):
    """The buy's limit, as trader-exit sets it: the trigger plus the entry buffer, rounded up to the tick."""
    return round_price(trigger * (1 + costs["entry_buffer_pct"] / 100), tick, "up")


def net_risk(position):
    """What the trade loses at its stop: a stop hit without a gap fills like a market sell at the stop."""
    return -market_exit(position, position["stop"], position["fill_ms"])["pnl"]


def enter_order(limit, stop, take_profit, fill_ms, config, filters):
    """An order of max_order_usdt filled at its limit, or None when that buys too little to sell again."""
    qty = floor_qty(min(config["max_order_usdt"] / limit, filters["max_qty"]), filters["step"])
    costs = {name: config[name] for name in COSTS}
    position = enter(limit, qty, stop, take_profit, fill_ms, filters, costs) if qty else None
    return position if position and position["exit_qty"] else None


def enter_plan(plan, config, filters):
    limit = plan["entry"]
    if limit != entry_price(plan["trigger"], config, filters["tick"]):
        raise TimeMachineError("the plan's entry %s is not its trigger %s plus your entry_buffer_pct: make a new plan "
                               "with /trader-exit" % (decimal_string(limit), plain(plan["trigger"])))
    position = enter_order(limit, plan["stop"], plan["take_profit"], plan["fill_ms"], config, filters)
    if position is None:
        raise TimeMachineError("max_order_usdt %s is too small to buy %s at %s"
                               % (plain(config["max_order_usdt"]), plan["pair"], decimal_string(limit)))
    return position


def close_out(position, bars, hold_end, last_price):
    """(its outcome, its net result) once walked over the bars. Still open: sold at the last close."""
    result = walk(position, bars)
    if result["outcome"] != "open":
        return result["outcome"], result["pnl"]
    price = last_price if result["last_close"] is None else result["last_close"]
    return "open", market_exit(position, price, hold_end)["pnl"]


def score(results):
    """The counts, the shares in percent and the average R of [(outcome, R)]."""
    counts = {name: sum(1 for outcome, _ in results if outcome == name) for name in OUTCOMES}
    winners = sum(1 for _, r in results if r > 0)
    return {"counts": counts, "share_pct": shares(counts), "net_winners": winners,
            "average_r": ratio_string(sum(r for _, r in results) / len(results))}


def shares(counts):
    """Each count in percent to 2 places. What rounding down leaves goes to the largest remainders, so they
    always add up to 100.00."""
    total = sum(counts.values())
    parts = {name: count * 10000 // total for name, count in counts.items()}
    by_rest = sorted(counts, key=lambda name: -(counts[name] * 10000 % total))
    for name in by_rest[:10000 - sum(parts.values())]:
        parts[name] += 1
    return {name: "%d.%02d" % divmod(part, 100) for name, part in parts.items()}


# ---------------------------------------------------------------- the replays

def build_pool(by_open, days):
    """(for each slot of the day, one (o, h, l, c) over the previous close per usable day; those days; the rest)."""
    pool, usable, left_out = [[] for _ in range(SLOTS_PER_DAY)], [], []
    for day in days:
        start, end = day_span(day)
        bars = [by_open.get(open_ms) for open_ms in range(start - BAR, end, BAR)]
        if None in bars:
            left_out.append(day)
            continue
        usable.append(day)
        for before, bar in zip(bars, bars[1:]):
            pool[bar["slot"]].append(tuple(bar[key] / before["c"] for key in "ohlc"))
    return pool, usable, left_out


def drawn_bars(steps, price, draw):
    """One replay's bars, drawn only as they are read. Each starts from the close of the one before."""
    for open_ms, rows in steps:
        o, h, l, c = rows[int(draw() * len(rows))]
        bar = {"open_ms": open_ms, "o": price * o, "h": price * h, "l": price * l, "c": price * c}
        price = bar["c"]
        yield bar


def replay(position, steps, price, count, seed):
    """[(outcome, R)] of `count` replays, from one seed."""
    # random() is the one draw Python promises to keep the same for a seed in every version
    draw, risk, hold_end = random.Random(seed).random, net_risk(position), steps[-1][0] + BAR
    results = []
    for _ in range(count):
        outcome, pnl = close_out(position, drawn_bars(steps, price, draw), hold_end, price)
        results.append((outcome, pnl / risk))
    return results


def price_bands(steps, price, seed, tick):
    """The 5th to 95th percentile of the price at the entry and at each bar's close, had nothing sold."""
    draw = random.Random(seed).random
    prices, bands = [price] * BAND_PATHS, []
    for rows in [None] + [rows for _, rows in steps]:
        if rows:
            prices = [p * rows[int(draw() * len(rows))][3] for p in prices]
        ranked = sorted(prices)
        bands.append([canonical(round_price(ranked[BAND_PATHS * pct // 100], tick, "down"), tick)
                      for pct in BAND_PCTS])
    return bands


# ---------------------------------------------------------------- the past check

def past_trigger(by_open, day, config):
    """The day's Opening Range breakout: (its bar, the range high, the range low), or None if there was none."""
    start, first = opening_range(day)
    window = [by_open[open_ms] for open_ms in range(start, first, BAR)]
    high, low = max(b["h"] for b in window), min(b["l"] for b in window)
    before, after = config["no_entries_before"], config["no_entries_after"]
    midnight, end = day_span(day)
    if after is not None:
        end = midnight + after * 60_000
    for open_ms in range(first, end - BAR, BAR):   # a trigger closes before the day, or the quiet hours, end
        bar = by_open.get(open_ms)
        if bar and bar["c"] > high and (before is None or open_ms + BAR >= midnight + before * 60_000):
            return bar, high, low
    return None


def past_stop(plan, by_open, bar, high, low):
    """Where the plan's stop rule puts the stop that day, before rounding. None when an ATR bar is missing."""
    (kind, number), price = plan["rules"]["stop"], bar["c"]
    if kind == "or-mid" and high is not None:
        return (high + low) / 2
    if kind == "or-low" and high is not None:
        return low
    if kind == "pct":
        return price * (1 - number / 100)
    if kind == "atr":
        end = bar["open_ms"] + BAR
        bars = [by_open.get(open_ms) for open_ms in range(end - (ATR_BARS + 1) * BAR, end, BAR)]
        if None in bars:
            return None
        return price - number * sum(max(b["h"], prev["c"]) - min(b["l"], prev["c"])
                                    for prev, b in zip(bars, bars[1:])) / ATR_BARS
    return price * plan["stop"] / plan["trigger"]


def past_position(plan, trigger, stop, fill_ms, config, filters):
    """The plan's rules at another day's prices, or None when trader-exit would refuse that plan."""
    tick, (kind, times) = filters["tick"], plan["rules"]["target"]
    limit, stop = entry_price(trigger, config, tick), round_price(stop, tick, "down")
    if stop <= 0 or trigger - stop < trigger * MIN_STOP_PCT / 100:
        return None
    position = enter_order(limit, stop, limit + tick, fill_ms, config, filters)
    if position is None:
        return None
    if kind == "price":
        raw = limit * plan["take_profit"] / plan["entry"]
    else:   # the price whose proceeds, less the maker fee, are the cost plus so many times the Net Risk
        raw = (position["cost"] + times * net_risk(position)) / (
            position["exit_qty"] * (1 - config["maker_fee_pct"] / 100))
    take_profit = round_price(raw, tick, "down")
    return enter_order(limit, stop, take_profit, fill_ms, config, filters) if take_profit > limit else None


def past_check(plan, by_open, days, config, filters):
    """The plan's own rule on each past day, on that day's real bars."""
    orb, hold = plan["setup"] == "orb", plan["max_hold"] * 60_000
    time_of_day = plan["fill_ms"] - day_span(plan["day"])[0]
    past = {"days": 0, "no_data": 0, "no_trigger": 0, "refused": 0, "unfinished": 0}
    trades, results = [], []
    for day in days:
        window = opening_range(day) if orb else None
        if orb and window is None:
            continue
        past["days"] += 1
        fill_ms = day_span(day)[0] + time_of_day
        needed = range(*window, BAR) if orb else (fill_ms - BAR,)
        if any(open_ms not in by_open for open_ms in needed):
            past["no_data"] += 1
            continue
        found = past_trigger(by_open, day, config) if orb else (by_open[fill_ms - BAR], None, None)
        if found is None:
            past["no_trigger"] += 1
            continue
        bar = found[0]
        fill_ms = bar["open_ms"] + BAR
        if fill_ms + hold > plan["fill_ms"]:
            past["unfinished"] += 1
            continue
        stop = past_stop(plan, by_open, *found)
        if stop is None:
            past["no_data"] += 1
            continue
        trade = past_position(plan, bar["c"], stop, fill_ms, config, filters)
        if trade is None:
            past["refused"] += 1
            continue
        held = [by_open[open_ms] for open_ms in range(fill_ms, fill_ms + hold, BAR) if open_ms in by_open]
        outcome, pnl = close_out(trade, held, fill_ms + hold, bar["c"])
        results.append((outcome, pnl / net_risk(trade)))
        tick = filters["tick"]
        trades.append({"day": day, "entered_ms": fill_ms, "entry": canonical(trade["entry_price"], tick),
                       "stop": canonical(trade["stop"], tick), "take_profit": canonical(trade["take_profit"], tick),
                       "outcome": outcome, "r": ratio_string(results[-1][1])})
    past["traded"] = len(trades)
    if trades:
        past.update(score(results))
    return dict(past, trades=trades)


# ---------------------------------------------------------------- the verdict

def side_share(replays, reward_risk):
    """(the take-profit's share of the replays that hit one side, the share that breaks even), or None."""
    counts = replays["counts"]
    sides = counts["take_profit"] + counts["stop"]
    return (Decimal(counts["take_profit"]) / sides, 1 / (1 + reward_risk)) if sides else None


def verdict(replays, reward_risk, max_hold):
    """(one line from the numbers, the notes under it). The thresholds are in the docstring on top."""
    if reward_risk <= 0:
        return "This plan cannot win: even its take-profit loses money after fees.", []
    found = side_share(replays, reward_risk)
    if found is None:
        return "No replay reached the take-profit or the stop within %d minutes: the price then decides every one." % (
            max_hold), []
    (share, even), notes, pct = found, [], replays["share_pct"]
    gap, one_r = share - even, abs(reward_risk - 1) < Decimal("0.005")
    if abs(gap) < COIN_FLIP:
        head = "Close to a coin flip" if one_r else "Close to break-even"
    else:
        head = "%s toward the %s" % ("Leans" if abs(gap) < STRONG else "Strongly", "take-profit" if gap > 0 else "stop")
    line = ("%s: at a net %sR the take-profit has to come first in %.1f%% of the replays that hit one side; it did in "
            "%.1f%%." % (head, plain(reward_risk.quantize(Decimal("0.01"))), 100 * even, 100 * share))
    if replays["counts"]["open"] > MANY_OPEN * replays["count"]:
        notes.append("%s%% of the replays were still open after %d minutes: the price then decides those."
                     % (pct["open"], max_hold))
    average = Decimal(replays["average_r"])
    if abs(gap) >= COIN_FLIP and average * gap < 0:
        notes.append("Average R is %+.3f all the same: the replays still open at Max Hold pull it the other way."
                     % average)
    return line, notes


# ---------------------------------------------------------------- the run

def time_machine(plan, config, source, now, days=60, count=10000, seed=19):
    """The plan replayed: the document `run --write` saves."""
    pair, fill_ms = plan["pair"], plan["fill_ms"]
    filters = fetch_pairs(source, [pair])[pair]["filters"]
    tick = filters["tick"]
    position = enter_plan(plan, config, filters)
    today = day_span(plan["day"])[0]
    past_days = [trading_day(today - back * DAY) for back in range(days, 0, -1)]
    # the bars before the first day are for its first slot, and for an ATR stop early in it
    rows = fetch_klines(source, pair, "5m", today - days * DAY - (ATR_BARS + 1) * BAR, fill_ms)
    by_open = {bar["open_ms"]: bar for bar in closed_bars(rows, "5m", fill_ms)}
    trigger = by_open.get(fill_ms - BAR)
    if not plan["by_hand"] and (trigger is None or trigger["c"] != plan["trigger"]):
        raise TimeMachineError("the plan's trigger %s is not the close of %s's %s bar on Binance: time the entry again "
                               "with /trader-entry" % (plain(plan["trigger"]), pair, iso(fill_ms - BAR)))
    pool, usable, left_out = build_pool(by_open, past_days)
    if len(usable) < MIN_DAYS:
        raise TimeMachineError("only %d usable days of %s in the %d before %s (a usable day has every 5-minute bar): "
                               "the Time Machine needs at least %d" % (len(usable), pair, days, plan["day"], MIN_DAYS))
    steps = [(open_ms, pool[minute_of_day(open_ms) // 5])
             for open_ms in range(fill_ms, fill_ms + plan["max_hold"] * 60_000, BAR)]
    results = replay(position, steps, plan["trigger"], count, seed)
    replays = dict({"count": count, "seed": seed, "bars": len(steps)}, **score(results))
    take_profit = plan["take_profit"] * position["exit_qty"] * (1 - config["maker_fee_pct"] / 100)
    risk = net_risk(position)
    reward_risk = (take_profit - position["cost"]) / risk
    line, notes = verdict(replays, reward_risk, plan["max_hold"])
    return {
        "created_by": "trader-timemachine", "created_ms": now, "source": "binance",
        "symbol": pair, "setup": plan["setup"], "day": plan["day"], "entered_ms": fill_ms,
        "trigger": plain(plan["trigger"]), "entry": canonical(plan["entry"], tick),
        "stop": canonical(plan["stop"], tick), "take_profit": canonical(plan["take_profit"], tick),
        "max_hold_minutes": plan["max_hold"], "stop_rule": plan["stop_rule"], "target_rule": plan["target_rule"],
        "costs": {name: plain(config[name]) for name in COSTS},
        "qty": canonical(position["qty"], filters["step"]), "net_risk": usdt_string(risk),
        "reward_risk": ratio_string(reward_risk),
        "pool": {"days": days, "usable": len(usable), "from": usable[0], "to": usable[-1], "left_out": left_out},
        "replays": replays, "bands": price_bands(steps, plan["trigger"], seed, tick),
        "past": past_check(plan, by_open, past_days, config, filters),
        "verdict": line, "notes": notes}


# ---------------------------------------------------------------- words

def describe_past(doc):
    past = doc["past"]
    if doc["setup"] == "orb":
        did = "the same breakout, stop and target rules on the %d New York weekdays" % past["days"]
    else:
        did = "a level has no meaning at older prices, so this buys at %s UTC on each of the %d days" % (
            iso(doc["entered_ms"])[11:16], past["days"])
    lines = ["Past check: %s of the last %d days, on their real bars." % (did, doc["pool"]["days"])]
    if past["traded"]:
        lines.append("  %d trades: %d take-profit, %d stop, %d still open at Max Hold. %d made money. Average R %+.3f." % (
            past["traded"], past["counts"]["take_profit"], past["counts"]["stop"], past["counts"]["open"],
            past["net_winners"], Decimal(past["average_r"])))
    else:
        lines.append("  No trades.")
    skipped = ["%d %s" % (past[key], words) for key, words in (
        ("no_trigger", "never triggered"), ("refused", "with a stop or target /trader-exit would refuse"),
        ("no_data", "with bars missing"), ("unfinished", "whose Max Hold had not run out yet")) if past[key]]
    if skipped:
        lines.append("  Days without a trade: %s." % ", ".join(skipped))
    return lines


def describe(doc):
    replays, pool = doc["replays"], doc["pool"]
    share, low, middle, high = replays["share_pct"], doc["bands"][-1][0], doc["bands"][-1][2], doc["bands"][-1][4]
    lines = [
        "Time Machine: %s long on Binance Spot, bought %s at up to %s, stop %s, take-profit %s, Max Hold %d minutes." % (
            doc["symbol"], iso(doc["entered_ms"]), doc["entry"], doc["stop"], doc["take_profit"], doc["max_hold_minutes"]),
        "{:,} replays of {} five-minute bars, seed {}. Each bar is one of {}'s own from the same time of day, on {} "
        "usable days, {} to {}.".format(replays["count"], replays["bars"], replays["seed"], doc["symbol"], pool["usable"],
                                        pool["from"], pool["to"]),
        "  Take-profit first  %6s%%" % share["take_profit"],
        "  Stop first         %6s%%" % share["stop"],
        "  Still open         %6s%%  sold at the market when Max Hold runs out" % share["open"],
        "  Made money         %6.2f%%  after fees and slippage" % (Decimal(100 * replays["net_winners"]) / replays["count"]),
        "  Average R          %+.3f   1R is the Net Risk; the take-profit pays %sR" % (
            Decimal(replays["average_r"]), doc["reward_risk"]),
        "  Price at Max Hold, had nothing sold: median %s, 90%% of paths between %s and %s." % (middle, low, high)]
    lines += describe_past(doc) + [doc["verdict"]] + doc["notes"]
    if pool["left_out"]:
        lines.append("Left out of the pool, with bars missing: %d days, %s to %s." % (
            len(pool["left_out"]), pool["left_out"][0], pool["left_out"][-1]))
    return lines + ["This is a simulation from %s's own recent bars, not a prediction. --seed %d repeats it."
                    % (doc["symbol"], replays["seed"])]


def render_chart(doc, height=17):
    """The bands as an ASCII fan chart: one column per bar, or per few bars on a long Max Hold."""
    entry, stop, take_profit = (Decimal(doc[key]) for key in ("entry", "stop", "take_profit"))
    every = (len(doc["bands"]) + CHART_COLUMNS - 1) // CHART_COLUMNS
    bands = [[Decimal(price) for price in band] for band in doc["bands"][::every]]
    low = min([band[0] for band in bands] + [stop])
    high = max([band[4] for band in bands] + [take_profit])
    step = (high - low) / (height - 1)

    def row(price):
        return int((high - price) / step + Decimal("0.5"))

    grid = [[" "] * len(bands) for _ in range(height)]
    for column, band in enumerate(bands):
        rows = [row(price) for price in band]
        for r in range(rows[4], rows[0] + 1):
            grid[r][column] = ":" if rows[3] <= r <= rows[1] else "."
        grid[rows[2]][column] = "*"
    marks = {row(entry): ("entry", doc["entry"])}
    for name, price in (("stop", stop), ("take-profit", take_profit)):
        marks[row(price)] = (name, doc[name.replace("-", "_")])
        grid[row(price)] = ["-" if mark == " " else mark for mark in grid[row(price)]]
    width = max(len(price) for _, price in marks.values())
    out = ["%s %s: where {:,} drawn paths went after the entry (seed %d)".format(BAND_PATHS)
           % (doc["symbol"], doc["day"], doc["replays"]["seed"])]
    for r in range(height):
        name, price = marks.get(r, ("", ""))
        out.append(("%*s |%s  %s" % (width, price, "".join(grid[r]), name)).rstrip())
    out.append(" " * width + " +" + "-" * len(bands))
    first, last = (iso(doc["entered_ms"] + minutes * 60_000)[11:16] for minutes in (0, doc["max_hold_minutes"]))
    out.append(" " * (width + 2) + first + last.rjust(max(6, len(bands) - 5)) + "  UTC")
    return out + ["* median   : middle half of the paths   . 90% of the paths   - stop and take-profit"]


# ---------------------------------------------------------------- command line

def write_file(path, text):
    """All of it or none of it."""
    folder = os.path.dirname(path)
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        raise TimeMachineError("can't write %s: %s" % (path, e))


def read_now(typed, offline):
    """The run's one moment: --now, or the real clock."""
    if typed is None:
        if offline:
            raise TimeMachineError("--offline needs --now")
        return now_ms()
    now = parse_moment(typed)
    if not offline and now > now_ms():
        raise TimeMachineError("--now is in the future")
    return now


def compute(a):
    days, count, seed = read_count(a.days, "--days", 365), read_count(a.replays, "--replays", 1000000), read_seed(a.seed)
    now = read_now(a.now, a.offline)
    plan, config = read_plan(a.plan, now), read_config(a.config)
    doc = time_machine(plan, config, FixtureSource(a.offline) if a.offline else HttpSource(), now, days, count, seed)
    if a.offline:
        doc["offline"] = os.path.basename(os.path.normpath(a.offline))
    return doc


def cmd_run(a):
    if a.write and not a.write.endswith(".json"):
        raise TimeMachineError("--write takes a .json file, not %r" % a.write)
    doc = compute(a)
    text = json.dumps(doc, indent=2)
    if a.write:
        write_file(a.write, text)
    if a.json:
        print(text)
        return 0
    print("\n".join(describe(doc)))
    if a.write:
        print("Wrote %s." % a.write)
    print("Nothing was placed. Next: size it with /trader-budget.")
    return 0


def cmd_chart(a):
    doc = read_file(a.from_path) if a.from_path else compute(a)
    try:
        lines = render_chart(doc) + [doc["verdict"]] + doc["notes"]
    except (ArithmeticError, IndexError, KeyError, TypeError, ValueError, BlockError):
        raise TimeMachineError("%s is not a Time Machine result: make one with timemachine.py run --write" % a.from_path)
    print("\n".join(lines))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Time Machine (trader-timemachine): replay a planned trade before you risk it.")
    sub = ap.add_subparsers(dest="cmd")
    for name, run, words in (("run", cmd_run, "replay the plan, and run its rule on past days"),
                             ("chart", cmd_chart, "ASCII fan chart of where the price could go")):
        p = sub.add_parser(name, help=words)
        p.set_defaults(run=run)
        p.add_argument("--plan", default="trader/plan.json", help="the exit plan (default trader/plan.json)")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--days", default="60", help="how many past days to draw from (default 60)")
        p.add_argument("--replays", default="10000", help="how many (default 10000)")
        p.add_argument("--seed", default="19", help="the same seed gives the same numbers (default 19)")
        p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
        p.add_argument("--now", help='as of this past moment: "2026-12-22 15:41Z" or "2026-12-22 10:41 NY"')
        if name == "run":
            p.add_argument("--write", nargs="?", const="trader/timemachine.json", metavar="FILE",
                           help="save the result (default trader/timemachine.json)")
            p.add_argument("--json", action="store_true")
        else:
            p.add_argument("--from", dest="from_path", nargs="?", const="trader/timemachine.json", metavar="FILE",
                           help="draw a saved result instead of running again")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return a.run(a)
    except (TimeMachineError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
