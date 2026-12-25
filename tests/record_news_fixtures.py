#!/usr/bin/env python3
"""Record trader-news Fixtures for the offline tests. Goes online, like record_fixtures.py.

    python3 tests/record_news_fixtures.py headlines tests/fixtures/trader-news --coins BTC,ETH,ZEC
    python3 tests/record_news_fixtures.py filings tests/fixtures/trader-news

filings needs your name and email in SEC_USER_AGENT, which SEC asks of every tool. It is sent to
sec.gov only and never written to a file.

Headline feeds are cut to what news.py reads (title, link, guid, date and the one-line
description): no article text, pictures or author names. SEC's feeds are kept as sent, and its
ticker list is cut to the Proxy Equities.
"""

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET

from _load import load

news = load("trader-news", "news")
KEPT = ("title", "link", "guid", "pubDate", "description")


def cut(data):
    """An RSS feed with only the fields news.py reads."""
    out = ET.Element("rss", version="2.0")
    channel = ET.SubElement(out, "channel")
    for item in ET.fromstring(data).iter("item"):
        kept = ET.SubElement(channel, "item")
        kept.tail = "\n"
        for name in KEPT:
            text = item.findtext(name) or ""
            field = ET.SubElement(kept, name)
            field.tail = "\n"
            field.text = news.plain(text) if name in ("title", "description") else text.strip()
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(out, encoding="utf-8").split(b"?>\n")[-1] + b"\n"


def write(folder, name, data):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(data)
    print("%s (%d bytes)" % (path, len(data)))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Record trader-news Fixtures.")
    ap.add_argument("what", choices=["headlines", "filings"])
    ap.add_argument("folder")
    ap.add_argument("--coins", default="BTC,ETH,SOL,XRP,ADA")
    a = ap.parse_args(argv)
    feeds = news.HttpFeeds(news.sec_user_agent(os.devnull))
    try:
        if a.what == "headlines":
            for _, url, name in news.headline_feeds(a.coins.split(",")):
                write(a.folder, name, cut(feeds.get(url, name)))
            return 0
        listed = json.loads(feeds.get(news.TICKERS_URL, "company_tickers.json", sec=True).decode("utf-8"))
        kept = {key: row for key, row in listed.items() if row["ticker"] in news.PROXY_EQUITIES}
        write(a.folder, "company_tickers.json", (json.dumps(kept, indent=1) + "\n").encode("utf-8"))
        for row in kept.values():
            url, name = news.filing_feed(str(row["cik_str"]).zfill(10), "8-K")
            write(a.folder, name, feeds.get(url, name, sec=True))
    except (news.NewsError, news.BlockError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
