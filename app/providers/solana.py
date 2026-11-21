"""Solana memecoin data adapters (all free; see docs/DATA_PROVIDERS.md for limits).

- DexScreener: current pair data (price, liquidity, FDV, volume, txns, socials). No history.
- GeckoTerminal: pools + OHLCV. Public API: ~30 calls/min, OHLCV only for the past 180 days.
- RugCheck: contract/holder risk report (mint/freeze authority, top holders, LP lock, insiders).
- Solana JSON-RPC: on-chain mint account (authorities, supply) — primary source.
- X API v2 recent search: optional, paid; metrics are as of retrieval time.
"""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timezone

from ..net import FetchError, HttpClient, iso
from .prices import ProviderError

SOL_MINT = "So11111111111111111111111111111111111111112"
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}


def _meta(res) -> dict:
    return {"retrieved_at": iso(res.fetched_at), "status": res.status_label, "detail": res.error}


class DexScreener:
    name = "DexScreener API"

    def __init__(self, http: HttpClient):
        self.http = http

    def token_pairs(self, mint: str) -> tuple[list[dict], dict]:
        url = f"https://api.dexscreener.com/tokens/v1/solana/{mint}"
        try:
            res = self.http.get(url, ttl=120)
            data = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"DexScreener: {e}") from e
        pairs = data if isinstance(data, list) else data.get("pairs") or []
        return pairs, dict(_meta(res), url=f"https://dexscreener.com/solana/{mint}")

    def latest_profiles(self) -> tuple[list[dict], dict]:
        url = "https://api.dexscreener.com/token-profiles/latest/v1"
        try:
            res = self.http.get(url, ttl=300)
            data = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"DexScreener profiles: {e}") from e
        return [d for d in data if d.get("chainId") == "solana"], dict(_meta(res), url=url)

    def latest_boosts(self) -> tuple[list[dict], dict]:
        url = "https://api.dexscreener.com/token-boosts/latest/v1"
        try:
            res = self.http.get(url, ttl=300)
            data = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"DexScreener boosts: {e}") from e
        return [d for d in data if d.get("chainId") == "solana"], dict(_meta(res), url=url)


