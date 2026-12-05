import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_mvp.corpus import collect_snapshot, iter_articles


class MockFeed(io.BytesIO):
    def geturl(self):
        return "https://example.test/press/feed.xml"


class Registry:
    def mentions(self, text):
        return "Ромашка" in text


class NewsCorpusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.snapshot = self.dir / "kb.sqlite3"

    def jsonl(self, rows):
        path = self.dir / "feed.jsonl"
        path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows),
                        encoding="utf-8")
        return path

    @staticmethod
    def article(text, **overrides):
        return {"title": "Новости", "text": text, "url": "https://example.test/story",
                "published_at": "2026-04-04", **overrides}

    def test_keywords_registry_duplicates_and_frozen_snapshot(self):
        items = [self.article(text) for text in (
            "Муниципалитет заказал новые ортофотопланы.",
            "Для МСП изменили налог на имущество.",
            "Ромашка получила аванс.",
            "ООО поставило молоко в школу.",
            "Дрон снял открытие магазина.",
            "В городе издали новый атлас.",
        )]
        items.extend([dict(items[0], url="https://another.test/repost"),
                      dict(items[0], text="Муниципалитет отменил заказ на ортофотопланы.")])
        path = self.jsonl(items)
        stats = collect_snapshot(self.snapshot, jsonl_paths=[path], registry=Registry(),
                                 extra_keywords=["издали новый атлас"])
        self.assertEqual((stats["articles"], stats["duplicates"], stats["filtered"]), (5, 1, 2))
        self.assertFalse(stats["reused"])
        self.assertEqual(len(list(iter_articles(self.snapshot))), 5)
        path.unlink()
        with patch("news_mvp.corpus.urlopen", side_effect=AssertionError("network call")):
            old = collect_snapshot(self.snapshot, jsonl_paths=[path], feed_urls=["https://bad.test"])
        self.assertEqual(old, {**stats, "reused": True})

    def test_no_partial_snapshot_after_bad_input(self):
        path = self.jsonl([self.article("Заказали дроны"), self.article("Дроны", published_at="")])
        with self.assertRaisesRegex(ValueError, "строка 2"):
            collect_snapshot(self.snapshot, jsonl_paths=[path])
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(list(self.dir.iterdir()), [path])
        self.jsonl([self.article("Заказали дроны")])
        self.assertEqual(collect_snapshot(self.snapshot, jsonl_paths=[path])["articles"], 1)

    def test_rss_summary_full_content_and_atom(self):
        rss = """<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <title>Регион</title><item><title>Старт</title><link>https://example.test/n1</link>
          <description><![CDATA[<p>Для МСП открыта субсидия.</p><script>garbage</script>]]></description>
          <pubDate>Sat, 04 Apr 2026 23:30:00 +0300</pubDate></item>
          <item><title>Другое</title><link>https://example.test/n2</link>
          <content:encoded><![CDATA[<p>Задержаны поставки БПЛА.</p>]]></content:encoded>
          <description>Краткое описание</description><pubDate>2026-04-05</pubDate>
          </item></channel></rss>"""
        atom = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Другой</title>
          <link rel="next" href="next"/><entry><title>Конкурс</title>
          <link rel="alternate" href="n3"/><summary>Объявили тендер на аэросъёмку.</summary>
          <published>2026-04-06T09:00:00Z</published></entry></feed>"""
        with patch("news_mvp.corpus.urlopen", side_effect=[MockFeed(s.encode()) for s in (rss, atom)]):
            stats = collect_snapshot(self.snapshot, feed_urls=["https://example.test/rss",
                                                                "https://example.test/atom"])
        self.assertEqual((stats["articles"], stats["feed_summaries"], stats["feeds_with_next"]),
                         (3, 2, 1))
        first, second, third = iter_articles(self.snapshot)
        self.assertEqual(first["text"], "Для МСП открыта субсидия.")
        self.assertEqual(second["text"], "Задержаны поставки БПЛА.")
        self.assertEqual((third["url"], third["published_at"]),
                         ("https://example.test/press/n3", "2026-04-06"))

    def test_no_silent_fallback_to_download_date(self):
        xml = b"<feed><entry><title>item</title><summary>text</summary><link href='item'/></entry></feed>"
        with patch("news_mvp.corpus.urlopen", return_value=MockFeed(xml)):
            with self.assertRaisesRegex(ValueError, "дата публикации"):
                collect_snapshot(self.snapshot, feed_urls=["https://example.test/feed"])
        self.assertFalse(self.snapshot.exists())
