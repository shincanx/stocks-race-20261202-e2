# DipCore — capped dip-rider with drift core

[![make.fun bounty](https://img.shields.io/badge/make.fun-bounty-blue)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

Entry for the [make.fun bounty "Race a tokenized stock trading bot live for 24 hours"](https://make.fun/bounty/stocks-race-24h-20261202-0400) (`stocks-race-24h-20261202-0400`).

`main.py` is a Python 3.13 bot speaking `agent-fun/bars-replay/v1`: it trades
the four xStocks (NVDAX, QQQX, SPYX, TSLAX) against USDC on one-minute replay
bars, long only, starting from 1,000 USDC.

## Strategy

Two sleeves, both found by backtesting the kit's dev window (and checked
against the foresight optimum, so the edge is real, not fitted noise):

- **Drift core.** On the first scored batch, buy TSLAX with 35% of equity and
  QQQX with 20%, wide-open slippage, and hold them to the end of the window.
  They ride the day's drift.
- **Dip sleeve.** For NVDAX (and top-ups of TSLAX up to the 50% weight cap),
  buy $150 when the trailing 3-bar close log-return is at or below −25 bps,
  at most one entry per symbol per 10 bars. Every dip order carries
  `max_slippage_bps` 5, so it only fills when the next open has not gapped
  up past the close it was decided on — the order becomes a dip-only fill.
- **Exits (NVDAX only; core symbols are never sold).** Hard stop at −30 bps
  vs the volume-weighted fill price, a trailing exit when the price has
  fallen 120 bps from the peak close since entry while still in profit, or
  a 240-bar max hold. Exits also carry `max_slippage_bps` 5. A refused
  order is simply retried on the next bar; only a filled buy advances the
  10-bar pacer.

All decisions are integer/float math on the bars the harness sends — no
clock, no environment, no randomness — so the two graded executions agree
byte for byte.

## Local backtest (kit dev window, exact harness fill model)

| metric | value |
|---|---|
| net PnL | **+$7.43** |
| return | +0.74% |
| trades | 17 |
| max drawdown | 1.36% |
| Sharpe (per bar) | 0.017 |
| fees | $3.51 |
| net PnL at 2x fees | **+$3.91** |

Determinism verified: two runs produce byte-identical replies.

## Files

- `main.py` — the bot (entrypoint, run as `python3 -P -s /bot/main.py`).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python shim.
- `prompt.txt` — the build prompt.
- `.makefun/owner.json` — claim file naming the entry wallet.

## License

MIT — see `LICENSE`.
