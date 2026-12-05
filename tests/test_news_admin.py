"""Integration of the admin API, feed worker, three model calls and company readout."""

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from main import PortfolioHandler
from news_mvp.demo import DIRECT, INN, prepare
from news_mvp.jobs import NewsJobs
from news_mvp.parser import read_company_news
from tests.test_news_stream_cli import LocalPublisherAndModel


class QuietHandler(PortfolioHandler):
    def log_message(self, fmt, *args):
        pass


class NewsAdminTests(unittest.TestCase):
    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry, _ = prepare(root)
        self.news = root / "news.sqlite3"
        stream = self.serve(LocalPublisherAndModel)
        stream.requests = []
        self.calls = stream.requests
        upstream = f"http://127.0.0.1:{stream.server_port}"
        env = patch.dict(os.environ, {"NEWS_LLM_BASE_URL": upstream + "/v1",
                                     "NEWS_LLM_PROVIDER": "openai-compatible", "NEWS_LLM_MODEL": "integration-test"})
        env.start()
        self.addCleanup(env.stop)
        sources = root / "local.json"
        sources.write_text(json.dumps([{"name": "Учебное издание", "url": upstream + "/feed", "rank": 2}]))
        admin = self.serve(QuietHandler)
        admin.news_db, admin.registry_db = self.news, self.registry
        admin.news_jobs = NewsJobs(self.news, self.registry, sources_path=sources)
        admin.news_jobs.start()
        self.addCleanup(admin.news_jobs.close)
        self.base = f"http://127.0.0.1:{admin.server_port}"

    def call(self, endpoint="/api/admin/news", payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.base + endpoint, data=data,
                          headers={"Content-Type": "application/json", **(headers or {})})
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response)

    def test_from_manual_job_to_visible_weighted_company_estimate(self):
        # The upstream test publisher uses a fixed date in its response. Freeze only the
        # publication cutoff so this test continues to exercise the 12-month card window.
        import datetime
        class DateAtFixture(datetime.date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 5)
        with patch("news_mvp.parser.date", DateAtFixture):
            self.assertIsNone(self.call()[1]["latest_estimate"])
            self.assertEqual(self.call("/api/admin/news/run", {})[0], 202)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                _, state = self.call()
                if not state["running"]:
                    break
                time.sleep(0.02)
        self.assertEqual(state["last_job"]["status"], "success", state)
        counts = state["last_job"]["parsing"]
        self.assertEqual([counts[k] for k in ("processed", "scored_articles", "estimates")], [1, 1, 1])
        self.assertEqual(len(self.calls), 3)
        example = state["latest_estimate"]
        self.assertEqual((example["inn"], example["excerpt"]), (INN, DIRECT))
        self.assertAlmostEqual(example["impact"], -2/3)
        with urlopen(self.base + example["company_url"]) as card:
            q = parse_qs(urlsplit(card.url).query)
            self.assertIn(q["segment"][0], ("current", "potential"))
            self.assertEqual(q["inn"], [INN])
        self.assertEqual(read_company_news(self.news, INN)["items"][0]["impact"], example["impact"])

    def test_schedule_and_rejected_mutations(self):
        self.assertFalse(self.call()[1]["enabled"])
        state = self.call("/api/admin/news/schedule", {"enabled": True})[1]
        self.assertTrue(state["enabled"])
        self.assertEqual(state["interval_hours"], 12)
        self.assertIsNotNone(state["next_run_at"])
        for payload, headers, code in (({"enabled": 1}, {}, 400),
                ({"enabled": False}, {"Origin": "https://example.invalid"}, 403),
                ({"enabled": False}, {"Content-Type": "text/plain"}, 415)):
            with self.subTest(payload=payload, headers=headers), self.assertRaises(HTTPError) as err:
                self.call("/api/admin/news/schedule", payload, headers)
            err.exception.close()
            self.assertEqual(err.exception.code, code)
        self.assertTrue(self.call()[1]["enabled"])
        self.assertIsNone(self.call("/api/admin/news/schedule", {"enabled": False})[1]["next_run_at"])

    def test_change_profile_persist_without_calling_model_or_reusing_bank_token(self):
        manager = NewsJobs(self.news, self.registry)
        endpoint = "/api/admin/news/model"
        profile = {"provider": "openai-compatible", "model": "qwen-news",
                   "base_url": "http://127.0.0.1:18082/v1", "key_env": ""}
        with patch.dict(os.environ, {"NEWS_LLM_API_KEY": "bank-test", "NEWS_API_KEY_TEST": "cloud-test"}):
            self.assertEqual(self.call()[1]["model_profile"], {"provider": "environment"})
            _, state = self.call(endpoint, profile)
            self.assertEqual(state["model_profile"], profile)
            self.assertTrue(state["model"]["configured"])
            self.assertIsNone(manager.configured_models().api_key)
            local = manager.configured_models()
            profile.update(base_url="https://models.example.org/v1", key_env="NEWS_API_KEY_TEST")
            _, state = self.call(endpoint, profile)
            self.assertNotIn("cloud-test", json.dumps(state))
            self.assertNotIn("bank-test", json.dumps(state))
            hosted = manager.configured_models()
            self.assertEqual(hosted.api_key, "cloud-test")
            self.assertEqual(hosted.prompts, local.prompts)
            for change in ({"key_env": "NEWS_LLM_API_KEY"}, {"api_key": "do-not-store"},
                           {"base_url": "http://models.example.org/v1"},
                           {"base_url": "https://models.example.org/v1?key=do-not-store"}):
                with self.subTest(change=change), self.assertRaises(HTTPError) as error:
                    self.call(endpoint, {**profile, **change})
                self.assertEqual(error.exception.code, 400)
                self.assertNotIn(b"do-not-store", error.exception.read())
                error.exception.close()
                self.assertEqual(manager.model_profile(), profile)
            reloaded = NewsJobs(self.news, self.registry)
            self.assertEqual(reloaded.model_profile(), profile)
            self.assertFalse(self.calls)
            self.call(endpoint, {"provider": "environment"})
            self.assertEqual(reloaded.configured_models().api_key, "bank-test")

    def test_fixed_public_qwen_profile_is_shared_with_cli(self):
        from news_mvp.__main__ import arguments, configured_models, news_model_status
        from news_mvp.gradio_qwen import MODEL_ID
        from news_mvp.model_profile import models_from_profile, saved_profile
        profile = {"provider": "qwen-demo"}
        endpoint = "/api/admin/news/model"
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network call")):
            self.assertEqual(configured_models("qwen-demo").provider, "qwen-demo")
            with patch.dict(os.environ, {"NEWS_LLM_PROVIDER": "qwen-demo"}):
                self.assertEqual(news_model_status()["model"], MODEL_ID)
        code, state = self.call(endpoint, profile)
        self.assertEqual(code, 200)
        self.assertEqual(state["model"]["model"], MODEL_ID)
        self.assertIn("публичный Space", state["model"]["note"])
        self.assertEqual(saved_profile(self.news), profile)
        self.assertEqual(models_from_profile(saved_profile(self.news)).provider, "qwen-demo")
        self.assertEqual(arguments(["parse", "--provider", "qwen-demo"]).provider, "qwen-demo")
        self.assertFalse(self.calls)
        with self.assertRaises(HTTPError) as err:
            self.call(endpoint, {**profile, "base_url": "https://example.org"})
        self.assertEqual(err.exception.code, 400)
        err.exception.close()

if __name__ == "__main__":
    unittest.main()
