# Do OPOCO exit legs have to pass Binance filters at their own prices?

Research for issue [#22](https://github.com/developedbyjerry/day_trade_4_crypto/issues/22) (map #19).
Researched 2026-12-23.

Setup in question: Binance Spot `POST /api/v3/orderList/opoco` with a BUY `LIMIT` working order and a
SELL OCO pending pair (`LIMIT_MAKER` above as take-profit, `STOP_LOSS` below as stop).

## Sources

All doc links are pinned to commit `2ec5e9ca69bc71f5826e0bf69b052832a0ee766b` of
[binance/binance-spot-api-docs](https://github.com/binance/binance-spot-api-docs) (HEAD on
2026-12-22). Short names used below:

- OPO FAQ: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/faqs/opo.md>
- REST OPOCO: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/rest-api.md#order-list-opoco>
- REST OTOCO: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/rest-api.md#order-list-otoco>
- REST OCO: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/rest-api.md#order-list-oco>
- REST new order (order types): <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/rest-api.md#new-order>
- Filters: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/filters.md>
- Errors: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/errors.md>
- Enums (expiry reasons, list status): <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/enums.md>
- User data stream: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/user-data-stream.md>
- Glossary: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/faqs/spot_glossary.md>
- Pegged orders FAQ: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/faqs/pegged_orders.md>
- Changelog: <https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/CHANGELOG.md>
- Live BTCUSDT exchangeInfo (public market data, fetched 2026-12-23): <https://data-api.binance.vision/api/v3/exchangeInfo?symbol=BTCUSDT>

## Testnet results (2026-12-25, issue #30)

`tests/check_opoco_testnet.py`, run once on BTCUSDT at testnet.binance.vision. These settle the points marked
**Unverified** below that they name; the text below is left as researched.

- **Stop-leg notional**: checked at the stop price. With 0.00011 BTC bought, a stop at 48590.22 (5.34 USDT) went
  live and one at 44545.45 (4.90 USDT) was refused, while the market was near 49549 (5.45 USDT).
- **After a refusal**: both pending legs end with `status` `REJECTED` and `expiryReason` `REJECTED`, even when only
  one breaks a rule. The list ends `ALL_DONE` / `ALL_DONE`, not `REJECT`. The Coin bought is back in `free`.
- **Price already past the stop at the fill**: both legs are refused and nothing is sold (filled at 49533.10, stop at
  49541.93). The list was accepted when sent.
- **`FOK` on the working order**: accepted, and both legs went live for the full quantity.

Limits: one run per case. Binance names no filter in `REJECTED`, so the causes are inferred from near-identical lists
that went live. The testnet charged no commission, so the fee adjustment of the exit quantity was not exercised.

## Short answer

- The pending legs are submitted **without a quantity**; their quantity, and therefore every
  quantity-dependent filter (`LOT_SIZE`, `MARKET_LOT_SIZE`, `NOTIONAL`/`MIN_NOTIONAL`), is evaluated
  **after the working BUY fully fills**, not at submission. (OPO FAQ)
- Binance **adjusts** the received quantity to meet `LOT_SIZE` and/or `MARKET_LOT_SIZE` and returns
  the unused remainder to `free`. It does not say "round down" in words, but the remainder being
  returned implies the adjusted quantity is at most the received quantity. (OPO FAQ)
- If a pending leg then fails a filter, there is **no synchronous error code**: the POST already
  succeeded. The leg ends with expiry reason `REJECTED` ("rejection by filters" is a named common
  cause), reported via `executionReport` / `listStatus`. (Enums, User data stream)
- The docs do **not** say which price is used for the `STOP_LOSS` leg's notional check, nor whether
  `applyMinToMarket` applies to it. Treat both as unverified and size conservatively (see below).
- Sizing must therefore guarantee, before submitting: step-floored, commission-adjusted exit
  quantity >= `minQty`, and exit quantity x (take-profit price and stop price) >= `minNotional`
  with headroom, plus the price-side rules listed in section 4.

## 1. Which filters, at which prices, and when?

**Facts (documented):**

- "The pending order(s) are placed into the Matching Engine without quantity; the quantity will be
  based on the received quantity from the working order once it fully fills." (OPO FAQ)
- "The quantity of the pending order(s) are evaluated (e.g. filters) after the working order fully
  fills." (OPO FAQ)
- OPOCO is "a special subset of OTOCO" (Glossary, `OPOCO` entry). For OTOCO: "The rules of the
  pending above and pending below follow the same rules as the Order list OCO." (REST OTOCO)
- OCO price restriction for a SELL pair: `LIMIT_MAKER` `price` > Last Traded Price >
  `STOP_LOSS` `stopPrice`. (REST OCO)
- `NOTIONAL` is evaluated as `price * quantity` against `minNotional`/`maxNotional`; for `MARKET`
  orders (which have no price) an average price is used instead, gated by `applyMinToMarket` /
  `applyMaxToMarket`. (Filters, `NOTIONAL`)
- `LOT_SIZE` checks `quantity`/`icebergQty` against `minQty`, `maxQty`, and `quantity % stepSize == 0`.
  `MARKET_LOT_SIZE` checks the same for `MARKET` orders. (Filters)
- `PRICE_FILTER` applies to both `price` and `stopPrice`. (Filters, `PRICE_FILTER`)
- `STOP_LOSS` "will execute a `MARKET` order when the conditions are met". (REST new order)
- The OPOCO endpoint itself only adds: working order must be `LIMIT` or `LIMIT_MAKER`; no
  `pendingQuantity` parameter exists; it adds 3 to the unfilled order count. (REST OPOCO)

**Inference:**

- Because notional is `price * quantity` and the quantity does not exist until the fill, the
  take-profit `LIMIT_MAKER` notional can only be checked at fill time, and the natural price for it
  is its own limit price (`pendingAbovePrice`).
- Quantity-independent checks (OCO price relationship, `PRICE_FILTER` tick/min/max,
  `PERCENT_PRICE_BY_SIDE`) are presumably checked at submission as for any OTOCO, since the prices
  are known then. The OPO FAQ does not state this explicitly for OPOCO. **Unverified.**

**Unverified:**

- Which price Binance uses for the `STOP_LOSS` leg's `NOTIONAL` check (its `stopPrice`, or the
  average/reference price as for `MARKET`). Not documented anywhere in the repo.
