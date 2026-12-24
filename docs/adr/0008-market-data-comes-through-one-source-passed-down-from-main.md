# Market data comes through one source, passed down from main

Every script that reads Binance gets its answers through one seam, a Source with a single `get(path, params)` method, from the `market-data` Shared Block (ADR 0001). Two adapters sit behind it in the block: `HttpSource`, which talks to `data-api.binance.vision`, counts request weight, honours 429 and 418, and turns an unresolvable host into the `dns` block's one-line message; and `FixtureSource`, which answers from a recorded Fixture folder and never goes online. `main()` builds one Source (`--offline PATH` picks the Fixture) and passes it down, the way it passes the moment (ADR 0005), and readers such as `fetch_klines` and `fetch_pairs` take it as their first argument. Fixtures are keyed by what was asked (endpoint, Pair, interval), not by request, and the Fixture adapter answers kline requests the way Binance would, so a script can change its paging or its `--now` and the same recording still serves it. The details are in `intent/spec.md`, **Market data** (issue #29).

## Considered Options

- Swapping a module-level `urlopen` in tests, as the equities scripts did: a hidden coupling every test must remember to undo, and the HTTP error handling and the offline path were then separate code that could drift apart.
- Fixtures keyed by the exact request (path plus query string): a pinned `--now` or a change in paging asks for different `startTime` values, so every recording would break with the script that made it.
- A `--offline` file per script with its own format (Yahoo charts, spark bundles, per-ticker files): each script had its own loader, and none of them exercised the code that reads live answers.
- One function per endpoint with the transport hidden inside: tests could not substitute a Fixture without patching, and request weight could not be counted across a run.
- Retrying DNS failures, or resolving through DNS-over-HTTPS inside the tool: getting around a network block is a non-goal; the tool says what is wrong and the README says how to fix it.

## Consequences

The block is bigger than a plain fetch function (two adapters, a weight table, the kline-span rule) and is copied into eight scripts, so the identity test carries every change to all of them. A Fixture has no present, so an offline run needs `--now`, and ticker Fixtures are snapshots that only match a `--now` near the moment they were recorded. Recording lives under `tests/`, not in the block, so the skills ship no recorder.
