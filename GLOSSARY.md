# Crypto Day Trader

A pack of 11 skills that takes one 1x long spot crypto trade from scan to broker ticket. No order is placed without the Order Gate.

## Language

### Market and clock

**Trading Day**:
The 24 hours from 00:00:00 to 23:59:59 UTC, named by its UTC date (`YYYY-MM-DD`). This is the only day boundary in the pack.
_Avoid_: session, market day, local day

**Coin**:
A crypto asset the pack trades, such as BTC, ETH, SOL, XRP or ADA.
_Avoid_: stock, ticker, token (when a tradable asset is meant)

**Spot**:
Buying and holding the Coin itself, paid for in full with cash, with no leverage, borrowing or short position.
_Avoid_: cash market, 1x (on its own)

**Pair**:
A Coin priced in USDT on the venue, written without a separator (`BTCUSDT`). Orders, bars and precision are all per Pair.
_Avoid_: symbol (in prose), market, BTC/USD

**Bar**:
The open, high, low, close and volume of one Pair over 5 minutes (or over one Trading Day, for daily setups), named by its open time, which also gives its Trading Day and time-of-day slot. A bar exists for the pack only once it has closed: the one still forming is never read, and a gap in the data is never filled.
_Avoid_: candle, kline (except for Binance's raw rows)

**Opening Range**:
The high and low of the first 15 minutes after the New York stock-market open, 09:30 to 09:45 New York time, whichever UTC hour that falls on. It exists only on New York weekdays (Monday to Friday, New York time).
_Avoid_: daily open, first candle

**Proxy Equity**:
A US-listed stock or spot ETF whose price follows crypto (for example COIN, MSTR, IBIT). It is read only as context for Spot trades and never traded by the pack.
_Avoid_: crypto stock, crypto equity

### Trade

**Max Hold**:
The longest a trade may stay open, counted from its entry fill and a whole number of 5-minute bars. It replaces a fixed end-of-day exit and may run past the end of the Trading Day.
_Avoid_: flat-by time, session close

**Net Risk**:
What a trade loses if its stop is hit, counting the entry fee, the exit fee and a slippage allowance as well as the price move. The entry fee is counted once, as the Coin it takes from the quantity bought. Every loss limit and reward-to-risk figure is net.
_Avoid_: risk per share, gross risk

**Net Reward**:
What a trade gains if its take-profit fills, counting the entry fee and the maker fee on the exit. Reward-to-risk is Net Reward over Net Risk.
_Avoid_: target profit, gross reward

**Committed Risk**:
The sum of the Net Risk of every trade entered on a Trading Day. It is what the daily loss limit measures, and it stays with the entry day even when the trade closes later. Each trade's figure is the one its risk PASS carried, and an entry counts once placed, even if it never fills (ADR 0009).
_Avoid_: daily P&L, realized loss (realized results are reported, never used as the limit)

**Order List**:
One trade as the venue sees it: an entry buy plus its take-profit and stop sell legs, which go live once the entry fills, sized to the quantity actually received. It has one Fingerprint and needs one "yes".
_Avoid_: bracket, order (when the whole unit is meant)

**Flatten**:
Closing an open position early, for example when Max Hold runs out: its exit legs are cancelled and the quantity held is sold at the market, under one Fingerprint and one "yes". It reduces risk, so entry limits never block it, but it still goes through the Order Gate.
_Avoid_: auto-exit, force close

**Proposal**:
An Order List or a Flatten written down to be checked, before it has passed the Order Gate.
_Avoid_: ticket, draft order

**Fill Rules**:
How a simulated trade fills, bar by bar and net of fees and slippage, the same for paper trading and the Time Machine. When a bar could have filled either exit, the Fill Rules assume the worse one.
_Avoid_: backtest engine, simulator (for the rules themselves)

**Order Path**:
The skills whose output can lead to an order. Context skills (the analyst and the Pelosi tracker) are outside it and never hand a Pair to the entry timer, the budget or the broker.
_Avoid_: pipeline, workflow (when this subset is meant)

### Order safety

**Order Gate**:
The three Locks every order must pass before it reaches the broker.
_Avoid_: safety check, approval flow

**Lock**:
One of the Order Gate's three independent checks: a risk PASS bound to the order's Fingerprint, an explicit human "yes" for that one order, and the broker connector's own approval prompt.
_Avoid_: step, gate (for a single check)

**Fingerprint**:
A short hash of everything a "yes" covers: every field sent to the broker, plus Max Hold for an Order List or the exit legs to cancel for a Flatten. A "yes" or a risk PASS applies only to the order that was checked. A Proposal with a missing or unexpected field has no Fingerprint.
_Avoid_: order id, checksum

### Code

**Shared Block**:
A piece of code copied byte for byte into every script that needs it, between `# --- shared: <name> ---` and `# --- end shared: <name> ---` markers, never imported (ADR 0001). Named in kebab-case for what it is, not for which skill uses it; the planned names are in `intent/spec.md` (Shared Blocks).
_Avoid_: shared module, helper, utils

**BlockError**:
The one error a Shared Block raises, defined in the `errors` block. Each script turns it into its own one-line message and a non-zero exit.
_Avoid_: shared exception, ValueError (for a block's failure)

**Fixture**:
A data source's answers (Binance, SEC EDGAR, the House Clerk) recorded once and replayed offline, so tests and `--offline` runs never go online. Binance Fixtures are kept by what was asked (endpoint, Pair, interval) rather than by the exact request, so they still answer when a script pages differently or moves its moment within the recorded span (ADR 0008).
_Avoid_: mock, cassette, snapshot (for the whole recording)

**Source**:
The one object a script reads Binance through, built once in `main()` and passed down: live from Binance, or from a Fixture with `--offline`. Its only method is `get(path, params)` (ADR 0008).
_Avoid_: client, transport, fetcher

**Decimal String**:
A price, quantity or USDT amount written as a JSON string in the plain decimal notation Binance's API uses (`"64250.01"`, `"0.00150"`), and read into a `Decimal`. USDT amounts are written at 8 decimal places. Once rounded, a price carries exactly its tick's decimal places and a quantity its step's, so each value has one spelling (ADR 0004).
_Avoid_: price string, raw string (when the canonical form is meant)
