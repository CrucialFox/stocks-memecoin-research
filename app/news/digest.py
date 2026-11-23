"""Rank the day's economic news stories by breadth of coverage.

Method (deliberately simple and auditable):
1. Start from Google News topic clusters (Economy, then Business). Each cluster is one story with up
   to five outlets chosen by Google.
2. Merge clusters that describe the same story, then attach every other recent headline (Google News
   search, CNBC, MarketWatch, Investing.com) to the story it best matches. Unmatched headlines form
   their own stories.
3. Score = number of distinct outlets + up to 3 points for prominence in Google's topic order.
   Ties go to the newer story.

Matching uses IDF-weighted word overlap between headlines, so it can occasionally split one story or
merge two related ones. Headlines are not fact-checked; the digest reports what outlets published.
"""
from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..providers.news_rss import Article, FeedItem, FeedResult

MATCH_THRESHOLD = 0.4          # single headline -> story
CLUSTER_MERGE_THRESHOLD = 0.3  # Google cluster -> story (average agreement across headlines)
POSITION_BONUS = 3.0
TELEGRAM_LIMIT = 4096

ECON_RE = re.compile(
    r"\b(inflation|deflation|cpi|pce|ppi|fed|fed's|federal reserve|fomc|rates?|hikes?|cuts?|central banks?|"
    r"ecb|boe|boj|rbi|pboc|snb|rba|bank of|gdp|econom\w*|recession|growth|jobs|payrolls?|jobless|"
    r"unemployment|labou?r|wages?|tariffs?|trade|exports?|imports?|treasur\w*|yields?|bonds?|dollar|euro|"
    r"yen|yuan|sterling|currenc\w*|forex|oil|crude|opec|gas prices|gold|stocks?|shares|markets?|nasdaq|"
    r"s&p|dow|futures|earnings|merger|acquisitions?|acquire|takeover|ipo|housing|home sales|mortgages?|"
    r"consumers?|spending|retail sales|manufacturing|pmi|factory|deficit|budget|fiscal|tax(es)?|debt|"
    r"banks?|credit|lending|bitcoin|crypto|prices|cost of living|sell-?off|rally|bear market|volatility|"
    r"investors?|wall street|billion|trillion)\b", re.I)
JUNK_RE = re.compile(
    r"(^opinion\b|\bopinion \||^column:|^commentary:|sponsored|black friday|cyber monday|\bbest\b.*\bdeals?\b|\bdeals? on\b|"
    r"\bscams?\b|\bhow to\b|\brecipes?\b|premium economy|fuel economy|horoscope|\bquiz\b)", re.I)

STOPWORDS = set("""
a an the and or but of to in on at for from by with as is are was were be been being it its this that these
those after before over under amid into out up down about than then so if not no new says say said will
would could may might can just more most less least very also how what why when where who which while
here there their they them we our you your he she his her vs via report reports update updates live
week day today year years per amp
""".split())


def _norm_outlet(o: str) -> str:
    o = o.lower().strip()
    o = re.sub(r"^the\s+", "", o)
    o = re.sub(r"\.(com|co\.uk|org|net)$", "", o)
    return {"wall street journal": "wsj", "nyt": "new york times"}.get(o, o)


def tokens(title: str) -> frozenset[str]:
    t = title.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"'s\b", "", t)
    out = set()
    for w in re.findall(r"[a-z0-9&]+", t):
        if w in STOPWORDS or (len(w) < 3 and not w.isdigit()):
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return frozenset(out)


class Idf:
    def __init__(self, docs: list[frozenset[str]]):
        n = len(docs)
        df: dict[str, int] = {}
        for d in docs:
            for w in d:
                df[w] = df.get(w, 0) + 1
        self._w = {w: math.log((n + 1) / (c + 1)) + 1.0 for w, c in df.items()}
        self._default = math.log(n + 1) + 1.0

    def __getitem__(self, w: str) -> float:
        return self._w.get(w, self._default)


