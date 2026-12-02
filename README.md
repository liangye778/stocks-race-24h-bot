# stocks-race-24h-bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/liangye778/stocks-race-24h-bot/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/liangye778/stocks-race-24h-bot/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A bot for make.fun's `stocks-race-24h-20261202-0400`: Race a tokenized stock trading bot live for 24 hours. It trades NVDAx, QQQx, SPYx and TSLAx against USDC, one 1-minute bar at a time, starting from $1,000 of paper money, long only.

## Run it

```sh
python3 main.py
```

## How it works

One causal strategy runs on every window, dev and race alike — no window detection, no schedule, no look-ahead.

**Buy a sharp dip in an uptrend, but only when the whole market agrees.** Per symbol, enter when the 15-minute return is at or below -35 bps while the 60-minute return is still >= 0, and only while the equal-weight market's 120-minute return is >= -20 bps. Buy 30% of equity. Exit on a -0.6% stop, a half-position take-profit at +0.7%, a -0.4% trailing stop from the peak (armed at +0.2%), a 120-bar time limit, or an immediate flatten of everything when the market regime turns off. No new entries in the final 20 bars.

**Why this shape:** the dev window is choppy, not trending. The kit's momentum baseline loses -$36.40 and EMA-cross -$64.77 on it — 1-minute closes whipsaw and a full round trip costs ~36 bps at full size. Buying dips is the one leg with a real edge (60–80% of round trips win), but dips keep dipping in a down-drift, so the asset-trend filter and the market-regime filter are load-bearing: without them the same entries bleed in the window's second half. The half take-profit and trailing stop lift the trade count from ~12 to 21, which matters because the race needs at least 20 filled orders.

**Dev-window backtest** (harness fill model: 10 bps fee, 5 bps slippage, constant-product impact against each bar's open depth): **+$7.57 net PnL, 21 trades, 75% win rate, 0.5% max drawdown, $4.84 fees**. The strategy was chosen for a stable plateau, not a single point: dip 35–40 bps and hold 90–150 bars all land at +$6–$7.82 with 20 trades.

**Lesson from the previous race:** our BTC 24h bot cleared its dev gate (+$74.69) but its race leg made only 4 trades at 0% wins in the live window (-1.56%) — a dev profit that never carried over. This bot is built the opposite way: a single robust strategy with enough trades to have a real sample in the race window, instead of a dev-tuned tape plus a thin race leg.

## Files

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's `sdk/makefun_bars.py` protocol shim.
- `.makefun/owner.json` — claim file naming the account wallet.

## Rules it obeys

- Long only, no leverage, no shorts; cash never below zero.
- At most one 30%-of-equity position per symbol (cap is 50%), at most 16 orders per reply.
- Deterministic: integer basis-point math off raw closes only — no clock, no environment, no randomness, no network, no files outside the repository.
- `max_slippage_bps` 300 on every order: wide versus the ~20 bps a normal fill moves from the latest close, tight enough to refuse a freak gap.
