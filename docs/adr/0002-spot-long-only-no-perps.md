# 1x long Spot only, with no perps, shorting or margin

The pack trades only 1x long Spot positions paid for in full with cash. `allow_short` and `allow_margin` are hard-coded to false in `trader-risk/check.py` and are not config flags. Portfolio lots, exit plans, budget sizing and Time Machine replays all assume a cash-funded long position. Perps or shorts would add inverted stop and target logic, liquidation-price buffers, funding accrual and a separate derivatives venue to every skill on the Order Path. That work is out of scope until the Spot pipeline is proven end to end. Perps get their own spec if they come back.

## Consequences

A future perps feature is a new spec and a new set of risk checks, not a flag flip. Removing the hard-coded false is a deliberate act that should come with that spec.