class GeckoTerminal:
    name = "GeckoTerminal public API"
    BASE = "https://api.geckoterminal.com/api/v2/networks/solana"

    def __init__(self, http: HttpClient):
        self.http = http

    def _get(self, path: str, ttl: float):
        try:
            res = self.http.get(self.BASE + path, ttl=ttl, headers={"Accept": "application/json;version=20230302"})
            return res.json(), res
        except (FetchError, ValueError) as e:
            raise ProviderError(f"GeckoTerminal: {e}") from e

    def trending(self) -> tuple[list[dict], dict]:
        data, res = self._get("/trending_pools?page=1", 300)
        return data.get("data", []), dict(_meta(res), url="https://www.geckoterminal.com/solana/pools")

    def new_pools(self, page: int = 1) -> tuple[list[dict], dict]:
        data, res = self._get(f"/new_pools?page={page}", 300)
        return data.get("data", []), dict(_meta(res), url="https://www.geckoterminal.com/solana/pools?sort=-pool_created_at")

    def ohlcv(self, pool: str, timeframe: str = "hour", limit: int = 500, before: int | None = None) -> tuple[list[list], dict]:
        """Rows [unix_ts, open, high, low, close, volume_usd], returned oldest-first."""
        q = f"/pools/{pool}/ohlcv/{timeframe}?limit={limit}&currency=usd&token=base"
        if before:
            q += f"&before_timestamp={before}"
        data, res = self._get(q, 900)
        rows = (((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        if not rows and data.get("errors"):
            raise ProviderError(f"GeckoTerminal OHLCV: {data['errors'][0].get('title')}")
        return sorted(rows, key=lambda r: r[0]), dict(_meta(res), url=f"https://www.geckoterminal.com/solana/pools/{pool}")


class RugCheck:
    name = "RugCheck.xyz API"

    def __init__(self, http: HttpClient):
        self.http = http

    def report(self, mint: str) -> tuple[dict, dict]:
        url = f"https://api.rugcheck.xyz/v1/tokens/{mint}/report"
        try:
            res = self.http.get(url, ttl=600)
            return res.json(), dict(_meta(res), url=f"https://rugcheck.xyz/tokens/{mint}")
        except (FetchError, ValueError) as e:
            raise ProviderError(f"RugCheck: {e}") from e


class SolanaRpc:
    name = "Solana JSON-RPC"

    def __init__(self, http: HttpClient, url: str):
        self.http, self.url = http, url

    def _call(self, method: str, params: list, ttl: float):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        # cache key without the RPC URL (custom RPC URLs often embed an API key)
        key = f"solana-rpc:{method}:{params!r}"
        try:
            res = self.http.get(self.url, ttl=ttl, post_json=body, cache_key=key)
            data = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"Solana RPC {method}: {e}") from e
        if "error" in data:
            raise ProviderError(f"Solana RPC {method}: {data['error'].get('message')}")
        return data["result"], res

    def mint_info(self, mint: str) -> tuple[dict, dict]:
        r, res = self._call("getAccountInfo", [mint, {"encoding": "jsonParsed"}], 600)
        v = (r or {}).get("value")
        if not v:
            raise ProviderError("Solana RPC: mint account not found")
        info = ((v.get("data") or {}).get("parsed") or {}).get("info") or {}
        return {"mint_authority": info.get("mintAuthority"), "freeze_authority": info.get("freezeAuthority"),
                "supply": info.get("supply"), "decimals": info.get("decimals"), "program": v.get("owner"),
                "slot": (r.get("context") or {}).get("slot")}, dict(_meta(res), url=f"https://solscan.io/token/{mint}")

    def largest_accounts(self, mint: str) -> tuple[list[dict], dict]:
        r, res = self._call("getTokenLargestAccounts", [mint], 600)
        return (r or {}).get("value", []), dict(_meta(res), url=f"https://solscan.io/token/{mint}#holders")


class XRecentSearch:
    """X API v2 recent search (paid access). Returns posts with public_metrics as of the request time."""
    name = "X API v2 recent search"

    def __init__(self, http: HttpClient, bearer: str):
        self.http, self.bearer = http, bearer

    def search(self, query: str, max_results: int = 25) -> tuple[list[dict], dict]:
        q = urllib.parse.quote(query + " -is:retweet")
        url = (f"https://api.x.com/2/tweets/search/recent?query={q}&max_results={max(10, min(100, max_results))}"
               "&tweet.fields=created_at,public_metrics,author_id&expansions=author_id"
               "&user.fields=username,public_metrics,created_at,verified")
        try:
            res = self.http.get(url, ttl=900, headers={"Authorization": f"Bearer {self.bearer}"}, cache_key="x:" + url)
            data = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"X API: {e}") from e
        users = {u["id"]: u for u in (data.get("includes") or {}).get("users", [])}
        measured = iso(res.fetched_at)
        posts = []
        for t in data.get("data", []):
            u = users.get(t.get("author_id"), {})
            pm, um = t.get("public_metrics", {}), u.get("public_metrics", {})
            posts.append({
                "post_url": f"https://x.com/{u.get('username', 'i')}/status/{t['id']}", "text": t.get("text"),
                "publisher": u.get("username"), "publisher_followers": um.get("followers_count"),
                "publisher_created_at": u.get("created_at"), "published_at": t.get("created_at"),
                "likes": pm.get("like_count"), "reposts": pm.get("retweet_count"), "replies": pm.get("reply_count"),
                "views": pm.get("impression_count"), "measured_at": measured, "snapshot_source": "X API (at retrieval)",
            })
        return posts, dict(_meta(res), url="https://x.com/search?q=" + q)


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))
