# Binance USDT Spot, one OPOCO Order List per trade, through the official MCP

Orders go to Binance Spot on USDT Pairs. Each trade is a single OPOCO Order List: a BUY limit entry that fills completely or not at all, then a SELL OCO with a `LIMIT_MAKER` take-profit and a market-trigger `STOP_LOSS`. The exits are placed by the exchange after the fill and sized to the quantity actually received after fees. Live orders go only through Binance's official remote MCP server, in a dedicated Agentic sub-account, and live trading stays blocked until its tool list is confirmed to carry an order list with an attached stop. Paper trading is local simulated fills that use the same fill rules as the Time Machine, not Binance's testnet. The aim is a stop held on the exchange from the moment of the fill, because nobody watches a 24/7 market all night. That stop must sell the true filled quantity, with Lock 3 kept as Claude's MCP approval prompt and no API keys on disk.

## Considered Options

- Alpaca Crypto: no bracket, OCO or plain stop orders on crypto, and a 25 bps taker fee at the lowest tier.
- OTOCO: needs a fixed `pendingQuantity`, which breaks when the fee is taken from the coin bought.
- A `STOP_LOSS_LIMIT` stop: can be skipped over in a gap and leave the position unprotected.
- Third-party Binance MCP servers: unaudited code holding trading keys.
- The official `binance-cli` skill: Lock 3 would become a shell-permission prompt, and the recommended Ed25519 keys cannot be used with the Python standard library.
- Binance Spot Testnet for paper trading: resets without notice, and the official MCP server is not documented to reach it.
