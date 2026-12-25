---
name: trader-timemachine
description: >-
  Time Machine. Replays a planned trade before you risk a dollar: 10,000
  simulated runs of it, plus the same rule on every past day that fits. Takes
  the plan from trader-exit (entry limit, stop, take-profit, Max Hold), draws
  each 5-minute bar from the Binance USDT Pair's own bars at the same UTC time
  of day over the last 60 days, across midnight if the hold runs there, and
  fills it with the same rules as paper trading. Prints how often the
  take-profit came first, the stop came first, or the trade was still open at
  Max Hold, the average R after fees and slippage, the past check, and one
  honest verdict, then hands off to /trader-budget. Long only. It never places
  an order. Use when the user says "run the time machine", "replay this
  trade", "what are the odds", "simulate this trade", "monte carlo", "backtest
  this setup", "how often does this hit the target", "is this a coin flip", or
  after /trader-exit writes a plan, before /trader-budget.
argument-hint: "[--seed N] [--replays N] [--days N]"
---

# trader-timemachine

The Time Machine sits between the plan and the money. trader-exit has set the
entry limit, the stop, the take-profit and Max Hold. Before anything is sized
or sent, this skill asks one question: if the next hours play out like the
Pair's own last 60 days, which comes first, the take-profit, the stop, or the
end of Max Hold? It answers with 10,000 replays, and with what the same rule
really did on those days. It is a simulation built from the Pair's own recent
bars, not a prediction. Day trading loses most people money, and a
good-looking replay does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --write            # also save trader/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --seed 7 --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N` (default 10,000), `--seed N` (default 19), `--days N`
(past days to draw from, default 60), `--plan FILE`, `--config FILE`, `--now` (a
past moment that says its zone: `Z`, an offset like `-05:00`, or ` NY`), and
`--offline DIR` (recorded Binance answers, needs `--now`). Exit code 0 with a
result, 1 when it was refused (the reason is one plain line). The replays
take seconds. Reading 60 days of bars is 18 requests, which can take up to a
minute on a slow connection.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | today's plan from trader-exit: the Pair, `trigger`, `entry`, `stop`, `take_profit`, `max_hold_minutes`, `stop_rule`, `target_rule` |
| `trader/config.json` | `taker_fee_pct` and `maker_fee_pct` (0.10), `slippage_pct` and `entry_buffer_pct` (0.05), `max_order_usdt` (4000: the order replayed), and the quiet hours, for the past check. Optional |
| Binance market data | 60 days of the Pair's 5-minute bars, its tick and its step. Free, no key |
| `trader/timemachine.json` | with `--write`: the plan replayed, `pool`, `replays` (counts, `share_pct`, `net_winners`, `average_r`), `bands` (the fan chart), `past` with every past trade, `verdict` and `notes` |

## How it works

1. **The pool.** The 60 Trading Days (UTC) before the plan's. A day is usable
   when it has all 288 five-minute bars and the bar before them; a day with a
   gap is left out and named. Each bar is kept as its open, high, low and close
   over the close of the bar before it. Fewer than 20 usable days is refused.
2. **One replay.** The buy fills at the plan's entry limit, the worst price it
   accepts, and the price starts at the trigger. For each 5-minute bar up to Max
   Hold (96 bars by default), it draws one past bar from the same UTC time of
   day and scales it to the price so far.
3. **The fills** are the Fill Rules, the same code paper trading uses. A bar that
   touches both exits counts as the stop. The take-profit fills only once the
   price goes past it. A stop the price opens under fills at that open, so a
   replay can lose more than 1R.
4. **Three outcomes**, which always sum to 100%: take-profit first, stop first,
   or still open. A trade still open at Max Hold is scored as sold at the market
   at the last close. Every result is net of fees and slippage. 1R is the plan's
   Net Risk.
5. **The past check** runs the plan's own rule on the same 60 days, on the bars
   as they really were. An Opening Range breakout looks at New York weekdays
   only: the first close above that day's range, with the plan's stop and target
   rules. A level has no meaning at older prices, so a level setup buys at the
   same UTC time on every day. A stop or target given as a price keeps its
   distance in percent.
