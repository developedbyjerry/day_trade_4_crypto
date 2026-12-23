# Intent: crypto day-trader re-platforming

Author: <your-name> (trading operations). Status: draft.

## Problem

The current 11-skill workflow assumes US equities: New York 9:30–16:00 ET market hours, weekend and holiday blocks, Nasdaq Trader stock lists, whole-share quantities, $0.01 price rounding, SEC/Congress equity filings, and stock-only bracket orders. Traders operating in 24/7 fractional crypto markets (BTC, ETH, SOL, XRP, ADA, and liquid pairs) cannot scan, simulate, size, risk-check, or ticket trades without errors or distorted risk math.

## Proposed outcome

A crypto trader can run the complete 11-skill workflow across BTC, ETH, SOL, XRP, ADA, and liquid spot/perp pairs on a 24/7 UTC clock, receiving fee-aware historical replays, tick- and step-accurate fractional sizing, crypto-specific risk checks, 24/7 alerts, and relevant market/flow context, while keeping the exact 11-skill structure and 3-lock human confirmation gate intact.

## Affected users and systems

Crypto trader (operator), Claude Code / agent runtime, all 11 `trader-*` skills, `tests/test_repo.py`, `trader/` file-bus state and config, public crypto market/news/on-chain data sources, and broker MCP integration.

## Constraints

Preserve the 11 `trader-*` skill names and slash-command workflow. Standard-library Python 3.8+ only (no external pip dependencies). Preserve offline fixture tests and `tests/test_repo.py` safety checks. Preserve the 3-lock order gate (risk fingerprint, explicit human `"yes"` confirmation for one order, and MCP approval prompt). Paper/sandbox mode and 1x spot-only exposure by default.

## Open questions

1. Which execution venue and quote currency should be the default (`USD` via Alpaca Crypto/Coinbase/Kraken vs. `USDT` pairs), and should short/perp trading be supported behind a config flag?
2. What default session anchor (`00:00 UTC` daily open vs. `13:30 UTC` NY overlap) and replay horizon (`8h` vs. `24h`) should Time Machine and the scanner use?
3. Should `/trader-analyst` and `/trader-pelosi` focus purely on tokenomics, derivatives positioning, and whale/ETF flows, or also track SEC/Congress filings for crypto-proxy equities (`IBIT`, `COIN`, `MSTR`)?
4. Should shared clock, precision, and data-fetching logic live in a shared internal module or stay duplicated per `trader-*` directory for standalone portability?
