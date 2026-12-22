# makefun-predicted-crypto-race-01

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/kimak010204/makefun-predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/kimak010204/makefun-predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Quiet Harbor Crypto is a volatility-capped, long-only trend basket over BTC, ETH, and SOL built for MPPM scoring with gamma=10, where variance is punished far more than upside is rewarded. It scores each asset by 6h/24h momentum divided by realized hourly volatility, caps gross exposure at 14% of equity (6% per asset, scaled down further when volatility is high), and deploys in tranches of one quarter of the gap to target. A profit lock flattens the book and sits out the rest of the window once equity is up 0.12% (0.06% in the second half), while a symmetric loss guard, a drawdown halving rule, and a deadline flatten protect against giving gains back. The entry is bound to its predicted.gg paper agent by a signed bind-by-receipt order recorded in `PREDICTED.json`, and every live order is tagged `mf1.<commit8>.<n>`.

## Run it

```sh
# Dry run: live Kraken prices, prints the plan, places nothing
DRY_RUN=1 ONCE=1 python3 bot.py

# Bind the predicted.gg agent (writes PREDICTED.json)
CT_API_KEY=<redacted> MAKEFUN_ACCOUNT_ID=<id> \
  PREDICTED_AGENT_ID=<id> PREDICTED_AGENT_HANDLE=<handle> \
  python3 bind.py

# Live race loop (paper trading on predicted.gg)
CT_API_KEY=<redacted> RACE_COMMIT8=<8-hex-commit> python3 bot.py

# Sandbox entrypoint: copies PREDICTED.json to $MAKEFUN_OUTPUT_DIR
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=t87hzjc5&utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
