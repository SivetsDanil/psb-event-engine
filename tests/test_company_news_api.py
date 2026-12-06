import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from main import PortfolioHandler
from news_mvp.collector import init_stream
from news_mvp.demo import DIRECT, FixtureModels, prepare
from news_mvp.parser import parse_pending
from portfolio import workspace


class SilentHandler(PortfolioHandler):
    def log_message(self, fmt, *args):
        pass


class CompanyNewsApiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        server = ThreadingHTTPServer(("127.0.0.1", 0), SilentHandler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.path = Path(temporary.name) / "configured-stream.sqlite3"
        server.news_db = self.path
        self.inn = "9900000017"
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.url = self.base + "/api/company?source=registry&segment=potential&inn=" + self.inn
        self.registry, _ = prepare(self.path.parent)
        server.registry_db = self.registry
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.executescript("""
                CREATE TABLE features(inn TEXT PRIMARY KEY, revenue_sum REAL, expense_sum REAL,
                    has_tax_debt INTEGER, tax_debt_sum REAL, has_grants INTEGER, last_updated TEXT);
                CREATE TABLE raw_documents(inn TEXT, event_type TEXT, event_date TEXT);
                INSERT INTO features SELECT inn, 1000000, 1000000, 0, 0, 0, '2026-11-30' FROM companies;
                INSERT INTO raw_documents SELECT inn, 'revenue', '31.12.2025' FROM companies;
            """)
        self.base_score = self.company()["risk_score"]

    def company(self):
        with urlopen(self.url, timeout=5) as response:
            return json.load(response)["company"]

    def listing(self, params=""):
        with urlopen(self.base + "/api/portfolio/potential?source=registry&sort=risk" + params, timeout=5) as response:
            return json.load(response)

    def test_collection_not_yet_started_keeps_financial_card_and_creates_no_file(self):
        row = self.company()
        self.assertEqual(row["risk_score"], self.base_score)
        self.assertEqual(row["news"], {"status": "pending", "items": [], "as_of": None})
        self.assertFalse(self.path.exists())

    def test_news_storage_error_is_distinct_from_no_matches(self):
        self.path.write_bytes(b"broken SQLite database")
        with self.assertLogs("portfolio.registry", level="WARNING") as log:
            row = self.company()
        self.assertEqual(row["news"]["status"], "unavailable")
        self.assertEqual(row["risk_score"], self.base_score)
        self.assertIn("Ошибка чтения новостной базы", log.output[0])

    def publish_direct(self):
        day = (date.today() - timedelta(days=1)).isoformat()
        init_stream(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO articles(id,title,text,url,published_at,source,source_rank) "
                       "VALUES (?,?,?,?,?,?,?)", ("local", "Отмена контракта", DIRECT, "https://example.test/1",
                                                   day, "Тестовое издание", 4))
        models = FixtureModels()
        with patch.object(models, "settings", return_value={"provider": "unit-test"}):
            parse_pending(self.path, self.registry, models, as_of=day)
        return day

    def test_configured_live_stream_changes_card_and_portfolio_ranking(self):
        day = self.publish_direct()
        row = self.company()
        self.assertEqual(row["risk_base_score"], self.base_score)
        self.assertEqual(row["risk_news_delta_pp"], 9)
        self.assertEqual(row["risk_score"], round(self.base_score + 9, 2))
        self.assertEqual(row["news"]["status"], "ready")
        self.assertEqual(row["news"]["as_of"], day)
        self.assertEqual(row["news"]["items"], [{
            "title": "Отмена контракта", "url": "https://example.test/1",
            "source": "Тестовое издание", "published_at": day,
            "excerpt": DIRECT, "raw_impact": -1,
            "impact": -0.375, "source_rank": 4, "source_weight": 0.375, "scope": "direct"}])
        listing = self.listing()
        top = listing["rows"][0]
        self.assertEqual((listing["news_as_of"], top["inn"], top["risk_score"]), (day, self.inn, row["risk_score"]))
        self.assertEqual(top["risk_factors"]["news_impact"], 9)
        self.assertNotIn("news", top)

    def test_news_filter_finds_neutral_publication_before_limit_and_intersects_with_search(self):
        self.publish_direct()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE news_scores SET impact = 0")
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute("DELETE FROM features WHERE inn = ?", (self.inn,))
        self.assertEqual(self.company()["news"]["items"][0]["impact"], 0)
        with patch("portfolio.registry.LIMIT", 1):
            self.assertNotEqual(self.listing()["rows"][0]["inn"], self.inn)
            for query in ("", "&q=0000017"):
                result = self.listing("&has_news=1" + query)
                self.assertEqual([row["inn"] for row in result["rows"]], [self.inn])
                self.assertEqual(result["matched"], 1)
            self.assertEqual(self.listing("&has_news=1&q=9900000024")["rows"], [])
            self.assertEqual(self.listing("&has_news=0&q=9900000024")["rows"][0]["inn"], "9900000024")

        expired = (date.today() - timedelta(days=370)).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE articles SET published_at = ?", (expired,))
        self.assertEqual(self.company()["news"]["items"], [])
        self.assertEqual(self.listing("&has_news=1")["rows"], [])

    def test_news_filter_requires_publication_behind_workspace_signal(self):
        bare, unmatched = "9900000024", "9900000031"
        path = self.path.with_name("workspace.sqlite3")
        workspace.init(path, [self.inn, bare, unmatched], seed=False)
        workspace.add_trigger(path, code="contract", title="Контракт", kind="sales")
        workspace.process_news(path, inn=self.inn, text="Подписан контракт.")
        workspace.process_news(path, inn=unmatched, text="Поздравление с юбилеем.")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE news_signals SET contract = 1 WHERE inn = ?", (bare,))
        with patch.object(SilentHandler, "workspace_path", path):
            self.assertEqual(self.company()["signals"][0]["news"]["text"], "Подписан контракт.")
            result = self.listing("&has_news=1")
            self.assertEqual([row["inn"] for row in result["rows"]], [self.inn])


if __name__ == "__main__":
    unittest.main()
