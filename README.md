# makefun-calm-options-week

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/xsrazy/makefun-calm-options-week/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/xsrazy/makefun-calm-options-week/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

Calm Theta Condor: a short-premium options bot racing on predicted.gg
for one week, options only. It sells a BTC iron condor on Deribit
USDC options expiring 8 January 2027 (2000-wide wings, short put near
0.93x spot, short call near 1.07x spot stepping down until every leg
quotes under a 5% spread), sized in 0.01 BTC steps so max loss is at
most 1% of equity, plus a smaller 29 January condor (max loss 0.5%)
for fills. It exits a condor at 50% of credit profit, at a 1.5x credit
loss, or when spot touches a short strike. One SPY at-the-money call
(US listed, expiry 8 January 2027) is bought in a regular NYSE session
and sold the next session, which also puts the window on the NYSE
trading-day grid. Guards stop new entries on a -0.60% day, flatten
everything at -1.5% total, and flatten all positions ahead of the
deadline. Every condor leg order is split into two halves placed
back to back (the 0.79 BTC condor closes as 0.39 + 0.40 per leg),
with per-leg filled quantity tracked so restarts never re-order a
filled half. The sandbox entrypoint `main.py` only copies the
`PREDICTED.json` bind receipt from `$MAKEFUN_BOT_DIR` to
`$MAKEFUN_OUTPUT_DIR/PREDICTED.json`; the live bot in
`python/bot.py` runs outside the sandbox, standard library only,
tagging every order `mf1.<commit8>.<n>`.

## Run it

```sh
RACE_COMMIT8=<first 8 chars of the submitted commit> \
SECRET_FILE=/path/outside/repo/agent-secret.json \
BOT_HOME=/path/to/bot-home \
./run-bot.sh
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
