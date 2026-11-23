"""HTTP access with an on-disk cache, per-host throttling and honest staleness reporting.

Every response carries the time it was actually retrieved. When a live request fails and a cached
copy exists, the cached copy is returned *marked stale* together with the error, so the UI can show
a partial result instead of nothing — never silently pretending the old copy is fresh.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

GENERIC_UA = "ResearchDashboard/0.1 (personal read-only research tool)"

# Minimum seconds between requests to one host. Chosen below each provider's documented or
# observed limit (see docs/DATA_PROVIDERS.md).
HOST_INTERVALS = {
    "data.sec.gov": 0.15,
    "www.sec.gov": 0.15,
    "query1.finance.yahoo.com": 0.4,
    "query2.finance.yahoo.com": 0.4,
    "fred.stlouisfed.org": 0.3,
    "api.gdeltproject.org": 5.5,
    "api.dexscreener.com": 0.3,
    "api.geckoterminal.com": 2.5,
    "api.rugcheck.xyz": 0.6,
    "api.tiingo.com": 0.5,
    "api.x.com": 1.0,
    "news.google.com": 1.0,
    "www.cnbc.com": 0.5,
    "feeds.content.dowjones.io": 0.5,
    "www.investing.com": 0.5,
}


class FetchError(Exception):
    def __init__(self, message: str, url: str, status: int | None = None):
        super().__init__(message)
        self.url = url
        self.status = status


@dataclass
class FetchResult:
    url: str
    body: bytes
    fetched_at: datetime
    from_cache: bool
    stale: bool
    error: str | None = None

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    @property
    def status_label(self) -> str:
        if self.stale:
            return "stale"
        return "cached" if self.from_cache else "live"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


class Cache:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS http_cache (key TEXT PRIMARY KEY, url TEXT, fetched_at REAL, body BLOB)")
            c.execute("CREATE TABLE IF NOT EXISTS snapshots (kind TEXT, subject TEXT, taken_at REAL, body BLOB)")
            c.execute("CREATE INDEX IF NOT EXISTS snap_idx ON snapshots(kind, subject, taken_at)")

    def _conn(self):
        return sqlite3.connect(self.path, timeout=30)

    def get(self, key: str):
        with self._lock, self._conn() as c:
            row = c.execute("SELECT fetched_at, body FROM http_cache WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        return row[0], gzip.decompress(row[1])

    def put(self, key: str, url: str, body: bytes, fetched_at: float):
        with self._lock, self._conn() as c:
            c.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?)", (key, url, fetched_at, gzip.compress(body)))

    def add_snapshot(self, kind: str, subject: str, payload: dict):
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO snapshots VALUES (?,?,?,?)",
                      (kind, subject, time.time(), gzip.compress(json.dumps(payload).encode())))

    def snapshots(self, kind: str, subject: str | None = None, limit: int = 1000) -> list[dict]:
        q = "SELECT subject, taken_at, body FROM snapshots WHERE kind=?"
        args: list = [kind]
        if subject:
            q += " AND subject=?"
            args.append(subject)
        q += " ORDER BY taken_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._conn() as c:
            rows = c.execute(q, args).fetchall()
        return [{"subject": s, "taken_at": iso(datetime.fromtimestamp(t, timezone.utc)),
                 "data": json.loads(gzip.decompress(b))} for s, t, b in rows]

    def stats(self) -> dict:
        with self._lock, self._conn() as c:
            n = c.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
            s = c.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        return {"cached_responses": n, "snapshots": s}


class _HostThrottle:
    def __init__(self):
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self._host_locks: dict[str, threading.Lock] = {}

    def wait(self, host: str):
        with self._lock:
            hl = self._host_locks.setdefault(host, threading.Lock())
        with hl:
            interval = HOST_INTERVALS.get(host, 0.2)
            now = time.monotonic()
            nxt = self._next.get(host, 0.0)
            if nxt > now:
                time.sleep(nxt - now)
            self._next[host] = time.monotonic() + interval


class HttpClient:
    def __init__(self, cache: Cache, sec_user_agent: str = "", offline: bool = False):
        self.cache = cache
        self.sec_user_agent = sec_user_agent
        self.offline = offline
        self._throttle = _HostThrottle()

    def _ua(self, host: str) -> str:
        if host.endswith("sec.gov"):
            return self.sec_user_agent or GENERIC_UA
        return GENERIC_UA

    def get(self, url: str, *, ttl: float, headers: dict | None = None, post_json: dict | None = None,
            cache_key: str | None = None, allow_stale: bool = True, timeout: float = 25.0,
            retries: int = 2) -> FetchResult:
        """Fetch `url`, using the cache when younger than `ttl` seconds.

        `cache_key` must be supplied when the URL alone does not identify the response (POST bodies)
        and is used to keep secrets (auth headers) out of the cache key.
        """
        key = cache_key or url
        if post_json is not None and cache_key is None:
            key = url + "#" + hashlib.sha256(json.dumps(post_json, sort_keys=True).encode()).hexdigest()
        cached = self.cache.get(key)
        now = time.time()
        if cached and now - cached[0] < ttl:
            return FetchResult(url, cached[1], datetime.fromtimestamp(cached[0], timezone.utc), True, False)
        if self.offline:
            if cached:
                return FetchResult(url, cached[1], datetime.fromtimestamp(cached[0], timezone.utc), True, True,
                                   "offline mode: network disabled, showing cached copy")
            raise FetchError("offline mode: network disabled and nothing cached", url)

        host = urllib.parse.urlparse(url).hostname or ""
        hdrs = {"User-Agent": self._ua(host), "Accept": "application/json, text/csv, */*",
                "Accept-Encoding": "gzip"}
        hdrs.update(headers or {})
        data = None
        if post_json is not None:
            data = json.dumps(post_json).encode()
            hdrs["Content-Type"] = "application/json"

        last_err: str = ""
        status: int | None = None
        for attempt in range(retries + 1):
            self._throttle.wait(host)
            try:
                req = urllib.request.Request(url, data=data, headers=hdrs)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                self.cache.put(key, url, body, time.time())
                return FetchResult(url, body, utcnow(), False, False)
            except urllib.error.HTTPError as e:
                status = e.code
                snippet = ""
                try:
                    snippet = e.read()[:200].decode("utf-8", "replace")
                except Exception:
                    pass
                last_err = f"HTTP {e.code} from {host}" + (f": {snippet}" if snippet else "")
                if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(2.0 * (attempt + 1) + (3 if e.code == 429 else 0))
                    continue
                break
            except Exception as e:  # network error, timeout, TLS
                last_err = f"{type(e).__name__}: {e}"
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break

        if cached and allow_stale:
            return FetchResult(url, cached[1], datetime.fromtimestamp(cached[0], timezone.utc), True, True,
                               f"live request failed ({last_err}); showing cached copy")
        raise FetchError(last_err or "request failed", url, status)
