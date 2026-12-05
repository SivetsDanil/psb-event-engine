import unittest

from portfolio.database import PRODUCTS
from portfolio.explanations import demo_drivers
from portfolio.scoring import RISK_WEIGHTS, evaluate, load_products, project_income


class DemoOfferTests(unittest.TestCase):
    def setUp(self):
        self.products = load_products(PRODUCTS)

    def offer(self, **signals):
        scores = dict.fromkeys(RISK_WEIGHTS, 0)
        scores.update(signals)
        return evaluate("potential", 1_000_000, 0, scores, self.products)

    def test_neutral_or_liquidity_stress_only_is_not_a_product_need(self):
        for signals in ({}, {"cash_flow": -1, "liquidity": -1}, dict.fromkeys(RISK_WEIGHTS, -1)):
            with self.subTest(signals=signals):
                row = self.offer(**signals)
                self.assertIsNone(row["recommendation"])
                self.assertIsNone(row["amount_rub"])

    def test_lack_of_an_unrelated_signal_does_not_cancel_known_income(self):
        row = self.offer(retail=1, disputes=None)
        self.assertIsNone(row["risk_score"])
        self.assertEqual(row["product_advice"]["product_code"], "acquiring")
        # 1 000 000 × 42% охвата × 1,3% комиссии.
        self.assertEqual(row["amount_rub"], 5_460)

    def test_require_direct_need_for_each_product(self):
        for signals in ({"capacity": 1, "output": 1}, {"contracts": 1, "delivery": 1},
                        {"repeat_sales": 1, "service": 1}, {"margin": 1, "cash_flow": 1},
                        {"orders": 1, "demand": 1}, {"liquidity": 1, "cash_flow": -1}):
            with self.subTest(signals=signals):
                self.assertIsNone(self.offer(**signals)["recommendation"])

    def test_income_uses_unrounded_scenario_balance(self):
        loan = next(p for p in self.products if p.code == 'working_capital')
        result = project_income(37, loan)
        # 6,66 × 7,5% = 0,4995, при отображении база округляется до 7 ₽.
        self.assertEqual(result["calculation"]["volume_rub"], 7)
        self.assertEqual(result["amount_rub"], 0)

    def test_equal_fits_choose_highest_income_independently_of_catalog_order(self):
        scores = dict.fromkeys(RISK_WEIGHTS, 0)
        scores.update(dict.fromkeys(("retail", "repeat_sales", "service", "equipment", "capacity", "output"), 1))
        for products in (self.products, self.products[::-1]):
            row = evaluate("potential", 1_000_000, 0, scores, products)
            self.assertEqual(row["product_advice"]["status"], "ambiguous")
            self.assertEqual((row["product_advice"]["product_code"], row["amount_rub"]), ("leasing", 13_200))
            self.assertEqual(row["product_advice"]["uncertainty_label"], "Есть сомнения")

    def test_partial_evidence_requires_robust_preference(self):
        # У эквайринга надёжный минимум = 0,7 - 0,2 = 0,5 даже при пропуске повторных продаж.
        stable = self.offer(retail=1, repeat_sales=None, equipment=0.5)
        self.assertEqual(stable["product_advice"]["product_code"], "acquiring")
        uncertain = self.offer(retail=1, repeat_sales=None, equipment=1, capacity=0.5)
        self.assertEqual(uncertain["product_advice"]["product_code"], "leasing")
        self.assertEqual(uncertain["product_advice"]["status"], "ambiguous")
        self.assertNotIn("uncertainty_label", stable["product_advice"])
        news = {"retail": {"score": 1, "title": "Розница", "text": "Растут розничные продажи."},
                "repeat_sales": {"score": None, "title": "Повторные продажи", "text": ""}}
        acquiring = next(p for p in self.products if p.code == "acquiring")
        result = demo_drivers("potential", news, None, acquiring)
        self.assertEqual(result["risk_drivers"], [])
        self.assertEqual(result["product_drivers"][0]["contribution"], 70)
