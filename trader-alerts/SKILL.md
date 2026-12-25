---
name: trader-alerts
description: >-
  Price Alerts. Rings when a price, a stop, a target or a Max Hold hits, day
  or night. Turns the exit plan into three alerts in one go (the stop, the
  take-profit and Max Hold, counted from the real entry fill even past
  midnight UTC), plus above / below levels, moves over 24 hours, and any UTC
  time of day, each ringing once so you are not spammed. Only a trade with no
  stop rings on every check, until it is closed. Reads Binance's own
  prices, keyless, and knows no market hours because crypto has none. Use
  when the user says "alert me when", "tell me if BTC hits", "watch my stop",
  "watch my trade", "tell me when Max Hold is up", "remind me at 14:25 UTC",
  "tell me if ETH moves 5%", "get me a price", or right after /trader-exit
  writes a plan.
argument-hint: "[pair] [price]"
---

# trader-alerts

Price Alerts watches the numbers so the user does not have to stare at a
chart. An alert is information, never an order: when one rings, nothing is
sold by this skill. The stop and the take-profit of an open trade already
work at the broker. The alerts say what happened, and when it is time to
decide.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan                 # stop, target, Max Hold from trader/plan.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol BTCUSDT --above 50000
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol BTCUSDT --below 45000 --rearm
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol ETHUSDT --pct 5 --direction down
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --at 14:25 --label "New York opens in 5 minutes"
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                           # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote BTCUSDT ETHUSDT           # last price and 24-hour move
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write        # the Pairs you hold and plan -> trader/prices.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset btcusdt-above-50000
```

`--offline DIR --now "2026-12-22 16:15Z"` checks recorded Binance answers at
that moment.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the plan from trader-exit, for `add --from-plan` |
| `trader/portfolio.json` | the open trades: their entry fills, stops, take-profits and Max Hold (trader-broker writes it) |
| `trader/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader/state/alerts.json` | which rules rang and when, so each rings once |
| `trader/prices.json` | the prices the last `check` or `quote --write` read, for you to look at |

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` / `target` | the price is at or above `price` | after `reset`, or by itself with `"rearm": true` once the price went back under |
| `below` / `stop` | the price is at or below `price` | the same, once it went back over |
| `max_hold` | a trade in this Pair has been open for its Max Hold | never for the same trade, unless `reset` |
| `pct_move` | the price moved `pct` percent from 24 hours ago, `direction` up, down or either | once a Trading Day at most |
| `time` | the UTC clock passed `at` ("14:25") | once for each day's |

- **Days are UTC.** A rule with `"day"` is watched on that Trading Day only.
- **The plan's stop and target** are watched on the plan's day. While a trade in
  that Pair is open (`"trades": true`), its own stop and take-profit are watched
  instead, past midnight too, and ring once for each trade. So planning the next
  trade never takes the alerts off one that is still open.
- **Max Hold** is counted from each trade's entry fill in the portfolio, not
  from the plan. So it can be set before the entry, it rings on the right UTC
  day, and it stays quiet for a trade that already closed. One rule covers
  every open trade in its Pair.
- **A trade with no stop** needs no rule. When the portfolio says an open trade's
  exits are gone (`"order_list_id": null`), every `check` rings until the trade is
  closed, even with no rules or a rules file that cannot be read.
- **A time** set for just before midnight still rings on the first check after it.
  Add one with `add --at`, which records when it was set.
- Prices in `trader/alerts.json` are written in quotes (`"45379.10"`).

## Prices

Prices are Binance's last trade (`ticker/price`) and moves are Binance's own
24-hour change (`ticker/24hr`), from the public, keyless
`data-api.binance.vision`. A check reads the price at that moment: one that
passes a level and comes back between two checks is missed. If Binance cannot
be reached, the check says so in an `error:` line, and Max Hold and time rules
still ring.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Steps

1. Right after trader-exit writes the plan, run `add --from-plan`. Confirm the
   three alerts back to the user: the stop, the target and Max Hold.
2. Run `check` while the trade is open: every few minutes, day and night, from
   a Claude scheduled task or `/loop`.
3. Tell the user what rang, in one line each, and any `error:` line: a check
   with an error did not watch everything.
4. A stop or target rang: the exit has probably filled. Run trader-broker's
   `ticket.py catch-up` to record it. Run it after the check, not before: once
   the trade is recorded as closed, its own stop is no longer watched.
5. Max Hold rang: ask whether to close. Closing is a Flatten: trader-broker's
   `ticket.py flatten`, then trader-risk, then the user's yes. Never act for
   them. If the trade has closed already, `flatten` says so.
6. `HAS NO STOP` rang: tell the user first, before anything else. Nothing at the
   broker sells the Coin if the price falls. Offer the same Flatten at once, and
   keep the checks running: it rings on every one until the trade is closed.

## Example

BTCUSDT on December 22 2026, at the prices the tests recorded. The plan's stop
is 45379.10 and its target 46417.81. `add --from-plan` writes
`btcusdt-plan-stop`, `btcusdt-plan-target` and `btcusdt-plan-max-hold`. At 16:10 and 16:15 UTC:

```
Nothing rang at 2026-12-22T16:10:00Z. 3 rules watched, BTCUSDT 45427.45.
ALERT BTCUSDT is at 45258.19, at or below your stop 45379.10.
```

A trade bought at 20:38 UTC on December 24 with a Max Hold of 480 minutes, on
the first check after 04:38 the next morning:

```
ALERT Max Hold ran out for BTCUSDT order list 7: bought 2026-12-24T20:38:10Z, 480 minutes ended
2026-12-25T04:38:10Z. Nothing was sold: its stop and take-profit keep working. To close it: trader-broker's
ticket.py flatten --symbol BTCUSDT --order-list 7, then trader-risk and your yes.
```

## Rules

- An alert is a fact about a price or the clock. Say it as a fact.
- Say the time a price was read. It is a last trade, not the price an order gets.
- Confirm every new rule back to the user: Pair, type, level, day.

## What it never does

It never places, cancels or changes an order, never closes a trade because
Max Hold ran out, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- There are no broker keys: paper trading needs none, and none ever go in the chat.
