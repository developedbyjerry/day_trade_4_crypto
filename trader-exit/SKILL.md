---
name: trader-exit
description: >-
  Exit Planner. Sets your stop, your take-profit and your Max Hold before you
  enter, so you know how you get out. Reads the trigger from trader-entry (or
  a USDT Pair and a price you give), puts the stop at the Opening Range
  midpoint by default (or the range low, your price, a percent, or a multiple
  of the ATR) and the take-profit at 2R, rounds both to the Pair's tick on
  Binance, and shows Net Risk, Net Reward and reward-to-risk after fees and
  slippage. Refuses a stop that is not under the entry or is too tight, and a
  Max Hold that is not whole 5-minute bars, and says why. Writes
  trader/plan.json for the Time Machine, the Budget Manager and Price Alerts.
  Long only. It never places an order. Use when the user says "where's my
  stop", "set my stop and target", "plan the exit", "when do I get out",
  "stop loss", "what's my R", "risk reward", "how long do I hold", or right
  after /trader-entry triggers, before /trader-timemachine.
argument-hint: "[PAIR --entry PRICE] [--stop or-mid|or-low|price:X|pct:X|atr:K] [--target 2R|price:X] [--max-hold MINUTES]"
---

# trader-exit

The Exit Planner decides how a trade ends before it starts. The stop is where
the setup has failed. The take-profit is where you take what you came for. Max
Hold is how long you give it. All three are set BEFORE the entry, written down
and handed on, so nobody has to decide anything in the middle of a fast move.
A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Day trading loses most people money, and a neat plan does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --write                  # trader/entry.json: midpoint stop, 2R
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop or-low --target 1.5R --write
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop atr:1.5 --max-hold 240
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan BTCUSDT --entry 45594.83 --stop pct:1
python3 "${CLAUDE_SKILL_DIR}/exit.py" show                          # the current trader/plan.json
```

Other flags: `--or-high` and `--or-low` (the Opening Range, with a Pair),
`--from FILE` (another entry file), `--config FILE`, `--json`, `--now` (a past
moment that says its zone: `Z`, an offset like `-05:00`, or ` NY`), and
`--offline DIR` (recorded Binance answers, needs `--now`). `--entry PRICE`
without a Pair plans ahead on a `trader/entry.json` that is still waiting.
Exit code 0 with a plan, 1 when it was refused (the reason is one plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/entry.json` | the trigger from trader-entry: the Pair, the price, its bar, the Opening Range |
| `trader/config.json` | `max_hold_minutes` (480), `taker_fee_pct` and `maker_fee_pct` (0.10), `slippage_pct` and `entry_buffer_pct` (0.05), `max_order_usdt` (4000), `min_reward_risk` (1.0: a note here, trader-risk enforces it). Optional |
| Binance market data | the Pair's tick and step, and the bars for an `atr:K` stop. Free, no key |
| `trader/plan.json` | with `--write`: `symbol`, `day`, `trigger`, `entry`, `stop`, `take_profit`, `max_hold_minutes`, `figures`, `reward_risk`, `notes` and the rules behind them |

Prices, quantities and USDT amounts in the file are strings, exact to the
tick, the step or 8 decimal places. Moments are UTC milliseconds.

## The rules

| stop | where it goes |
| --- | --- |
| `or-mid` | the Opening Range midpoint (the default when there is an Opening Range) |
| `or-low` | the Opening Range low: wider, so a smaller trade for the same max loss |
| `price:X` | your price |
| `pct:X` | X percent under the trigger price |
| `atr:K` | K times the average true range of the 14 five-minute bars up to the trigger, under the trigger price. Refused when a bar is missing |

A level setup has no Opening Range to lean on, so it needs a stop you name.

- **Entry.** The buy is all or nothing, with its limit at the trigger price
  plus `entry_buffer_pct`, rounded up to the tick. Every figure assumes that
  worst price.