- Whether pending legs are re-checked against the OCO price relationship / "would trigger
  immediately" / "would match and take" at the moment they are placed after the fill (for example
  if price gapped through the stop during the buy fill). The pegged orders FAQ says that "pegged
  pending orders of OTO order lists are (re)validated at the trigger time and may be rejected
  later" (Pegged orders FAQ), and the user data stream lists `STOP_PRICE_WOULD_TRIGGER_IMMEDIATELY`,
  `WOULD_MATCH_IMMEDIATELY`, `OCO_BAD_PRICES` as reject reasons (User data stream, "Order Reject
  Reason"), but nothing documents this for non-pegged OPOCO legs. Assume it can happen.

## 2. Commission adjustment, rounding, and failure behaviour

**Facts (documented):**

- "The received quantity will have commission deducted as appropriate. The commission is taken from
  the available funds instead (i.e. `free` balances) if the received asset is not BNB and there are
  enough available funds." (OPO FAQ). Note the condition is worded oddly; how it interacts with
  BNB fee discount is **unverified**, so sizing should assume the worst case (commission deducted
  from the received base asset).
- "If a symbol has `LOT_SIZE` and/or `MARKET_LOT_SIZE` filters configured, the quantity of the
  pending order(s) are adjusted to meet them. Any of the locked quantity not used in the pending
  order(s) will be unlocked and returned to the `free` balances." (OPO FAQ)
- "A pending OPO order's quantity may not be amended until the working order has been fully
  filled." (OPO FAQ); error text "Order amend (pending OPO order) is not supported." (Errors)
- Expiry reason `REJECTED`: "A contingent order or an order that was part of an OTO was rejected by
  the matching engine when trying to place it on the order book. Common reasons are lack of funds
  and rejection by filters." (Enums, "Expiry Reasons")
- Filter failure texts such as "Filter failure: LOT_SIZE", "Filter failure: NOTIONAL",
  "Filter failure: MIN_NOTIONAL", "Filter failure: MARKET_LOT_SIZE" belong to `-1013`
  `INVALID_MESSAGE` and are returned synchronously only for orders validated at request time.
  (Errors, `-1013` and "Filter failures")
- List status types: `EXEC_STARTED`, `ALL_DONE`, etc.; list order status `EXECUTING`, `ALL_DONE`,
  `REJECT`. A `listStatus` event accompanies `executionReport` for order list orders.
  (Enums; User data stream)

**Inference:**

- Rounding direction: the adjusted quantity is effectively floored to the step, since only the
  locked received amount is available and the unused part is returned to `free`. The word "down"
  is not in the docs; **treat floor-to-step as inferred, not quoted.** When both `LOT_SIZE` and
  `MARKET_LOT_SIZE` have a non-zero `stepSize`, the quantity must satisfy both, so the bot should
  floor to a multiple of both steps.
- If the adjusted quantity fails (below `minQty`, or notional below `minNotional`), the pending
  legs are rejected at placement time and appear with `eR` = `REJECTED`. The BUY has already
  filled, so the position is left **without exits**.

**Unverified:**

- The exact pending-leg order `status` (`REJECTED` vs `EXPIRED` with `eR=REJECTED`) and the final
  `listStatusType`/`listOrderStatus` (`ALL_DONE` vs `REJECT`) for this case.
- Whether the locked received base asset is unlocked to `free` after such a rejection. The OPO FAQ
  only covers unlocking when the list is canceled before the pending orders are placed. The bot
  should detect the rejection and place a fresh protective exit (or market-sell) itself.

## 3. Does `NOTIONAL.applyMinToMarket` / `avgPriceMins` affect the `STOP_LOSS` leg?

**Facts (documented):**

- `applyMinToMarket` "determines whether `minNotional` will be applied to `MARKET` orders"; for
  these the reference price, or the VWAP over `avgPriceMins` minutes (last price if 0), is used as
  `price`. (Filters, `NOTIONAL`)
- `STOP_LOSS` executes a `MARKET` order when triggered. (REST new order)
- Live BTCUSDT: `NOTIONAL` `minNotional` 5, `applyMinToMarket` true, `applyMaxToMarket` false,
  `avgPriceMins` 5; `MARKET_LOT_SIZE` `minQty` 0, `stepSize` 0, `maxQty` 266.87018359.
  (Live exchangeInfo)

**Unverified:** whether a `STOP_LOSS` order is treated as `MARKET` for `NOTIONAL` (and
`MARKET_LOT_SIZE`) at placement, at trigger, or both, and what price it uses. No doc states it.

**Practical consequence:** assume `minNotional` applies to the stop leg and that the price used
may be as low as the stop price (or the average price, which in a falling market sits near it).
Require `exitQty * stopPrice >= minNotional * (1 + headroom)`. Since stop < take-profit, the stop
leg is the binding notional constraint.

## 4. Other things sizing and pricing must guarantee

All documented unless marked:

- **Symbol flags**: OPOCO requires `otoAllowed`, `opoAllowed`, and `ocoAllowed` (OPO FAQ). BTCUSDT
  has all three true (Live exchangeInfo). Only BUY working and SELL pending are accepted
  (OPO FAQ; errors `-1222`, `-1223` in Errors). No `pendingQuantity` may be sent (`-1225`
  `PENDING_PARAM_NOT_REQUIRED`, Errors).
- **OCO price relationship**: TP `price` > last traded price > `stopPrice` (REST OCO); else
  "The relationship of the prices for the orders is not correct." (Errors).
- **`LIMIT_MAKER` must not take**: rejected with "Order would immediately match and take."
  (Errors). Keep the TP comfortably above the best ask at placement time (see section 1 on
  possible re-check after the fill, unverified).
- **`PRICE_FILTER`**: TP `price` and `stopPrice` must be on `tickSize` and inside
  `minPrice`/`maxPrice` (Filters).
- **`PERCENT_PRICE_BY_SIDE`** on the TP: a SELL `price` must be <= avg x `askMultiplierUp` and
  >= avg x `askMultiplierDown` (Filters). BTCUSDT: `askMultiplierUp` 2, `askMultiplierDown` 0.8,
  `avgPriceMins` 5 (Live exchangeInfo). Not a practical limit for day-trade TPs on BTCUSDT, but
  must be checked per symbol. Whether it applies to `stopPrice` is **unverified** (the filter text
  only says `price`).
- **Order count filters**: OTOCO adds 3 orders to `EXCHANGE_MAX_NUM_ORDERS` and `MAX_NUM_ORDERS`
  (REST OTOCO); unfilled order count 3 (REST OPOCO). `MAX_NUM_ALGO_ORDERS` counts `STOP_LOSS`
  (Filters); BTCUSDT allows only 5 (Live exchangeInfo), so at most 5 concurrent OPOCO stops on one
  symbol. `MAX_NUM_ORDER_LISTS` counts an OTOCO as one list (Filters); BTCUSDT allows 20.
- **Upper bounds**: `LOT_SIZE.maxQty`, `MARKET_LOT_SIZE.maxQty` (likely applies to the stop leg,
  unverified), and `NOTIONAL.maxNotional` (Filters).
- **`TRAILING_DELTA`** if a trailing stop is ever used (Filters).
- **Quote notional limit**: OPOCO pending legs cannot carry one; only the working order can
  (Errors; [Quote Notional Limit FAQ](https://github.com/binance/binance-spot-api-docs/blob/2ec5e9ca69bc71f5826e0bf69b052832a0ee766b/faqs/quoteNotionalLimit.md)).
- **Partial fills**: pending legs are placed only once the working order fully fills (OPO FAQ;
  REST OTOCO). A partially filled working order that is then canceled leaves base asset with no
  exits; how locked partial proceeds are handled is **unverified**.

## Suggested pre-submit sizing check

```
f      = worst-case commission rate on the BUY fill (taker, assume deducted from base asset)
step   = max-compatible step of LOT_SIZE.stepSize and MARKET_LOT_SIZE.stepSize (ignore if 0)
exitQty = floor(buyQty * (1 - f) / step) * step

require exitQty >= max(LOT_SIZE.minQty, MARKET_LOT_SIZE.minQty)
require exitQty <= min(LOT_SIZE.maxQty, MARKET_LOT_SIZE.maxQty)   (ignore disabled values)
require exitQty * stopPrice     >= minNotional * (1 + headroom)
require exitQty * takeProfit    >= minNotional * (1 + headroom)   (implied by the stop check)
require takeProfit > lastPrice > stopPrice, both on tickSize, TP within PERCENT_PRICE_BY_SIDE
require open algo orders + 1 <= MAX_NUM_ALGO_ORDERS, open orders + 3 <= MAX_NUM_ORDERS
```

Plus a runtime guard: after the BUY fills, confirm both pending legs reached `NEW`; if either ends
with `eR=REJECTED`, the Coin has no stop. The pack answers with a Flatten, not a replacement exit
([ADR 0012](../adr/0012-refused-exits-are-answered-with-a-flatten.md)).

## Open items to verify on testnet

1. Stop-leg notional price basis and whether `applyMinToMarket` gates it.
2. Exact order/list statuses when a pending leg is rejected after the fill, and whether the
   received base asset is unlocked.
3. Whether non-pegged pending legs are re-validated against last price at placement (gap case).
