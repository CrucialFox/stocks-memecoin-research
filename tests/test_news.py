import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.news.digest import (Idf, build_stories, format_telegram, rank, similarity, tokens, TELEGRAM_LIMIT)
from app.news.telegram import Telegram, TelegramError, private_chats
from app.newsbot import local_now, set_env_value
from app.providers.news_rss import Feed, FeedResult, parse_feed

NOW = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)


def rfc822(dt):
    return dt.strftime("%a, %d %b %Y %H:%M:%S GMT")


def cluster_desc(arts):
    lis = "".join(f'<li><a href="{u}" target="_blank">{t}</a>&nbsp;&nbsp;<font color="#6f6f6f">{o}</font></li>'
                  for u, t, o in arts)
    return f"<ol>{lis}</ol>"


def google_xml(items):
    from xml.sax.saxutils import escape
    out = []
    for title, outlet, link, age_h, arts in items:
        out.append(f"<item><title>{escape(title)} - {escape(outlet)}</title><link>{link}</link>"
                   f"<pubDate>{rfc822(NOW - timedelta(hours=age_h))}</pubDate>"
                   f"<description>{escape(cluster_desc(arts))}</description>"
                   f'<source url="https://x">{escape(outlet)}</source></item>')
    return f'<rss><channel><title>t</title>{"".join(out)}</channel></rss>'.encode()


def rss_xml(items):
    from xml.sax.saxutils import escape
    out = "".join(f"<item><title>{escape(t)}</title><link>{l}</link><pubDate>{rfc822(NOW - timedelta(hours=h))}</pubDate></item>"
                  for t, l, h in items)
    return f"<rss><channel>{out}</channel></rss>".encode()


ECON = Feed("gn_economy", "Google News: Economy", "u1", "google_topic", True)
BUS = Feed("gn_business", "Google News: Business", "u2", "google_topic", False)
CNBC = Feed("cnbc", "CNBC Top News", "u3", "rss", False, "CNBC")


def results():
    econ = google_xml([
        ("Fed signals December rate hike as inflation stays hot", "Reuters", "l1", 2, [
            ("l1", "Fed signals December rate hike as inflation stays hot", "Reuters"),
            ("l2", "Fed officials lean toward December rate hike on hot inflation", "Bloomberg.com"),
            ("l3", "Inflation keeps Fed on track for December hike", "WSJ")]),
        ("Japan power prices hit four-year high on cold outlook", "Bloomberg.com", "l4", 3, [
            ("l4", "Japan power prices hit four-year high on cold outlook", "Bloomberg.com")]),
        ("Old story about tariffs", "AP", "l5", 40, [("l5", "Old story about tariffs", "AP")]),
    ])
    bus = google_xml([
        ("Celebrity launches perfume line", "People", "l6", 1, [
            ("l6", "Celebrity launches perfume line", "People"), ("l7", "Perfume line debuts", "Vogue")]),
        ("77 best early Black Friday deals on stocks of TVs", "Mashable", "l8", 1, [("l8", "77 best early Black Friday deals", "Mashable")]),
    ])
    cnbc = rss_xml([("Fed leans toward December rate hike as inflation runs hot", "c1", 1),
                    ("Zelenskyy praises drone operation", "c2", 1)])
    return [FeedResult(ECON, parse_feed(ECON, econ), NOW, "live"),
            FeedResult(BUS, parse_feed(BUS, bus), NOW, "live"),
            FeedResult(CNBC, parse_feed(CNBC, cnbc), NOW, "live"),
            FeedResult(Feed("x", "Broken feed", "u4", "rss", True), [], None, "error", "HTTP 404")]


class TestParsing(unittest.TestCase):
    def test_google_cluster_and_outlet_suffix(self):
        items = parse_feed(ECON, google_xml([("Head & line", "Reuters", "l1", 1,
                                              [("l1", "Head &amp; line", "Reuters"), ("l2", "Other take", "CNN")])]))
        self.assertEqual(items[0].title, "Head & line")
        self.assertEqual(items[0].outlet, "Reuters")
        self.assertEqual([a.outlet for a in items[0].related], ["Reuters", "CNN"])
        self.assertEqual(items[0].related[0].title, "Head & line")

    def test_plain_rss_uses_fixed_outlet(self):
        items = parse_feed(CNBC, rss_xml([("A headline", "c1", 1)]))
        self.assertEqual((items[0].outlet, len(items[0].related)), ("CNBC", 1))
        self.assertEqual(items[0].published, NOW - timedelta(hours=1))


