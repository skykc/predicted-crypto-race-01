# predicted-crypto-race-01

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/skykc/predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/skykc/predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

**Senja Momentum II** (handle `senja-momentum-ii`) — a long-only crypto trend
bot for the 24-hour predicted.gg paper race, built for the MPPM(gamma=10)
score: small steady gains in both 12-hour UTC splits, variance and drawdown
kept on a short leash.

## Strategy

- Symbols: BTC-USD, ETH-USD, SOL-USD only (crypto class purity), long only.
- Sizing: about $4,000 notional per position (4% of the $100,000 paper
  account), at most two positions at once.
- Entry: only the strongest uptrend of the three — price above the slow
  EMA, fast EMA above slow EMA, positive 15-minute momentum. Prices come
  from Kraken's public ticker (predicted.gg serves no quotes), with
  Coinbase spot as fallback; EMAs are warmed from Kraken 5-minute candles.
- Exit: +60 bps take-profit, -120 bps stop-loss, a trailing stop once a
  trade is +45 bps in profit and gives back 35 bps, and a 4-hour time-stop.
  Re-entry in the same symbol cools down for 45 minutes after an exit.
- Fill gate: entry standards loosen on a pace schedule if fills fall
  behind (earlier easing when a long downtrend starves entries, strongest
  easing inside the last 3 hours), so the race reaches its 10-14 target
  fills (gate: at least 10) without overtrading early; late fill-gate
  rotations hold at least ~25 minutes.
- Tagging: every race order carries `client_order_id` `mf1.<commit8>.<n>`
  with a persistent monotonic counter (100% tagged; gate is 80%). A 422
  volume-cap rejection is retried at 85% of the venue's `max_qty`.
- Risk and flatten: a 1.2% equity drawdown from the $100,000 start flattens
  everything and halts entries. No new entries after 2026-12-23T10:30Z;
  all positions are flattened from 2026-12-23T11:30Z, 30 minutes before
  the 2026-12-23T12:00Z close, so nothing is open across the deadline.
- `PREDICTED.json` at the repo root binds the agent by signed receipt
  (resting limit order carrying the deterministic `mf1:` nonce). The
  sandbox entrypoint `main.py` copies it byte-identically to
  `/output/PREDICTED.json` and does nothing else.

## Run it

```sh
# sandbox entrypoint (offline): copies PREDICTED.json to /output/
python3 main.py

# live paper bot (runs on your own machine, never in the sandbox)
PREDICTED_API_KEY=... COMMIT8=<first 8 hex of the submitted commit> \
  BOT_STATE=/path/to/state.json BOT_LOG=/path/to/log.jsonl \
  python3 bot.py            # add --once for a single tick
BOT_DRY_RUN=1 python3 bot.py --once   # probe prices/account, place nothing
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
