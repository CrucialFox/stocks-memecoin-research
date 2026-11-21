# Methodology

## Principles
- **Transparent over clever.** Every score is a weighted average of 0–100 sub-scores, each produced by
  a published piecewise-linear rule (shown next to every factor in the UI). Nothing is fitted to data.
- **Score ≠ forecast.** A high score means more of the chosen heuristics point the same way, not that
  the price will rise. Whether the heuristics have any predictive value is what the backtester tests,
  and on the data available so far they have not shown an edge (see `BACKTEST_RESULTS.md`).
- **Confidence = data completeness and freshness.** High: at least 85% of the applicable factor weight
  has data. Medium: at least 60%. Low: below that. Stale prices or filings downgrade one level.
  Sample mode shows "Sample data". Confidence is never a probability of gain.
- **Missing vs not applicable.** Missing data is excluded and lowers coverage. "Not applicable" (for
  example, no earnings filing in the last 45 days) is excluded without lowering coverage.

## Stock factors and weights

| Factor | Rule (sub-score 0 → 100) | Short | Medium | Long |
|---|---|---|---|---|
| Trend | 25 pts each: price>SMA50, price>SMA200, SMA50>SMA200, SMA50 rising (20d) | .15 | .10 | |
| RSI(14) regime | <30: 30; 30–50: 30→55; 50–65: 55→85; 65–75: 85→60; >75: 40 | .10 | | |
| MACD(12,26,9) histogram | >0 rising 80; >0 falling 60; <0 rising 45; <0 falling 20 | .10 | | |
| Relative strength 1m vs SPY | −10% → +10% | .15 | | |
| Relative strength 3m vs SPY | −15% → +15% | .15 | | |
| Relative strength 6m vs SPY | −25% → +25% | | .10 | |
| 12-1 month momentum vs SPY | −30% → +30% | | .15 | .05 |
| Volume trend | 20d/120d volume 0.8→2.0 if 20d return ≥0, inverted if negative | .10 | | |
| Sector ETF vs SPY 3m / 6m | −8%→+8% / −12%→+12% (sector from SEC SIC code, approximate map) | .10 | .10 | |
| Volatility (60d, annualized) | 80% → 20% | .10 | .05 | |
| Post-earnings reaction | excess return since a filing in the last 45 days, −10% → +10% | .05 | | |
| Revenue growth (TTM YoY) | −5% → +30% | | .15 | .15 |
| Earnings growth (TTM YoY) | −20% → +40%; turned profitable 75; loss-making: margin change −5pp→+5pp mapped to 0–50 | | .10 | |
| Operating-margin trend | −5pp → +5pp YoY | | .10 | |
| Valuation | P/E 60 → 10 if profitable, else P/S 20 → 1 | | .10 | |
| FCF margin | −10% → +25% | | .05 | .15 |
| Gross margin | 20% → 70% | | | .10 |
| Operating margin | −10% → +30% | | | .10 |
| Balance sheet | D/E 2.0 → 0; net cash floors at 90; negative equity 10 | | | .10 |
| FCF yield (est.) | −5% → +8% | | | .15 |
| Share count change YoY | +10% → −3% | | | .10 |
| Drawdown resilience (1y) | −60% → −10% | | | .10 |

Valuation uses an **estimated** market cap: split-adjusted close × cover-page shares outstanding,
converted to the same split basis. It is labeled "est." everywhere.

**Context that is shown but not scored:** macro series (FRED latest vintage, not point-in-time),
GDELT news and tone (noisy, rate-limited, not point-in-time), management guidance (not in XBRL; link
to the 8-K provided). Each report lists per-company **macro sensitivity notes** based on valuation,
leverage and sector.

**Reasons.** The three largest positive and negative contributions, computed as normalized weight ×
(sub-score − 50), are listed with their values.

## Scenarios (bull / base / bear)
Two methods, always shown with their assumptions and rounded to two significant figures:
1. **Volatility band.** Lognormal ±1σ of trailing 60-day realized volatility over the horizon, with
   zero drift (no edge assumed).
2. **Revenue × multiple** (medium and long horizons). Revenue grows at the trailing rate capped to
   [−10%, +30%], fading 25% per year toward 5%. Bear: growth −10pp and P/S −35%. Base: unchanged
   multiple. Bull: growth +5pp and P/S +20%. Share count is held constant.

These are conditional arithmetic, not targets.

## Catalysts, risks, invalidation
- **Catalysts:** estimated next earnings date (last 8-K item 2.02 + 91 days, labeled *estimated*),
  recent 8-K items (with red flags for items 1.03, 2.06, 3.01, 4.01, 4.02), and S-3/424B5 filings
  (possible issuance), all linked to EDGAR.
