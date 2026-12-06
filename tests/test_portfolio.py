import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from portfolio.database import DATABASE, PRODUCTS, read_portfolio
from portfolio.scoring import RISK_WEIGHTS, revenue_trend, risk_score
from seed_demo import CURRENT, POTENTIAL, create_demo


class PortfolioTests(unittest.TestCase):
    def test_database_has_all_twenty_scores_for_twenty_companies(self):
        with closing(sqlite3.connect(DATABASE)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(dict(db.execute("SELECT segment, COUNT(*) FROM companies GROUP BY segment")),
                             {"current": 10, "potential": 10})
            self.assertEqual(len(list(db.execute("SELECT 1 FROM categories"))), 20)
            counts = db.execute("""SELECT COUNT(*) FROM company_news
                                   WHERE trim(news_text) <> '' AND scaled_score BETWEEN -1 AND 1
                                   GROUP BY inn""").fetchall()
            self.assertEqual(counts, [(20,)] * 20)

    def test_both_lists_rank_the_requested_financial_result(self):
        for segment in ("current", "potential"):
            rows = read_portfolio(segment)["rows"]
            amounts = [row["amount_rub"] for row in rows]
            self.assertEqual(amounts, sorted(amounts, reverse=True))
            self.assertEqual({row["trend"]["direction"] for row in rows}, {"up", "flat", "down"})

    def test_demo_news_filter_counts_neutral_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "demo.sqlite3"
            shutil.copyfile(DATABASE, path)
            with closing(sqlite3.connect(path)) as db, db:
                inn = db.execute("SELECT inn FROM companies WHERE name = 'Атлас полей'").fetchone()[0]
                db.execute("DELETE FROM company_news WHERE inn <> ? OR category_code <> 'orders'", (inn,))
                db.execute("UPDATE company_news SET scaled_score = 0")
            rows = read_portfolio("potential", db_path=path, has_news=True)["rows"]
            self.assertEqual([row["inn"] for row in rows], [inn])
            self.assertEqual(read_portfolio("current", db_path=path, has_news=True)["rows"], [])
            self.assertEqual(len(read_portfolio("potential", db_path=path)["rows"]), 10)

    def test_demo_risk_orders_every_pair_with_different_backgrounds(self):
        # Фон задан генератором сценариев. Фактических исходов банкротства в учебной базе нет.
        for segment, profiles, expected_pairs in (("current", CURRENT, 35), ("potential", POTENTIAL, 28)):
            risk = {row["name"]: row["risk_score"] for row in read_portfolio(segment)["rows"]}
            backgrounds = {name: level for name, _, _, _, _, level, _ in profiles}
            ordered_pairs = [(worse, better) for worse in backgrounds for better in backgrounds
                             if backgrounds[worse] < backgrounds[better]]
            self.assertEqual(len(ordered_pairs), expected_pairs)
            for worse, better in ordered_pairs:
                with self.subTest(segment=segment, worse=worse, better=better):
                    self.assertGreater(risk[worse], risk[better])

    def test_offer_uses_product_volume_and_bank_rate(self):
        rows = read_portfolio("potential")["rows"]
        offer = next(row for row in rows if row["name"] == "Атлас полей")
        self.assertEqual(offer["recommendation"], "Оборотный кредит")
        self.assertEqual((offer["calculation"]["volume_rub"], offer["amount_rub"]), (57_600_000, 4_320_000))
        self.assertEqual(len({row["recommendation"] for row in rows}), 5)

    def test_rate_edit_changes_income_without_changing_product(self):
        catalog = json.loads(PRODUCTS.read_text(encoding="utf-8"))
        next(p for p in catalog if p["code"] == "working_capital")["bank_rate"] = 0.01
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "products.json"
            path.write_text(json.dumps(catalog), encoding="utf-8")
            rows = read_portfolio("potential", product_path=path)["rows"]
        offer = next(r for r in rows if r["name"] == "Атлас полей")
        self.assertEqual((offer["recommendation"], offer["amount_rub"]), ("Оборотный кредит", 576_000))
        self.assertNotEqual(rows[0]["name"], "Атлас полей")

    def test_current_losses_use_exposure_and_bankruptcy_score(self):
        for row in read_portfolio("current")["rows"]:
            expected = row["calculation"]["exposure_rub"] * row["risk_score"] / 100 * 0.45
            self.assertEqual(row["amount_rub"], round(expected))
        for segment in ("current", "potential"):
            self.assertEqual(risk_score(dict.fromkeys(RISK_WEIGHTS, 1.0), segment), 0)
            self.assertEqual(risk_score(dict.fromkeys(RISK_WEIGHTS, -1.0), segment), 100)

    def test_new_turnover_and_pending_scores(self):
        self.assertEqual(revenue_trend(200, 0), {"direction": "up", "percent": None})
        self.assertEqual(revenue_trend(0, 0), {"direction": "flat", "percent": 0.0})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "demo.sqlite3"
            create_demo(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE company_news SET scaled_score = NULL WHERE inn = (SELECT inn FROM companies WHERE name = 'Атлас полей') AND category_code = 'orders'")
            create_demo(path)
            row = next(r for r in read_portfolio("potential", db_path=path)["rows"] if r["name"] == "Атлас полей")
        self.assertIsNone(row["risk_score"])
        self.assertEqual((row["product_advice"]["product_code"], row["amount_rub"]), ("leasing", 4_224_000))
        self.assertEqual(row["product_advice"]["uncertainty_label"], "Есть сомнения")

    def test_limit_is_applied_after_ranking_all_companies(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "more.sqlite3"
            shutil.copyfile(DATABASE, path)
            with closing(sqlite3.connect(path)) as db, db:
                source = db.execute("SELECT inn FROM companies WHERE name = 'Атлас полей'").fetchone()[0]
                for n in range(105):
                    inn = str(1000000000 + n)
                    db.execute("""INSERT INTO companies VALUES (?, ?, 'Геодезия', 'potential', ?, 1, 0)""",
                               (inn, inn, (n + 1) * 100_000_000))
                    db.execute("""INSERT INTO company_news SELECT ?, category_code, news_text, scaled_score
                                  FROM company_news WHERE inn = ?""", (inn, source))
            result = read_portfolio("potential", db_path=path)
        self.assertEqual((result["total"], len(result["rows"])), (115, 100))
        self.assertEqual(result["rows"][0]["inn"], "1000000104")
