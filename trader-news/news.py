#!/usr/bin/env python3
"""News monitor for trader-news. Standard library only.

Prints headlines for the Coins you watch, plus the 8-K filings of the Proxy Equities that go with
them, newest first and only what is new since the last check. Every time shown is UTC.

    python3 news.py                                  # the watch list, the plan and the portfolio
    python3 news.py --pairs BTCUSDT ETHUSDT
    python3 news.py --pairs BTCUSDT --all --hours 72  # everything in the last 3 days, seen or not
    python3 news.py --no-sec                          # headlines only

Your Pairs, when --pairs is not given: every hit in trader/watchlist.json (trader-scanner), the
Pair in trader/plan.json (trader-exit) and the positions in trader/portfolio.json.

Sources, all free and keyless:
  - https://cointelegraph.com/rss, https://decrypt.co/feed and https://www.theblock.co/rss.xml, one
    request each
  - https://feeds.finance.yahoo.com/rss/2.0/headline?s=<COIN>-USD&region=US&lang=en-US, one per Coin
  - SEC EDGAR's company Atom feed, one per Proxy Equity that goes with your Coins. SEC asks for a
    User-Agent with your name and email (sec_user_agent in trader/config.json, or SEC_USER_AGENT).
    Without one, filings are skipped with a note.

A headline counts for a Coin only when its title or description names it: Yahoo's feed for one Coin
also carries stories about others.

State: trader/state/news.json remembers what you have seen for 30 days, so an item shows once.
--offline DIR reads recorded feeds instead, and needs --now.

Exit codes: 0 something new, 1 nothing new, 2 an error (no headline source could be read, or wrong
input). Headlines are leads, not facts: open the story before acting. Not financial advice.
"""

import argparse
import datetime
import email.utils
import gzip
import hashlib
import html
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib


# --- shared: errors ---
class BlockError(Exception):
    """The one error a Shared Block raises: one plain line, printed by the script's main()."""
# --- end shared: errors ---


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


# --- shared: proxy-equities ---
# US-listed stocks and spot ETFs whose price follows crypto: context for Spot trades, never traded
PROXY_EQUITIES = ("COIN", "MSTR", "MARA", "RIOT", "HOOD", "IBIT", "FBTC", "ETHA")
# --- end shared: proxy-equities ---


# general crypto news: every story, whichever Coin it is about
PUBLISHERS = (("Cointelegraph", "https://cointelegraph.com/rss", "cointelegraph.xml"),
              ("Decrypt", "https://decrypt.co/feed", "decrypt.xml"),
              ("The Block", "https://www.theblock.co/rss.xml", "theblock.xml"))
YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s-USD&region=US&lang=en-US"
SEC_FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=%s&type=%s"
            "&dateb=&owner=include&count=10&output=atom")
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
PLACEHOLDER = "you@example.com"
USER_AGENT = "Mozilla/5.0 (compatible; day-trader-skill/3.0; +https://github.com/developedbyjerry/day_trade_4_crypto)"
HOUR_MS = 3_600_000
KEEP_MS = 30 * 24 * HOUR_MS
PROXY_COINS = {"MSTR": "BTC", "MARA": "BTC", "RIOT": "BTC", "IBIT": "BTC", "FBTC": "BTC",
               "ETHA": "ETH"}   # the Coin each follows; the rest (exchanges and brokers) follow crypto as a whole

