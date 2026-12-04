import unittest
from decimal import Decimal

from portfolio.database import PRODUCTS
from portfolio.registry_income import registry_income
from portfolio.scoring import load_products


class RegistryIncomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.products = {p.code: p for p in load_products(PRODUCTS)}

    def offer(self, product, income=12_000_000, cost=10_800_000, debt=0):
        return registry_income(income, cost, debt, self.products[product])

    def test_credit_respects_repayment_budget_and_month_of_operating_need(self):
        for income, cost, debt in ((12_000_000, 10_800_000, 100_000), (100_000_000, 6_000_000, 0)):
            offer = self.offer('working_capital', income, cost, debt)
            calc = offer['calculation']
            principal = calc['steps'][-1]['value']
            balance_sum = sum(Decimal(principal) * n / 12 for n in range(1, 13))
            debt_service = principal + balance_sum / 12 * Decimal('0.235')
            self.assertLessEqual(debt_service, (income - cost - debt) // 2)
            self.assertLessEqual(principal, cost // 12)
            self.assertAlmostEqual(calc['volume_rub'], float(balance_sum / 12), delta=0.5)
            self.assertAlmostEqual(offer['amount_rub'], calc['volume_rub'] * 0.075, delta=0.5)
        self.assertEqual(self.offer('working_capital', 100_000_000, 6_000_000)['calculation']['steps'][-1]['value'], 500_000)

    def test_product_bases_and_missing_funds(self):
        for code in ('working_capital', 'leasing', 'deposit'):
            for cost, debt in ((12_000_000, 0), (13_000_000, 0), (10_800_000, 1_200_000)):
                self.assertEqual(self.offer(code, cost=cost, debt=debt)['amount_rub'], 0)
            for missing in ({'cost': None}, {'cost': -1}, {'debt': None}):
                self.assertIsNone(self.offer(code, **missing)['amount_rub'])
        self.assertEqual(self.offer('deposit', debt=200_000)['amount_rub'], 4500)
        self.assertEqual(self.offer('guarantee')['amount_rub'], 1400)
        self.assertEqual(self.offer('acquiring')['amount_rub'], 13_000)
        lease = self.offer('leasing')['calculation']
        self.assertGreater(lease['volume_rub'], self.offer('working_capital')['calculation']['volume_rub'])
        self.assertLess(lease['volume_rub'], lease['steps'][-1]['value'])
