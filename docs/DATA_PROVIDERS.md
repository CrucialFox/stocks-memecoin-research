# Data providers: feasibility review (Phase 1)

Checked 2026-11-21 by sending real requests from the development machine. "Observed" means seen in
those responses. "Documented" means taken from the provider's own documentation as I understand it.
Limits and prices change often, so check the provider's site before relying on them. Nothing marked
"untested" was exercised end-to-end.

All provider code sits behind adapters in `app/providers/` (`prices.py`, `sec_edgar.py`,
`macro_news.py`, `solana.py`). To change a provider, add a class with the same method shape and select
it in `app/services.py` or with `PRICE_PROVIDER`.

## Summary

| Need | Default (free) | Works without a key? | Optional or paid upgrade | Biggest gap |
|---|---|---|---|---|
| US stock daily prices, splits, dividends | Yahoo Finance chart API (unofficial) | Yes (observed) | Tiingo (free key), CSV import | No delisted symbols, so universes are survivorship-biased |
| Fundamentals (point-in-time) | SEC EDGAR XBRL `companyfacts` | Yes, but SEC asks for a contact User-Agent (observed: ticker list returns 403 without one) | n/a | Tag inconsistency; no guidance; CIK changes after reorganizations |
| Filings / catalysts | SEC EDGAR `submissions` | Yes | n/a | Earnings dates must be estimated |
| Macro | FRED graph CSV | Yes (observed) | FRED API key + ALFRED vintages (not implemented) | Latest revised values only, not point-in-time |
| News & tone | GDELT DOC 2.0 | Yes in principle; **HTTP 429 on every request during development** | Paid news APIs (not implemented) | Rate limit; noisy name matching |
| Memecoin market snapshot | DexScreener | Yes (observed) | n/a | No history at all |
| Memecoin OHLCV | GeckoTerminal public API | Yes (observed) | CoinGecko paid plans | **Past 180 days only** (observed error message), about 30 calls/min |
| Contract and holder risk | RugCheck API + Solana JSON-RPC | Yes (observed) | Helius or another RPC via `SOLANA_RPC_URL` | Current state only; public RPC rate-limits `getTokenLargestAccounts` (observed 429) |
| X / Twitter posts | CSV import | n/a | X API v2 (paid) via `X_BEARER_TOKEN`, untested | Engagement counts are values at measurement time, not at publication |

The app starts and is useful with **no keys at all**. Paid sources are optional and labeled as such.

---

## Stocks

### Yahoo Finance chart API (default price adapter: `YahooChartProvider`)
- **Endpoint:** `https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}?range=10y&interval=1d&events=div,splits`
- **Fields used:** daily open, high, low, close (split-adjusted), adjclose (split and dividend adjusted), volume, dividend events, split events (ratio), plus meta: instrument type, exchange, currency, regularMarketTime.
- **History:** back to listing for live symbols. The adapter requests 10 years.
- **Access:** no key. **Unofficial and undocumented.** It can change or block without notice, and Yahoo's terms restrict use to personal purposes.
- **Rate limits:** unpublished. The adapter waits at least 0.4 s between requests and caches responses for 6 hours.
- **Cost:** free.
- **Known gaps:** delisted symbols return "No data found, symbol may be delisted" (observed for SIVB), so any universe built from Yahoo contains only survivors. Adjustments are Yahoo's own, and the raw unadjusted close is not provided.

### Tiingo (optional: `PRICE_PROVIDER=tiingo`, `TIINGO_API_KEY`)
- **Endpoint:** `https://api.tiingo.com/tiingo/daily/{ticker}/prices?startDate=...` with an `Authorization: Token` header.
- **Fields:** open/high/low/close, adjOpen/adjHigh/adjLow/adjClose, volume/adjVolume, divCash, splitFactor.
- **Why it matters:** Tiingo publishes a supported-tickers list with start and end dates that includes delisted symbols, which is the most practical low-cost route to survivorship-aware stock universes.
- **Limits and cost:** a free tier with hourly and daily request caps, plus paid tiers. See tiingo.com for current numbers; they are not reproduced here.
- **Status:** implemented from Tiingo's public documentation. **Untested**, because no key was available.

### CSV import (`CsvPriceProvider`)
- `data/imports/prices/<TICKER>.csv` with columns `date,open,high,low,close[,adj_close],volume`, uploaded from the Sources tab or copied into place.
- Overrides the primary provider for that ticker. Every use is labeled `import`.
- This is the intended path for delisted stocks and for data you license elsewhere.

