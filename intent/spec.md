# Spec: crypto day-trader re-platforming

Status: agreed 2026-12-23. Source intent: [intent.md](intent.md). Vocabulary: [GLOSSARY.md](../GLOSSARY.md). Decisions with lasting trade-offs: [ADR 0001](../docs/adr/0001-shared-code-is-copied-per-skill.md), [ADR 0002](../docs/adr/0002-spot-long-only-no-perps.md), [ADR 0003](../docs/adr/0003-binance-opoco-via-official-mcp.md), [ADR 0004](../docs/adr/0004-decimal-numbers-and-decimal-strings.md), [ADR 0005](../docs/adr/0005-moments-are-utc-milliseconds.md), [ADR 0006](../docs/adr/0006-a-bar-is-closed-by-time-and-never-invented.md), [ADR 0007](../docs/adr/0007-net-risk-is-computed-and-sized-in-one-block.md), [ADR 0008](../docs/adr/0008-market-data-comes-through-one-source-passed-down-from-main.md), [ADR 0009](../docs/adr/0009-net-risk-is-fixed-by-the-risk-pass.md), [ADR 0010](../docs/adr/0010-fill-rules-walk-a-position-over-bars.md), [ADR 0011](../docs/adr/0011-a-fingerprint-exists-only-for-a-proposal-in-exact-form.md), [ADR 0012](../docs/adr/0012-refused-exits-are-answered-with-a-flatten.md).

Capitalised terms (Trading Day, Pair, Net Risk, Order List, and so on) are used exactly as `GLOSSARY.md` defines them.

## Goal

A crypto trader runs the full 11-skill workflow on Binance USDT Spot Pairs (BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT, ADAUSDT and the most liquid USDT Pairs) on a 24/7 UTC clock. The workflow gives fee-aware replays, tick- and step-accurate sizing, crypto risk checks and 24/7 alerts, with the 11 skill names and the 3-Lock Order Gate unchanged.

## Non-goals

- Perps, futures, shorting, margin or leverage of any kind (ADR 0002). A future perps feature is a separate spec.
- US equities. `main` becomes crypto-only.
- Native on-chain, tokenomics, derivatives-positioning or whale-flow data. These are a follow-on spec.
- Any order placed without all three Locks, including when Max Hold runs out.
- Getting around network blocks inside the tools.

## Repository

1. Tag (and branch) the current equities version, commit `3d0f4ef`, as `equities-v2`. The README points equities users there, the way it already points v1 users to their commit.
2. Keep the 11 folders `trader-scanner`, `trader-news`, `trader-entry`, `trader-exit`, `trader-timemachine`, `trader-risk`, `trader-budget`, `trader-broker`, `trader-alerts`, `trader-analyst`, `trader-pelosi`, and the plugin name `day-trader-skill`.
3. README, `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` point at `developedbyjerry/day_trade_4_crypto`. Descriptions say 24/7 1x Spot crypto. The README keeps the "## Fine print" section.
4. Python 3.8+, standard library only, no pip installs.
5. Shared code (UTC and New York clock, Pair precision, Binance market-data fetch, DNS-failure message) is copied into each script that needs it, between clearly marked begin/end markers. It is never imported from a shared module (ADR 0001). The marker, naming, identity-test and error rules are under **Shared Blocks** below.
6. Equity Fixtures are replaced with recorded crypto Fixtures, so every test stays offline. Analyst and Pelosi Fixtures are re-recorded for the Proxy Equities.

## Shared Blocks

Decided in issue #21. Vocabulary: **Shared Block** and **BlockError** in `GLOSSARY.md`.

- **Markers**: `# --- shared: <name> ---` and `# --- end shared: <name> ---`, at column 0, around top-level code only. Blocks never nest, and a file carries each block at most once.
- **Names**: kebab-case, named for what the block is, not for which skill uses it. Planned set: `clock`, `market-data`, `closed-bars`, `precision`, `dns`, `order-list`, `net-risk`, `fill-rules`, `errors`, plus the existing `proxy-equities`. An interface ticket may rename its block when it settles the interface.
- **Self-contained**: a block puts the standard-library imports it needs at its own top. It may use another block (`market-data` uses `dns`, `precision` and `errors`), and every script that carries it then carries that block too.
- **Error rule**: a block never prints, never calls `sys.exit`, and never reads arguments or config. It takes parameters, returns values and raises only `BlockError`, defined in the `errors` block (`class BlockError(Exception)`). Every script that carries a block that can raise also carries `errors`. Each script's `main()` catches `(<its own error>, BlockError)` and prints the message as one plain line, with a non-zero exit (the blocked-lookup line under Market data is one). Nothing in a block names a script's own error class, so the copies stay byte-identical.
- **Identity test** (`tests/test_repo.py`): `SHARED_BLOCKS` lists every block and the exact scripts that carry it, and the blocks found must match it exactly, so a script cannot drop its markers unnoticed. Every copy of a block must match the others byte for byte, read in text mode so line endings do not count. An unclosed or orphaned marker, a nested block, a block twice in one file, or any line that looks like a marker but is not exactly the format (indented, trailing spaces, a name that is not kebab-case) fails the test. Which scripts must also carry `errors` or a block another block uses is kept by hand in `SHARED_BLOCKS`, not checked. A block carried by only one script is allowed, because each build issue creates a block in the first skill slice that uses it. Each build issue that adds or copies a block adds its entry to `SHARED_BLOCKS`.

## Clock

