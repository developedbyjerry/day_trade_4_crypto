#!/usr/bin/env python3
"""Chart Scanner for trader-scanner: Opening Range breakouts and daily setups on Binance USDT Pairs.
Standard library only.

    python3 scan.py orb                               # Opening Range breakouts so far today
    python3 scan.py daily                             # daily setups through the last whole Trading Day
    python3 scan.py list                              # the scan list itself
    python3 scan.py orb --pairs BTCUSDT,SOLUSDT       # instead of the scan list
    python3 scan.py orb --now "2026-12-22 15:50Z"     # as it stood at a past moment (Z, +HH:MM or NY)
    python3 scan.py orb --offline tests/fixtures/binance/2026-12-25 --now "2026-12-24 15:50Z"

list      Every run scans the core five Pairs plus the top_n USDT Pairs by 24-hour
          volume (25), rebuilt each time. Those need min_24h_volume_usdt (50
          million), to be trading, to allow OPOCO, and to be no stablecoin,
          leveraged token or stock token (NVDAB). Your blocked Pairs are never on it. The settings
          are read from trader/config.json. The volumes are always Binance's
          latest, also when --now is in the past.

orb       The Opening Range is 09:30 to 09:45 New York time on New York weekdays:
          13:30 UTC in summer, 14:30 UTC in winter. The range high is the highest
          high of its three 5-minute bars. A breakout is the first completed bar
          after it that CLOSES above the range high, up to the end of the Trading
          Day (UTC). A Pair with a range bar missing is unusable. A bar missing
          later has no price, so nothing breaks out in it. Weekends have no
          Opening Range; stock-market holidays do, because crypto trades.

daily     Setups on daily closes, one bar per Trading Day (00:00 to 24:00 UTC):
            breakout_20d     the last close is above every close of the 20 before it
            bull_flag        up more than 10 % over the 10 Trading Days before the
                             last 5, then the last 5 closes inside a 5 % range
            reclaim_ma20     closed under the 20-day average, then closed above it
            oversold         RSI 14 (Wilder) under 30
            oversold_bounce  RSI 14 was under 30 the day before and the last close is up
          A Pair needs 30 whole Trading Days in a row, ending yesterday.

A bar counts only once it has closed: the forming bar is never read. Bars come from
Binance's keyless market-data host. Every time shown is UTC. --offline DIR reads
recorded Binance answers instead, and needs --now.

A scan is a list of charts that match a rule, not a list of Coins to buy.
Exit code 0 when the scan found something, 1 when it did not or could not run.
"""

import argparse
import json
import os
import re
import sys
from decimal import Decimal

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


CORE_PAIRS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT")
DEFAULTS = {"top_n": 25, "min_24h_volume_usdt": 50_000_000, "blocked": []}
INFO_PAGE = 100      # Pairs asked about in one exchangeInfo request
# pegged to a currency: these, and any name with USD or EUR in it (USDC, FDUSD, USD1, EURI...)
STABLECOINS = ("DAI", "U")
LEVERAGED_ENDINGS = ("UP", "DOWN", "BULL", "BEAR")  # BTCUP, XRPBEAR
# Binance's stock and fund tokens are the ticker and a B (NVDAB, SOXLB). These are the Coins that end in B
# (2026-12-25): a new one stays off the list until it is added here, so a new stock never gets on
COINS_ENDING_IN_B = ("ARB", "BB", "BNB", "CKB", "DGB", "SHIB", "TRB", "YB")
DAILY_SPAN = 90      # Trading Days read for the daily setups
MIN_DAILY_BARS = 30  # whole Trading Days in a row a Pair needs
NOTE = "A scan is a list of charts that match a rule, not a list of Coins to buy."
SETUPS = {
    "breakout_20d": "20-day closing-high breakout",
    "bull_flag": "bull flag",
    "reclaim_ma20": "reclaimed the 20-day average",
    "oversold": "oversold (RSI under 30)",
    "oversold_bounce": "oversold bounce",
}


class ScanError(Exception):
    pass


def plain(number):
    """A price as a Decimal String, without the zeros Binance pads it with."""
    return decimal_string(number.normalize())


# ---------------------------------------------------------------- the scan list

