import unittest

from portfolio.registry_risk import apply_news_to_risk, registry_risk


class RegistryRiskTests(unittest.TestCase):
    def assess(self, **changes):
        facts = dict(revenue=100, expense=80, tax_debt=0, has_tax_debt=False,
                     disqualified=None, has_grants=False, age_years=5)
        return registry_risk(**{**facts, **changes})

    def test_operating_reserve_break_even_and_deficit(self):
        # На месяц расходов хватает 10 ₽ прибыли, а дефицит 10 ₽ равен месяцу выручки.
        for revenue, expense, points in ((130, 120, 5), (120, 120, 10), (120, 130, 15)):
            with self.subTest(revenue=revenue, expense=expense):
                result = self.assess(revenue=revenue, expense=expense)
                self.assertEqual(result["risk_score"], round(100 * (points + 1) / 44, 2))
                self.assertEqual(result, self.assess(revenue=revenue * 1000, expense=expense * 1000))
        self.assertEqual(self.assess(expense=0)["risk_score"], round(100 / 44, 2))
        self.assertEqual(self.assess(revenue=0, expense=0)["risk_score"], round(900 / 44, 2))
        self.assertEqual(self.assess(revenue=0, expense=1, tax_debt=1, age_years=0)["risk_score"], 100)

    def test_debt_relative_to_monthly_revenue(self):
        # При долге в месячную выручку начисляются 9 из 18 налоговых баллов.
        score = self.assess(revenue=120, expense=120, tax_debt=10, has_tax_debt=True)
        self.assertEqual(score["risk_score"], round(100 * (10 + 9 + 1) / 44, 2))
        self.assertEqual(score["risk_factors"]["tax_debt_sum"], round(900 / 44, 3))
        self.assertEqual(score, self.assess(revenue=120, expense=120, tax_debt=10))
        self.assertEqual(score, self.assess(revenue=120_000, expense=120_000, tax_debt=10_000))
        scores = [self.assess(tax_debt=d)["risk_score"] for d in (0, 1, 10, 100, 500)]
        self.assertEqual(scores, sorted(set(scores)))

    def test_debt_flag_without_ratio_and_absent_report(self):
        facts = dict(revenue=None, expense=None, tax_debt=None, has_grants=None)
        self.assertIsNone(self.assess(**facts)["risk_score"])
        self.assertIsNone(self.assess(**facts, age_years=0)["risk_score"])
        partial = self.assess(**facts, has_tax_debt=True)
        self.assertEqual(partial["risk_score"], 37.5)  # 8 за долг и 1 за срок из 24
        self.assertLess(partial["risk_coverage"], self.assess()["risk_coverage"])
        self.assertNotIn("revenue_sum", partial["risk_factors"])
        self.assertGreater(self.assess(revenue=0, expense=0)["risk_score"], 0)
        self.assertEqual(self.assess(expense=-21000), self.assess(expense=None))
        self.assertIsNone(self.assess(expense=-21000)["risk_score"])
        self.assertIsNotNone(self.assess(expense=None, tax_debt=10)["risk_score"])

    def test_direction_of_confirmed_events_and_worker_coverage(self):
        facts = dict(expense=120, tax_debt=20)
        base = self.assess(**facts)
        self.assertNotIn("worker_trend", base["risk_factors"])
        stable = self.assess(**facts, worker_trend=0)
        self.assertGreater(stable["risk_coverage"], base["risk_coverage"])
        self.assertGreater(self.assess(**facts, worker_trend=-1)["risk_score"], stable["risk_score"])
        self.assertLess(self.assess(**facts, worker_trend=1)["risk_score"], stable["risk_score"])
        self.assertLess(self.assess(**facts, has_grants=True)["risk_score"], base["risk_score"])
        self.assertGreater(self.assess(**facts, age_years=0.5)["risk_score"], base["risk_score"])
        self.assertGreater(self.assess(**facts, disqualified=True)["risk_score"], base["risk_score"])
        supported = self.assess(**facts, has_grants=True)
        self.assertEqual(supported["risk_factors"]["tax_debt_sum"], base["risk_factors"]["tax_debt_sum"])
        self.assertAlmostEqual(supported["risk_factors"]["has_grants"],
                               -0.3 * base["risk_factors"]["operating_balance"], places=2)

    def test_news_bounds_signs_and_grant_already_in_financial_index(self):
        def score(signals, **facts):
            result = self.assess(**facts)
            apply_news_to_risk(result, {kind: {"impact": impact} for kind, impact in signals.items()})
            return result

        base = self.assess(revenue=120, expense=120, has_grants=True)
        # A registered grant already accounts for 6.818 pp. Add only the excess.
        facts = dict(revenue=120, expense=120, has_grants=True)
        self.assertEqual(score({"grant": .25}, **facts)["risk_news_delta_pp"], 0)
        self.assertAlmostEqual(score({"grant": 1}, **facts)["risk_news_delta_pp"], -17.18)
        mixed = score({"grant": 1, "positive": .5, "negative": -.25}, **facts)
        self.assertEqual(mixed["risk_news_delta_pp"], -11.18)
        self.assertEqual(mixed["risk_coverage"], base["risk_coverage"])
        self.assertEqual(score({"positive": 1}, revenue=100, expense=0, age_years=None)["risk_score"], 0)
        self.assertEqual(score({"negative": -1}, revenue=0, expense=1, tax_debt=1, age_years=0)["risk_news_delta_pp"], 0)
        missing = score({"negative": -1}, revenue=None, expense=None)
        self.assertIsNone(missing["risk_score"])
        self.assertIsNone(missing["risk_news_delta_pp"])

    def test_age_contribution_between_anniversaries_and_unknown_age(self):
        unknown = self.assess(age_years=None)
        self.assertNotIn("registry_date", unknown["risk_factors"])
        for invalid in (-1, float("nan"), float("inf"), True):
            self.assertEqual(self.assess(age_years=invalid), unknown)
        scores = []
        for years, points in ((0, 6), (0.5, 4), (1, 3), (2, 2), (5, 1), (11, 0.5)):
            result = self.assess(age_years=years)
            self.assertEqual(result["risk_factors"]["registry_date"], round(100 * points / 44, 3))
            self.assertGreater(result["risk_coverage"], unknown["risk_coverage"])
            scores.append(result["risk_score"])
        self.assertEqual(scores, sorted(set(scores), reverse=True))
