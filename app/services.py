"""Wires settings, cache and provider adapters together. Swap providers here or via environment."""
from __future__ import annotations

import hashlib
import json
import random
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .backtest import workflows as W
from .config import Settings
from .memecoins.research import MemecoinResearch
from .net import Cache, HttpClient, iso
from .providers.macro_news import Fred, Gdelt, macro_snapshot
from .providers.prices import CsvPriceProvider, ProviderError, SamplePriceProvider, make_price_provider
from .providers.sec_edgar import SecEdgar
from .providers.solana import DexScreener, GeckoTerminal, RugCheck, SolanaRpc, XRecentSearch
from .stocks.research import StockResearch


class Services:
    def __init__(self, settings: Settings):
        self.s = settings
        self.cache = Cache(settings.cache_dir / "cache.sqlite")
        self.http = HttpClient(self.cache, settings.sec_user_agent, settings.offline)
        self.sec = SecEdgar(self.http)
        self.fred = Fred(self.http)
        self.gdelt = Gdelt(self.http) if settings.enable_gdelt else None
        self.csv_prices = CsvPriceProvider(settings.imports_dir / "prices")
        self.price_provider_error = None
        try:
            self.prices = make_price_provider(settings, self.http)
        except ProviderError as e:  # e.g. tiingo selected without key -> fall back, but say so
            self.price_provider_error = str(e)
            from .providers.prices import YahooChartProvider
            self.prices = YahooChartProvider(self.http)
        self.dex, self.gt, self.rug = DexScreener(self.http), GeckoTerminal(self.http), RugCheck(self.http)
        self.rpc = SolanaRpc(self.http, settings.solana_rpc_url)
        self.x = XRecentSearch(self.http, settings.x_bearer_token) if settings.x_bearer_token else None
        self.jobs = JobManager()

    # ---- factories ---------------------------------------------------------------------
    def stock_research(self, mode: str) -> StockResearch:
        if mode == "sample":
            return StockResearch.sample()
        return StockResearch(_FallbackPrices(self.prices, self.csv_prices), self.sec, self.gdelt, "live")

    def meme_research(self, mode: str) -> MemecoinResearch:
        sd = self.s.imports_dir / "social"
        if mode == "sample":
            return MemecoinResearch(None, None, None, None, None, sd, None, data_mode="sample")
        return MemecoinResearch(self.dex, self.gt, self.rug, self.rpc, self.x, sd, self.cache, "live")

    def macro(self) -> dict:
        return macro_snapshot(self.fred)

    def status(self) -> dict:
        return {
            "price_provider": getattr(self.prices, "name", "?"), "price_provider_error": self.price_provider_error,
            "keys": self.s.key_status(), "offline": self.s.offline, "gdelt_enabled": bool(self.gdelt),
            "watchlist": self.s.watchlist, "cache": self.cache.stats(),
            "csv_price_imports": self.csv_prices.available(),
            "warnings": ([] if self.s.sec_user_agent else
                         ["SEC_USER_AGENT is not set. SEC asks automated clients to identify themselves with a contact email; "
                          "some SEC endpoints (ticker list) reject requests without it, so fundamentals may fail."])
                        + ([self.price_provider_error] if self.price_provider_error else []),
            "server_time": iso(datetime.now(timezone.utc)),
        }

    # ---- backtests ---------------------------------------------------------------------
    def stock_backtest(self, job, params: dict) -> dict:
        mode = params.get("mode", "live")
        horizon = params.get("horizon", "short")
        if mode == "sample":
            sp = SamplePriceProvider()
            loader, symbols, bench, src = sp.daily, [s for s in sp.SYMBOLS if s != "DEMOSPY"], "DEMOSPY", "sample (synthetic)"
            pname = sp.name
        else:
            fp = _FallbackPrices(self.prices, self.csv_prices)
            loader, pname = fp.daily, fp.name
            symbols = [s.strip().upper() for s in (params.get("symbols") or self.s.watchlist) if s.strip()]
            bench = "SPY"
            src = params.get("universe_source") or ("csv" if params.get("symbols_from_csv") else "watchlist")
        res = W.run_stock_backtest(loader, symbols, bench, self.s.runs_dir, horizon=horizon, universe_source=src,
                                   sec=self.sec if mode != "sample" else None,
                                   include_fundamentals=bool(params.get("include_fundamentals")) and mode != "sample",
                                   progress=job.progress, provider_name=pname)
        res["data_mode"] = mode
        return self._save(res, f"stocks_{horizon}_{mode}")

    def memecoin_backtest(self, job, params: dict) -> dict:
        mode = params.get("mode", "live")
        if mode == "sample":
            uni = [{"pool_address": f"SAMPLEPOOL{i:02d}", "symbol": f"DEMO{i:02d}"} for i in range(30)]
            res = W.run_memecoin_backtest(_sample_token_bars, uni, _sample_token_bars("SOLBENCH"), self.s.runs_dir,
                                          universe_source="sample (synthetic, includes dead tokens)", progress=job.progress)
            res["data_mode"] = "sample"
            return self._save(res, "memecoins_sample")
        csv_path = self.s.imports_dir / "memecoin_universe.csv"
        if params.get("universe") == "csv":
            if not csv_path.exists():
                return {"status": "error", "error": f"{csv_path.name} not found in data/imports (columns: mint,pool_address,symbol,created_at,status,source)"}
            uni, src = W.load_memecoin_universe_csv(csv_path), "csv"
        else:
            d = self.meme_research("live").discover(limit=int(params.get("limit", 25)))
            uni = []
            for t in d["tokens"]:
                try:
                    pairs, _ = self.dex.token_pairs(t["mint"])
                except ProviderError:
                    continue
                from .memecoins.analysis import pick_main_pair
                mp = pick_main_pair(pairs)
                if mp:
                    uni.append({"pool_address": mp["pairAddress"], "symbol": t["symbol"], "mint": t["mint"]})
            src = "discovery"

        def fetch(pool):
            rows, _ = self.gt.ohlcv(pool, "day", 180)
            return rows
        bench_rows = None
        try:
            pools, _ = self.gt._get("/tokens/So11111111111111111111111111111111111111112/pools?page=1", 86400)
            if pools.get("data"):
                bench_rows = fetch(pools["data"][0]["attributes"]["address"])
        except ProviderError:
            pass
        res = W.run_memecoin_backtest(fetch, uni, bench_rows, self.s.runs_dir, universe_source=src, progress=job.progress)
        res["data_mode"] = "live"
        return self._save(res, f"memecoins_{src}")

    def _save(self, res: dict, tag: str) -> dict:
        if res.get("status") == "ok":
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            path = self.s.runs_dir / f"{ts}_{tag}.json"
            path.write_text(json.dumps(res, default=str), encoding="utf-8")
            res["saved_as"] = f"data/backtests/{path.name}"
        return res

    def backtest_history(self) -> dict:
        files = sorted(self.s.runs_dir.glob("*.json"), reverse=True)[:30]
        runs = []
        for f in files:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                t = (d.get("periods", {}).get("test", {}).get("strategy", {}).get("metrics") or {})
                runs.append({"file": f.name, "kind": d.get("kind"), "horizon": d.get("horizon"), "data_mode": d.get("data_mode"),
                             "generated_at": d.get("generated_at"), "loaded": (d.get("universe") or {}).get("loaded"),
                             "test_total_return": t.get("total_return"), "survivorship_biased": (d.get("survivorship") or {}).get("survivorship_biased")})
            except (ValueError, OSError):
                continue
        log = self.s.runs_dir / "test_runs.jsonl"
        test_log = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()] if log.exists() else []
        return {"runs": runs, "test_period_log": test_log[-50:]}

    def load_backtest(self, name: str) -> dict:
        p = (self.s.runs_dir / Path(name).name)
        if not p.exists() or p.suffix != ".json":
            raise FileNotFoundError(name)
        return json.loads(p.read_text(encoding="utf-8"))


