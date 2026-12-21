# Intent: crypto day-trader re-platforming
Author: <your-name> (trading operations). Status: draft.

## Problem
The current 11-skill workflow assumes US equities: New York 9:30–16:00 ET market hours, weekend and holiday blocks, Nasdaq Trader stock lists, whole-share quantities, $0.01 price rounding, SEC/Congress equity filings, and stock-only bracket orders. Traders operating in 24/7 fractional crypto markets (BTC, ETH, SOL, XRP, ADA, and liquid pairs) cannot scan, simulate, size, risk-check, or ticket trades without errors or distorted risk math.

## Proposed outcome
A crypto trader can run the complete 11-skill workflow across BTC, ETH, SOL, XRP, ADA, and liquid spot/perp pairs on a 24/7 UTC clock—receiving fee-aware historical replays, tick- and step-accurate fractional sizing, crypto-specific risk checks, 24/7 alerts, and relevant market/flow context—while keeping the exact 11-skill structure and 3-lock human confirmation gate intact.

## Affected users and systems
Crypto trader (operator), Claude Code / agent runtime, all 11 `trader-*` skills, `tests/test_repo.py`, `trader/` file-bus state and config, public crypto market/news/on-chain data sources, and broker MCP integration.

## Constraints
Preserve the 11 `trader-*` skill names and slash-command workflow. Standard-library Python 3.8+ only (no external pip dependencies). Preserve offline fixture tests and `tests/test_repo.py` safety checks. Preserve the 3-lock order gate (risk fingerprint, explicit human `"yes"` confirmation for one order, and MCP approval prompt). Paper/sandbox mode and 1x spot-only exposure by default.

## Data Source Decisions

Per-skill data source replacements. All sources are free, stdlib-friendly (HTTP via `urllib`), and no-API-key for basic tiers unless noted.

### trader-scanner (`scan.py`)
- **Universe**: Curated pair list in `trader/config.json` (default: `BTC-USD, ETH-USD, SOL-USD, XRP-USD, ADA-USD`). Replaces Nasdaq Trader `nasdaqlisted.txt` / `otherlisted.txt` download and filtering logic entirely.
- **Daily bars**: CoinGecko `/coins/{id}/market_chart?vs_currency=usd&days=90&interval=daily`. Free, no key. Coin ID mapping config: `BTC-USD → bitcoin`, etc.
- **Intraday 5m bars**: Binance public klines `GET /api/v3/klines?symbol=BTCUSDT&interval=5m&limit=288`. No auth for market data. USDT pairs used as USD proxy.
- **Fallback**: Coinbase Exchange `/products/{id}/candles?granularity=300` if Binance rate-limits.

### trader-news (`news.py`)
- **Headlines**: CryptoPanic API `GET /v1/posts/?auth_token=&public=true` (free tier) or CoinDesk RSS `https://www.coindesk.com/arc/outboundfeeds/rss/`. Primary: CryptoPanic for filtered crypto news.
- **SEC EDGAR feed**: Removed entirely. No crypto equivalent.
- **Price move context**: Same Binance/CoinGecko endpoints as scanner.

### trader-entry (`entry.py`)
- **Bars**: Binance klines (5m) — same as scanner. No SEC or Yahoo dependency.

### trader-exit (`exit.py`)
- **Bars**: Binance klines — same as scanner. ATR computed from exchange bars.

### trader-timemachine (`timemachine.py`)
- **Historical bars**: Binance klines with `limit=1000` (max per request) paginated backward for 60+ days of 5m data. Binance retains years of public kline history.
- **No Yahoo dependency.**

### trader-risk (`check.py`)
- **No external data source.** Pure rule engine. FINRA PDT rule removed; exchange-specific limits (min notional, max position %) loaded from `trader/config.json`.

### trader-budget (`size.py`)
- **Current price**: Binance `GET /api/v3/ticker/price?symbol=BTCUSDT`.
- **Tick size / step size**: Binance `GET /api/v3/exchangeInfo` — per-symbol `filters` array gives `PRICE_FILTER` (tickSize) and `LOT_SIZE` (stepSize, minQty). Cached in `trader/config.json`.

### trader-broker (`ticket.py`)
- **Order placement**: Exchange REST API. Default: Coinbase Advanced Trade (best USD support, fractional, paper via paper trading API). Alternatives: Kraken, Binance.
- **Auth**: HMAC-SHA256 API key signing (stdlib `hmac`/`hashlib`). Keys in environment variables only.
- **Paper mode**: Coinbase paper trading API or Binance testnet.
- **Bracket orders**: Not natively supported same way as Alpaca. Use OCO (one-cancels-other) orders or post-entry stop placement via separate calls. Ticket format changes accordingly.

### trader-alerts (`alerts.py`)
- **Price data**: Binance websocket (`wss://stream.binance.com:9443/ws/btcusdt@trade`) or polling ticker endpoint every N seconds. No session dependency — runs 24/7.

