# Kestrel Perp Steady

[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Muspinku/makefun-kestrel-perp-steady/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Muspinku/makefun-kestrel-perp-steady/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Low-gross hourly-trend perpetuals bot for the predicted.gg seven-day
race, built for MPPM(gamma=10): adaptive 10-30% gross, inverse-vol
sizing, net-beta cap, anti-churn deadband, staged drawdown guards
(halve at -0.25% day, flatten+halt at -0.45%), profit lock, flatten in
the final hour. Perp contracts only; every order tagged
`mf1.<commit8>.<n>`. Strategy in `python/main.py`; `main.py` copies
`PREDICTED.json` to `/output` for the sandbox check.
