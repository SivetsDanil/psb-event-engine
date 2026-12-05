import unittest
from datetime import date

from portfolio.database import PRODUCTS
from portfolio.product_advice import recommend_product
from portfolio.scoring import load_products


class ProductAdviceTests(unittest.TestCase):
    products = load_products(PRODUCTS)

    def advice(self, **changes):
        record = {"okved": "74.20", "report_date": "31.12.2025", "reported_income_rub": 1000,
                  "expense_sum": 800, "previous_report_date": "31.12.2024",
                  "previous_turnover_rub": 1000, "previous_expense_rub": 800,
                  "tax_debt_sum": 0, "has_tax_debt": 0}
        record.update(changes)
        return recommend_product(record, self.products, as_of=date(2026, 12, 4))

    def test_credit_uses_growth_in_sales_and_costs_and_positive_resource(self):
        self.assertEqual(self.advice(reported_income_rub=1200, expense_sum=1050)["product_code"],
                         "working_capital")
        for changes in ({"reported_income_rub": 1200, "expense_sum": 1250},
                        {"reported_income_rub": 1200, "expense_sum": 1050, "tax_debt_sum": 170, "has_tax_debt": 1},
                        {"reported_income_rub": 1000, "expense_sum": 970},
                        {"reported_income_rub": 1001, "expense_sum": 802}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.advice(**changes)["product_code"])

    def test_credit_checks_payment_capacity_after_a_loss_or_for_a_micro_amount(self):
        recovery = self.advice(previous_turnover_rub=40, previous_expense_rub=100,
                               reported_income_rub=180, expense_sum=150)
        self.assertIsNone(recovery["product_code"])
        self.assertIn("равен нулю", recovery["reasons"][0])
        tiny = self.advice(previous_turnover_rub=20, previous_expense_rub=20,
                           reported_income_rub=30, expense_sum=29)
        self.assertIsNone(tiny["product_code"])

    def test_deposit_requires_recurring_material_surplus(self):
        self.assertEqual(self.advice()["product_code"], "deposit")
        for changes in ({"expense_sum": 995, "previous_expense_rub": 995},
                        {"previous_expense_rub": 1020}, {"previous_expense_rub": 995},
                        {"tax_debt_sum": 150, "has_tax_debt": 1}, {"previous_expense_rub": 790}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.advice(**changes)["product_code"])

    def test_growth_with_surplus_requires_cash_calendar(self):
        advice = self.advice(reported_income_rub=1250, expense_sum=1000)
        self.assertEqual(advice["status"], "ambiguous")
        self.assertIsNone(advice["product_code"])
        self.assertIn("кредит", advice["next_check"])
        self.assertIn("депозит", advice["next_check"])

    def test_financial_sources_cannot_be_missing_invalid_or_stale(self):
        for changes in ({"tax_debt_sum": None}, {"has_tax_debt": 1}, {"tax_debt_sum": 100, "has_tax_debt": 0},
                        {"reported_income_rub": True}, {"previous_expense_rub": float("inf")},
                        {"expense_sum": -1}, {"expense_sum": 0}, {"previous_report_date": None},
                        {"previous_report_date": "31.12.2023"}, {"previous_report_date": "31.03.2024"},
                        {"report_date": "31.12.2026", "previous_report_date": "31.12.2025"},
                        {"report_date": "31.12.2023", "previous_report_date": "31.12.2022"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.advice(**changes)["status"], "insufficient")

    def test_product_specific_evidence_over_financial_proxy(self):
        self.assertEqual(self.advice(tender_wins_count=2)["product_code"], "guarantee")
        self.assertEqual(self.advice(okved="47.71.1")["product_code"], "acquiring")
        # Интернет-магазин — отдельный канал от торгового эквайринга.
        self.assertEqual(self.advice(okved="47.91")["product_code"], "deposit")
        both = self.advice(tender_wins_count=2, okved="47.71")
        self.assertEqual((both["status"], both["product_code"]), ("ambiguous", None))
        for bad_count in (True, 1.5, -2):
            self.assertEqual(self.advice(tender_wins_count=bad_count)["product_code"], "deposit")

    def test_sector_and_grant_alone_dont_establish_asset_purchase_or_sales_channel(self):
        for code in ("30.30.41", "85.42.9", "74.20"):
            result = self.advice(okved=code, has_grants=1, previous_report_date=None)
            self.assertIsNone(result["product_code"])
            self.assertTrue(result["next_check"])
        self.assertIsNone(self.advice(okved="47.71", reported_income_rub=0)["product_code"])


if __name__ == "__main__":
    unittest.main()
