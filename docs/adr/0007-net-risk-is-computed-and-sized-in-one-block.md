# Net Risk is computed and sized in one block, on the exact Order List prices

Every Net Risk, Net Reward and reward-to-risk figure on the Order Path comes from one pure Shared Block, `net-risk` (ADR 0001), with three functions: `entry_limit` for the all-or-nothing buy's limit, `assess` for a trade at a given quantity, and `size` for the largest quantity under the per-trade loss cap and one spend cap. All three return the same trade `dict` of `Decimal` amounts (ADR 0004), including a list of the venue filters the trade fails. The block computes only on prices already on the tick, rounded toward the worse case for the trade, and counts the entry fee once, in the Coin it is taken from. The exit legs' quantity and notional checks carry a fixed 10% headroom, because Binance checks them only after the entry fills and rejects a failing leg silently (issue #22). The details are in `intent/spec.md`, **Money: Net Risk** (issue #25).

## Considered Options

- Formula pieces only (`entry_cost`, `stop_proceeds`, `tp_proceeds`), with sizing in the budget: Net Risk is not linear in the quantity because the exit quantity is rounded down to the step, so dividing the cap by a per-unit risk can overshoot it. Each caller would then need its own step-down search and its own exit-leg checks, and the budget, exit planner and risk check could disagree on the same trade.
- The block rounding the prices it is given: it would then compute on values the caller never sees, and the Order List could carry a price the Net Risk was not computed on. The block refuses an off-tick price instead, and the direction rule is stated once in the spec.
- Raising `BlockError` when a trade fails a venue filter: the risk check has to name every failed rule and the budget has to say why it blocks, so failures come back as codes and only malformed input raises.
- Every cash, position and order limit as a separate input: which one binds is the budget's report, and the block needs only the smallest, so it takes one `max_spend_usdt`.
- Headroom as a config key: a config value could set it to 0 and leave a stop leg that Binance rejects after the fill.

## Consequences

The spec's earlier formula added the entry fee to the USDT cost and also took it out of the Coin, counting it twice; the corrected formula reports lower Net Risk for the same trade. A trade near the venue minimums is blocked a little earlier than Binance itself would block it, because of the 10% exit headroom (at the 5 USDT minimum, the stop leg's notional must be at least 5.50 USDT). Checks that need a live price (take-profit above the last price, `PERCENT_PRICE_BY_SIDE`, open-order counts) stay in the risk check, so the block remains a pure function of its inputs and tests hand it literal values.
