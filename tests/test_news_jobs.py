import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from news_mvp.jobs import NewsJobs


HOURS_12 = 12 * 3600


class NewsJobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = 1_800_000_000
        self.jobs = self.manager()
        self.collection = {"articles": 2, "discovered": 9, "failures": 0, "errors": []}

    def manager(self):
        manager = NewsJobs(self.root / "news.sqlite3", self.root / "registry.sqlite3",
                           batch_size=2, clock=lambda: self.now)
        self.addCleanup(manager.close)
        return manager

    def finished(self, manager=None):
        manager = manager or self.jobs
        until = time.monotonic() + 5
        while time.monotonic() < until:
            state = manager.status()
            if state["last_job"] and not state["running"]:
                return state
            time.sleep(.01)
        self.fail("job did not finish")

    def test_manual_run_executes_batches_and_distinguishes_numeric_scores(self):
        reports = [
            {"processed_now": 2, "scored_articles_now": 1, "estimates_now": 3,
             "failed_attempts": 0, "remaining": 1, "error": None},
            {"processed_now": 1, "scored_articles_now": 0, "estimates_now": 0,
             "failed_attempts": 0, "remaining": 0, "error": None},
        ]
        with patch.object(self.jobs, "_collect", return_value=self.collection), \
             patch("news_mvp.__main__.configured_models"), \
             patch("news_mvp.jobs.parse_pending", side_effect=reports) as parse:
            self.assertTrue(self.jobs.run_now()[0])
            job = self.finished()["last_job"]
        self.assertEqual(job["trigger"], "manual")
        self.assertEqual(job["status"], "success")
        self.assertEqual(job["parsing"], {"processed": 3, "scored_articles": 1, "estimates": 3,
                                         "remaining": 0})
        self.assertEqual([call.kwargs["limit"] for call in parse.call_args_list], [2, 1])

    def test_model_configuration_error_does_not_discard_successful_collection(self):
        with patch.object(self.jobs, "_collect", return_value=self.collection), \
             patch("news_mvp.__main__.configured_models", side_effect=ValueError("Укажите NEWS_LLM_BASE_URL")):
            self.jobs.run_now()
            job = self.finished()["last_job"]
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["collection"]["articles"], 2)
        self.assertIsNone(job["parsing"])
        self.assertIn("NEWS_LLM_BASE_URL", job["error"])

    def test_partial_run_keeps_article_errors_and_distinguishes_sites_from_requests(self):
        errors = [{"article_id": "a", "message": "Слишком длинная инструкция"},
                  {"article_id": "b", "message": "Модель недоступна"}]
        report = {"processed_now": 0, "scored_articles_now": 0, "estimates_now": 0, "remaining": 10,
                  "failed_attempts": 2, "errors": errors, "error": errors[0], "provider_unavailable": True}
        collection = dict(self.collection, sources=10, polled=10, failures=24, failed_publishers=6)
        with patch.object(self.jobs, "_collect", return_value=collection), \
             patch("news_mvp.__main__.configured_models"), \
             patch("news_mvp.jobs.parse_pending", return_value=report) as parse:
            self.jobs.run_now()
            job = self.finished()["last_job"]
        self.assertEqual(job["status"], "partial")
        self.assertIn("Сайтов с ошибками: 6 из 10", job["error"])
        self.assertEqual(job["parsing"]["errors"], errors)
        parse.assert_called_once()

    def test_running_job_keeps_selected_model_after_switch(self):
        first = {"provider": "ollama", "base_url": "http://localhost:11434", "model": "qwen:first"}
        self.jobs.set_model_profile(first)
        release, inside = threading.Event(), threading.Event()

        def wait_for_switch():
            inside.set()
            release.wait(5)
            return self.collection

        with patch.object(self.jobs, "_collect", side_effect=wait_for_switch), \
             patch("news_mvp.jobs.parse_pending", return_value={
                 "processed_now": 0, "scored_articles_now": 0, "estimates_now": 0,
                 "remaining": 0, "failed_attempts": 0, "error": None}) as parse:
            self.assertTrue(self.jobs.run_now()[0])
            try:
                self.assertTrue(inside.wait(5))
                self.jobs.set_model_profile({**first, "model": "qwen:second"})
            finally:
                release.set()
            self.assertEqual(self.finished()["last_job"]["model_profile"]["model"], "qwen:first")
        self.assertEqual(parse.call_args.args[2].models["extract"], "qwen:first")
        self.assertEqual(self.manager().configured_models().models["extract"], "qwen:second")

    def test_collector_error_does_not_prevent_parsing_preexisting_news(self):
        with patch.object(self.jobs, "_collect", side_effect=ValueError("каталог недоступен")), \
             patch("news_mvp.__main__.configured_models"), \
             patch("news_mvp.jobs.parse_pending", return_value={
                 "processed_now": 1, "scored_articles_now": 1, "estimates_now": 1,
                 "remaining": 0, "failed_attempts": 0, "error": None}):
            self.jobs.run_now()
            job = self.finished()["last_job"]
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["parsing"]["estimates"], 1)
        self.assertIn("каталог", job["error"])

    def test_prior_source_backoff_and_model_backoff_are_visible(self):
        off = dict(self.collection, sources=5, polled=3)
        with patch.object(self.jobs, "_collect", return_value=off), \
             patch("news_mvp.__main__.configured_models"), \
             patch("news_mvp.jobs.parse_pending", return_value={
                 "processed_now": 0, "scored_articles_now": 0, "estimates_now": 0,
                 "remaining": 1, "failed_attempts": 0, "error": None}) as parse:
            self.jobs.run_now()
            job = self.finished()["last_job"]
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["parsing"]["remaining"], 1)
        self.assertIn("отложенным опросом", job["error"])
        parse.assert_called_once()

    def test_schedule_persists_single_catchup_and_prevents_manual_overlap(self):
        initial = self.jobs.status()
        self.assertFalse(initial["enabled"])
        self.assertIsNone(initial["next_run_at"])
        first = self.jobs.set_schedule(True)
        self.now += 3 * HOURS_12 + 120
        self.assertEqual(self.jobs.set_schedule(True)["next_run_at"], first["next_run_at"])

        release, inside = threading.Event(), threading.Event()

        def collect():
            inside.set()
            release.wait(5)
            return self.collection

        scheduled = self.manager()
        with patch.object(scheduled, "_collect", side_effect=collect) as call, \
             patch.object(scheduled, "_parse", return_value=None):
            scheduled.start()
            try:
                self.assertTrue(inside.wait(5))
                state = self.jobs.status()
                self.assertTrue(state["running"])
                self.assertEqual(state["last_job"]["trigger"], "scheduled")
                self.assertNotEqual(state["next_run_at"], first["next_run_at"])
                self.assertFalse(self.jobs.run_now()[0])
                self.assertFalse(scheduled.run_now()[0])
                self.assertFalse(self.jobs._launch("scheduled"))
            finally:
                release.set()
            self.assertEqual(self.finished(scheduled)["last_job"]["status"], "success")
            self.assertFalse(scheduled._launch("scheduled"))
            call.assert_called_once()
        scheduled.close()
        self.assertTrue(self.jobs.status()["enabled"])
        self.assertIsNone(self.jobs.set_schedule(False)["next_run_at"])
        self.assertFalse(self.manager().status()["enabled"])

    def test_process_crash_releases_lock_and_reports_interruption(self):
        code = """
import os,sys,threading
from news_mvp.jobs import NewsJobs
jobs=NewsJobs(sys.argv[1], sys.argv[2])
entered=threading.Event()
def block():
    entered.set()
    threading.Event().wait(30)
jobs._collect=block
assert jobs.run_now()[0] and entered.wait(4)
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", code, str(self.jobs.news_db), str(self.jobs.registry_db)],
                       check=True, timeout=8)
        self.assertEqual(self.jobs.status()["last_job"]["status"], "interrupted")
        with patch.object(self.jobs, "_collect", return_value=self.collection), \
             patch.object(self.jobs, "_parse", return_value=None):
            self.assertTrue(self.jobs.run_now()[0])
            self.assertEqual(self.finished()["last_job"]["status"], "success")


if __name__ == "__main__":
    unittest.main()