- **Risks:** rule-generated from volatility, drawdown, valuation, free cash flow, losses, leverage,
  dilution, shrinking revenue, red-flag 8-Ks and thin dollar volume.
- **Invalidation:** per horizon. Short: close below SMA50, a 2×ATR drop, or relative strength turning
  negative. Medium: below SMA200, decelerating revenue, contracting margins. Long: persistent negative
  FCF, dilution, leverage or accounting red flags. These are *review levels*, not orders.

## Memecoin assessment (Solana)
- **Exit risk first** (shown at the top of every token page): critical, high, medium or low from
  liquidity (<$5k critical, <$50k high, <$250k medium), estimated $1k sell impact (constant-product
  approximation `S / (L/2 + S)`; >10% critical, >3% high), freeze authority, rug flag, transfer fee,
  LP lock (<50% for non-concentrated pools) and on-chain liquidity/market cap below 2%.
- **Research attention score:** liquidity depth .20, exit cost .10, contract and authority safety .20,
  holder concentration (top 10 excluding pools and lockers) .15, 24h volume/liquidity .10 (capped
  above 10× as possible wash trading), 24h price change .10, community footprint .15. **Capped at 20
  when exit risk is critical.** The label says explicitly that it is not a buy signal.
- **Bot and spam heuristics.** On-chain: many tiny trades, volume above 10× liquidity, lopsided
  buy/sell counts, RugCheck insider networks. Posts: engagement disproportionate to followers,
  accounts under 30 days old, identical text from 3 or more accounts, promotional language, and
  bursts of 5 or more posters within 10 minutes. These are heuristics, not proof.
- **Social metric timing.** Each post shows `published_at` and `measured_at`. Metrics are described as
  "approximately at publication" only when measured within 1 hour; otherwise as current values.
- **Causality.** The post-timing panel compares average 24h price change after posts with the 24h
  before posts and with the unconditional average. It is labeled *correlation only*, with the reasons
  a causal reading is not supported.

## Backtesting

| Safeguard | Implementation (`app/backtest/engine.py`) | Test |
|---|---|---|
| No look-ahead in prices | Strategies receive a `PointInTimeView` sliced to the decision date; requests for later dates raise `LookAheadError` | `test_view_slices_and_blocks_future`, `test_strategy_never_sees_future_bars` |
| No look-ahead in fundamentals | `Fundamentals(as_of=t)` uses facts filed strictly before t, with restatements only after they were filed | `test_as_of_excludes_later_filings`, `test_filed_on_decision_date_is_excluded`, `test_restatement_visible_only_after_filing` |
| Executable entries | Signal at close t, fill at next bar's open; exits at an open, or forced at the period's last close | `test_signal_jump_not_captured_at_signal_close`, `test_trades_never_use_prices_after_period_end` |
| Costs | commission + half-spread + slippage per side (stocks default 11 bps/side; tokens 1.5%/side plus impact) | `test_round_trip_costs` |
| Liquidity | position ≤ 1% of 20-day dollar volume (stocks), ≤ 5% (tokens); token exits need bar volume ≥ 5× position | `test_liquidity_cap_skips_illiquid`, `test_token_exit_requires_volume` |
| Survivorship | Assets stay eligible until their data ends; open positions in delisted stocks exit at last close −30%; dead tokens are total losses; universes from watchlists or discovery lists are flagged as biased | `test_delisted_asset_eligible_then_penalised`, `test_survivorship_report_flags_watchlists` |
| Splits/dividends | Total-return adjusted prices; share counts converted to the price split basis | `test_split_factor` |
| No tuning on test | Chronological 60/20/20 split; grid evaluated only on train; validation reported; test run once through `final_test`, which appends to `data/backtests/test_runs.jsonl` and warns on reuse | `test_tuning_never_touches_test`, `test_test_period_locked`, `test_final_test_logs_and_warns_on_reuse` |
| Baselines | Stocks: SPY buy-and-hold, equal-weight universe, 12-1 momentum. Tokens: SOL buy-and-hold, equal-weight universe | `test_buy_and_hold` |
| Research targets | "500 stocks +50%" and "500 tokens 10x" are searched as labeled case studies and reported as met or not met against the actual coverage | `test_case_studies_report_target_not_met` |

Not reconstructable point-in-time with free data, so excluded from backtested signals and disclosed:
sector relative strength and post-earnings reaction (stocks), news, sentiment, macro, and every
memecoin contract, holder, liquidity and social factor.
