---
name: trader-broker
description: >-
  Order Executor. Takes one Order List (entry, take-profit and stop) or one
  Flatten through the three Locks: today's trader-risk PASS for that exact
  order, your explicit yes for that one order, and Claude's own approval
  prompt for the order tool. Then it fills it on paper: simulated fills on
  Binance USDT Pairs, net of fees and slippage, with no real money. Shows each
  order as a plain ticket with every leg and its Net Risk, records your yes
  word for word, catches up the stops and take-profits that filled while you
  were away, keeps the cash and the Coins held, and closes a position early
  with a Flatten. Live trading is refused for now. Use when the user says
  "place the order", "buy it", "execute", "close my position", "flatten",
  "get me out", "did my stop hit", "what do I hold", "set up paper trading",
  or after /trader-risk passes.
argument-hint: "[order number]"
---

# trader-broker

The Order Executor is the only skill in this pack that can lead to an order, so
it is the strictest. Every order, a Flatten too, passes three Locks:

1. **trader-risk passed this exact order today** (UTC), matched by Fingerprint.
2. **The user typed an explicit yes for this one order** in the chat.
3. **The user allowed the call** on Claude's own approval prompt for the order
   tool, `place_order_list`.

No command places an order: only that tool does, and it checks Locks 1 and 2
again before it fills anything.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                             # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" decline --index 1 --reply "no"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status denied # the prompt was denied (or: failed)
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol BTCUSDT
python3 "${CLAUDE_SKILL_DIR}/ticket.py" catch-up
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log                              # today; --all for everything
```

`--folder` names the `trader` folder when it is not in the working directory.
`--offline DIR --now "2026-12-22 15:42Z"` uses recorded Binance answers.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the Proposals (trader-budget writes it; `flatten` replaces it) |
| `trader/state/risk.json` | trader-risk's verdicts; only a PASS from today (UTC) counts |
| `trader/state/broker.json` | append only: every yes, no, placed, filled, expired, denied, failed and closed, with each entry's Net Risk |
| `trader/portfolio.json` | the cash, and each open position with the net quantity held after the fee |
| `trader/config.json` | `paper`, the fees and `slippage_pct`, and the `budget` the first paper trade starts from |

## Setup: the paper order tool

`ticket.py mcp` is a small MCP server on the user's own computer. It serves one
tool, `place_order_list`, which only fills on paper. It needs no account and no
keys. Its approval prompt is the third Lock.

**Claude Code**, run once in the project (`python` instead of `python3` on Windows):

```bash
claude mcp add paper-broker -- python3 "/full/path/to/trader-broker/ticket.py" mcp --folder "/full/path/to/your-project/trader"
```

Then keep the tool on ask, in the project's `.claude/settings.json`:

```json
{"permissions": {"ask": ["mcp__paper-broker__place_order_list"]}}
```

**Claude Desktop**: Settings > Developer > Edit Config, add the block in
`claude_desktop_config.example.json` with the real paths, and restart. Then in
Customize > Connectors set `place_order_list` to **Needs approval**.

**Never set it to "Always allow"**, never put it in `allow`, and tell the user
not to pick "don't ask again" on the prompt: that switches the third Lock off.

## Steps: the entry

1. Run `ticket.py show`. Only a READY ticket goes to the user. For NOT READY or
   BLOCKED, say why; the fix is usually `/trader-risk`.
2. Show ONE ticket, with every leg and its Net Risk, and ask: "Place this order?
   Reply yes or no." One order per question. Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the reply, word for word>"`. If it
   prints "Not recorded", the reply was not an explicit yes for this order (such
   as "sure", "yes to all", or a yes with another Coin, amount or a word that is
   not plainly part of a yes). Ask again. Never turn a reply into a yes yourself.
4. Only after "Recorded your yes", call `place_order_list` with exactly the JSON
   it printed. Claude's prompt appears.
5. Tell the user what the tool said: filled, expired unfilled, or not placed and
   why. If the prompt was denied, run `ticket.py result --index N --status denied`.

An entry gets one decision a day. Only one that expired unfilled may be tried
again, after a new risk check and a new yes, and it counts as another trade.

If the tool is not there, the setup above is missing. Never start `ticket.py mcp`
from a shell to place an order: that skips the user's prompt.

## How paper fills

- **The buy** fills whole at the best ask when that is at or under the limit, at
  the limit when the best ask is too thin, and otherwise not at all.