# how headlines name a Coin besides its symbol. (?i:...) where the name is not also an everyday word
COIN_NAMES = {
    "BTC": r"(?i:bitcoins?)(?! Cash)", "BCH": r"[Bb]itcoin Cash",
    "ETH": r"(?i:ether(?:eum)?)(?! (?i:classic))", "ETC": r"(?i:ethereum classic)",
    "SOL": r"(?i:solana)", "XRP": r"(?i:ripple)", "ADA": r"(?i:cardano)", "BNB": r"Binance Coin",
    "DOGE": r"(?i:dogecoin)", "ZEC": r"(?i:zcash)", "LTC": r"(?i:litecoin)", "LINK": r"(?i:chainlink)",
    "DOT": r"(?i:polkadot)", "TRX": r"TRON|Tron", "AVAX": r"Avalanche(?! of)",
    "XLM": r"Stellar(?! (?i:quarter|year|month|week|results|earnings|performance|growth|run|start))", "TON": r"(?i:toncoin)",
    "SUI": r"Sui", "NEAR": r"Near Protocol", "UNI": r"(?i:uniswap)", "AAVE": r"Aave", "HYPE": r"(?i:hyperliquid)",
    "SHIB": r"(?i:shiba inu)", "PEPE": r"Pepe", "XMR": r"(?i:monero)", "ATOM": r"Cosmos", "APT": r"Aptos",
    "ARB": r"Arbitrum", "POL": r"Polygon", "HBAR": r"(?i:hedera)", "FIL": r"(?i:filecoin)", "TAO": r"(?i:bittensor)",
    "ENA": r"(?i:ethena)", "WLD": r"(?i:worldcoin)", "ONDO": r"Ondo", "TRUMP": r"(?i:trump (?:meme ?)?coin)",
}
# everyday or company words in capitals: these Coins need $, brackets or their Pair
WORDS = {"TRUMP", "NOT", "ONE", "ACT", "GAS", "WIN", "NOW", "ALT", "SEC", "CEO", "ETF", "USA", "THE"}

ITEMS_8K = {
    "1.01": "material agreement", "1.02": "agreement ended", "1.03": "bankruptcy",
    "1.05": "cybersecurity incident", "2.01": "acquisition or sale of assets",
    "2.02": "earnings results", "2.03": "new debt", "2.04": "debt acceleration",
    "2.05": "restructuring costs", "2.06": "impairment", "3.01": "delisting notice",
    "3.02": "unregistered share sale", "3.03": "shareholder rights change",
    "4.01": "auditor change", "4.02": "past financials no longer reliable",
    "5.01": "change in control", "5.02": "director or officer change",
    "5.03": "bylaws or fiscal year change", "5.07": "shareholder vote results",
    "7.01": "Regulation FD disclosure", "8.01": "other events", "9.01": "exhibits",
}
IMPORTANT_ITEMS = {"1.03", "1.05", "2.02", "2.04", "2.06", "3.01", "4.02", "5.01", "5.02"}
TAGS = [
    ("hack", r"(?i:\bhack(?!athon)|\bexploit|\bstolen\b|\bdrained?\b|\bbreach|\bphishing\b|\brug ?pull)"),
    ("halt", r"(?i:\bhalt(?:s|ed|ing)?\b|\boutage\b"
             r"|\b(?:suspend(?:s|ed|ing)?|paus(?:e[sd]?|ing)|fr(?:eezes?|eezing|oze)) (?:\w+ ){0,2}(?:withdrawals|deposits|trading)\b)"),
    ("regulatory", r"\b(?:SEC|CFTC|FCA|MiCA|DOJ)\b|(?i:\bregulat|\blawmakers?\b|\bsanction|\btreasury finalizes"
                   r"|\bexecutive order\b|\bstablecoin (?:bill|act|rules)|\brules for\b)"),
    ("legal", r"(?i:\blawsuit|\bsue[sd]?\b|\bprobe\b|\binvestigation\b|\bcourt\b|\bjudge\b|\bcharged with\b)"),
    ("listing", r"(?i:\bdelist|\b(?:to|will) list\b|\blists\b|\blisting\b)"),
    ("etf", r"\bET[FP]s?\b"),
    ("upgrade", r"(?i:\b(?:hard|soft) ?fork|\bmainnet\b|\bnetwork upgrade|\bquantum upgrade)"),
    ("supply", r"(?i:\btoken unlock|\bunlocks?\b|\btoken burn|\bhalving\b|\bairdrop)"),
    ("deal", r"(?i:\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bbuyout\b|\btakeover\b)"),
    ("people", r"\bC[EF]O\b|(?i:\bresign|\bsteps down\b|\bappoint|\bofficer change\b)"),
    ("analyst", r"(?i:\bprice (?:target|prediction)|\bupgrade[sd]? to\b|\bdowngrade)"),
    ("earnings", r"(?i:\bearnings\b|\bquarterly results\b)"),
    ("macro", r"\b(?:Fed|FOMC|CPI|PCE)\b|(?i:\binflation\b|\bjobs report\b|\bpayrolls\b|\btariffs?\b"
              r"|\brate (?:hike|cut)|\btrade (?:truce|war)\b)"),
]