### SEC EDGAR (primary source: `SecEdgar`, `Fundamentals`)
- **Endpoints:** `www.sec.gov/files/company_tickers_exchange.json` (ticker to CIK and exchange), `data.sec.gov/submissions/CIK##########.json` (SIC code, fiscal year end, recent filings with 8-K item codes), `data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (every XBRL fact).
- **Fields used:** revenue (priority list of tags), net income, gross profit / cost of revenue, operating income, operating cash flow, capex, cash, debt tags, equity, cover-page shares outstanding (`dei`), EPS.
- **Point-in-time:** every fact carries its `filed` date, so `Fundamentals(as_of=D)` uses only facts filed strictly before D and the latest restatement known at D. That makes fundamentals backtestable without look-ahead.
- **History:** XBRL begins around 2009–2011, depending on filer size.
- **Access:** free with no key. SEC requires a descriptive User-Agent with contact details. Observed: `data.sec.gov` accepted a generic UA, but `www.sec.gov/files/...` returned HTTP 403 until the UA contained an email address. Set `SEC_USER_AGENT`.
- **Rate limits:** documented maximum of 10 requests/second. The adapter spaces requests 0.15 s apart and caches facts for 24 hours.
- **Known gaps:** companies use different tags (handled with priority lists, some still missed). Management guidance is not in XBRL (the UI links the 8-K item 2.02 instead). Foreign private issuers filing 20-F/IFRS are sparse. Q4 values are derived as FY minus Q1–Q3. After a corporate reorganization the ticker can map to a new CIK with short history: observed for XOM on 2026-11-21, where SEC maps it to "ExxonMobil Holdings Corp" with facts only from mid-2025, so revenue growth shows as missing. The ticker file lists current registrants only.

### FRED (macro: `Fred`)
- **Endpoint:** `https://fred.stlouisfed.org/graph/fredgraph.csv?id={SERIES}&cosd={start}`, no key (observed).
- **Series:** DGS10, DGS2, T10Y2Y, FEDFUNDS, CPIAUCSL (shown as YoY), UNRATE, VIXCLS, BAMLH0A0HYM2.
- **Gaps:** these are latest-vintage (revised) values. True point-in-time macro would need ALFRED vintages and a key (not implemented), so macro is shown as context and kept out of scores and backtests.

### GDELT DOC 2.0 (news and tone: `Gdelt`)
- **Endpoint:** `https://api.gdeltproject.org/api/v2/doc/doc?query=...&mode=artlist|timelinetone&format=json`
- **Fields:** article title, URL, domain, language, source country, first-seen time. Tone timeline (machine-scored).
- **Coverage:** worldwide online news, rolling window of roughly the last 3 months.
- **Limits:** the server message asks for no more than 1 request per 5 seconds. **Observed: HTTP 429 on every request from the development network on 2026-11-21, even when spaced out**, so the adapter could not be verified end to end. It fails gracefully (one attempt, no retries) and the UI says so.
- **Gaps:** company-name matching is noisy. Tone is a crude lexical measure and is not scored.

## Memecoins: chain selection

**Chosen chain: Solana.** Reasons from the probes:
- Market data (DexScreener), OHLCV (GeckoTerminal), contract and holder risk (RugCheck) and the on-chain mint account (Solana RPC: mint and freeze authority, supply) are all reachable free for Solana tokens (observed).
- A large share of recent memecoin launch activity happens on Solana launchpads (pump.fun and similar). RugCheck reports the launchpad when known.
- Ethereum or Base would be feasible with GoPlus plus Etherscan, but that needs keys for comparable depth.

**Coverage limitation, stated plainly:** only tokens with a DEX pair indexed by DexScreener or GeckoTerminal are visible. Free sources give **no historical liquidity, holder or contract snapshots**, and price history only for the **last 180 days**. Discovery lists show what is trending or promoted now, not a representative sample. Each token you open is saved to a local snapshot table (`python -m app.cli snapshot-memecoins ...` can be scheduled), so point-in-time history builds up from today. A survivorship-free historical universe (every launch, including rugs) needs an on-chain query source such as Dune or Flipside exported to `data/imports/memecoin_universe.csv`.

