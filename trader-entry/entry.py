#!/usr/bin/env python3
"""Entry Timer for trader-entry: watches a setup bar by bar and says the moment to get in.
Standard library only. Long only. It never places an order.

    python3 entry.py check BTCUSDT                     # Opening Range breakout: waiting, triggered or expired
    python3 entry.py check BTCUSDT --write             # also save trader/entry.json for trader-exit
    python3 entry.py check BTCUSDT --setup level --level 48250     # first close above a price, any day
    python3 entry.py check BTCUSDT --min-volume-x 1.5  # the trigger bar needs 1.5x the range's average volume
    python3 entry.py watch BTCUSDT --until 18:00       # one line per closed bar, stops on the trigger
    python3 entry.py watchlist                         # every Pair in trader/watchlist.json
    python3 entry.py check BTCUSDT --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:40Z"

orb       The Opening Range is 09:30 to 09:45 New York time on New York weekdays:
          13:30 UTC in summer, 14:30 UTC in winter. The trigger is the first
          completed 5-minute bar after it that CLOSES above the range high. A
          wick above, or a close level with it, is not one. Refused on weekends.
level     The first completed bar of the Trading Day (UTC) that closes above
          --level. Works every day.

A trigger's time is its bar's close and its price is that close. A setup lasts until
the Trading Day ends at 00:00 UTC. Statuses: waiting, triggered, expired, and no-data
(an Opening Range bar is missing, so its high is unknown).

trader/config.json (optional): "no_entries_before" and "no_entries_after", quiet hours
as UTC HH:MM, or null for none. A bar that closes in them is no trigger.

A bar counts only once it has closed. Bars come from Binance's keyless market-data
host. Every time shown is UTC. --offline DIR reads recorded Binance answers instead,
and needs --now. watch with --now replays from that moment without waiting.

Exit code 0 on a trigger (watchlist: at least one), 1 otherwise or when it could not run.
"""

import argparse
import json
import os
import re
import sys
import time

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
MINUTE = 60_000      # these are all in milliseconds
GRACE = 2_000        # how long after a bar closes watch asks for it
RETRY = 30_000       # how soon it asks again when the bar is late or the read failed
LATE = 60_000        # how long a missing bar may still be on its way
MAX_FAILURES = 5     # reads in a row
NETWORK_FAILURES = ("can't reach ", "can't resolve ")  # worth another try; a refusal by Binance never is


class EntryError(Exception):
    pass


def plain(number):
    """A price as a Decimal String, without the zeros Binance pads it with."""
    return decimal_string(number.normalize())


def hhmm(ms):
    """A bar's name: its open time, 15:35."""
    return iso(ms)[11:16]


def pct_over(price, level):
    return round(float((price / level - 1) * 100), 2)


# ---------------------------------------------------------------- the rule

def setup_window(rule, day):
    """(the first bar's open, the first bar that can trigger, the moment the setup expires)."""
    start, end = day_span(day)
    if rule["after"] is not None:
        end = start + rule["after"] * MINUTE
    if rule["setup"] == "level":
        return start, start, end
    window = opening_range(day)
    if window is None:
        raise EntryError("There is no Opening Range today: %s (UTC) is a weekend day." % day)
    return window + (end,)


def judge(bar, rule, level, average):
    """(whether this closed bar is an entry, what its close says) against the level."""
    name = "the range high" if rule["setup"] == "orb" else "the level"
    gap = level - bar["c"]
    if gap == 0:
        return False, "level with %s %s" % (name, plain(level))
    if gap > 0:
        return False, "%s under %s %s (%+.2f%%)" % (plain(gap), name, plain(level), pct_over(bar["c"], level))
    above = "above %s %s (%+.2f%%)" % (name, plain(level), pct_over(bar["c"], level))
    if rule["before"] is not None and bar["open_ms"] + BAR < day_span(bar["day"])[0] + rule["before"] * MINUTE:
        return False, "%s, but no entries before %02d:%02d UTC (config)" % ((above,) + divmod(rule["before"], 60))
    if rule["min_volume_x"] is not None and bar["v"] < rule["min_volume_x"] * average:
        return False, "%s, but on %.2fx the range's average volume, under your %sx" % (
            above, bar["v"] / average, plain(rule["min_volume_x"]))
    return True, above