class NewsError(Exception):
    pass


class BlockedHost(NewsError):
    """The host's name could not be looked up: its message already names the host."""


# ---------------------------------------------------------------- the files

def read_file(path):
    """A JSON object under trader/, or {} when there is no such file."""
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise NewsError("can't read %s: %s" % (path, e))
    if not isinstance(doc, dict):
        raise NewsError("can't read %s: it is not a JSON object" % path)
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
        raise NewsError("can't write %s: %s" % (path, e))


def coin_of(text):
    """BTCUSDT -> BTC, or None when it is not a USDT Pair."""
    pair = str(text).upper()
    return pair[:-4] if re.fullmatch(r"[A-Z0-9]+USDT", pair, re.ASCII) else None


def watched_coins(a, notes):
    """The Coins of --pairs, else of the watch list, the plan and the portfolio."""
    if a.pairs:
        for pair in a.pairs:
            if not coin_of(pair):
                raise NewsError("Not a USDT Pair: %r (write it like BTCUSDT)" % pair)
        return sorted({coin_of(pair) for pair in a.pairs})
    coins = set()
    for path, rows in ((a.watchlist, "hits"), (a.plan, None), (a.portfolio, "positions")):
        doc = read_file(path)
        listed = (doc.get(rows) or []) if rows else [doc] if doc else []
        if not isinstance(listed, list) or not all(isinstance(row, dict) for row in listed):
            raise NewsError("can't read %s: %s is not a list of objects" % (path, rows))
        for row in listed:
            symbol = row.get("symbol")
            if coin_of(symbol):
                coins.add(coin_of(symbol))
            elif symbol:
                notes.append("%s in %s is not a USDT Pair: skipped" % (symbol, path))
    if not coins:
        raise NewsError("no Pairs to watch: pass --pairs BTCUSDT, or run /trader-scanner first "
                        "(it writes trader/watchlist.json)")
    return sorted(coins)


def sec_user_agent(config):
    """Your name and email for SEC, or None while they are missing or still the example's."""
    ua = (os.environ.get("SEC_USER_AGENT") or "").strip() or str(read_file(config).get("sec_user_agent") or "").strip()
    return ua if "@" in ua and PLACEHOLDER not in ua else None


# ---------------------------------------------------------------- the feeds

def headline_feeds(coins):
    """(source, url, Fixture name) of every headline feed: publishers first, so a story Yahoo
    repeats keeps its own publisher's link."""
    return list(PUBLISHERS) + [("Yahoo Finance", YAHOO % coin, "yahoo-%s.xml" % coin) for coin in coins]


def filing_feed(cik, form):
    """(url, Fixture name) of one company's filings."""
    return SEC_FEED % (cik, urllib.parse.quote(form, safe="")), "sec-%s-%s.xml" % (form.replace("/", ""), cik)