def read_config(path):
    """The scan list's settings from trader/config.json, or the defaults for those it does not set."""
    config = dict(DEFAULTS)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = load_json(fh.read())
        except (OSError, UnicodeDecodeError, BlockError) as e:
            raise ScanError("can't read %s: %s" % (path, e))
        if not isinstance(doc, dict):
            raise ScanError("can't read %s: it is not a JSON object" % path)
        config.update((key, doc[key]) for key in DEFAULTS if key in doc)
    if type(config["top_n"]) is not int or config["top_n"] < 0:
        raise ScanError("top_n in %s must be a whole number of 0 or more" % path)
    try:
        config["min_24h_volume_usdt"] = parse_decimal(config["min_24h_volume_usdt"])
    except BlockError as e:
        raise ScanError("min_24h_volume_usdt in %s: %s" % (path, e))
    if config["min_24h_volume_usdt"] < 0:
        raise ScanError("min_24h_volume_usdt in %s must be 0 or more" % path)
    if not isinstance(config["blocked"], list) or not all(isinstance(pair, str) for pair in config["blocked"]):
        raise ScanError("blocked in %s must be a list of Pairs" % path)
    config["blocked"] = [pair.upper() for pair in config["blocked"]]
    return config


def is_stablecoin(base):
    return base in STABLECOINS or "USD" in base or "EUR" in base


def is_leveraged(base, listed):
    """BTCUP is one because BTC is a listed Coin. JUP is not: there is no J."""
    return base in ("BULL", "BEAR") or any(
        base.endswith(end) and base[:-len(end)] + "USDT" in listed for end in LEVERAGED_ENDINGS)


def is_stock_token(base):
    return base.endswith("B") and base not in COINS_ENDING_IN_B


def newest_close(tickers):
    return max((t["close_ms"] for t in tickers.values()), default=None)


def most_traded(source, tickers, config):
    """The top_n Pairs by 24-hour volume that pass every rule of the scan list."""
    newest = newest_close(tickers)
    ranked = [pair for pair, t in sorted(tickers.items(), key=lambda item: -item[1]["quote_volume"])
              if is_pair(pair) and t["quote_volume"] >= config["min_24h_volume_usdt"]
              # a delisted Pair keeps its last ticker, and exchangeInfo refuses a request that names it
              and newest - t["close_ms"] < BAR_MS["1d"]
              and pair not in config["blocked"]
              and not is_stablecoin(pair[:-4]) and not is_stock_token(pair[:-4])
              and not is_leveraged(pair[:-4], tickers)]
    top = []
    while ranked and len(top) < config["top_n"]:
        page, ranked = ranked[:INFO_PAGE], ranked[INFO_PAGE:]
        info = fetch_pairs(source, page)
        top += [pair for pair in page if info[pair]["status"] == "TRADING" and info[pair]["opo_allowed"]]
    return top[:config["top_n"]]


def build_scan_list(source, config):
    """The core five, whatever their volume or status, then the rest of the most traded Pairs. Only
    the trader's own blocked list takes a core Pair off."""
    tickers = fetch_24hr(source)
    pairs = [pair for pair in CORE_PAIRS if pair not in config["blocked"]]
    pairs += [pair for pair in most_traded(source, tickers, config) if pair not in pairs]
    if not pairs:
        raise ScanError("The scan list is empty: the core five are blocked and no other Pair passes its rules.")
    return {"top_n": config["top_n"], "min_24h_volume_usdt": usdt_string(config["min_24h_volume_usdt"]),
            "volume_to_ms": newest_close(tickers),
            "pairs": [{"symbol": pair, "volume_usdt": usdt_string(tickers[pair]["quote_volume"])
                       if pair in tickers else None} for pair in pairs]}


def print_list(doc):
    print("Scan list: the core five, and the top %d USDT Pairs with at least %s USDT of 24-hour volume." % (
        doc["top_n"], "{:,.2f}".format(Decimal(doc["min_24h_volume_usdt"]))))
    print("%d Pairs%s:" % (len(doc["pairs"]), ", volume up to %s" % iso(doc["volume_to_ms"])
                           if doc["volume_to_ms"] is not None else ""))
    for p in doc["pairs"]:
        print("  %-12s %s" % (p["symbol"], "%20s USDT" % "{:,.2f}".format(Decimal(p["volume_usdt"]))
                              if p["volume_usdt"] else "no 24-hour volume"))


# ---------------------------------------------------------------- Opening Range breakouts

def opening_range_to_scan(now):
    """(day, range start, range end) for today's Opening Range, once a bar after it has closed."""
    day = trading_day(now)
    window = opening_range(day)
    if window is None:
        raise ScanError("There is no Opening Range today: %s (UTC) is a weekend day." % day)
    first_close = window[1] + BAR_MS["5m"]
    if now < first_close:
        raise ScanError("It is %s: the Opening Range runs %s to %s, and the first bar after it closes at %s. "
                        "Run orb again then." % (iso(now), iso(window[0]), iso(window[1]), iso(first_close)))
    return (day,) + window


