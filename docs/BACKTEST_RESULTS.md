# Backtest results from development runs (2026-11-21)

These numbers come from runs made during development with live free data. The raw outputs are in
`data/backtests/*.json`, and every test-period evaluation is logged in
`data/backtests/test_runs.jsonl`. **Both universes are survivorship-biased** (today's watchlist and
today's trending tokens), so the results **say nothing about whether the strategies work**. They show
that the pipeline runs end to end and what the bias looks like in practice.

## Stocks: short-horizon score, 30-ticker default watchlist
Run `20261121T083031Z_stocks_short_live.json`. Prices from the Yahoo chart API, technical factors only
(fundamentals off). Costs 11 bps per side; positions capped at 1% of 20-day dollar volume. Parameters
chosen on train: top 5, 21-day hold.

| Period | Strategy total | CAGR | Max DD | Hit rate | Trades | SPY buy & hold | Equal-weight universe | 12-1 momentum |
|---|---|---|---|---|---|---|---|---|
| Train 2017-11-21 → 2023-04-14 | +374% | 33.8% | −26.0% | 62% | 325 | +74% | +226% | +274% |
| Validation 2023-04-17 → 2025-02-03 | +244% | 102% | −19.1% | 66% | 110 | +47% | +182% | +319% |
| **Test 2025-02-04 → 2026-11-20 (run once)** | **+15.1%** | 8.4% | −29.3% | 49% | 110 | **+16.8%** | **+26.9%** | **+43.3%** |

How to read this:
- Train and validation look spectacular because the universe is today's survivors and winners
  (equal-weight alone made +226%). That is survivorship and selection bias, not skill.
- On the locked test period the score **underperformed every baseline**, including passively holding
  the same 30 stocks and plain SPY.
- Case-study target "500 stocks that gained at least 50%": 30 of 30 loaded tickers had such a gain
  within some 252-day window. **Target not met.** A 500-stock case set needs a broad,
  survivorship-free universe (for example Tiingo's ticker list including delisted names, or licensed
  CRSP-style data via CSV import).

## Memecoins: breakout rule, current discovery lists
Run `20261121T083442Z_memecoins_discovery.json`. Daily GeckoTerminal bars (180-day limit). 25
candidates requested, 16 with at least 5 daily bars; 9 failed because the pools were only 1–4 days
old. Costs 1.5% per side plus a volume-based impact model. Parameters chosen on train: top 3, 7-day
hold, 3-day lookback.

| Period | Strategy total | Trades | Hit rate | Equal-weight universe | SOL buy & hold |
|---|---|---|---|---|---|
| Train 2026-05-26 → 2026-09-10 | −21.9% | 4 | 25% | +59% | +15.3% |
| Validation 2026-09-11 → 2026-10-16 | −6.0% | 2 | 0% | +82% | −0.6% |
| Test 2026-10-17 → 2026-11-21 | +1,656% | 4 | 50% | +1,834% | −36.8% |

How to read this:
- The test result comes almost entirely from **one trade** (+3,861%) in a token that is in the universe
  *because* it is trending today. That is selection on the outcome, and the result is meaningless as
  evidence.
- 10 of 16 tokens show a ≥10x trough-to-peak move in the window for the same reason. **Target "500
  memecoins that reached 10x": not met.**
- The log shows this test period had been evaluated once before (the first run used an exit rule that
  was later corrected), and the report carries the reuse warning.
- A meaningful memecoin test needs every launch in a period, including rugs and abandoned tokens. That
  means an export from an on-chain query service (Dune, Flipside) into
  `data/imports/memecoin_universe.csv`, plus price history beyond 180 days.

## Synthetic sample runs
`*_sample.json` files come from deterministic synthetic data and exist only to demonstrate the
workflow offline. They are not market results.
