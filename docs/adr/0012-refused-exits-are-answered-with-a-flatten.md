# Refused exits are answered with a Flatten, through the Order Gate

When a live entry fills and Binance refuses its exit legs, the Coin is held with no stop and the Order List still reads `ALL_DONE` (issue #30). The pack answers with a Flatten that has its own risk PASS, "yes" and MCP prompt. The broker step finds the refusal: straight after every live fill it reads both exit legs, and only two confirmed `NEW` legs count as protected. If a status cannot be read, it reads again before a Flatten is proposed, so a Coin whose exits are live is not sold by mistake. When both legs are refused, the position is recorded with `order_list_id` `null`, and while it is, `trader-alerts` rings on every check, with no rule for it. The entry is `FOK`, so it fills or expires as soon as it is sent, right after the "yes", when the trader should still be there. The details are in `intent/spec.md`, **Order Gate and broker** and **Alerts** (issue #31).

## Considered Options

- Replacement exits as a new kind of Proposal: keeps the trade, but when the price is already past the stop, the same stop would probably be refused again, and it needs another order form in the `order-list` block and the risk check.
- Letting the original "yes" cover an automatic replacement or sale: closes the gap fastest, but a "yes" would then cover an order the trader never saw, against ADR 0011, and Lock 3 is a prompt that only a person can answer.
- Trusting the Order List's status: it reads `ALL_DONE` after a refusal too.
- An alert that rings once, like the others: a Coin with no stop stays at risk until it is closed.

## Consequences

The Coin has no stop from the fill until the trader approves the Flatten, and a loss in that time can pass Net Risk. The 10% headroom on the exit legs (ADR 0007) and the risk check's live-price check make a refusal unlikely, not impossible. The repeating alert only helps while scheduled checks are running, and it never sells anything. How the legs' statuses are read, and how a trade is closed when only one leg is live or a status stays unreadable, depend on the official MCP's tools (#17). Until then the trader is told and no sale is proposed. Live trading stays off until the check exists, with a command that records a refused entry. Paper fills still assume the legs were accepted.
