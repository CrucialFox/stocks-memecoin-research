"""Memecoin (Solana) research orchestration with partial-failure handling and sample mode."""
from __future__ import annotations

import hashlib
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from ..net import Cache, iso
from ..providers.prices import ProviderError
from ..providers.solana import STABLES, SOL_MINT, DexScreener, GeckoTerminal, RugCheck, SolanaRpc, XRecentSearch
from ..provenance import SourceLog
from . import analysis as an

MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
DISCLAIMER = ("Memecoins are extremely high risk; most lose nearly all value and many are designed to extract money from buyers. "
              "This is a read-only research view, not a recommendation. No trades are placed.")


class MemecoinResearch:
    def __init__(self, dex: DexScreener | None, gt: GeckoTerminal | None, rug: RugCheck | None, rpc: SolanaRpc | None,
                 x: XRecentSearch | None, social_dir: Path, cache: Cache | None, data_mode: str = "live"):
        self.dex, self.gt, self.rug, self.rpc, self.x = dex, gt, rug, rpc, x
        self.social_dir = social_dir
        self.cache = cache
        self.data_mode = data_mode
        social_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------------------------
    def discover(self, limit: int = 30) -> dict:
        if self.data_mode == "sample":
            rows = [self._quick_row(m, _sample_pairs(m), "sample list") for m in SAMPLE_MINTS]
            return {"data_mode": "sample", "tokens": rows, "sources": [{"id": "sample", "name": "SAMPLE tokens (synthetic)", "status": "sample"}],
                    "disclaimer": DISCLAIMER}
        log = SourceLog()
        cands: dict[str, set] = {}
        try:
            pools, meta = self.gt.trending()
            log.static("gt_trending", "GeckoTerminal trending pools (Solana)", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
            for p in pools:
                base = ((p.get("relationships") or {}).get("base_token") or {}).get("data", {}).get("id", "")
                mint = base.split("_", 1)[-1]
                if mint and mint not in STABLES and mint != SOL_MINT:
                    cands.setdefault(mint, set()).add("GeckoTerminal trending")
        except ProviderError as e:
            log.error("gt_trending", "GeckoTerminal trending pools", None, str(e))
        try:
            profs, meta = self.dex.latest_profiles()
            log.static("dex_profiles", "DexScreener latest token profiles", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
            for p in profs:
                cands.setdefault(p["tokenAddress"], set()).add("DexScreener new profile")
        except ProviderError as e:
            log.error("dex_profiles", "DexScreener latest token profiles", None, str(e))
        try:
            boosts, meta = self.dex.latest_boosts()
            log.static("dex_boosts", "DexScreener boosted tokens (PAID promotion)", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
            for b in boosts:
                cands.setdefault(b["tokenAddress"], set()).add("DexScreener boost (paid promotion)")
        except ProviderError as e:
            log.error("dex_boosts", "DexScreener boosts", None, str(e))
        mints = list(cands)[: limit]
        rows = []
        # DexScreener tokens endpoint accepts up to 30 comma-separated addresses
        for i in range(0, len(mints), 30):
            chunk = mints[i:i + 30]
            try:
                pairs, meta = self.dex.token_pairs(",".join(chunk))
                log.static(f"dex_pairs_{i}", "DexScreener token pairs (batch)", meta["status"], "https://dexscreener.com/solana", meta["retrieved_at"])
            except ProviderError as e:
                log.error(f"dex_pairs_{i}", "DexScreener token pairs", None, str(e))
                continue
            by_mint: dict[str, list] = {}
            for p in pairs:
                by_mint.setdefault((p.get("baseToken") or {}).get("address"), []).append(p)
            for m in chunk:
                if by_mint.get(m):
                    rows.append(self._quick_row(m, by_mint[m], ", ".join(sorted(cands[m]))))
        rows.sort(key=lambda r: -(r["prelim_score"] or 0))
        return {"data_mode": "live", "tokens": rows, "sources": log.to_list(), "disclaimer": DISCLAIMER,
                "note": "Discovery lists are what these sites surface right now (trending, newly profiled, PAID boosts). They are not a "
                        "representative or survivorship-free sample. Preliminary scores lack contract/holder data until you open a token."}

    def _quick_row(self, mint: str, pairs: list[dict], found_via: str) -> dict:
        mk = an.market_summary(pairs)
        er = an.exit_risk(mk, {"flags": [], "markets": []})
        fs = an.meme_factors(mk, {"status": "missing", "flags": []}, {"status": "missing"}, None)
        sc = an.meme_score(fs, er["level"], self.data_mode)
        base = mk.get("base") or {}
        return {"mint": mint, "symbol": base.get("symbol"), "name": base.get("name"), "found_via": found_via,
                "price_usd": mk.get("price_usd"), "liquidity_usd": mk.get("liquidity_usd"), "market_cap": mk.get("market_cap"),
                "volume_24h": (mk.get("volume") or {}).get("h24"), "change_24h": (mk.get("price_change") or {}).get("h24"),
                "age_hours": mk.get("age_hours"), "exit_risk": er["level"], "sell_impact_1k": mk.get("sell_impact_1k"),
                "prelim_score": sc["score"], "coverage": sc["coverage"], "bot_signals": len(an.onchain_bot_signals(mk, None))}

    # ------------------------------------------------------------------------------------
    def analyze(self, mint: str, include_x: bool = False) -> dict:
        mint = mint.strip()
        if self.data_mode == "sample":
            return self._analyze_sample(mint)
        if not MINT_RE.match(mint):
            return {"status": "error", "error": "Not a valid Solana mint address (base58, 32-44 chars).", "mint": mint}
        log = SourceLog()
        warnings: list[str] = []
        pairs, rug, mint_info, bars = [], None, None, []
        try:
            pairs, meta = self.dex.token_pairs(mint)
            log.static("dex", "DexScreener token pairs", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
        except ProviderError as e:
            log.error("dex", "DexScreener token pairs", None, str(e))
            warnings.append("Market data (DexScreener) unavailable.")
        try:
            rug, meta = self.rug.report(mint)
            log.static("rugcheck", "RugCheck token report", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
        except ProviderError as e:
            log.error("rugcheck", "RugCheck token report", None, str(e))
            warnings.append("Contract/holder report (RugCheck) unavailable.")
        try:
            mint_info, meta = self.rpc.mint_info(mint)
            log.static("rpc", "Solana mint account (on-chain)", meta["status"], meta["url"], meta["retrieved_at"],
                       data_as_of=f"slot {mint_info.get('slot')}", detail=meta.get("detail"))
        except ProviderError as e:
            log.error("rpc", "Solana mint account (on-chain)", None, str(e))
        mk = an.market_summary(pairs) if pairs else {"status": "missing"}
        if mk.get("status") == "ok" and self.gt:
            try:
                bars, meta = self.gt.ohlcv(mk["pair_address"], "hour", 720)
                log.static("ohlcv", "GeckoTerminal hourly OHLCV (main pool)", meta["status"], meta["url"], meta["retrieved_at"],
                           data_as_of=iso(datetime.fromtimestamp(bars[-1][0], timezone.utc)) if bars else None, detail=meta.get("detail"))
            except ProviderError as e:
                log.error("ohlcv", "GeckoTerminal OHLCV", None, str(e))
                warnings.append("Price history unavailable (GeckoTerminal rate limit or pool not indexed).")
        social = self._social(mint, mk, log, include_x)
        if social.get("posts"):
            social["lead_lag"] = an.lead_lag(social["posts"], bars)
        rep = self._assemble(mint, mk, rug, mint_info, bars, social, warnings)
        rep["sources"] = log.to_list()
        if self.cache and mk.get("status") == "ok":
            # build your own point-in-time history going forward (see docs: snapshot recorder)
            self.cache.add_snapshot("memecoin", mint, {"market": {k: mk.get(k) for k in ("price_usd", "liquidity_usd", "market_cap", "fdv", "txns_24h", "volume")},
                                                        "holders": {k: rep["holders"].get(k) for k in ("total_holders", "top10_pct_ex_pools")},
                                                        "contract_flags": [f["text"] for f in rep["contract"].get("flags", [])]})
        return rep

    def _assemble(self, mint, mk, rug, mint_info, bars, social, warnings) -> dict:
        contract = an.contract_summary(rug, mint_info)
        holders = an.holder_summary(rug)
        er = an.exit_risk(mk, contract) if mk.get("status") == "ok" else {"level": "high", "reasons": ["No market data: exit conditions unknown."]}
        fs = an.meme_factors(mk, contract, holders, social)
        sc = an.meme_score(fs, er["level"], self.data_mode)
        base = mk.get("base") or {}
        catalysts = []
        if mk.get("pair_created_at"):
            catalysts.append({"date": mk["pair_created_at"], "event": "Main pair created", "source": "DexScreener"})
        if mk.get("boosts_active"):
            catalysts.append({"date": None, "event": f"{mk['boosts_active']} active DexScreener boost(s) — PAID promotion, not organic interest", "source": "DexScreener"})
        if rug and rug.get("detectedAt"):
            catalysts.append({"date": rug["detectedAt"], "event": "First detected by RugCheck", "source": "RugCheck"})
        return {
            "status": "ok" if not warnings else "partial", "mint": mint, "symbol": base.get("symbol"), "name": base.get("name"),
            "data_mode": self.data_mode, "disclaimer": DISCLAIMER, "warnings": warnings,
            "market": mk, "contract": contract, "holders": holders, "exit_risk": er,
            "bot_signals": an.onchain_bot_signals(mk, rug), "factors": fs, "score": sc, "social": social,
            "catalysts": catalysts,
            "chart": {"t": [b[0] for b in bars], "close": [b[4] for b in bars], "volume": [b[5] for b in bars]},
            "invalidation": ["Liquidity drops below $50k or LP becomes unlocked.", "Mint or freeze authority is (re)enabled.",
                             "Top-10 non-pool holders increase share sharply (accumulation by few wallets) or creator sells.",
                             "Social activity is dominated by flagged/bot-like accounts."],
            "horizon": "Speculative, short term (days to weeks). Re-check before every decision; conditions change by the hour.",
            "unavailable": ["Historical liquidity and holder snapshots (not offered free; this tool records snapshots each time you open a token)",
                            "Historical-at-publication social metrics (needs archived snapshots)"]
                           + ([] if self.x else ["Live X/Twitter posts (X API is paid; set X_BEARER_TOKEN or import a CSV)"]),
        }

    def _social(self, mint: str, mk: dict, log: SourceLog, include_x: bool) -> dict:
        posts = []
        path = self.social_dir / f"{mint}.csv"
        if path.exists():
            posts = an.parse_social_csv(path.read_text(encoding="utf-8-sig"))
            log.static("social_csv", f"Imported social posts ({path.name})", "import",
                       retrieved_at=iso(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)),
                       detail="User-supplied; engagement values are as of each row's measured_at.")
        if include_x and self.x:
            sym = ((mk.get("base") or {}).get("symbol") or "")
            q = f"({mint}" + (f" OR ${sym}" if sym and len(sym) >= 3 else "") + ")"
            try:
                xp, meta = self.x.search(q)
                log.static("x", "X API v2 recent search", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
                posts += xp
            except ProviderError as e:
                log.error("x", "X API v2 recent search", None, str(e))
        elif not self.x:
            log.unavailable("x", "X / Twitter posts", "X API requires paid access; set X_BEARER_TOKEN, or import posts as CSV.")
        return {"posts": an.annotate_posts(posts), "csv_path": f"data/imports/social/{mint}.csv",
                "csv_columns": an.SOCIAL_COLUMNS}

    def save_social_csv(self, mint: str, text: str) -> int:
        rows = an.parse_social_csv(text)
        if not MINT_RE.match(mint) and not mint.startswith("DEMO"):
            raise ValueError("invalid mint")
        (self.social_dir / f"{mint}.csv").write_text(text, encoding="utf-8")
        return len(rows)

    def snapshot(self, mints: list[str]) -> list[dict]:
        """Record current market/holder/contract state for each mint (schedule this to build PIT history)."""
        out = []
        for m in mints:
            r = self.analyze(m)
            out.append({"mint": m, "status": r.get("status"), "taken_at": iso(datetime.now(timezone.utc))})
            time.sleep(1)
        return out

    # ------------------------------------------------------------------------------------
    def _analyze_sample(self, mint: str) -> dict:
        if mint not in SAMPLE_MINTS:
            return {"status": "error", "error": "Sample mode serves DEMOCOIN* tokens only.", "mint": mint}
        rng = random.Random(int(hashlib.sha256(mint.encode()).hexdigest()[:8], 16))
        pairs = _sample_pairs(mint)
        rug = {"topHolders": [{"address": f"H{i}", "owner": f"O{i}", "pct": p, "insider": i == 1}
                              for i, p in enumerate(sorted([rng.uniform(0.5, 18) for _ in range(12)], reverse=True))],
               "knownAccounts": {"O0": {"name": "Sample AMM pool", "type": "AMM"}}, "totalHolders": rng.randint(150, 40000),
               "mintAuthority": "SampleMintAuth" if mint.endswith("3") else None, "freezeAuthority": "SampleFreeze" if mint.endswith("4") else None,
               "rugged": mint.endswith("5"), "tokenMeta": {"mutable": rng.random() < 0.5},
               "markets": [{"marketType": "pump_amm", "lp": {"lpLockedPct": rng.choice([100, 100, 30]), "quoteUSD": 1, "baseUSD": 1}}],
               "risks": [], "score_normalised": rng.randint(1, 80)}
        t0 = 1_760_000_000
        p = rng.uniform(0.0001, 0.01)
        bars = []
        for i in range(24 * 60):
            o = p
            p *= 1 + rng.gauss(0.0005, 0.04)
            bars.append([t0 + i * 3600, o, max(o, p), min(o, p), p, rng.uniform(1e3, 5e5)])
        posts = [{"post_url": f"https://example.invalid/sample/{i}", "text": "DEMOCOIN to the moon 100x" if i % 3 == 0 else f"sample post {i}",
                  "publisher": f"sample_user_{i % 7}", "publisher_followers": rng.randint(10, 50000),
                  "published_at": iso(datetime.fromtimestamp(t0 + rng.randint(30, 55) * 86400, timezone.utc)),
                  "likes": rng.randint(0, 900), "reposts": rng.randint(0, 200), "replies": rng.randint(0, 80), "views": None,
                  "measured_at": iso(datetime.fromtimestamp(t0 + 60 * 86400, timezone.utc)), "snapshot_source": "SAMPLE (synthetic)"}
                 for i in range(12)]
        social = {"posts": an.annotate_posts(posts), "csv_path": None, "csv_columns": an.SOCIAL_COLUMNS}
        social["lead_lag"] = an.lead_lag(social["posts"], bars)
        mk = an.market_summary(pairs)
        rep = self._assemble(mint, mk, rug, None, bars, social, [])
        rep["sources"] = [{"id": "sample", "name": "SAMPLE (synthetic) memecoin data", "status": "sample", "url": None,
                           "retrieved_at": None, "detail": "Generated locally. Not market data."}]
        return rep


SAMPLE_MINTS = [f"DEMOCOIN{i}" for i in range(1, 9)]


def _sample_pairs(mint: str) -> list[dict]:
    rng = random.Random(int(hashlib.sha256(("p" + mint).encode()).hexdigest()[:8], 16))
    liq = 10 ** rng.uniform(3.3, 6.3)
    mcap = liq * rng.uniform(3, 80)
    buys, sells = rng.randint(50, 20000), rng.randint(50, 20000)
    return [{"chainId": "solana", "dexId": "sample", "url": None, "pairAddress": "SAMPLEPAIR" + mint[-1],
             "baseToken": {"address": mint, "symbol": mint.replace("DEMOCOIN", "DEMO"), "name": f"Demo coin {mint[-1]} (SAMPLE)"},
             "quoteToken": {"symbol": "SOL"}, "priceUsd": str(rng.uniform(0.0001, 0.05)), "liquidity": {"usd": liq},
             "marketCap": mcap, "fdv": mcap, "volume": {"h24": liq * rng.uniform(0.05, 15), "h6": 0, "h1": 0},
             "txns": {"h24": {"buys": buys, "sells": sells}}, "priceChange": {"h24": rng.uniform(-60, 150), "h1": rng.uniform(-10, 10)},
             "pairCreatedAt": int((time.time() - rng.uniform(2, 2000) * 3600) * 1000),
             "info": {"socials": [{"type": "twitter", "url": "https://example.invalid"}] if rng.random() < 0.7 else [], "websites": []}}]
