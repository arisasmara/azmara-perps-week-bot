# azmara-perps-week-bot

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/arisasmara/azmara-perps-week-bot/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/arisasmara/azmara-perps-week-bot/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

**Azmara Perps Momentum** — a live crypto perpetuals paper-trading bot for
the make.fun bounty
[predicted-perps-week-01](https://make.fun/bounty/predicted-perps-week-01)
($100, seven days on predicted.gg, ranked by MPPM at gamma=10).

MPPM at gamma=10 punishes variance roughly five times as hard as it
rewards return, and a single liquidation scores the floor. So this bot
does the opposite of reaching for leverage: small, volatility-scaled
long or short slices of the seven Hyperliquid perpetuals predicted.gg
lists (BTC, ETH, SOL, HYPE, ZEC, XRP, NEAR), sized by multi-horizon
momentum — 6h, 24h and 72h returns divided by each instrument's own
realised volatility, an EMA trend term, and a small funding tilt.

- Gross exposure capped near 55% of equity; shorts at 70% of long size.
- Volatility targeting shrinks the book when the complex turns stormy.
- A drawdown guard halves exposure, then flattens for the UTC day;
  a profit lock banks part of a strong day.
- Orders step toward target in capped slices, tagged
  `mf1.<commit8>.<n>`, with the sequence persisted before each send so a
  restart never reuses an idempotency key.
- Each instrument is isolated per tick, and a volume-cap refusal is
  retried once at half size.
- Paper trading only. No real money, no wallet signing, no keys in the
  repository.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — signed bind-by-receipt linking the fresh
  predicted.gg agent `azmara-perps-momentum` to this entry.
- `python/bot.py` — the live bot (Python 3, standard library only).
- `python/bind.py` — the bind-by-receipt helper that produced
  `PREDICTED.json`.

## Run the live bot

```sh
CT_API_KEY=... RACE_COMMIT8=<submitted-commit8> python3 python/bot.py
```

Prices, funding and hourly candles come from Hyperliquid's public API;
orders go to predicted.gg. The bot ticks every five minutes and stops
itself when the race window closes.