- **The stop** fills when a 5-minute bar's low reaches it, less slippage, or at
  the bar's open less slippage when the price opened below it.
- **The take-profit** fills only when a bar's high goes past it.
- **A bar that does both** fills the stop. In the bar the entry filled in, only
  the stop can fill.
- **Fees** come out of what is received: the Coin on the buy, USDT on the sell.
  Coin left over that is too small to sell stays under `dust` in the portfolio.

**Catch-up.** Every command first walks each open position again over all the
bars since its entry, and records an exit at the bar it filled in, however long
the user was away. Before another skill reads the portfolio or the log
(`/trader-budget`, `/trader-risk`), run `ticket.py catch-up`.

## Steps: closing early (a Flatten)

When Max Hold runs out, `/trader-alerts` rings. Nothing is sold by itself: the
stop and the take-profit keep working until the user answers.

1. `ticket.py flatten --symbol BTCUSDT` writes one Proposal: cancel the exit legs
   and sell all that is held. With several positions in one Pair, add `--order-list ID`.
2. `/trader-risk`. No entry limit ever blocks a Flatten.
3. `show`, the user's yes, `approve`, then `place_order_list`, as for an entry. On
   paper it sells at the bid, less slippage.

A Flatten that was declined, denied or failed may be tried again the same day,
after a new risk check and a new yes. If the exit legs were cancelled but the
sell failed, run `result --index N --status failed --exits-gone`, tell the user
plainly that the Coin has no stop, and start again at step 1.

## Live trading is off

With `"paper": false` every order is refused with one plain line. Live orders will
go only through Binance's official MCP server (`https://agent.binance.com/mcp/agentic`),
and only once its tool list is confirmed to take this Order List with its stop
attached. Then: a dedicated Agentic sub-account holding only the USDT meant for
trading, its own "require approval on orders" turned on if offered, and the
authorization revoked when not in use.

It also stays off until this step can check the exits after every live fill:

1. Straight after the fill, read both exit legs, not the list's status: it says
   `ALL_DONE` even when Binance refused them. Only two confirmed `NEW` legs count
   as protected.
2. If a leg's status cannot be read, read it again before proposing any sale: the
   exits may be live. If it still cannot be read, or only one leg is live, tell the
   user at once that the trade may have no stop, and propose no sale. How to close
   it then is settled with the tool list.
3. Both legs refused: the Coin has no stop. Record that (`ticket.py` has no command
   for it yet: it is built with this check), tell the user plainly, and offer a
   Flatten at once: its own risk check, yes and prompt. The entry's yes does not
   cover it. Never send replacement exits. `/trader-alerts` rings on every check
   until the trade is closed.

Never use another Binance server, a command line or a script to get around that.

## Example

```
ORDER 1 of 1, PAPER (simulated fills, no real money)
  entry BTCUSDT, Fingerprint dddcf880ab9f291e
  buy 0.08220 BTCUSDT at 45617.63 or lower, all or nothing
  take-profit: sell at 46417.81
  stop: sell at the market if the price falls to 45379.10
  Max Hold 480 minutes: an alert rings then, and nothing is sold without your yes
  Net Risk 29.28 USDT if the stop is hit, fees and slippage counted (a gap can lose more)
  READY: trader-risk PASS, waiting for your yes
```

The user replies "yes", Claude records it and calls `place_order_list`, and the
user allows it on the prompt:

```
PAPER: order list 1 filled, bought 0.08220 BTCUSDT at 45600 for 3748.32 USDT, holding 0.08211780
after the fee. The stop 45379.10 and the take-profit 46417.81 are working. Max Hold ends 2026-12-22T23:42:00Z.
```

Hours later, `catch-up`:

```
Caught up: BTCUSDT order list 1: stop filled at 45356.41045, in the bar of 2026-12-22T16:10:00Z, net result -27.83 USDT
```

## What it never does

- Never places an order without all three Locks, and never two orders on one yes.
- Never places orders from a scheduled or background task: nobody is there to say yes.
- Never sells because Max Hold ran out. Closing is always a Flatten.
- Never edits the log or the portfolio by hand to change a result.
- Never asks for, reads, stores or repeats API keys or passwords.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper fills are a simulation. A real stop can fill worse, and a real order can be refused.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user allowed it on Claude's own approval prompt for the order tool. Never set an order tool to "Always allow".
- 1x long Spot only: no options, margin, short selling or leverage, and no config setting turns them on.
- There are no broker keys: paper trading needs none, and none ever go in the chat.
