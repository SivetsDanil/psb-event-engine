import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from main import PortfolioHandler
from news_mvp.collector import poll_sources
from news_mvp.demo import FixtureModels, INN, prepare
from news_mvp.funnel import load_registry
from news_mvp.parser import parse_pending, read_company_news, refresh_stored_weights
from portfolio import workspace


NEUTRAL_INN = "9900000024"
OTHER_INN = "9900000031"
OLD = f"Компания с ИНН {OTHER_INN} обновила ассортимент диванов."
SALE = f"Компания с ИНН {INN} продала партию диванов."
OTHER = f"Компания с ИНН {OTHER_INN} продлила аренду офиса."
NEUTRAL = f"Компания с ИНН {NEUTRAL_INN} сохранила прежнюю цену дивана."
UNRELATED = "В выставочном зале показали новые диваны."


class EventModels(FixtureModels):
    """Verified company facts in a small feed, including two events in one story."""

    def __init__(self):
        self.calls = []
        self.assessment_batches = []

    def settings(self):
        return {"provider": "unit-test"}

    def extract(self, article):
        self.calls.append(article["id"])
        events = []
        for quote, inn in [(OLD, OTHER_INN), (SALE, INN), (OTHER, OTHER_INN), (NEUTRAL, NEUTRAL_INN)]:
            if quote in article["text"]:
                subject = {"quote": quote, "fields": {"inn": inn}, "role": "компания"}
                events.append({"quote": quote, "fact": quote, "stage": "occurred",
                               "subjects": [subject], "scope": None})
        return events

    def assess(self, article, events, as_of, *, heartbeat=None):
        self.assessment_batches.append([case["event"]["quote"] for case in events])
        response = super().assess(article, events, as_of)
        for decision in response["decisions"]:
            for item in decision["assessments"]:
                item["impact"] = 0 if decision["quote"] == NEUTRAL else 0.5
        return response


class NewsTriggerFlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.registry_path, _ = prepare(root)
        self.registry = load_registry(self.registry_path)
        self.app, self.news = root / "app.sqlite3", root / "news.sqlite3"
        workspace.init(self.app, self.registry.by_inn, seed=False)
        self.models = EventModels()
        self.source = {"name": "Дайджест", "url": "https://news.test/feed", "rank": 3}
        self.entries = {}

    def add_category(self):
        workspace.add_trigger(self.app, code="furniture", title="Мебель", keywords="диван", kind="sales")

    def collect(self):
        def fetch(url, source_url, headers):
            feed = "".join(f'<entry><link href="/{slug}"/><title>Сводка</title>'
                           f'<published>2026-12-01</published><content>{body}</content></entry>'
                           for slug, body in self.entries.items())
            return ("<feed>" + feed + "</feed>").encode(), "utf-8", url, {}
        return poll_sources(self.news, [self.source], registry=self.registry, fetch=fetch,
                            triggers=workspace.list_triggers(self.app))

    def parse(self):
        return parse_pending(self.news, self.registry_path, self.models,
                             as_of="2026-12-02", workspace_path=self.app)

    def test_existing_scores_and_delivered_cells_upgrade_without_inference(self):
        self.add_category()
        self.source["rank"] = 2
        self.entries = {"sales": SALE}
        self.collect()
        current = self.parse()["run_id"]
        with closing(sqlite3.connect(self.news)) as db, db:
            settings = json.loads(db.execute("SELECT settings FROM news_runs WHERE id=?", (current,)).fetchone()[0])
            settings["source_weight"] = "2/(1+rank)"
            payload = json.dumps(settings, ensure_ascii=False, sort_keys=True)
            legacy = hashlib.sha256(payload.encode()).hexdigest()
            db.execute("INSERT INTO news_runs (id,settings) VALUES (?,?)", (legacy, payload))
            for table in ("news_scores", "news_done", "news_stream_active", "news_stream_requested",
                          "news_trigger_delivery"):
                db.execute(f"UPDATE {table} SET run_id=? WHERE run_id=?", (legacy, current))
            db.execute("DELETE FROM news_runs WHERE id=?", (current,))
            db.execute("DROP VIEW news_weighted_scores")
            db.execute("""CREATE VIEW news_weighted_scores AS
                          SELECT s.impact * 2.0 / (1 + a.source_rank) AS impact
                          FROM news_scores s JOIN articles a ON a.id=s.article_id""")
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("UPDATE news_signals SET furniture=? WHERE inn=?", (1 / 3, INN))

        # Read-only consumers can open frozen databases without upgrading them.
        self.assertEqual(read_company_news(self.news, INN)["items"][0]["impact"], .375)
        refresh_stored_weights(self.news, self.app)
        with closing(sqlite3.connect(self.news)) as db:
            self.assertEqual(db.execute("SELECT impact FROM news_weighted_scores").fetchone()[0], .375)
        self.assertEqual(workspace.company_signals(self.app, INN)[0]["score"], .375)
        report = self.parse()
        self.assertEqual((report["run_id"], report["processed_now"], len(self.models.calls)), (legacy, 0, 1))

    def test_new_category_only_applies_to_new_articles_and_their_confirmed_companies(self):
        self.entries = {"old": OLD, "old-filtered": UNRELATED}
        before = self.collect()
        self.assertEqual((before["articles"], before["filtered"]), (1, 1))
        initial = self.parse()
        self.assertEqual(initial["processed_now"], 1)
        old_story = read_company_news(self.news, OTHER_INN)["items"][0]
        self.add_category()
        self.assertEqual(workspace.list_triggers(self.app, with_counts=True)[0]["filled"], 0)
        self.entries.update({"old-copy": OLD, "sales": SALE + " " + OTHER, "neutral": NEUTRAL,
                        "no-company": "Сегодня: " + UNRELATED,
                        "off-topic": OTHER + " Анонс выставки: " + UNRELATED})
        stats = self.collect()
        self.assertEqual((stats["articles"], stats["duplicates"], stats["filtered"]), (4, 1, 0))
        after = self.parse()
        self.assertEqual(self.models.assessment_batches.count([SALE, OTHER]), 1)
        self.assertNotIn([SALE], self.models.assessment_batches)
        self.assertEqual((after["run_id"], after["processed_now"], after["failed_attempts"]),
                         (initial["run_id"], 4, 0))
        counts = workspace.list_triggers(self.app, with_counts=True)[0]
        self.assertEqual((counts["filled"], counts["rows"]), (2, 3))
        for inn, expected, slug in [(INN, 0.25, "sales"), (NEUTRAL_INN, 0, "neutral")]:
            signals = workspace.company_signals(self.app, inn)
            self.assertEqual([(s["code"], s["score"]) for s in signals], [("furniture", expected)])
            self.assertEqual(signals[0]["news"]["source_url"], "https://news.test/" + slug)
        self.assertEqual(workspace.company_signals(self.app, OTHER_INN), [])
        self.assertIn(old_story, read_company_news(self.news, OTHER_INN)["items"])
        self.assertEqual(self.collect()["articles"], 0)
        self.assertEqual(self.parse()["processed_now"], 0)
        self.assertEqual(len(self.models.calls), len(set(self.models.calls)))
        self.assertEqual(len(self.models.calls), 5)

    def test_delivery_recovers_after_workspace_commit_and_updates_corrected_source_rank(self):
        self.add_category()
        self.entries = {"sales": SALE}
        self.collect()
        write = workspace.apply_stream_signals

        def interrupted(*args, **kwargs):
            write(*args, **kwargs)
            raise OSError("delivery interrupted after workspace commit")

        with patch.object(workspace, "apply_stream_signals", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "delivery interrupted"):
                self.parse()
        saved = workspace.company_signals(self.app, INN)
        self.assertEqual(saved[0]["score"], 0.25)
        self.assertEqual(self.parse()["processed_now"], 0)
        self.assertEqual(workspace.company_signals(self.app, INN), saved)

        self.source = {"name": "Первоисточник", "url": "https://primary.test/feed", "rank": 1}
        self.assertEqual(self.collect()["duplicates"], 1)
        self.assertEqual(self.parse()["processed_now"], 0)
        signals = workspace.company_signals(self.app, INN)
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0]["score"], signals[0]["news"]["source_url"]),
                         (0.5, "https://primary.test/sales"))
        self.assertEqual(workspace.list_triggers(self.app, with_counts=True)[0]["filled"], 1)
        self.assertEqual(len(self.models.calls), 1)

    def test_api_distinguishes_collected_processed_and_confirmed(self):
        self.add_category()
        handler = type("Handler", (PortfolioHandler,), {"workspace_path": self.app, "log_message": lambda *args: None})
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            server.news_db = self.news
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def counts():
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/admin/triggers", timeout=5) as reply:
                    trigger, = json.load(reply)["triggers"]
                return trigger["collected_articles"], trigger["processed_articles"], trigger["filled"]

            try:
                self.assertEqual(counts(), (0, 0, 0))
                self.assertFalse(self.news.exists())
                self.entries.update({"sale": SALE, "unrelated": UNRELATED})
                self.collect()
                self.assertEqual(counts(), (2, 0, 0))
                self.parse()
                self.assertEqual(counts(), (2, 2, 1))
                with closing(sqlite3.connect(self.news)) as db, db:
                    db.execute("INSERT INTO news_runs (id,settings) VALUES ('new-profile','{}')")
                    db.execute("UPDATE news_stream_requested SET run_id='new-profile' WHERE slot='live'")
                self.assertEqual(counts(), (2, 0, 1))
                with closing(sqlite3.connect(self.news)) as db, db:
                    db.execute("UPDATE news_stream_requested SET slot='fixture'")
                    db.execute("UPDATE news_stream_active SET slot='fixture'")
                self.assertEqual(counts(), (2, 0, 1))
                server.news_db = self.news.parent
                self.assertEqual(counts(), (None, None, 1))
            finally:
                server.shutdown()