class HttpFeeds(object):
    """The feeds, live. A host whose lookup is blocked is asked once."""

    def __init__(self, sec_ua, urlopen=urllib.request.urlopen, sleep=time.sleep):
        self.sec_ua = sec_ua
        self._urlopen, self._sleep = urlopen, sleep
        self._blocked = set()

    def get(self, url, name, sec=False):
        host = urllib.parse.urlsplit(url).hostname
        if host in self._blocked:
            raise BlockedHost(dns_message(host))
        if sec and not self.sec_ua:
            raise NewsError("SEC needs your name and email: set SEC_USER_AGENT")
        self._sleep(0.15)   # well under SEC's 10 requests a second
        request = urllib.request.Request(url, headers={"User-Agent": self.sec_ua if sec else USER_AGENT,
                                                       "Accept-Encoding": "gzip"})
        try:
            with self._urlopen(request, timeout=20) as answer:
                data = answer.read()
                return gzip.decompress(data) if answer.headers.get("Content-Encoding") == "gzip" else data
        except urllib.error.HTTPError as e:
            raise NewsError("HTTP %s from %s" % (e.code, host))
        except (OSError, EOFError, zlib.error, http.client.HTTPException) as e:
            if is_dns_failure(e):
                self._blocked.add(host)
                raise BlockedHost(dns_message(host))
            raise NewsError("can't reach %s: %s" % (host, getattr(e, "reason", None) or e))


class FixtureFeeds(object):
    """The feeds from a Fixture folder. Never touches the network."""

    sec_ua = "offline"

    def __init__(self, folder):
        self.folder = folder

    def get(self, url, name, sec=False):
        try:
            with open(os.path.join(self.folder, name), "rb") as fh:
                return fh.read()
        except OSError:
            raise NewsError("no fixture %s in %s" % (name, self.folder))


# ---------------------------------------------------------------- reading them

def plain(text):
    """Feed text on one line, without HTML or characters a terminal would act on."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", text or ""))
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def web_link(text):
    link = "".join((text or "").split())
    return link if re.match(r"https?://", link) and link.isprintable() else ""


def feed_ms(text):
    """RFC 822 (RSS) or ISO 8601 (Atom) -> Unix milliseconds in UTC, or None."""
    text = (text or "").strip()
    for read in (email.utils.parsedate_to_datetime,
                 lambda t: datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))):
        try:
            when = read(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
            return int(when.timestamp()) * 1000
        except (TypeError, ValueError, IndexError, OverflowError, AttributeError):
            continue
    return None


def _local(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _text(el, name):
    return next(((c.text or "").strip() for c in el.iter() if _local(c) == name), "")


def _feed(data, kind):
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):
        root = None
    if root is None or _local(root) != kind:
        raise NewsError("the answer is not a feed")
    return root


def parse_rss(data, source):
    """A headline feed -> items."""
    out = []
    for it in _feed(data, "rss").iter("item"):
        link = web_link(it.findtext("link"))
        out.append({"id": (it.findtext("guid") or "").strip(), "source": source,
                    "kind": "headline", "title": plain(it.findtext("title")),
                    "summary": plain(it.findtext("description")), "link": link,
                    "time_ms": feed_ms(it.findtext("pubDate")), "important": False})
    return out


def parse_filings(data, ticker):
    """EDGAR's Atom feed for one Proxy Equity -> items."""
    root = _feed(data, "feed")
    company = plain(_text(root, "conformed-name")) or ticker
    out = []
    for entry in (el for el in root.iter() if _local(el) == "entry"):
        form = plain(_text(entry, "filing-type"))
        found = re.findall(r"\d+\.\d+", _text(entry, "items-desc"))
        labels = [ITEMS_8K.get(i, "item " + i) for i in found if i != "9.01"]
        out.append({"id": _text(entry, "accession-number"), "source": "SEC EDGAR", "kind": "filing",
                    "proxy": ticker, "form": form, "items": found,
                    "title": "%s filed Form %s%s" % (company, form, ": " + ", ".join(labels) if labels else ""),
                    "summary": plain(_text(entry, "form-name")),
                    "link": web_link(next((c.get("href") for c in entry.iter() if _local(c) == "link"), "")),
                    "time_ms": feed_ms(_text(entry, "updated")), "important": bool(set(found) & IMPORTANT_ITEMS)})
    return out


# ---------------------------------------------------------------- what an item touches

def _names(coin):
    symbol = re.escape(coin)
    ways = [r"\$%s\b" % symbol, r"\(%s\)" % symbol, r"\b%s[/-]?USDT?\b" % symbol]
    if len(coin) >= 3 and coin not in WORDS:
        ways.append(r"\b%s\b" % symbol)
    if coin in COIN_NAMES:
        ways.append(r"\b(?:%s)\b" % COIN_NAMES[coin])
    return "|".join(ways)


