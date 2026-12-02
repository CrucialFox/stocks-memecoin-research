# Research Dashboard: stocks and Solana memecoins

A personal, **read-only** research dashboard that screens US-listed stocks and Solana memecoins with
transparent scores, shows where every number came from, and backtests its own scoring with explicit
anti-bias safeguards. **It never places trades, makes no recommendations and promises no returns.**

It also has an automated bot that will fetch the top 10 financial news and sends it to your telegram at a scheduled time.

## Run it
Requirements: Python 3.11+ (developed on 3.14). There are **no packages to install**.

```powershell
copy .env.example .env      # optional; edit SEC_USER_AGENT at minimum
python run.py               # then open http://127.0.0.1:8765
```

- **Live data** works without any keys. Set `SEC_USER_AGENT="Your Name you@example.com"` in `.env`:
  SEC asks automated clients for a contact, and its ticker list returns HTTP 403 without one, which
  disables fundamentals and filings.
- **Sample data** (the toggle at the top right) uses deterministic synthetic `DEMO*` symbols and works
  offline. A banner marks every sample view; sample data is never presented as live.
- `OFFLINE=1` uses only cached, imported and sample data.

Tests:
```powershell
python -m unittest discover -s tests -t .
```

Headless:
```powershell
python -m app.cli analyze NVDA
python -m app.cli backtest-stocks --horizon short [--fundamentals] [--tickers A,B,C]
python -m app.cli backtest-memecoins --universe csv
python -m app.cli snapshot-memecoins <mint1>,<mint2>     # schedule to build point-in-time token history
```

## Daily economic news on Telegram
`python -m app.newsbot` collects the last 24 hours of economic headlines from free RSS feeds:
Google News (Economy, Business and an economy search), CNBC, MarketWatch and Investing.com. It
groups headlines into stories, ranks them by how many outlets covered each story (plus Google News
story order), and sends the top 10 to you on Telegram. It reports headlines only: nothing is
fact-checked and nothing is advice.

1. In Telegram, message **@BotFather**, send `/newbot` and follow the prompts. Copy the token.
2. Put `TELEGRAM_BOT_TOKEN=<token>` in `.env`. Never commit it.
3. Open your new bot in Telegram and press **Start**, then run `python -m app.newsbot setup`. This
   saves your chat id to `.env` and sends a test message.
4. Try it: `python -m app.newsbot preview` prints the digest; `python -m app.newsbot send` sends it.
5. Schedule it with either option:
   - **GitHub Actions** (works with your computer off): add the secrets with
     `gh secret set TELEGRAM_BOT_TOKEN` and `gh secret set TELEGRAM_CHAT_ID`.
     `.github/workflows/news-digest.yml` runs daily at 00:00 UTC (08:00 Singapore).
   - **Windows Task Scheduler** (needs your computer on): `scripts\schedule_news_windows.ps1 -Time 08:00`.

Each digest is also saved as JSON in `data/news/` (git-ignored), with every article and source status.

## What it does
**Stocks.** For each ticker: technicals (SMA50/200, RSI, MACD, ATR, volume, volatility, relative
strength vs SPY and the sector ETF), point-in-time SEC XBRL fundamentals (TTM revenue and earnings
growth, margins, free cash flow, debt, dilution, estimated valuation), 8-K catalysts, rule-based risks,
macro context (FRED) and optional news/tone (GDELT). Candidates are ranked separately for
**short (<3m), medium (3–12m) and long (1–5y)** horizons. Each shows a 0–100 score, a confidence label
(data completeness, not probability), the main reasons for and against, bull/base/bear scenario
arithmetic with assumptions, review cadence, invalidation conditions, and source links with timestamps.

**Memecoins (Solana).** Discovery from GeckoTerminal trending pools and DexScreener profiles/boosts
(boosts are labeled as paid promotion). Each token page opens with **liquidity and exit risk**
(liquidity, estimated sell impact, freeze/mint authority, LP lock, rug flags), then holder
concentration excluding pools, contract flags, on-chain bot heuristics, a capped "research attention"
score, and social posts (CSV import or paid X API). Every post shows publication time and the time its
metrics were measured. Post-timing analysis is labeled correlation only.

**Backtests.** Chronological train / validation / test, tuning on train only, a single logged test
run, next-open entries, costs, liquidity caps, delisting and dead-token handling, and passive
baselines. The "500 winners" research targets are searched as case studies and reported as met or not
met against actual coverage.

## Data: what is free, what needs keys or payment
| Data | Default | Key / payment |
|---|---|---|
| Stock prices | Yahoo chart API (unofficial, no delisted symbols) | Optional Tiingo (free key, untested) or CSV import |
| Fundamentals and filings | SEC EDGAR (primary source) | Free; needs `SEC_USER_AGENT` contact string |
| Macro | FRED CSV | Free |
| News / tone | GDELT | Free, but returned HTTP 429 throughout development |
| Memecoin market, OHLCV, risk | DexScreener, GeckoTerminal (180 days), RugCheck, Solana RPC | Free; optional private RPC URL |
| X posts | CSV import | X API is **paid** (`X_BEARER_TOKEN`, untested) |

Details, rate limits and gaps: [docs/DATA_PROVIDERS.md](docs/DATA_PROVIDERS.md).

## Honest status
- **Works (verified live on 2026-11-21):** stock screen and detail (Yahoo + SEC + FRED), memecoin
  discovery and detail (DexScreener + RugCheck + Solana RPC + GeckoTerminal), both backtest workflows,
  sample mode, CSV import paths, and 56 passing unit tests for indicators, scoring and backtest
  safeguards.
- **Development backtests show no edge.** On the locked test period the short-horizon stock score
  trailed SPY, equal weight and momentum, and both universes used were survivorship-biased. See
  [docs/BACKTEST_RESULTS.md](docs/BACKTEST_RESULTS.md).
- **Unsupported or unverified:** survivorship-free universes (they need Tiingo, licensed data or an
  on-chain export via CSV), memecoin history beyond 180 days, historical liquidity, holder and social
  snapshots (the snapshot recorder starts building these from today), confirmed earnings dates,
  management guidance, point-in-time macro and news, live X data, Tiingo and X adapters (no keys
  available), and GDELT (rate-limited).

More: [docs/METHODOLOGY.md](docs/METHODOLOGY.md) (every factor rule and weight),
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/INVESTOR_REFERENCES.md](docs/INVESTOR_REFERENCES.md).