- **Trading Day**: 00:00:00 to 23:59:59 UTC, named `YYYY-MM-DD` (UTC). It is the only day boundary: daily bars, trade counts, Committed Risk, `risk.json` date stamps and alert "once per day" rules all use it.
- **New York clock**: kept only for the Opening Range. It carries the US daylight-saving rule (the existing second-Sunday-in-March / first-Sunday-in-November code), so 09:30 New York time is 13:30 UTC in summer and 14:30 UTC in winter.
- **Interface** (the `clock` block, decided in issue #23, ADR 0005). A moment is an `int` of Unix milliseconds in UTC, in memory and in `trader/` files, the form Binance's klines use. A Trading Day is its `"YYYY-MM-DD"` string. No `datetime`, time zone or New York time comes out of the interface (New York wall time goes in only as a typed ` NY` moment), so no caller can mix naive and aware times or read the machine's local zone. The block has eight functions:
  - `now_ms()`: the current moment. Scripts pass the moment down; nothing below `main()` reads the system clock, so a pinned `--now` reaches every rule. The one exception is the entry timer's `watch`, which reads the clock object `main()` hands it (**Entry timer**).
  - `parse_moment(text)`: a `--now` or other typed moment. Accepts ISO 8601 date and time, `T` or a space between them, minutes or seconds, ending in `Z`, `+HH:MM`/`-HH:MM`, or ` NY` for New York wall time (`2026-10-19 14:15Z`, `2026-10-19T10:15:00-04:00`, `2026-10-19 10:15 NY`). A time with no zone is refused (`BlockError`: `add Z for UTC, or NY for New York time`), because the equities version read the same text as New York time and a silent switch to UTC would move a replay by four or five hours. A ` NY` time that does not exist or happens twice (the daylight-saving changeover hours) is refused. Bare times of day, bare dates and Unix numbers are not moments.
  - `iso(ms)`: `"2026-10-19T14:15:00Z"`, the one form shown to people, to the second. Files never take it: `trader/` files keep the integer milliseconds.
  - `trading_day(ms)`: the Trading Day a moment falls in.
  - `day_span(day)`: `(start_ms, end_ms)` of a Trading Day, half-open (`end_ms` is the next day's 00:00:00 UTC). It also validates a typed day such as `--date`: anything that is not a real `YYYY-MM-DD` date raises `BlockError`. Earlier days are `trading_day(start_ms - 1)`; "the last 60 days" counts back that way.
  - `opening_range(day)`: `(start_ms, end_ms)` of that Trading Day's Opening Range, half-open, 15 minutes from 09:30 New York time; a bar belongs to it when its open time is in the window. Returns `None` when the day is not a New York weekday. 09:30 New York is 13:30 or 14:30 UTC, always on the same date, so the Trading Day's weekday is the New York weekday and the block needs no separate weekday question: "New York weekdays only" (Time Machine past-session check) is `opening_range(day) is not None`. Days before 2007-03-11, when the current US rule began, raise `BlockError` (Binance data starts in 2017).
  - `minute_of_day(ms)`: UTC minutes since midnight, 0 to 1439, for quiet hours and the Time Machine's same-time-of-day draw. The `closed-bars` block uses it for a bar's time-of-day slot (**Closed bars**).
  - `parse_hhmm(text)`: a UTC `HH:MM` from config or a rule, as minutes since midnight; anything else raises `BlockError`.
- **Hidden**: UTC conversion, the US daylight-saving rule and New York dates. The rule is the existing code's, exact to the hour: daylight time from 2:00 a.m. on the second Sunday in March to 2:00 a.m. on the first Sunday in November, which is what lets `parse_moment` find the missing and doubled ` NY` hours. At 09:30 the date alone decides it. Python's `zoneinfo` is not used: it needs Python 3.9 and, on Windows, the `tzdata` pip package (Repository, item 4). If the US changes its rule, the one rule is edited and the identity test carries it to every copy.
- **Not in the block**: Max Hold's end is `entry_fill_ms + max_hold_minutes * 60_000`, plain arithmetic. Which bars are closed is the `closed-bars` block's (**Closed bars**). Quiet hours are a comparison the scripts make with `minute_of_day`: an entry is refused when its minute is before `no_entries_before` or at or after `no_entries_after`; either may be null, and a config with both set and `no_entries_before` not earlier than `no_entries_after` is refused (no window wraps midnight). A bar's Trading Day and slot come from its open time (**Closed bars**).
- **Removed**: the NYSE holiday lists, early closes, the opening bell, `flat_by`, the PDT guard (`pdt_guard`, `day_trades`, `business_days`).

## Market data

- Source: `https://data-api.binance.vision` (keyless, market data only): `klines`, `ticker/24hr`, `ticker/price` and `ticker/bookTicker`, `exchangeInfo`.
- Bars: 5-minute klines, up to 1000 per request, paged by `startTime`/`endTime`. A bar is used only once its close time has passed, so the kline still forming is never treated as closed. The rule is a comparison with the run's moment, not "drop the newest row": see **Closed bars** below.
- Precision is read live from `exchangeInfo`: `PRICE_FILTER.tickSize`, `LOT_SIZE.stepSize` and `minQty`, and `NOTIONAL.minNotional`. Nothing is hard-coded. Prices round to the tick, quantities round down to the step (direction and form under **Numbers**). Live values on 2026-12-23, for Fixtures only: BTCUSDT tick 0.01, step 0.00001; ETHUSDT 0.01 / 0.0001; SOLUSDT 0.01 / 0.001; XRPUSDT 0.0001 / 0.1; ADAUSDT 0.0001 / 0.1; min notional 5 USDT on all five.
- Requests stay inside `exchangeInfo.rateLimits` (request weights under **Interface** below).
- Every number read from Binance is parsed as described under **Numbers** below, never through a float.
- **Blocked lookups**: when a host cannot be resolved, every tool prints one plain line and exits non-zero, for example `can't resolve data-api.binance.vision: your DNS is blocking it, see the README (Network)`. No traceback. The one exception is `trader-news`, which reads several hosts: one line per blocked host, and a non-zero exit only when no headline feed can be read (**News**).
- README "Network" section: set Windows DNS to 1.1.1.1 / 1.0.0.1 (recommended, keeps the IP stable), with a VPN as the alternative (pick a country Binance serves). The tools never work around a block themselves (no DNS-over-HTTPS, no fallback host): see Non-goals.

### Interface

Decided in issue #29 (ADR 0008). Vocabulary: **Fixture** and **Source** in `GLOSSARY.md`.

- **Blocks**: `market-data` (Binance only) and `dns` (every tool that goes online, Binance or not). `market-data` uses `dns`, `precision` and `errors`, so every script that carries it carries those too. It does not use `closed-bars` or `clock`: it hands back raw kline rows, and the script passes them to `closed_bars` with the moment `main()` read (**Closed bars**). Carried by every script that reads Binance: `trader-scanner` (#6, #33), `trader-entry` (#7), `trader-exit` (#8), `trader-timemachine` (#9), `trader-budget` (#10), `trader-risk` (#11), `trader-broker` (#12) and `trader-alerts` (#13). `trader-news` (#14) carries `dns` but not `market-data`; `trader-analyst` and `trader-pelosi` carry only `dns` (and `errors`) as their own slices adopt it.
- **The seam**: a **Source**, an object with one method, `get(path, params)`, that returns one Binance answer, parsed with the **Numbers** JSON rule. `path` is one of the five endpoints under **Source** above (`"/api/v3/klines"` and so on) and `params` a `dict`; any other path raises `BlockError`. Two adapters sit behind it, both in the block:
  - `HttpSource(urlopen=urllib.request.urlopen, sleep=time.sleep)` talks to `https://data-api.binance.vision`. The two parameters exist only so the block's own tests can drive it offline; scripts never pass them.
  - `FixtureSource(folder)` answers from a **Fixture** folder (layout below) and never touches the network, even for a request it cannot answer.
  Both count the request weight of every call they answer in `used_weight`, from the same table, so a test can hold a script to a weight.
- **How scripts receive it**: `main()` builds the one source, `FixtureSource(a.offline)` when `--offline PATH` is given and `HttpSource()` otherwise, and passes it down as the first argument of every function that reads Binance, the way it passes the moment down (**Clock**). Nothing below `main()` builds a source or touches `urllib`, and no test swaps a module-level `urlopen`: a test calls the script's functions with a `FixtureSource`, or runs its command line with `--offline` and `--now`. A Fixture has no present, so every script that takes `--offline` refuses it without `--now` (`--offline needs --now`); an offline run never reads the system clock.
- **Readers**, all taking the source first. Every price, quantity and volume goes through the `precision` parser, and each reader except `fetch_klines` checks the fields it reads, raising `BlockError` naming the Pair:
  - `fetch_klines(source, pair, interval, start_ms, end_ms)`: the raw kline rows whose open time is in `[start_ms, end_ms)`, oldest first, paged by `startTime` and `endTime = end_ms - 1` (Binance's `endTime` is inclusive) at `limit=1000` until a page comes back short or reaches `end_ms`. `interval` is `"5m"` or `"1d"`. It is the one reader that does not check its rows: `closed_bars` checks, filters and de-duplicates them. Choosing the span is the script's.
  - `fetch_pairs(source, pairs=None)`: `exchangeInfo` for the named Pairs (one request with `symbols`, or all Pairs when `None`) as `{pair: info}`, where `info` is `{"status", "opo_allowed", "base", "quote", "filters", "venue_filters"}`. `filters` is exactly the `dict` the `net-risk` block takes (`tick`, `step`, `min_qty`, `max_qty`, `min_notional`, with `max_qty` the smaller of `LOT_SIZE.maxQty` and a non-zero `MARKET_LOT_SIZE.maxQty`, **Money: Net Risk**). `venue_filters` is every raw filter keyed by `filterType`, for the risk check's own rules (`PERCENT_PRICE_BY_SIDE`, `MAX_NUM_ORDERS`, `MAX_NUM_ALGO_ORDERS`, `MAX_NUM_ORDER_LISTS`, #11). A Pair without `PRICE_FILTER`, `LOT_SIZE` or `NOTIONAL` raises `BlockError`.
  - `fetch_24hr(source, pairs=None)`: `{pair: {"last", "change_pct", "quote_volume", "close_ms"}}` from `ticker/24hr` (scan list, `pct_move` alerts).
  - `fetch_prices(source, pairs=None)`: `{pair: last}` from `ticker/price` (alerts, price freshness). `ticker/price` and `ticker/bookTicker` carry no time of their own: a live answer is current as of the run's moment, which is what the risk check's freshness rule compares (#11); offline, that moment is `--now`.
  - `fetch_book(source, pair)`: `{"bid", "bid_qty", "ask", "ask_qty"}` from `ticker/bookTicker` (the paper entry fill at the ask and a paper Flatten at the bid, **Fill Rules**).
  A list of Pairs goes out as one request with Binance's `symbols` parameter, not one request per Pair.
- **Request weights**, a table inside the block, from Binance's published weights (on 2026-12-24 `X-MBX-USED-WEIGHT-1M` confirmed `klines`, `exchangeInfo`, one Pair and all Pairs of each ticker, and a two-Pair list; the 21 to 100 tier is as published): `klines` 2; `exchangeInfo` 20; `ticker/24hr` 2 for one Pair or up to 20, 40 for 21 to 100, 80 for more or all; `ticker/price` and `ticker/bookTicker` 2 for one Pair, 4 for a list or all.
- **Staying inside the limit** (`HttpSource`): it reads `X-MBX-USED-WEIGHT-1M` from every answer, and the per-minute `REQUEST_WEIGHT` limit from any `exchangeInfo` that passes through it (6000 until then, the published value on 2026-12-24). Before a request whose weight would take the used weight past the limit, it sleeps 60 seconds, once, which always clears Binance's one-minute window; it never reads the clock to aim for a minute boundary (**Clock**: nothing below `main()` reads the system clock). Every run on the Order Path fits well inside one minute's weight (60 days of 5-minute bars is 18 pages, weight 36), so this guards loops such as a watchlist, not normal runs.
- **Failures** (`HttpSource`), each one `BlockError` with one plain line, never a traceback (**Shared Blocks**, Error rule):
  - The host cannot be resolved: the `dns` block's line (**Blocked lookups** above).
  - HTTP 429: when `Retry-After` is at most 60 seconds, waits that long and tries once more; when it is longer, or the retry is refused again, fails at once with `Binance asked us to slow down: try again in N s`. HTTP 418 (the IP is banned for ignoring 429s): never retried, `Binance has blocked this IP for N s`.
  - HTTP 5xx, a timeout (20 s) or a dropped connection: one retry after 1 s, then `can't reach data-api.binance.vision: <reason>`.
  - Any other 4xx: Binance's own error, `Binance refused <path>: <msg> (code <code>)`, such as `Invalid symbol.` (code -1121). No retry.
  - An answer that is not JSON, or not the shape the reader expects: `Binance sent an answer <reader> can't read`.
- **The `dns` block**: `is_dns_failure(exc)`, true for a `socket.gaierror` or a `urllib.error.URLError` whose reason is one, and `dns_message(host)`, the line under **Blocked lookups** for any host. Each tool that goes online checks its own network errors with it, so the line is the same everywhere.
- **Fixture folder** (`FixtureSource`), keyed by what was asked, not by how it was paged, so a script can change its paging, or move its `--now` within the recorded span, and the same Fixture still answers:
  - `klines-<PAIR>-<interval>.json`: `{"start_ms": ..., "end_ms": ..., "klines": [...]}`, Binance's rows exactly as sent, covering `[start_ms, end_ms)`, where `end_ms` is the moment of recording, or earlier when only a past span was recorded (so a row still forming at `end_ms` is kept, as Binance sent it, and `closed_bars` drops it). A request is answered as Binance would answer it: rows with open time from `startTime` to `endTime`, oldest first, at most `limit`. A request that reaches outside the recorded span, or has no `startTime` or `endTime`, raises `BlockError` naming the file and both spans (in the file's own milliseconds, since this block does not use `clock`), so a test never mistakes a short recording for a gap.
  - `exchangeInfo.json`, `ticker-24hr.json`, `ticker-price.json`, `ticker-bookTicker.json`: Binance's all-Pairs answer, exactly as sent (for `exchangeInfo`, an answer for the Pairs recorded), filtered to the `symbol` or `symbols` asked for.
  - Any file may be stored as `<name>.json.gz` instead, for long kline spans. A missing file, or a Pair the file lacks, raises `BlockError` (`no fixture for <what> in <folder>`); it is never answered as Binance's `Invalid symbol.`
  - Tickers are a snapshot of the moment of recording; a test pins `--now` to match it.
  - Recording is not in the block. The first build issue that records Binance Fixtures (#6) adds a recorder under `tests/` that loads one script's `market-data` block and writes this layout.
- **Not in the block**: which bars are closed (`closed-bars`); which span or Pairs to fetch; the scan-list rules, price freshness and the risk check's venue rules, which read `fetch_pairs`' `venue_filters`; non-Binance hosts (news, SEC, House Clerk), which keep their own fetch code and share only `dns`; the order tool, which is the official Binance MCP (ADR 0003), not this block.

## Closed bars

Decided in issue #24 (ADR 0006). Vocabulary: **Bar** in `GLOSSARY.md`.

- **Block**: `closed-bars`, a pure Shared Block. It does no I/O: the script fetches the raw klines through the `market-data` block's `fetch_klines` (**Market data**, Interface) and passes the rows to `closed-bars`, which hands back bars. `market-data` does not call it, so a script that fetches only tickers does not carry it. It uses `clock`, `precision` and `errors`, so every script that carries it carries those too. Carried by every Order Path script that reads bars: `trader-scanner` (#6), `trader-entry` (#7), `trader-exit` (#8), `trader-timemachine` (#9) and `trader-broker`'s paper catch-up (#12).
- **Interface**: two functions and two constants.
  - `closed_bars(klines, interval, now_ms)`: Binance kline rows (lists, as read with the **Numbers** JSON rule, from one or several pages) to a list of bars, oldest first, one per open time. `interval` is `"5m"` or `"1d"`, Binance's own names; anything else raises `BlockError`. The caller names the interval it asked for, and the block checks every row against it.
  - `forming_bar(klines, interval, now_ms)`: the row whose span holds `now_ms` (`open_ms <= now_ms < open_ms + BAR_MS[interval]`), in the same shape and through the same checks, or `None`. It is for display only, such as the entry timer's "the 10:05 bar is still forming" line: no trigger, fill, indicator or replay reads it.
  - `BAR_MS = {"5m": 300_000, "1d": 86_400_000}`: a bar's length. A bar's close moment is `open_ms + BAR_MS[interval]`, which is what the scanner shows as "closed at" and what the entry timer waits for.
  - `SLOTS_PER_DAY = 288`: the 5-minute slots in a Trading Day.
- **Closed rule**: a row is a bar only when `open_ms + BAR_MS[interval] <= now_ms`, which is Binance's close time (`open_ms + BAR_MS - 1`) having passed. This one rule drops the kline still forming and every kline after a pinned `--now`, so a Fixture recorded later replays any earlier moment without look-ahead. The block keeps no other margin: a `--now` pinned to a whole minute such as `10:05Z` sees the 10:00 bar. In a live run, `main()` reads `now_ms()` once, before the first kline request, and hands that same moment to `closed_bars` and every other rule. A clock read after the fetch could pass a kline that was still forming when Binance sent it.
- **Bar shape**: a plain `dict`, the same keys for both intervals:

  | key | type | value |
  | --- | --- | --- |
  | `open_ms` | `int` | the open time, kline field 0 |
  | `o`, `h`, `l`, `c` | `Decimal` | open, high, low, close, fields 1 to 4 |
  | `v` | `Decimal` | volume in the Coin, field 5 |
  | `v_usdt` | `Decimal` | volume in USDT (quote volume), field 7, comparable across Pairs |
  | `day` | `str` | `trading_day(open_ms)` |
  | `slot` | `int` | `minute_of_day(open_ms) * 60_000 // BAR_MS[interval]`: 0 to 287 for `"5m"`, 0 for `"1d"` |

  The other kline fields (close time, trade count, taker volumes) are not kept. Prices and volumes go through the `precision` parser, so a bar holds no float. Volume ratios and percent moves turn them into floats for display only (**Numbers**).
- **Day and slot come from the open time.** Binance's close time ends in `999` inside the same bar, so a bar never straddles two Trading Days and open and close time would agree; the open time is named because it is the kline's key and what `opening_range` compares (Clock). The 23:55 bar is slot 287 of its own day. Daily klines are Binance's `"1d"` interval with no `timeZone` parameter, which opens at 00:00 UTC, so one daily bar is one Trading Day. Today's daily bar is still forming until 00:00 UTC, so daily setups read up to yesterday.
- **Checks**, in this order, each raising `BlockError` naming the row's `iso` open time:
  1. Every row, forming or not: a list of at least 8 fields; an open time that is an `int` on the interval's grid (`open_ms % BAR_MS == 0`); a close time of exactly `open_ms + BAR_MS - 1`; prices and volumes the parser accepts; prices above zero and volumes not below zero; a high not below the open or close, and a low not above them.
  2. The closed rule, which drops the forming row and any later one.
  3. Among the rows left, two with the same open time and different values are refused; identical repeats, as from overlapping pages, collapse to one. Rows may arrive in any order.

  Because the moment is read before fetching, a row that was still forming when it was fetched never survives step 2, so a conflict in step 3 means bad data, not a bar that closed between two pages.
- **Gaps**: the block never invents a bar. Binance leaves gaps when trading stopped (maintenance, a halted Pair), and a missing slot stays missing. What a gap means is each script's rule, set in its own issue: whether the scanner's Opening Range or the Time Machine's usable days need every slot (#6, #9), and how the fill rules step across one (**Fill Rules**: nothing fills in a gap, and the next bar's open decides a gapped stop). A script checks completeness by comparing slots, such as `len(day_bars) == SLOTS_PER_DAY`.
- **Not in the block**: fetching, paging and request weights (`market-data`, **Market data**); choosing which days or how many bars to request; grouping by day (`{b["day"]: ...}` in the script that needs it); indicators such as ATR, which are computed in `Decimal` from the bars by the script that uses them.

## Numbers

Decided in issue #20 (ADR 0004). Vocabulary: **Decimal String** in `GLOSSARY.md`.

- **In memory**: every price, quantity, fee, slippage allowance and USDT amount on the Order Path is a `decimal.Decimal`. That covers bars, Net Risk, sizing, paper fills, the Time Machine's fill rules, the risk check, the Fingerprint and `portfolio.json`. No floats and no integer cents for these: an XRPUSDT tick is 0.0001 and a BTCUSDT step is 0.00001, so cents cannot hold them.
- **Floats**: only for figures that are shown and never fed back into a price, quantity or USDT amount: percent moves, volume ratios, win rates and other replay statistics. Nothing converts a float into a `Decimal`: `Decimal(float)` and `Decimal(repr(float))` are both banned. An indicator that becomes a price, such as the ATR behind a stop, is computed in `Decimal` from the bars.
- **Parsing at the edge**: the `precision` block owns the one parser. It takes a `str`, an `int` or a `Decimal` and raises `BlockError` on a float, a bool, an empty string, NaN or an infinity. Binance responses and `trader/` files are read with `json.loads(..., parse_float=Decimal, parse_constant=<a function that raises BlockError>)`, so a stray JSON number arrives exact and a bare `NaN` or `Infinity` is refused. Command-line arguments are parsed from their strings.
- **In `trader/` files**: prices, quantities and USDT amounts are written as **Decimal Strings** (`"64250.01"`, `"0.00150"`), in the plain decimal notation Binance's API uses. Counts, minutes and timestamps stay JSON integers. A file that carries a JSON number where a Decimal String belongs is refused with a one-line message. The one exception is `trader/config.json`: people edit it by hand, so it keeps plain JSON numbers (`"budget": 5000`, `"taker_fee_pct": 0.10`), read through the same parser.
- **Writing**: the `precision` block also owns the writer, which formats with `format(x, "f")` (never `str(x)`, which writes `0.00000001` as `1E-8`). Scripts turn a `Decimal` into a Decimal String only through it, because `json.dumps` cannot write a `Decimal`.
- **Ticks and steps**: read live as strings from `exchangeInfo` (`"0.01000000"`). A value is aligned when it is an exact multiple of its tick or step (`x % tick == 0` in `Decimal`), which also covers a tick that is not a power of ten.
- **Rounding**: quantities always round down to the step. Prices round to the tick in a direction the caller names on every call (the block has no default), so each rule states whether it rounds toward the worse case. Each Order List price rounds toward the worse case for the trade (**Money: Net Risk**): the `net-risk` block's `entry_limit` rounds the entry limit up, and `trader-exit` (#8) names down for the stop and the take-profit.
- **Canonical form**: once rounded, a price is written with exactly the decimal places of its tick and a quantity with exactly those of its step, counted on the normalized value (`max(0, -tick.normalize().as_tuple().exponent)`, so `"0.01000000"` gives 2 and `"10.00000000"` gives 0), in fixed-point notation with no exponent (BTCUSDT: price `"64250.01"`, quantity `"0.00150"`; a step of `"10.00000000"` gives `"1230"`). The canonical form is what goes into `trader/orders.json`, the Fingerprint and the broker, so one order has one spelling (**Order List**, Fingerprint). `trader-risk`'s tick and step check (`off_grid`) blocks a value that is not in canonical form (`"0.0015"` on BTCUSDT is aligned but not canonical).
- **USDT amounts** (Net Risk, Net Reward, cash, fees, profit and loss) have no tick. They stay unrounded through the arithmetic, and a limit compares the unrounded value whenever it is computed in the same run. They are written to `trader/` files at 8 decimal places (`ROUND_HALF_EVEN`, our choice; 8 places is Binance's balance precision) and shown to the user at 2 decimal places (`ROUND_HALF_UP`). A limit that reads stored figures back, such as Committed Risk summed from earlier entries, uses the stored 8-place values. A fee taken in the Coin follows **Money: Net Risk**: the quantity received rounds down to the step, so the fee is what is left over and never understated.
- **Context**: blocks use the default `decimal` context (28 significant digits) and never change it; a script may not change the global context either. Addition, subtraction and multiplication of values at Binance's precision stay well inside 28 significant digits and are exact. Division (fee and percentage conversions, sizing) rounds at the 28th digit, so a result that must stay within a limit is checked after it is rounded to its step or tick, and sizing steps down one step when the check fails.

## Config (`trader/config.json`, shipped as `trader-budget/config.example.json`)

Renamed (the pack is USDT-only, so the name says the unit): `max_order_usdt`, `min_order_usdt`, `max_loss_per_trade_usdt`, `max_daily_loss_usdt`. The default `min_order_usdt` must be at least the venue's 5 USDT min notional.

| key | default | notes |
| --- | --- | --- |
| `budget` | 5000 | USDT. 5000 is the example file's value: a config without it is refused, not defaulted |
| `cash_buffer_pct` | 10 | unchanged |
| `max_position_pct` | 75 | unchanged |
| `max_order_usdt` | 4000 | renamed |
| `min_order_usdt` | 5 | renamed |
| `max_loss_per_trade_usdt` | 50 | Net Risk |
| `max_daily_loss_usdt` | 150 | Committed Risk on the entry Trading Day |
| `max_trades_per_day` | 3 | counted on the entry Trading Day |
| `max_orders_per_day` | 10 | unchanged |
| `min_reward_risk` | 1.0 | net of fees and slippage |
| `require_stop` | true | ignored: hard-coded true |
| `max_hold_minutes` | 480 | must be a multiple of 5 |
| `no_entries_before` / `no_entries_after` | null | optional quiet hours, UTC `HH:MM` |
| `taker_fee_pct` / `maker_fee_pct` | 0.10 / 0.10 | "confirm on your Binance fee page" |
| `slippage_pct` | 0.05 | applied to the stop and to market exits (Net Risk and the **Fill Rules**); the entry's room above the trigger is `entry_buffer_pct` |
| `entry_buffer_pct` | 0.05 | how far above the trigger the all-or-nothing entry limit sits |
| `top_n` | 25 | scanner |
| `min_24h_volume_usdt` | 50000000 | scanner |
| `blocked` | [] | Pairs never scanned or ordered |
| `broker` | "binance" | |
| `paper` | true | local simulated fills |
| `allow_short` / `allow_margin` / `allow_options` | false | ignored: hard-coded false |
| `sec_user_agent` | placeholder | news and analyst only |

Removed: `fractional` (always fractional, to the step), `flat_by`, `pdt_guard`.

## Money: Net Risk

Decided in issue #25 (ADR 0007). Vocabulary: **Net Risk** and **Net Reward** in `GLOSSARY.md`.

### Formula

For a long entry at limit price `E` (the worst case: the all-or-nothing buy never fills above it), stop `S`, take-profit `T` and quantity `q` (on the step). Percentages are the config's, so `taker = taker_fee_pct / 100` and so on:

- **Entry**: the buy costs `q * E` USDT. The entry fee is taken from the Coin bought (BNB fee payment is off), so the exit quantity is `q_net = q * (1 - taker)` rounded down to the step. The entry fee shown is `(q - q_net) * E`: it includes the step remainder, so it is never understated (**Numbers**). The fee is not also added to the USDT cost: counting it there as well would count it twice.
- **Stop**: proceeds `q_net * S * (1 - slippage) * (1 - taker)`. The stop is a market-trigger sell, so it pays slippage and the taker fee, taken in USDT.
- **Take-profit**: proceeds `q_net * T * (1 - maker)`. It is a maker limit, so no slippage.
- **Net Risk** = `q * E` minus the stop proceeds. **Net Reward** = the take-profit proceeds minus `q * E`. Reward-to-risk = Net Reward / Net Risk, compared with `min_reward_risk`.

Net Risk rises with every step added to `q` (the stop's net price is below `E`, and `q_net` grows by at most one step per step of `q`), so there is exactly one largest `q` under a cap. Every dollar figure shown on the way to an order is net.

### Block

`net-risk`, a pure Shared Block (no I/O, no clock). It uses `precision` and `errors`, so every script that carries it carries those too. Carried by `trader-exit` (#8, which creates it), `trader-budget` (#10) and `trader-risk` (#11). The broker and the Time Machine do not carry it: they record and score fills through the `fill-rules` block (**Fill Rules**), and the broker copies each trade's Net Risk from the risk PASS (**Daily accounting**, Where a trade's Net Risk lives).

### Interface

Three functions, one shape out.

- `entry_limit(trigger, filters, costs)`: the all-or-nothing buy's limit, `trigger * (1 + entry_buffer_pct / 100)` rounded **up** to the tick. The exit planner and the budget both need it, so it is computed once.
- `assess(entry, stop, take_profit, qty, filters, costs)`: the trade at one quantity. The exit planner (to show a plan) and the risk check (to check an Order List) call it.
- `size(entry, stop, take_profit, filters, costs, max_loss_usdt, max_spend_usdt)`: the trade at the largest `q` with Net Risk at most `max_loss_usdt`, cost `q * E` at most `max_spend_usdt`, and `q` at most `max_qty`. The budget calls it. `max_spend_usdt` is the smallest of the budget's own spend limits (cash after the buffer, position, `max_order_usdt`): which of those binds is the budget's to say, so the block takes one figure. Sizing to `max_loss_per_trade_usdt` lives here, not in the budget, because Net Risk is not linear in `q` (the exit quantity is rounded down to the step): dividing the cap by a per-unit risk can overshoot it, so the block searches with the same formula `assess` uses and steps down until every cap holds (**Numbers**, Context).

Inputs, all `Decimal` (the `precision` parser's output, never a float):

- **Prices** `entry`, `stop`, `take_profit`, already on the tick. A price off the tick raises `BlockError`: the block computes on the exact prices that go into the Order List, never on a value it rounded itself. Each price rounds toward the worse case for the trade: the entry limit **up** (`entry_limit`), the stop **down** and the take-profit **down** (`trader-exit`, #8, through `precision`). So rounding never makes a trade look safer or richer than the plan.
- **Shape**: `0 < stop < entry < take_profit`, else `BlockError` (long only, a stop always present). `qty` must be on the step and not negative.
- **`filters`**: a `dict` of the Pair's `exchangeInfo` values: `tick`, `step`, `min_qty`, `max_qty`, `min_notional`. `max_qty` is the smaller of `LOT_SIZE.maxQty` and a non-zero `MARKET_LOT_SIZE.maxQty`, because the stop fills as a market order. The `market-data` block's `fetch_pairs` reads `exchangeInfo` into this `dict` (**Market data**, Interface).
- **`costs`**: a `dict` of the four config percentages under their config names: `taker_fee_pct`, `maker_fee_pct`, `slippage_pct`, `entry_buffer_pct` (`0.10` means 0.10%). Each must be at least 0 and below 100, else `BlockError`. The block divides by 100, so no caller does.
- **Caps** `max_loss_usdt` and `max_spend_usdt`: USDT amounts above zero, else `BlockError`.

Output, the **trade**: a plain `dict`. USDT amounts stay unrounded (**Numbers**, USDT amounts):

| key | value |
| --- | --- |
| `qty` | `q`, on the step |
| `exit_qty` | `q_net`, what the exit legs will sell |
| `cost` | `q * E` |
| `entry_fee` | `(q - q_net) * E` |
| `stop_proceeds`, `stop_fee`, `stop_slippage` | the stop exit's net USDT, its taker fee, and its slippage allowance in USDT |
| `tp_proceeds`, `tp_fee` | the take-profit's net USDT and its maker fee |
| `net_risk`, `net_reward` | as in the formula |
| `reward_risk` | Net Reward / Net Risk, a `Decimal`; `None` when `qty` is 0. Net Risk is above zero whenever `qty` is (`q_net <= q` and `S < E`), so there is no other zero to divide by |
| `failures` | a list of venue-filter codes this trade fails, empty when it would pass (below) |
| `bound_by` | `size` only: `"max_loss"`, `"max_spend"` or `"max_qty"`, the cap that stopped the search |

`size` never raises because the trade is too small: it returns the largest `q` (possibly 0) with its `failures`, so the budget can say why it blocks and the risk check names the same code.

### Venue filters, with headroom on the exit legs

The OPOCO exit legs are checked by Binance only after the entry fills, against `q_net`, and a leg that fails is rejected silently, leaving the Coin without exits (issue #22). Their checks therefore carry a fixed headroom of 10% (`MIN_HEADROOM = Decimal("0.10")`, inside the block, not config, so no config can loosen it), against an actual fee rate above the configured one and against Binance using a reference price other than the stop for the stop leg's notional (undocumented). The entry checks are exact: Binance refuses a failing buy when it is sent, so nothing is left unprotected. `failures` codes, in this order:

- `entry_min_qty`: `q < min_qty` (also when `q` is 0)
- `entry_max_qty`: `q > max_qty` (only an `assess` of a hand-made quantity can fail it; `size` caps `q` there)
- `entry_min_notional`: `q * E < min_notional`
- `exit_min_qty`: `q_net < min_qty * (1 + MIN_HEADROOM)`
- `exit_min_notional`: `q_net * S < min_notional * (1 + MIN_HEADROOM)`, at the stop price before slippage, which is the price the leg is placed at; the headroom covers a fill or reference price below it. The stop leg is the binding one: the take-profit's notional is higher, since `T > S`.

`size` does not raise `q` to clear a failure: a trade whose capped `q` fails is too small for the venue at this risk, and the budget blocks it.

### Not in the block

- Which spend limit binds, `min_order_usdt`, and cash and position bookkeeping: `trader-budget` (#10) and `trader-risk` (#11).
- Anything that needs a live price: take-profit above the last price above the stop, the take-profit inside `PERCENT_PRICE_BY_SIDE`, price freshness, and open-order counts (`MAX_NUM_ORDERS`, `MAX_NUM_ALGO_ORDERS`, `MAX_NUM_ORDER_LISTS`). These are risk-check rules (#11, and the risk rules table on the wayfinder).
- Where a trade's Net Risk figure is stored and summed into Committed Risk: (**Daily accounting**, Where a trade's Net Risk lives). The risk check recomputes it with `assess` from the Order List's own fields, so there is one formula.
- Fills, realized results and the Max Hold exit: the `fill-rules` block (**Fill Rules**), which a test holds to the same figures.
- Rounding the stop and take-profit to the tick: `trader-exit` (#8) through `precision`, in the directions above.

## Daily accounting

- `max_trades_per_day` and `max_daily_loss_usdt` count on the **entry** Trading Day only. Committed Risk is the sum of Net Risk of entries placed that day (which entries, and whose figure: below).
- Realized profit and loss (a fill result's `pnl`) is reported by the close Trading Day, `trading_day(exit_ms)` (**Fill Rules**), and never blocks anything.
- Open positions count toward cash and position limits until they are closed, across midnight.

### Where a trade's Net Risk lives

Decided in issue #26 (ADR 0009). A trade has one Net Risk figure, the one Lock 1 passed.

- **The risk check's figure is the trade's**: `trader-risk` computes `net_risk` with the `net-risk` block's `assess` from the Order List's own fields (**Money: Net Risk**). The budget and the exit planner compute it too, to size and to show it, but no other skill reads their figure as the trade's Net Risk: a `net_risk` in a Proposal's `plan` or in the plan file is display only, and the risk check ignores it.
- **Stored in the PASS**: each Order List's result in `trader/state/risk.json` carries `net_risk` as an 8-place Decimal String (**Numbers**), next to its Fingerprint and verdict. Every result has the key. It is `null` for a Flatten, and for an entry that `read_order` refuses or whose prices or quantity are off the tick or step (always a BLOCK), because there is nothing sound to compute it on; every other entry, PASS or BLOCK, carries the figure. A PASS for an entry without `net_risk` is not a valid Lock 1, and the broker shows the Order List as not ready.
- **Copied by the broker, never computed**: when `trader-broker` records the "yes", it copies `net_risk` from the PASS it matched by Fingerprint, string for string, into the log record (`trader/state/broker.json`), and carries it onto the placed record. It does not carry the `net-risk` block, and its ticket shows this figure (at 2 decimal places) as the trade's Net Risk. The equities `max_loss` field and helper go away.
- **Which entries count**: Committed Risk for a Trading Day is the sum of `net_risk` over log records with status `placed`, kind `entry` (a placed buy with no `kind` counts as an entry) and that UTC Trading Day, read back as the stored 8-place values. An entry counts from the moment it is recorded as placed and stays counted, even if its all-or-nothing entry then expires unfilled. Records that were declined, denied or failed were never sent and do not count. Exits and Flatten orders never count.
- **Within one run**: when the risk check passes several entries in one run, each later one is checked against the stored Committed Risk plus the unrounded `net_risk` of the entries already passed in that run.
- **Missing figure**: an entry placed that Trading Day whose log record has no `net_risk` (for example, one left from the equities version) blocks every new entry until the Trading Day ends, with one line naming the record. Exits and Flatten orders still pass.

## Scanner (`trader-scanner`)

- **Scan list**: the deduplicated union of the core five and the top `top_n` USDT Pairs by 24-hour quote volume from `ticker/24hr`. A Pair qualifies when it has at least `min_24h_volume_usdt`, status `TRADING` and `opoAllowed: true` in `exchangeInfo`, is not a stablecoin-to-USDT Pair, is not a leveraged token, is not a stock token, and is not on `blocked`. Rebuilt on every run. Replaces the Nasdaq Trader `universe` command. Settled in issue #33:
  - The core five are always on the list: the volume, status and `opoAllowed` rules apply only to Pairs that get on by volume (ADAUSDT traded 15.5M USDT on 2026-12-25). Only `blocked` takes a core Pair off. The risk check still refuses an order on a Pair that is not trading.
  - `top_n` counts Pairs that pass every rule, the core five included when they rank, so the list holds at most `top_n` + 5.
  - A stablecoin is a base with `USD` or `EUR` in its name, or `DAI` or `U`. A leveraged token is `BULL`, `BEAR`, a listed Coin's name followed by `UP`, `DOWN`, `BULL` or `BEAR` (so JUP and SYRUP are not). Binance documents no field in `exchangeInfo` for either.
  - A stock token is Binance's token of a US or other stock or fund, leveraged funds included: its ticker and a `B` (NVDAB, MSTRB, SOXLB). The pack trades Coins only, so every base ending in `B` is left out except the Coins named in the script (`ARB`, `BB`, `BNB`, `CKB`, `DGB`, `SHIB`, `TRB`, `YB`). A new Coin ending in `B` stays off until it is added; a new stock never gets on. On 2026-12-25 this split all 541 trading USDT Pairs exactly as the permission group `TRD_GRP_261` did, which is undocumented and so not relied on.
  - A ticker whose `closeTime` is a day or more behind the newest one is left out: a delisted Pair keeps its last ticker, and `exchangeInfo` refuses a whole request that names it.
  - `ticker/24hr` has no history, so a past `--now` on live data scans today's list. `scan_list.volume_to_ms` in `trader/watchlist.json` says which moment the volumes are from.
  - `scan.py list` prints the list and writes nothing. `--pairs` replaces the list and applies none of its rules but `blocked`: naming a blocked Pair is refused.
- **Opening-range breakout**: the Opening Range is 09:30 to 09:45 New York time on New York weekdays only. A breakout is the first completed 5-minute bar after the range that closes above the range high. On weekends the scan says there is no Opening Range today.
- **Gaps** (issue #6): a Pair is unusable, and named as such, when any of the Opening Range's three bars is missing, since the range high is then unknown. A bar missing after the range has no price, so nothing breaks out in it, and the next bar that exists is judged as usual.
- **`--now` on a live run** may not be later than the clock: a kline still forming would look closed to a later moment.
- **Daily setups** (`bull_flag` and the others) use daily bars, one per Trading Day: "10 sessions" becomes "10 Trading Days". A Pair needs 30 whole Trading Days in a row ending yesterday, so a missing day is never counted across.

## Entry timer (`trader-entry`)

Same bar-by-bar behaviour on 5-minute Binance klines, anchored to the Opening Range. It refuses on weekends for the ORB setup. Settled in issue #7:

- **Setups**: `orb`, and `level` (the first close above a price the user gives, from 00:00 UTC, on any day). The Opening Range is always 15 minutes and bars are always 5-minute, so `--or-minutes` and `--interval` are gone. `--min-volume-x` compares with the range bars' average, so it is for `orb` only.
- **Expiry**: a trigger must close inside its Trading Day, before 00:00 UTC, so the 23:55 bar never triggers and `check`, `watch` and the scanner agree. Quiet hours, when set, apply to the trigger bar's close (**Clock**).
- **Gaps**: as in the scanner. With one of the range's three bars missing the status is `no-data`; a bar missing later has no price.
- **Clock**: `main()` builds one clock, real or replayed from `--now`, and passes it down like the Source. `check` and `watchlist` read it once; `watch` reads it before each request, because it runs for hours.
- **`watch`** asks 2 seconds after each bar closes, and again every 30 seconds while that bar is late; a missing range bar, or the last bar before `--until`, gets one minute to arrive. A lost connection or lookup is tried again, up to five failures in a row, but not on the first read, and never after a refusal by Binance (429, 418 or any other). An `--until` already past is refused. With `--now` it replays without waiting, and stops at the present when the data is live.
- **`watchlist`**: one failed request stops the whole list, as in the scanner. A list written on another Trading Day is read, with a note saying so.
- **The forming bar** is named but never priced: a Fixture, or a past `--now`, holds its finished values.
- **`trader/entry.json`** (also what `check --json` prints): `created_by`, `created_ms`, `source`, `offline` (the Fixture's name, offline runs only), `symbol`, `setup`, `day`, `status` (`waiting`, `triggered`, `expired`, `no-data`), `reason`, `level`, `opening_range` (`start_ms`, `end_ms`, `high`, `low`, or `null`), `trigger` (`open_ms`, `closed_ms`, `price`, `pct_over`, `volume_x`, or `null`), `last` and `forming`. The exit planner (#8) reads the entry price from `trigger.price`. A refused run writes nothing.

## Exit planner (`trader-exit`)

Writes the plan: stop, take-profit, `max_hold_minutes`. Prices are rounded to the Pair's tick (stop and take-profit down, **Money: Net Risk**), and figures are net of fees and slippage, from the `net-risk` block, which this slice creates. The plan's exits become the Order List's legs. There is no `flat_by`. Settled in issue #8:

- **Entry**: read from `trader/entry.json` (`trigger.price`), or a Pair with `--entry PRICE`. An entry that has not triggered is refused unless `--entry` gives a price to plan ahead at. The plan's `entry` is the Order List's limit, `entry_limit` of the trigger.
- **Stops**: `or-mid` (the default with an Opening Range), `or-low`, `price:X`, `pct:X` and `atr:K`. The percent and the ATR count from the trigger price, not the limit. A stop must sit at least 0.05% under the trigger. The ATR is the plain average true range of the 14 bars up to the trigger, across midnight if needed; it reads 15 bars and is refused when any is missing (**Closed bars**, Gaps).
- **Targets**: an `R` is a Net Risk, so `2R` (the default) puts the take-profit where Net Reward is 2 times Net Risk, then rounds it down to the tick. The rounded trade therefore shows slightly under 2, and a `1R` plan falls just under a `min_reward_risk` of 1.0. `price:X` rounds down too.
- **Figures** come from `assess` at the quantity `max_order_usdt` buys (4000 by default). They are an example: the budget sizes the trade. A quantity that leaves nothing to sell after the fee is refused; venue-filter `failures` and a reward-to-risk under `min_reward_risk` are notes, since the budget and the risk check block on them.
- **Max Hold**: `--max-hold`, or `max_hold_minutes` in the config. Anything but a whole number above zero and a multiple of 5 is refused.
- **Defaults** without a config file are the example config's, including `slippage_pct` and `entry_buffer_pct` at 0.05. A config key set to `null` is refused.
- **`trader/plan.json`** (also what `plan --json` prints): `created_by`, `created_ms`, `source`, `offline` (offline runs only), `symbol`, `setup`, `day` (the trigger's Trading Day), `trigger` (`price`, `open_ms`, `closed_ms`; the moments are `null` for a price given by hand), `opening_range` (`high`, `low`, or `null`), `entry`, `stop`, `take_profit` (canonical), `max_hold_minutes`, `stop_rule`, `stop_why`, `target_rule`, `costs`, `figures` (`qty`, `exit_qty`, `cost`, `entry_fee`, `stop_fee`, `stop_slippage`, `tp_fee`, `net_risk`, `net_reward`, `failures`), `reward_risk` (4 places, rounded down) and `notes`. `costs`, `figures` and `reward_risk` are display only: the budget and the risk check compute their own. A refused run writes nothing.

## Time Machine (`trader-timemachine`)

- Speed: replays use the same `Decimal` fill rules as paper trading (**Numbers**), so the build measures the run time of 10,000 replays and keeps it usable. `walk` stops reading at the exit bar, so a replay draws no bars after its trade closes.
- Horizon: `max_hold_minutes / 5` bars from the entry bar (96 by default), crossing midnight UTC as needed.
- Random replays (10,000, seeded): each 5-minute step is drawn from the Pair's own bars at the same UTC time of day over the last 60 days (configurable).
- Past-session check: the same rule re-run on past days. For the ORB setup, only the last 60 days' New York weekdays count.
- Fills follow the `fill-rules` block (**Fill Rules**): one `enter` at the limit, a `walk` per replay, and `market_exit` for a trade still open. Outcomes: take-profit first, stop first, still open at Max Hold (scored as a market exit at bar 96's close, with taker fee and slippage). All results are net.
- It still refuses when the pool is too thin (fewer than 20 usable days).

Settled in issue #9:

- **Usable day**: one of the 60 Trading Days before the plan's (`--days`) with all 288 bars, and the bar before them, which its first bar is measured from. A day with a gap is left out and named (**Closed bars**, Gaps). The plan's own day is never in the pool, and no bar after the entry is read.
- **The draw**: a pool bar is its open, high, low and close over the close of the bar before it. Each step picks one usable day's bar for exactly its own UTC slot (the equities `--window` of neighbouring slots is gone) and scales it to the price so far. Draws use `random.Random(seed).random()`, the one method Python keeps the same for a seed in every version.
- **Prices**: the path starts at the trigger price, the entry bar's close, while the position pays the plan's `entry` limit. Drawn prices are not rounded to the tick.
- **Entry moment**: `trigger.closed_ms`, or the last bar closed at the run's moment for a price given by hand. A trigger that is not that bar's close on Binance is refused.
- **Quantity**: what `max_order_usdt` buys at the limit, as in the exit planner's figures. It moves the results only through the rounding to the step, since they are shown in R, the plan's Net Risk (a market exit at the stop, less the cost).
- **Costs** come from `trader/config.json`, as in the budget. A plan whose `entry` is not its trigger plus `entry_buffer_pct` is refused, and so is a plan for another Trading Day (`--now` replays it as of then).
- **Past-session check**: an `orb` plan takes each New York weekday's first close above its Opening Range, inside the quiet hours, and sets that day's entry, stop and take-profit by the plan's rules, as the exit planner would (a stop it would refuse is no trade). A `level` plan has no level at older prices, so it buys at the same UTC time each day. A `price:X` stop or target keeps its distance in percent. It uses every day with the bars it needs, not only usable ones. A day whose Max Hold ends after the plan's entry is left out, so no trade is scored early.
- **Shares** are percentages to 2 places. What rounding leaves goes to the largest remainders, so the three always sum to 100.00.
- **Verdict**: the take-profit's share of the replays that hit one side, against `1 / (1 + R)` at the net reward-to-risk. Under 5 points apart is break-even, 15 or more is strong.
- **Run time**, measured on 2026-12-25 (4 cores, Python 3.13): 10,000 replays of the recorded BTCUSDT plan take about 0.5 s, and about 2.4 s when no replay exits before its 96th bar. A 24-hour Max Hold with no exits takes about 9 s. Reading the 60 days live is 18 requests, which took most of a 51 s run on a slow connection. A Max Hold over 7 days is refused.
- **`trader/timemachine.json`** (also what `run --json` prints): `created_by`, `created_ms`, `source`, `offline` (offline runs only), `symbol`, `setup`, `day`, `entered_ms`, `trigger`, `entry`, `stop`, `take_profit`, `max_hold_minutes`, `stop_rule`, `target_rule`, `costs`, `qty`, `net_risk`, `reward_risk`, `pool` (`days`, `usable`, `from`, `to`, `left_out`), `replays` (`count`, `seed`, `bars`, `counts`, `share_pct`, `net_winners`, `average_r`), `bands` (the 5th, 25th, 50th, 75th and 95th percentile of 2,000 paths at the entry and at each bar's close, had nothing sold), `past` (`days`, `no_data`, `no_trigger`, `refused`, `unfinished`, `traded`, `trades`, and with any trade the same figures as `replays`), `verdict` and `notes`. No other skill reads it. A refused run writes nothing.
- **Removed**: a plan given as flags (`exit.py plan PAIR --entry PRICE` makes one), `--until`, `--window`, sells, the sample paths and the histogram.

## Budget (`trader-budget`)

Sizes with the `net-risk` block's `size` (**Money: Net Risk**), passing the smallest of its spend limits as `max_spend_usdt`, and writes one proposed Order List to `trader/orders.json` with the `order-list` block's `entry_order` (**Order List**). It blocks when the sized trade has any `failures`, or its cost is under `min_order_usdt`. Settled in issue #10:

- **Entry**: `entry_limit` of the plan's `trigger.price` with the budget's own `costs`. A plan whose `entry` differs (another `entry_buffer_pct`, or a hand edit) is refused, since its take-profit was placed for that entry. There is no market order, no `--limit`, and no price refresh: the all-or-nothing limit is the worst price.
- **Spend limits**: position (`max_position_pct` of `budget`, less the cost of what is already held of the Pair), `max_order_usdt`, and cash (the smaller of `budget` less the cost of every open position and the portfolio's cash, less `cash_buffer_pct` of `budget`). The first of the smallest is the one named. A limit with nothing left is refused.
- **`trader/portfolio.json`**, optional: it reads `cash`, and `symbol` and `cost` (USDT) of each row of `positions`, which holds open positions only. All are Decimal Strings; a JSON number is refused. The broker (#12) writes these keys.
- **Also refused**: a reward-to-risk under `min_reward_risk`, a Pair on `blocked`, and a plan whose `day` is not the run's Trading Day or whose trigger closed after the run's moment. Quiet hours, `opoAllowed`, day limits and live prices are the risk check's.
- **Config**: `budget` has no default; `--budget` replaces it for one run. A key set to `null` is refused.
- **`trader/orders.json`** (also what `--json` prints): `created_by`, `created_ms`, `source`, `offline` (offline runs only), `status` (`"proposed"`), `paper` and `orders`, one entry Proposal. Its `plan` holds `setup`, `day`, `bound_by` (`max_loss`, `max_position`, `max_order`, `cash` or `max_qty`), `exit_qty`, `cost`, `entry_fee`, `net_risk`, `net_reward` and `reward_risk`. A refused run writes nothing, so an earlier file stays; its Fingerprint still names that earlier trade.
- **Removed**: the weights mode (`--weights`, `--targets`, `targets.example.json`). It wrote plain buys with no stop, which are not Proposals.

## Order List (the unit of every trade)

Decided in issue #28 (ADR 0011). Vocabulary: **Order List**, **Flatten**, **Proposal** and **Fingerprint** in `GLOSSARY.md`.

One Binance OPOCO order list (`POST /api/v3/orderList/opoco` semantics):

- **Working**: BUY `LIMIT`, price = trigger price plus `entry_buffer_pct`, rounded up to the tick (`entry_limit`). All or nothing (`FOK`), so the exits never protect a partial fill. Binance's docs accept `FOK` on an OPOCO working order (issue #3), and a signed Testnet order confirmed it on 2026-12-25 (#30).
- **Pending**: SELL OCO, above = `LIMIT_MAKER` take-profit, below = `STOP_LOSS` (market trigger). The pending quantity is what the buy actually received after commission, rounded to the step (OPOCO does this; no manual `pendingQuantity`).
- `trader-risk` blocks an entry on any Pair whose `exchangeInfo` shows `opoAllowed: false`. It never falls back to an entry without exchange-side exits.
- `portfolio.json` records the net base quantity actually held, so exits and Flatten orders match the real balance. A Flatten sells it rounded down to the step; any remainder below one step cannot be sold and stays in the record.

### Shape in `trader/orders.json`

Each item of `orders` is a **Proposal**, a `dict` of one of two kinds. Its `order` holds Binance's own field names and exact strings, so what is shown, hashed and sent is one thing.

An entry:

```json
{"kind": "entry",
 "order": {"symbol": "BTCUSDT",
   "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
   "workingPrice": "64250.01", "workingQuantity": "0.00150",
   "pendingSide": "SELL",
   "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "65500.00",
   "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "63600.00"},
 "max_hold_minutes": 480,
 "why": "...", "plan": {}}
```

A Flatten, a market sell of the held quantity after cancelling the exit legs:

```json
{"kind": "flatten",
 "order": {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.00149"},
 "cancel_order_list_id": 1234,
 "why": "..."}
```

- **Exact keys**: every key shown for its kind is required, except `why` and `plan`, and no other key is accepted (so a Flatten has no `plan`), in the Proposal or in its `order`. The values of `symbol`, prices and quantities vary; the other `order` values are fixed as shown. So a missing stop, a sell entry, a different order type or an extra field (`workingIcebergQty`, a client order id) is refused, never ignored.
- **`why` and `plan`** are display only: optional, not hashed, and never read as the trade's figures. A `net_risk` the budget wants to show goes in `plan`.
- **`cancel_order_list_id`** is the `orderListId` recorded for the open position, an integer of 0 or more (not a JSON `true` or `false`), or `null` when no exit legs are left to cancel. In paper, the broker gives each placed Order List an integer id of its own in the same field. The one "yes" covers the cancel and the sell, because the Coin has no stop between them.
- **Client order ids** are refused until #17 shows what the official MCP's order tool accepts. Mapping `order` onto that tool's input is also #17's.

### Block

`order-list`, a pure Shared Block (no I/O, no clock). It uses `precision` and `errors`, so every script that carries it carries those too. Carried by `trader-budget` (#10, which creates it), `trader-risk` (#11) and `trader-broker` (#12). It takes the place of the planned `fingerprint` block.

### Interface

Four functions. `filters` is the `dict` the `net-risk` block takes (**Money: Net Risk**, Interface). Prices and quantities go in and come out as `Decimal`.

- `entry_order(pair, entry, stop, take_profit, qty, max_hold_minutes, filters, why="", plan=None)`: an entry Proposal, written in canonical form (**Numbers**). Prices and quantity come in `assess`'s order. The budget calls it.
- `flatten_order(pair, qty, cancel_order_list_id, filters, why="")`: a Flatten Proposal. The broker calls it.
- `read_order(proposal)`: checks a Proposal and returns what it says, with its Fingerprint. The risk check and the broker read every Proposal through it, and nothing else reads the fields of `order`.
- `off_grid(proposal, filters)`: the names of the `order` fields whose value is not in canonical form for the Pair's tick or step, in the order shown above, empty when all are. It runs `read_order`'s checks first.

Both builders refuse (`BlockError`) a price or quantity off its tick or step rather than round it, and pass their result through `read_order`, so nothing they return can fail it.

`read_order` raises `BlockError`, naming the field, unless all of these hold:

- the keys and fixed values are exactly as above;
- `symbol` is a Pair: capital letters and digits, ending in `USDT`;
- prices and quantities are Decimal Strings above zero (a JSON number is refused, **Numbers**);
- for an entry, `stop < entry < take_profit`, and `max_hold_minutes` is an integer above zero and a multiple of 5.

It needs no `filters`, so it cannot tell whether a value is on the tick: that is `off_grid`'s. It returns a plain `dict`:

| key | value |
| --- | --- |
| `kind` | `"entry"` or `"flatten"` |
| `pair`, `qty` | the Pair and the quantity bought or sold |
| `entry`, `stop`, `take_profit`, `max_hold_minutes` | entry only: the names `assess` and `enter` use for the same prices (`enter` calls the entry `limit`) |
| `cancel_order_list_id` | Flatten only |
| `fingerprint` | below |

### Fingerprint

The first 16 hex characters of the SHA-256 of the Proposal without `why` and `plan`, as JSON with sorted keys and no spaces (`json.dumps(core, sort_keys=True, separators=(",", ":"))`, UTF-8). It therefore covers `kind`, every field of `order`, and `max_hold_minutes` or `cancel_order_list_id`. It comes only from `read_order`; there is no separate function, so an order that was not checked has no Fingerprint. It holds no timestamp: re-running the budget on the same trade gives the same Fingerprint, not a second order that looks new.

### Approving the same Proposal again

An entry's Fingerprint gets one decision per Trading Day, with one exception: after its placed entry is recorded as expired unfilled, it may be approved again, with a risk PASS checked after that record and a new "yes". `risk.json` stores the moment of its run as `checked_ms`, and the broker compares it with the moment of the record being retried. An entry that is placed and filled (or whose outcome is not recorded yet), declined, denied or failed stays closed until the next Trading Day. This rule is for entries only. A retry is a new placed entry, so it counts again toward `max_trades_per_day` and Committed Risk (ADR 0009).

A **Flatten** that was declined, denied or failed may be approved again the same Trading Day, as often as needed, each time with a risk PASS checked after that record and a new "yes": the entry rule would lock a trader out of closing a position until the next day. Once placed, the same Flatten is closed for the day. When the cancel succeeded but the sell failed, the Coin has no stop: the broker records that the exit legs are gone and says so plainly, and the next attempt is a new Flatten with `cancel_order_list_id` `null`, which has its own Fingerprint and goes through all three Locks.

### Not in the block

- Rounding prices (`trader-exit`, `entry_limit`) and sizing (`net-risk`).
- Venue filters, money limits, `opoAllowed` and live-price checks: `trader-risk` (#11).
- Log statuses, the "yes" and the approval rule above: `trader-broker` (#12).

## Risk (`trader-risk`)

PASS or BLOCK, per Proposal in `orders.json`, bound to its Fingerprint. Each is read with the `order-list` block's `read_order`; one it refuses is a BLOCK with that message and a `null` Fingerprint, and the others are still checked. Each result in `risk.json` carries the Order List's `net_risk` (**Daily accounting**, Where a trade's Net Risk lives). Checks:

- Net Risk vs `max_loss_per_trade_usdt`
- Committed Risk vs `max_daily_loss_usdt`
- `max_trades_per_day`
- net `min_reward_risk`
- quiet hours (if set)
- cash, buffer, position and order size
- an entry placed today with no `net_risk` in the broker log blocks every new entry (**Daily accounting**, Where a trade's Net Risk lives)
- min notional and min quantity: the `net-risk` block's `failures` codes, with headroom on the exit legs (**Money: Net Risk**)
- tick and step alignment, in canonical form (`off_grid`), checked before Net Risk is computed
- `opoAllowed`
- a stop always present, and long only: `read_order` accepts no other entry
- price freshness

**Flatten** orders reduce risk: they skip every check that limits an entry (Net Risk, reward-to-risk, trade count, daily loss, missing `net_risk`, quiet hours, cash, buffer, position and order size, `opoAllowed`), and they still go through all three Locks. What is checked is that the Flatten closes only what is held: `read_order` accepts it, `off_grid` is empty, its quantity is at most the quantity held, and its `cancel_order_list_id` is the one recorded for that position (`null` only when none is live).

Settled in issue #11:

- **Reasons**: each starts with its rule's name (`net risk: ...`). Every failed rule is named. The rules that need the trade's figures are skipped only when a value is off the grid.
- **Also blocked**: a Pair on `blocked`, a status other than `TRADING`, `max_orders_per_day` orders already placed that Trading Day (a Flatten counts but is never stopped), and the same Fingerprint twice in one file (this one applies to a Flatten too).
- **Price freshness**: `ticker/price` carries no time, so a live price is as of the real clock and an offline one as of `--now`. An entry is blocked when that moment is more than 15 minutes from the run's, which only a live run with a past `--now` can be. A live run with a past `--now` writes no `risk.json` at all, so a verdict as of an earlier moment never becomes a Lock 1. The last price must also be strictly between the stop and the take-profit; above the buy limit it is a warning, since the all-or-nothing buy would simply not fill.
- **Price band**: the take-profit is held to `PERCENT_PRICE_BY_SIDE`'s `askMultiplierUp` times the last price, which stands in for Binance's 5-minute average.
- **Open orders**: counted per Pair from the open positions with a live order list (two orders, one of them a stop, each) and the entries passed in the run; a new Order List adds three orders, one stop and one list.
- **Cash, buffer and position** are the budget's own formulas (**Budget**, Spend limits).
- **`trader/portfolio.json`** (written by the broker, #12): `cash`, and for each open position `symbol`, `qty` (the net quantity held), `cost` and `order_list_id` (an integer, or `null` when no exit legs are live). A Flatten is matched to the positions of its Pair with that `order_list_id`.
- **`trader/state/broker.json`** (written by the broker, #12): `orders`, a list of records. A placed one carries `status` `placed`, `kind`, `symbol`, `at_ms` (when it was recorded, which gives its Trading Day) and `net_risk`. A closing one carries `status` `closed`, `symbol`, `exit_ms` and `pnl` (the fill result's names, `pnl` a Decimal String). An equities record's `at` is still read. A placed record counts as an entry unless its `kind` is `flatten` (or the equities `exit`), or it has no `kind` and is a sell. A placed entry whose moment cannot be read blocks new entries until the log is mended, like a missing `net_risk`; an exit whose moment cannot be read is not counted; a closing one that cannot be read is a warning.
- **`trader/state/risk.json`** (also what `--json` prints): `created_by`, `checked_ms`, `date` (the Trading Day), `source`, `offline` (offline runs only), `orders_file`, `paper`, `pass`, `block`, `today` (before the run: `trades`, `orders`, `committed_risk`, `closed`, `realized`), `warnings` and `results`. A result has `index`, `kind`, `symbol`, `verdict`, `fingerprint`, `net_risk`, `reasons` and `warnings`, plus `cost` and `reward_risk` (display only) when `net_risk` is there. A run that could not check writes nothing.
- **Config**: the limits are read like the budget's, but only for an entry. When an entry's limits or Pair cannot be read, the run stops with one line, unless the file also holds a Flatten: then the entry is a BLOCK (`unchecked`, with a `null` `net_risk`) and the Flatten is still checked. A config, portfolio or log that is not readable at all stops every run. `require_stop`, `allow_short`, `allow_margin` and `allow_options` are not read as settings; one that asks for something else is a warning.

## Order Gate and broker (`trader-broker`)

- **Lock 1**: a `trader-risk` PASS today for this exact Fingerprint; a retry needs one checked after the record it retries, an unfilled entry or a declined, denied or failed Flatten (**Order List**, Approving the same Proposal again). For an entry, the PASS must carry `net_risk`, which the broker copies into its log at the "yes" and onto the placed record (**Daily accounting**, Where a trade's Net Risk lives).
- **Lock 2**: an explicit "yes" for this one Order List or Flatten, recorded word for word (existing `parse_yes` rules: no batch yes, no "ok"/"sure").
- **Lock 3**: Claude's own MCP approval prompt for the order tool. The broker SKILL.md and the ticket say never to "always allow" the order tool. A test checks that the example MCP config does not pre-approve it. If the Binance Agentic sub-account offers "require approval on orders", turn it on as well.
- **Live**: only Binance's official remote MCP server (`https://agent.binance.com/mcp/agentic`, OAuth) in a dedicated Agentic sub-account funded with only the USDT meant for trading. Revoke the authorization when not in use. No API keys on disk. **Live trading stays blocked until** someone signs in once and confirms that the server's `tools/list` has an order-list tool able to send this OPOCO (or an equivalent entry with exchange-side OCO exits). If it cannot, there is no live trading.
- **Paper (default)**: local simulated fills in `ticket.py` through the `fill-rules` block, with catch-up before paper state is read (**Fill Rules**). No testnet.
- **Max Hold**: when it runs out, `trader-alerts` rings. Closing is a Flatten (`flatten_order`: cancel the exit legs, then sell, under one Fingerprint and one "yes", **Order List**), which needs a risk check, a "yes" and the MCP prompt. If nobody answers, the exchange stop and take-profit keep protecting the trade.
- **Exits refused after the entry fills** (live, issue #31, ADR 0012): straight after every live fill the broker step reads both exit legs. Only two confirmed `NEW` legs count as protected; the list status is never used, because it reads `ALL_DONE` after a refusal too. A status that cannot be read is read again before a Flatten is proposed. If it still cannot be read, or only one leg is live, the trader is told at once and no sale is proposed: closing that trade is settled with the MCP's tool list (#17). When both legs are refused, the position is recorded with `order_list_id` `null`, the trader is told plainly, and the answer is a Flatten with `cancel_order_list_id` `null`, through all three Locks. No replacement exits are sent, and the entry's "yes" covers nothing more. Live trading stays off until this check exists, with a `ticket.py` command that records a refused entry (`result --exits-gone` takes only a failed Flatten). How the legs are read waits for the tool list too.
- Third-party Binance MCP servers and `binance-cli` are not used (ADR 0003).

Settled in issue #12:

- **Paper's order tool**: `ticket.py mcp` is a local MCP server (standard input and output) with one tool, `place_order_list`, so Lock 3 is a real MCP approval prompt in paper too. Its arguments are what the Fingerprint covers (`kind`, `order`, and `max_hold_minutes` or `cancel_order_list_id`), so the prompt shows the exact order. No command places anything: the tool does, after it has checked today's PASS and an open "yes" again. The example MCP config registers only this server.
- **Commands**: `show`, `approve`, `decline`, `result` (`denied` or `failed`), `flatten`, `catch-up`, `log`. Each opens the `trader/` folder (`--folder`) and catches paper up first. `--now` needs `--offline`, and the reverse: a paper fill is never backdated. A PASS from recorded answers counts only in a run on recorded answers, and the reverse.
- **Catch-up for other skills**: they are not given the `fill-rules` block. Their SKILL.md says to run `ticket.py catch-up` before the portfolio or the log is read.
- **Log statuses** (`trader/state/broker.json`): `approved` (`reply`, `proposal`, `net_risk`), `declined`, `denied`, `failed`, `placed` (`order_list_id`, `net_risk`), `filled` or `expired` right after a placed entry, and `closed` (`outcome`, `exit_ms`, `exit_price`, `proceeds`, `exit_fee`, `exit_slippage`, `pnl`). Each has `at_ms`; all but `closed` have the Fingerprint.
- **Positions** (`trader/portfolio.json`): besides the keys the risk check reads, a position holds `max_hold_minutes` and `fill`, the Fill Rules' position in unrounded Decimal Strings. `qty` is the net quantity at 8 places. Coin below one step after a close moves to `dust`, by Pair. The first paper trade starts `cash` from `budget`.
- **Flatten**: sells all that can be sold of the position it names, never a part, since its exit legs are cancelled. A position whose exit legs are gone (`order_list_id` `null`, recorded by `result --status failed --exits-gone`) is not walked: nothing is left to fill.
- **Refused after the "yes"**: an entry whose ask is already at the stop or under it (Binance would reject the stop leg, #31), or that costs more than the paper cash, is recorded as `failed`, which uses the "yes" up.
- **One run at a time**: a run locks `trader/state/broker.lock` until it ends, so two never work from the same log. The log and the portfolio are first written together to `trader/state/broker.pending.json`; an interrupted save is finished by the next run.
- **A "yes"** may hold only plain words, the order's own Pair, Coin and side, and figures on its ticket. Any other word is refused, since it could name another Coin or a condition.
- **Live**: `"paper": false` refuses `approve`, `flatten` and the order tool with one line, and `show` says so.

## Fill Rules (paper fills and the Time Machine)

Decided in issue #27 (ADR 0010). Vocabulary: **Fill Rules** in `GLOSSARY.md`.

### The rules

- **Entry**: all or nothing. With a book, it fills completely at the ask when the ask is at or below the entry limit and the best ask's quantity covers the order; when the ask is at or below the limit but its quantity does not, it fills at the limit, the worst price the all-or-nothing buy accepts, since the book's deeper levels are not read. When the ask is above the limit, nothing happens. Without a book (the Time Machine) it fills at the limit, the price Net Risk assumes. The fee is the taker fee, taken from the Coin bought: the exit quantity is `qty * (1 - taker)` rounded down to the step, as in **Money: Net Risk**.
- **Stop**: fills when a bar's low reaches the stop (`l <= stop`), at the stop less `slippage_pct`, or at the bar's open less `slippage_pct` when the bar opens below the stop (a gap through it, such as after a gap in the data). Taker fee.
- **Take-profit**: fills only when a bar's high goes strictly past it (`h > take_profit`), at the take-profit itself, even when the bar opens above it. Maker fee, no slippage.
- **Both in one bar**: the stop fills first (conservative).
- **The bar the entry filled in**: its prices before the fill cannot be told apart from those after, so in that bar only the stop can fill, at the stop less slippage. The take-profit is checked from the next bar on. Bars that closed at or before the fill are not read. A Time Machine entry fills at a bar's close, so its first bar is a whole one.
- **Market exit** (Max Hold in the Time Machine, a paper Flatten): fills at a reference price less `slippage_pct`, with the taker fee. The Time Machine's reference is the last bar's close; a paper Flatten's is the bid from `fetch_book`.
- **Gaps**: a missing 5-minute slot has no prices, so nothing fills in it; the next bar's open decides whether the stop gapped (above).
- **Fees** are taken from what is received: the Coin on entry, USDT on every exit.
- Every amount is `Decimal` and unrounded (**Numbers**). Fill prices after slippage are not on the tick and are not rounded: they are an allowance, not a price sent to Binance.

### Block

`fill-rules`, a pure Shared Block (no I/O, no clock). It uses `closed-bars` (for `BAR_MS`), `precision` and `errors`, so every script that carries it carries those too, and `closed-bars` brings `clock`. Carried by `trader-broker` (#12, which creates it) and `trader-timemachine` (#9). It does not carry or call `net-risk`: it computes the same formula pieces on the actual fill, a deliberate exception to Net Risk's one formula (ADR 0010), and a test holds the two blocks to the same figures (below).

### Interface

Three functions. The inputs are the same `filters` and `costs` `dict`s the `net-risk` block takes (**Money: Net Risk**, Interface), so a caller builds them once.

- `enter(limit, qty, stop, take_profit, fill_ms, filters, costs, book=None)`: the all-or-nothing entry. Returns a **position** `dict`, or `None` when it does not fill. `book` is `fetch_book`'s `dict` (**Market data**, Interface); the broker passes it, the Time Machine leaves it out. Prices must be on the tick, `0 < stop < limit < take_profit`, and `qty` above zero and on the step, else `BlockError`, the same shape rules as `assess`. Venue filters are not checked here: the risk check did that before Lock 1. `fill_ms` is the moment of the fill: the run's moment for paper, the entry bar's close for the Time Machine.
- `walk(position, bars)`: steps 5-minute bars (the **Bar** shape) through the rules above and returns a **result**. `bars` may be any iterable, oldest first; `walk` stops reading at the bar the trade exits in, so the Time Machine can draw its bars lazily and stop drawing there. Open times must rise strictly and sit on the 5-minute grid, else `BlockError`; a gap between them is allowed. `walk` does not know Max Hold: the caller passes the bars it means, and a trade still open after the last one comes back as `"open"`.
- `market_exit(position, price, at_ms)`: the trade closed at once by a market sell at reference `price`. Returns a result with outcome `"market"`.

The position records the `costs` it was entered with, and `walk` and `market_exit` read them from there, so a later config change never alters the result of a trade already open. Neither function changes the position, so the Time Machine enters once and walks the same position in every replay.

**Position**, a plain `dict`:

| key | value |
| --- | --- |
| `fill_ms` | the moment of the entry fill |
| `entry_price` | the price the entry filled at (the ask, or the limit) |
| `qty` | the quantity bought |
| `exit_qty` | `qty * (1 - taker)` rounded down to the step: what the exits sell |
| `cost` | `qty * entry_price` in USDT |
| `entry_fee` | `(qty - exit_qty) * entry_price`, so it is never understated |
| `stop`, `take_profit` | the exit legs' prices |
| `costs` | the `costs` `dict` the entry was made with |

**Result**, a plain `dict`:

| key | value |
| --- | --- |
| `outcome` | `"stop"`, `"take_profit"`, `"market"` or `"open"` |
| `exit_ms` | the open time of the bar the stop or take-profit filled in, the bar's own moment since the fill's minute inside it is not known (a bar never straddles two Trading Days, so `trading_day(exit_ms)` is the close Trading Day, **Daily accounting**); `at_ms` for a market exit; `None` when open |
| `exit_price` | the fill price after slippage; `None` when open |
| `proceeds`, `exit_fee`, `exit_slippage` | the exit's net USDT, its fee, and its slippage allowance in USDT (0 for the take-profit); `None` when open |
| `pnl` | `proceeds - cost`: the trade's net result after every fee and slippage; `None` when open |
| `bars_read` | how many bars `walk` read, the exit bar included (0 for `market_exit`) |
| `last_ms`, `last_close` | the open time and close of the last bar read, for marking a trade still open (`None` when no bar was read) |

**The two blocks agree**: a trade entered at its limit and stopped out without a gap has `pnl == -net_risk` from `assess` on the same prices, quantity, `filters` and `costs`, exactly, and one that takes profit has `pnl == net_reward`. The multiplications are exact in `Decimal` (**Numbers**, Context), so the figures match to the last digit. Neither the broker nor the Time Machine carries `net-risk`, so the check is a test that loads `net-risk` from `trader-exit` and `fill-rules` from `trader-broker` (the identity test keeps every other copy equal) and compares them on literal trades. A stop gapped through realizes more than Net Risk: that is a real loss, reported as realized profit and loss, while Committed Risk keeps the figure the PASS carried (**Daily accounting**), since a limit can only be checked before the trade.

### Who calls it, and when

- **Paper entry** (`trader-broker`, #12): after the three Locks, the broker reads `fetch_book` and calls `enter` with the run's moment. `None` is recorded as an entry that expired unfilled; it still counts in Committed Risk (**Daily accounting**).
- **Catch-up**: before any skill reads paper state, each open paper position is walked again from its entry fill: the 5-minute bars from the one holding `fill_ms` up to the run's moment, through `closed_bars`. A stop or take-profit is then recorded at the bar it filled in, however long the user was away. Re-walking from the fill rather than from the last check stores no cursor and gives the same answer every time; a closed position is never walked again. How the position and its exit are stored is #12's.
- **Max Hold in paper**: nothing fills when it runs out. `trader-alerts` rings, and the exit legs keep protecting the trade until a Flatten (**Order Gate and broker**).
- **Paper Flatten**: once through the three Locks, `market_exit` at the bid from `fetch_book`, at the run's moment.
- **Time Machine** (#9): one `enter` at the limit without a book, with `fill_ms` the entry bar's close; then, for each replay, `walk` over the `max_hold_minutes / 5` bars after the entry bar (96 by default). Drawn bars take the open times of the slots they stand for, `fill_ms + k * BAR_MS["5m"]` for `k` from 0, so the last one closes exactly at Max Hold's end. A result still `"open"` is scored with `market_exit` at `last_close`, at that close moment. The past-session check walks each day's real bars from the entry bar up to Max Hold's end the same way; when a gap leaves fewer bars, the trade is scored at the last bar that exists.

### Not in the block

- Which bars to fetch, Max Hold's end and the Time Machine's draws: the callers above.
- Storing positions and exits in `trader/` files, and the broker log's statuses: #12.
- The quantity the Time Machine replays: #9.
- An exit leg rejected after the entry fills: paper assumes the legs were accepted (the risk check's headroom is there to make it so); what the pack does when Binance rejects one is in **Order Gate and broker** (ADR 0012).

## Alerts (`trader-alerts`)

- Rules: stop, target and Max Hold (from the plan), `above`/`below`, `pct_move`, and `time` (UTC). Removed: `opening_bell`, `before_close`, NYSE logic.
- `pct_move` measures against the price 24 hours ago (the `ticker/24hr` percent change) and rings at most once per Trading Day.
- Quotes come from Binance `ticker/price` (Yahoo and Stooq removed).

Settled in issue #13:

- **Max Hold** is counted at every check from each open position's entry fill in `trader/portfolio.json` (`fill.fill_ms` plus its `max_hold_minutes`), not from the plan, which has no fill. One `max_hold` rule covers every open trade in its Pair, and rings once per trade.
- **Stop and target**: `add --from-plan` writes one of each for the Pair, with the plan's prices and `day` and `"trades": true`. While a trade in the Pair is open, its own stop and take-profit from `trader/portfolio.json` are watched in their place, on any Trading Day, and ring once per trade. So a fill after midnight, a stop that already rang before the entry, or a new plan for the same Pair never leaves an open trade without its alerts.
- **`time`** rings once for each moment it was set for, on the first check after it, so 23:58 is not lost between two checks. One added after its time that day waits for the next: the rule needs `added_ms`, which `add --at` writes.
- **State** is saved after the alerts are printed, and merged into the file as it is then, so an alert that was not shown rings again and a `reset` during a check holds.
- **No stop** (issue #31, ADR 0012): an open trade whose `order_list_id` is `null` rings on every check until it is closed. No rule asks for it, the state does not record it, and it still rings, with an `error:` line, when there are no rules, when the rules or state file cannot be read, or when the rest of the position is damaged.
- **`pct_move`** has no reference price of its own, and the `clock` command is gone with the NYSE hours.
- **`trader/alerts.json`** holds prices and percents as Decimal Strings. A rule with a type or a key that is not known is refused, so an equities file is never half read.
- **One failure never silences the rest**: Max Hold and `time` rules ring when Binance cannot be reached, and one request reads every price, so a mistyped Pair spoils only itself.
- **`trader/prices.json`** holds the prices of the last `check` or `quote --write`, with one `as_of_ms`. No skill reads it: the risk check reads its own prices.

## News (`trader-news`)

Headlines for the Coins on the watch list, in UTC. Earnings-calendar logic gives way to Proxy Equity filings where relevant. Exact feeds are chosen at build time from free, keyless sources reachable from the README's Network setup.

Chosen in issue #14, all answering on 2026-12-25: the RSS feeds of Cointelegraph, Decrypt and The Block (one request each), Yahoo Finance's headline feed per Coin (`<COIN>-USD`), and SEC EDGAR's company Atom feed for 8-Ks. CoinDesk (HTTP 429) and CryptoSlate (403) refused the tool.

- **A headline counts for a Coin only when its title or description names it**, by symbol or by name. Being in Yahoo's feed for that Coin is not enough: the ZEC feed carries XRP stories, and `TON-USD` is not about the Coin at all.
- **Proxy Equity filings where relevant**: COIN and HOOD for every Coin; MSTR, MARA, RIOT, IBIT and FBTC when BTC is watched; ETHA when ETH is. EDGAR's Atom feed gives the acceptance time with its offset. The submissions JSON the analyst reads is not used for times: its `acceptanceDateTime` was four hours off for the same Apple filing.
- **One source down never hides the rest**: a feed that fails is a note under the headlines, a blocked lookup included. When no headline feed can be read, the lines are printed as errors and the exit is non-zero (2).
- **Blocks**: `errors`, `clock`, `dns` and `proxy-equities`. No price is read: `/trader-alerts quote` has the 24-hour move.
- **A story shows once**: copies of one headline are matched by id, link, or title on the same Trading Day, and the state remembers every copy. Filings are matched by id and link only, because their titles repeat.
- **State**: `trader/state/news.json` holds the stories already seen, by moment in milliseconds, for 30 days.

## Analyst (`trader-analyst`): context only

SEC EDGAR filings for the Proxy Equities COIN, MSTR, MARA, RIOT, HOOD, IBIT, FBTC and ETHA. Spot ETF trusts report few XBRL facts, and the tool must show what exists without failing. SKILL.md says Proxy Equities are institutional context for Spot trades.

## Pelosi (`trader-pelosi`): context only

House Clerk periodic transaction reports, filtered to crypto mentions and the Proxy Equities above. SKILL.md states that reports arrive up to 45 days after the trade, that the skill gives political and institutional context only, and that it never passes a Pair to the entry timer, the budget or the broker. It keeps the "not financial advice" line.

## Tests (`tests/test_repo.py` and per-skill tests)

- `test_root_matches_the_reel`: the exact root allowlist adds `AGENTS.md`, `docs`, `GLOSSARY.md` and `intent`. Still exact, so stray files and shared root modules fail. No `SKILL.md` outside the 11 folders.
- The em-dash rule stays strict across the whole repo (Fixtures excepted, as now).
- `ORDER_PATH` drops `trader-pelosi`.
- The config check uses the `_usdt` keys and adds `max_hold_minutes`. It drops `flat_by` and `no_entries_after` as required keys, and keeps `require_stop` true and `allow_short`/`allow_margin`/`allow_options` false.
- New: every shared block is identical across the scripts that carry it and matches the `SHARED_BLOCKS` list, and malformed markers fail (ADR 0001, **Shared Blocks** above).
- New: the example MCP config does not pre-approve the order tool.
- New: the Fill Rules: all-or-nothing entry at the ask, or at the limit when the best ask's quantity is short, or none; stop first on a bar that touches both; take-profit only strictly past; a stop gapped through fills at the open less slippage; only the stop in the entry's own bar; nothing fills in a gap; `market_exit` at a reference price; `walk` refuses bars out of order or off the grid; a trade entered at its limit realizes exactly `-net_risk` at the stop and `net_reward` at the take-profit; catch-up records an exit at the bar it filled in (**Fill Rules**).
- New: every entry result in `risk.json` carries `net_risk` (`null` only when the entry is malformed or off the tick or step, always a BLOCK); the broker copies it string for string onto its yes and placed records; Committed Risk sums those copies (an unfilled entry still counts); and an entry placed today with no `net_risk` blocks new entries but not exits (**Daily accounting**, Where a trade's Net Risk lives).
- New: the Order List block: changing any `order` field, `kind`, Max Hold or the list to cancel changes the Fingerprint, and changing `why` or `plan` does not; a missing, extra or altered field is refused; a JSON number where a Decimal String belongs is refused; `off_grid` names an aligned but non-canonical value; the builders refuse off-tick and off-step values; an unfilled entry can be approved again only with a later PASS and a new "yes", and one that filled, or was declined, denied or failed, cannot that day; a declined, denied or failed Flatten can, with a later PASS and a new "yes"; after a cancel that succeeded and a sell that failed, a Flatten with `null` passes; a Flatten for more than is held, or naming the wrong order list, is blocked (**Order List**, **Risk**).
- Reel-copy checks point at `developedbyjerry/day_trade_4_crypto`.
- All tests run offline from recorded Binance Fixtures.

## Open checks before live trading

1. Sign in to the official Binance MCP once, read `tools/list`, and confirm an order-list tool that can send the OPOCO Order List. Blocks live trading until done.
2. Binance accepts `FOK` on the OPOCO working order: yes, from the API docs (issue #3) and a signed Testnet order on 2026-12-25 (issue #30). The same run showed that when an exit leg is refused after the entry fills, both exits end `REJECTED`, the Order List still reads `ALL_DONE`, and the Coin is held with no stop: live trading must check that both exits are `NEW`. What the pack does then is a Flatten (**Order Gate and broker**, ADR 0012). Building that check blocks live trading too.
3. The account's actual Spot fee rate is 0.10% maker / 0.10% taker: read by the trader from their account on 2026-12-24 (issue #18). The `taker_fee_pct` / `maker_fee_pct` defaults already match; check again if the fee tier changes. Paying fees in BNB must stay off: Net Risk assumes the entry fee comes out of the Coin bought.
4. The trader confirmed that no entry applies to them on Binance's [List of Prohibited Countries](https://www.binance.com/en/legal/list-of-prohibited-countries) (updated 5 January 2026, read 2026-12-24, issue #18). Binance can change the list without notice, so read it again just before going live.
