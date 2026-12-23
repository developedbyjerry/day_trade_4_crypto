# Moments are UTC Unix milliseconds, and the clock hands out no New York time

Every moment the pack handles is an `int` of Unix milliseconds in UTC: in memory, in the `trader/` files and in the bars, which is the form Binance's klines already use. The `clock` Shared Block (ADR 0001) answers the questions callers actually ask: the Trading Day of a moment, that day's span, and that day's Opening Range window, which is `None` when the day is not a New York weekday. No `datetime`, time zone or New York time comes out of its interface; New York wall time goes in only as a typed moment marked ` NY`. The US daylight-saving rule lives inside the block, hand-written. A typed moment must say its zone (`Z`, an offset, or ` NY`): one without a zone is refused. The details are in `intent/spec.md`, **Clock** (issue #23).

## Considered Options

- Timezone-aware `datetime` throughout, with the block converting to and from New York time: every caller then has to learn time zones, and the naive-versus-aware and local-machine-zone bugs the equities code guarded against (`utc_of`, `replace(tzinfo=None)`) spread back into each script.
- Unix seconds: Binance's kline open and close times are milliseconds (a close time ends in `999`), so seconds would need a conversion at every fetch and would lose the close time's exact value.
- `zoneinfo` for New York: correct for every year and every rule change, but it needs Python 3.9 and, on Windows, the `tzdata` pip package, against the pack's Python 3.8+ standard-library-only rule.
- Reading a `--now` with no zone as UTC, or as New York time as before: the equities version read it as New York time, so either reading moves some user's replay by four or five hours without a word.

## Consequences

A US change to daylight saving means editing the one rule, which the identity test carries to every copy. Days before 2007-03-11, when the current rule began, are refused rather than guessed. People never see milliseconds: anything shown to them goes through the block's `iso()` form. Old `--now` habits such as `--now "2026-10-19 10:15"` stop working with a one-line message instead of a wrong answer. The equities code and tests count Unix seconds; each build issue moves the script it rewrites, and its tests and SKILL.md `--now` text, to milliseconds and zoned moments.