- **Net Risk** is what the trade loses if the stop is hit: the price move, the
  entry fee, the exit fee and the slippage allowance.
- **Net Reward** is what it gains if the take-profit fills, after both fees.
  Reward-to-risk is Net Reward over Net Risk.
- **Target.** `2R` puts the take-profit where Net Reward is 2 times Net Risk,
  so it sits further away than 2 times the price distance. `1R`, `1.5R` or
  `price:X` also work.
- **Rounding.** The stop and the take-profit round down to the tick, so
  rounding never flatters a plan. A `2R` plan therefore shows slightly under 2
  (1.9999 on BTCUSDT, less on a Pair with a coarse tick), and a `1R` plan lands
  just under a `min_reward_risk` of 1.
- **Order size.** Figures are for an order of `max_order_usdt`. They are an
  example: `/trader-budget` sizes the real trade.
- **Max Hold** counts from the entry fill, 480 minutes by default. It must be a
  multiple of 5, because trades are followed on 5-minute bars. It may run past
  midnight UTC. When it runs out nothing sells by itself: the stop and the
  take-profit stay in place until the user approves a Flatten.
- **Refused, with the reason.** A stop at or above the trigger, or less than
  0.05% under it (normal wiggle would stop you out). A take-profit at or below
  the entry limit. An entry that has not triggered, unless you give `--entry`.

## Steps

1. Run it right after `/trader-entry` triggers. Before that, `--entry PRICE`
   plans ahead at the level you expect.
2. Use the default stop for an Opening Range breakout unless the user names
   another. A level setup needs one: ask.
3. Run `exit.py plan --write`. Read back the entry limit, the stop and its
   rule, the take-profit, Max Hold, Net Risk and reward-to-risk, and any note.
4. If it refuses, say the reason and what would fix it. Never loosen anything
   on your own.
5. Say once that the stop is a plan, not a guarantee.
6. Hand off to `/trader-timemachine` to replay the plan, then `/trader-budget`
   to size it. `/trader-timemachine` and `/trader-alerts` refuse this file until
   their own crypto versions land: if one does, say so.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Example

BTCUSDT, Tuesday December 22 2026, real Binance bars, from the recording the
tests use. The entry timer triggered at 15:40 UTC at 45594.83, over an Opening
Range of 45248.2 to 45510:

```
python3 exit.py plan --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:41Z"
Exit plan: BTCUSDT long on Binance Spot, Trading Day 2026-12-22, trigger 45594.83 (triggered 2026-12-22T15:40:00Z).
  Entry limit     45617.63  the trigger plus 0.05%, all or nothing
  Stop            45379.10  the Opening Range midpoint
  Take-profit     46417.81  2R: Net Reward 2 times Net Risk, rounded down
  Max Hold        480 minutes (8h00) from the entry fill
For an order of 3999.75 USDT (0.08768 BTC), after fees and slippage:
  Net Risk        30.96 USDT if the stop is hit (entry fee 4.11, exit fee 3.97, slippage 1.99)
  Net Reward      61.92 USDT if the take-profit fills (entry fee 4.11, exit fee 4.07)
  Reward-to-risk  1.9999
A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Nothing was placed. Next: replay it with /trader-timemachine, then size it with /trader-budget.
```

The price only has to fall 215.73 to reach the stop, about 18.92 USDT on this
order. Fees, slippage and the entry buffer bring the Net Risk to 30.96.

## Rules

- The stop, the take-profit and Max Hold are set before the entry, never after.
- Never move a stop further from the entry once the trade is on.
- Quote the net figures. Never give a reward-to-risk from prices alone.
- Nothing here promises winning trades or money. A 1R target is not a
  prediction that the price gets there.
- Long only. If the user wants a short, say this pack does not trade them.

## What it never does

It never places an order, never sizes a position, never widens a stop to
make a plan pass, and never calls a stop a guarantee.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
