---
name: trader-budget
description: >-
  Budget Manager. Sizes one trade to your budget and your max loss. Reads the
  exit plan from trader-exit (entry, stop, take-profit, Max Hold), finds the
  largest quantity whose Net Risk, after fees and slippage, stays inside your
  max loss and whose cost stays inside your position, order and cash limits,
  and says which limit decided it. Writes one Order List to
  trader/orders.json: an all-or-nothing buy limit, then a take-profit and a
  stop that Binance holds once the buy fills. A trade too small for Binance
  is refused, never rounded up. Nothing is placed. Use when the user says
  "how much should I buy", "size this trade", "what size", "I have 5,000
  USDT", "I only want to risk 50 a trade", "set my rules", "keep 10% in
  cash", or after /trader-exit writes a plan.
argument-hint: "[--budget USDT] [--write]"
---

# trader-budget

The Budget Manager turns a plan (buy BTCUSDT at 45617.63, stop 45379.10) into
an exact Order List (buy 0.08220 BTC, with both exits attached), inside rules
the user sets once. It writes a proposal only: `/trader-risk` checks it and
`/trader-broker` asks the user yes or no. Day trading loses most people money.
Sizing to a max loss keeps each loss small; it does not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                  # trader/plan.json + trader/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --write          # also write trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --budget 2000    # another budget for this one run
```

Other flags: `--plan FILE`, `--config FILE`, `--portfolio FILE`, `--json`,
`--now` (a past moment that says its zone: `Z`, an offset like `-05:00`, or
` NY`), and `--offline DIR` (recorded Binance answers, needs `--now`).
Exit code 0 with an Order List, 1 when it was refused (the reason is one plain
line). A refused run writes nothing, so an older `trader/orders.json` stays.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | the rules (start from `config.example.json` in this folder) |
| `trader/plan.json` | the trade from trader-exit: the trigger, the entry, the stop, the take-profit, Max Hold |
| `trader/portfolio.json` | optional: `cash`, and the `symbol` and `cost` of each open position |
| Binance market data | the Pair's tick, step and smallest order. Free, no key |
| `trader/orders.json` | with `--write`: the one proposed Order List |

## Step 1: set the rules once

If `trader/config.json` does not exist, copy `config.example.json` into
`trader/config.json` and ask the user for each value in plain words:

- **budget**: how much USDT this is for. Only money they can afford to lose.
- **cash_buffer_pct**: how much of it always stays in cash (default 10).
- **max_loss_per_trade_usdt**: the most one trade may lose if its stop is hit,
  after fees and slippage (default 50). A gap through the stop can lose more.
- **max_position_pct**, **max_order_usdt**, **min_order_usdt**: the biggest
  position in one Pair (75% of the budget), the biggest order (4000 USDT) and
  the smallest (5 USDT).
- **taker_fee_pct**, **maker_fee_pct**: 0.10 each. Confirm them on their Binance
  fee page, with paying fees in BNB turned off.
- **min_reward_risk** (1.0), after fees and slippage. Both this skill and
  trader-risk refuse a trade under it.
- The day limits trader-risk enforces: **max_daily_loss_usdt** (150),
  **max_trades_per_day** (3), and optional quiet hours **no_entries_before** /
  **no_entries_after** in UTC (off by default; the crypto market never closes).
- **blocked**: Pairs they never want to trade.
- Keep **paper** true until they have watched it work on paper.

## Step 2: size the trade

If `trader/portfolio.json` exists, first run `/trader-broker`'s `ticket.py catch-up`,
so cash from a trade that closed while the user was away is counted.

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

The quantity is the largest one, on the Pair's step, inside every limit:

| limit | what it caps |
| --- | --- |
| max loss | Net Risk: the price move to the stop, the entry fee, the exit fee and slippage |
| position | the cost, plus what is already held of this Pair, against `max_position_pct` of the budget |
| max order | the cost, against `max_order_usdt` |
| cash | the cost, against what open positions leave of the budget (or the cash in `trader/portfolio.json`, when that is less), minus the buffer |

Binance's own largest market sell for the Pair is a limit too. The cost is
counted at the entry limit, the most the buy can pay.

It refuses, and writes no Order List, when:

- the trade is too small for Binance. The exits are checked with 10% to spare,
  because Binance checks them only after the buy has filled;
- the cost is under `min_order_usdt`, or reward-to-risk is under `min_reward_risk`;
- nothing is left to spend, or the Pair is blocked;
- the plan is for another Trading Day (UTC), or its entry was priced with a
  different `entry_buffer_pct`: make a new one.

Say the reason to the user in one line. Never raise a limit to get around it.

## Step 3: show the user

Show the quantity, the limit that decided it, the cost, the Net Risk and the
Max Hold. Say plainly that a stop is a plan, not a guarantee. Then hand over to
`/trader-risk`, which checks this exact Order List against the day's limits.

## The Order List

One trade is one Order List, with one "yes". The buy fills completely or not at
all. Once it has filled, Binance itself holds both exits, sized to what the
buy left after its fee, and when one fills the other is cancelled:

```json
{"kind": "entry",
 "order": {"symbol": "BTCUSDT",
   "workingType": "LIMIT", "workingSide": "BUY", "workingTimeInForce": "FOK",
   "workingPrice": "45617.63", "workingQuantity": "0.08220",
   "pendingSide": "SELL",
   "pendingAboveType": "LIMIT_MAKER", "pendingAbovePrice": "46417.81",
   "pendingBelowType": "STOP_LOSS", "pendingBelowStopPrice": "45379.10"},
 "max_hold_minutes": 480,
 "why": "...", "plan": {"net_risk": "29.27853881"}}
