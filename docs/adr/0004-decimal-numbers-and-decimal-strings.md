# Prices, quantities and USDT amounts are Decimals, written as Decimal Strings

Every price, quantity, fee, slippage allowance and USDT amount on the Order Path is a `decimal.Decimal` in memory and a Decimal String (`"64250.01"`, `"0.00150"`) in the `trader/` files. Binance's own API sends and takes these values as strings, so the exact number goes from `exchangeInfo` and the klines to the Order List and the broker without a float in between. After rounding to the Pair's tick or step, each value has one canonical spelling, and the Fingerprint hashes that spelling, so a "yes" or a risk PASS cannot fail to match because `0.0015` was also written `0.00150` or `0.0015000000000000001`. The parser, the rounding and the canonical form live in the `precision` Shared Block (ADR 0001). The details are in `intent/spec.md`, **Numbers** (issue #20).

## Considered Options

- Floats, as most of the equities version does: `0.1 + 0.2` errors and `repr` changes break tick alignment, step rounding and the Fingerprint, and the equities code already needed `EPS` fudges and `+ 1e-9` guards to work around them.
- Integer cents, as the equities budget does: an XRPUSDT tick is 0.0001 and a BTCUSDT step is 0.00001, so cents cannot hold either.
- Integer tick and step counts: exact, but a count means nothing without its Pair's filters, the `trader/` files stop being readable, and USDT amounts such as Net Risk and cash have no tick to count in.

## Consequences

`Decimal` arithmetic is slower than float. The Time Machine runs its 10,000 replays through the same `Decimal` fill rules as paper trading, so its build must measure the run time and keep it usable (spec, Time Machine). Paper fills and replays must agree, so speed is not a reason to give the fill rules floats. Floats remain only for figures that are shown and never fed back into a price, quantity or USDT amount.
