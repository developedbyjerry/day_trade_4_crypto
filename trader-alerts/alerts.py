#!/usr/bin/env python3
"""Price Alerts (trader-alerts): rings on Binance prices and the UTC clock. Standard library only.

    python3 alerts.py add --from-plan                       # stop, target and Max Hold from trader/plan.json
    python3 alerts.py add --symbol BTCUSDT --above 50000    # or --below, --stop, --target; --rearm rings it again
    python3 alerts.py add --symbol ETHUSDT --pct 5          # a move over 24 hours; --direction up or down
    python3 alerts.py add --at 14:25 --label "New York opens in 5 minutes"      # a UTC time
    python3 alerts.py check                                 # rings what hit; exit 0 when something rang
    python3 alerts.py quote BTCUSDT                         # the last price; --holdings, --write
    python3 alerts.py list
    python3 alerts.py reset btcusdt-above-50000

A price rule rings once, then stays quiet until reset, or until the price crosses back when it has "rearm".
A 24-hour move rings at most once a Trading Day, and a UTC time once for each day's. Max Hold is counted from each open trade's entry
fill in trader/portfolio.json, whichever day it ends on, and rings once per trade. So do an open trade's own
stop and take-profit, through the plan's rules. An open trade that has no stop at the broker rings on every
check, with no rule for it, until it is closed. Nothing here sells anything.
Prices are Binance's ticker/price, moves its ticker/24hr. --offline DIR --now "2026-12-22 16:15Z" replays a
recording. It writes trader/alerts.json (the rules), trader/state/alerts.json (what rang) and trader/prices.json.
"""

import argparse
import json
import os
import re
import sys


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


PRICE_RULES = {"stop": "your stop ", "target": "your target ", "above": "", "below": ""}   # and what each calls its price
FALLING = ("stop", "below")
# what each rule type needs, and what it may also carry
RULES = {
    "stop": (("symbol", "price"), ("rearm", "note", "day", "trades")),
    "target": (("symbol", "price"), ("rearm", "note", "day", "trades")),
    "above": (("symbol", "price"), ("rearm", "note", "day")),
    "below": (("symbol", "price"), ("rearm", "note", "day")),
    "max_hold": (("symbol",), ()),
    "pct_move": (("symbol", "pct"), ("direction", "note", "day")),
    "time": (("at", "added_ms"), ("label", "day")),
}
DAY_MS = 86_400_000


class AlertError(Exception):
    pass


def plain(number):
    """A Decimal String without padding zeros."""
    return decimal_string(number.normalize())


def say(line, to=None):
    print(line.encode("ascii", "backslashreplace").decode("ascii"), file=to)   # any terminal can show it


def signed_pct(move):
    return ("+" if move > 0 else "") + plain(move) + "%"


# ---------------------------------------------------------------- the files