def similarity(a: frozenset[str], b: frozenset[str], idf: Idf) -> float:
    """IDF-weighted cosine over word sets; needs two shared words to count."""
    shared = a & b
    if len(shared) < 2:
        return 0.0
    num = sum(idf[w] ** 2 for w in shared)
    den = math.sqrt(sum(idf[w] ** 2 for w in a) * sum(idf[w] ** 2 for w in b))
    return num / den if den else 0.0


@dataclass
class Story:
    lead: Article
    published: datetime | None
    articles: list[Article] = field(default_factory=list)
    best_position: dict[str, tuple[int, int]] = field(default_factory=dict)  # feed -> (position, feed length)
    _toks: list[frozenset[str]] = field(default_factory=list, repr=False)

    def add(self, a: Article, published: datetime | None = None):
        if any(x.title == a.title and _norm_outlet(x.outlet) == _norm_outlet(a.outlet) for x in self.articles):
            return
        self.articles.append(a)
        self._toks.append(tokens(a.title))
        if published and (self.published is None or published > self.published):
            self.published = published

    def match(self, toks: frozenset[str], idf: Idf) -> float:
        return max((similarity(toks, t, idf) for t in self._toks), default=0.0)

    def cluster_match(self, others: list[frozenset[str]], idf: Idf) -> float:
        """Average best-match similarity in both directions: high only when most headlines agree."""
        if not others or not self._toks:
            return 0.0
        fwd = sum(max(similarity(o, t, idf) for t in self._toks) for o in others) / len(others)
        back = sum(max(similarity(t, o, idf) for o in others) for t in self._toks) / len(self._toks)
        return (fwd + back) / 2

    @property
    def outlets(self) -> list[str]:
        seen, out = set(), []
        for a in self.articles:
            k = _norm_outlet(a.outlet)
            if k and k not in seen:
                seen.add(k)
                out.append(a.outlet)
        return out

    @property
    def prominence(self) -> float:
        return max((POSITION_BONUS * (1 - p / max(n, 1)) for p, n in self.best_position.values()), default=0.0)

    @property
    def score(self) -> float:
        return len(self.outlets) + self.prominence


def _is_economic(item: FeedItem, econ_only: bool) -> bool:
    """Economy feeds pass as-is; others need an economic headline or a mostly economic cluster."""
    if JUNK_RE.search(item.title):
        return False
    if econ_only or ECON_RE.search(item.title):
        return True
    hits = sum(1 for a in item.related if ECON_RE.search(a.title))
    return len(item.related) > 1 and hits * 2 >= len(item.related)


def _headline(story: Story, idf: Idf) -> Article:
    """Google's lead headline, unless it is not economic; then the most central economic headline."""
    if ECON_RE.search(story.lead.title):
        return story.lead
    econ = [(a, t) for a, t in zip(story.articles, story._toks) if ECON_RE.search(a.title)]
    if not econ:
        return story.lead
    return max(econ, key=lambda at: sum(similarity(at[1], t, idf) for t in story._toks))[0]


def build_stories(results: list[FeedResult], now: datetime, window_hours: float = 24) -> list[Story]:
    cutoff = now - timedelta(hours=window_hours)
    recent: list[tuple[FeedResult, FeedItem]] = []
    for r in results:
        for it in r.items:
            if it.published is None or it.published < cutoff or it.published > now + timedelta(minutes=10):
                continue
            if _is_economic(it, r.feed.econ_only):
                recent.append((r, it))
    idf = Idf([tokens(a.title) for _, it in recent for a in it.related])

    stories: list[Story] = []

    def place(item: FeedItem, feed_len: int, is_topic: bool):
        best, best_sim, threshold = None, 0.0, MATCH_THRESHOLD
        lead_toks = tokens(item.title)
        rel_toks = [tokens(a.title) for a in item.related]
        for s in stories:
            if any(a.link == x.link or a.title == x.title for a in item.related for x in s.articles):
                sim = 1.0
            elif is_topic and len(item.related) > 1:
                # Whole Google cluster vs story: merge only when most of the headlines agree, so one
                # loosely related article cannot glue two different stories together.
                sim, threshold = s.cluster_match(rel_toks, idf), CLUSTER_MERGE_THRESHOLD
            else:
                sim = s.match(lead_toks, idf)
            if sim > best_sim:
                best, best_sim = s, sim
        if best is None or best_sim < threshold:
            best = Story(Article(item.title, item.outlet, item.link), item.published)
            stories.append(best)
        for a in item.related:
            best.add(a, item.published)
        if is_topic:
            prev = best.best_position.get(item.feed)
            if prev is None or item.position < prev[0]:
                best.best_position[item.feed] = (item.position, feed_len)

    # Feeds in the order given (FEEDS lists Google topic clusters first), each in its own order.
    feed_rank = {r.feed.key: i for i, r in enumerate(results)}
    recent.sort(key=lambda ri: (feed_rank[ri[0].feed.key], ri[1].position))
    for r, it in recent:
        place(it, len(r.items), r.feed.kind == "google_topic")
    for s in stories:
        s.lead = _headline(s, idf)
    return stories


