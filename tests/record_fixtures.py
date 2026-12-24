#!/usr/bin/env python3
"""Record Binance Fixtures for the offline tests. The only file under tests/ that goes online.

    python3 tests/record_fixtures.py tests/fixtures/binance/2026-12 --pairs BTCUSDT,ETHUSDT \\
        --klines 5m "2026-12-20 00:00Z" "2026-12-23 00:00Z" --klines 1d "2026-09-01 00:00Z" "2026-12-23 00:00Z"
    python3 tests/record_fixtures.py DIR --pairs BTCUSDT --snapshots   # exchangeInfo and the tickers, as of now

Reads Binance through the scanner's market-data block, and writes the folder layout its
FixtureSource answers from (intent/spec.md, Market data): Binance's rows exactly as sent.
"""

import argparse
import gzip
import json
import os
import sys

from _load import load

scan = load("trader-scanner", "scan")


def write(folder, name, doc, gz):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name + (".json.gz" if gz else ".json"))
    text = json.dumps(doc, separators=(",", ":")) + "\n"
    with open(path, "wb") as fh:
        # mtime 0: recording the same answers again gives the same file
        fh.write(gzip.compress(text.encode("utf-8"), mtime=0) if gz else text.encode("utf-8"))
    print("%s (%d bytes)" % (path, os.path.getsize(path)))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Record Binance Fixtures.")
    ap.add_argument("folder")
    ap.add_argument("--pairs", required=True, help="BTCUSDT,ETHUSDT")
    ap.add_argument("--klines", nargs=3, action="append", default=[], metavar=("INTERVAL", "START", "END"),
                    help="END is cut to the present")
    ap.add_argument("--snapshots", action="store_true", help="exchangeInfo for the Pairs, and every ticker")
    ap.add_argument("--gz", action="store_true", help="write .json.gz")
    a = ap.parse_args(argv)
    pairs = a.pairs.split(",")
    try:
        source, now = scan.HttpSource(), scan.now_ms()
        for interval, start, end in a.klines:
            start, end = scan.parse_moment(start), min(scan.parse_moment(end), now)
            for pair in pairs:
                rows = scan.fetch_klines(source, pair, interval, start, end)
                write(a.folder, "klines-%s-%s" % (pair, interval),
                      {"start_ms": start, "end_ms": end, "klines": rows}, a.gz)
        if a.snapshots:
            write(a.folder, "exchangeInfo", source.get("/api/v3/exchangeInfo", {"symbols": pairs}), a.gz)
            for name in ("24hr", "price", "bookTicker"):
                write(a.folder, "ticker-" + name, source.get("/api/v3/ticker/" + name, {}), a.gz)
    except scan.BlockError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