### trader-analyst (`facts.py`)
- **Decision pending** (open question 3). Two paths:
  - **Path A — On-chain**: DeFiLlama API (`/tvl/chain`, `/stables`) + Glassnode (paid) for tokenomics/flows. Complete rewrite.
  - **Path B — Crypto-proxy equities**: Keep SEC XBRL code intact, just change default watchlist to `IBIT, COIN, MSTR, PYPL`. Minimal change.

### trader-pelosi (`ptr.py`)
- **Decision pending** (open question 3). Three paths:
  - **Path A — Whale watch**: Repurpose to on-chain whale transaction tracking (WhaleAlert API or manual). Rewrite.
  - **Path B — Congressional crypto-equity trades**: Keep House Clerk code intact, filter PTRs for `IBIT, COIN, MSTR` holdings. Minimal change.
  - **Path C — Drop**: Remove skill, reducing to 10 skills (breaks 11-skill constraint).

---

## Time Model Redesign

Replaces the NYSE session model (9:30–16:00 ET, weekends/holidays closed) with a 24/7 UTC calendar.

### Calendar
- Every day is a trading day. No weekends, no holidays, no early closes.
- `trading_day()` → always returns `True`.
- `NYSE_HOLIDAYS` dict → deleted.
- `NYSE_EARLY_CLOSE` dict → deleted.

### Trading day definition
- A "trading day" = one UTC calendar day: 00:00:00–23:59:59 UTC.
- All timestamps in UTC. ET timezone logic (`to_eastern`, `eastern_offset`, DST rules) → deleted.
- `parse_now()` default: UTC instead of New York.

### Session replacement
- Old: `session(d)` returns `(09:30, 16:00)` ET or `None` on closed days.
- New: `session(d)` returns `(00:00, 24:00)` UTC every day. Never `None`.

### Bar counts per day
- Old: 78 bars (5-min, 9:30–16:00 ET = 6.5 hours).
- New: 288 bars (5-min, 24 hours). `SESSION_BARS = 288` in timemachine.
- Time Machine pool: each past UTC day contributes 288 bars per slot instead of 78.

### Opening-range anchor replacement
The ORB strategy needs a new anchor. Three options:

| Option | Description | Pros | Cons |
|--------|-------------|------|------|
| **A. UTC midnight range** | First N hours of UTC day (default: 00:00–04:00 UTC) | Simple, aligns with "daily" concept | Lower liquidity hours, fewer realistic breakouts |
| **B. Rolling 24h range** | High/low of trailing 24h, always-on, no anchor | Always active, no "opening" concept needed | Range never "resets", breakouts less meaningful |
| **C. NY overlap range** | 13:30–18:30 UTC (NYSE + crypto overlap, max liquidity) | Highest liquidity, most realistic volume | Couples to US market hours partially |

**Decision needed** (open question 2). Recommendation: Option C for day-trading realism, Option A for simplicity.

### "Flat by close" replacement
Old: flat by 15:55 ET (5 min before 16:00 close). No close exists in crypto. Three options:

| Option | Description |
|--------|-------------|
| **A. Fixed UTC time** | Flat by e.g. 20:00 UTC daily. Simple, mirrors old behavior. |
| **B. Signal-based exit** | No time limit. Exit on opposite signal or stop/target only. |
| **C. Rolling window** | Flat N hours after entry (e.g. 8h max hold). |

**Decision needed.** Recommendation: Option A with configurable hour.

### Time Machine replay horizon
- Old: Rest of session from entry (up to 6.5 hours).
- New options:
  - **A. Rest of UTC day**: Up to 24h from entry time.
  - **B. Fixed horizon**: Next 8h regardless of entry time (configurable).

**Decision needed** (open question 2). Recommendation: Option B (8h fixed) — bounds simulation cost and matches typical day-trade hold times.

### Code changes summary

| File | Change |
|------|--------|
| `scan.py` | Delete `OPEN/CLOSE/EARLY/NYSE_HOLIDAYS/NYSE_EARLY_CLOSE`, `to_eastern/eastern_offset/eastern_to_utc`, weekend/holiday check. Replace with UTC session `(00:00, 24:00)`. Rewrite ORB anchor. |
| `entry.py` | Same session deletion. Bar-watching runs 24/7. New trigger anchor. |
| `exit.py` | Delete session logic + early-close. Replace `flat_by` default with UTC time or signal-based. |
| `timemachine.py` | `SESSION_BARS = 288`. Replay over UTC days. New horizon default. |
| `alerts.py` | Remove session-bounded checks. Run 24/7. |

---

## Open questions
1. Which execution venue and quote currency should be the default (`USD` via Alpaca Crypto/Coinbase/Kraken vs. `USDT` pairs), and should short/perp trading be supported behind a config flag?
2. What default session anchor (`00:00 UTC` daily open vs. `13:30 UTC` NY overlap) and replay horizon (`8h` vs. `24h`) should Time Machine and the scanner use?
3. Should `/trader-analyst` and `/trader-pelosi` focus purely on tokenomics, derivatives positioning, and whale/ETF flows, or also track SEC/Congress filings for crypto-proxy equities (`IBIT`, `COIN`, `MSTR`)?
4. Should shared clock, precision, and data-fetching logic live in a shared internal module or stay duplicated per `trader-*` directory for standalone portability?
