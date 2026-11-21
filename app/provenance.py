"""Source tracking: every number shown in the UI points back to a source entry with a timestamp.

Status vocabulary (shown verbatim in the UI):
  live         fetched from the provider during this request
  cached       served from the local cache, still within its freshness window
  stale        provider failed or data is older than its freshness window; shown anyway, flagged
  import       loaded from a user-supplied CSV file
  sample       synthetic demo data — never market data
  estimated    derived by this tool from other values (formula shown)
  missing      provider responded but the field was absent
  unavailable  no configured provider can supply this
  error        the request failed and nothing could be shown
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timezone

from .net import FetchResult, iso, utcnow

STATUSES = {"live", "cached", "stale", "import", "sample", "estimated", "missing", "unavailable", "error"}


class SourceLog:
    def __init__(self):
        self._items: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _add(self, sid: str, entry: dict) -> str:
        with self._lock:
            self._items[sid] = entry
        return sid

    def fetched(self, sid: str, name: str, result: FetchResult, public_url: str | None = None,
                data_as_of: str | None = None) -> str:
        return self._add(sid, {
            "id": sid, "name": name, "url": public_url or result.url, "retrieved_at": iso(result.fetched_at),
            "status": result.status_label, "data_as_of": data_as_of, "detail": result.error,
        })

    def error(self, sid: str, name: str, url: str | None, message: str) -> str:
        return self._add(sid, {"id": sid, "name": name, "url": url, "retrieved_at": iso(utcnow()),
                               "status": "error", "data_as_of": None, "detail": message})

    def unavailable(self, sid: str, name: str, reason: str, url: str | None = None) -> str:
        return self._add(sid, {"id": sid, "name": name, "url": url, "retrieved_at": None,
                               "status": "unavailable", "data_as_of": None, "detail": reason})

    def static(self, sid: str, name: str, status: str, url: str | None = None, retrieved_at: str | None = None,
               data_as_of: str | None = None, detail: str | None = None) -> str:
        assert status in STATUSES, status
        return self._add(sid, {"id": sid, "name": name, "url": url, "retrieved_at": retrieved_at,
                               "status": status, "data_as_of": data_as_of, "detail": detail})

    def mark_stale(self, sid: str, why: str):
        with self._lock:
            if sid in self._items and self._items[sid]["status"] in ("live", "cached"):
                self._items[sid]["status"] = "stale"
                self._items[sid]["detail"] = why

    def merge(self, other: "SourceLog"):
        with self._lock:
            self._items.update(other._items)

    def to_list(self) -> list[dict]:
        with self._lock:
            return list(self._items.values())

    def get(self, sid: str) -> dict | None:
        return self._items.get(sid)


def days_old(d: str | date | None, today: date | None = None) -> int | None:
    if not d:
        return None
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    today = today or datetime.now(timezone.utc).date()
    return (today - d).days


def price_freshness(last_bar_date: str | None, today: date | None = None) -> tuple[str, str | None]:
    """Daily bars are 'stale' if the last bar is more than 4 calendar days old (covers weekends/holidays)."""
    age = days_old(last_bar_date, today)
    if age is None:
        return "missing", "no price bars"
    if age > 4:
        return "stale", f"last daily bar is {age} days old ({last_bar_date})"
    return "ok", None