def find_breakout(bars, start, end):
    """(hit or None, why the Pair is unusable or None) from closed 5-minute bars, oldest first."""
    in_range = [b for b in bars if start <= b["open_ms"] < end]
    want = (end - start) // BAR_MS["5m"]
    if len(in_range) != want:
        return None, "%d of %d Opening Range bars" % (len(in_range), want)
    high, low = max(b["h"] for b in in_range), min(b["l"] for b in in_range)
    for b in bars:
        if b["open_ms"] >= end and b["c"] > high:
            return {"setups": ["orb"], "price": plain(b["c"]), "range_high": plain(high), "range_low": plain(low),
                    "closed_ms": b["open_ms"] + BAR_MS["5m"],
                    "pct_over": round(float((b["c"] / high - 1) * 100), 2)}, None
    return None, None


def scan_orb(source, pairs, now):
    day, start, end = opening_range_to_scan(now)
    hits, unusable = [], {}
    for pair in pairs:
        bars = closed_bars(fetch_klines(source, pair, "5m", start, now), "5m", now)
        hit, why = find_breakout(bars, start, end)
        if why:
            unusable[pair] = why
        elif hit:
            hits.append(dict({"symbol": pair}, **hit))
    hits.sort(key=lambda h: h["closed_ms"])  # stable: the scan list's order within one bar
    return {"mode": "orb", "day": day, "opening_range": {"start_ms": start, "end_ms": end},
            "unusable": unusable, "hits": hits}


def print_orb(doc):
    window = doc["opening_range"]
    print("Opening Range breakouts as of %s, Binance 5-minute bars." % iso(doc["created_ms"]))
    print("Opening Range %s to %s (09:30 to 09:45 New York time)." % (iso(window["start_ms"]), iso(window["end_ms"])))
    print("%d of %d Pairs closed a bar above the range high%s" % (len(doc["hits"]), doc["scanned"],
                                                                  ":" if doc["hits"] else "."))
    for h in doc["hits"]:
        print("  %s  %-10s %12s  range %s to %s  %+.2f%% over" % (
            iso(h["closed_ms"]), h["symbol"], h["price"], h["range_low"], h["range_high"], h["pct_over"]))


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    """Wilder's RSI of closes, oldest first."""
    moves = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(m, 0) for m in moves[:n]) / Decimal(n)
    loss = sum(max(-m, 0) for m in moves[:n]) / Decimal(n)
    for m in moves[n:]:
        gain = (gain * (n - 1) + max(m, 0)) / n
        loss = (loss * (n - 1) + max(-m, 0)) / n
    return 100 - 100 / (1 + gain / loss) if loss else Decimal(100)


def find_setups(closes):
    """(the setups the last close matches, its RSI), from at least MIN_DAILY_BARS closes, oldest first."""
    last, before = closes[-1], closes[-2]
    flag = closes[-5:]
    rsi_last, rsi_before = rsi(closes), rsi(closes[:-1])
    found = {
        "breakout_20d": last > max(closes[-21:-1]),
        "bull_flag": (closes[-6] / closes[-16] > Decimal("1.10")
                      and (max(flag) - min(flag)) / last < Decimal("0.05")),
        "reclaim_ma20": before < sum(closes[-21:-1]) / 20 and last > sum(closes[-20:]) / 20,
        "oversold": rsi_last < 30,
        "oversold_bounce": rsi_before < 30 and last > before,
    }
    return [name for name in SETUPS if found[name]], rsi_last


def unbroken_days(bars, end_ms):
    """The run of daily bars with no Trading Day missing that ends at end_ms."""
    run = []
    for b in reversed(bars):
        if b["open_ms"] + BAR_MS["1d"] != end_ms:
            break
        run.append(b)
        end_ms = b["open_ms"]
    return run[::-1]


def scan_daily(source, pairs, now):
    today, _ = day_span(trading_day(now))
    found, unusable = [], {}
    for pair in pairs:
        rows = fetch_klines(source, pair, "1d", today - DAILY_SPAN * BAR_MS["1d"], now)
        bars = unbroken_days(closed_bars(rows, "1d", now), today)
        if len(bars) < MIN_DAILY_BARS:
            unusable[pair] = "%d whole Trading Days in a row, needs %d" % (len(bars), MIN_DAILY_BARS)
            continue
        setups, last_rsi = find_setups([b["c"] for b in bars])
        if setups:
            found.append((bars[-1]["v_usdt"], {
                "symbol": pair, "setups": setups, "price": plain(bars[-1]["c"]),
                "rsi": round(float(last_rsi), 1), "volume_usdt": usdt_string(bars[-1]["v_usdt"])}))
    found.sort(key=lambda f: -f[0])  # most traded first
    return {"mode": "daily", "day": trading_day(today - 1), "unusable": unusable, "hits": [h for _, h in found]}


