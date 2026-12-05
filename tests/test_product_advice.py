import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal

from portfolio.database import PRODUCTS
from portfolio.product_advice import recommend_product
from portfolio.scoring import load_products


class ProductAdviceTests(unittest.TestCase):
    products = load_products(PRODUCTS)

    def advice(self, *, products=None, **changes):
        record = {"okved": "74.20", "report_date": "31.12.2025", "reported_income_rub": 1000,
                  "expense_sum": 800, "previous_report_date": "31.12.2024",
                  "previous_turnover_rub": 1000, "previous_expense_rub": 800,
                  "tax_debt_sum": 0, "has_tax_debt": 0}
        record.update(changes)
        return recommend_product(record, self.products if products is None else products, as_of=date(2026, 12, 4))

    def test_credit_uses_growth_in_sales_and_costs_and_positive_resource(self):
        self.assertEqual(self.advice(reported_income_rub=1200, expense_sum=1050)["product_code"],
                         "working_capital")
        for changes in ({"reported_income_rub": 1200, "expense_sum": 1250},
                        {"reported_income_rub": 1200, "expense_sum": 1050, "tax_debt_sum": 170, "has_tax_debt": 1},
                        {"reported_income_rub": 1000, "expense_sum": 970}):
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
                        {"tax_debt_sum": 150, "has_tax_debt": 1}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.advice(**changes)["product_code"])

    def test_growth_with_surplus_compares_income_in_rubles(self):
        cases = [
            (dict(reported_income_rub=1250, expense_sum=1000), "working_capital"),
            # Вторая компания покрывает месяц затрат с большим запасом. Лимит кредита
            # по одному месяцу расходов делает вклад выгоднее даже при меньшей ставке.
            (dict(previous_turnover_rub=5_000_000, previous_expense_rub=600_000,
                  reported_income_rub=7_000_000, expense_sum=800_000), "deposit"),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                advice = self.advice(**changes)
                self.assertEqual((advice["status"], advice["product_code"]), ("ambiguous", expected))
                self.assertEqual(advice["uncertainty_label"], "Есть сомнения")
                self.assertIn("кредит", advice["next_check"])
                self.assertIn("депозит", advice["next_check"])
                self.assertIn("«Депозит»", advice["reasons"][-1])

    def test_equal_rounded_incomes_and_catalog_changes(self):
        changes = dict(reported_income_rub=1250, expense_sum=1000)
        for rate in ("0.055", "0.12"):  # Ровно 3 ₽ у обоих продуктов, затем вклад приносит больше.
            products = [replace(p, bank_rate=Decimal(rate)) if p.code == "deposit" else p for p in self.products]
            for catalog in (products, products[::-1]):
                self.assertEqual(self.advice(products=catalog, **changes)["product_code"], "deposit")

    def test_partial_signals_allow_only_tentative_offers(self):
        for changes in (dict(reported_income_rub=1001, expense_sum=802), dict(previous_expense_rub=790),
                        dict(previous_turnover_rub=140_000, previous_expense_rub=125_000,
                             reported_income_rub=100_000, expense_sum=98_000)):
            with self.subTest(changes=changes):
                advice = self.advice(**changes)
                self.assertEqual(advice["product_code"], "working_capital")
                self.assertEqual(advice["uncertainty_label"], "Есть сомнения")
        self.assertNotIn("uncertainty_label", self.advice())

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
        self.assertEqual((both["status"], both["product_code"]), ("ambiguous", "guarantee"))
        self.assertEqual(both["uncertainty_label"], "Есть сомнения")
        self.assertIn("неизвестен", both["reasons"][-1])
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
