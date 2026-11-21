# Architecture

## Stack choice
The repository started empty and the machine had Python 3.14 but no Node.js. The tool is therefore
**Python standard library only** (no pip install) on the server, with a **vanilla HTML/CSS/JS**
dashboard (no build step, no CDN). Reasons:
- It always starts: no dependency resolution, no wheels for a new Python version, no node_modules.
- It is small enough to read end to end, which matters for a tool whose numbers must be auditable.
- The trade-offs are no dataframe library (indicator math is hand-written and unit-tested) and a
  simple threaded HTTP server instead of a framework. That is acceptable for a single-user local tool.

## Layout
```
run.py                     start the server (python run.py)
app/
  config.py                env/.env loading; key presence only, secrets never echoed
  net.py                   HTTP client: per-host throttle, retries, SQLite cache, stale fallback
  provenance.py            source log + status vocabulary (live/cached/stale/import/sample/estimated/missing/unavailable/error)
  indicators.py            SMA, EMA, RSI, MACD, ATR, volatility, drawdown, momentum (pure functions)
  providers/               ADAPTERS: prices.py (Yahoo, Tiingo, CSV, Sample), sec_edgar.py,
                           macro_news.py (FRED, GDELT, SIC->sector), solana.py (DexScreener,
                           GeckoTerminal, RugCheck, Solana RPC, X)
  stocks/                  fundamentals.py (point-in-time XBRL), features.py, scoring.py,
                           scenarios.py, research.py (orchestration), sample_fundamentals.py
  memecoins/               analysis.py (pure risk/social/scoring functions), research.py
  backtest/                engine.py (safeguards), workflows.py (stock + memecoin workflows)
  services.py              wiring + background jobs
  server.py                JSON API + static files (binds 127.0.0.1)
  cli.py                   headless commands and snapshot recorder
web/                       index.html, styles.css, charts.js, app.js
tests/                     unittest suites (indicators, scoring/fundamentals/memecoin, backtest safeguards)
data/                      cache/ (SQLite), imports/ (your CSVs), backtests/ (saved runs + test-period log), all git-ignored
docs/                      this file, DATA_PROVIDERS, METHODOLOGY, BACKTEST_RESULTS, INVESTOR_REFERENCES
```

## Data flow
`provider adapter` → `features` (point-in-time) → `factor_table` → `score_horizon` → report JSON with
a `sources` list (name, URL, retrieved_at, data_as_of, status). The UI renders every source row and
badge from that list. When a provider fails, its entry becomes `error` or `stale`, the report status
becomes `partial`, and the rest still renders.

## API
| Method | Path | Purpose |
|---|---|---|
| GET | `/api/status` | provider, key presence (booleans), cache stats, warnings |
| GET | `/api/macro` | FRED snapshot |
| POST | `/api/stocks/screen` | background screen job `{symbols}` |
| GET | `/api/stocks/analyze?symbol=&news=1` | full stock report |
| GET | `/api/memecoins/discover` | candidates from trending, profiles and boosts |
| GET | `/api/memecoins/analyze?mint=&x=1` | full token report |
| POST | `/api/memecoins/social?mint=` | upload posts CSV |
| POST | `/api/import/prices?symbol=` | upload price CSV |
| POST | `/api/backtest/stocks`, `/api/backtest/memecoins` | background backtest jobs |
| GET | `/api/jobs/{id}` | job progress and result |
| GET | `/api/backtest/history`, `/api/backtest/load?file=` | saved runs and test-period log |

Append `mode=sample` to any call for synthetic data.

## Swapping a provider
Implement the same method (for example `daily(symbol) -> PriceSeries`) in a new class in
`app/providers/`, then return it from `make_price_provider` (prices) or construct it in
`Services.__init__`. Scoring, UI and backtests are unaffected.