def read_file(path):
    """A JSON object under trader/, or None when there is no such file."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = load_json(fh.read())
    except (OSError, UnicodeDecodeError, BlockError) as e:
        raise AlertError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise AlertError("can't read %s: it is not a JSON object" % path)
    return doc


def write_file(path, doc):
    """Written whole or not at all."""
    try:
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=2) + "\n")
        os.replace(path + ".tmp", path)
    except OSError as e:
        raise AlertError("can't write %s: %s" % (path, e))


def read_pair(text):
    pair = str(text).upper()
    if not re.fullmatch(r"[A-Z0-9]+USDT", pair, re.ASCII):
        raise AlertError("not a USDT Pair: %r (write it like BTCUSDT)" % (text,))
    return pair


def read_above_zero(text, what):
    """A Decimal String -> its Decimal. A bare JSON number is refused."""
    if not isinstance(text, str):
        raise AlertError("%s is %s, not a number in quotes" % (what, text))
    try:
        number = parse_decimal(text)
    except BlockError as e:
        raise AlertError("%s: %s" % (what, e))
    if number <= 0 or abs(number.adjusted()) > 15:
        raise AlertError("%s must be above 0 and in range, not %s" % (what, text))
    return number


def check_rule(rule):
    """Refuse a rule that could not ring as written."""
    if not isinstance(rule, dict) or not isinstance(rule.get("id"), str) or not rule["id"] or "@" in rule["id"]:
        raise AlertError("every rule needs an id, without an @: %r" % (rule,))
    where = "rule %s" % rule["id"]
    if not isinstance(rule.get("type"), str) or rule["type"] not in RULES:
        raise AlertError("%s: no such type %r (there is %s)" % (where, rule.get("type"), ", ".join(sorted(RULES))))
    needs, may = RULES[rule["type"]]
    for key in needs:
        if key not in rule:
            raise AlertError("%s needs %r" % (where, key))
    for key in rule:
        if key not in ("id", "type") + needs + may:
            raise AlertError("%s: a %s rule has no %r" % (where, rule["type"], key))
    if "symbol" in rule and rule["symbol"] != read_pair(rule["symbol"]):
        raise AlertError("%s: write the Pair in capitals" % where)
    for key in ("price", "pct"):
        if key in rule:
            read_above_zero(rule[key], "%s: %s" % (where, key))
    if rule.get("direction", "up") not in ("up", "down"):
        raise AlertError("%s: direction must be up or down" % where)
    if type(rule.get("added_ms", 0)) is not int:
        raise AlertError("%s: added_ms must be a moment in Unix milliseconds" % where)
    for key in ("rearm", "trades"):
        if type(rule.get(key, False)) is not bool:
            raise AlertError("%s: %s must be true or false" % (where, key))
    try:
        if "day" in rule:
            day_span(rule["day"])
        if "at" in rule:
            parse_hhmm(rule["at"])
    except BlockError as e:
        raise AlertError("%s: %s" % (where, e))


def read_rules(path):
    doc = read_file(path) or {}
    rules = doc.get("rules", [])
    if not isinstance(rules, list):
        raise AlertError("can't read %s: rules is not a list" % path)
    try:
        for rule in rules:
            check_rule(rule)
    except AlertError as e:
        raise AlertError("can't use %s: %s" % (path, e))
    ids = [rule["id"] for rule in rules]
    for rule_id in ids:
        if ids.count(rule_id) > 1:
            raise AlertError("can't use %s: two rules have the id %s" % (path, rule_id))
    return rules


def read_state(path):
    """{rule id: when it rang}."""
    rung = (read_file(path) or {}).get("rung", {})
    if not isinstance(rung, dict) or not all(type(at) is int for at in rung.values()):
        raise AlertError("can't read %s: delete it, and every rule can ring again" % path)
    return rung


def read_trades(path):
    """([the broker's open positions], [what could not be read]). A bad one never keeps the other alerts quiet."""
    try:
        rows = (read_file(path) or {}).get("positions", [])
    except AlertError as e:
        return [], [str(e)]
    if not isinstance(rows, list):
        return [], ["can't read %s: positions is not a list" % path]
    trades, errors = [], []
    for row in rows:
        try:
            trade = {"symbol": read_pair(row["symbol"]), "list_id": row["order_list_id"],
                     "fill_ms": row["fill"]["fill_ms"], "minutes": row["max_hold_minutes"],
                     "stop": row["fill"]["stop"], "target": row["fill"]["take_profit"]}
            if (type(trade["fill_ms"]), type(trade["minutes"])) != (int, int) or (
                    trade["list_id"] is not None and type(trade["list_id"]) is not int):
                raise TypeError
            iso(trade["fill_ms"] + trade["minutes"] * 60_000)
            for name in ("stop", "target"):
                read_above_zero(trade[name], name)
            trades.append(trade)
        except (AlertError, BlockError, KeyError, TypeError):
            errors.append("a position in %s has no Pair, order list, entry fill, stop, take-profit or Max Hold to read, "
                          "so it is not watched" % path)
    return trades, errors


def rules_from_plan(plan, path):
    """The plan's stop and target, for the plan's Trading Day and then for every open trade's own, and Max Hold."""
    try:
        pair, day = read_pair(plan["symbol"]), plan["day"]
        day_span(day)
        for key in ("stop", "take_profit"):
            read_above_zero(plan[key], key)
    except (KeyError, AlertError, BlockError) as e:
        raise AlertError("can't use the plan in %s (%s): make a new one with trader-exit"
                         % (path, "no %s" % e if isinstance(e, KeyError) else e))
    name = "%s-plan-" % pair.lower()
    return [{"id": name + kind, "type": kind, "symbol": pair, "price": plan[key], "day": day, "trades": True}
            for kind, key in (("stop", "stop"), ("target", "take_profit"))] + [
        {"id": name + "max-hold", "type": "max_hold", "symbol": pair}]


# ---------------------------------------------------------------- what rings

def due_on(rule, day):
    """The moment a time rule is set for on a Trading Day."""
    return day_span(day)[0] + parse_hhmm(rule["at"]) * 60_000


def last_due(rule, now):
    """The latest moment, up to now, a time rule was set for: today's, or yesterday's before today's comes."""
    due = due_on(rule, trading_day(now))
    return due if due <= now else due - DAY_MS


def next_due(rule, now):
    if "day" in rule:
        return due_on(rule, rule["day"])
    due = due_on(rule, trading_day(now))
    return due if due >= now else due + DAY_MS


def trades_of(rule, trades):
    """The open trades a rule watches besides its own price: their levels hold whichever day they were entered."""
    if rule["type"] != "max_hold" and not rule.get("trades"):
        return []
    return [trade for trade in trades if trade["symbol"] == rule["symbol"]]


def is_its_day(rule, now):
    day = trading_day(last_due(rule, now) if rule["type"] == "time" else now)
    return rule.get("day", day) == day


def is_watched(rule, trades, now):
    return is_its_day(rule, now) or bool(trades_of(rule, trades))


def is_hit(rule, price, level):
    return price <= parse_decimal(level) if rule["type"] in FALLING else price >= parse_decimal(level)


def price_message(rule, price, level):
    return "%s is at %s, at or %s %s" % (rule["symbol"], plain(price),
                                         "below" if rule["type"] in FALLING else "above", level)


def is_key_of(key, rule_id):
    """Is this entry of the state the rule's? One per trade is "<rule id>@<entry fill>"."""
    return key == rule_id or key.rpartition("@")[0] == rule_id


def read_quotes(source, pairs, moving):
    """({pair: last price}, {pair: percent moved in 24 hours}, [errors]), the moves for the Pairs in `moving` only.
    One request reads every price on Binance, so a mistyped Pair spoils only itself."""
    prices, moves, errors = {}, {}, []
    try:
        if pairs:
            every = fetch_prices(source)
            prices = {pair: every[pair] for pair in pairs if pair in every}
            errors = ["Binance has no price for %s" % pair for pair in pairs if pair not in every]
        moving = [pair for pair in moving if pair in prices]
        if moving:
            moves = {pair: ticker["change_pct"] for pair, ticker in fetch_24hr(source, moving).items()}
    except BlockError as e:
        errors.append(str(e))
    return prices, moves, errors


def max_hold_message(trade, end):
    said = "Max Hold ran out for %s order list %s: bought %s, %d minutes ended %s. " % (
        trade["symbol"], json.dumps(trade["list_id"]), iso(trade["fill_ms"]), trade["minutes"], iso(end))
    said += ("It has NO STOP. " if trade["list_id"] is None else
             "Nothing was sold: its stop and take-profit keep working. ")
    return said + how_to_close(trade)


def how_to_close(trade):
    return "To close it: trader-broker's ticket.py flatten --symbol %s --order-list %s, then trader-risk and " \
           "your yes." % (trade["symbol"], "none" if trade["list_id"] is None else trade["list_id"])


def no_stop_rings(path):
    """One ring for each open trade whose exits are gone. No rule asks for it and the state never records it, so it
    rings on every check until the trade is closed. It needs only the Pair and the null order list: the rest of the
    position may be damaged, and read_trades says so."""
    try:
        rows = (read_file(path) or {}).get("positions", [])
    except AlertError:
        return []
    rings = []
    for row in rows if isinstance(rows, list) else []:
        try:
            if row["order_list_id"] is not None:
                continue
            pair = read_pair(row["symbol"])
        except (AlertError, BlockError, KeyError, TypeError):
            continue
        try:
            bought = "bought %s, and " % iso(row["fill"]["fill_ms"])
        except (BlockError, KeyError, TypeError):
            bought = ""
        rings.append({"id": pair.lower() + "-no-stop", "symbol": pair,
                      "message": "YOUR %s HAS NO STOP: %snothing sells it if the price falls. %s" % (
                          pair, bought, how_to_close({"symbol": pair, "list_id": None}))})
    return rings


def evaluate(rules, prices, moves, trades, rung, now):
    """([{id, symbol, message}], the new rung). Reads no file and no clock."""
    rung, rings = dict(rung), []

    def ring(rule, message, key=None):
        rings.append({"id": rule["id"], "symbol": rule.get("symbol", ""), "message": message})
        rung[key or rule["id"]] = now

    def noted(rule):
        return " (%s)." % rule["note"] if rule.get("note") else "."

    for rule in rules:
        rang, price = rung.get(rule["id"]), prices.get(rule.get("symbol"))
        its_trades = [(trade, "%s@%d" % (rule["id"], trade["fill_ms"])) for trade in trades_of(rule, trades)]
        if rule["type"] == "max_hold":
            for trade, key in its_trades:
                end = trade["fill_ms"] + trade["minutes"] * 60_000
                if now >= end and key not in rung:
                    ring(rule, max_hold_message(trade, end), key)
        elif rule["type"] == "time":
            due = last_due(rule, now)
            if due >= rule["added_ms"] and (rang is None or rang < due):
                ring(rule, "%s: set for %s, it is now %s." % (rule.get("label") or "time alert", iso(due), iso(now)))
        elif rule["type"] == "pct_move":
            move = moves.get(rule["symbol"])
            if move is None or (rang is not None and trading_day(rang) == trading_day(now)):
                continue
            way = "up" if move > 0 else "down"
            if abs(move) >= parse_decimal(rule["pct"]) and rule.get("direction", way) == way:
                ring(rule, "%s moved %s in 24 hours, to %s%s" % (
                    rule["symbol"], signed_pct(move), plain(price), noted(rule)))
        elif price is not None:
            for trade, key in its_trades:
                level = trade[rule["type"]]
                if is_hit(rule, price, level) and key not in rung:
                    ring(rule, price_message(rule, price, "the %s %s of order list %s." % (
                        rule["type"], level, json.dumps(trade["list_id"]))), key)
            if not is_its_day(rule, now):
                continue
            if not is_hit(rule, price, rule["price"]):
                if rule.get("rearm"):
                    rung.pop(rule["id"], None)
            elif rang is None and its_trades:
                rung[rule["id"]] = now   # the open trade speaks for itself, now and once it is recorded as closed
            elif rang is None:
                ring(rule, price_message(rule, price, PRICE_RULES[rule["type"]] + rule["price"] + noted(rule)))
    return rings, rung


# ---------------------------------------------------------------- commands

def cmd_add(a, source, now):
    rules, rung = read_rules(a.rules), read_state(a.state)
    today = trading_day(now)
    if a.from_plan:
        if any((a.symbol, a.id, a.note, a.label, a.day, a.rearm, a.direction)):
            raise AlertError("--from-plan takes everything from the plan: add your own rule on its own")
        plan = read_file(a.plan)
        if plan is None:
            raise AlertError("no plan at %s: run /trader-exit first" % a.plan)
        new = rules_from_plan(plan, a.plan)
        if not is_watched(new[0], read_trades(a.portfolio)[0], now):
            raise AlertError("the plan in %s is for %s, not today (%s), and no trade in its Pair is open"
                             % (a.plan, plan["day"], today))
        ids = [rule["id"] for rule in new]
        rules = [rule for rule in rules if rule["id"] not in ids]
        # a new plan's levels can ring again; what rang for an open trade stays rung, whatever is planned next
        rung = {key: at for key, at in rung.items() if key not in ids}
        write_file(a.state, {"rung": rung})
    else:
        new = [typed_rule(a, now)]
        if any(rule["id"] == new[0]["id"] for rule in rules):
            raise AlertError("there is already a rule %s (name this one with --id)" % new[0]["id"])
    write_file(a.rules, {"rules": rules + new})
    for rule in new:
        say("Added %s: %s" % (rule["id"], json.dumps(rule)))
        if rule["type"] == "time":
            print("It rings next at %s." % iso(next_due(rule, now)))
    return 0


def typed_rule(a, now):
    """The one rule the flags describe."""
    rule = {}
    for kind in PRICE_RULES:
        typed = getattr(a, kind)
        if typed is not None:
            price = decimal_string(read_above_zero(typed, "--" + kind))
            rule = {"id": "-".join((str(a.symbol).lower(), kind, price)), "type": kind, "price": price}
    if a.pct is not None:
        pct = plain(read_above_zero(a.pct, "--pct"))
        rule = {"id": "-".join([str(a.symbol).lower(), "pct_move", pct] + ([a.direction] if a.direction else [])),
                "type": "pct_move", "pct": pct}
    if a.at is not None:
        rule = {"id": "time-" + a.at.replace(":", ""), "type": "time", "at": a.at, "added_ms": now}
    if not rule:
        raise AlertError("give one of --from-plan, --stop, --target, --above, --below, --pct or --at")
    if a.symbol is not None:
        rule["symbol"] = read_pair(a.symbol)
    elif rule["type"] != "time":
        raise AlertError("a %s alert needs --symbol, like BTCUSDT" % rule["type"])
    for key in ("id", "rearm", "note", "day", "direction", "label"):
        if getattr(a, key):
            rule[key] = getattr(a, key)
    check_rule(rule)
    if "day" in rule and (next_due(rule, now) if rule["type"] == "time" else day_span(rule["day"])[1] - 1) < now:
        raise AlertError("%s is already over: the rule would never ring" % rule["day"])
    return rule


def cmd_list(a, source, now):
    rules, rung = read_rules(a.rules), read_state(a.state)
    if not rules:
        print("No rules yet.")
        return 1
    for rule in rules:
        rang = [iso(at) for key, at in rung.items() if is_key_of(key, rule["id"])]
        say("%-30s %s%s" % (rule["id"], json.dumps({key: rule[key] for key in rule if key != "id"}),
                              "  (rang %s)" % ", ".join(rang) if rang else ""))
    return 0


def cmd_reset(a, source, now):
    rung = read_state(a.state)
    left = {key: at for key, at in rung.items() if not is_key_of(key, a.id)}
    if len(left) == len(rung):
        print("%s has not rung: nothing to reset." % a.id)
        return 1
    write_file(a.state, {"rung": left})
    print("Re-armed %s." % a.id)
    return 0


def write_prices(path, prices, now):
    write_file(path, {"created_by": "trader-alerts", "as_of_ms": now, "source": "binance",
                      "prices": {pair: plain(price) for pair, price in prices.items()}})


def cmd_quote(a, source, now):
    pairs, errors = [read_pair(pair) for pair in a.pairs], []
    if a.holdings:
        trades, errors = read_trades(a.portfolio)
        plan = read_file(a.plan) or {}
        pairs += [trade["symbol"] for trade in trades] + ([read_pair(plan["symbol"])] if "symbol" in plan else [])
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        raise AlertError("which Pair? alerts.py quote BTCUSDT, or --holdings")
    prices, moves, problems = read_quotes(source, pairs, pairs)
    if not prices:
        raise AlertError("; ".join(problems))
    for pair, price in prices.items():
        print("%s %s%s" % (pair, plain(price), ", %s in 24 hours" % signed_pct(moves[pair]) if pair in moves else ""))
    for error in errors + problems:
        say("error: " + error)
    if a.write:
        write_prices(a.write, prices, now)
        print("Wrote %s." % a.write)
    return 0


def cmd_check(a, source, now):
    trades, errors = read_trades(a.portfolio)
    no_stop = no_stop_rings(a.portfolio)
    try:
        rules, before = read_rules(a.rules), read_state(a.state)
        if not rules:
            raise AlertError("no rules in %s: add some with alerts.py add --from-plan" % a.rules)
    except AlertError as e:
        if not no_stop:
            raise AlertError("; ".join([str(e)] + errors))
        rules, before = [], None   # a trade with no stop still rings; before None: leave the state file as it is
        errors.append(str(e))
    watched = [rule for rule in rules if is_watched(rule, trades, now)]
    pairs = sorted({rule["symbol"] for rule in watched if "price" in rule or "pct" in rule})
    prices, moves, problems = read_quotes(source, pairs, sorted({rule["symbol"] for rule in watched if "pct" in rule}))
    errors += problems
    rings, rung = evaluate(watched, prices, moves, trades, before or {}, now)
    rings = no_stop + rings
    if a.json:
        print(json.dumps({"now_ms": now, "rings": rings, "errors": errors}, indent=2))
    else:
        for alert in rings:
            say("ALERT " + alert["message"])
        if not rings:
            say("Nothing rang at %s. %d rule%s watched%s." % (
                iso(now), len(watched), "" if len(watched) == 1 else "s",
                "".join(", %s %s" % (pair, plain(price)) for pair, price in prices.items())))
        for error in errors:
            say("error: " + error)
    if not a.no_write:   # only now: an alert that was not shown must ring again
        if before is not None:
            save_rung(a.state, before, rung)
        if prices:
            try:
                write_prices(a.prices, prices, now)
            except AlertError as e:
                say("error: %s" % e, sys.stderr)
    return 0 if rings else 1


def save_rung(path, before, after):
    """Put this check's changes into the state as it is now: an add or a reset may have run during the check."""
    rung = {key: at for key, at in read_state(path).items() if key in after or key not in before}
    rung.update((key, at) for key, at in after.items() if before.get(key) != at)
    write_file(path, {"rung": rung})


# ---------------------------------------------------------------- command line

def main(argv=None):
    ap = argparse.ArgumentParser(description="Price Alerts (trader-alerts).")
    sub = ap.add_subparsers(dest="cmd")

    def command(name, run, about):
        p = sub.add_parser(name, help=about)
        p.set_defaults(run=run, offline=None, now=None)
        p.add_argument("--rules", default="trader/alerts.json")
        p.add_argument("--state", default="trader/state/alerts.json")
        p.add_argument("--portfolio", default="trader/portfolio.json")
        return p

    def offline(p):
        p.add_argument("--offline", metavar="DIR", help="recorded Binance answers instead of the network (needs --now)")
        p.add_argument("--now", help='with --offline: as of this moment, "2026-12-22 16:15Z"')

    p = command("add", cmd_add, "add a rule")
    one = p.add_mutually_exclusive_group()
    one.add_argument("--from-plan", action="store_true", help="the plan's stop, target and Max Hold")
    for kind in PRICE_RULES:
        one.add_argument("--" + kind, metavar="PRICE")
    one.add_argument("--pct", metavar="PERCENT", help="a move of this much over 24 hours, at most once a Trading Day")
    one.add_argument("--at", metavar="HH:MM", help="a UTC time, once for each day's")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--symbol", metavar="PAIR", help="like BTCUSDT")
    p.add_argument("--rearm", action="store_true", help="a price rule that can ring again once the price crossed back")
    p.add_argument("--day", metavar="YYYY-MM-DD", help="watch it on this Trading Day (UTC) only")
    p.add_argument("--direction", choices=["up", "down"], help="with --pct: that way only")
    p.add_argument("--label", help="with --at: what it says")
    p.add_argument("--note")
    p.add_argument("--id")
    p.add_argument("--now", help='as of this moment: "2026-12-22 15:41Z"')
    p = command("check", cmd_check, "check every rule, ring what hit (exit 0 when something rang)")
    p.add_argument("--prices", default="trader/prices.json", help="where the prices it read go")
    p.add_argument("--no-write", action="store_true", help="look only: whatever rings will ring again")
    p.add_argument("--json", action="store_true")
    offline(p)
    p = command("quote", cmd_quote, "the last prices")
    p.add_argument("pairs", nargs="*", metavar="PAIR")
    p.add_argument("--holdings", action="store_true", help="also the Pairs you hold and the one in your plan")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--write", nargs="?", const="trader/prices.json", metavar="FILE",
                   help="save them (default trader/prices.json)")
    offline(p)
    command("list", cmd_list, "the rules, and when each rang")
    p = command("reset", cmd_reset, "let a rule that rang ring again")
    p.add_argument("id")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        if a.cmd in ("check", "quote") and (a.offline is None) != (a.now is None):
            raise AlertError("--offline needs --now, and --now needs --offline: live prices are only ever now's")
        now = now_ms() if a.now is None else parse_moment(a.now)
        return a.run(a, FixtureSource(a.offline) if a.offline else HttpSource(), now)
    except (AlertError, BlockError) as e:
        say(str(e), sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
