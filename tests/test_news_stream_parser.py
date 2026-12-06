import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from news_mvp.batch import company_news
from news_mvp.collector import init_stream
from news_mvp.corpus import _article
from news_mvp.demo import DIRECT, GROUP, INN, FixtureModels, prepare
from news_mvp.gradio_qwen import QwenRequestRejected
from news_mvp.parser import parse_pending, read_company_news, read_latest_news_estimate, read_portfolio_news


class ControlledModels(FixtureModels):
    def __init__(self):
        self.calls = []
        self.version = 1

    def settings(self):
        return {"provider": "unit-test", "version": self.version}

    def extract(self, article):
        if "source_rank" in article:
            raise AssertionError("Модель получила ранг, который уже применяется после оценки")
        self.calls.append(article["id"])
        return super().extract(article)


class StreamParserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry, _ = prepare(root)
        self.news = root / "stream.sqlite3"
        self.models = ControlledModels()

    def insert(self, text, rank=1, day="2026-12-01", url="https://example.test/event"):
        init_stream(self.news)
        row = _article({"title": "Событие", "text": text, "source": "Источник",
                        "url": url, "published_at": day})
        with closing(sqlite3.connect(self.news)) as db, db:
            db.execute("INSERT INTO articles(id,title,text,url,published_at,source,source_rank) "
                       "VALUES (?,?,?,?,?,?,?)", (*row, rank))
        return row[0]

    def process(self, *, as_of="2026-12-02", limit=20):
        return parse_pending(self.news, self.registry, self.models, as_of=as_of, limit=limit)

    def test_prefers_categorized_news_and_leaves_capacity_for_general_queue(self):
        general = self.insert(DIRECT, day="2026-11-01")
        for day in ("10", "11", "12", "13", "14"):
            article = self.insert(GROUP, day="2026-11-" + day)
            with closing(sqlite3.connect(self.news)) as db, db:
                db.execute("INSERT INTO article_triggers VALUES (?, 'tax', ?)", (article, '["налог"]'))
        self.assertEqual(self.process(limit=5)["processed_now"], 5)
        self.assertEqual(self.models.calls.index(general), 4)

    def test_single_queue_rejection_does_not_block_other_articles(self):
        first = self.insert(DIRECT, day="2026-11-30")
        self.insert(GROUP)
        extract = self.models.extract

        def sometimes(article):
            if article["id"] == first:
                raise QwenRequestRejected("причина не указана")
            return extract(article)

        with patch.object(self.models, "extract", side_effect=sometimes):
            report = self.process()
        self.assertEqual((report["processed_now"], report["failed_attempts"], report["remaining"]), (1, 1, 1))
        self.assertFalse(report["provider_unavailable"])

    def test_repeated_queue_rejections_stop_calls_and_keep_articles_in_queue(self):
        for day in ("01", "02", "03"):
            self.insert(DIRECT, day="2026-11-" + day)
        with patch.object(self.models, "extract", side_effect=QwenRequestRejected("без причины")) as extract:
            report = self.process()
        self.assertEqual((extract.call_count, report["remaining"]), (2, 3))
        self.assertTrue(report["provider_unavailable"])

    def test_admin_example_respects_direct_override_and_card_horizon(self):
        article = self.insert(GROUP, rank=2)
        report = self.process()
        group = read_latest_news_estimate(self.news)
        self.assertAlmostEqual(group["impact"], 0.375)
        blocked = group["inn"]
        with closing(sqlite3.connect(self.news)) as db, db:
            audience = "inn:" + blocked
            db.execute("INSERT INTO news_audiences VALUES (?, 'direct')", (audience,))
            db.execute("INSERT INTO news_members VALUES (?,?)", (audience, blocked))
            db.execute("INSERT INTO news_scores VALUES (?,?,1,?,NULL,?,0)",
                       (report["run_id"], article, audience, GROUP))
        example = read_latest_news_estimate(self.news)
        self.assertNotEqual(example["inn"], blocked)
        self.assertEqual(read_company_news(self.news, blocked)["items"], [])
        self.assertNotIn(blocked, read_portfolio_news(self.news)[0])
        self.assertEqual(read_company_news(self.news, example["inn"])["items"][0]["impact"], example["impact"])
        self.process(as_of="2027-12-01")
        self.assertIsNone(read_latest_news_estimate(self.news))

    def test_atomically_weights_and_reweights_current_issuer_without_new_llm_calls(self):
        self.assertEqual(read_company_news(self.news, INN)["status"], "pending")
        self.assertFalse(self.news.exists())
        direct = self.insert(DIRECT, rank=3)
        self.insert(GROUP, rank=2, day="2026-12-02", url="https://example.test/group")
        first = self.process(as_of="2026-12-01")
        later = self.process()
        self.assertEqual(first["run_id"], later["run_id"])
        self.assertEqual((first["total"], later["done"], later["processed_now"]), (1, 2, 1))
        card = read_company_news(self.news, INN)
        self.assertEqual((card["status"], card["as_of"]), ("ready", "2026-12-02"))
        group, negative = card["items"]
        self.assertEqual((group["scope"], group["source_rank"], group["raw_impact"]),
                         ("group", 2, .5))
        self.assertAlmostEqual(group["impact"], 0.375)
        self.assertEqual((negative["source_weight"], negative["impact"], negative["raw_impact"]),
                         (.5, -.5, -1))
        self.assertEqual(company_news(self.news, INN, first["run_id"]), card["items"])
        with closing(sqlite3.connect(self.news)) as db, db:
            db.execute("UPDATE articles SET source_rank=1,source=?,url=? WHERE id=?",
                       ("Первоисточник", "https://primary.test/notice", direct))
        refreshed = read_company_news(self.news, INN)["items"][1]
        self.assertEqual((refreshed["source"], refreshed["impact"], refreshed["source_rank"]),
                         ("Первоисточник", -1, 1))
        self.assertEqual(self.process()["processed_now"], 0)
        self.assertEqual(len(self.models.calls), 2)
        self.assertEqual(read_company_news(self.news, "9900000031")["status"], "empty")

    def test_isolates_failed_document_and_retries_with_no_partial_scores(self):
        bad = self.insert(DIRECT, day="2026-11-30")
        self.insert(GROUP, url="https://example.test/group")
        assess = self.models.assess

        def reject_one(article, *args, **kwargs):
            if article["id"] == bad:
                raise ValueError("Неподтверждённая цитата")
            return assess(article, *args, **kwargs)

        with patch.object(self.models, "assess", side_effect=reject_one):
            first = self.process()
            self.assertEqual((first["failed_attempts"], first["remaining"], first["done"]), (1, 1, 1))
            self.assertEqual(self.process()["processed_now"], 0)
        with closing(sqlite3.connect(self.news)) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM news_scores WHERE article_id=?",
                                        (bad,)).fetchone()[0], 0)
            db.execute("UPDATE news_stream_work SET available_at=0 WHERE article_id=?", (bad,))
        last = self.process()
        self.assertEqual((last["remaining"], last["processed_now"]), (0, 1))
        self.assertEqual(len(read_company_news(self.news, INN)["items"]), 2)

    def test_select_one_article_and_keep_card_if_replacement_provider_fails(self):
        first = self.insert(DIRECT, day="2026-11-30")
        selected = self.insert(GROUP, url="https://example.test/group")
        options = dict(as_of="2026-12-02", article_id=selected)
        run = parse_pending(self.news, self.registry, self.models, **options)
        self.assertEqual((self.models.calls, run["remaining"]), ([selected], 1))
        parse_pending(self.news, self.registry, self.models, **options)
        self.assertEqual(self.models.calls, [selected])
        card = read_company_news(self.news, INN)
        self.models.version += 1
        with patch.object(self.models, "extract", side_effect=RuntimeError("HTTP 429")):
            failed = parse_pending(self.news, self.registry, self.models, article_id=first)
        self.assertEqual(failed["failed_attempts"], 1)
        self.assertEqual(read_company_news(self.news, INN), card)
        with self.assertRaisesRegex(ValueError, "отсутствует"):
            parse_pending(self.news, self.registry, self.models, article_id="missing")

    def test_fixture_batch_is_private_and_versions_never_mix_on_card(self):
        self.insert(DIRECT, day="2026-11-30")
        self.insert(GROUP, url="https://example.test/group")
        parse_pending(self.news, self.registry, FixtureModels(), as_of="2026-12-02")
        self.assertEqual(read_company_news(self.news, INN)["status"], "pending")
        self.assertEqual(read_portfolio_news(self.news)[0], {})
        self.process()
        self.models.version = 2
        self.process(limit=1)
        self.assertEqual(len(read_company_news(self.news, INN)["items"]), 1)
        self.assertEqual(read_company_news(self.news, "9900000024")["status"], "pending")

    def test_expired_evidence_is_archived_and_grounded_zero_is_visible(self):
        self.insert(DIRECT, day="2024-02-29")
        self.insert(GROUP, day="2025-02-28", url="https://example.test/group")
        assess = self.models.assess

        def neutral(*args, **kwargs):
            result = assess(*args, **kwargs)
            for decision in result["decisions"]:
                for item in decision["assessments"]:
                    item["impact"] = 0
            return result

        with patch.object(self.models, "assess", side_effect=neutral):
            self.process(as_of="2025-02-28")
        before = read_company_news(self.news, INN)
        self.assertEqual([x["impact"] for x in before["items"]], [0, 0])
        self.assertEqual(read_portfolio_news(self.news)[0][INN], {})
        self.assertEqual(self.process(as_of="2025-03-01")["processed_now"], 0)
        after = read_company_news(self.news, INN)["items"]
        self.assertEqual([(x["excerpt"], x["impact"]) for x in after], [(GROUP, 0)])
        with closing(sqlite3.connect(self.news)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM news_weighted_scores").fetchone()[0], 2)

    def test_risk_selection_ignores_display_limit_and_repeated_stories(self):
        original = self.insert(DIRECT, rank=2, day="2026-11-25")
        self.insert(DIRECT, rank=3, day="2026-11-26")
        self.insert(GROUP, day="2026-12-01")
        self.process()
        all_signals, _ = read_portfolio_news(self.news)
        selected, card = read_portfolio_news(self.news, inn=INN, limit=1)
        self.assertEqual(len(card["items"]), 1)
        self.assertEqual(selected[INN], all_signals[INN])
        self.assertAlmostEqual(selected[INN]["negative"]["impact"], -0.75)
        self.assertEqual(selected[INN]["positive"]["impact"], .5)
        self.assertEqual(read_portfolio_news(self.news, on_date=date(2026, 11, 24))[0], {})
        self.assertEqual(read_portfolio_news(self.news, on_date=date(2028, 1, 1))[0], {})
        with closing(sqlite3.connect(self.news)) as db, db:
            db.execute("UPDATE articles SET title='Компания получила грант' WHERE id=?", (original,))
            db.execute("UPDATE news_scores SET impact=.5 WHERE article_id=?", (original,))
        self.assertAlmostEqual(read_portfolio_news(self.news)[0][INN]["grant"]["impact"], 0.375)

    def test_second_parser_does_not_duplicate_active_llm_call(self):
        self.insert(DIRECT)
        started, release = threading.Event(), threading.Event()
        extract = self.models.extract

        def slow(article):
            started.set()
            if not release.wait(5):
                raise AssertionError("Проверка второго обработчика не завершилась")
            return extract(article)

        with patch.object(self.models, "extract", side_effect=slow), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.process)
            try:
                self.assertTrue(started.wait(5))
                competing = self.process()
                self.assertEqual((competing["processed_now"], competing["remaining"]), (0, 1))
            finally:
                release.set()
            self.assertEqual(first.result()["processed_now"], 1)
        self.assertEqual(len(self.models.calls), 1)
