"""Both production commands against a local publisher and chat-completions server."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from news_mvp.demo import DIRECT, INN, prepare
from news_mvp.funnel import REGISTRY_FIELDS
from news_mvp.parser import read_company_news


class LocalPublisherAndModel(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_body(self, mime, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/feed":
            self.send_body("application/rss+xml", f"""<rss version="2.0"
                xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
                <item><link>/articles/1</link><title>Потеря контракта</title>
                <pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>
                <content:encoded>{DIRECT}</content:encoded></item></channel></rss>""")
        elif self.path == "/articles/1":
            self.send_body("text/html", f"""<article><h1>Потеря контракта</h1>
                <time datetime="2026-12-01"></time><p>{DIRECT}</p></article>""")
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        payload = json.loads(request["messages"][1]["content"])
        self.server.requests.append(payload)
        if "events" not in payload:
            fields = dict.fromkeys(REGISTRY_FIELDS)
            fields.update(inn=INN, name="ООО «Учебная Аэрофото»")
            reply = {"events": [{"quote": DIRECT, "fact": DIRECT, "stage": "occurred", "scope": None,
                                 "subjects": [{"role": "поставщик", "fields": fields, "quote": DIRECT}]}]}
        else:
            case, = payload["events"]
            reply = {"decisions": [{"event_no": case["event_no"], "scope": "direct", "is_global": False,
                                    "quote": DIRECT, "assessments": [{"key": case["targets"][0]["key"],
                                                                       "impact": -1, "quote": DIRECT}]}]}
        content = json.dumps(reply, ensure_ascii=False)
        self.send_body("application/json", json.dumps({
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}]}))


class StreamCliTests(unittest.TestCase):
    def test_collection_without_model_then_parse_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(
                ("127.0.0.1", 0), LocalPublisherAndModel) as server:
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            root = Path(tmp)
            registry, _ = prepare(root)
            url = f"http://127.0.0.1:{server.server_port}"
            sources = root / "sources.json"
            sources.write_text(json.dumps([{"name": "Учебное издание", "url": url + "/feed", "rank": 2}]))
            db = root / "news.sqlite3"
            env = dict(os.environ, NEWS_LLM_BASE_URL=url + "/v1", NEWS_LLM_MODEL="fixture-model")
            def run(command, *args):
                result = subprocess.run([sys.executable, "-m", "news_mvp", command, "--db", str(db),
                                         "--registry", str(registry), *map(str, args)], env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return json.loads(result.stdout)
            run("collect", "--sources", sources)
            self.assertEqual(server.requests, [])
            self.assertEqual(read_company_news(db, INN)["status"], "pending")
            report = run("parse", "--provider", "openai-compatible", "--as-of", "2026-12-05")
            self.assertEqual(report["processed_now"], 1)
            item, = read_company_news(db, INN)["items"]
            self.assertEqual((item["excerpt"], item["source_rank"], item["raw_impact"]), (DIRECT, 2, -1))
            self.assertAlmostEqual(item["impact"], -0.75)
            run("collect", "--sources", sources)
            self.assertEqual(run("parse", "--provider", "openai-compatible",
                                 "--as-of", "2026-12-06")["processed_now"], 0)
            self.assertEqual(len(server.requests), 2)
