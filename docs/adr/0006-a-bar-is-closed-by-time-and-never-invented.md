# A bar is closed by time alone, and no bar is ever invented

Every Order Path script that reads bars gets them from one pure Shared Block, `closed-bars` (ADR 0001), which turns Binance's raw klines into one bar shape: a `dict` of the open time in UTC milliseconds (ADR 0005), `Decimal` prices and volumes (ADR 0004), and the Trading Day and time-of-day slot of the open time. A kline is a bar only when `open_ms + BAR_MS[interval] <= now_ms`, with the moment read once before fetching; nothing else decides it. The block never fills a gap, so a slot with no bar is a slot with no price. It does no I/O, so tests hand it literal rows. The details are in `intent/spec.md`, **Closed bars** (issue #24).

## Considered Options

- Always dropping the newest kline of a response, as a guard against a local clock that runs ahead of Binance's: the newest kline of a past day or a fixture is closed, so the rule would need to know whether the response reached the present, and the same rows would give different bars depending on how they were fetched.
- A settling margin of a few seconds after the close time, for the same reason: a `--now` pinned to a whole minute (`10:05Z`) would then miss the 10:00 bar, which is the moment people pin most.
- Filling a gap with a flat bar at the previous close: the fill rules and the Time Machine would then fill or score trades on prices that never traded.
- Folding the reader into the `market-data` block: fetching is I/O and changes with #29's adapters, while the closed rule, the checks and the shape are pure and are what the scripts actually share.
- A `namedtuple` or class per bar: attribute access, but the equities scripts already speak `dict`s with `h`, `l`, `c`, and a class adds code to every copy for no rule it enforces.

## Consequences

A Windows clock running a second or two ahead can, in that second, read a bar whose last trades Binance has not yet counted; Windows' own time sync and the 5-minute bar length make this rare and its effect small. Each script states what a gap means for it (scanner, Time Machine, fill rules), so no gap is hidden inside the block. Daily setups use Binance's `1d` klines, which open at 00:00 UTC and so match Trading Days exactly, through the same block.