def coins_named(text, coins):
    """The Coins a text names, by symbol or by name."""
    return [coin for coin in sorted(coins) if re.search(_names(coin), text)]


def tags_of(text):
    return [tag for tag, pattern in TAGS if re.search(pattern, text)]


def story_keys(it):
    """What makes two items one story: the same id, link, or headline on the same Trading Day. Filings
    share their wording, so theirs does not count."""
    keys = [it["id"], it["link"]]
    if it["kind"] == "headline":
        day = trading_day(it["time_ms"]) if it["time_ms"] is not None else ""
        keys.append("%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(), day))
    return [hashlib.sha1(k.encode("utf-8")).hexdigest()[:16] for k in keys if k]


def dedupe(items):
    """[(item, keys)], one per story, with the keys of every copy: whichever copy comes next is known."""
    known, out = {}, []
    for it in items:
        keys = story_keys(it)
        story = next((known[k] for k in keys if k in known), None)
        if story is None:
            story = (it, set())
            out.append(story)
        story[0]["touches"] = sorted(set(story[0]["touches"]) | set(it["touches"]))
        story[1].update(keys)
        for k in keys:
            known.setdefault(k, story)
    return out


# ---------------------------------------------------------------- the check

def collect_headlines(feeds, coins, notes):
    """The headlines that name a watched Coin. Raises when no source at all could be read."""
    items, failed, read = [], [], 0
    for source, url, name in headline_feeds(coins):
        try:
            items += parse_rss(feeds.get(url, name), source)
            read += 1
        except NewsError as e:
            line = str(e) if isinstance(e, BlockedHost) else "%s: %s" % (source, e)
            if line not in failed:
                failed.append(line)
    if not read:
        raise NewsError("\n".join(failed))
    notes += failed
    for it in items:
        text = "%s %s" % (it["title"], it["summary"])
        it["touches"], it["tags"] = coins_named(text, coins), tags_of(text)
    return [it for it in items if it["touches"]]


def proxies_for(coins):
    """The Proxy Equities whose filings matter to these Coins."""
    return [t for t in PROXY_EQUITIES if PROXY_COINS.get(t) is None or PROXY_COINS[t] in coins]


def read_ciks(feeds, state):
    """Proxy Equity -> 10-digit CIK, from SEC's ticker list, kept in the state."""
    known = state.get("ciks")
    if isinstance(known, dict) and set(known) == set(PROXY_EQUITIES):
        return known
    try:
        rows = json.loads(feeds.get(TICKERS_URL, "company_tickers.json", sec=True).decode("utf-8")).values()
        state["ciks"] = {row["ticker"]: str(row["cik_str"]).zfill(10) for row in rows
                         if row["ticker"] in PROXY_EQUITIES}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise NewsError("can't read SEC's ticker list")
    return state["ciks"]


def collect_filings(feeds, coins, forms, state, notes):
    if not feeds.sec_ua:
        notes.append("Proxy Equity filings skipped: SEC asks for your name and email. Set sec_user_agent in "
                     "trader/config.json, or SEC_USER_AGENT (\"Your Name you@example.com\")")
        return []
    try:
        ciks = read_ciks(feeds, state)
    except NewsError as e:
        notes.append("SEC EDGAR: %s" % e)
        return []
    items = []
    for ticker in proxies_for(coins):
        if ticker not in ciks:
            notes.append("SEC EDGAR: %s is not in SEC's ticker list" % ticker)
            continue
        for form in forms:
            try:
                items += parse_filings(feeds.get(*filing_feed(ciks[ticker], form), sec=True), ticker)
            except NewsError as e:
                notes.append("SEC EDGAR, %s %s: %s" % (ticker, form, e))
    for it in items:
        follows = PROXY_COINS.get(it["proxy"])
        it["touches"] = [follows] if follows else list(coins)
        it["tags"] = tags_of(it["title"])
    return items


def select(items, seen, now, hours, show_all):
    """The stories of the last hours, newest first; only unseen ones unless show_all. Marks them seen."""
    current = [it for it in items if it["time_ms"] is None or now - hours * HOUR_MS <= it["time_ms"] <= now]
    out = []
    for it, keys in dedupe(current):
        it["new"] = not any(k in seen for k in keys)
        if it["new"] or show_all:
            out.append(it)
        for k in keys:
            seen.setdefault(k, now)
    return sorted(out, key=lambda it: now if it["time_ms"] is None else it["time_ms"], reverse=True)


def render(items, notes, now):
    out = [] if items else ["Nothing new."]
    for it in items:
        when = iso(it["time_ms"]) if it["time_ms"] is not None else "time unknown"
        out.append("%s %-20s  %-8s %-13s  %s" % ("!" if it["important"] else " ", when,
                                                it.get("proxy") or ",".join(it["touches"]), it["source"], it["title"]))
        more = ["context for " + ", ".join(it["touches"])] if it["kind"] == "filing" else []
        more += ["tags: " + ", ".join(it["tags"])] if it["tags"] else []
        out.append("      " + "  ".join(more + [it["link"]]))
    out += ["note: " + n for n in notes]
    out.append("Checked %s. Headlines are leads, not facts: open the story before acting. Not financial advice."
               % iso(now))
    return "\n".join(out)


def say(text, to):
    encoding = getattr(to, "encoding", None) or "utf-8"
    print(text.encode(encoding, "replace").decode(encoding), file=to)   # a terminal shows ? for what it can't


def run(a, feeds, now):
    try:
        if not (math.isfinite(a.hours) and a.hours > 0):
            raise NewsError("--hours must be a number above 0")
        notes = []
        coins = watched_coins(a, notes)
        state = read_file(a.state)
        items = collect_headlines(feeds, coins, notes)
        if not a.no_sec:
            forms = [f.strip().upper() for f in a.forms.split(",") if f.strip()]
            items += collect_filings(feeds, coins, forms, state, notes)
        seen = state.get("seen")
        seen = {k: ms for k, ms in (seen.items() if isinstance(seen, dict) else ())
                if type(ms) is int and ms >= now - KEEP_MS}
        shown = select(items, seen, now, a.hours, a.all)
        if not a.dry_run:
            write_file(a.state, {"ciks": state.get("ciks", {}), "seen": seen, "last_check_ms": now})
    except (NewsError, BlockError) as e:
        say(str(e), sys.stderr)
        return 2
    if a.json:
        for it in shown:
            it["time"] = iso(it["time_ms"]) if it["time_ms"] is not None else None
        print(json.dumps({"checked_ms": now, "coins": coins, "items": shown, "notes": notes}, indent=2))
    else:
        say(render(shown, notes, now), sys.stdout)
    return 0 if any(it["new"] for it in shown) else 1


def parse_args(argv):
    ap = argparse.ArgumentParser(description="News Monitor (trader-news).")
    ap.add_argument("--pairs", nargs="+", metavar="PAIR", help="like BTCUSDT (default: watch list, plan, portfolio)")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--watchlist", default="trader/watchlist.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--state", default="trader/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this (default 48)")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--forms", default="8-K", help="SEC forms to watch, comma separated (default 8-K)")
    ap.add_argument("--no-sec", action="store_true", help="headlines only")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--offline", metavar="DIR", help="recorded feeds instead of the network (needs --now)")
    ap.add_argument("--now", help='as of this moment: "2026-12-25 05:00Z"')
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    try:
        if a.offline and not a.now:
            raise NewsError("--offline needs --now")
        now = parse_moment(a.now) if a.now else now_ms()
        feeds = FixtureFeeds(a.offline) if a.offline else HttpFeeds(None if a.no_sec else sec_user_agent(a.config))
    except (NewsError, BlockError) as e:
        say(str(e), sys.stderr)
        return 2
    return run(a, feeds, now)


if __name__ == "__main__":
    sys.exit(main())
