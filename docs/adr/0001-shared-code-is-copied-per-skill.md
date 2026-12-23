# Shared code is copied into each skill folder, not imported

The UTC clock, Pair precision (tick size, step size, minimum notional) and market-data fetch helpers are copied into every `trader-*` script that needs them, inside clearly marked shared blocks, rather than imported from a shared module. Each skill folder must keep working when it is copied alone into `~/.claude/skills/` and run from any directory, with no `PYTHONPATH` and no pip install, and the repo root stays an exact allowlist with no shared code folder. To stop the copies drifting apart, `tests/test_repo.py` fails if any two copies of a shared block differ.

## Considered Options

- A shared internal module at the root: DRY, but it breaks standalone copying of a single skill and the root allowlist.
- Copies with no check: portable, but the copies drift silently (the equities version already carried the NYSE clock in four places).
