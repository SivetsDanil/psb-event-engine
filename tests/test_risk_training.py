"""Small reproducibility and leakage checks for the optional training pipeline."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


@unittest.skipIf(np is None, "обучение требует NumPy")
class RiskTrainingTests(unittest.TestCase):
    def test_company_split_is_stable_under_reordering(self):
        from risk_training.regression import split_by_inn

        inns = [str(7700000000 + n) for n in range(600)]
        inns += inns[:21]
        split = np.asarray(split_by_inn(inns, seed=1984))
        np.testing.assert_array_equal(split[-21:], split[:21])
        backwards = np.asarray(split_by_inn(inns[::-1], seed=1984))
        np.testing.assert_array_equal(split, backwards[::-1])
        self.assertEqual(len(set(split)), 3)

    def test_constant_factor_and_test_labels_do_not_change_predictions(self):
        from risk_training.regression import fit_logistic, predict_probability, split_by_inn

        rng = np.random.default_rng(59)
        inns = [str(7700000000 + n) for n in range(1000)]
        split = split_by_inn(inns, seed=539)
        stress = rng.uniform(-1, 1, len(inns))
        x = np.column_stack([stress, np.full(len(inns), 2.5)])
        y = (rng.random(len(inns)) < 1 / (1 + np.exp(-3 * stress))).astype(float)
        names = ["financial_stress", "constant_factor"]
        model = fit_logistic(x, y, names, split, penalties=(0.01,))
        query = np.array([[-0.8, 2.5], [0.8, 2.5], [0.8, 7.5]])
        prediction = predict_probability(model, query, names)
        self.assertLess(prediction[0], prediction[1])
        self.assertAlmostEqual(prediction[1], prediction[2], places=12)
        self.assertTrue(np.all((prediction > 0) & (prediction < 1)))
        self.assertEqual(model["feature_status"]["constant_factor"], "constant")
        self.assertIsNone(model["coefficients"]["constant_factor"])
        with self.assertRaises(ValueError):
            predict_probability(model, query, list(reversed(names)))

        y[split == "test"] = 1 - y[split == "test"]
        x[split == "test"] *= 10000
        refit = fit_logistic(x, y, names, split, penalties=(0.01,))
        np.testing.assert_allclose(predict_probability(refit, query, names), prediction)

    def test_fractional_exit_target_uses_expected_bernoulli_loss(self):
        from risk_training.regression import fit_logistic

        split = np.repeat(["train", "val", "test"], 20)
        y = np.tile([0, .8], len(split) // 2)
        x = np.full((len(split), 1), np.nan)
        model = fit_logistic(x, y, ["missing"], split)
        self.assertEqual(model["feature_status"]["missing"], "missing")
        self.assertIsNone(model["coefficients"]["missing"])
        self.assertAlmostEqual(model["metrics"]["test"]["mean_probability"], .4)
        self.assertAlmostEqual(model["metrics"]["test"]["brier"], .4 * .6)
        self.assertAlmostEqual(model["metrics"]["test"]["roc_auc"], .5)

    def test_published_training_cases_separate_observations_and_simulation(self):
        from risk_training.data import FEATURE_NAMES, load_data, simulate, write_sidecar

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "original.db")
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("CREATE TABLE sample(inn TEXT, dropped INTEGER, news_impact REAL)")
                db.executemany("INSERT INTO sample VALUES (?,?,?)",
                               [("700003", 1, -.5), ("700001", 0, None), ("700002", 1, 0.)])
            original = source.read_bytes()
            data = load_data(source, table="sample")
            self.assertEqual(data.inn, ["700001", "700002", "700003"])
            np.testing.assert_allclose(data.observed[:, FEATURE_NAMES.index("news_impact")],
                                       [np.nan, 0., .5], equal_nan=True)
            generated = simulate(3, seed=12)
            np.testing.assert_array_equal(generated, simulate(3, seed=12))
            self.assertFalse(np.array_equal(generated, simulate(3, seed=13)))
            target = np.array([1, 0, 0])
            split = np.array(["train", "val", "test"])
            artifact = Path(temp, "filled.sqlite3")
            with self.assertRaises((ValueError, FileExistsError)):
                write_sidecar(source, data, generated, target, split)
            artifact.write_bytes(b"belongs to someone else")
            with self.assertRaises(FileExistsError):
                write_sidecar(artifact, data, generated, target, split)
            self.assertEqual(artifact.read_bytes(), b"belongs to someone else")
            artifact.unlink()
            write_sidecar(artifact, data, generated, target, split, positive_exit_share=.25)
            self.assertEqual(source.read_bytes(), original)
            with closing(sqlite3.connect(artifact)) as db:
                actual = db.execute("SELECT inn, dropped, adverse_exit_target, synthetic_target, "
                                    "observed_news_impact FROM training_cases ORDER BY inn").fetchall()
                self.assertEqual(actual, [("700001", 0, 0., 1, None), ("700002", 1, .75, 0, 0.),
                                          ("700003", 1, .75, 0, .5)])
                cols = ", ".join("synthetic_" + name for name in FEATURE_NAMES)
                values = db.execute("SELECT " + cols + " FROM training_cases ORDER BY inn").fetchall()
                np.testing.assert_array_equal(values, generated)

    def test_rounding_noise_in_constant_training_factor_has_no_weight(self):
        from risk_training.regression import fit_logistic, predict_probability

        split = np.repeat(["train", "val", "test"], 20)
        y = np.tile([0., 1.], len(split) // 2)
        x = np.tile([.2, .2 + 1e-16], len(split) // 2).reshape(-1, 1)
        x[split != "train", 0] = np.linspace(-1, 1, 40)
        names = ["expense_pressure"]
        with np.errstate(all="raise"):
            model = fit_logistic(x, y, names, split)
            p = predict_probability(model, x, names)
        self.assertEqual(model["feature_status"]["expense_pressure"], "constant")
        self.assertIsNone(model["coefficients"]["expense_pressure"])
        np.testing.assert_allclose(p, .5)

    def test_end_to_end_new_database_learns_observed_signs(self):
        from risk_training.__main__ import train

        rng = np.random.default_rng(108)
        n = 1200
        debts = rng.choice([0, 100000], size=n)
        news = rng.choice([-1, 0, 1], size=n)
        # In this controlled dataset the economic news sign has the opposite
        # association to the project's synthetic news-risk coordinate.
        logits = -0.5 + 2.4 * (debts > 0) + 1.8 * news
        outcomes = (rng.random(n) < 1 / (1 + np.exp(-logits))).astype(int)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "second-registry.db"
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("CREATE TABLE sample(inn TEXT, dropped INTEGER, revenue_sum REAL,"
                           "expense_sum REAL, tax_debt_sum REAL, news_impact REAL)")
                db.executemany("INSERT INTO sample VALUES (?,?,?,?,?,?)",
                               ((str(7000000000 + i), int(outcomes[i]), 1200000., 900000.,
                                 float(debts[i]), None if i % 23 == 0 else float(news[i]))
                                for i in range(n)))
                db.execute("CREATE VIEW opposite_labels AS SELECT inn, 1-dropped AS dropped, "
                           "revenue_sum, expense_sum, tax_debt_sum, news_impact FROM sample")
            original = source.read_bytes()
            reports = []
            for table, sign in (("sample", 1), ("opposite_labels", -1)):
                output = root / table
                train(source, table, output, seed=64, positive_share=.20)
                report = json.loads((output / "results.json").read_text(encoding="utf-8"))
                reports.append(report)
                db_path = output / "training.sqlite3"
                with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    counts = dict(db.execute("SELECT split, count(*) FROM filled_cases GROUP BY split"))
                    self.assertEqual(sum(counts.values()), n)
                    self.assertEqual(counts, report["observed_exit"]["split_counts"])
                    # This view exposes the very same filled matrix the control fits.
                    mismatches = db.execute("""
                        SELECT count(*) FROM filled_cases f JOIN training_cases t USING(inn)
                        WHERE f.news_impact IS NOT coalesce(t.observed_news_impact, t.synthetic_news_impact)
                           OR f.tax_debt_sum IS NOT t.observed_tax_debt_sum
                           OR f.worker_trend IS NOT t.synthetic_worker_trend
                           OR f.dropped IS NOT t.dropped
                           OR f.adverse_exit_target IS NOT .8*t.dropped
                    """).fetchone()[0]
                    self.assertEqual(mismatches, 0)
                for model in (report["observed_exit"], report["filled_exit_control"]["model"]):
                    self.assertGreater(sign * model["coefficients"]["tax_debt_sum"], 0)
                    self.assertLess(sign * model["coefficients"]["news_impact"], 0)
            self.assertEqual(reports[0]["synthetic_recovery"], reports[1]["synthetic_recovery"])
            self.assertEqual(source.read_bytes(), original)