def rank(stories: list[Story], top: int = 10) -> list[Story]:
    ts = lambda s: s.published.timestamp() if s.published else 0.0  # noqa: E731
    return sorted(stories, key=lambda s: (s.score, ts(s)), reverse=True)[:top]


def _ago(dt: datetime | None, now: datetime) -> str:
    if not dt:
        return "time unknown"
    m = max(0, int((now - dt).total_seconds() // 60))
    return f"{m}m ago" if m < 60 else f"{m // 60}h ago"


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def format_telegram(top: list[Story], results: list[FeedResult], now: datetime, tz_label: str) -> list[str]:
    """Telegram HTML messages (split so none exceeds the 4096-character limit)."""
    header = f"<b>Top {len(top)} economic news</b>\n{now.strftime('%a %d %b %Y, %H:%M')} {_esc(tz_label)}\n"
    blocks = []
    for i, s in enumerate(top, 1):
        outs = s.outlets
        shown = ", ".join(_esc(o) for o in outs[:3]) + (f" +{len(outs) - 3} more" if len(outs) > 3 else "")
        blocks.append(f'{i}. <a href="{html.escape(s.lead.link, quote=True)}">{_esc(s.lead.title)}</a>\n'
                      f"    {len(outs)} outlet{'s' if len(outs) != 1 else ''}: {shown} · {_ago(s.published, now)}")
    if not top:
        blocks.append("No economic headlines could be collected for the last 24 hours.")
    ok = [r.feed.name for r in results if r.status != "error"]
    bad = [f"{r.feed.name} ({(r.error or 'error')[:60]})" for r in results if r.status == "error"]
    stale = [r.feed.name for r in results if r.status == "stale"]
    footer = ("<i>Ranked by how many outlets covered each story in the last 24h, plus Google News story order. "
              "Headlines only, not fact-checked. Not investment advice.</i>\n"
              f"Sources: {_esc(', '.join(ok)) or 'none'}")
    if stale:
        footer += f"\nStale (live fetch failed, cached copy used): {_esc(', '.join(stale))}"
    if bad:
        footer += f"\nUnavailable: {_esc('; '.join(bad))}"

    messages, cur = [], header
    for b in blocks + [footer]:
        piece = "\n" + b + "\n"
        if len(cur) + len(piece) > TELEGRAM_LIMIT:
            messages.append(cur.rstrip())
            cur = piece.lstrip("\n")
        else:
            cur += piece
    messages.append(cur.rstrip())
    return messages


def digest_record(top: list[Story], results: list[FeedResult], now: datetime) -> dict:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {
        "generated_at": iso(now),
        "method": "distinct outlets in the last 24h + up to 3 points for Google News topic order",
        "stories": [{"rank": i, "headline": s.lead.title, "link": s.lead.link, "published": iso(s.published),
                     "score": round(s.score, 2), "outlets": s.outlets,
                     "articles": [{"title": a.title, "outlet": a.outlet, "link": a.link} for a in s.articles]}
                    for i, s in enumerate(top, 1)],
        "sources": [{"feed": r.feed.name, "url": r.feed.url, "status": r.status, "items": len(r.items),
                     "retrieved_at": iso(r.fetched_at), "error": r.error} for r in results],
    }