def print_daily(doc):
    print("Daily setups through the Trading Day %s, Binance daily closes." % doc["day"])
    print("%d of %d Pairs matched a setup%s" % (len(doc["hits"]), doc["scanned"],
                                                ", most traded first:" if doc["hits"] else "."))
    for h in doc["hits"]:
        print("  %-10s %12s  RSI %5.1f  %s" % (h["symbol"], h["price"], h["rsi"],
                                               ", ".join(SETUPS[s] for s in h["setups"])))


# ---------------------------------------------------------------- command line

def is_pair(text):
    return re.fullmatch(r"[A-Z0-9]+USDT", text) is not None


def read_pairs(text):
    """--pairs -> the Pairs to scan, each once."""
    pairs = []
    for pair in re.split(r"[,\s]+", text.upper().strip(", ")):
        if not is_pair(pair):
            raise ScanError("Not a USDT Pair: %r (write them like BTCUSDT,ETHUSDT)" % pair)
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def read_now(typed, offline, clock):
    """The run's one moment: --now, or the clock on a live run (None offline)."""
    if not typed:
        if offline:
            raise ScanError("--offline needs --now")
        return clock
    now = parse_moment(typed)
    if clock is not None and now > clock:
        raise ScanError("--now is in the future: it is %s" % iso(clock))
    return now


def write_json(path, doc):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


COMMANDS = {  # name: (scan, print, help)
    "orb": (scan_orb, print_orb, "Opening Range breakouts so far today"),
    "daily": (scan_daily, print_daily, "setups on daily closes through the last whole Trading Day"),
}


def new_doc(a, now):
    doc = {"created_by": "trader-scanner", "created_ms": now, "source": "binance"}
    if a.offline:
        doc["offline"] = os.path.basename(os.path.normpath(a.offline))
    return doc


def run_list(a, source, now):
    doc = dict(new_doc(a, now), **build_scan_list(source, read_config(a.config)))
    if a.json:
        print(json.dumps(doc, indent=2))
    else:
        print_list(doc)
    return 0


def run(a, source, now):
    scan, show, _ = COMMANDS[a.cmd]
    if a.cmd == "orb":
        opening_range_to_scan(now)  # no range to scan: say so before asking Binance for a list
    config = read_config(a.config)
    if a.pairs is None:
        scan_list = build_scan_list(source, config)
        pairs = [p["symbol"] for p in scan_list.pop("pairs")]
    else:
        scan_list, pairs = None, read_pairs(a.pairs)
        for pair in pairs:
            if pair in config["blocked"]:
                raise ScanError("%s is on your blocked list in %s" % (pair, a.config))
    found = scan(source, pairs, now)
    doc = dict(new_doc(a, now), pairs=pairs, scan_list=scan_list,
               scanned=len(pairs) - len(found["unusable"]), note=NOTE, **found)
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(doc, indent=2))
    else:
        show(doc)
        if scan_list:
            print("Scan list: %s." % ", ".join(pairs))
        for pair, why in doc["unusable"].items():
            print("  not scanned, %s: %s" % (pair, why))
        if not a.no_write:
            print("Wrote %s (mode %s, %d hit%s)." % (a.out, a.cmd, len(doc["hits"]),
                                                     "" if len(doc["hits"]) == 1 else "s"))
        print(NOTE + (" Next: pick one chart, then /trader-news and /trader-entry." if doc["hits"] else ""))
    return 0 if doc["hits"] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Chart Scanner (trader-scanner): Opening Range breakouts and daily setups on Binance USDT Pairs.")
    sub = ap.add_subparsers(dest="cmd")
    for name, (_, _, about) in COMMANDS.items():
        p = sub.add_parser(name, help=about)
        p.add_argument("--pairs", help="comma-separated Pairs instead of the scan list")
        p.add_argument("--now", help='scan as of this past moment: "2026-12-22 15:50Z" or "2026-12-22 10:50 NY"')
        p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
        p.add_argument("--config", default="trader/config.json", help="top_n, min_24h_volume_usdt and blocked")
        p.add_argument("--out", default="trader/watchlist.json")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--json", action="store_true")
    p = sub.add_parser("list", help="the scan list itself: the core five and the most traded USDT Pairs")
    p.add_argument("--now", help="with --offline: the moment of the recording")
    p.add_argument("--json", action="store_true")
    p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
    p.add_argument("--config", default="trader/config.json", help="top_n, min_24h_volume_usdt and blocked")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        now = read_now(a.now, a.offline, None if a.offline else now_ms())
        source = FixtureSource(a.offline) if a.offline else HttpSource()
        return run_list(a, source, now) if a.cmd == "list" else run(a, source, now)
    except (ScanError, BlockError) as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
