"""Тесты детектора новостей — без сети: лента подменена синтетическим RSS.

Запуск:  "$INVEST_PY" .claude/skills/entry-timing/test_news_watch.py -v
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import news_watch as nw  # noqa: E402

NOW = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)


def rss(*items):
    body = "".join(f"<item><title>{t} - {s}</title><link>https://x/{i}</link>"
                   f"<pubDate>{p}</pubDate><source url='u'>{s}</source></item>"
                   for i, (t, s, p) in enumerate(items))
    return f"<rss><channel>{body}</channel></rss>"


HUANG = rss(("Jensen Huang reinstated as Nvidia CEO, stock skyrockets", "CNBC", "Mon, 23 Nov 2026 13:59:23 GMT"),
            ("Jensen Huang reinstated as Nvidia CEO", "The Hill", "Mon, 23 Nov 2026 14:10:00 GMT"),
            ("NVIDIA Corporation (NVDA) stock price, news, quote and history", "Yahoo", "Mon, 23 Nov 2026 05:10:00 GMT"),
            ("Nvidia sued over old data center lease", "Reuters", "Mon, 23 Nov 2026 12:00:00 GMT"),
            ("Huang resigns as Nvidia CEO", "Axios", "Thu, 12 Nov 2026 21:00:00 GMT"))
WATCH = {"tickers": {"NVDA": ["\"Nvidia\""]}, "topics": {}, "primary": {}}


class NewsWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "w.json").write_text(json.dumps(WATCH))
        self.p = [mock.patch.object(nw, "WATCH", self.tmp / "w.json"), mock.patch.object(nw, "CACHE", self.tmp),
                  mock.patch.object(nw, "STORIES", self.tmp / "s.json"),
                  mock.patch.object(nw, "JOURNAL", self.tmp / "j.jsonl")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_dupes_merge_noise_and_old_dropped(self):
        new, errors = nw.poll("1d", NOW, fetcher=lambda url: HUANG)
        titles = sorted(s["title"] for s in new)
        self.assertEqual(errors, [])
        self.assertEqual(len(new), 2, titles)  # реинстейт (2 источника) + иск; котировка и старое — нет
        huang = next(s for s in new if "reinstated" in s["title"])
        self.assertEqual(sorted(huang["sources"]), ["CNBC", "The Hill"])

    def test_second_poll_is_not_new(self):
        nw.poll("1d", NOW, fetcher=lambda url: HUANG)
        new, _ = nw.poll("1d", NOW, fetcher=lambda url: HUANG)
        self.assertEqual(new, [])

    def test_dead_feed_reported_not_fatal(self):
        def boom(url):
            raise TimeoutError
        new, errors = nw.poll("1d", NOW, fetcher=boom)
        self.assertEqual((new, errors), ([], ["NVDA: TimeoutError"]))

    def test_digest_ranks_breadth_and_window(self):
        nw.poll("1d", NOW, fetcher=lambda url: HUANG)
        d = nw.digest(6, NOW)
        self.assertIn("2 ист.", d)
        self.assertLess(d.index("reinstated"), d.index("lease"))
        self.assertNotIn("lease", nw.digest(2, NOW))  # 12:00 UTC вне окна 2 ч

    def test_urgent_breadth_or_primary_once(self):
        nw.poll("1d", NOW, fetcher=lambda url: HUANG)
        stories = nw.load_stories(NOW)
        self.assertEqual(nw.urgent(stories, NOW, wide=4), [])       # 2 источника — не срочно
        hot = nw.urgent(stories, NOW, wide=2)
        self.assertEqual([s["title"][:20] for s in hot], ["Jensen Huang reinsta"])
        self.assertEqual(nw.urgent(stories, NOW, wide=2), [])       # второй раз не шлём

    def test_rotation_polls_part_of_queries_primary_always(self):
        w = {"tickers": {"A": ["a"], "B": ["b"], "C": ["c"]}, "topics": {}, "primary": {"P": "https://p"}}
        (self.tmp / "w.json").write_text(json.dumps(w))
        seen = []
        nw.poll("1h", NOW, fetcher=lambda url: seen.append(url) or "<rss></rss>", part=(1, 2))
        self.assertEqual(len(seen), 2)  # B + первоисточник
        self.assertIn("q=b", seen[0])

    def test_event_merges_different_headlines_same_key(self):
        loan = rss(("CoreWeave seeks $4.3 billion loan tied to Meta contract", "Bloomberg", "Mon, 30 Nov 2026 12:00:00 GMT"),
                   ("Morgan Stanley, MUFG begin syndicating $4.3B loan for CoreWeave", "Seeking Alpha", "Mon, 30 Nov 2026 14:00:00 GMT"),
                   ("CoreWeave launches 4.3 billion GPU-backed loan for Meta buildout", "Dealroom", "Mon, 30 Nov 2026 15:00:00 GMT"),
                   ("CoreWeave shares fall on Nasdaq-100 removal risk", "IBD", "Mon, 30 Nov 2026 16:00:00 GMT"))
        (self.tmp / "w.json").write_text(json.dumps({"tickers": {"CRWV": ['"CoreWeave"']}, "topics": {}, "primary": {}}))
        new, _ = nw.poll("1d", datetime(2026, 11, 30, 18, tzinfo=timezone.utc), fetcher=lambda url: loan)
        self.assertEqual(sorted(len(s["sources"]) for s in new), [1, 3])  # кредит — одно событие, Nasdaq — отдельно

    def test_event_window_and_other_key_do_not_merge(self):
        a = {"title": "Oracle prices $20 billion bonds offering", "source": "A",
             "link": "l", "published": datetime(2026, 11, 2, 12, tzinfo=timezone.utc)}
        stories = []
        nw.merge(stories, "ORCL", a, NOW)
        late = dict(a, title="Oracle bonds offering draws record orders", source="B",
                    published=datetime(2026, 11, 3, 6, tzinfo=timezone.utc))
        other = dict(a, title="Meta bonds offering draws record orders", source="C")
        self.assertIsNotNone(nw.merge(stories, "ORCL", late, NOW))   # 18 ч — уже другое событие
        self.assertIsNotNone(nw.merge(stories, "META", other, NOW))  # другая бумага

    def test_ticker_story_needs_anchor_in_title(self):
        # when:2h Google ищет по телу статьи: Alphabet в некрологе рестлера — не сюжет GOOGL
        feed = rss(("Alphabet shares hold Monday's rally", "A", "Mon, 23 Nov 2026 14:00:00 GMT"),
                   ("Gemini, December 2026: Your Monthly Horoscope", "B", "Mon, 23 Nov 2026 14:00:00 GMT"),
                   ("Bronson Reed remembered: Wrestlepalooza looms", "C", "Mon, 23 Nov 2026 14:00:00 GMT"),
                   ("Google's Gemini 4 turns one photo into a sheet", "D", "Mon, 23 Nov 2026 14:00:00 GMT"))
        w = {"tickers": {"GOOGL": ['"Alphabet" OR "Google" stock', '"Google Gemini" OR "DeepMind"']},
             "topics": {"Пошлины": ["tariffs Trump"]}, "primary": {}}
        (self.tmp / "w.json").write_text(json.dumps(w))
        new, _ = nw.poll("1d", NOW, fetcher=lambda url: feed if "Alphabet" in url or "Gemini" in url else "<rss></rss>")
        self.assertEqual(sorted(s["title"][:10] for s in new), ["Alphabet s", "Google's G"])
        self.assertEqual(nw.anchors(['"Micron" OR DRAM OR HBM']), ["micron", "dram", "hbm"])

    def test_anchorless_counterparty_confirms_open_story(self):
        feed = rss(("Blackstone buys $5 billion data center portfolio", "Blackstone", "Mon, 16 Nov 2026 14:00:00 GMT"),
                   ("Amazon sells $5 billion data center portfolio to Blackstone", "Reuters", "Mon, 16 Nov 2026 13:00:00 GMT"))
        (self.tmp / "w.json").write_text(json.dumps({"tickers": {"AMZN": ['"Amazon" stock OR AWS']}, "topics": {}, "primary": {}}))
        new, _ = nw.poll("1d", datetime(2026, 11, 16, 18, tzinfo=timezone.utc), fetcher=lambda url: feed)
        self.assertEqual([sorted(s["sources"]) for s in new], [["Blackstone", "Reuters"]])

    def test_threshold_rises_with_noisy_background_and_triggers_lower_it(self):
        base = [{"keys": ["NVDA"], "sources": [f"s{i}" for i in range(k)], "title": "x", "primary": False,
                 "published": NOW.isoformat(), "first_seen": NOW.isoformat()} for k in (1, 2, 3, 3, 3)]
        self.assertEqual(nw.threshold(base, "NVDA"), 9)       # p75=3 → ×3
        self.assertEqual(nw.threshold(base, "NBIS"), nw.MIN_WIDE)
        loud = dict(base[0], sources=["a", "b"], title="Nvidia outlook cut by Moody's")
        self.assertEqual(nw.urgent(base + [loud], NOW), [loud])  # слово критерия карточки — порог 2


if __name__ == "__main__":
    unittest.main()
