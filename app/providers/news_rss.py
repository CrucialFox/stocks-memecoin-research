"""Free economic-news feeds (RSS, no keys).

Chosen by a freshness probe on 2026-11-23 (newest item age at fetch time): CNBC Top News <1 min,
MarketWatch 3 min, Google News 11 min (and the widest reach, ~100 outlets per day), Investing.com
16 min. Primary sources (Fed, BLS, BEA) only publish on release days and GDELT rate-limited us, so
they are not used here. Google News RSS is free but undocumented and may change without notice.

Google News topic feeds carry Google's own story clusters: each item's description lists up to five
outlets covering the same story. Those clusters are kept as `related` articles.
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from ..net import FetchError, HttpClient, utcnow

GOOGLE = "https://news.google.com/rss"
GN_PARAMS = "hl=en-US&gl=US&ceid=US:en"
BROWSER_UA = "Mozilla/5.0 (compatible; ResearchDashboard/0.1; personal news digest)"


@dataclass(frozen=True)
class Feed:
    key: str
    name: str
    url: str
    kind: str            # google_topic | google_search | rss
    econ_only: bool      # every item is economic by construction (skip the keyword filter)
    outlet: str = ""     # fixed outlet name for single-publisher feeds


FEEDS: tuple[Feed, ...] = (
    Feed("gn_economy", "Google News: Economy",
         f"{GOOGLE}/topics/CAAqIggKIhxDQkFTRHdvSkwyMHZNR2RtY0hNekVnSmxiaWdBUAE?{GN_PARAMS}", "google_topic", True),
    Feed("gn_business", "Google News: Business",
         f"{GOOGLE}/headlines/section/topic/BUSINESS?{GN_PARAMS}", "google_topic", False),
    Feed("gn_search", "Google News: economy search",
         f"{GOOGLE}/search?q=economy+OR+inflation+OR+%22Federal+Reserve%22+OR+%22interest+rates%22+when:1d&{GN_PARAMS}",
         "google_search", False),
    Feed("cnbc", "CNBC Top News", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "rss", False, "CNBC"),
    Feed("marketwatch", "MarketWatch Top Stories", "https://feeds.content.dowjones.io/public/rss/mw_topstories",
         "rss", False, "MarketWatch"),
    Feed("investing", "Investing.com Economy", "https://www.investing.com/rss/news_14.rss", "rss", True, "Investing.com"),
)


@dataclass
class Article:
    title: str
    outlet: str
    link: str


@dataclass
class FeedItem:
    feed: str
    position: int                 # 0 = first item in the feed (Google orders topic feeds by prominence)
    title: str
    outlet: str
    link: str
    published: datetime | None
    related: list[Article] = field(default_factory=list)   # always includes the item itself


@dataclass
class FeedResult:
    feed: Feed
    items: list[FeedItem]
    fetched_at: datetime | None
    status: str                   # live | cached | stale | error
    error: str | None = None


_CLUSTER_RE = re.compile(r'<a href="([^"]+)"[^>]*>(.*?)</a>(?:&nbsp;|\s|\xa0)*<font[^>]*>(.*?)</font>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _clean(s: str | None) -> str:
    return " ".join(html.unescape(_TAG_RE.sub("", s or "")).split())


def strip_outlet(title: str, outlet: str) -> str:
    """Google appends ' - Outlet' to every title."""
    if outlet and title.endswith(" - " + outlet):
        return title[: -len(outlet) - 3].strip()
    return title.strip()


def parse_cluster(description_html: str) -> list[Article]:
    return [Article(_clean(t), _clean(o), html.unescape(u)) for u, t, o in _CLUSTER_RE.findall(description_html or "")]


def parse_feed(feed: Feed, body: bytes) -> list[FeedItem]:
    root = ET.fromstring(body)
    items: list[FeedItem] = []
    for pos, it in enumerate(root.iter("item")):
        src = it.find("source")
        outlet = feed.outlet or (_clean(src.text) if src is not None and src.text else "")
        title = strip_outlet(_clean(it.findtext("title")), outlet)
        link = (it.findtext("link") or "").strip()
        if not title:
            continue
        lead = Article(title, outlet or feed.name, link)
        related = parse_cluster(it.findtext("description") or "") if feed.kind == "google_topic" else []
        if not any(a.title == title for a in related):
            related.insert(0, lead)
        items.append(FeedItem(feed.key, pos, title, lead.outlet, link, parse_date(it.findtext("pubDate")), related))
    return items


def fetch_all(http: HttpClient, feeds: tuple[Feed, ...] = FEEDS, ttl: float = 600) -> list[FeedResult]:
    """Fetch every feed; a failing feed becomes an `error` result and the rest still count."""
    out: list[FeedResult] = []
    for f in feeds:
        try:
            r = http.get(f.url, ttl=ttl, headers={"User-Agent": BROWSER_UA,
                                                  "Accept": "application/rss+xml, application/xml, */*"}, retries=1)
            out.append(FeedResult(f, parse_feed(f, r.body), r.fetched_at, r.status_label, r.error))
        except (FetchError, ET.ParseError) as e:
            out.append(FeedResult(f, [], None, "error", f"{type(e).__name__}: {e}"[:200]))
    return out


__all__ = ["Article", "FEEDS", "Feed", "FeedItem", "FeedResult", "fetch_all", "parse_cluster", "parse_date",
           "parse_feed", "strip_outlet", "utcnow"]
