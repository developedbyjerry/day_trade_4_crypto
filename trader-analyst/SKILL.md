---
name: trader-analyst
description: >-
  The Earnings Analyst, context only. For the Proxy Equities (US-listed stocks
  and spot ETFs that follow crypto: COIN, MSTR, MARA, RIOT, HOOD, IBIT, FBTC,
  ETHA) it reads the numbers they filed with SEC, as institutional context for
  Spot crypto trades. Reads a company's reported numbers straight from SEC
  EDGAR (XBRL company facts from its 10-Qs and 10-Ks, plus the latest earnings
  8-K and its press release) and sums up what changed: revenue, gross,
  operating and net margins, net income and diluted EPS, quarter by quarter,
  each against the same quarter a year earlier, with the trailing twelve
  months. Reads an earnings call transcript when you paste one. Use when the
  user says "how did Tesla's earnings look", "analyze the earnings", "what
  changed this quarter", "is revenue growing", "check the 10-Q", "compare
  margins", "sum up the call", "does it report this week", "how is Coinbase
  doing", "what did the bitcoin ETFs report", or before a Spot trade when a
  Proxy Equity reports.
argument-hint: "[tickers]"
---

# trader-analyst

**Context only.** This pack trades Binance USDT Spot Pairs, not stocks. The
analyst reads the Proxy Equities (COIN, MSTR, MARA, RIOT, HOOD, IBIT, FBTC,
ETHA) as institutional context for those Spot trades: how Coinbase's trading
revenue moved, what MicroStrategy or a spot ETF trust reported. It never
passes a Pair, or a Proxy Equity, to `/trader-entry`, `/trader-budget` or
`/trader-broker`, and the pack never trades a Proxy Equity.

Earnings move stocks more than anything else on the calendar, and the press
release is written to put the best number first. This skill reads the numbers
the company actually filed with the SEC, lines them up quarter by quarter, and
says plainly what changed. For a day trader it answers two questions before a
trade: what did the last report say, and is the next one inside this trade?

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

It needs the SEC User-Agent (`sec_user_agent` in `trader/config.json`, or
`SEC_USER_AGENT`): "Your Name you@example.com" with the user's real name and
email. It refuses to call SEC without one.

## What it reads and writes

- Reads `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (every
  number the company has tagged in its filings), the company's submissions
  list (for the newest 10-Q or 10-K and the newest 8-K with item 2.02,
  "Results of Operations") and that 8-K's folder to find the press release
  (the EX-99.1 exhibit).
- Writes `trader/metrics.json` with `--metrics`: one row per company (TTM
  revenue, net income and diluted EPS, the latest margins and growth), for
  your notes or a spreadsheet. `metrics.example.json` in this folder is a
  real run for AAPL, AXP, GOOGL, KO and BAC on 2026-10-13.
- Earnings calls: the tool does not fetch transcripts. If the user pastes one
  (or the company's IR page has it), read it and sum up what management said
  changed: guidance, margins, demand, anything they declined to answer.
- The next report date is not in SEC data. Look for it in `/trader-news`
  headlines or on the company's investor relations page, and say where it
  came from.

## The rules

- **Filed numbers first.** The table comes from XBRL facts the company filed.
  Use the press release for context (guidance, segment colour), and say which
  numbers came from where.
- **Compare like with like.** Growth is against the same quarter a year
  earlier. Quarter-on-quarter changes are shown but many businesses are
  seasonal (Apple's December quarter is always its biggest).
- **Say what is derived.** Companies do not file a Q4 10-Q. The fourth
  quarter is the 10-K year minus the three quarters inside it and is marked
  "derived"; derived EPS is approximate.
- **Say when the data lags.** SEC's facts API can trail a filing. When the
  newest 10-Q is later than the newest quarter in the facts, the tool prints a
  NOTE with the link: read the 10-Q itself before summarising.
- **Flag one-offs.** When net income is above operating income, gains outside
  the business (investment marks, tax items) are inside it. The tool says so.
  Banks and insurers have no gross margin: blank, not zero.

- **A spot ETF trust is not a company.** IBIT, FBTC and ETHA file few XBRL
  facts: no revenue and no EPS. The tool shows what exists (net income, the
  latest 10-Q) without failing, and says that the trust's net income is mostly
  the change in the value of the coins it holds, so it skips the growth lines.

## Steps

1. Run it for the companies in question (or the tickers on
   `trader/watchlist.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" COIN
   python3 "${CLAUDE_SKILL_DIR}/facts.py" COIN MSTR MARA RIOT HOOD IBIT FBTC ETHA --metrics trader/metrics.json
   ```

   `--quarters 8` shows two years, `--json` everything machine-readable,
   `--cik` a company without a ticker.
2. Open the latest earnings press release (the EX-99 link) and the 10-Q when
   the numbers need context, and read them.
3. Write the summary: one line on the quarter (revenue, EPS, growth), one on
   margins, one on anything unusual (a one-off, a derived quarter, data that
   lags), and the links. Plain words, real numbers, no adjectives the numbers
   do not support.
4. If a Proxy Equity reports while a Spot trade is planned or open (Coinbase
   and MicroStrategy results can move crypto sentiment), say so as context.
   It changes nothing about the trade: the Spot plan, its stop and its Max
   Hold come from `/trader-entry` and `/trader-exit` alone.

## Example: Coinbase and a bitcoin ETF

`facts.py COIN` (recorded 2026-12-23): quarter ending 2026-09-30 (Q3 2026),
revenue $1.22B, -35.0% against a year earlier, net income $718.7M, diluted
EPS $2.51; net income is above operating income, so the tool flags gains
outside the business. Earnings deck filed with the 8-K on 2026-10-29. As
context for a BTCUSDT trade: "Coinbase's revenue is down a third on the year;
that says trading activity is lower, not where bitcoin goes next."

`facts.py IBIT`: the iShares Bitcoin Trust ETF has no revenue or EPS rows.
Net income for Q3 2026 was $18.52B, which is the bitcoin it holds rising in
value that quarter; the tool says so and gives the 10-Q link.


## What it never does

- Never hands a Pair or a Proxy Equity to the entry timer, the budget or the
  broker. The analyst is context, not a signal.
- Never says a stock is cheap, expensive, a buy or a sell. It reports what
  the company filed.
- Never invents a number the filings do not have, or estimates a quarter it
  cannot derive.
- Never calls SEC without the User-Agent, and stays well under 10 requests a
  second.

## Safety

Education and tooling, not financial advice. This skill only reads filings.
Nothing places an order except `/trader-broker`, after `/trader-risk` passes
and the user types an explicit yes for that order.