def time_entry(pair, bars, forming, rule, day, now):
    """(the setup's state at `now`, what each bar says) from the day's closed bars, oldest first."""
    start, first, end = setup_window(rule, day)
    state = {"symbol": pair, "setup": rule["setup"], "day": day, "status": "waiting", "reason": "",
             "level": None, "opening_range": None, "trigger": None, "last": None,
             "forming": forming and {"open_ms": forming["open_ms"], "closes_ms": forming["open_ms"] + BAR}}
    level, average, says = rule["level"], None, []
    in_range, want = [b for b in bars if b["open_ms"] < first], (first - start) // BAR
    for count in range(1, len(in_range) + 1):
        says.append("Opening Range %s: high %s, low %s" % (
            "set" if count == want else "so far", plain(max(b["h"] for b in in_range[:count])),
            plain(min(b["l"] for b in in_range[:count]))))
    if want and len(in_range) == want:
        level, average = max(b["h"] for b in in_range), sum(b["v"] for b in in_range) / want
        state["opening_range"] = {"start_ms": start, "end_ms": first, "high": plain(level),
                                  "low": plain(min(b["l"] for b in in_range))}
    for b in bars[len(in_range):]:
        closed = b["open_ms"] + BAR
        is_entry, words = (False, "with no range high to beat") if level is None else judge(b, rule, level, average)
        says.append(words)
        if is_entry and closed < end and not state["trigger"]:
            state["trigger"] = {"open_ms": b["open_ms"], "closed_ms": closed, "price": plain(b["c"]),
                                "pct_over": pct_over(b["c"], level),
                                "volume_x": round(float(b["v"] / average), 2) if average else None}
            state.update(status="triggered", reason="the %s bar closed %s" % (hhmm(b["open_ms"]), words))
    if level is not None:
        state["level"] = plain(level)
        if bars:
            state["last"] = {"open_ms": bars[-1]["open_ms"], "close": plain(bars[-1]["c"]),
                             "pct_over": pct_over(bars[-1]["c"], level)}
    if state["trigger"]:
        return state, says
    if level is None and now >= first:
        state.update(status="no-data", reason="%d of %d Opening Range bars: the range high is unknown" % (
            len(in_range), want))
    elif now >= end:
        state.update(status="expired", reason="nothing triggered before %s, when %s" % (
            iso(end), "the Trading Day ended" if rule["after"] is None else "your quiet hours began (config)"))
    elif now < start:
        state["reason"] = "the Opening Range runs %s to %s" % (iso(start), iso(first))
    elif now < first:
        state["reason"] = "the Opening Range is forming: %d of %d bars closed, set at %s" % (
            len(in_range), want, iso(first))
    elif not bars:
        state["reason"] = "no bar has closed yet today"
    else:
        state["reason"] = "the " + bar_line(bars[-1], says[-1])
    return state, says


def bar_line(bar, says):
    return "%s bar closed at %s, %s" % (hhmm(bar["open_ms"]), plain(bar["c"]), says)


def read_setup(source, pair, rule, day, now):
    """(the setup's state at `now`, what each bar says, the day's closed bars)."""
    start, _, _ = setup_window(rule, day)
    rows = fetch_klines(source, pair, "5m", start, min(now, day_span(day)[1]))
    bars = closed_bars(rows, "5m", now)
    return (*time_entry(pair, bars, forming_bar(rows, "5m", now), rule, day, now), bars)


# ---------------------------------------------------------------- watch

