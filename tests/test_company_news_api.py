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
from news_mvp.collector import init_stream
from news_mvp.demo import DIRECT, FixtureModels, prepare
from news_mvp.parser import parse_pending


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
        self.path = Path(temporary.name) / "news.sqlite3"
        server.news_db = self.path
        self.inn = "9900000017"
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.url = self.base + "/api/company?source=registry&segment=potential&inn=" + self.inn
        database = patch("main.read_registry_portfolio", side_effect=self.registry_data)
        database.start()
        self.addCleanup(database.stop)

    def registry_data(self, *_args, **_kwargs):
        return {"source": "registry", "period_end": "2026-11-30", "products": [],
                "product_code": "auto", "rows": [{"inn": self.inn, "risk_score": 41}]}

    def company(self):
        with urlopen(self.url, timeout=5) as response:
            return json.load(response)["company"]

    def test_collection_not_yet_started_keeps_financial_card_and_creates_no_file(self):
        row = self.company()
        self.assertEqual(row["risk_score"], 41)
        self.assertEqual(row["news"], {"status": "pending", "items": [], "as_of": None})
        self.assertFalse(self.path.exists())

    def test_news_storage_error_is_distinct_from_no_matches(self):
        self.path.write_bytes(b"broken SQLite database")
        with patch.object(SilentHandler, "log_error") as log:
            row = self.company()
        self.assertEqual(row["news"]["status"], "unavailable")
        self.assertEqual(row["risk_score"], 41)
        self.assertTrue(any(isinstance(arg, sqlite3.Error) for arg in log.call_args.args))

    def test_registry_detail_uses_explicit_stream_and_does_not_change_frozen_index(self):
        registry, _ = prepare(self.path.parent)
        init_stream(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO articles(id,title,text,url,published_at,source,source_rank) "
                       "VALUES (?,?,?,?,?,?,?)", ("local", "Отмена контракта", DIRECT, "https://example.test/1",
                                                   "2026-12-01", "Тестовое издание", 4))
        models = FixtureModels()
        with patch.object(models, "settings", return_value={"provider": "unit-test"}):
            parse_pending(self.path, registry, models, as_of="2026-12-02")
        row = self.company()
        self.assertEqual(row["risk_score"], 41)
        self.assertEqual(row["news"]["status"], "ready")
        self.assertEqual(row["news"]["as_of"], "2026-12-02")
        self.assertEqual(row["news"]["items"], [{
            "title": "Отмена контракта", "url": "https://example.test/1",
            "source": "Тестовое издание", "published_at": "2026-12-01",
            "excerpt": DIRECT, "raw_impact": -1,
            "impact": -0.4, "source_rank": 4, "source_weight": 0.4, "scope": "direct"}])
        with patch("main.read_company_news") as read:
            with urlopen(self.base + "/api/portfolio/potential?source=registry") as response:
                listing = json.load(response)
            self.assertNotIn("news", listing["rows"][0])
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