### DexScreener (`DexScreener`)
- **Endpoints:** `/tokens/v1/solana/{mints, comma-separated, up to 30}`, `/token-profiles/latest/v1`, `/token-boosts/latest/v1`.
- **Fields:** pair address, DEX, price (USD and native), liquidity (USD, base, quote), FDV, market cap, volume (m5/h1/h6/h24), buy and sell counts, price change, pair creation time, website and social links, active boosts.
- **Limits:** documented at about 300 requests/min for pair endpoints and about 60/min for profile and boost endpoints. Free, no key.
- **Gaps:** snapshot only. "Boosts" are **paid promotion** and are labeled that way. Liquidity is on-chain DEX liquidity only, with centralized-exchange books excluded.

### GeckoTerminal (`GeckoTerminal`)
- **Endpoints:** `/networks/solana/trending_pools`, `/new_pools`, `/tokens/{mint}/pools`, `/pools/{pool}/ohlcv/{minute|hour|day}`.
- **Fields:** pool reserve (USD), FDV, market cap, volume, transactions; OHLCV rows `[timestamp, open, high, low, close, volume_usd]`.
- **Limits (observed):** OHLCV older than 180 days is refused on the public API ("You can only access data from the past 180 days with Public API"), and HTTP 429 after a handful of rapid calls. The documented public limit is about 30 calls/min. The adapter spaces calls 2.5 s apart and caches responses.
- **Cost:** free public API; deeper history needs paid CoinGecko plans.

### RugCheck (`RugCheck`)
- **Endpoint:** `https://api.rugcheck.xyz/v1/tokens/{mint}/report` (public, observed).
- **Fields:** mint and freeze authority, top holders (percentage, insider flag), total holders, known accounts (AMMs and lockers), markets with LP locked percentage, risk list, rugged flag, creator and creator balance, launchpad, insider-network detection, transfer fee, metadata mutability.
- **Limits:** not documented publicly; spaced 0.6 s apart. Some other RugCheck endpoints require auth (not used).
- **Gaps:** a third-party heuristic service with no history. Its scores are shown as RugCheck's, not ours.

### Solana JSON-RPC (`SolanaRpc`)
- `getAccountInfo` (jsonParsed) on the mint gives authorities and supply, read directly from chain (primary source). `getTokenLargestAccounts` is implemented, but the public endpoint returned HTTP 429 for it (observed), so holders come from RugCheck unless you set a private RPC in `SOLANA_RPC_URL`.

### X API v2 (optional, paid: `XRecentSearch`)
- Recent search (last 7 days) returning `public_metrics` (likes, reposts, replies, impressions) and author follower counts **as of the request time**. Every post is stamped with `measured_at`, and the UI says when metrics were measured long after publication.
- **Cost:** paid developer access, and pricing changes often (check developer.x.com). **Untested**, because no token was available.
- Without it, import posts as CSV with columns
  `post_url,text,publisher,publisher_followers,publisher_created_at,published_at,likes,reposts,replies,views,measured_at,snapshot_source`
  into `data/imports/social/<mint>.csv`, or upload them on the token page.

## Economic news digest (`app/providers/news_rss.py`, `python -m app.newsbot`)
A freshness probe on 2026-11-23 at 15:18 UTC measured the age of each feed's newest item. All of these
feeds are free and need no key.

| Feed | Newest item | Items in last 24h | Used | Notes |
|---|---|---|---|---|
| CNBC Top News RSS | <1 min | 21 | yes | General news; filtered to economic headlines |
| MarketWatch Top Stories RSS | 3 min | 10 | yes | Dow Jones public feed |
| Google News RSS (Economy, Business topics; search) | 11 min | 150+ from ~100 outlets | yes | Topic items list up to 5 outlets per story (Google's clustering). **Undocumented**; may change without notice |
| Investing.com Economy RSS | 16 min | 10 | yes | May block cloud IP ranges (untested from GitHub Actions) |
| CNBC Economy RSS | 48 h | 0 | no | Too slow |
| Federal Reserve, BEA, BLS RSS | 66–74 h | 0 | no | Primary sources, but they only post on release days |
| GDELT DOC API | – | – | no | HTTP 429 |
| Yahoo Finance RSS | – | – | no | HTTP 404 |

Gaps: headlines only (no article text, so no fact-checking); outlet counts are capped by Google's
five-article clusters plus whatever the other feeds add; story grouping uses word overlap and can
split or merge stories; paywalled outlets appear but may not be readable.
