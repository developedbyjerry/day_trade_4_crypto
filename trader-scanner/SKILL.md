---
name: trader-scanner
description: >-
  Chart Scanner. Scans Binance USDT Pairs for setups: Opening Range breakouts
  at the New York stock-market open, flags, oversold bounces. Runs an intraday
  Opening Range scan on closed 5-minute bars and a daily scan of closes, one
  per Trading Day (20-day closing-high breakout, bull flag, reclaimed the
  20-day average, oversold, oversold bounce), then writes
  trader/watchlist.json for trader-news and trader-entry. Free, keyless
  Binance data. Use when the user says "scan the market", "find me setups",
  "what is breaking out", "opening range breakouts", "scan for bull flags",
  "oversold coins", "build my watchlist", "what should I look at today", or
  before /trader-news.
argument-hint: "[orb | daily] [--pairs BTCUSDT,ETHUSDT]"
---

# trader-scanner

The Chart Scanner is the first step of a trade. It reads the charts of the
core five Pairs (BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, ADAUSDT) and lists the
ones that match a rule. That is all it does. A scan is a list of charts that
match a rule, not a list of Coins to buy, and a setup on a chart is not a
prediction. Most people who day trade lose money; the scanner does not change
that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb                              # Opening Range breakouts so far today
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                            # setups through the last whole Trading Day
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --pairs BTCUSDT,SOLUSDT      # instead of the core five
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --now "2026-12-22 15:50Z"    # as it stood at a past moment
```

Flags: `--pairs`, `--now` (a past moment that says its zone: `Z`, an offset
like `-05:00`, or ` NY` for New York time), `--offline DIR` (recorded Binance
answers, needs `--now`), `--out FILE`, `--no-write`, `--json`. Exit code 0
when the scan found something, 1 when it found nothing or could not run (the
reason is one plain line).

## What it writes

`trader/watchlist.json`: `mode`, `day` (the Trading Day), `created_ms`,
`pairs`, `scanned`, `unusable` (each Pair that could not be scanned, and why)
and `hits[]`. trader-news and trader-entry read `hits[].symbol`. Prices are
strings, exactly as Binance traded them. Moments are UTC milliseconds. A scan
that could not run writes nothing, so check the file's `day` before using it.

## The Opening Range breakout scan (`orb`)

Crypto never closes, but its volatility still peaks around the New York
stock-market open. The Opening Range is 09:30 to 09:45 New York time, Monday
to Friday: 13:30 to 13:45 UTC in summer, 14:30 to 14:45 UTC in winter.

1. The range high is the highest high of the three 5-minute bars in the range,
   the range low the lowest low.
2. A breakout is the first completed bar after the range that CLOSES above the
   range high. A wick above it, or a close level with it, is not one. The hit's
   time is that bar's close.
3. The scan covers bars up to now, within the same Trading Day (UTC).

On a weekend it says there is no Opening Range. Stock-market holidays do have
one, because crypto trades on them. Before the first bar after the range has
closed (14:50 UTC in winter) it says when to run again.

A Pair with one of the three range bars missing is listed as not scanned. A
bar missing later (trading stopped) has no price, so nothing breaks out in it.

## The daily scan (`daily`)

One bar per Trading Day, 00:00 to 24:00 UTC, so "10 days" is 10 UTC days,
weekends included. Today's bar is still forming and is left out. The rules use
closes only:

| setup | the rule on closes |
| --- | --- |
| `breakout_20d` | the last close is above every close of the 20 Trading Days before it |
| `bull_flag` | up more than 10 % over the 10 Trading Days before the last 5, then the last 5 closes inside a 5 % range |
| `reclaim_ma20` | the close before was under its 20-day average, the last close is above it |
| `oversold` | RSI 14 (Wilder) under 30 |
| `oversold_bounce` | RSI 14 was under 30 the day before and the last close is up |

Hits are listed most traded first (USDT volume of the last day). A Pair needs
30 whole Trading Days in a row, ending yesterday.

## Data and limits

- Bars come from Binance's keyless market-data host, `data-api.binance.vision`.
  They are 5-minute and daily bars, never tick by tick.
- A bar counts only once it has closed. The forming bar is never read, so a
  signal does not repaint.
- If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
  see the README (Network)`, tell the user to follow the README's Network
  section. Do not work around the block.
- Any failed request stops the whole scan with one line. A partial scan is
  never shown as a whole one.
- The scan does not apply your quiet hours; `/trader-risk` checks those on the
  order itself.

## Steps

1. For daily setups, any time: `scan.py daily`. Tell the user how many Pairs
   were scanned and which matched what.
2. On a New York weekday, from 20 minutes after the open (09:50 New York time):
   `scan.py orb`. Tell the user which Pairs broke their range and when, and
   that a later hit is closer to the price now.
3. The user picks one chart. Hand it on: `/trader-news` (what is moving it),
   then `/trader-entry` (the entry bar by bar). Never pick for them.

## Example

Tuesday December 22 2026, real Binance bars, from the recording the tests use:

```
python3 scan.py orb --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:50Z"
Opening Range breakouts as of 2026-12-22T15:50:00Z, Binance 5-minute bars.
Opening Range 2026-12-22T14:30:00Z to 2026-12-22T14:45:00Z (09:30 to 09:45 New York time).
3 of 5 Pairs closed a bar above the range high:
  2026-12-22T15:40:00Z  BTCUSDT        45594.83  range 45248.2 to 45510  +0.19% over
  2026-12-22T15:45:00Z  XRPUSDT          0.7456  range 0.7407 to 0.7446  +0.13% over
  2026-12-22T15:50:00Z  SOLUSDT           57.75  range 57.28 to 57.66  +0.16% over
A scan is a list of charts that match a rule, not a list of Coins to buy. Next: pick one chart, then /trader-news and /trader-entry.
```

SOLUSDT's bar closed at 15:50:00, so a scan one second earlier lists only two.
ETHUSDT and ADAUSDT never closed above their range.

## Rules

- Say what was scanned: how many Pairs, which could not be, and the time of
  the data (UTC).
- Say "matched a rule", never "a buy", "a winner" or "a good trade".
- Never print a P&L, a return or a profit figure.
- A hit is stale once the price has moved on. Re-run before acting on it.

## What it never does

It never places, sizes or checks an order, never says which Coin to buy,
never calls data real time, and never promises that a setup works.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
