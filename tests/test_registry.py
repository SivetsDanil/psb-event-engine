import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from portfolio.registry import UnknownProduct, read_registry_portfolio
from portfolio.registry_risk import registry_risk


class RegistryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "drones.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE companies (inn TEXT PRIMARY KEY, name TEXT, region TEXT, okved TEXT, registry_date TEXT);
                CREATE TABLE features (
                    inn TEXT PRIMARY KEY, revenue_sum REAL, expense_sum REAL, has_tax_debt INTEGER,
                    tax_debt_sum REAL, has_grants INTEGER, last_updated TEXT, worker_trend INTEGER DEFAULT 0
                );
                CREATE TABLE raw_documents (inn TEXT, event_type TEXT, event_date TEXT);
            """)

    def add_company(self, db, inn, income, expense, reports, entry="01.01.2019", grant=0, debt=0):
        db.execute("INSERT INTO companies VALUES (?, ?, 'Регион', '01', ?)", (inn, inn, entry))
        db.execute("""INSERT INTO features
                      (inn, revenue_sum, expense_sum, has_tax_debt, tax_debt_sum, has_grants, last_updated)
                      VALUES (?, ?, ?, ?, ?, ?, '2026-12-04 18:33:58')""",
                   (inn, income, expense, int(debt > 0), debt, grant))
        db.executemany("INSERT INTO raw_documents VALUES (?, 'revenue', ?)", [(inn, d) for d in reports])

    def read(self, segment, product=None):
        return read_registry_portfolio(segment, product, self.path)

    def test_restore_report_date_and_distinguish_zero_from_missing(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            self.add_company(db, "1", 0, 100, ["31.12.2025"], entry="05.12.2025", grant=1)
            db.execute("INSERT INTO raw_documents VALUES ('1', 'grant', NULL)")
            self.add_company(db, "2", 100, 120, ["31.12.2025", "31.12.2024"])
            self.add_company(db, "3", 100, 120, ["31.02.2025"])
            self.add_company(db, "4", 100, 120, ["31.12.2026"])
            self.add_company(db, "5", None, None, [])
            self.add_company(db, "6", 100, -1, ["31.12.2025"], entry="04.12.2025", grant=1)
            self.add_company(db, "7", None, None, [], debt=20)
            db.execute("UPDATE features SET worker_trend = 1")
        rows = {r["inn"]: r for s in ("current", "potential") for r in self.read(s)["rows"]}
        self.assertEqual((rows["1"]["reported_income_rub"], rows["1"]["report_date"]), (0, "31.12.2025"))
        confirmed = registry_risk(0, 100, 0, 0, None, 1, age_years=(date(2026, 12, 4) - date(2025, 12, 5)).days / 365.2425)
        for field in ("risk_score", "risk_coverage", "risk_factors"):
            self.assertEqual(rows["1"][field], confirmed[field])
        for inn in ("2", "3", "4", "5"):
            self.assertIsNone(rows[inn]["reported_income_rub"])
            self.assertIsNone(rows[inn]["risk_score"])
            self.assertIsNone(rows[inn]["amount_rub"])
        # Отрицательный расход и неподтверждённый флаг гранта не дают вклада.
        partial = registry_risk(100, None, 0, 0, None, None, age_years=(date(2026, 12, 4) - date(2025, 12, 4)).days / 365.2425)
        self.assertEqual(rows["6"]["risk_factors"], partial["risk_factors"])
        self.assertEqual(rows["6"]["risk_coverage"], partial["risk_coverage"])
        self.assertIsNotNone(rows["7"]["risk_score"])
        self.assertIsNone(rows["7"]["amount_rub"])

    def test_partition_ranking_and_financial_scenarios(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for n in range(160):
                self.add_company(db, str(1000 + n), n * 100_000, 10_000, ["31.12.2025"])
        current = self.read("current")
        # Один отчёт без предмета сделки не доказывает потребность в кредите.
        auto = self.read("potential")
        self.assertEqual((auto["product_code"], auto["with_advice"], auto["with_estimate"]), ("auto", 0, 0))
        self.assertTrue(all(row["amount_rub"] is None for row in auto["rows"]))
        potential = self.read("potential", "working_capital")
        self.assertEqual((current["total"], potential["total"], len(potential["rows"])), (40, 120, 100))
        self.assertEqual((current["with_report"], potential["with_report"]), (40, 120))
        current_inns = {row["inn"] for row in current["rows"]}
        potential_inns = sorted({str(1000 + n) for n in range(160)} - current_inns, reverse=True)
        self.assertEqual([r["inn"] for r in potential["rows"]], potential_inns[:100])
        for group in (current, potential):
            amounts = [r["amount_rub"] for r in group["rows"]]
            self.assertEqual(amounts, sorted(amounts, reverse=True))
            self.assertEqual(group["period_end"], "2026-12-04")
        for row in current["rows"]:
            calc = row["calculation"]
            self.assertEqual(calc["exposure_rub"], round(row["reported_income_rub"] * calc["exposure_share"]))
            self.assertLessEqual(abs(row["amount_rub"] - calc["exposure_rub"] * row["risk_score"] / 100 *
                                     calc["loss_share"]), 0.500001)
        other = self.read("potential", "deposit")
        self.assertEqual(other["product_code"], "deposit")
        self.assertEqual(other["rows"][0]["amount_rub"], round((other["rows"][0]["reported_income_rub"] - 10_000) / 4 * 0.018))

        # Карточка ищет компанию во всём сегменте, в том числе за первой сотней.
        outside = potential_inns[100]
        detail = read_registry_portfolio("potential", "deposit", self.path, inn=outside)["rows"]
        self.assertEqual([r["inn"] for r in detail], [outside])
        self.assertEqual(detail[0]["risk_evidence"]["revenue_rub"], detail[0]["reported_income_rub"])
        self.assertEqual(detail[0]["risk_evidence"]["expense_rub"], 10_000)
        self.assertNotIn("risk_evidence", potential["rows"][0])
        self.assertEqual(read_registry_portfolio("current", db_path=self.path, inn=outside)["rows"], [])
        self.assertEqual(read_registry_portfolio("potential", db_path=self.path, inn="unknown")["rows"], [])

    def test_turnover_uses_independent_dated_documents(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for inn in ("growth", "zero", "same", "gap", "duplicate", "expenses", "revenues", "prior", "interim"):
                self.add_company(db, inn, 999, 888, [])
            db.execute("ALTER TABLE raw_documents ADD COLUMN text TEXT")
            def report(inn, year, income, expense, day="31.12"):
                text = f"Доход: {income:,.2f} руб., Расход: {expense:,.2f} руб."
                db.execute("INSERT INTO raw_documents VALUES (?, 'revenue', ?, ?)", (inn, f"{day}.{year}", text))

            for inn, old, new in (("growth", 1000, 1250), ("zero", 0, 350), ("same", 980, 980)):
                report(inn, 2025, new, 1100)
                report(inn, 2024, old, 700)
                report(inn, 2026, 2500, 2000)  # После даты среза.
            report("growth", 2026, 100, 90, "30.06")
            report("interim", 2025, 800, 700, "30.06")
            report("gap", 2023, 900, 600)
            report("gap", 2025, 800, 750)
            for inn in ("duplicate", "expenses", "revenues", "prior"):
                report(inn, 2024, 500, 300)
                report(inn, 2025, 400, 200)
            report("duplicate", 2025, 400, 200)
            report("expenses", 2025, 400, 205)
            report("revenues", 2025, 405, 200)
            report("prior", 2024, 600, 300)
        rows = {r["inn"]: r for s in ("current", "potential") for r in self.read(s)["rows"]}
        growth = rows["growth"]
        self.assertEqual((growth["report_date"], growth["turnover_rub"]), ("31.12.2025", 1250))
        self.assertEqual((growth["previous_report_date"], growth["previous_turnover_rub"]), ("31.12.2024", 1000))
        self.assertEqual(growth["trend"], {"direction": "up", "percent": 25.0})
        self.assertEqual(growth["report_count"], 3)
        age_years = (date(2026, 12, 4) - date(2019, 1, 1)).days / 365.2425
        self.assertEqual(growth["risk_score"], registry_risk(1250, 1100, 0, 0, None, False, age_years=age_years)["risk_score"])
        self.assertEqual(rows["zero"]["trend"], {"direction": "up", "percent": None})
        self.assertEqual(rows["same"]["trend"], {"direction": "flat", "percent": 0.0})
        for inn in ("duplicate", "expenses"):
            self.assertEqual(rows[inn]["trend"], {"direction": "down", "percent": -20.0})
        self.assertIsNone(rows["expenses"]["risk_score"])
        self.assertIsNone(rows["revenues"]["reported_income_rub"])
        for inn in ("gap", "prior", "revenues", "interim"):
            self.assertIsNone(rows[inn]["trend"])
            self.assertTrue(rows[inn]["trend_unavailable_reason"])
        self.assertEqual(rows["gap"]["reported_income_rub"], 800)
        self.assertEqual(rows["prior"]["reported_income_rub"], 400)
        self.assertIsNone(rows["interim"]["reported_income_rub"])

    def test_missing_registry_and_unknown_product(self):
        self.path = self.path.with_name("absent.db")
        for segment in ("current", "potential"):
            data = self.read(segment)
            self.assertFalse(data["available"])
            self.assertEqual((data["rows"], data["total"], data["with_report"]), ([], 0, 0))
        self.assertFalse(self.path.exists())
        with self.assertRaises(UnknownProduct):
            self.read("potential", "unknown")

    def test_manual_income_does_not_change_advice_or_require_an_unrelated_report(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            self.add_company(db, "1", None, None, [])
        auto = self.read("potential")["rows"][0]
        self.assertIsNone(auto["amount_rub"])
        manual = read_registry_portfolio("potential", "acquiring", self.path, inn="1",
                                         operation_volume=1_000_000)["rows"][0]
        self.assertEqual((manual["amount_rub"], manual["income_scenario"]["basis"]), (13_000, "operation"))
        self.assertEqual(auto["product_advice"], manual["product_advice"])
        self.assertIsNone(self.read("potential", "acquiring")["rows"][0]["amount_rub"])

    def test_conflicting_debt_cannot_back_a_profit_based_manual_scenario(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            self.add_company(db, "1", 1_000_000, 500_000, ["31.12.2025"], debt=100)
            db.execute("UPDATE features SET has_tax_debt=0 WHERE inn='1'")
        self.assertIsNone(self.read("potential", "deposit")["rows"][0]["amount_rub"])

    def test_financial_trend_uses_both_years_and_both_amounts(self):
        path = self.path.with_name("fns_turnover_history.sqlite3")
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
                INSERT INTO metadata VALUES ('previous_year','2024'), ('current_year','2025');
                CREATE TABLE turnover(inn TEXT PRIMARY KEY, previous REAL, prior_expense REAL);
                INSERT INTO turnover VALUES ('matched', 100, 70), ('zero', 0, 0), ('other-year', 100, 10);
            """)
        with closing(sqlite3.connect(self.path)) as db, db:
            for inn in ('matched', 'single', 'zero', 'other-year', 'missing', 'none'):
                self.add_company(db, inn, 0 if inn == 'none' else 200, -1 if inn == 'missing' else 180,
                                 ["31.12.2023" if inn == 'other-year' else "31.12.2025"])
        rows = {r["inn"]: r for s in ("current", "potential") for r in self.read(s)["rows"]}
        change = rows['matched']['financial_trend']
        self.assertEqual((change['kind'], change['direction'], change['percent']), ('change', 'down', -20))
        self.assertEqual(rows['matched']['trend']['percent'], 100)  # Доход удвоился, маржа упала.
        for inn in ('other-year', 'single'):
            item = rows[inn]['financial_trend']
            self.assertEqual((item['kind'], item['percent']), ('balance', 10))
        self.assertEqual(rows['zero']['financial_trend']['amount_rub'], 20)
        self.assertIsNone(rows['none']['financial_trend']['percent'])
        self.assertEqual(rows['missing']['financial_trend']['kind'], 'missing')
