---
name: trader-risk
description: >-
  Risk Manager. Checks every proposed Order List against your limits and
  stops anything over them, before it can reach the broker: Net Risk per
  trade, the day's Committed Risk, trades per day, reward-to-risk after fees
  and slippage, quiet hours, cash, buffer, position and order size, Binance's
  minimums, tick and step, whether Binance takes an entry with attached exits
  on the Pair, and a fresh price. A stop is always required and only long Spot
  is allowed. Closing a position early (a Flatten) is never stopped by an
  entry limit. Prints PASS or BLOCK, names every rule that failed, and records
  the verdicts so trader-broker only shows an order that passed. Use when the
  user says "check my order", "is this safe", "risk check", "does this break
  my rules", "can I take this trade", "how much have I risked today", or
  before /trader-broker, always.
argument-hint: "[path to orders.json]"
---

# trader-risk

The Risk Manager is the gate between a Proposal and the broker. Every Order
List from `/trader-budget`, and every Flatten, passes through it. A BLOCK is
final for that Proposal: it does not go to the user for a yes, and it does not
go to the broker. Most people who day trade lose money. These limits keep each
loss and each day's losses small. They do not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"               # the trader/ files; writes trader/state/risk.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --json
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write    # look without recording
```

The Pair's rules and last price come from Binance's keyless market-data host.
`--offline DIR --now "2026-12-22 15:42Z"` reads recorded answers instead. A live
run with `--now` only looks back: it records nothing.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the Proposals. Its `why` and `plan` are notes: no figure is read from them |
| `trader/config.json` | the limits (trader-budget ships `config.example.json`) |
| `trader/portfolio.json` | `cash`, and `symbol`, `qty`, `cost` and `order_list_id` of each open position; without it, the budget is the cash |
| `trader/state/broker.json` | what was placed today, with each entry's Net Risk, and what closed |
| `trader/state/risk.json` | the verdicts it writes, each bound to its Order List's Fingerprint, with its Net Risk |

## The rules for an entry

Every rule that fails is named, not only the first one.

| rule | blocks when |
| --- | --- |
| `unchecked` | its limits or its Pair cannot be read. Said this way only next to a Flatten: alone, the whole check stops with one line |
| `form` | a field is missing, added or altered. So an entry with no stop, a sell entry or another order type never passes |
| `duplicate` | the same Proposal is in the file twice |
| `grid` | a price or quantity is not in exact form for the Pair's tick or step (`0.0822` for `0.08220`) |
| `blocked` | the Pair is on your `blocked` list |
| `trading`, `opoco` | the Pair is halted, or Binance does not take an entry with attached exits on it |
| `quiet hours` | before `no_entries_before`, or at or after `no_entries_after` (UTC, off by default) |
| `trades`, `orders` | `max_trades_per_day` entries (3), or `max_orders_per_day` orders (10), are already placed today |
| `price` | there is no price from within 15 minutes of the moment checked |
| `exits` | the last price is not between the stop and the take-profit, or the take-profit is outside Binance's price band |
| `open orders` | the Pair would go over Binance's limits on open orders (5 open stops on BTCUSDT) |
| `net risk` | Net Risk is over `max_loss_per_trade_usdt` |
| `committed risk` | today's Committed Risk plus this Net Risk is over `max_daily_loss_usdt`, or an entry placed today has no Net Risk in the log |
| `reward-to-risk` | under `min_reward_risk`, after fees and slippage |
| `minimums` | too small or too large for Binance, with 10% to spare on the exits |
| `order size` | under `min_order_usdt`, or over `max_order_usdt` |
| `position` | over `max_position_pct` of the budget, with what is already held of the Pair |
| `cash`, `buffer` | it costs more than there is, or uses part of the `cash_buffer_pct` kept back |

How the numbers work:

- **Net Risk** is what the trade loses if the stop is hit: the price move, both
  fees and slippage. It is worked out here from the Order List's own prices and
  quantity, and this figure is the trade's from then on.
- **Committed Risk** is the Net Risk of every entry placed on this Trading Day
  (00:00 to 24:00 UTC), win or lose, filled or not. A trade entered before
  midnight UTC and closed after it counts only on the day it was entered.
- **Realized results** are shown by the day a trade closed. They never block.
- **Several Proposals** are checked in order, each as if the ones that passed
  before it had been placed.

## A Flatten

A Flatten closes an open position early, so it only reduces risk. None of the
limits above stop it: not the trade count, not the daily loss, not quiet hours,
not even an entry in the same file that cannot be checked. It must be in exact form
(`form`, `grid`, `duplicate`), sell no more than is held (`holding`), and cancel
the order list recorded for that position (`order list`). It still needs the
user's yes.

## What no setting changes

A stop is always required, and only long Spot paid for in full is allowed.
`require_stop`, `allow_short`, `allow_margin` and `allow_options` in the config
are ignored, and it says so when one of them asks for something else.

## Steps

1. If `trader/portfolio.json` exists, first run `/trader-broker`'s
   `ticket.py catch-up`, so a stop that filled while the user was away is counted.
   Then run `check.py`. Exit code 0 means every Proposal passed. 1 means at least one
   was blocked, or the check could not run (one plain line says why).
2. Tell the user the result in plain words: the Net Risk, reward-to-risk, and how
   much of today's limits it uses. For a BLOCK, give each reason and the fix: a
   smaller size, a new plan from `/trader-exit`, or skip the trade. Never change
   a limit yourself.
3. If the Order List changes in any way, run the check again. `/trader-broker`
   matches it by Fingerprint, and a verdict from yesterday (UTC) does not count.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Example

The Order List `/trader-budget` made for BTCUSDT on Tuesday December 22 2026,
with the example config and a last price of 45593.24:

```
PASS  #1 entry BTCUSDT, Fingerprint dddcf880ab9f291e
        buy 0.08220 at 45617.63 or lower, stop 45379.10, take-profit 46417.81, Max Hold 480 minutes
        Net Risk 29.28 USDT, cost 3749.77 USDT, reward-to-risk 1.9736
Trading Day 2026-12-22 before this run: 0 trades, 0 orders, Committed Risk 0.00 USDT.
Closed today: 0, realized 0.00 USDT (reported only, it never blocks).
1 passed, 0 blocked at 2026-12-22T15:42:00Z, paper.
A PASS is not a yes: /trader-broker asks you for each one.
```

With a max loss of 20 USDT instead:

```
BLOCK #1 entry BTCUSDT, Fingerprint dddcf880ab9f291e
        buy 0.08220 at 45617.63 or lower, stop 45379.10, take-profit 46417.81, Max Hold 480 minutes
        Net Risk 29.28 USDT, cost 3749.77 USDT, reward-to-risk 1.9736
      - net risk: 29.28 USDT if the stop is hit, over your max_loss_per_trade_usdt 20.00
Trading Day 2026-12-22 before this run: 0 trades, 0 orders, Committed Risk 0.00 USDT.
Closed today: 0, realized 0.00 USDT (reported only, it never blocks).
0 passed, 1 blocked at 2026-12-22T15:42:00Z, paper.
A BLOCK does not go to the broker.
```

## Rules

- A PASS only means the Order List may be shown to the user. It is not a yes.
- Every number comes from the config, the Order List, the portfolio, the broker's log or Binance.
- Quote the net figures. A stop is a plan, not a guarantee: a gap or a fast market can fill past it.

## What it never does

It never places an order, never edits one to make it pass, never loosens a
limit, never stops a Flatten that only closes what is held, and never treats a
PASS as the user's yes.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- There are no broker keys: paper trading needs none, and none ever go in the chat.
