---
name: trader-entry
description: >-
  Entry Timer. Watches a setup bar by bar and tells you the moment to get in.
  Reads free, keyless Binance 5-minute bars for a USDT Pair, builds the
  Opening Range (09:30 to 09:45 New York time, weekdays only) and calls the
  entry on the first completed bar that CLOSES above the range high, or above
  a level you give it on any day, with an optional volume check. Says waiting
  and how far, triggered with the time and the price, or expired, refuses the
  Opening Range setup on weekends, and writes trader/entry.json for
  /trader-exit. Long only. It never places an order. Use when the user says
  "tell me when to get in", "watch BTC", "has it broken out", "did it break
  the opening range", "entry signal", "time my entry", "check my watchlist",
  or after /trader-scanner and /trader-news, before /trader-exit.
argument-hint: "[PAIR] [--setup orb|level]"
---

# trader-entry

The Entry Timer turns a setup into one moment: the bar that confirms it. It
reads 5-minute bars and waits for each one to finish. A price that pokes above
the high in the middle of a bar is not an entry. A bar that CLOSES above it
is. Then it says the time and the price, writes them down for the Exit
Planner, and stops. It never buys anything. Most people who day trade lose
money, and a clean signal does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/entry.py" check BTCUSDT                 # Opening Range breakout, right now
python3 "${CLAUDE_SKILL_DIR}/entry.py" check BTCUSDT --write         # also save trader/entry.json
python3 "${CLAUDE_SKILL_DIR}/entry.py" check BTCUSDT --setup level --level 48250
python3 "${CLAUDE_SKILL_DIR}/entry.py" check BTCUSDT --min-volume-x 1.5
python3 "${CLAUDE_SKILL_DIR}/entry.py" watch BTCUSDT --until 18:00   # one line per closed bar, stops on the trigger
python3 "${CLAUDE_SKILL_DIR}/entry.py" watchlist                     # every Pair in trader/watchlist.json
```

Other flags: `--now` (a past moment that says its zone: `Z`, an offset like
`-05:00`, or ` NY` for New York time), `--offline DIR` (recorded Binance
answers, needs `--now`), `--config FILE`, `--json` (`check` and `watchlist`),
`--out FILE` (`watch`). `watch --now` replays from that moment bar by bar
without waiting. Exit code 0 on a trigger, 1 otherwise or when it could not
run (the reason is one plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/watchlist.json` | the scanner's hits (`hits[].symbol`), for `watchlist` |
| `trader/config.json` | `no_entries_before` and `no_entries_after`: quiet hours, UTC `HH:MM`, or `null` for none. Optional |
| `trader/entry.json` | with `check --write`, or when `watch` triggers: `symbol`, `setup`, `day` (the Trading Day), `status`, `reason`, `level`, `opening_range`, `trigger`, `last` (the last closed bar), `forming` |

`trigger` is `null` until the setup triggers, then holds `price`, `open_ms` and
`closed_ms`. Prices are strings, never rounded. Moments are UTC milliseconds. A run that was refused writes nothing, so check the file's
`day` before using it.

## The rule

- **Opening Range (`orb`).** 09:30 to 09:45 New York time, Monday to Friday:
  13:30 to 13:45 UTC in summer, 14:30 to 14:45 UTC in winter. The level to
  beat is the highest high of its three 5-minute bars.
- **Weekends.** There is no Opening Range on a weekend, so the setup is
  refused. Stock-market holidays do have one, because crypto trades on them.
- **Level (`level`).** A price the user gives. It counts from 00:00 UTC and
  works every day, weekends included.
- **The trigger** is the first completed bar (after the range, for `orb`) that
  CLOSES above the level. A wick above is not one. A close exactly at the
  level is not above it.
- **The time** is that bar's close: the 15:35 bar closes at 15:40. The price
  is its close.
- **Only closed bars count.** The bar still forming is named, never priced.
- **Volume, if you want it.** `--min-volume-x 1.5` also needs the trigger
  bar's volume at 1.5 times the range bars' average (`orb` only).
- **Quiet hours.** Off unless the config sets them. A bar that closes before
  `no_entries_before`, or at or after `no_entries_after`, is no trigger.
- **The end.** A setup lasts until its Trading Day ends at 00:00 UTC, or until
  `no_entries_after`. Then it has expired.
- **Missing bars.** With a range bar missing, the range high is unknown: no
  data. A bar missing later (trading stopped) has no price, so nothing
  triggers in it.

## Steps

1. Get the Pair from the user, or run `entry.py watchlist` after
   `/trader-scanner`. Check `/trader-news` for it first.
2. Run `entry.py check PAIR`. Tell the user the status in one line: waiting
   and how far, triggered at what time and price, or expired. On a weekend,
   say there is no Opening Range and offer a level instead. Never pick the
   level for them.
3. To wait for it, Claude can run `entry.py watch PAIR` in the background, or
   `entry.py check PAIR --write` on a `/loop` every 5 minutes. `watch` wakes
   just after each bar closes, prints one line per bar, and exits 0 on the
   trigger (it writes `trader/entry.json`) or 1 when the setup expires. Keep
   the computer awake while it watches: a sleeping laptop pauses it, and it
   catches up, late, when it wakes.
4. When it triggers, say the time and the price, and that nothing was placed.
   If the trigger is more than a bar old, say that too: a late entry is a
   different trade.
5. Hand off to `/trader-exit` to set the stop and the take-profit BEFORE
   anything is bought.

If it prints `can't resolve data-api.binance.vision: your DNS is blocking it,
see the README (Network)`, tell the user to follow the README's Network
section. Do not work around the block.

## Example

BTCUSDT, Tuesday December 22 2026, real Binance bars, from the recording the
tests use. At 15:37 UTC the 15:35 bar is still open, so it waits:

```
python3 entry.py check BTCUSDT --offline tests/fixtures/binance/2026-12 --now "2026-12-22 15:37Z"
BTCUSDT  Opening Range breakout on Binance 5-minute bars, as of 2026-12-22T15:37:00Z.
Opening Range 2026-12-22T14:30:00Z to 2026-12-22T14:45:00Z: high 45510, low 45248.2.
WAITING  the 15:30 bar closed at 45438.6, 71.4 under the range high 45510 (-0.16%).
The 15:35 bar is still forming; it does not count until it closes at 2026-12-22T15:40:00Z.
```

At 15:40 the bar has closed:

```
TRIGGERED 2026-12-22T15:40:00Z at 45594.83: the 15:35 bar closed above the range high 45510 (+0.19%).
This is the moment to get in, if you take the trade. Nothing was placed.
Next: set the stop and the take-profit BEFORE you buy, with /trader-exit.
```

The 14:50 bar had reached 45539.54, above the range high, but closed at
45352.3. That wick was not an entry.

## Rules

- Say the times are UTC, and which bar the answer rests on.
- A signal is information, not an order, and not a promise. Nothing here
  promises winning trades or money.
- Long only. If the user wants a short, say this pack does not trade them.
- One trigger per setup per Trading Day: the first close above. Later closes
  do not reset it.
- Never call an entry early because a bar looks like it will close above.

## What it never does

It never places an order, never sizes a position, never sets the stop (that
is `/trader-exit`), never moves the level after the fact, and never counts a
bar that has not closed. It never runs `/trader-broker` from a background
watch: nobody is there to say yes.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