```

A risk PASS and a "yes" are bound to its Fingerprint, which covers every field
of `order` and Max Hold. Change any of them, even a trailing zero, and it is a
different Order List that needs both again. `why` and `plan` (shortened here) are
notes: they are never sent, and trader-risk works out its own figures. Never
edit the file by hand.

## Example

BTCUSDT, Tuesday December 22 2026, real Binance prices, from the recording the
tests use, with the example config:

```
python3 size.py --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:42Z"
Order List: BTCUSDT long on Binance Spot, Trading Day 2026-12-22, paper.
  Buy             0.08220 BTC at 45617.63 or lower, all or nothing
  Stop            45379.10  a market sell once the price gets there
  Take-profit     46417.81  a maker-only limit sell
  Max Hold        480 minutes (8h00) from the entry fill
  Cost            3749.77 USDT. The exits sell 0.08211 BTC, what the entry fee leaves
  Net Risk        29.28 USDT if the stop is hit, after fees and slippage
  Net Reward      57.79 USDT if the take-profit fills, after fees
  Reward-to-risk  1.9736
Limits, in USDT:
  Max loss        50.00  max_loss_per_trade_usdt
  Position      3750.00  75% of the 5000.00 budget  <- decides the size
  Max order     4000.00  max_order_usdt
  Cash          4500.00  the budget, 5000.00, less the 500.00 buffer
A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Nothing was placed. Next: /trader-risk checks it, then /trader-broker asks you yes or no.
```

With a max loss of 20 USDT instead, the max loss decides: 0.05636 BTC.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Rules

- Proposals only. This skill never calls a broker tool.
- Never size money the user has not said is for this. Ask for the budget and the max loss.
- Every number comes from the config, the plan, the portfolio or Binance. Nothing is guessed.
- No projections: never say what a trade will make. A target is a plan, not a forecast.
- Quote the net figures. Long only.

## What it never does

It never places, approves or schedules an order, never raises a limit on its
own, never moves a stop to fit a bigger size, and never sizes options, margin
or short positions.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- There are no broker keys: paper trading needs none, and none ever go in the chat.
