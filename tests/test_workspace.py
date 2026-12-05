import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import main
from portfolio import workspace
from portfolio.registry import REGISTRY, read_registry_portfolio

GRAN, INTEGRATOR = "7451461159", "5321199852"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "app.sqlite3"
        workspace.init(self.path, [GRAN, INTEGRATOR], seed=False)

    def tearDown(self):
        self.folder.cleanup()

    def column(self, code):
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute(f'SELECT inn, "{code}" FROM news_signals'))

    def test_new_trigger_adds_null_column_for_every_inn(self):
        trigger = workspace.add_trigger(self.path, code="grant_win", title="Получен грант", kind="sales",
                                        keywords="грант, субсиди", default_score=None)
        self.assertEqual(trigger["rows_with_null"], 2)
        self.assertEqual(trigger["default_score"], 1.0)
        self.assertEqual(self.column("grant_win"), {GRAN: None, INTEGRATOR: None})
        listed = workspace.list_triggers(self.path, with_counts=True)
        self.assertEqual([(t["code"], t["filled"], t["rows"]) for t in listed], [("grant_win", 0, 2)])

    def test_bad_or_duplicate_codes_are_rejected_without_changes(self):
        workspace.add_trigger(self.path, code="grant_win", title="Грант", kind="sales")
        # Имена колонок SQLite не различают регистр, поэтому код приводится к строчным до проверки.
        for code in ("grant_win", "GRANT_WIN", "inn", "1grant", 'x"; DROP TABLE feedback; --', ""):
            with self.subTest(code=code), self.assertRaises(workspace.WorkspaceError):
                workspace.add_trigger(self.path, code=code, title="Повтор", kind="sales")
        with self.assertRaises(workspace.WorkspaceError):
            workspace.add_trigger(self.path, code="zero", title="Ноль", kind="risk", default_score=0)
        self.assertEqual(len(workspace.list_triggers(self.path)), 1)

    def test_news_fills_only_matching_triggers_of_its_company(self):
        workspace.add_trigger(self.path, code="tender", title="Тендер", kind="sales", keywords="выиграл")
        workspace.add_trigger(self.path, code="court", title="Взыскание", kind="risk", keywords="взыск")
        result = workspace.process_news(self.path, inn=GRAN, text="НПО ВЫИГРАЛО? Нет: компания Выиграла тендер.")
        self.assertEqual([(s["code"], s["score"], s["keywords"]) for s in result["signals"]], [("tender", 1.0, ["выиграл"])])
        self.assertEqual(self.column("tender"), {GRAN: 1.0, INTEGRATOR: None})
        self.assertEqual(self.column("court"), {GRAN: None, INTEGRATOR: None})
        signals = workspace.company_signals(self.path, GRAN)
        self.assertEqual(signals[0]["news"]["text"], "НПО ВЫИГРАЛО? Нет: компания Выиграла тендер.")
        self.assertEqual(list(workspace.signal_summary(self.path)), [GRAN])

    def test_model_scores_are_validated_and_stored(self):
        workspace.add_trigger(self.path, code="court", title="Взыскание", kind="risk")
        workspace.process_news(self.path, inn=INTEGRATOR, text="Решение суда", scores={"court": -0.6})
        self.assertEqual(self.column("court")[INTEGRATOR], -0.6)
        for kwargs in ({"inn": INTEGRATOR, "text": "x", "scores": {"court": 2}},
                       {"inn": INTEGRATOR, "text": "x", "scores": {"missing": 1}},
                       {"inn": "0000000000", "text": "x"}, {"inn": "12", "text": "x"}, {"inn": GRAN, "text": " "},
                       {"inn": GRAN, "text": "x", "source_url": "ftp://bad"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(workspace.WorkspaceError):
                workspace.process_news(self.path, **kwargs)
        self.assertEqual(len(workspace.recent_news(self.path)), 1)

    def test_title_without_keywords_matches_future_news_only(self):
        workspace.process_news(self.path, inn=GRAN, text="Мягкая мебель поступила вчера.")
        trigger = workspace.add_trigger(self.path, code="furniture", title="Мягкая мебель", kind="sales")
        self.assertEqual(trigger["keywords"], ["мягкая мебель"])
        self.assertEqual(self.column("furniture"), {GRAN: None, INTEGRATOR: None})
        self.assertEqual(workspace.recent_news(self.path)[0]["signals"], {})
        self.assertEqual(workspace.matching_triggers([trigger], "Сегодня — МЯГКАЯ\nМЕБЕЛЬ"),
                         {"furniture": ["мягкая мебель"]})
        workspace.process_news(self.path, inn=INTEGRATOR, text="Новая мягкая мебель уже в продаже.")
        self.assertEqual(self.column("furniture"), {GRAN: None, INTEGRATOR: 1.0})
        title = "Присуждение премии регионального конкурса производителей мягкой мебели"
        awards = workspace.add_trigger(self.path, code="awards", title=title, kind="sales")
        self.assertIn("awards", workspace.matching_triggers([awards], title))

    def test_stream_retry_rank_correction_and_out_of_order_publication(self):
        workspace.add_trigger(self.path, code="sales_topic", title="Продажи", kind="sales")
        workspace.add_trigger(self.path, code="court", title="Суд", kind="risk")
        publication = dict(article_id="article1", published_at="2025-12-03", text="Итоги торгов",
                           source_url="https://example.org/a")
        impacts = {GRAN: {"sales_topic": 0.0, "court": -0.5}, INTEGRATOR: {"sales_topic": 0.5}}
        for _ in range(2):
            workspace.apply_stream_signals(self.path, **publication, signals_by_inn=impacts)
        with workspace.reading(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM stream_trigger_articles").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM trigger_signal_sources").fetchone()[0], 3)
        self.assertEqual({t["code"]: t["filled"] for t in workspace.list_triggers(self.path, with_counts=True)},
                         {"court": 1, "sales_topic": 2})
        workspace.apply_stream_signals(self.path, **publication, signals_by_inn={GRAN: {"court": -0.75}})
        earlier = dict(publication, article_id="article2", published_at="2025-12-02", text="Более ранняя новость")
        workspace.apply_stream_signals(self.path, **earlier, signals_by_inn={GRAN: {"court": 1.0}})
        self.assertEqual(self.column("court"), {GRAN: -0.75, INTEGRATOR: None})
        self.assertEqual(self.column("sales_topic"), {GRAN: 0.0, INTEGRATOR: 0.5})
        for signal in workspace.company_signals(self.path, GRAN):
            self.assertEqual(signal["news"]["text"], "Итоги торгов")
        workspace.process_news(self.path, inn=GRAN, text="Уточнение", scores={"court": -0.9},
                               published_at="2025-12-04")
        workspace.apply_stream_signals(self.path, **publication, signals_by_inn=impacts)
        court = next(s for s in workspace.company_signals(self.path, GRAN) if s["code"] == "court")
        self.assertEqual((court["score"], court["news"]["text"]), (-0.9, "Уточнение"))

    def test_legacy_signal_keeps_its_value_and_source_after_upgrade(self):
        workspace.add_trigger(self.path, code="court", title="Суд", kind="risk")
        with workspace.writing(self.path) as db:
            db.execute("UPDATE news_signals SET court=-0.5 WHERE inn=?", (GRAN,))
            db.execute("""INSERT INTO news_items (inn,text,received_at,method,signals)
                          VALUES (?, 'Сообщение из прежней базы', '2025-11-28T13:00:00+00:00', 'scores', ?)""",
                       (GRAN, '{"court":-0.5}'))
        workspace.process_news(self.path, inn=GRAN, text="Задержавшееся сообщение", scores={"court": 0.1},
                               published_at="2025-08-01")
        workspace.apply_stream_signals(self.path, article_id="old", published_at="2025-10-10",
                                       text="Старое решение", source_url=None, signals_by_inn={GRAN: {"court": -1}})
        signal, = workspace.company_signals(self.path, GRAN)
        self.assertEqual((signal["score"], signal["news"]["text"]), (-0.5, "Сообщение из прежней базы"))

    def test_feedback_keeps_history_and_reports_latest_mark(self):
        first = workspace.save_feedback(self.path, inn=GRAN, segment="current", product_code=None,
                                        advice="Плановый мониторинг", useful=True)
        second = workspace.save_feedback(self.path, inn=GRAN, segment="current", product_code=None,
                                         advice="Плановый мониторинг", useful=False)
        workspace.comment_feedback(self.path, feedback_id=second, comment="Клиент уже на мониторинге")
        latest = workspace.latest_feedback(self.path, "current", None)
        self.assertEqual((latest[GRAN]["id"], latest[GRAN]["useful"]), (second, False))
        report = workspace.feedback_report(self.path)
        self.assertEqual(report["summary"], {"total": 1, "useful": 0, "not_useful": 1})
        self.assertEqual([row["id"] for row in report["rows"]], [second, first])
        self.assertIn("Клиент уже на мониторинге", workspace.feedback_csv(self.path).decode("utf-8-sig"))
        with self.assertRaises(workspace.WorkspaceError):
            workspace.save_feedback(self.path, inn=GRAN, segment="current", product_code=None, advice="x", useful="yes")

    def test_first_start_creates_case_triggers_once(self):
        path = Path(self.folder.name) / "seeded.sqlite3"
        workspace.init(path, [GRAN])
        workspace.init(path, [GRAN, INTEGRATOR])
        codes = [t["code"] for t in workspace.list_triggers(path)]
        self.assertEqual(len(codes), len(workspace.DEFAULT_TRIGGERS))
        self.assertEqual(workspace.stats(path)["rows"], 2)


@unittest.skipUnless(REGISTRY.is_file(), "нужна выгрузка data/drones.db")
class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        handler = type("Handler", (main.PortfolioHandler,), {"workspace_path": Path(cls.folder.name) / "app.sqlite3",
                                                             "log_message": lambda *args: None})
        workspace.init(handler.workspace_path, [GRAN, INTEGRATOR])
        cls.workspace = handler.workspace_path
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def call(self, path, body=None, content_type="application/json"):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=data, headers={"Content-Type": content_type} if data else {})
        try:
            with urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_trigger_news_feedback_round_trip(self):
        status, body = self.call("/api/admin/triggers", {"code": "new_branch", "title": "Новый филиал", "kind": "sales",
                                                         "keywords": "новый филиал", "action": "Эквайринг"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["trigger"]["rows_with_null"], 2)
        status, body = self.call("/api/admin/news", {"inn": GRAN, "text": "Грань открыла новый филиал в Челябинске"})
        self.assertEqual(status, 200, body)
        self.assertIn("new_branch", [signal["code"] for signal in body["signals"]])

        status, card = self.call(f"/api/company?source=registry&segment=current&inn={GRAN}")
        self.assertEqual(status, 200)
        self.assertIn("new_branch", [signal["code"] for signal in card["company"]["signals"]])
        self.assertIsNone(card["company"]["feedback"])
        self.assertTrue(all(driver["level"] for driver in card["company"]["risk_drivers"]))

        status, saved = self.call("/api/feedback", {"inn": GRAN, "segment": "current", "useful": False})
        self.assertEqual(status, 200, saved)
        status, listing = self.call("/api/portfolio/current?source=registry&q=" + GRAN)
        row = listing["rows"][0]
        self.assertEqual((listing["matched"], row["inn"], row["feedback"]["useful"]), (1, GRAN, False))
        self.assertIn("new_branch", [signal["code"] for signal in row["signals"]])
        expected = read_registry_portfolio("current", inn=GRAN)["rows"][0]["recommendation"]
        self.assertEqual(workspace.feedback_report(self.workspace)["rows"][0]["advice"], expected)
        status, listed = self.call("/api/admin/triggers")
        self.assertEqual(listed["feedback"], 1)
        self.assertIn("new_branch", [trigger["code"] for trigger in listed["triggers"]])
        with urlopen(self.base + "/api/admin/feedback.csv", timeout=30) as response:
            self.assertIn(GRAN, response.read().decode("utf-8-sig"))

    def test_list_sorts_whole_segment_by_risk_or_amount(self):
        for sort, field in (("risk", "risk_score"), ("amount", "amount_rub")):
            for order in ("desc", "asc"):
                with self.subTest(sort=sort, order=order):
                    status, data = self.call(f"/api/portfolio/potential?source=registry&sort={sort}&order={order}")
                    self.assertEqual((status, data["sort"], data["order"]), (200, sort, order))
                    values = [row[field] for row in data["rows"] if row[field] is not None]
                    self.assertEqual(len(values), len(data["rows"]))
                    self.assertEqual(values, sorted(values, reverse=order == "desc"))
        _, top = self.call("/api/portfolio/current?source=registry&sort=risk")
        _, full = self.call("/api/portfolio/current?source=registry&sort=risk&q=0")
        self.assertGreaterEqual(top["rows"][0]["risk_score"], max(r["risk_score"] or 0 for r in full["rows"]))
        self.assertEqual(self.call("/api/portfolio/current?source=registry&sort=name")[0], 400)

    def test_writes_require_json_and_valid_fields(self):
        self.assertEqual(self.call("/api/admin/triggers", {"code": "x1"}, content_type="text/plain")[0], 415)
        status, body = self.call("/api/admin/triggers", {"code": "Bad Code", "title": "x", "kind": "sales"})
        self.assertEqual(status, 400)
        self.assertIn("Код колонки", body["error"])
        self.assertEqual(self.call("/api/feedback", {"inn": "0000000000", "segment": "current", "useful": True})[0], 404)


if __name__ == "__main__":
    unittest.main()