class LiveClock(object):
    """The real clock. Naps are short, so a computer that slept catches up as soon as it wakes."""

    def __init__(self, now=now_ms, sleep=time.sleep):
        self.now, self._sleep = now, sleep

    def sleep_until(self, moment):
        left = moment - self.now()
        while left > 0:
            self._sleep(min(30, left / 1000))
            left = moment - self.now()


class ReplayClock(object):
    """A clock that jumps instead of waiting, up to the present when the data is live."""

    def __init__(self, start, present):
        self._now, self._present = start, present

    def now(self):
        return self._now

    def sleep_until(self, moment):
        if self._present is not None and self._now >= self._present:
            raise EntryError("The replay reached the present: run watch without --now to go on watching.")
        self._now = moment if self._present is None else min(moment, self._present)


def watch(source, clock, pair, rule, emit, until=None, max_failures=MAX_FAILURES):
    """One line per closed bar until the setup triggers, expires or reaches --until.
    Returns (its last state, the moment of it)."""
    day = trading_day(clock.now())
    start, first, end = setup_window(rule, day)
    seen, failures = None, 0
    while True:
        now = clock.now()
        try:
            state, says, bars = read_setup(source, pair, rule, day, now)
        except BlockError as e:
            failures += 1
            if seen is None or failures >= max_failures or not str(e).startswith(NETWORK_FAILURES):
                raise
            emit("%s  %s. Trying again." % (iso(now), e))
            clock.sleep_until(now + RETRY)
            continue
        failures = 0
        behind = now >= start + BAR and (not bars or bars[-1]["open_ms"] + 2 * BAR <= now)
        if state["status"] == "no-data" and now < first + LATE:
            behind = True
        over = state["status"] in ("triggered", "expired") or (state["status"] == "no-data" and not behind)
        if seen is None:
            emit("\n".join(heading(state, now)))
        else:
            for bar, words in zip(bars, says):
                if bar["open_ms"] > seen:
                    emit(bar_line(bar, words))
        if seen is None or over:
            emit("\n".join(verdict(state, now)))
        if over:
            return state, now
        if until is not None and now >= until + (LATE if behind else 0):
            emit("Stopped at --until %s without a trigger. Nothing was placed." % iso(until))
            return state, now
        seen = bars[-1]["open_ms"] if bars else 0
        wake = (max(now, start) // BAR + 1) * BAR + GRACE
        if behind:
            wake = min(wake, now + RETRY)
        clock.sleep_until(min([wake] + [stop + GRACE for stop in (until, end) if stop is not None and stop > now]))


# ---------------------------------------------------------------- words and files

def heading(state, now):
    setup = "Opening Range breakout" if state["setup"] == "orb" else "close above %s" % state["level"]
    lines = ["%s  %s on Binance 5-minute bars, as of %s." % (state["symbol"], setup, iso(now))]
    window = state["opening_range"]
    if window:
        lines.append("Opening Range %s to %s: high %s, low %s." % (
            iso(window["start_ms"]), iso(window["end_ms"]), window["high"], window["low"]))
    return lines


def verdict(state, now):
    """What the state means for a person, in plain lines."""
    trigger = state["trigger"]
    if not trigger:
        lines = ["%s  %s." % (state["status"].upper().replace("-", " "), state["reason"])]
        if state["forming"] and state["status"] == "waiting":
            lines.append("The %s bar is still forming; it does not count until it closes at %s." % (
                hhmm(state["forming"]["open_ms"]), iso(state["forming"]["closes_ms"])))
        return lines
    lines = ["TRIGGERED %s at %s: %s." % (iso(trigger["closed_ms"]), trigger["price"], state["reason"])]
    late = now - trigger["closed_ms"]
    if late < BAR:
        lines.append("This is the moment to get in, if you take the trade. Nothing was placed.")
    else:
        lines.append("That was %d minutes ago; the last close is %s (%s bar). A late entry is a different trade. "
                     "Nothing was placed." % (late // MINUTE, state["last"]["close"], hhmm(state["last"]["open_ms"])))
    lines.append("Next: set the stop and the take-profit BEFORE you buy, with /trader-exit.")
    return lines


def entry_doc(state, a, now):
    """trader/entry.json, and what --json prints."""
    doc = dict({"created_by": "trader-entry", "created_ms": now, "source": "binance"}, **state)
    if a.offline:
        doc["offline"] = os.path.basename(os.path.normpath(a.offline))
    return doc


def write_json(path, doc):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


# ---------------------------------------------------------------- command line

def read_pair(text):
    pair = str(text).upper()
    if not re.fullmatch(r"[A-Z0-9]+USDT", pair):
        raise EntryError("Not a USDT Pair: %r (write it like BTCUSDT)" % text)
    return pair


def read_above_zero(text, flag):
    try:
        number = parse_decimal(text)
    except BlockError as e:
        raise EntryError("%s: %s" % (flag, e))
    if number <= 0:
        raise EntryError("%s must be above 0" % flag)
    return number


def read_file(path):
    """A JSON file under trader/ -> a dict."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise EntryError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise EntryError("can't read %s: it is not a JSON object" % path)
    return doc


def read_quiet_hours(path):
    """(no_entries_before, no_entries_after) as UTC minutes since midnight, None when not set."""
    config, hours = read_file(path) if os.path.exists(path) else {}, []
    for key in ("no_entries_before", "no_entries_after"):
        try:
            hours.append(None if config.get(key) is None else parse_hhmm(config[key]))
        except BlockError as e:
            raise EntryError("%s in %s: %s" % (key, path, e))
    if None not in hours and hours[0] >= hours[1]:
        raise EntryError("no_entries_before must be earlier than no_entries_after in %s" % path)
    return hours


def read_rule(a):
    """The setup to time, from the flags and the config."""
    if a.setup == "level" and a.level is None:
        raise EntryError("--setup level needs --level PRICE")
    if a.setup == "orb" and a.level is not None:
        raise EntryError("--level is for --setup level: an Opening Range breakout's level is the range high")
    if a.setup == "level" and a.min_volume_x is not None:
        raise EntryError("--min-volume-x is for --setup orb: it compares with the Opening Range's volume")
    before, after = read_quiet_hours(a.config)
    return {"setup": a.setup, "before": before, "after": after,
            "level": None if a.level is None else read_above_zero(a.level, "--level"),
            "min_volume_x": None if a.min_volume_x is None else read_above_zero(a.min_volume_x, "--min-volume-x")}


def read_clock(typed, offline, present):
    """The run's one clock: a replay from --now, or the real one. present is None offline."""
    if not typed:
        if offline:
            raise EntryError("--offline needs --now")
        return LiveClock()
    now = parse_moment(typed)
    if present is not None and now > present:
        raise EntryError("--now is in the future: it is %s" % iso(present))
    return ReplayClock(now, present)


def cmd_check(a, source, clock):
    now = clock.now()  # read once, before the first request
    state, _, _ = read_setup(source, read_pair(a.pair), read_rule(a), trading_day(now), now)
    doc = entry_doc(state, a, now)
    if a.write:
        write_json(a.write, doc)
    if a.json:
        print(json.dumps(doc, indent=2))
    else:
        print("\n".join(heading(state, now) + verdict(state, now)))
        if a.write:
            print("Wrote %s (status %s)." % (a.write, state["status"]))
    return 0 if state["trigger"] else 1


def cmd_watch(a, source, clock):
    now, until = clock.now(), None
    if a.until is not None:
        until = day_span(trading_day(now))[0] + parse_hhmm(a.until) * MINUTE
        if until <= now:
            raise EntryError("--until %s is already past: a setup ends with its Trading Day, at 00:00 UTC" % iso(until))
    state, at = watch(source, clock, read_pair(a.pair), read_rule(a), lambda line: print(line, flush=True), until,
                      1 if a.now else MAX_FAILURES)  # a replay reads the same data again: retrying changes nothing
    if not state["trigger"]:
        return 1
    write_json(a.out, entry_doc(state, a, at))
    print("Wrote %s (status triggered)." % a.out)
    return 0


def read_watchlist(path):
    """(the Pairs trader-scanner found, when it wrote them or None)."""
    if not os.path.exists(path):
        raise EntryError("No watchlist at %s: run /trader-scanner first." % path)
    doc = read_file(path)
    hits, created = doc.get("hits"), doc.get("created_ms")
    if created is not None and type(created) is not int:
        raise EntryError("can't read %s: created_ms is %r" % (path, created))
    if not isinstance(hits, list) or not all(isinstance(h, dict) for h in hits):
        raise EntryError("can't read %s: hits is not a list of hits" % path)
    if not hits:
        raise EntryError("There are no hits in %s: the scanner found nothing to watch." % path)
    return [read_pair(h.get("symbol")) for h in hits], created


def cmd_watchlist(a, source, clock):
    now, rule, (pairs, created) = clock.now(), read_rule(a), read_watchlist(a.watchlist)
    if created is not None and trading_day(created) != trading_day(now):
        print("Note: the watchlist is from %s, not today. Run /trader-scanner for a new one." % trading_day(created),
              file=sys.stderr)
    states = [read_setup(source, pair, rule, trading_day(now), now)[0] for pair in pairs]
    triggered = sum(1 for s in states if s["trigger"])
    if a.json:
        print(json.dumps([entry_doc(s, a, now) for s in states], indent=2))
        return 0 if triggered else 1
    print("Opening Range breakouts on Binance 5-minute bars, as of %s." % iso(now))
    row = "%-10s  %-9s  %-20s  %12s  %12s  %12s  %s"
    print(row % ("PAIR", "STATUS", "CLOSED", "PRICE", "RANGE HIGH", "LAST", "LAST VS HIGH"))
    for s in states:
        trigger, last = s["trigger"], s["last"]
        print(row % (s["symbol"], s["status"], iso(trigger["closed_ms"]) if trigger else "-",
                     trigger["price"] if trigger else "-", s["level"] or "-", last["close"] if last else "-",
                     "%+.2f%%" % last["pct_over"] if last else "-"))
    print("%d of %d triggered. Nothing was placed. Next: pick one, then check it with --write." % (triggered, len(states)))
    return 0 if triggered else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Entry Timer (trader-entry): watches a setup bar by bar.")
    sub = ap.add_subparsers(dest="cmd")

    def command(name, run, about, one_pair=True):
        p = sub.add_parser(name, help=about)
        p.set_defaults(run=run, setup="orb", level=None)
        if one_pair:
            p.add_argument("pair", help="a USDT Pair, like BTCUSDT")
            p.add_argument("--setup", choices=["orb", "level"], default="orb")
            p.add_argument("--level", help="the price to close above (--setup level)")
        p.add_argument("--min-volume-x", help="the trigger bar's volume against the Opening Range bars' average")
        p.add_argument("--now", help='as of this past moment: "2026-12-22 15:40Z" or "2026-12-22 10:40 NY"')
        p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
        p.add_argument("--config", default="trader/config.json")
        return p

    p = command("check", cmd_check, "the setup's status right now")
    p.add_argument("--write", nargs="?", const="trader/entry.json", metavar="FILE",
                   help="save the answer (default trader/entry.json)")
    p.add_argument("--json", action="store_true")
    p = command("watch", cmd_watch, "one line per closed bar until it triggers or expires")
    p.add_argument("--until", metavar="HH:MM", help="stop at this UTC time of day")
    p.add_argument("--out", default="trader/entry.json", help="where a trigger is written")
    p = command("watchlist", cmd_watchlist, "check every Pair in trader/watchlist.json", one_pair=False)
    p.add_argument("--watchlist", default="trader/watchlist.json")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        clock = read_clock(a.now, a.offline, None if a.offline else now_ms())
        return a.run(a, FixtureSource(a.offline) if a.offline else HttpSource(), clock)
    except (EntryError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
