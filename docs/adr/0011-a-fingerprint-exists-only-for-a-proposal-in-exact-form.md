# A Fingerprint exists only for a Proposal in the exact expected form

A trade is written to `trader/orders.json` in Binance's own OPOCO field names and exact Decimal Strings (ADR 0003, ADR 0004), and a Flatten as a market sell plus the order list it cancels. One pure Shared Block, `order-list` (ADR 0001), builds both and reads them back. Its `read_order` accepts only the exact set of fields, with every order type, side and time in force fixed, and it is the only source of the Fingerprint, which covers everything except the display-only `why` and `plan`. A Proposal with a missing stop or an unknown field is refused, so no risk PASS or "yes" can attach to it. `read_order` does not know the Pair's tick and step, so a value off them still gets a Fingerprint; the risk check finds it with `off_grid` and blocks it. The details are in `intent/spec.md`, **Order List** (issue #28).

## Considered Options

- A short form (`entry`, `stop`, `take_profit`) translated to Binance's fields just before sending: easier to read, but the "yes" would cover something other than what is sent, and a mistake in the translation would sit after all the checks.
- Hashing the known fields and ignoring the rest, as the equities version did: a field the hash does not know about could be added after the "yes" and still be sent.
- A public `fingerprint()` next to the reader: a caller could hash a Proposal nobody checked.
- Returning a list of problems instead of raising for a malformed Proposal: the caller would then hold values it must not use. Only tick and step alignment comes back as a list (`off_grid`), because the risk check names every field that fails it and it needs the Pair's live filters.
- A timestamp or run number in the Fingerprint, so a repeated trade is always new: re-running the budget by accident would then make a second order that looks unapproved.
- Separate Fingerprints for a Flatten's cancel and its sell: the Coin has no stop between the two, and that gap would wait on a second "yes".

## Consequences

Using another Binance field, such as a client order id, means changing the block in all three scripts that carry it. The same entry can be approved again on the same Trading Day only after it expired unfilled, with a later risk PASS and a new "yes", and the retry uses up `max_trades_per_day` and Committed Risk again (ADR 0009). A Flatten that was declined, denied or failed can be approved again that day, also with a later PASS and a new "yes", so a "no" or an error never locks a trader into a position. How the fields map onto the official MCP's order tool is not known until its tool list is read (#17); if that tool takes a different form, the translation has to be made exact and tested there.
