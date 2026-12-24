# A trade's Net Risk is fixed once, by the risk PASS, and copied from there

A trade has one Net Risk figure, and it is the one Lock 1 passed. `trader-risk` computes it with the `net-risk` block's `assess` from the Order List's own fields (ADR 0007) and writes it, as an 8-place Decimal String (ADR 0004), into that Order List's PASS in `trader/state/risk.json`, bound to the Fingerprint. `trader-broker` copies that string verbatim into its log when it records the "yes" and again on the placed record; it never computes Net Risk and does not carry the block. Committed Risk is the sum of the logged copies on every entry recorded as placed on the Trading Day, whether or not the all-or-nothing entry then fills. An entry placed that day with no Net Risk in the log blocks new entries until the Trading Day ends. The details are in `intent/spec.md`, **Daily accounting** (issue #26).

## Considered Options

- The broker recomputing Net Risk at the "yes" with its own copy of the block: the same formula, but if the fee or slippage settings change between the check and the "yes", the logged figure is not the one Lock 1 passed, and the broker would carry a fourth copy of the block for a figure it already holds.
- Keeping only the Order List fields in the log and having the risk check recompute every earlier entry on each run: nothing to store, but a config change would rewrite the day's Committed Risk after the fact, and the sum would no longer be what was passed at the time.
- Reading the figure from `risk.json` when summing: each check overwrites that file, so it holds only the latest run, not the day's history.
- Trusting the Net Risk the budget or exit planner wrote into `orders.json` or the plan: those files are edited by hand and by other skills after sizing, and the risk check must judge the Order List it is shown, so it recomputes and its figure wins.
- Taking an entry off Committed Risk once its all-or-nothing entry is recorded as unfilled: it frees the day's limit, but the result would depend on a fill status that can arrive late or not be recorded at all, so the simpler, conservative rule is kept.
- Warning and leaving out an entry with no logged Net Risk, as the equities `check.py` did: the daily loss limit could then pass a day it cannot actually measure.

## Consequences

The broker's own `max_loss` helper goes away; its tickets show the Net Risk from the PASS. A PASS for an entry without `net_risk` is not a usable Lock 1. An entry that never fills still uses up its share of `max_daily_loss_usdt` for the day, so a trader whose limit orders often miss reaches the limit sooner. The stored 8-place value is what later checks add up (**Numbers**), so Committed Risk can differ from the unrounded figures by at most half a unit in the 8th decimal place per entry. A broker log left from the equities version has only the equities `max_loss` figure and no `net_risk`, so it blocks new entries for the rest of that Trading Day only.
