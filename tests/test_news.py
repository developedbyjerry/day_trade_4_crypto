"""trader-news through its command line, on recorded feeds (tests/record_news_fixtures.py).

Headline Fixtures: Cointelegraph, Decrypt, The Block and Yahoo Finance, recorded 2026-12-25."""

import io
import json
import os
import shutil
import socket
import tempfile
import unittest
import urllib.error
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, ROOT, load

news = load("trader-news", "news")
DIR = os.path.join(FIX, "trader-news")
NOW = "2026-12-25 05:00Z"


class Sandbox(unittest.TestCase):
    """A temporary trader/ folder, the recorded feeds and a pinned moment."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.state = self.path("state/news.json")

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, doc):
        with open(self.path(name), "w", encoding="utf-8") as fh:
            fh.write(doc if isinstance(doc, str) else json.dumps(doc))

    def files(self):
        out = ["--state", self.state]
        for name in ("watchlist", "plan", "portfolio", "config"):
            out += ["--" + name, self.path(name + ".json")]
        return out

    def run_news(self, *args, now=NOW, offline=DIR):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = news.main(list(args) + self.files() + ["--offline", offline, "--now", now])
        return code, out.getvalue(), err.getvalue()

    def items(self, *args, **kw):
        code, out, err = self.run_news("--json", *args, **kw)
        self.assertLess(code, 2, err)
        return json.loads(out)["items"]


class Headlines(Sandbox):
    def test_a_coin_headline_is_printed_in_utc_with_its_source_and_link(self):
        code, out, err = self.run_news("--pairs", "BTCUSDT", "--no-sec")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        at = next(i for i, line in enumerate(lines) if "Bitcoin nears $50K" in line)
        self.assertRegex(lines[at], r"^  2026-12-24T16:26:00Z  BTC +Cointelegraph +Bitcoin nears \$50K as global")
        self.assertIn("https://cointelegraph.com/", lines[at + 1])
        self.assertIn("Checked 2026-12-25T05:00:00Z", out)
        self.assertIn("Not financial advice", out)
        self.assertNotRegex(out, r"\d ET\b")

    def test_every_source_is_read(self):
        sources = {i["source"] for i in self.items("--pairs", "BTCUSDT", "--no-sec", "--hours", "72")}
        self.assertEqual(sources, {"Cointelegraph", "Decrypt", "The Block", "Yahoo Finance"})

    def test_newest_first_and_nothing_from_after_the_pinned_moment(self):
        times = [i["time_ms"] for i in self.items("--pairs", "BTCUSDT", "--no-sec")]
        self.assertEqual(times, sorted(times, reverse=True))
        # Cointelegraph's daily round-up is dated 06:00, an hour after the pinned moment
        self.assertNotIn("Here’s what happened in crypto today",
                         [i["title"] for i in self.items("--pairs", "BTCUSDT", "--no-sec", "--all")])
        self.assertIn("Here’s what happened in crypto today",
                      [i["title"] for i in self.items("--pairs", "BTCUSDT", "--no-sec", now="2026-12-25 06:10Z")])

    def test_an_item_shows_once(self):
        self.assertEqual(self.run_news("--pairs", "BTCUSDT", "--no-sec")[0], 0)
        code, out, _ = self.run_news("--pairs", "BTCUSDT", "--no-sec")
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)
        self.assertEqual(self.run_news("--pairs", "BTCUSDT", "--no-sec", "--all")[0], 1)  # shown, but not new
        self.assertEqual(self.run_news("--pairs", "BTCUSDT", "--no-sec", "--hours", "72")[0], 0)  # older ones are

    def test_a_dry_run_leaves_the_state_alone(self):
        self.run_news("--pairs", "BTCUSDT", "--no-sec", "--dry-run")
        self.assertFalse(os.path.exists(self.state))

    def test_the_state_keeps_milliseconds_and_forgets_after_30_days(self):
        os.makedirs(os.path.dirname(self.state))
        now = news.parse_moment(NOW)
        day = 86_400_000
        self.write("state/news.json", {"seen": {"old": now - 31 * day, "recent": now - 29 * day,
                                                "equities": "2026-12-20T00:00:00+00:00"}})
        self.run_news("--pairs", "BTCUSDT", "--no-sec")
        with open(self.state, encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertNotIn("old", state["seen"])
        self.assertNotIn("equities", state["seen"])
        self.assertIn("recent", state["seen"])
        self.assertEqual(state["last_check_ms"], now)


class Tagging(Sandbox):
    def by_title(self, start, *args, **kw):
        found = [i for i in self.items(*args, **kw) if i["title"].startswith(start)]
        self.assertEqual(len(found), 1, start)
        return found[0]

    def test_a_story_names_every_watched_coin_it_touches(self):
        # in Decrypt's own feed and in Yahoo's BTC and ZEC feeds: one story, from the publisher
        story = self.by_title("Zcash, Bitcoin Surge As Anthropic", "--pairs", "BTCUSDT", "ZECUSDT",
                              "--no-sec", "--hours", "72")
        self.assertEqual((story["touches"], story["source"]), (["BTC", "ZEC"], "Decrypt"))
        # by symbol, from The Block: "XRP and SOL dominate altcoin ETF flows in 2026 as ZEC, HYPE emerge ..."
        story = self.by_title("XRP and SOL dominate", "--pairs", "SOLUSDT", "XRPUSDT", "ADAUSDT", "HYPEUSDT",
                              "--no-sec", "--hours", "72", "--all")
        self.assertEqual(story["touches"], ["HYPE", "SOL", "XRP"])
        self.assertIn("etf", story["tags"])

    def test_a_story_that_never_names_the_coin_is_left_out(self):
        # Yahoo's ZEC feed also carries XRP price stories
        titles = [i["title"] for i in self.items("--pairs", "ZECUSDT", "--no-sec", "--hours", "72")]
        self.assertTrue(any("Zcash" in t for t in titles))
        self.assertFalse([t for t in titles if t.startswith("XRP Price Prediction")])

    def test_tags_say_why_it_matters(self):
        def tags(title, summary=""):
            return news.tags_of("%s %s" % (title, summary))
        for title, tag in (("Butter Network urges users to revoke token approvals as exploit losses top $3 million", "hack"),
                           ("Evernode to shut down and relaunch after hack, warns against buying EVR", "hack"),
                           ("US Treasury finalizes rules for state oversight of stablecoins", "regulatory"),
                           ("CFTC sues California and AG Rob Bonta", "legal"),
                           ("Exchange suspends withdrawals after outage", "halt"),
                           ("Kraken paused SOL withdrawals", "halt"),
                           ("Upbit suspended deposits", "halt"),
                           ("Bybit froze withdrawals", "halt"),
                           ("Binance to delist three tokens", "listing"),
                           ("Ethereum hard fork goes live on mainnet", "upgrade"),
                           ("Final US Inflation Report of 2026", "macro"),
                           ("$90 million token unlock is due", "supply")):
            self.assertIn(tag, tags(title), title)
        self.assertEqual(tags("Solana hackathon opens"), [])
        self.assertEqual(tags("Is 0.1 Bitcoin enough?"), [])
        self.assertNotIn("macro", tags("Miners fed up with fees"))   # Fed is the central bank only when capitalised

    def test_coin_names_do_not_match_inside_other_words_or_other_coins(self):
        def touches(text, *coins):
            return news.coins_named(text, coins)
        self.assertEqual(touches("Bitcoin Cash forks again", "BTC", "BCH"), ["BCH"])
        self.assertEqual(touches("Bitcoin cash flows improve; bitcoins stolen", "BTC", "BCH"), ["BTC"])
        self.assertEqual(touches("Ethereum Classic jumps", "ETH", "ETC"), ["ETC"])
        self.assertEqual(touches("An Avalanche of liquidations, a Stellar quarter", "AVAX", "XLM"), [])
        self.assertEqual(touches("Cardano and Stellar rally with Polygon", "XLM", "POL"), ["POL", "XLM"])
        self.assertEqual(touches("Together, whether", "ETH"), [])
        self.assertEqual(touches("a solar farm", "SOL"), [])
        self.assertEqual(touches("bitcoin’s week; Ether slips", "BTC", "ETH"), ["BTC", "ETH"])
        self.assertEqual(touches("The S curve", "S"), [])            # a one-letter Coin needs $S, (S) or its Pair
        self.assertEqual(touches("Sonic ($S) jumps", "S"), ["S"])
        self.assertEqual(touches("SUSDT volume doubles", "S"), ["S"])


class Repeats(Sandbox):
    """Small hand-written feeds: each source carries what the test says."""
    PUBLISHER = "https://decrypt.co/1"
    COPY = "https://finance.yahoo.com/2"

    def feeds(self, **items):
        folder = tempfile.mkdtemp(dir=self.dir)
        for name, rows in items.items():
            body = "".join("<item><title>%s</title><link>%s</link><guid>%s</guid><pubDate>Thu, 24 Dec 2026 %s +0000"
                           "</pubDate></item>" % (title, link, link, at) for title, link, at in rows)
            with open(os.path.join(folder, name.replace("_", "-") + ".xml"), "w") as fh:
                fh.write("<rss><channel>%s</channel></rss>" % body)
        return folder

    def links(self, folder, now=NOW):
        return [i["link"] for i in self.items("--pairs", "BTCUSDT", "--no-sec", now=now, offline=folder)]

    def test_a_story_stays_seen_when_another_source_carries_it_next_time(self):
        story = "Bitcoin exchange hacked"
        both = self.feeds(decrypt=[(story, self.PUBLISHER, "10:00:00")], yahoo_BTC=[(story, self.COPY, "10:05:00")])
        self.assertEqual(self.links(self.feeds(yahoo_BTC=[(story, self.COPY, "10:05:00")])), [self.COPY])
        self.assertEqual(self.links(both), [])
        self.assertEqual(self.links(self.feeds(decrypt=[(story, self.PUBLISHER, "10:00:00")])), [])

    def test_a_copy_dated_after_now_does_not_hide_one_already_out(self):
        story = "Bitcoin exchange hacked"
        folder = self.feeds(decrypt=[(story, self.PUBLISHER, "23:00:00")], yahoo_BTC=[(story, self.COPY, "10:00:00")])
        self.assertEqual(self.links(folder, now="2026-12-24 12:00Z"), [self.COPY])

    def test_two_filings_with_the_same_words_on_one_day_both_show(self):
        folder = self.feeds(decrypt=[])
        shutil.copy(os.path.join(FIX, "trader-analyst", "company_tickers.json"), folder)
        entry = ("<entry><filing-type>8-K</filing-type><items-desc>items 8.01</items-desc><accession-number>%s"
                 "</accession-number><link href='https://www.sec.gov/%s'/><updated>2026-12-24T0%s:00:00-05:00"
                 "</updated></entry>")
        with open(os.path.join(folder, "sec-8-K-0001679788.xml"), "w") as fh:
            fh.write("<feed>%s%s</feed>" % (entry % ("a", "a", 8), entry % ("b", "b", 9)))
        self.assertEqual([i["link"][-1] for i in self.items("--pairs", "BTCUSDT", offline=folder)], ["b", "a"])


class Filings(Sandbox):
    """Apple's real 8-K feed (recorded 2026-10) stands in for Coinbase's: the same EDGAR format."""
    NOW = "2026-07-31 00:00Z"

    def setUp(self):
        super().setUp()
        self.feeds = self.path("feeds")
        os.makedirs(self.feeds)
        shutil.copy(os.path.join(FIX, "trader-analyst", "company_tickers.json"), self.feeds)   # COIN and IBIT
        shutil.copy(os.path.join(DIR, "sec-8-K-0000320193.xml"), os.path.join(self.feeds, "sec-8-K-0001679788.xml"))
        shutil.copy(os.path.join(DIR, "decrypt.xml"), self.feeds)

    def test_a_filing_is_shown_in_utc_as_context_for_the_coins(self):
        code, out, err = self.run_news("--pairs", "ETHUSDT", now=self.NOW, offline=self.feeds)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        # EDGAR says 16:30:28-04:00
        self.assertRegex(lines[0], r"^! 2026-07-30T20:30:28Z  COIN +SEC EDGAR +Apple Inc\. filed Form 8-K: earnings results")
        self.assertRegex(lines[1], r"context for ETH  tags: earnings  https://www\.sec\.gov/")

    def test_only_the_proxy_equities_that_follow_a_watched_coin_are_read(self):
        def asked(pair):
            _, out, _ = self.run_news("--pairs", pair, "--all", now=self.NOW, offline=self.feeds)
            return {t for t in news.PROXY_EQUITIES if "SEC EDGAR: %s is not in" % t in out
                    or "SEC EDGAR, %s 8-K" % t in out or "Z  %s " % t in out}
        self.assertEqual(asked("BTCUSDT"), {"COIN", "HOOD", "MSTR", "MARA", "RIOT", "IBIT", "FBTC"})
        self.assertEqual(asked("ETHUSDT"), {"COIN", "HOOD", "ETHA"})
        self.assertEqual(asked("SOLUSDT"), {"COIN", "HOOD"})

    def test_without_a_name_for_sec_filings_are_skipped_with_a_note(self):
        self.write("config.json", {"sec_user_agent": "Your Name you@example.com"})
        with mock.patch.dict(os.environ):
            os.environ.pop("SEC_USER_AGENT", None)
            self.assertIsNone(news.sec_user_agent(self.path("config.json")))
        args = news.parse_args(["--pairs", "BTCUSDT"] + self.files())
        out = io.StringIO()
        with redirect_stdout(out):
            code = news.run(args, news.HttpFeeds(None, urlopen=lambda request, timeout: Network.recorded("decrypt.xml"),
                                                 sleep=lambda s: None), news.parse_moment(NOW))
        self.assertEqual(code, 0)
        self.assertIn("note: Proxy Equity filings skipped: SEC asks for your name and email", out.getvalue())


class Watching(Sandbox):
    def test_coins_come_from_the_watch_list_the_plan_and_the_portfolio(self):
        self.write("watchlist.json", {"hits": [{"symbol": "ZECUSDT", "setups": ["reclaim_ma20"]}]})
        self.write("plan.json", {"symbol": "SOLUSDT"})
        self.write("portfolio.json", {"cash": "1", "positions": [{"symbol": "ETHUSDT"}]})
        code, out, err = self.run_news("--json", "--no-sec", "--hours", "72")
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["coins"], ["ETH", "SOL", "ZEC"])
        self.assertLessEqual({c for i in doc["items"] for c in i["touches"]}, {"ETH", "SOL", "ZEC"})

    def test_a_leftover_equities_symbol_is_skipped_with_a_note(self):
        self.write("plan.json", {"symbol": "TSLA"})
        self.write("watchlist.json", {"hits": [{"symbol": "BTCUSDT"}]})
        code, out, _ = self.run_news("--no-sec")
        self.assertEqual(code, 0)
        self.assertIn("note: TSLA in %s is not a USDT Pair: skipped" % self.path("plan.json"), out)

    def test_nothing_to_watch_is_an_error(self):
        code, out, err = self.run_news("--no-sec")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no Pairs to watch", err)

    def test_wrong_input_is_one_plain_line(self):
        self.write("watchlist.json", "{")
        for args, said in (([], "can't read"), (["--pairs", "BTC"], "Not a USDT Pair"),
                           (["--pairs", "BTCUSDT", "--hours", "nan"], "--hours")):
            code, out, err = self.run_news(*args)
            self.assertEqual((code, out, len(err.splitlines())), (2, "", 1), err)
            self.assertIn(said, err)
        code, _, err = self.run_news("--pairs", "BTCUSDT", now="2026-12-25 05:00")
        self.assertEqual(code, 2)
        self.assertIn("no time zone", err)

    def test_offline_needs_now(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = news.main(["--pairs", "BTCUSDT", "--offline", DIR] + self.files())
        self.assertEqual(code, 2)
        self.assertIn("--offline needs --now", err.getvalue())


class Network(Sandbox):
    """What a failing connection looks like: news.run with an HttpFeeds whose connection fails."""

    def run_with(self, urlopen):
        args = news.parse_args(["--pairs", "BTCUSDT", "ETHUSDT", "--no-sec"] + self.files())
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = news.run(args, news.HttpFeeds(None, urlopen=urlopen, sleep=lambda s: None),
                            news.parse_moment(NOW))
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def recorded(name):
        with open(os.path.join(DIR, name), "rb") as fh:
            answer = io.BytesIO(fh.read())
        answer.headers = {}
        return answer

    def test_blocked_dns_says_so_once_per_host_and_fails(self):
        def urlopen(request, timeout):
            raise urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        code, out, err = self.run_with(urlopen)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(sorted(err.splitlines()), sorted(
            "can't resolve %s: your DNS is blocking it, see the README (Network)" % host for host in
            ("cointelegraph.com", "decrypt.co", "www.theblock.co", "feeds.finance.yahoo.com")))
        self.assertFalse(os.path.exists(self.state))

    def test_one_source_down_never_hides_the_others(self):
        def urlopen(request, timeout):
            if "decrypt.co" in request.full_url:
                return self.recorded("decrypt.xml")
            if "theblock" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
            raise TimeoutError("timed out")
        code, out, err = self.run_with(urlopen)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Decrypt", out)
        self.assertIn("note: The Block: HTTP 429", out)
        self.assertIn("note: Cointelegraph: can't reach cointelegraph.com: timed out", out)

    def test_an_answer_that_is_not_a_feed_is_a_note(self):
        def urlopen(request, timeout):
            if "decrypt.co" in request.full_url:
                return self.recorded("decrypt.xml")
            answer = io.BytesIO(b"<html><p>Just a moment...")
            answer.headers = {}
            return answer
        code, out, _ = self.run_with(urlopen)
        self.assertEqual(code, 0)
        self.assertIn("note: The Block: the answer is not a feed", out)


class SkillText(unittest.TestCase):
    def test_skill_md_lists_every_source_and_no_equities_leftovers(self):
        with open(os.path.join(ROOT, "trader-news", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        for _, url, _ in news.headline_feeds(["BTC"]):
            self.assertIn(url, text)
        for ticker in news.PROXY_EQUITIES:
            self.assertIn(ticker, text)
        for gone in ("tsla", "new york time", "pre-market", "yesterday's close", "--tickers"):
            self.assertNotIn(gone, text.lower())


if __name__ == "__main__":
    unittest.main()
