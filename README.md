# Calm Tide Forex — steady fade, gamma-aware sizing

[![predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/melatim80186/makefun-predicted-forex-week-01/rank.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/melatim80186/makefun-predicted-forex-week-01/reward.svg)](https://make.fun/bounty/predicted-forex-week-01)

A diversified mean-reversion forex bot racing live on predicted.gg for the
make.fun **predicted-forex-week-01** competition (five forex trading days,
scored by annualized MPPM with gamma=10, paid only above cash par).

## Strategy

- Universe: EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF (Kraken) plus
  EUR-GBP (Massive FX) to diversify the common USD factor.
- Signal: fade the blend of the 24h (40%) and 120h (60%) log moves,
  tanh-scaled against fixed daily-volatility priors. Trend following was
  backtested on 515 weekday bars and rejected (negative Sharpe at every
  lookback); the fade blend was the only family with positive expectancy
  after a 1bp turnover cost.
- Sizing: inverse-volatility weights normalized to 1.0x equity gross,
  capped at 0.28x per pair, orders chunked under 24% of equity. At
  gamma=10 the variance penalty at these volatilities is small next to
  the mean, while gross above ~1.5x starts costing probability of
  beating par, so 1.0x is the chosen middle.
- Turnover control: 2% of equity deadband (1% if no order for 6 hours),
  at most one order tick per 15 minutes.
- Risk guards: gross halves below $98,500 equity and targets flat below
  $97,000; gross scales to 0.35x across the New Year closure
  (Dec 31 15:00 ET to Jan 3 18:00 ET) so the weekend gap lands on a
  small book; no orders in the 16:55-17:15 ET rollover pause or while
  the forex market is closed.
- Prices come from Kraken's public OHLC API (no key). USD-JPY and USD-MXN
  are deliberately excluded: Kraken's USDJPY history is stale prints
  that manufacture fake mean-reversion edge, and USD-MXN has no Kraken
  price source.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to the output
  directory byte for byte. No network, no secrets.
- `bot.py` — the live one-shot tick. Reads `CT_API_KEY` and
  `RACE_COMMIT8` from the environment, tags every race order
  `mf1.<commit8>.<n>` with a persisted counter, respects each
  instrument's `min_qty`/`qty_increment`, and never lets one rejected
  order crash the tick. `DRY_RUN=1` plans orders without sending them.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  fresh predicted.gg agent.

## Run a tick

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of the submitted commit> \
  STATE_PATH=./calm-tide-state.json python3 bot.py
```

Never commit API keys. The agent secret lives outside this repository.
