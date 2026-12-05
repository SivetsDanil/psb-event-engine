import unittest
from decimal import Decimal

from portfolio.database import PRODUCTS
from portfolio.registry_income import registry_income
from portfolio.scoring import load_products


class RegistryIncomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.products = {p.code: p for p in load_products(PRODUCTS)}

    def offer(self, product, income=12_000_000, cost=10_800_000, debt=0, **kwargs):
        return registry_income(income, cost, debt, self.products[product], **kwargs)

    def test_credit_respects_repayment_budget_and_month_of_operating_need(self):
        for income, cost, debt in ((12_000_000, 10_800_000, 100_000), (100_000_000, 6_000_000, 0)):
            offer = self.offer('working_capital', income, cost, debt)
            calc = offer['calculation']
            principal = calc['steps'][-1]['value']
            balance_sum = sum(Decimal(principal) * n / 12 for n in range(1, 13))
            debt_service = principal + balance_sum / 12 * Decimal('0.235')
            self.assertLessEqual(debt_service, (income - cost - debt) // 2)
            first_payment = Decimal(principal) * (1 + Decimal('0.235')) / 12
            self.assertLessEqual(first_payment, Decimal(income - cost - debt) / 24)
            self.assertLessEqual(principal, cost // 12)
            self.assertAlmostEqual(calc['volume_rub'], float(balance_sum / 12), delta=0.5)
            self.assertAlmostEqual(offer['amount_rub'], float(balance_sum / 12 * Decimal('0.075')), delta=0.5)
        self.assertEqual(self.offer('working_capital', 100_000_000, 6_000_000)['calculation']['steps'][-1]['value'], 500_000)

    def test_product_bases_and_missing_funds(self):
        for code in ('working_capital', 'leasing', 'deposit'):
            for cost, debt in ((12_000_000, 0), (13_000_000, 0), (10_800_000, 1_200_000)):
                self.assertEqual(self.offer(code, cost=cost, debt=debt)['amount_rub'], 0)
            for missing in ({'cost': None}, {'cost': -1}, {'debt': None}):
                self.assertIsNone(self.offer(code, **missing)['amount_rub'])
        self.assertEqual(self.offer('deposit', debt=200_000)['amount_rub'], 4500)
        for code in ('guarantee', 'acquiring'):
            self.assertIsNone(self.offer(code)['amount_rub'])
            self.assertEqual(self.offer(code)['basis'], 'insufficient')
        lease = self.offer('leasing')['calculation']
        self.assertGreater(lease['volume_rub'], self.offer('working_capital')['calculation']['volume_rub'])
        self.assertLess(lease['volume_rub'], lease['steps'][-1]['value'])

    def test_fee_and_deposit_use_their_own_operation_base(self):
        for code, volume, expected in (('guarantee', 50_000, 1_400), ('acquiring', 1_000_000, 13_000),
                                       ('deposit', 1_000_000, 18_000)):
            with self.subTest(code=code):
                result = self.offer(code, None, None, None, operation_volume=volume)
                self.assertEqual((result['amount_rub'], result['basis']), (expected, 'operation'))
                self.assertEqual(result['income_kind'], 'margin' if code == 'deposit' else 'commission')
                self.assertEqual(self.offer(code, operation_volume=0)['amount_rub'], 0)
        self.assertEqual(self.offer('deposit', operation_volume=Decimal('83.35'))['amount_rub'], 2)

    def test_financing_bounded_by_request_and_budget(self):
        for code, term, rate in (('working_capital', 12, 0.235), ('leasing', 36, 0.215)):
            with self.subTest(code=code):
                result = self.offer(code, operation_volume=20_000)
                self.assertEqual(result['basis'], 'bounded_request')
                self.assertEqual(result['calculation']['steps'][-1]['value'], 20_000)
                principal = self.offer(code, operation_volume=5_000_000)['calculation']['steps'][-1]['value']
                self.assertLessEqual(principal / term + principal * rate / 12, 50_000)
                self.assertLess(principal, 5_000_000)
                self.assertEqual(self.offer(code, operation_volume=0)['amount_rub'], 0)

    def test_two_years_limit_a_one_off_improvement_without_lifting_a_recent_loss(self):
        # Latest result 1.2m, previous 0.4m; average 0.8m minus 0.2m debt.
        offer = self.offer('deposit', debt=200_000, previous_revenue=10_400_000, previous_expense=10_000_000)
        self.assertEqual((offer['amount_rub'], offer['basis']), (2700, 'capacity'))
        self.assertEqual(self.offer('deposit', cost=13_000_000, previous_revenue=8_000_000,
                                    previous_expense=0)['amount_rub'], 0)
        self.assertEqual(self.offer('deposit', debt=200_000, previous_revenue=0, previous_expense=None)
                         ['amount_rub'], 4500)

    def test_rejects_malformed_and_non_finite_inputs_without_poisoning_a_page(self):
        for invalid in (-1, float('nan'), float('inf'), True, '100'):
            for arguments in ({'income': invalid}, {'cost': invalid}, {'debt': invalid},
                              {'operation_volume': invalid}):
                with self.subTest(arguments=arguments):
                    self.assertIsNone(self.offer('working_capital', **arguments)['amount_rub'])