class _FallbackPrices:
    """Primary provider, falling back to a user CSV (e.g. for delisted tickers the primary lacks)."""

    def __init__(self, primary, csvp: CsvPriceProvider):
        self.primary, self.csvp = primary, csvp
        self.name = getattr(primary, "name", "prices") + " (CSV import fallback)"

    def daily(self, symbol: str):
        if symbol.upper() in self.csvp.available():
            return self.csvp.daily(symbol)
        return self.primary.daily(symbol)


def _sample_token_bars(pool: str) -> list[list]:
    """SYNTHETIC daily token bars: most tokens decay, some spike, some stop trading (dead)."""
    rng = random.Random(int(hashlib.sha256(pool.encode()).hexdigest()[:8], 16))
    t0 = 1_750_000_000 - (1_750_000_000 % 86400)
    start = rng.randint(0, 90) if pool != "SOLBENCH" else 0
    life = rng.randint(10, 180 - start) if rng.random() < 0.45 and pool != "SOLBENCH" else 180 - start
    p, vol = rng.uniform(1e-5, 1e-2), rng.uniform(2e4, 2e6)
    rows = []
    for i in range(start, start + life):
        o = p
        drift = -0.045 if pool != "SOLBENCH" else 0.001
        shock = rng.gauss(drift, 0.15 if pool != "SOLBENCH" else 0.04)
        if rng.random() < 0.01 and pool != "SOLBENCH":
            shock += rng.uniform(0.3, 1.2)
        p = max(1e-9, p * (2.718281828 ** shock))
        vol = max(100.0, vol * (2.718281828 ** rng.gauss(-0.02, 0.4)))
        rows.append([t0 + i * 86400, o, max(o, p), min(o, p), p, vol])
    return rows


class Job:
    def __init__(self, kind: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.status = "running"
        self.done = 0
        self.total = 0
        self.message = "starting"
        self.result = None
        self.error = None
        self.started_at = iso(datetime.now(timezone.utc))
        self.partial: list = []

    def progress(self, done: int, total: int, message: str = ""):
        self.done, self.total, self.message = done, total, message

    def to_json(self, include_result: bool = True) -> dict:
        d = {"id": self.id, "kind": self.kind, "status": self.status, "done": self.done, "total": self.total,
             "message": self.message, "error": self.error, "started_at": self.started_at}
        if include_result:
            d["result"] = self.result
        return d


class JobManager:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, fn) -> Job:
        job = Job(kind)
        with self._lock:
            self.jobs[job.id] = job
            if len(self.jobs) > 50:
                for k in list(self.jobs)[:-50]:
                    del self.jobs[k]

        def target():
            try:
                job.result = fn(job)
                job.status = "done" if (job.result or {}).get("status") != "error" else "error"
                if job.status == "error":
                    job.error = job.result.get("error")
            except Exception as e:
                job.status, job.error = "error", f"{type(e).__name__}: {e}"
                traceback.print_exc()
        threading.Thread(target=target, daemon=True).start()
        return job

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)
