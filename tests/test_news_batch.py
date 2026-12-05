import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from news_mvp.batch import company_news, run_batch
from news_mvp.corpus import collect_snapshot
from news_mvp.demo import DIRECT, GROUP, INN, FixtureModels, prepare
from news_mvp.funnel import load_registry


OTHER = "9900000024"
OUTSIDE = "9900000031"
AS_OF = "2026-12-05"
PAYER = f"ООО «Учебная Аэрофото» (ИНН {INN}) отдельно оценивает условия."
MIXED = GROUP + " " + PAYER


class MixedModels(FixtureModels):
    """Групповая возможность и особый случай одного из её участников."""

    def __init__(self):
        self.fail_group = False
        self.version = 1
        self.calls = []

    def settings(self):
        return {"test": "mixed", "version": self.version}

    def extract(self, article):
        self.calls.append(article["id"])
        if article["text"] != MIXED:
            return super().extract(article)
        event = super().extract({"text": GROUP})[0]
        subject = super().extract({"text": DIRECT})[0]["subjects"][0]
        subject.update(role="плательщик", quote=PAYER)
        event.update(quote=MIXED, subjects=[subject])
        return [event]

    def scope(self, article, event, targets, as_of):
        self.assert_no_members(targets)
        decision = super().scope(article, event, targets, as_of)
        if article["text"] == MIXED:
            decision["scope"] = "mixed"
        return decision

    @staticmethod
    def assert_no_members(targets):
        if any("inns" in target for target in targets):
            raise AssertionError("Состав группы попал в запрос к LLM")

    def impact(self, article, event, target, as_of):
        self.assert_no_members([target])
        if article["text"] == MIXED:
            if target["kind"] == "direct":
                return {"impact": None, "quote": None}
            if self.fail_group:
                raise RuntimeError("Временная ошибка последнего вызова модели")
            return {"impact": 0.5, "quote": GROUP}
        return super().impact(article, event, target, as_of)


class NewsBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.registry, self.jsonl = prepare(self.root)
        self.news = self.root / "news.sqlite3"

    def freeze(self):
        return collect_snapshot(self.news, jsonl_paths=[self.jsonl],
                                registry=load_registry(self.registry))

    def freeze_mixed(self):
        rows = [("Региональный конкурс", GROUP, "2026-11-29"),
                ("Условия конкурса", MIXED, "2026-11-30")]
        with self.jsonl.open("w", encoding="utf-8") as file:
            for idx, (title, text, day) in enumerate(rows):
                row = {"title": title, "text": text, "published_at": day,
                       "url": f"https://example.test/articles/{idx}"}
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.assertEqual(self.freeze()["articles"], 2)

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.news)) as db:
            return db.execute(sql, args).fetchall()

    def test_demo_snapshot_through_company_card(self):
        original_registry = self.registry.read_bytes()
        self.assertEqual(self.freeze()["articles"], 2)
        models = MixedModels()
        first = run_batch(self.news, self.registry, models, as_of=AS_OF, max_articles=1)
        self.assertEqual((first["total"], first["done"], first["remaining"]), (2, 1, 1))
        finished = run_batch(self.news, self.registry, models, as_of=AS_OF)
        self.assertIsNone(finished["error"])
        run = first["run_id"]
        self.assertEqual(finished["run_id"], run)
        self.assertEqual(finished["processed_now"], 1)
        direct, group = company_news(self.news, INN, run)
        self.assertEqual((direct["excerpt"], direct["impact"], direct["scope"]),
                         (DIRECT, -1, "direct"))
        self.assertEqual((group["excerpt"], group["impact"], group["scope"]),
                         (GROUP, 0.5, "group"))
        self.assertEqual(company_news(self.news, OTHER, run), [group])
        self.assertEqual(company_news(self.news, OUTSIDE, run), [])
        self.assertEqual(self.query("SELECT DISTINCT extraction FROM news_done"), [(None,)])
        self.assertEqual(self.registry.read_bytes(), original_registry)
        repeated = run_batch(self.news, self.registry, models, as_of=AS_OF)
        self.assertEqual(repeated["processed_now"], 0)
        self.assertEqual(len(models.calls), 2)

    def test_retry_after_second_target_fails_is_atomic_and_direct_null_overrides_group(self):
        self.freeze_mixed()
        models = MixedModels()
        models.fail_group = True
        failed = run_batch(self.news, self.registry, models, as_of=AS_OF)
        self.assertEqual(failed["error"]["title"], "Условия конкурса")
        self.assertEqual((failed["done"], failed["remaining"]), (1, 1))
        self.assertEqual(self.query("SELECT count(*) FROM news_scores WHERE article_id=?",
                                    (failed["error"]["article_id"],)), [(0,)])
        self.assertEqual(self.query("SELECT kind FROM news_audiences"), [("group",)])

        models.fail_group = False
        completed = run_batch(self.news, self.registry, models, as_of=AS_OF)
        self.assertEqual(completed["run_id"], failed["run_id"])
        self.assertEqual((completed["processed_now"], completed["done"], completed["error"]),
                         (1, 2, None))
        first_id, retry_id, last_id = models.calls
        self.assertNotEqual(first_id, retry_id)
        self.assertEqual(retry_id, last_id)
        run = completed["run_id"]
        self.assertEqual([x["title"] for x in company_news(self.news, INN, run)],
                         ["Региональный конкурс"])
        self.assertEqual([x["title"] for x in company_news(self.news, OTHER, run)],
                         ["Условия конкурса", "Региональный конкурс"])
        group_counts = self.query(
            """SELECT (SELECT count(*) FROM news_audiences WHERE kind='group'),
                      (SELECT count(*) FROM news_members m JOIN news_audiences a
                         ON a.id=m.audience_id WHERE a.kind='group'),
                      (SELECT count(*) FROM news_scores s JOIN news_audiences a
                         ON a.id=s.audience_id WHERE a.kind='group')""")
        self.assertEqual(group_counts, [(1, 2, 2)])

    def test_as_of_excludes_future_and_model_configuration_creates_new_run(self):
        self.freeze_mixed()
        models = MixedModels()
        early = run_batch(self.news, self.registry, models, as_of="2026-11-28")
        self.assertEqual(early["total"], 0)
        self.assertFalse(models.calls)
        dated = run_batch(self.news, self.registry, models, as_of="2026-11-29")
        self.assertEqual([row["published_at"] for row in company_news(
            self.news, OTHER, dated["run_id"])], ["2026-11-29"])
        models.version = 2
        newer = run_batch(self.news, self.registry, models, as_of="2026-11-29")
        self.assertEqual(len({result["run_id"] for result in (early, dated, newer)}), 3)
        self.assertEqual(newer["processed_now"], 1)
        self.assertEqual(company_news(self.news, OTHER, dated["run_id"]),
                         company_news(self.news, OTHER, newer["run_id"]))
        self.assertEqual(self.query("SELECT count(*) FROM news_members"), [(2,)])