class TestMatching(unittest.TestCase):
    def test_same_story_scores_higher_than_different(self):
        a = tokens("Fed signals December rate hike as inflation stays hot")
        b = tokens("Fed leans toward December rate hike as inflation runs hot")
        c = tokens("Japan power prices hit four-year high on cold outlook")
        idf = Idf([a, b, c])
        self.assertGreater(similarity(a, b, idf), 0.4)
        self.assertEqual(similarity(a, c, idf), 0.0)

    def test_tokens_drop_stopwords_and_plurals(self):
        self.assertEqual(tokens("The Fed's rates and the markets"), frozenset({"fed", "rate", "market"}))


class TestDigest(unittest.TestCase):
    def setUp(self):
        self.res = results()
        self.top = rank(build_stories(self.res, NOW))

    def test_ranking_merges_filters_and_counts_outlets(self):
        heads = [s.lead.title for s in self.top]
        self.assertEqual(heads[0], "Fed signals December rate hike as inflation stays hot")
        self.assertEqual(len(self.top[0].outlets), 4)          # Reuters, Bloomberg, WSJ + CNBC attached
        self.assertIn("Japan power prices hit four-year high on cold outlook", heads)
        joined = " ".join(heads)
        self.assertNotIn("Old story", joined)                  # older than 24h
        self.assertNotIn("perfume", joined)                    # business feed, not economic
        self.assertNotIn("Black Friday", joined)               # junk pattern
        self.assertNotIn("Zelenskyy", joined)                  # general news feed, not economic

    def test_telegram_format_escapes_and_reports_sources(self):
        msgs = format_telegram(self.top, self.res, NOW, "UTC")
        text = "\n".join(msgs)
        self.assertIn("<b>Top 2 economic news</b>", text)
        self.assertIn('href="l1"', text)
        self.assertIn("4 outlets: Reuters, Bloomberg.com, WSJ +1 more", text)
        self.assertIn("Unavailable: Broken feed (HTTP 404)", text)
        self.assertIn("Not investment advice", text)

    def test_long_digest_is_split_under_limit(self):
        big = self.top * 60
        msgs = format_telegram(big, self.res, NOW, "UTC")
        self.assertGreater(len(msgs), 1)
        self.assertTrue(all(len(m) <= TELEGRAM_LIMIT for m in msgs))

    def test_empty_digest_still_explains(self):
        msgs = format_telegram([], self.res, NOW, "UTC")
        self.assertIn("No economic headlines", msgs[0])


class TestTelegramAndSetup(unittest.TestCase):
    def test_token_is_redacted_from_errors(self):
        tok = "123456:ABCdefSECRET"
        bot = Telegram(tok)
        self.assertNotIn("SECRET", bot._redact(f"failed for https://api.telegram.org/bot{tok}/sendMessage"))

    def test_malformed_token_rejected(self):
        with self.assertRaises(TelegramError):
            Telegram("not-a-token")

    def test_private_chats_most_recent_first(self):
        ups = [{"message": {"chat": {"id": 1, "type": "private"}}},
               {"message": {"chat": {"id": -5, "type": "group"}}},
               {"message": {"chat": {"id": 2, "type": "private"}}}]
        self.assertEqual([c["id"] for c in private_chats(ups)], [2, 1])

    def test_set_env_value_replaces_or_appends(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("A=1\nTELEGRAM_CHAT_ID=old\n", encoding="utf-8")
            set_env_value(p, "TELEGRAM_CHAT_ID", "42")
            set_env_value(p, "NEWS_TZ", "+08:00")
            self.assertEqual(p.read_text(encoding="utf-8"), "A=1\nTELEGRAM_CHAT_ID=42\nNEWS_TZ=+08:00\n")

    def test_local_now_offset_label(self):
        now, label = local_now("+08:00")
        self.assertEqual(label, "UTC+08:00")
        self.assertEqual(now.utcoffset(), timedelta(hours=8))


if __name__ == "__main__":
    unittest.main()