6. **The verdict** looks at the replays that hit one side. A bigger take-profit
   needs to come first less often to break even: 1 in (1 + R), so 50% at a net 1R
   and 33% at 2R. Less than 5 points from that: "Close to a coin flip" at 1R,
   "Close to break-even" at any other R. 5 to 15 points: "Leans toward" one side.
   15 or more: "Strongly toward" it. A note follows when more than 40% of the
   replays were still open, or when the average R goes against the lean.

**The seed.** Same plan, same bars, same seed: the same numbers, on any machine.
Say the seed with every result so the user can repeat it.

**Refused, in one plain line:** fewer than 20 usable days, a plan from another
day, a trigger that is not that bar's close on Binance, an entry that does not
match the config's `entry_buffer_pct`, and a Max Hold over 7 days.

## Steps

1. Make sure `trader/plan.json` is today's plan from `/trader-exit`. If there is
   none, run that first. It also makes a plan from a Pair and a price.
2. Run `timemachine.py run --write`.
3. Tell the user, in this order: the three outcomes, the share that made money,
   the average R, the past check, then the verdict and any note under it exactly
   as printed. Say the seed.
4. If the verdict is a coin flip, close to break-even or toward the stop, say so
   plainly. Do not dress it up. If the past check and the replays disagree, say
   that too, and how few trades the past check has.
5. Say once that this is built from the last 60 days and is not a prediction:
   news, a hack or an exchange halt can do things those days never did. Check
   `/trader-news` for the Coin before going on.
6. If the user still wants the trade, hand off to `/trader-budget` to size it.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Example

BTCUSDT, Tuesday December 22 2026, real Binance bars, from the recording the
tests use. The plan is the one in `/trader-exit`'s example: triggered at 15:40
UTC at 45594.83, stop at the Opening Range midpoint, take-profit at 2R.

```
python3 timemachine.py run --offline tests/fixtures/binance/2026-12-60d --now "2026-12-22 15:41Z"
Time Machine: BTCUSDT long on Binance Spot, bought 2026-12-22T15:40:00Z at up to 45617.63, stop 45379.10, take-profit 46417.81, Max Hold 480 minutes.
10,000 replays of 96 five-minute bars, seed 19. Each bar is one of BTCUSDT's own from the same time of day, on 60 usable days, 2026-10-23 to 2026-12-21.
  Take-profit first   17.96%
  Stop first          79.76%
  Still open           2.28%  sold at the market when Max Hold runs out
  Made money          19.54%  after fees and slippage
  Average R          -0.430   1R is the Net Risk; the take-profit pays 1.9999R
  Price at Max Hold, had nothing sold: median 45456.76, 90% of paths between 43762.43 and 47058.14.
Past check: the same breakout, stop and target rules on the 42 New York weekdays of the last 60 days, on their real bars.
  27 trades: 2 take-profit, 19 stop, 6 still open at Max Hold. 5 made money. Average R -0.491.
  Days without a trade: 15 never triggered.
Leans toward the stop: at a net 2R the take-profit has to come first in 33.3% of the replays that hit one side; it did in 18.4%.
This is a simulation from BTCUSDT's own recent bars, not a prediction. --seed 19 repeats it.
Nothing was placed. Next: size it with /trader-budget.
```

A 2R take-profit has to come first in a third of the replays that hit one side.
It did in 18.4%, and the real days did no better: 2 of 21. That is the honest
answer for this plan, and it is what the user should hear before
`/trader-budget` sizes it.

## Rules

- Every number comes from the run. Never round a coin flip up into an edge.
- The verdict and the notes under it are printed by the tool. Repeat them, do not
  rewrite them. Never judge a 2R or 3R plan by take-profit first against stop
  first alone: the verdict already weighs the reward.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Bars are 5-minute bars, checked bar by bar, never tick by tick.
- One plan per run. A changed entry, stop, take-profit or Max Hold is a new run.
- Never try seeds until one looks good. The seed is for repeating a run.

## What it never does

It never places an order, never sizes a position, never changes the plan, and
never calls a result a sure thing. It never reads a bar after the entry, and
never mixes the plan's own day into the pool.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- There are no broker keys: paper trading needs none, and none ever go in the chat.
