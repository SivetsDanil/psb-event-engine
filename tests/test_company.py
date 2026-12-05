import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from portfolio.database import DATABASE, read_portfolio
from portfolio.registry import read_registry_portfolio


class CompanyDetailTests(unittest.TestCase):
    def test_demo_drivers_and_income_match_selected_company(self):
        for segment in ("current", "potential"):
            for listing in read_portfolio(segment)["rows"]:
                detail = read_portfolio(segment, inn=listing["inn"])["rows"][0]
                self.assertEqual(detail["risk_score"], listing["risk_score"])
                self.assertEqual(detail["risk_baseline"], 50)
                self.assertEqual(detail["risk_coverage"], 100)
                contributions = [abs(d["contribution"]) for d in detail["risk_drivers"]]
                self.assertEqual(len(contributions), 3)
                self.assertEqual(contributions, sorted(contributions, reverse=True))
                for driver in detail["risk_drivers"]:
                    self.assertIn(listing["name"], driver["evidence"])
                scenario = detail["income_scenario"]
                if segment == "potential":
                    self.assertEqual(scenario["product_name"], listing["recommendation"])
                    self.assertEqual(scenario["amount_rub"], listing["amount_rub"])
                    self.assertEqual(scenario["calculation"], listing["calculation"])
                    self.assertEqual(len(detail["product_drivers"]), 3)
                else:
                    self.assertEqual(scenario["product_code"], listing["product_advice"]["product_code"])
                    self.assertEqual(detail["amount_rub"], listing["amount_rub"])
                    if scenario["product_code"] is None:
                        self.assertIsNone(scenario["amount_rub"])
                        self.assertEqual(detail["product_drivers"], [])
                    else:
                        self.assertTrue(detail["product_drivers"])

    def test_pending_news_do_not_produce_demo_drivers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pending.sqlite3"
            shutil.copyfile(DATABASE, path)
            with closing(sqlite3.connect(path)) as db, db:
                inn = db.execute("SELECT inn FROM companies WHERE segment = 'potential' LIMIT 1").fetchone()[0]
                db.execute("""UPDATE company_news SET scaled_score = NULL WHERE inn = ?
                              AND category_code IN ('orders','equipment','tenders','liquidity','retail')""", (inn,))
            row = read_portfolio("potential", db_path=path, inn=inn)["rows"][0]
        self.assertIsNone(row["risk_score"])
        self.assertTrue(0 < row["risk_coverage"] < 100)
        self.assertEqual(row["risk_drivers"], [])
        self.assertIsNone(row["income_scenario"]["amount_rub"])
        self.assertEqual(row["product_drivers"], [])

    def test_registry_detail_uses_active_product_and_financial_evidence(self):
        for segment, product in (("current", None), ("potential", "deposit")):
            listing = read_registry_portfolio(segment, product)["rows"][0]
            row = read_registry_portfolio(segment, product, inn=listing["inn"])["rows"][0]
            self.assertEqual(row["risk_score"], listing["risk_score"])
            self.assertEqual(row["amount_rub"], listing["amount_rub"])
            self.assertEqual(row["income_scenario"]["product_code"], product or row["product_advice"]["product_code"])
            for factor in row["risk_drivers"]:
                self.assertEqual(factor["contribution"], listing["risk_factors"][factor["code"]])
                self.assertTrue(factor["evidence"])
            self.assertEqual(abs(row["risk_drivers"][0]["contribution"]),
                             max(abs(n) for n in row["risk_factors"].values()))
            if segment == "potential":
                self.assertEqual(row["income_scenario"]["amount_rub"], listing["amount_rub"])
                self.assertEqual(row["income_scenario"]["calculation"], listing["calculation"])
